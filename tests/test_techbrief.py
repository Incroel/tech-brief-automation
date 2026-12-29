import base64
import io
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from src.feeds import _collect_one_feed, _filter_hf_models, _filter_openrouter_models
from src.history import recent_image_keys
from src.metrics import build_metrics, percentile
from src.pending import PendingStore, content_hash
from src.publisher import (
    image_sha256,
    publish_photo_story,
    should_publish_story,
    story_image_bytes,
)
from src.state import (
    is_due,
    load_poll_state,
    parse_retry_after,
    poll_interval_minutes,
    record_result,
    save_poll_state,
)
from src.techbrief import (
    HistoryIndex,
    Story,
    apply_corroboration_bonuses,
    can_post_now,
    classify_region,
    classify_story,
    clean_text,
    count_independent_sources,
    download_image,
    encode_multipart,
    ensure_hashtags,
    fetch_og_image,
    generate_ai_caption,
    is_breaking_story,
    is_duplicate_story,
    load_dotenv,
    load_history,
    normalize_url,
    parse_ai_response,
    publish_to_facebook,
    save_history,
    score_story,
    select_and_publish,
    story_sort_key,
    titles_look_similar,
)


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self, n=-1) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeHeaders:
    def __init__(self, content_type=""):
        self._content_type = content_type

    def get_content_type(self):
        return self._content_type


class _FakeBytesResponse:
    def __init__(self, data: bytes, content_type=""):
        self._data = data
        self._pos = 0
        self.headers = _FakeHeaders(content_type)

    def read(self, n=-1):
        if n is None or n < 0:
            chunk = self._data[self._pos :]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TechBriefTests(unittest.TestCase):
    def test_clean_text_removes_markup(self):
        self.assertEqual(clean_text("<p>Hello&nbsp;world</p>"), "Hello world")

    def test_ai_keyword_scores_higher_than_generic_text(self):
        now = datetime.now(UTC)
        ai_score = score_story("OpenAI announces a new AI model", "", now, now)
        generic_score = score_story("Company announces quarterly results", "", now, now)
        self.assertGreater(ai_score, generic_score)

    def test_keyword_matching_uses_word_boundaries(self):
        now = datetime.now(UTC)
        self.assertEqual(
            score_story("Inspection of metadata headers", "", None, now), 0
        )
        self.assertGreater(score_story("Meta announces new headset", "", None, now), 0)

    def test_normalize_url_strips_tracking_and_trailing_slash(self):
        url_a = "https://Example.com/news/ai-launch/?utm_source=rss&fbclid=123#top"
        url_b = "https://example.com/news/ai-launch"
        self.assertEqual(normalize_url(url_a), normalize_url(url_b))

    def test_duplicate_detection_matches_url_and_similar_titles(self):
        history = {
            "last_posted_at": "2026-11-29T10:00:00+00:00",
            "posts": [
                {
                    "url": "https://example.com/openai-model?utm_medium=feed",
                    "normalized_url": "https://example.com/openai-model",
                    "title": "OpenAI launches new reasoning model for developers",
                    "posted_at": "2026-11-29T10:00:00+00:00",
                }
            ],
        }
        same_url = Story(
            "Different headline",
            "https://example.com/openai-model/",
            "Src",
            "2026-11-29T12:00:00+00:00",
            "Summary",
            10,
        )
        similar_title = Story(
            "OpenAI launches its new reasoning model for developers worldwide",
            "https://other.example.org/story",
            "Other",
            "2026-11-29T12:00:00+00:00",
            "Summary",
            10,
        )
        distinct = Story(
            "NVIDIA reveals next-gen data center GPU",
            "https://other.example.org/nvidia",
            "Other",
            "2026-11-29T12:00:00+00:00",
            "Summary",
            10,
        )

        self.assertTrue(is_duplicate_story(same_url, history))
        self.assertTrue(is_duplicate_story(similar_title, history))
        self.assertFalse(is_duplicate_story(distinct, history))
        self.assertFalse(
            titles_look_similar("Apple releases iOS update", "NVIDIA unveils GPU")
        )

    def test_history_index_matches_brute_force_dedup(self):
        posts = [
            {
                "url": "https://a.example/1",
                "title": "OpenAI launches new reasoning model for developers",
            },
            {
                "url": "https://a.example/2",
                "title": "NVIDIA unveils next generation data center GPU chip",
            },
            {
                "url": "https://a.example/3",
                "title": "Apple releases iOS update with security fixes",
            },
            {
                "url": "https://a.example/4",
                "title": "Major data breach hits cloud email provider",
            },
            {
                "url": "https://a.example/5",
                "title": "SpaceX Starship test flight reaches orbit again",
            },
        ]
        history = {"last_posted_at": None, "posts": posts}
        candidates = [
            Story(
                "OpenAI launches its new reasoning model for developers worldwide",
                "https://x.example/a",
                "S",
                "2026-11-29T12:00:00+00:00",
                "",
                1,
            ),
            Story(
                "Completely unrelated cooking recipe trends online today",
                "https://x.example/b",
                "S",
                "2026-11-29T12:00:00+00:00",
                "",
                1,
            ),
            Story(
                "Different headline entirely",
                "https://a.example/3?utm_source=rss",
                "S",
                "2026-11-29T12:00:00+00:00",
                "",
                1,
            ),
            Story(
                "Major data breach hits cloud email provider service",
                "https://x.example/c",
                "S",
                "2026-11-29T12:00:00+00:00",
                "",
                1,
            ),
            Story(
                "aichiplaunch",
                "https://x.example/d",
                "S",
                "2026-11-29T12:00:00+00:00",
                "",
                1,
            ),
        ]
        index = HistoryIndex(history)
        for candidate in candidates:
            brute_force = any(
                (
                    normalize_url(candidate.link)
                    == normalize_url(str(past.get("url", "")))
                    and candidate.link
                )
                or titles_look_similar(candidate.title, str(past.get("title", "")))
                for past in posts
            )
            self.assertEqual(
                index.is_duplicate(candidate), brute_force, candidate.title
            )

    def test_unknown_published_sorts_below_dated_story_on_score_tie(self):
        dated = Story(
            "Dated", "https://a.example", "Src", "2026-11-29T10:00:00+00:00", "", 10
        )
        undated = Story("Undated", "https://b.example", "Src", "Unknown", "", 10)
        ordered = sorted([undated, dated], key=story_sort_key, reverse=True)
        self.assertEqual(ordered[0].title, "Dated")

    def test_cooldown_enforces_minimum_hours(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        history = {
            "last_posted_at": (now - timedelta(hours=2)).isoformat(),
            "posts": [],
        }
        allowed, reason = can_post_now(history, now, min_hours_between_posts=4)
        self.assertFalse(allowed)
        self.assertIn("cooldown_active", reason)

        history_old = {
            "last_posted_at": (now - timedelta(hours=5)).isoformat(),
            "posts": [],
        }
        allowed_old, _ = can_post_now(history_old, now, min_hours_between_posts=4)
        self.assertTrue(allowed_old)

    def test_fresh_story_scores_above_older_same_text(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        fresh = score_story("OpenAI chip", "AI", now - timedelta(minutes=30), now)
        old = score_story("OpenAI chip", "AI", now - timedelta(days=2), now)
        self.assertGreater(fresh, old + 4)

    def test_title_keywords_outweigh_generic_company_mentions(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        ai_title = score_story("OpenAI reasoning model", "", None, now)
        generic_title = score_story("Apple Google Microsoft earnings", "", None, now)
        in_description = score_story("Update", "OpenAI reasoning model", None, now)
        self.assertGreater(ai_title, generic_title * 2)
        self.assertEqual(ai_title, in_description * 2)  # title x2, description x1

    def test_repeated_and_overlapping_keywords_not_double_counted(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        # "openai" in title once (8x2) + "reasoning model" description once (8x1); repeats add nothing.
        self.assertEqual(
            score_story("OpenAI OpenAI OpenAI", "OpenAI reasoning model", None, now), 24
        )
        # "data breach" (9x2) suppresses contained "breach"; moderate breaking bonus +4.
        self.assertEqual(score_story("data breach", "", None, now), 22)

    def test_negative_keywords_penalize_deals_and_rumours(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        deals = score_story(
            "Best Samsung smartphone deals this week",
            "discount code coupon buy now",
            None,
            now,
        )
        self.assertLess(deals, 0)
        rumour = score_story("New iPhone rumor suggests new colors", "", None, now)
        confirmed = score_story("New iPhone colors revealed", "", None, now)
        self.assertLess(rumour, confirmed)

    def test_freshness_bonus_bands(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        base = score_story("OpenAI", "", None, now)
        cases = [
            (timedelta(minutes=30), 10),
            (timedelta(minutes=45), 8),
            (timedelta(hours=2), 5),
            (timedelta(hours=5), 2),
            (timedelta(hours=12), 0),
            (timedelta(hours=30), -10),
        ]
        for age, bonus in cases:
            self.assertEqual(
                score_story("OpenAI", "", now - age, now), base + bonus, age
            )

    def test_corroboration_bonuses_by_independent_sources(self):
        published = "2026-11-29T11:00:00+00:00"
        s1 = Story(
            "OpenAI launches GPT-5 for developers globally",
            "https://a.example/1",
            "Source A",
            published,
            "",
            10,
        )
        s2 = Story(
            "OpenAI launches GPT-5 for developers globally today",
            "https://b.example/2",
            "Source B",
            published,
            "",
            10,
        )
        s3 = Story(
            "OpenAI launches GPT-5 for developers worldwide",
            "https://c.example/3",
            "Source C",
            published,
            "",
            10,
        )
        unrelated = Story(
            "Local weather forecast for tomorrow",
            "https://d.example/4",
            "Source D",
            published,
            "",
            10,
        )
        apply_corroboration_bonuses([s1, s2, s3, unrelated])
        self.assertEqual((s1.score, s2.score, s3.score), (22, 22, 22))  # 3 sources: +12
        self.assertEqual(unrelated.score, 10)

    def test_strong_breaking_requires_fresh_and_high_score(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        fresh = Story(
            "Emergency patch issued for major cyberattack",
            "https://a.example/1",
            "Src",
            (now - timedelta(hours=1)).isoformat(),
            "",
            30,
        )
        allowed, reason = is_breaking_story(fresh, [fresh], now)
        self.assertTrue(allowed)
        self.assertEqual(reason, "breaking_strong")

        old = Story(
            "Emergency patch issued for major cyberattack",
            "https://a.example/1",
            "Src",
            (now - timedelta(hours=30)).isoformat(),
            "",
            40,
        )
        allowed_old, _ = is_breaking_story(old, [old], now)
        self.assertFalse(allowed_old)

        weak = Story(
            "Emergency patch issued for major cyberattack",
            "https://a.example/1",
            "Src",
            (now - timedelta(hours=1)).isoformat(),
            "",
            10,
        )
        allowed_weak, _ = is_breaking_story(weak, [weak], now)
        self.assertFalse(allowed_weak)

    def test_moderate_breaking_requires_corroboration(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        published = (now - timedelta(hours=1)).isoformat()
        single = Story(
            "Major data breach hits cloud provider",
            "https://a.example/1",
            "Source A",
            published,
            "",
            30,
        )
        allowed_single, _ = is_breaking_story(single, [single], now)
        self.assertFalse(
            allowed_single
        )  # "data breach" is moderate: one source is not enough
        self.assertEqual(count_independent_sources(single, [single]), 1)

        corroborating = Story(
            "Major data breach hits cloud email provider",
            "https://b.example/2",
            "Source B",
            published,
            "",
            30,
        )
        allowed, reason = is_breaking_story(single, [single, corroborating], now)
        self.assertTrue(allowed)
        self.assertEqual(reason, "breaking_corroborated")

        # Generic words alone ("exploit", "lawsuit") never trigger the lane.
        generic = Story(
            "Company faces exploit lawsuit after earnings",
            "https://a.example/9",
            "Source A",
            published,
            "",
            35,
        )
        allowed_generic, _ = is_breaking_story(generic, [generic], now)
        self.assertFalse(allowed_generic)

    def test_breaking_corroboration_from_independent_source(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        published = (now - timedelta(hours=2)).isoformat()
        s1 = Story(
            "OpenAI launches GPT-5 for developers globally",
            "https://a.example/1",
            "Source A",
            published,
            "",
            35,
        )
        s2 = Story(
            "OpenAI launches GPT-5 for developers globally today",
            "https://b.example/2",
            "Source B",
            published,
            "",
            35,
        )
        allowed, reason = is_breaking_story(s1, [s1, s2], now)
        self.assertTrue(allowed)
        self.assertEqual(reason, "breaking_corroborated")

    def test_breaking_story_bypasses_regular_cooldown_but_still_needs_ai(self):
        now = datetime.now(UTC)
        breaking = Story(
            "Emergency patch issued after major cyberattack on cloud provider",
            "https://a.example/breach",
            "Src",
            (now - timedelta(minutes=30)).isoformat(),
            "ransomware security incident",
            35,
        )
        history = {
            "last_posted_at": (now - timedelta(hours=2)).isoformat(),
            "posts": [],
        }

        with (
            patch(
                "src.pipeline.generate_ai_caption",
                return_value=(
                    "An emergency patch was issued after a major cyberattack on a cloud provider today.\n\n#AI #TechNews",
                    "approved",
                    "Reputable report",
                ),
            ) as ai_mock,
            patch(
                "src.pipeline.publish_to_facebook",
                return_value=(True, "123_breach", "published"),
            ),
        ):
            evaluated, summary = select_and_publish(
                stories=[breaking],
                story_mode="off",
                history=history,
                auto_post=True,
                min_post_score=22,
                min_hours_between_posts=4,
                max_posts_per_run=1,
                max_ai_candidates=5,
                page_id="123",
                fb_token="tok",
                graph_version="v21.0",
            )

        ai_mock.assert_called_once()
        self.assertEqual(summary["posts_published"], 1)
        self.assertEqual(summary["breaking_evaluated"], 1)
        self.assertEqual(evaluated[0].post_status, "published")
        self.assertTrue(evaluated[0].ai_reason.startswith("breaking_strong"))

    def test_non_breaking_story_still_blocked_by_cooldown(self):
        now = datetime.now(UTC)
        regular = Story(
            "NVIDIA announces new GPU for laptops",
            "https://a.example/gpu",
            "Src",
            (now - timedelta(minutes=30)).isoformat(),
            "Specs details",
            35,
        )
        history = {
            "last_posted_at": (now - timedelta(hours=2)).isoformat(),
            "posts": [],
        }

        with patch("src.pipeline.generate_ai_caption") as ai_mock:
            evaluated, summary = select_and_publish(
                stories=[regular],
                history=history,
                auto_post=True,
                min_post_score=22,
                min_hours_between_posts=4,
                max_posts_per_run=1,
                max_ai_candidates=5,
                page_id="123",
                fb_token="tok",
                graph_version="v21.0",
            )

        ai_mock.assert_not_called()
        self.assertEqual(summary["posts_published"], 0)
        self.assertTrue(evaluated[0].post_status.startswith("skipped_cooldown_active"))

    def test_international_and_unknown_company_model_releases_score_high(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        deepseek = score_story("DeepSeek releases reasoning model", "", None, now)
        generic = score_story("Apple Google Microsoft earnings", "", None, now)
        self.assertGreater(deepseek, generic * 2)
        self.assertGreaterEqual(deepseek, 28)
        # Previously unknown organizations qualify via release significance:
        # multimodal model + MoE + 120B parameter scale + launch verb.
        unknown_org = score_story(
            "Zylith Labs unveils 120B MoE multimodal model",
            "new architecture",
            None,
            now,
        )
        self.assertGreaterEqual(unknown_org, 35)

    def test_ambiguous_keywords_require_ai_context(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        self.assertEqual(
            score_story(
                "Falcon birdwatching tour spotting guide",
                "wildlife photography trip",
                None,
                now,
            ),
            0,
        )
        self.assertEqual(
            score_story("Kimi wins weekend marathon race", "sports results", None, now),
            0,
        )
        self.assertLess(
            score_story(
                "GLM regression model for statistics research",
                "generalized linear model results",
                None,
                now,
            ),
            5,
        )
        falcon_ai = score_story(
            "Falcon LLM language model release", "AI model from TII", None, now
        )
        self.assertGreater(falcon_ai, 30)

    def test_company_aliases_do_not_stack_points(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        # google(2) + deepmind(8) + alphabet(2) in one story: only deepmind counts, x2 title.
        self.assertEqual(
            score_story("Google DeepMind Alphabet partnership", "", None, now), 16
        )

    def test_native_language_keywords_score(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        self.assertGreaterEqual(
            score_story("国产人工智能大模型发布", "", None, now), 30
        )
        self.assertGreater(score_story("인공지능 반도체 뉴스", "", None, now), 20)

    def test_huggingface_filter_excludes_routine_and_dedupes_mirrors(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        cutoff = now - timedelta(hours=24)
        recent = "2026-11-29T11:00:00.000Z"
        models = [
            {
                "id": "alice/Zylith-1-Reasoning-70B",
                "createdAt": recent,
                "downloads": 200,
                "likes": 20,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
            {
                "id": "carol/Zylith-1-Reasoning-70B",
                "createdAt": recent,
                "downloads": 50,
                "likes": 2,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
            {
                "id": "bob/Zylith-1-Reasoning-70B-GGUF",
                "createdAt": recent,
                "downloads": 4000,
                "likes": 90,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
            {
                "id": "someone/Qwen3-7B-AWQ",
                "createdAt": recent,
                "downloads": 4000,
                "likes": 90,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
            {
                "id": "x/Zylith-TestRepo",
                "createdAt": recent,
                "downloads": 500,
                "likes": 50,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
            {
                "id": "x/random-model-1",
                "createdAt": recent,
                "downloads": 0,
                "likes": 0,
                "pipeline_tag": None,
                "tags": [],
            },
            {
                "id": "x/finetune-llama-7b",
                "createdAt": recent,
                "downloads": 1000,
                "likes": 80,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
            {
                "id": "x/Old-Flagship-Model",
                "createdAt": "2026-11-20T11:00:00.000Z",
                "downloads": 99999,
                "likes": 9999,
                "pipeline_tag": "text-generation",
                "tags": [],
            },
        ]
        kept = _filter_hf_models(models, cutoff)
        self.assertEqual([m["id"] for m in kept], ["alice/Zylith-1-Reasoning-70B"])

    def test_openrouter_filter_requires_significance_and_dedupes_variants(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        cutoff = now - timedelta(hours=24)
        recent = int((now - timedelta(hours=1)).timestamp())
        old = int((now - timedelta(days=10)).timestamp())
        models = [
            {
                "id": "qwen/qwen3-next",
                "name": "Qwen: Qwen3 Next",
                "created": recent,
                "context_length": 262144,
                "pricing": {"prompt": "0.1", "completion": "0.1"},
            },
            {
                "id": "qwen/qwen3-next:free",
                "name": "Qwen: Qwen3 Next (free)",
                "created": recent,
                "context_length": 262144,
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "acme/big-reasoning-70b",
                "name": "Acme Big Reasoning",
                "created": recent,
                "context_length": 128000,
                "pricing": {"prompt": "0.1", "completion": "0.1"},
            },
            {
                "id": "acme/free-tool",
                "name": "Acme Free Tool",
                "created": recent,
                "context_length": 200000,
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "acme/tiny-chat",
                "name": "Acme Tiny Chat",
                "created": recent,
                "context_length": 8192,
                "pricing": {"prompt": "0.1", "completion": "0.1"},
            },
            {
                "id": "acme/old-flagship",
                "name": "Acme Old Flagship Reasoning",
                "created": old,
                "context_length": 262144,
                "pricing": {"prompt": "0.1", "completion": "0.1"},
            },
        ]
        kept_ids = {m["id"] for m in _filter_openrouter_models(models, now, cutoff)}
        self.assertEqual(
            kept_ids, {"qwen/qwen3-next", "acme/big-reasoning-70b", "acme/free-tool"}
        )

    def test_first_party_release_can_confirm_breaking_but_rumours_cannot(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        published = (now - timedelta(minutes=30)).isoformat()
        first_party = Story(
            "OpenAI officially launches reasoning model",
            "https://openai.example/1",
            "OpenAI",
            published,
            "",
            40,
        )
        allowed, reason = is_breaking_story(first_party, [first_party], now)
        self.assertTrue(allowed)
        self.assertEqual(reason, "breaking_first_party")

        partnership = Story(
            "OpenAI announces new partnership",
            "https://openai.example/2",
            "OpenAI",
            published,
            "",
            40,
        )
        allowed_partnership, _ = is_breaking_story(partnership, [partnership], now)
        self.assertFalse(allowed_partnership)

        rumour = Story(
            "OpenAI officially launches reasoning model amid rumor",
            "https://openai.example/3",
            "OpenAI",
            published,
            "",
            40,
        )
        allowed_rumour, _ = is_breaking_story(rumour, [rumour], now)
        self.assertFalse(allowed_rumour)

        third_party = Story(
            "OpenAI officially launches reasoning model",
            "https://news.example/4",
            "Tech News Daily",
            published,
            "",
            40,
        )
        allowed_third, _ = is_breaking_story(third_party, [third_party], now)
        self.assertFalse(allowed_third)

    def test_multicategory_classification(self):
        primary, _ = classify_story(
            "DeepSeek reasoning model beats benchmark",
            "new large language model release",
        )
        self.assertEqual(primary, "artificial-intelligence")

        primary, secondary = classify_story(
            "Military drone squadron tested with AI coordination",
            "autonomous drone swarm flight test",
        )
        self.assertEqual(primary, "defence-technology")

        # Technology finance requires technology context.
        primary, secondary = classify_story(
            "Semiconductor earnings: chipmaker beats forecasts",
            "technology earnings results",
        )
        self.assertEqual(primary, "semiconductors-hardware")
        self.assertIn("technology-finance", secondary)
        primary, _ = classify_story(
            "Company reports earnings", "general business results"
        )
        self.assertEqual(primary, "other-technology")

        # Generic military/government stories do not classify as defence-tech.
        primary, _ = classify_story(
            "Government announces military parade", "national ceremony funding"
        )
        self.assertEqual(primary, "other-technology")
        primary, _ = classify_story(
            "Army awards contract for drone systems", "defense drone program"
        )
        self.assertEqual(primary, "defence-technology")

        # Unknown companies qualify through event vocabulary.
        primary, secondary = classify_story(
            "Novabio gene editing therapy enters trials",
            "CRISPR clinical trial results",
        )
        self.assertEqual(primary, "biotechnology-medtech")

        # Publisher-context hints classify vertical-source stories.
        primary, _ = classify_story(
            "Pentagon updates procurement rules",
            "policy announcement",
            source="Defense News",
        )
        self.assertEqual(primary, "defence-technology")
        primary, _ = classify_story(
            "New therapy shows promise in early study",
            "preliminary results",
            source="STAT News",
        )
        self.assertEqual(primary, "biotechnology-medtech")

        # Region attribution: source first, then title markers.
        self.assertEqual(classify_region("TechNode", "Chip startup news"), "China")
        self.assertEqual(
            classify_region("Hugging Face", "model x"), "Global (model discovery)"
        )
        self.assertEqual(
            classify_region("Random Blog", "DeepSeek model launch"), "China"
        )
        self.assertEqual(
            classify_region("Random Blog", "Local weather"), "Global / unspecified"
        )

    def test_generic_terms_do_not_qualify_stories(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        self.assertLess(
            score_story(
                "Government announces funding for research program",
                "investment research breakthrough funding",
                None,
                now,
            ),
            10,
        )
        self.assertLess(
            score_story(
                "Military announces launch of training program",
                "government funding investment",
                None,
                now,
            ),
            10,
        )
        self.assertLess(
            score_story(
                "Company shares rise after investment news",
                "stock market funding round",
                None,
                now,
            ),
            10,
        )

    def test_diversity_order_demotes_dominant_category_but_exempts_breaking(self):
        from src.pipeline import _diversity_adjusted_order

        now = datetime.now(UTC)
        published = (now - timedelta(minutes=30)).isoformat()

        def ordered(candidates, history):
            return _diversity_adjusted_order(
                candidates,
                history,
                now,
                breaking_min_score=28,
                breaking_max_age_hours=3.0,
                breaking_min_independent_sources=2,
                diversity_window=12,
                diversity_max_share=0.5,
                diversity_penalty=12,
            )

        ai_history = {
            "posts": [{"category": "artificial-intelligence", "title": "Old AI story"}]
            * 10
        }
        ai_story = Story(
            "OpenAI launches reasoning model",
            "https://a.example/1",
            "Source A",
            published,
            "",
            40,
            category="artificial-intelligence",
        )
        quantum_story = Story(
            "Quantum computing advances error correction",
            "https://b.example/2",
            "Source B",
            published,
            "qubit progress",
            30,
            category="quantum-computing",
        )
        result = ordered([ai_story, quantum_story], ai_history)
        self.assertEqual(
            [s.title for s in result], [quantum_story.title, ai_story.title]
        )

        cyber_history = {
            "posts": [{"category": "cybersecurity-privacy", "title": "Old cyber story"}]
            * 10
        }
        regular_cyber = Story(
            "Cybersecurity company reports quarterly growth",
            "https://c.example/3",
            "Source C",
            published,
            "",
            35,
            category="cybersecurity-privacy",
        )
        breaking_cyber = Story(
            "Emergency patch issued for major cyberattack",
            "https://d.example/4",
            "Source D",
            published,
            "",
            30,
            category="cybersecurity-privacy",
        )
        result = ordered([regular_cyber, breaking_cyber], cyber_history)
        self.assertEqual(
            [s.title for s in result], [breaking_cyber.title, regular_cyber.title]
        )

    def test_conditional_fetch_304_skips_parsing_and_200_sends_etag(self):
        from types import SimpleNamespace

        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        cutoff = now - timedelta(hours=24)
        seen_kwargs: dict = {}

        def fake_parse_changed(url, **kwargs):
            seen_kwargs.update(kwargs)
            return SimpleNamespace(
                feed={"title": "Test Feed"},
                bozo=False,
                status=200,
                etag='"v2"',
                headers={
                    "ETag": '"v2"',
                    "Last-Modified": "Sun, 29 Nov 2026 11:00:00 GMT",
                },
                entries=[
                    {
                        "title": "OpenAI launches reasoning model",
                        "link": "https://example.com/story",
                        "summary": "summary text",
                        "published_parsed": (2026, 11, 29, 11, 30, 0, 6, 333, -1),
                    }
                ],
            )

        result, stories, poll_info = _collect_one_feed(
            "https://example.com/feed",
            now,
            cutoff,
            state_entry={"etag": '"v1"'},
            parse_fn=fake_parse_changed,
        )
        self.assertEqual(seen_kwargs.get("etag"), '"v1"')
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(stories), 1)
        self.assertEqual(poll_info["outcome"], "changed")
        self.assertEqual(poll_info["etag"], '"v2"')

        def fake_parse_304(url, **kwargs):
            return SimpleNamespace(
                feed={"title": "Test Feed"},
                bozo=False,
                status=304,
                etag='"v2"',
                headers={"ETag": '"v2"'},
                entries=[],
            )

        result304, stories304, poll304 = _collect_one_feed(
            "https://example.com/feed",
            now,
            cutoff,
            state_entry={"etag": '"v2"'},
            parse_fn=fake_parse_304,
        )
        self.assertEqual(result304["status"], "unchanged")
        self.assertEqual(stories304, [])
        self.assertEqual(poll304["outcome"], "unchanged")

    def test_conditional_fetch_error_respects_retry_after(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)

        class FakeHTTPError(Exception):
            def __init__(self, *args: object) -> None:
                super().__init__(*args)
                self.headers = {"Retry-After": "120"}

        def fake_parse_error(url, **kwargs):
            raise FakeHTTPError("429 too many")

        _, _, poll_info = _collect_one_feed(
            "https://example.com/feed",
            now,
            now - timedelta(hours=24),
            parse_fn=fake_parse_error,
        )
        self.assertEqual(poll_info["outcome"], "error")
        self.assertEqual(poll_info["retry_after_seconds"], 120)

    def test_adaptive_polling_intervals_and_retry_after(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        self.assertEqual(parse_retry_after("120", now), 120)
        future = (now + timedelta(minutes=30)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        self.assertEqual(parse_retry_after(future, now), 1800)

        entry = record_result({}, "changed", now, etag='"e1"')
        self.assertEqual(entry["next_poll_at"], "2026-11-29T12:05:00+00:00")
        self.assertFalse(is_due(entry, now + timedelta(minutes=4)))
        self.assertTrue(is_due(entry, now + timedelta(minutes=5)))

        quiet = {"last_changed_at": (now - timedelta(hours=12)).isoformat()}
        self.assertEqual(poll_interval_minutes(quiet, False, now), 30)
        stale = {"last_changed_at": (now - timedelta(days=3)).isoformat()}
        self.assertEqual(poll_interval_minutes(stale, False, now), 60)

        errored = record_result({}, "error", now, retry_after_seconds=7200)
        self.assertEqual(errored["consecutive_errors"], 1)
        self.assertEqual(errored["next_poll_at"], "2026-11-29T14:00:00+00:00")

    def test_poll_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "poll_state.json"
            state = {"https://example.com/feed": {"etag": '"x"', "requests_total": 3}}
            save_poll_state(state, path)
            self.assertEqual(
                load_poll_state(path)["https://example.com/feed"]["etag"], '"x"'
            )
            self.assertEqual(load_poll_state(Path(tmp) / "missing.json"), {})

    def test_pending_queue_corroboration_ai_cache_and_claim(self):
        now = datetime.now(UTC)
        published = (now - timedelta(minutes=30)).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            store = PendingStore(Path(tmp) / "pending.json")
            s1 = Story(
                "OpenAI launches reasoning model globally",
                "https://a.example/story",
                "TechCrunch",
                published,
                "summary one",
                35,
                image_url="https://a.example/first.jpg",
            )
            s2 = Story(
                "OpenAI launches reasoning model globally today",
                "https://b.example/story",
                "The Verge",
                published,
                "summary two",
                36,
                image_url="https://b.example/second.jpg",
            )
            _pool = store.upsert_stories([s1, s2], now, min_score=18)
            self.assertEqual(store.pending_count(), 1)  # merged, not duplicated
            record = store.get(s1.link)
            self.assertIsNotNone(record)
            self.assertEqual(len(record["sources"]), 2)
            self.assertEqual(record["image_url"], s1.image_url)
            self.assertEqual(record["summary"], s1.summary)
            self.assertTrue(record["corroborated_at"])
            self.assertTrue(s1.first_seen_at)

            approved_caption = "OpenAI launched a new reasoning model with improved performance today.\n\n#AI #TechNews"
            store.mark_ai_evaluated(s1, "approved", "ok", approved_caption, now)
            cached = store.cached_ai_result(s1)
            self.assertIsNotNone(cached)
            self.assertEqual(cached[1], "approved")
            changed = Story(
                s1.title,
                s1.link,
                s1.source,
                s1.published,
                "materially different summary",
                35,
            )
            self.assertIsNone(store.cached_ai_result(changed))
            self.assertNotEqual(content_hash(s1), content_hash(changed))

            self.assertTrue(store.claim(s1.link, "run-1", now))
            self.assertFalse(store.claim(s1.link, "run-2", now))  # already claimed
            store.mark_published(s1.link, "123_post", now)
            self.assertFalse(store.claim(s1.link, "run-3", now))
            self.assertEqual(store.pending_count(), 0)

            store.save()
            reloaded = PendingStore(Path(tmp) / "pending.json")
            self.assertEqual(reloaded.get(s1.link)["status"], "published")

    def test_pending_prune_removes_stale_pending(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as tmp:
            store = PendingStore(Path(tmp) / "pending.json")
            story = Story(
                "Old story",
                "https://a.example/old",
                "Src",
                (now - timedelta(days=5)).isoformat(),
                "",
                30,
            )
            store.upsert_stories([story], now - timedelta(hours=100), min_score=18)
            self.assertEqual(store.pending_count(), 1)
            self.assertEqual(store.prune(now), 1)
            self.assertEqual(store.pending_count(), 0)

    def test_metrics_latency_percentiles_and_cache_rate(self):
        self.assertEqual(percentile([60, 120, 180, 240], 50), 150)
        self.assertAlmostEqual(percentile([60, 120, 180, 240], 95), 231, places=1)
        records = [
            {
                "published": "2026-11-29T10:00:00+00:00",
                "first_seen_at": "2026-11-29T10:01:00+00:00",
                "posted_at": "2026-11-29T10:03:00+00:00",
                "breaking_reason": "breaking_strong",
            },
            {
                "published": "2026-11-29T10:00:00+00:00",
                "first_seen_at": "2026-11-29T10:03:00+00:00",
                "posted_at": "",
                "breaking_reason": "",
            },
        ]
        poll_state = {
            "https://example.com/feed": {
                "requests_total": 10,
                "not_modified_total": 8,
                "changes_total": 2,
            }
        }
        metrics = build_metrics(
            records, poll_state, {"ai_cache_hits": 3, "ai_calls": 5}
        )
        self.assertEqual(metrics["discovery_latency"]["count"], 2)
        self.assertEqual(metrics["discovery_latency"]["median_seconds"], 120)
        self.assertEqual(
            metrics["publication_to_facebook_latency"]["median_seconds"], 180
        )
        self.assertEqual(metrics["breaking_candidates_detected"], 1)
        self.assertEqual(metrics["overall_cache_hit_rate"], 0.8)
        self.assertEqual(metrics["ai_requests_saved"], 3)

    def test_workflow_structure_discovery_and_concurrency(self):
        root = Path(__file__).resolve().parents[1]
        discover = (root / ".github/workflows/discover.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch", discover)
        self.assertIn("group: tech-brief-collector", discover)
        self.assertIn("--publish-pending", discover)
        self.assertIn(
            "breaking_count: ${{ steps.run.outputs.breaking_count }}", discover
        )
        self.assertIn("actions/cache@v4", discover)
        self.assertIn("DISCOVERY_ONLY", discover)
        collect = (root / ".github/workflows/collect-news.yml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn(
            '- cron: "17 */2 * * *"', collect
        )  # schedule removed (private-repo minutes)

    def test_parse_ai_response_accepts_valid_json_and_sanitizes_em_dash(self):
        raw = json.dumps(
            {
                "approved": True,
                "reason": "Reputable primary announcement",
                "caption": "AI Update — OpenAI released a new developer tool today with faster latency and lower costs.\n\n#AI #TechNews",
            }
        )
        approved, caption, reason = parse_ai_response(raw)
        self.assertTrue(approved)
        self.assertNotIn("\u2014", caption)
        self.assertEqual(reason, "Reputable primary announcement")

    def test_parse_ai_response_rejects_unapproved_or_invalid(self):
        rejected = json.dumps(
            {"approved": False, "reason": "Unverified rumor", "caption": ""}
        )
        approved, caption, reason = parse_ai_response(rejected)
        self.assertFalse(approved)
        self.assertIsNone(caption)
        self.assertEqual(reason, "Unverified rumor")

        bad_ok, bad_caption, _ = parse_ai_response("not json")
        self.assertFalse(bad_ok)
        self.assertIsNone(bad_caption)

    def test_history_roundtrip_and_pruning(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "posted_history.json"
            save_history(
                {
                    "last_posted_at": now.isoformat(),
                    "posts": [
                        {
                            "url": "https://old.example",
                            "title": "Old",
                            "posted_at": (now - timedelta(days=30)).isoformat(),
                        },
                        {
                            "url": "https://recent.example",
                            "title": "Recent",
                            "posted_at": (now - timedelta(days=1)).isoformat(),
                        },
                    ],
                },
                path=path,
            )
            loaded = load_history(path=path, retention_days=14)
            self.assertEqual(len(loaded["posts"]), 1)
            self.assertEqual(loaded["posts"][0]["url"], "https://recent.example")

    def test_publish_to_facebook_uses_bearer_header_and_blocks_unapproved(self):
        unapproved = Story(
            "Title",
            "https://a.example",
            "Src",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            ai_caption="Draft",
            ai_status="skipped_no_api_key",
        )
        ok, post_id, status = publish_to_facebook(unapproved, "123", "secret-token")
        self.assertFalse(ok)
        self.assertIsNone(post_id)
        self.assertEqual(status, "skipped_unapproved_caption")

        approved = Story(
            "Title",
            "https://a.example",
            "Src",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            ai_caption="Valid caption for Facebook.",
            ai_status="approved",
        )
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse(
                    {"access_token": "page-token-xyz", "id": "123"}
                )
            if req.get_method() == "GET":
                # og:image probe of the article page: no meta tags -> no image.
                return _FakeHTTPResponse({"id": "123"})
            return _FakeHTTPResponse({"id": "123_456"})

        with (
            patch.dict(os.environ, {"FB_POST_MODE": "link"}),
            patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, post_id, status = publish_to_facebook(approved, "123", "system-token")

        self.assertTrue(ok)
        self.assertEqual(post_id, "123_456")
        self.assertEqual(status, "published_link")
        post_requests = [r for r in captured_requests if r.get_method() == "POST"]
        self.assertEqual(len(post_requests), 1)
        self.assertTrue(post_requests[0].full_url.endswith("/feed"))
        self.assertEqual(
            post_requests[0].get_header("Authorization"), "Bearer page-token-xyz"
        )
        self.assertNotIn("token", post_requests[0].full_url.lower())

    def test_publish_to_facebook_photo_uploads_image_with_hashtags_and_credit(self):
        from PIL import Image

        photo = io.BytesIO()
        Image.new("RGB", (900, 600), "navy").save(photo, "JPEG")
        story = Story(
            "Title",
            "https://a.example/story",
            "TechCrunch",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            ai_caption="A valid caption about the launch today.",
            ai_status="approved",
            image_url="https://a.example/file.jpg",
        )
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            return _FakeHTTPResponse({"id": "123_photo"})

        with (
            patch.dict(
                os.environ,
                {"FB_POST_MODE": "photo", "FB_PHOTO_DOMAINS": "a.example"},
                clear=True,
            ),
            patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, post_id, status = publish_to_facebook(
                story,
                "123",
                "system-token",
                image_bytes=photo.getvalue(),
                image_content_type="image/jpeg",
            )

        self.assertTrue(ok)
        self.assertEqual(post_id, "123_photo")
        self.assertEqual(status, "published_photo")
        post_request = captured_requests[-1]
        self.assertTrue(post_request.full_url.endswith("/photos"))
        self.assertIn("multipart/form-data", post_request.get_header("Content-type"))
        body = post_request.data
        self.assertIn(b'name="source"; filename="image.jpg"', body)
        self.assertNotIn(photo.getvalue(), body)
        with Image.open(io.BytesIO(body[body.index(b"\xff\xd8\xff") :])) as rendered:
            self.assertEqual(rendered.size, (900, 600))
        self.assertIn(b"Source: https://a.example/story", body)
        self.assertIn(b"#TechNews #Technology", body)
        self.assertIn(b"Image credit: TechCrunch", body)
        self.assertEqual(
            post_request.get_header("Authorization"), "Bearer page-token-xyz"
        )
        self.assertNotIn("token", post_request.full_url.lower())

    def test_photo_post_uses_gemini_lead_or_falls_back_to_link(self):
        from PIL import Image

        urls = ["https://img.example/rss.png", "https://img.example/hero.png"]
        images = {}
        for url, color in zip(urls, ("red", "blue"), strict=True):
            with io.BytesIO() as output:
                Image.new("RGB", (640, 320), color).save(
                    output, "PNG", compress_level=0
                )
                images[url] = (output.getvalue(), "image/png")

        for model_reply, expected in (("2", urls[1]), ("99", None)):
            story = Story(
                "A new developer tool",
                "https://example.com/tool",
                "TechCrunch",
                "2026-11-29T10:00:00+00:00",
                "A new release.",
                25,
                image_url=urls[0],
                ai_caption="A valid caption about the launch today.",
                ai_status="approved",
            )
            model_response = _FakeHTTPResponse(
                {"choices": [{"message": {"content": model_reply}}]}
            )
            with (
                self.subTest(model_reply=model_reply),
                patch.dict(
                    os.environ,
                    {
                        "FB_POST_MODE": "photo",
                        "FB_PHOTO_DOMAINS": "example.com,img.example",
                        "FB_MAX_POST_IMAGES": "5",
                        "GEMINI_PICK_IMAGE": "true",
                        "GEMINI_API_KEY": "gemini-key",
                        "GEMINI_MODEL": "gemini-3.1-flash-lite",
                    },
                    clear=True,
                ),
                patch("src.publisher.fetch_og_image", return_value=urls[1]),
                patch("src.publisher.download_image", side_effect=images.__getitem__),
                patch(
                    "src.ai.urllib.request.urlopen", return_value=model_response
                ) as vision,
                patch("src.publisher.resolve_page_token", return_value="page-token"),
                patch(
                    "src.publisher._fb_post", return_value=(True, "post", "ok")
                ) as post,
            ):
                self.assertEqual(
                    publish_to_facebook(story, "123", "token"),
                    (True, "post", "published_photo" if expected else "published_link"),
                )
                self.assertEqual(story.image_url, expected)
                self.assertEqual(post.call_count, 1)
                self.assertEqual(story.layout, "photo" if expected else "link")
                if expected:
                    self.assertEqual(
                        story.image_hash, image_sha256(images[expected][0])
                    )
                    body = post.call_args.args[1]
                    with Image.open(
                        io.BytesIO(body[body.index(b"\xff\xd8\xff") :])
                    ) as rendered:
                        self.assertEqual(rendered.size, (640, 320))
                        self.assertGreater(rendered.getpixel((320, 160))[2], 240)
                vision.assert_called_once()
                request = vision.call_args.args[0]
                content = json.loads(request.data)["messages"][1]["content"]
                previews = [
                    part["image_url"]["url"]
                    for part in content
                    if part["type"] == "image_url"
                ]
                self.assertEqual(len(previews), 2)
                for preview in previews:
                    self.assertTrue(preview.startswith("data:image/jpeg;base64,"))
                    with Image.open(
                        io.BytesIO(base64.b64decode(preview.split(",", 1)[1]))
                    ) as image:
                        self.assertEqual(image.size, (512, 256))

    def test_should_publish_story_modes(self):
        url = "https://img.example/x.jpg"
        self.assertTrue(should_publish_story("all", False, url))
        self.assertTrue(should_publish_story("all", True, url))
        self.assertTrue(should_publish_story("breaking", True, url))
        self.assertFalse(should_publish_story("breaking", False, url))
        self.assertFalse(should_publish_story("off", True, url))
        self.assertFalse(should_publish_story("all", True, None))
        self.assertFalse(should_publish_story("all", True, ""))
        self.assertTrue(should_publish_story(" ALL ", False, url))
        self.assertFalse(should_publish_story("garbage", True, url))

    @patch.dict(os.environ, {"FB_POST_MODE": "card"})
    def test_publish_photo_story_uploads_unpublished_then_publishes(self):
        story = Story(
            "Big launch today",
            "https://a.example/s",
            "Src",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            image_url="https://img.example/story.jpg",
        )
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            if req.full_url.endswith("/photo_stories"):
                return _FakeHTTPResponse({"success": True, "post_id": 1234})
            return _FakeHTTPResponse({"id": "photo_9"})

        with (
            patch(
                "src.publisher.story_image_bytes",
                return_value=(None, None),
            ),
            patch("src.publisher.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, story_id, status = publish_photo_story(story, "123", "system-token")

        self.assertTrue(ok)
        self.assertEqual(story_id, "1234")
        self.assertEqual(status, "published_story")
        post_requests = [r for r in captured_requests if r.get_method() == "POST"]
        self.assertEqual(len(post_requests), 2)
        self.assertTrue(post_requests[0].full_url.endswith("/photos"))
        self.assertIn(b'name="published"', post_requests[0].data)
        self.assertIn(b"false", post_requests[0].data)
        self.assertTrue(post_requests[1].full_url.endswith("/photo_stories"))
        form = urllib.parse.parse_qs(post_requests[1].data.decode("utf-8"))
        self.assertEqual(form, {"photo_id": ["photo_9"]})
        for post_request in post_requests:
            self.assertEqual(
                post_request.get_header("Authorization"), "Bearer page-token-xyz"
            )
            self.assertNotIn("token", post_request.full_url.lower())

    @patch.dict(os.environ, {"FB_POST_MODE": "card"})
    def test_publish_photo_story_failure_returns_status_without_raising(self):
        story = Story(
            "Big launch today",
            "https://a.example/s",
            "Src",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            image_url="https://img.example/story.jpg",
        )

        def fake_urlopen(req, timeout=30):
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            if req.full_url.endswith("/photo_stories"):
                raise urllib.error.HTTPError(
                    req.full_url,
                    403,
                    "Forbidden",
                    {},
                    io.BytesIO(b'{"error": {"message": "no story permission"}}'),
                )
            return _FakeHTTPResponse({"id": "photo_9"})

        with (
            patch(
                "src.publisher.story_image_bytes",
                return_value=(None, None),
            ),
            patch("src.publisher.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, story_id, status = publish_photo_story(story, "123", "system-token")

        self.assertFalse(ok)
        self.assertIsNone(story_id)
        self.assertTrue(status.startswith("fb_http_403"))
        self.assertIn("no story permission", status)

    @patch.dict(os.environ, {"FB_POST_MODE": "card"})
    def test_publish_photo_story_upload_failure_skips_publish(self):
        story = Story(
            "Big launch today",
            "https://a.example/s",
            "Src",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            image_url="https://img.example/story.jpg",
        )
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "Forbidden",
                {},
                io.BytesIO(b'{"error": {"message": "upload denied"}}'),
            )

        with (
            patch(
                "src.publisher.story_image_bytes",
                return_value=(None, None),
            ),
            patch("src.publisher.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, story_id, status = publish_photo_story(story, "123", "system-token")

        self.assertFalse(ok)
        self.assertIsNone(story_id)
        self.assertTrue(status.startswith("fb_http_403"))
        self.assertFalse(
            any(r.full_url.endswith("/photo_stories") for r in captured_requests)
        )

    def test_pipeline_publishes_story_for_every_approved_post(self):
        story = Story(
            "NVIDIA announces new GPU",
            "https://a.example/gpu",
            "Src",
            datetime.now(UTC).isoformat(),
            "Specs details",
            14,
            image_url="https://img.example/gpu.jpg",
        )
        history = {"last_posted_at": None, "posts": []}

        with (
            patch(
                "src.pipeline.generate_ai_caption",
                return_value=("Caption text.", "approved", "ok"),
            ),
            patch(
                "src.pipeline.publish_to_facebook",
                return_value=(True, "123_999", "published_photo"),
            ),
            patch(
                "src.pipeline.publish_photo_story",
                return_value=(True, "story_777", "published_story"),
            ),
        ):
            evaluated, summary = select_and_publish(
                stories=[story],
                history=history,
                auto_post=True,
                min_post_score=6,
                min_hours_between_posts=4,
                max_posts_per_run=1,
                max_ai_candidates=5,
                page_id="123",
                fb_token="tok",
                graph_version="v21.0",
                story_mode="all",
            )

        self.assertEqual(summary["posts_published"], 1)
        self.assertEqual(summary["stories_published"], 1)
        self.assertIs(evaluated[0], story)
        self.assertEqual(story.story_post_id, "story_777")
        self.assertEqual(history["posts"][0]["story_status"], "published_story")
        self.assertEqual(history["posts"][0]["story_post_id"], "story_777")

    def test_pipeline_story_failure_does_not_fail_feed_post(self):
        story = Story(
            "NVIDIA announces new GPU",
            "https://a.example/gpu",
            "Src",
            datetime.now(UTC).isoformat(),
            "Specs details",
            14,
            image_url="https://img.example/gpu.jpg",
        )
        history = {"last_posted_at": None, "posts": []}

        with (
            patch(
                "src.pipeline.generate_ai_caption",
                return_value=("Caption text.", "approved", "ok"),
            ),
            patch(
                "src.pipeline.publish_to_facebook",
                return_value=(True, "123_999", "published_photo"),
            ),
            patch(
                "src.pipeline.publish_photo_story",
                return_value=(False, None, "fb_http_403: denied"),
            ),
        ):
            evaluated, summary = select_and_publish(
                stories=[story],
                history=history,
                auto_post=True,
                min_post_score=6,
                min_hours_between_posts=4,
                max_posts_per_run=1,
                max_ai_candidates=5,
                page_id="123",
                fb_token="tok",
                graph_version="v21.0",
                story_mode="all",
            )

        self.assertEqual(summary["posts_published"], 1)
        self.assertEqual(summary["stories_published"], 0)
        self.assertIs(evaluated[0], story)
        self.assertEqual(story.post_status, "published_photo")
        self.assertEqual(story.story_status, "fb_http_403: denied")
        self.assertIsNone(story.story_post_id)

    def test_publish_falls_back_to_link_when_no_image_available(self):
        story = Story(
            "Title",
            "https://a.example/story",
            "Src",
            "2026-11-29T10:00:00+00:00",
            "Sum",
            10,
            ai_caption="Valid caption for Facebook.\n\n#AI",
            ai_status="approved",
        )
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            return _FakeHTTPResponse({"id": "123_999"})

        with (
            patch.dict(os.environ, {"FB_POST_MODE": "photo"}),
            patch("src.publisher.story_image_bytes", return_value=(None, None)),
            patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, _post_id, status = publish_to_facebook(story, "123", "system-token")

        self.assertTrue(ok)
        self.assertEqual(status, "published_link")
        post_request = captured_requests[-1]
        self.assertTrue(post_request.full_url.endswith("/feed"))

    def test_fetch_og_image_resolves_relative_url(self):
        html_bytes = b'<html><head><meta property="og:image" content="/img/story.jpg"></head></html>'

        def fake_urlopen(req, timeout=20):
            return _FakeBytesResponse(html_bytes, "text/html")

        with patch("src.publisher._photo_client.open", side_effect=fake_urlopen):
            self.assertEqual(
                fetch_og_image("https://example.com/news/story"),
                "https://example.com/img/story.jpg",
            )

    def test_download_image_validates_type_and_uses_magic_bytes(self):
        jpeg = b"\xff\xd8\xff\xe0data"
        with patch(
            "src.publisher._photo_client.open",
            return_value=_FakeBytesResponse(jpeg, "application/octet-stream"),
        ):
            data, content_type = download_image("https://img.example/x")
        self.assertEqual(data, jpeg)
        self.assertEqual(content_type, "image/jpeg")

        with patch(
            "src.publisher._photo_client.open",
            return_value=_FakeBytesResponse(b"<html>nope</html>", "text/html"),
        ):
            self.assertEqual(download_image("https://img.example/x"), (None, None))

    def test_ensure_hashtags_and_encode_multipart(self):
        self.assertTrue(
            ensure_hashtags("Hello world").endswith("#TechNews #Technology")
        )
        self.assertEqual(ensure_hashtags("Hello #AI"), "Hello #AI")

        body, content_type = encode_multipart("cap", b"\xff\xd8\xffx", "image/jpeg")
        self.assertIn(b"------TechBrief", body)
        self.assertIn(b'name="source"; filename="image.jpg"', body)
        self.assertTrue(body.rstrip().endswith(b"--"))
        self.assertIn("boundary=", content_type)

    def test_select_and_publish_skips_rejected_and_publishes_next(self):
        s1 = Story(
            "Deal: 50% off laptop",
            "https://a.example/deal",
            "Src",
            datetime.now(UTC).isoformat(),
            "Buy now",
            15,
        )
        s2 = Story(
            "NVIDIA announces new GPU",
            "https://a.example/gpu",
            "Src",
            datetime.now(UTC).isoformat(),
            "Specs details",
            14,
        )
        history = {"last_posted_at": None, "posts": []}

        ai_results = [
            (None, "rejected_by_ai", "Shopping deal"),
            (
                "NVIDIA unveiled its new GPU today with upgraded memory bandwidth.\n\n#NVIDIA #GPU",
                "approved",
                "Primary announcement",
            ),
        ]
        with (
            patch("src.pipeline.generate_ai_caption", side_effect=ai_results),
            patch(
                "src.pipeline.publish_to_facebook",
                return_value=(True, "123_999", "published"),
            ),
        ):
            evaluated, summary = select_and_publish(
                stories=[s1, s2],
                story_mode="off",
                history=history,
                auto_post=True,
                min_post_score=6,
                min_hours_between_posts=4,
                max_posts_per_run=1,
                max_ai_candidates=5,
                page_id="123",
                fb_token="tok",
                graph_version="v21.0",
            )

        self.assertEqual(summary["posts_published"], 1)
        self.assertEqual(evaluated[0].post_status, "skipped_rejected_by_ai")
        self.assertEqual(evaluated[1].post_status, "published")
        self.assertEqual(len(history["posts"]), 1)
        self.assertEqual(history["posts"][0]["post_id"], "123_999")
        self.assertEqual(history["posts"][0]["category"], "semiconductors-hardware")

    def test_load_dotenv_sets_missing_vars_without_overriding(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                '# comment\nNEW_VAR="hello"\nEXISTING_VAR=from_file\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"EXISTING_VAR": "from_shell"}, clear=False):
                os.environ.pop("NEW_VAR", None)
                load_dotenv(env_path)
                self.assertEqual(os.environ.get("NEW_VAR"), "hello")
                self.assertEqual(os.environ.get("EXISTING_VAR"), "from_shell")
                os.environ.pop("NEW_VAR", None)

    def test_generate_ai_caption_calls_openrouter_and_falls_back_on_error(self):
        story = Story(
            "OpenAI launches new tool",
            "https://example.com/tool",
            "TechCrunch",
            "2026-11-29T10:00:00+00:00",
            "OpenAI released a new developer tool today with lower latency.",
            12,
        )
        captured_urls = []

        def fake_urlopen(req, timeout=45):
            captured_urls.append(req.full_url)
            body = json.loads(req.data.decode("utf-8"))
            if body["model"] == "bad/model:free":
                raise urllib.error.HTTPError(
                    req.full_url,
                    503,
                    "Busy",
                    {},
                    io.BytesIO(b'{"error": {"message": "Busy"}}'),
                )
            return _FakeHTTPResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "approved": True,
                                        "reason": "Primary tech announcement",
                                        "caption": "OpenAI released a new developer tool today with lower latency for production apps.\n\n#OpenAI #TechNews",
                                    }
                                )
                            }
                        }
                    ]
                }
            )

        with (
            patch.dict(
                os.environ,
                {
                    "OPENROUTER_API_KEY": "or-key",
                    "OPENROUTER_MODEL": "bad/model:free,openrouter/free",
                },
                clear=True,
            ),
            patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            caption, status, reason = generate_ai_caption(story)

        self.assertEqual(status, "approved")
        self.assertEqual(reason, "Primary tech announcement")
        self.assertIn("#OpenAI", caption)
        self.assertEqual(
            captured_urls,
            [
                "https://openrouter.ai/api/v1/chat/completions",
                "https://openrouter.ai/api/v1/chat/completions",
            ],
        )

    def test_generate_ai_caption_uses_gemini_and_falls_back_only_on_failure(self):
        story = Story(
            "OpenAI launches new tool",
            "https://example.com/tool",
            "TechCrunch",
            "2026-11-29T10:00:00+00:00",
            "OpenAI released a new developer tool today with lower latency.",
            12,
        )
        caption = "OpenAI released a developer tool today with lower latency."
        approval = json.dumps(
            {"approved": True, "reason": "Announcement", "caption": caption}
        )
        refusal = '{"approved": false, "reason": "Rumor"}'
        approved = _FakeHTTPResponse({"choices": [{"message": {"content": approval}}]})
        rejected = _FakeHTTPResponse({"choices": [{"message": {"content": refusal}}]})
        rate_limit = urllib.error.HTTPError(
            "https://generativelanguage.googleapis.com",
            429,
            "Rate limit",
            {},
            io.BytesIO(),
        )
        for first_response, openrouter_key, expected_status, expected_calls in (
            (approved, "", "approved", 1),
            (rejected, "or-key", "rejected_by_ai", 1),
            (rate_limit, "or-key", "approved", 2),
        ):
            with (
                self.subTest(status=expected_status, calls=expected_calls),
                patch.dict(
                    os.environ,
                    {
                        "GEMINI_API_KEY": "gemini-key",
                        "GEMINI_MODEL": "gemini-3.1-flash-lite",
                        "OPENROUTER_API_KEY": openrouter_key,
                    },
                    clear=True,
                ),
                patch(
                    "src.ai.urllib.request.urlopen",
                    side_effect=[first_response, approved],
                ) as urlopen,
            ):
                result, status, _ = generate_ai_caption(story)
                self.assertEqual(status, expected_status)
                self.assertEqual(urlopen.call_count, expected_calls)
                gemini_request = urlopen.call_args_list[0].args[0]
                self.assertEqual(
                    gemini_request.full_url,
                    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                )
                self.assertEqual(
                    gemini_request.get_header("Authorization"), "Bearer gemini-key"
                )
                self.assertEqual(
                    json.loads(gemini_request.data)["model"], "gemini-3.1-flash-lite"
                )
                if expected_calls == 2:
                    router_request = urlopen.call_args_list[1].args[0]
                    self.assertEqual(
                        router_request.full_url,
                        "https://openrouter.ai/api/v1/chat/completions",
                    )
                    self.assertEqual(
                        router_request.get_header("Authorization"), "Bearer or-key"
                    )
                self.assertEqual(result, caption if status == "approved" else None)

    @patch.dict(os.environ, {"FB_PHOTO_DOMAINS": "technode.com"}, clear=True)
    def test_story_image_bytes_skips_reused_url_and_hash(self):
        from PIL import Image

        banner_bytes = b"\xff\xd8\xff\xe0technode-banner"
        photo = io.BytesIO()
        Image.new("RGB", (800, 600), "navy").save(photo, "JPEG")
        unique_bytes = photo.getvalue()
        banner_hash = image_sha256(banner_bytes)

        # 1. Reused URL skips downloading the feed image and falls back to og:image.
        story = Story(
            "TechNode news",
            "https://technode.com/article-2",
            "TechNode",
            "2026-12-23T10:00:00+00:00",
            "Sum",
            20,
            image_url="https://technode.com/old.jpg?utm_source=rss",
        )
        with (
            patch(
                "src.publisher.fetch_og_image",
                return_value="https://technode.com/unique.jpg",
            ),
            patch(
                "src.publisher.download_image",
                return_value=(unique_bytes, "image/jpeg"),
            ) as mock_dl,
        ):
            data, ctype = story_image_bytes(
                story, used_image_urls={"https://technode.com/old.jpg"}
            )
        self.assertEqual(data, unique_bytes)
        self.assertEqual(ctype, "image/jpeg")
        self.assertEqual(story.image_url, "https://technode.com/unique.jpg")
        self.assertEqual(story.image_hash, image_sha256(unique_bytes))
        mock_dl.assert_called_once_with("https://technode.com/unique.jpg")

        # 2. Same bytes from a different URL are rejected by SHA-256 hash.
        story2 = Story(
            "TechNode news 2",
            "https://technode.com/article-3",
            "TechNode",
            "2026-12-23T11:00:00+00:00",
            "Sum",
            20,
            image_url="https://technode.com/copy.jpg",
        )
        with (
            patch("src.publisher.fetch_og_image", return_value=None),
            patch(
                "src.publisher.download_image",
                return_value=(banner_bytes, "image/jpeg"),
            ),
        ):
            data2, ctype2 = story_image_bytes(story2, used_image_hashes={banner_hash})
        self.assertIsNone(data2)
        self.assertIsNone(ctype2)
        self.assertEqual(story2.image_hash, "")

    @patch.dict(os.environ, {"FB_PHOTO_DOMAINS": "example.com"}, clear=True)
    def test_rejects_publisher_banner_and_related_page_images(self):
        story = Story(
            "Iberia incident",
            "https://example.com/a",
            "News",
            "Unknown",
            "",
            20,
            image_url="https://example.com/TechNode-News-Feed-2026.jpg",
        )
        page = b"""<head><meta property="og:image" content="/ad-banner.png"></head>
            <body><img src="/bulldozers.png"><meta name="twitter:image" content="/other.jpg"></body>"""
        with (
            patch(
                "src.publisher._photo_client.open",
                return_value=_FakeBytesResponse(page),
            ),
            patch("src.publisher.download_image") as download,
        ):
            self.assertEqual(story_image_bytes(story), (None, None))
        download.assert_not_called()
        self.assertIsNone(story.image_url)

    @patch.dict(os.environ, {"FB_PHOTO_DOMAINS": "example.com"}, clear=True)
    @patch("src.publisher.fetch_og_image", return_value=None)
    def test_rejects_bad_small_and_visually_repeated_photos(self, _preview):
        from PIL import Image, ImageDraw

        photo = Image.new("RGB", (1200, 800), "white")
        ImageDraw.Draw(photo).ellipse((160, 100, 900, 660), fill="navy")

        def jpeg(size):
            out = io.BytesIO()
            photo.resize(size).save(out, "JPEG")
            return out.getvalue()

        first = Story(
            "A",
            "https://example.com/a",
            "News",
            "Unknown",
            "",
            20,
            image_url="https://example.com/one.jpg",
        )
        with patch(
            "src.publisher.download_image",
            return_value=(jpeg(photo.size), "image/jpeg"),
        ):
            self.assertIsNotNone(story_image_bytes(first)[0])
        self.assertIsNotNone(first.image_dhash)
        keys = recent_image_keys({"posts": [{"image_dhash": first.image_dhash}]})
        for data in (b"bad jpeg", jpeg((120, 80)), jpeg((900, 600))):
            other = Story(
                "B",
                "https://example.com/b",
                "News",
                "Unknown",
                "",
                20,
                image_url="https://example.com/two.jpg",
            )
            with patch(
                "src.publisher.download_image", return_value=(data, "image/jpeg")
            ):
                self.assertEqual(story_image_bytes(other, *keys), (None, None))

    def test_visual_veto_without_alternatives_shares_link_and_skips_story(self):
        from PIL import Image

        story = Story(
            "New chip",
            "https://example.com/chip",
            "News",
            "Unknown",
            "",
            20,
            image_url="https://example.com/lead.jpg",
            ai_status="approved",
            ai_caption="Chip news",
        )
        photo = io.BytesIO()
        Image.new("RGB", (800, 600), "navy").save(photo, "JPEG")
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_PICK_IMAGE": "true",
                    "FB_PHOTO_DOMAINS": "example.com",
                    "GEMINI_API_KEY": "test",
                    "GEMINI_MODEL": "test",
                },
                clear=True,
            ),
            patch(
                "src.publisher.download_image",
                return_value=(photo.getvalue(), "image/jpeg"),
            ) as download,
            patch("src.publisher.fetch_og_image", return_value=None),
            patch("src.publisher.commons_photos", return_value=[]),
            patch(
                "src.ai.urllib.request.urlopen",
                return_value=_FakeHTTPResponse(
                    {"choices": [{"message": {"content": "0"}}]}
                ),
            ) as vision,
            patch("src.publisher.resolve_page_token", return_value="token"),
            patch("src.publisher._fb_post", return_value=(True, "photo", "ok")) as post,
            patch(
                "src.publisher.render_feed_card", return_value=(b"card", "image/jpeg")
            ) as feed,
            patch(
                "src.publisher.render_story_card", return_value=(b"story", "image/jpeg")
            ) as vertical,
        ):
            _, _, story.post_status = publish_to_facebook(story, "123", "token")
            self.assertEqual(story.post_status, "published_link")
            self.assertEqual(
                publish_photo_story(story, "123", "token")[2], "skipped_no_image"
            )
        vision.assert_called_once()
        download.assert_called_once()
        feed.assert_not_called()
        vertical.assert_not_called()
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/feed"))
        self.assertNotIn(b"Image credit:", post.call_args_list[0].args[1])
        self.assertIsNone(story.image_url)

    @patch.dict(
        os.environ,
        {"GEMINI_PICK_IMAGE": "true", "GEMINI_API_KEY": "test", "GEMINI_MODEL": "test"},
        clear=True,
    )
    def test_commons_photo_without_publisher_permission_matches_preview_and_story(self):
        from PIL import Image

        from src.reports import _preview

        story = Story(
            "New robotic arm",
            "https://example.com/robot",
            "News",
            datetime.now(UTC).isoformat(),
            "",
            30,
            ai_status="approved",
            ai_caption="New robot arm",
            image_url="https://example.com/unlicensed.jpg",
            image_query="robot arm",
            story_status="dry_run_preview",
        )
        root = "https://upload.wikimedia.org/wikipedia/commons/"
        used, fresh = root + "a/ab/Old.jpg", root + "b/bc/Robot.jpg"
        page = "https://commons.wikimedia.org/wiki/File:Robot.jpg"
        history = {"posts": [{"image_url": used}]}
        photo = io.BytesIO()
        Image.new("RGB", (1000, 750), "navy").save(photo, "JPEG")
        with (
            patch("src.publisher.fetch_og_image") as article,
            patch(
                "src.publisher.commons_photos",
                return_value=[
                    (
                        used,
                        "https://commons.wikimedia.org/wiki/File:Old.jpg",
                        "Public domain",
                    ),
                    (fresh, page, "CC0"),
                ],
            ) as search,
            patch(
                "src.publisher.download_image",
                return_value=(photo.getvalue(), "image/jpeg"),
            ) as download,
            patch("src.publisher.pick_story_image", return_value=0) as review,
            patch("src.publisher.resolve_page_token", return_value="token"),
            patch("src.publisher._fb_post", return_value=(True, "id", "ok")) as post,
        ):
            preview = _preview([story], history, datetime.now(UTC))
            post.assert_not_called()
            self.assertIn(page, preview)
            _, _, story.post_status = publish_to_facebook(
                story, "123", "test", used_image_urls={used}
            )
            self.assertEqual(story.post_status, "published_photo")
            self.assertEqual(
                publish_photo_story(story, "123", "test")[2], "published_story"
            )
        article.assert_not_called()
        self.assertEqual(search.call_args.args, ("robot arm",))
        self.assertEqual(review.call_count, 2)
        self.assertEqual(review.call_args.kwargs["filenames"], ["Robot.jpg"])
        self.assertEqual([c.args[0] for c in download.call_args_list], [fresh] * 3)
        self.assertEqual(story.image_url, fresh)
        body = post.call_args_list[0].args[1]
        self.assertIn(b"Illustrative photo: Wikimedia Commons (CC0)", body)
        self.assertIn(page.encode(), body)
        self.assertNotIn(b"Image credit: News", body)
        jpg = body[body.index(b"\xff\xd8\xff") : body.index(b"\xff\xd9") + 2]
        self.assertIn(jpg, post.call_args_list[1].args[1])
        self.assertIn(base64.b64encode(jpg).decode(), preview)

    @patch.dict(os.environ, {}, clear=True)
    def test_no_visual_reviewer_means_no_commons_upload_or_default_card(self):
        from src.reports import _preview

        story = Story(
            "Robot arm",
            "https://example.com/arm",
            "News",
            "Unknown",
            "",
            25,
            ai_status="approved",
            ai_caption="Robot arm",
            story_status="dry_run_preview",
        )
        with patch("src.publisher.commons_photos") as search:
            preview = _preview([story], {}, datetime.now(UTC))
        search.assert_not_called()
        self.assertIn("Facebook generates the link preview", preview)
        self.assertNotIn("data:image/", preview)
        self.assertEqual(story.story_status, "skipped_no_image")

    @patch.dict(
        os.environ,
        {"GEMINI_PICK_IMAGE": "true", "GEMINI_API_KEY": "test", "GEMINI_MODEL": "test"},
        clear=True,
    )
    def test_commons_veto_skips_story_and_keeps_link_history_clean(self):
        from PIL import Image

        story = Story(
            "New industrial robot",
            "https://example.org/robot",
            "News",
            datetime.now(UTC).isoformat(),
            "",
            35,
        )
        photo = io.BytesIO()
        Image.new("RGB", (900, 600), "navy").save(photo, "JPEG")
        candidate = (
            "https://upload.wikimedia.org/wikipedia/commons/b/bc/Robot.jpg",
            "https://commons.wikimedia.org/wiki/File:Robot.jpg",
            "CC0",
        )
        history = {"posts": []}
        with (
            patch(
                "src.pipeline.generate_ai_caption",
                return_value=("Caption", "approved", "ok"),
            ),
            patch("src.publisher.commons_photos", return_value=[candidate]),
            patch(
                "src.publisher.download_image",
                return_value=(photo.getvalue(), "image/jpeg"),
            ),
            patch("src.publisher.pick_story_image", return_value=-1) as review,
            patch("src.publisher.resolve_page_token", return_value="token"),
            patch("src.publisher._fb_post", return_value=(True, "id", "ok")) as post,
            patch("src.pipeline.publish_photo_story") as vertical,
        ):
            select_and_publish(
                [story], history, True, 20, 4, 1, 5, "123", "test", "v21.0"
            )
        review.assert_called_once()
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/feed"))
        vertical.assert_not_called()
        self.assertEqual(story.story_status, "skipped_no_image")
        self.assertEqual(history["posts"][0]["layout"], "link")
        self.assertEqual(recent_image_keys(history), (set(), set(), set()))

    def test_pipeline_records_image_key_and_passes_dedup_sets(self):
        story = Story(
            "New chip launched",
            "https://a.example/chip",
            "Src",
            datetime.now(UTC).isoformat(),
            "Specs",
            20,
            image_url="https://img.example/chip.jpg",
        )
        history = {
            "last_posted_at": None,
            "posts": [
                {
                    "url": "https://a.example/old",
                    "title": "Old unrelated story",
                    "source": "Other",
                    "image_url": "https://img.example/banner.jpg",
                    "image_hash": "deadbeef",
                }
            ],
        }
        seen_args: dict = {}

        def fake_fb(s, *args, **kwargs):
            seen_args["fb"] = kwargs
            s.image_hash = "cafebabe"
            s.image_dhash = 123456
            return True, "123_1", "published_photo"

        def fake_story(s, *args, **kwargs):
            seen_args["story"] = kwargs
            return True, "story_1", "published_story"

        with (
            patch(
                "src.pipeline.generate_ai_caption",
                return_value=("Caption.", "approved", "ok"),
            ),
            patch("src.pipeline.publish_to_facebook", side_effect=fake_fb),
            patch("src.pipeline.publish_photo_story", side_effect=fake_story),
        ):
            _, summary = select_and_publish(
                stories=[story],
                history=history,
                auto_post=True,
                min_post_score=6,
                min_hours_between_posts=4,
                max_posts_per_run=1,
                max_ai_candidates=5,
                page_id="123",
                fb_token="tok",
                graph_version="v21.0",
                story_mode="all",
            )

        self.assertEqual(summary["posts_published"], 1)
        self.assertIn(
            "https://img.example/banner.jpg", seen_args["fb"]["used_image_urls"]
        )
        self.assertIn("deadbeef", seen_args["fb"]["used_image_hashes"])
        self.assertEqual(
            history["posts"][-1]["image_url"], "https://img.example/chip.jpg"
        )
        self.assertEqual(history["posts"][-1]["image_hash"], "cafebabe")
        self.assertIn(123456, recent_image_keys(history)[2])

    @patch.dict(os.environ, {"FB_PHOTO_DOMAINS": "example.com"}, clear=True)
    def test_story_never_substitutes_changed_photo_at_same_url(self):
        story = Story(
            "New chip",
            "https://example.com/chip",
            "News",
            "Unknown",
            "",
            20,
            image_url="https://example.com/lead.jpg",
            image_hash=image_sha256(b"selected"),
            post_status="published_photo",
        )
        with (
            patch(
                "src.publisher.download_image",
                return_value=(b"replacement", "image/jpeg"),
            ),
            patch(
                "src.publisher.render_story_card", return_value=(b"card", "image/jpeg")
            ) as render,
            patch("src.publisher.resolve_page_token", return_value="token"),
            patch("src.publisher._fb_post", return_value=(True, "photo", "ok")),
        ):
            self.assertEqual(
                publish_photo_story(story, "123", "test")[2], "skipped_no_image"
            )
        render.assert_not_called()

    def test_pending_cache_cannot_bypass_freshness_or_consume_ai_slots(self):
        now = datetime.now(UTC)
        current = Story(
            "Cloud provider releases a security update",
            "https://a.example/new",
            "News",
            now.isoformat(),
            "",
            22,
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = PendingStore(Path(tmp) / "pending.json")
            for index, (title, hours) in enumerate(
                [
                    ("Best of 2026: Anthropic pauses billing change", 1),
                    ("Weekly roundup: Major cyberattack", 1),
                    ("New AI investment", 25),
                    ("Future announcement", -2),
                ]
            ):
                old = Story(
                    title,
                    f"https://a.example/{index}",
                    "News",
                    (now - timedelta(hours=hours)).isoformat(),
                    "",
                    50,
                )
                store.upsert_stories([old], now, 18)
                store.mark_ai_evaluated(
                    old, "approved", "ok", "Old cached caption", now
                )
                self.assertFalse(is_breaking_story(old, [old], now)[0])
            with (
                patch(
                    "src.pipeline.generate_ai_caption",
                    return_value=("New caption", "approved", "ok"),
                ) as ai,
                patch(
                    "src.pipeline.publish_to_facebook",
                    return_value=(True, "id", "published_photo"),
                ) as post,
            ):
                evaluated, _ = select_and_publish(
                    [current],
                    {},
                    True,
                    18,
                    0,
                    1,
                    1,
                    "123",
                    "test",
                    "v21.0",
                    pending_store=store,
                    story_mode="off",
                )
            self.assertEqual(evaluated, [current])
            ai.assert_called_once_with(current, ())
            self.assertIs(post.call_args.args[0], current)

    def test_new_coverage_forces_editorial_recheck_before_posting(self):
        now = datetime.now(UTC)
        story = Story(
            "Ant Group restrictions on Anthropic",
            "https://example.com/news",
            "News",
            now.isoformat(),
            "",
            40,
        )
        previous = "Chinese developers block Anthropic"
        history = {"posts": [{"title": previous, "posted_at": now.isoformat()}]}
        with tempfile.TemporaryDirectory() as tmp:
            store = PendingStore(Path(tmp) / "queue.json")
            store.upsert_stories([story], now, 18)
            store.mark_ai_evaluated(
                story, "approved", "ok", "Old caption", now - timedelta(minutes=5)
            )
            with (
                patch(
                    "src.pipeline.generate_ai_caption",
                    return_value=(None, "rejected_by_ai", "Repeated story"),
                ) as ai,
                patch("src.pipeline.publish_to_facebook") as post,
            ):
                select_and_publish(
                    [story],
                    history,
                    True,
                    18,
                    0,
                    1,
                    1,
                    "123",
                    "test",
                    "v21.0",
                    pending_store=store,
                )
            ai.assert_called_once_with(story, (previous,))
            post.assert_not_called()

    def test_render_story_card_outputs_vertical_jpeg(self):
        import io

        from PIL import Image

        from src.story_card import (
            CARD_HEIGHT,
            CARD_WIDTH,
            FEED_HEIGHT,
            FEED_WIDTH,
            render_feed_card,
            render_story_card,
        )

        story = Story(
            "Google launches Gemini 4 for everyday work and autonomous agents",
            "https://a.example/gemini-4",
            "The Verge",
            "2026-12-23T10:00:00+00:00",
            "The new model brings faster reasoning, lower latency, and native tool calling across workspace apps.",
            30,
        )
        # Without photo
        card_bytes, ctype = render_story_card(story, None)
        self.assertEqual(ctype, "image/jpeg")
        with Image.open(io.BytesIO(card_bytes)) as img:
            self.assertEqual(img.size, (CARD_WIDTH, CARD_HEIGHT))

        # With photo
        photo_buf = io.BytesIO()
        Image.new("RGB", (1200, 630), (30, 120, 220)).save(photo_buf, format="JPEG")
        card_with_photo, ctype2 = render_story_card(story, photo_buf.getvalue())
        self.assertEqual(ctype2, "image/jpeg")
        with Image.open(io.BytesIO(card_with_photo)) as img2:
            self.assertEqual(img2.size, (CARD_WIDTH, CARD_HEIGHT))

        # Feed card (4:5, no third-party image or clipped RSS summary)
        self.assertEqual((FEED_WIDTH, FEED_HEIGHT), (1080, 1350))
        story.source = "Latest News From Euronews | Euronews RSS"
        self.assertEqual(story.publisher_label, "Euronews")
        feed_bytes, feed_ctype = render_feed_card(story)
        story.summary = "different summary"
        self.assertEqual(render_feed_card(story)[0], feed_bytes)
        self.assertEqual(feed_ctype, "image/jpeg")
        with Image.open(io.BytesIO(feed_bytes)) as img3:
            self.assertEqual(img3.size, (FEED_WIDTH, FEED_HEIGHT))

    def test_balanced_text_keeps_amounts_and_versions_intact(self):
        from PIL import Image, ImageDraw

        from src.story_card import _load_font, _wrap_text

        draw = ImageDraw.Draw(Image.new("RGB", (1080, 1350)))
        font = _load_font(88, bold=True)
        self.assertEqual(font.getname()[0], "Space Grotesk")
        for text, phrase in (
            ("Company introduces Grok 4.5", "Grok 4.5"),
            ("Fund raises $10 billion in cash", "$10 billion"),
        ):
            lines = _wrap_text(draw, text, font, 948, 4)
            self.assertEqual(" ".join(lines), text)
            self.assertIn(phrase, "\n".join(lines))
            self.assertTrue(all(font.getlength(line) <= 948 for line in lines))
        self.assertFalse(_wrap_text(draw, "W" * 90, font, 948, 5))

    def test_editorial_designs_use_source_amounts_and_approved_copy(self):
        from src.story_card import editorial_layout, render_feed_card, render_story_card

        amount = "Chipmaker commits $10 billion to expansion"
        pair = "First plan: $20\nSecond plan: $30"
        comparison = "Monthly prices for two plans\n" + pair
        story = Story(
            "Chipmaker expansion",
            "https://example.com/",
            "Example",
            "Unknown",
            "",
            30,
            ai_status="approved",
        )
        for caption, source, expected in (
            (amount, amount, "number"),
            (amount, "up to $10 billion", "headline"),
            (amount, "C$10 billion", "headline"),
            (comparison, pair.replace("\n", "; "), "comparison"),
            (comparison, pair.replace("$30", "$300"), "headline"),
            (comparison, pair.replace("$30", "$30 billion"), "headline"),
            (comparison, pair.replace("$20", "$30"), "headline"),
        ):
            story.summary = source
            story.ai_caption = caption + "\n\n#Tech"
            self.assertEqual(editorial_layout(story), expected)
            if expected != "headline":
                self.assertTrue(render_feed_card(story)[0].startswith(b"\xff\xd8"))
                self.assertTrue(render_story_card(story)[0].startswith(b"\xff\xd8"))
        story.category = "cybersecurity-privacy"
        self.assertEqual(editorial_layout(story, True), "security")
        self.assertTrue(render_story_card(story)[0])
        story.category = "software-developer-tools"
        self.assertEqual(editorial_layout(story, True), "photo")
        self.assertTrue(render_feed_card(story)[0])
        story.ai_status = "rejected"
        story.title = "W" * 120
        with self.assertRaises(ValueError):
            render_feed_card(story)

    def test_photo_policy_requires_exact_hosts_and_respects_card_mode(self):
        from src.publisher import _PhotoRedirect

        for mode, hosts in (
            ("photo", ""),
            ("photo", "example.com"),
            ("card", "example.com,img.example.com"),
        ):
            story = Story(
                "New device",
                "https://example.com/news",
                "Source",
                "Unknown",
                "",
                30,
                image_url="https://img.example.com/device.jpg",
            )
            with (
                patch.dict(
                    os.environ,
                    {"FB_POST_MODE": mode, "FB_PHOTO_DOMAINS": hosts},
                    clear=True,
                ),
                patch("src.publisher.fetch_og_image", return_value=None),
                patch("src.publisher.download_image") as download,
            ):
                self.assertEqual(story_image_bytes(story), (None, None))
                self.assertIsNone(story.image_url)
                self.assertEqual(story.layout, "headline" if mode == "card" else "link")
                download.assert_not_called()
                self.assertIsNone(
                    _PhotoRedirect().redirect_request(
                        None, None, 302, "", {}, "https://example.com.evil.test/x"
                    )
                )

    @patch.dict(os.environ, {"FB_POST_MODE": "card"}, clear=True)
    def test_dry_run_preview_is_offline_escaped_and_matches_uploads(self):
        from src.reports import write_outputs
        from src.story_card import render_feed_card, render_story_card

        story = Story(
            "A new tool for developers",
            "https://example.com/story",
            "Example",
            datetime.now(UTC).isoformat(),
            "",
            30,
            ai_status="approved",
            ai_caption="A new tool for developers\nA short explanation.",
            category="artificial-intelligence",
        )
        rejected = Story(
            "<script>alert(1)</script>",
            "javascript:alert(1)",
            "Bad",
            "Unknown",
            "",
            10,
            ai_status="rejected",
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("src.reports.OUTPUT_DIR", Path(tmp)),
            patch("src.publisher._photo_client.open") as download,
            patch("src.publisher._fb_post") as post,
            patch(
                "src.pipeline.generate_ai_caption",
                return_value=(story.ai_caption, "approved", "Release"),
            ),
        ):
            evaluated, summary = select_and_publish(
                [story], {}, False, 20, 4, 1, 5, "", "", "v21.0"
            )
            self.assertEqual(story.story_status, "dry_run_preview")
            write_outputs([*evaluated, rejected], [], 5, summary)
            preview = (Path(tmp) / "preview.html").read_text(encoding="utf-8")
            self.assertIn("&lt;script&gt;", preview)
            self.assertNotIn("javascript:", preview)
            self.assertEqual(preview.count("data:image/jpeg;base64,"), 2)
            self.assertIn("#TechNews #Technology", preview)
            for render in (render_feed_card, render_story_card):
                self.assertIn(base64.b64encode(render(story)[0]).decode(), preview)
            download.assert_not_called()
            post.assert_not_called()

    @patch.dict(os.environ, {"FB_POST_MODE": "card"}, clear=True)
    def test_failed_design_never_posts_raw_photo(self):
        story = Story(
            "W" * 120,
            "https://example.com/a",
            "Source",
            "Unknown",
            "",
            30,
            ai_status="approved",
            ai_caption="Caption",
            image_url="https://example.com/photo.jpg",
        )
        with (
            patch("src.publisher.resolve_page_token", return_value="token"),
            patch(
                "src.publisher.story_image_bytes", return_value=(b"raw", "image/jpeg")
            ),
            patch("src.publisher._fb_post") as post,
        ):
            self.assertEqual(
                publish_to_facebook(story, "123", "test")[2], "feed_render_failed"
            )
            self.assertEqual(
                publish_photo_story(story, "123", "test")[2], "story_render_failed"
            )
            post.assert_not_called()

    def test_legacy_gallery_setting_cannot_publish_multiple_photos(self):
        story = Story(
            "Launch event roundup",
            "https://a.example/roundup",
            "TechCrunch",
            "2026-12-23T10:00:00+00:00",
            "Multiple photos from the event.",
            30,
            ai_caption="Event recap with multiple photos.",
            ai_status="approved",
        )
        from PIL import Image

        photo = io.BytesIO()
        Image.new("RGB", (800, 600), "navy").save(photo, "PNG", compress_level=0)
        story.image_url = "https://img.example/lead.png"
        with (
            patch.dict(
                os.environ,
                {
                    "FB_POST_MODE": "photo",
                    "FB_MAX_POST_IMAGES": "5",
                    "FB_PHOTO_DOMAINS": "a.example,img.example",
                },
                clear=True,
            ),
            patch(
                "src.publisher.fetch_og_image",
                return_value="https://img.example/other.png",
            ),
            patch(
                "src.publisher.download_image",
                return_value=(photo.getvalue(), "image/png"),
            ) as download,
            patch("src.publisher.resolve_page_token", return_value="token"),
            patch("src.publisher._fb_post", return_value=(True, "photo", "ok")) as post,
        ):
            self.assertEqual(
                publish_to_facebook(story, "123", "token"),
                (True, "photo", "published_photo"),
            )
        download.assert_called_once_with(story.image_url)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/photos"))
        self.assertNotIn(photo.getvalue(), post.call_args.args[1])
        self.assertEqual(story.image_hash, image_sha256(photo.getvalue()))


if __name__ == "__main__":
    unittest.main()
