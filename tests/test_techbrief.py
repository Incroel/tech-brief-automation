import io
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src.techbrief import (
    Story,
    can_post_now,
    clean_text,
    download_image,
    encode_multipart,
    ensure_hashtags,
    fetch_og_image,
    generate_ai_caption,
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
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + n]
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
        now = datetime.now(timezone.utc)
        ai_score = score_story("OpenAI announces a new AI model", "", now, now)
        generic_score = score_story("Company announces quarterly results", "", now, now)
        self.assertGreater(ai_score, generic_score)

    def test_keyword_matching_uses_word_boundaries(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(score_story("Inspection of metadata headers", "", None, now), 0)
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
        same_url = Story("Different headline", "https://example.com/openai-model/", "Src", "2026-11-29T12:00:00+00:00", "Summary", 10)
        similar_title = Story(
            "OpenAI launches its new reasoning model for developers worldwide",
            "https://other.example.org/story",
            "Other",
            "2026-11-29T12:00:00+00:00",
            "Summary",
            10,
        )
        distinct = Story("NVIDIA reveals next-gen data center GPU", "https://other.example.org/nvidia", "Other", "2026-11-29T12:00:00+00:00", "Summary", 10)

        self.assertTrue(is_duplicate_story(same_url, history))
        self.assertTrue(is_duplicate_story(similar_title, history))
        self.assertFalse(is_duplicate_story(distinct, history))
        self.assertFalse(titles_look_similar("Apple releases iOS update", "NVIDIA unveils GPU"))

    def test_unknown_published_sorts_below_dated_story_on_score_tie(self):
        dated = Story("Dated", "https://a.example", "Src", "2026-11-29T10:00:00+00:00", "", 10)
        undated = Story("Undated", "https://b.example", "Src", "Unknown", "", 10)
        ordered = sorted([undated, dated], key=story_sort_key, reverse=True)
        self.assertEqual(ordered[0].title, "Dated")

    def test_cooldown_enforces_minimum_hours(self):
        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        history = {"last_posted_at": (now - timedelta(hours=2)).isoformat(), "posts": []}
        allowed, reason = can_post_now(history, now, min_hours_between_posts=4)
        self.assertFalse(allowed)
        self.assertIn("cooldown_active", reason)

        history_old = {"last_posted_at": (now - timedelta(hours=5)).isoformat(), "posts": []}
        allowed_old, _ = can_post_now(history_old, now, min_hours_between_posts=4)
        self.assertTrue(allowed_old)

    def test_parse_ai_response_accepts_valid_json_and_sanitizes_em_dash(self):
        raw = json.dumps({
            "approved": True,
            "reason": "Reputable primary announcement",
            "caption": "AI Update — OpenAI released a new developer tool today with faster latency and lower costs.\n\n#AI #TechNews",
        })
        approved, caption, reason = parse_ai_response(raw)
        self.assertTrue(approved)
        self.assertNotIn("\u2014", caption)
        self.assertEqual(reason, "Reputable primary announcement")

    def test_parse_ai_response_rejects_unapproved_or_invalid(self):
        rejected = json.dumps({"approved": False, "reason": "Unverified rumor", "caption": ""})
        approved, caption, reason = parse_ai_response(rejected)
        self.assertFalse(approved)
        self.assertIsNone(caption)
        self.assertEqual(reason, "Unverified rumor")

        bad_ok, bad_caption, _ = parse_ai_response("not json")
        self.assertFalse(bad_ok)
        self.assertIsNone(bad_caption)

    def test_history_roundtrip_and_pruning(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "posted_history.json"
            save_history({
                "last_posted_at": now.isoformat(),
                "posts": [
                    {"url": "https://old.example", "title": "Old", "posted_at": (now - timedelta(days=30)).isoformat()},
                    {"url": "https://recent.example", "title": "Recent", "posted_at": (now - timedelta(days=1)).isoformat()},
                ],
            }, path=path)
            loaded = load_history(path=path, retention_days=14)
            self.assertEqual(len(loaded["posts"]), 1)
            self.assertEqual(loaded["posts"][0]["url"], "https://recent.example")

    def test_publish_to_facebook_uses_bearer_header_and_blocks_unapproved(self):
        unapproved = Story("Title", "https://a.example", "Src", "2026-11-29T10:00:00+00:00", "Sum", 10, ai_caption="Draft", ai_status="skipped_no_api_key")
        ok, post_id, status = publish_to_facebook(unapproved, "123", "secret-token")
        self.assertFalse(ok)
        self.assertIsNone(post_id)
        self.assertEqual(status, "skipped_unapproved_caption")

        approved = Story("Title", "https://a.example", "Src", "2026-11-29T10:00:00+00:00", "Sum", 10, ai_caption="Valid caption for Facebook.", ai_status="approved")
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz", "id": "123"})
            if req.get_method() == "GET":
                # og:image probe of the article page: no meta tags -> no image.
                return _FakeHTTPResponse({"id": "123"})
            return _FakeHTTPResponse({"id": "123_456"})

        with patch.dict(os.environ, {"FB_POST_MODE": "photo"}):
            with patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen):
                ok, post_id, status = publish_to_facebook(approved, "123", "system-token")

        self.assertTrue(ok)
        self.assertEqual(post_id, "123_456")
        # No usable image anywhere -> falls back to the link post.
        self.assertEqual(status, "published_link")
        post_requests = [r for r in captured_requests if r.get_method() == "POST"]
        self.assertEqual(len(post_requests), 1)
        self.assertTrue(post_requests[0].full_url.endswith("/feed"))
        self.assertEqual(post_requests[0].get_header("Authorization"), "Bearer page-token-xyz")
        self.assertNotIn("token", post_requests[0].full_url.lower())

    def test_publish_to_facebook_photo_uploads_image_with_hashtags_and_credit(self):
        story = Story("Title", "https://a.example/story", "TechCrunch", "2026-11-29T10:00:00+00:00", "Sum", 10, ai_caption="A valid caption about the launch today.", ai_status="approved")
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            return _FakeHTTPResponse({"id": "123_photo"})

        with patch.dict(os.environ, {"FB_POST_MODE": "photo"}):
            with patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen):
                ok, post_id, status = publish_to_facebook(
                    story, "123", "system-token",
                    image_bytes=b"\xff\xd8\xff\xe0fakejpegdata", image_content_type="image/jpeg",
                )

        self.assertTrue(ok)
        self.assertEqual(post_id, "123_photo")
        self.assertEqual(status, "published_photo")
        post_request = captured_requests[-1]
        self.assertTrue(post_request.full_url.endswith("/photos"))
        self.assertIn("multipart/form-data", post_request.get_header("Content-type"))
        body = post_request.data
        self.assertIn(b'name="source"; filename="image.jpg"', body)
        self.assertIn(b"fakejpegdata", body)
        self.assertIn(b"#TechNews #Technology", body)
        self.assertIn(b"Image credit: TechCrunch", body)
        self.assertEqual(post_request.get_header("Authorization"), "Bearer page-token-xyz")
        self.assertNotIn("token", post_request.full_url.lower())

    def test_publish_falls_back_to_link_when_no_image_available(self):
        story = Story("Title", "https://a.example/story", "Src", "2026-11-29T10:00:00+00:00", "Sum", 10, ai_caption="Valid caption for Facebook.\n\n#AI", ai_status="approved")
        captured_requests = []

        def fake_urlopen(req, timeout=30):
            captured_requests.append(req)
            if "fields=access_token" in req.full_url:
                return _FakeHTTPResponse({"access_token": "page-token-xyz"})
            return _FakeHTTPResponse({"id": "123_999"})

        with patch.dict(os.environ, {"FB_POST_MODE": "photo"}), \
             patch("src.techbrief.story_image_bytes", return_value=(None, None)), \
             patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen):
            ok, post_id, status = publish_to_facebook(story, "123", "system-token")

        self.assertTrue(ok)
        self.assertEqual(status, "published_link")
        post_request = captured_requests[-1]
        self.assertTrue(post_request.full_url.endswith("/feed"))

    def test_fetch_og_image_resolves_relative_url(self):
        html_bytes = b'<html><head><meta property="og:image" content="/img/story.jpg"></head></html>'

        def fake_urlopen(req, timeout=20):
            return _FakeBytesResponse(html_bytes, "text/html")

        with patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen):
            self.assertEqual(
                fetch_og_image("https://example.com/news/story"),
                "https://example.com/img/story.jpg",
            )

    def test_download_image_validates_type_and_uses_magic_bytes(self):
        jpeg = b"\xff\xd8\xff\xe0data"
        with patch("src.techbrief.urllib.request.urlopen", return_value=_FakeBytesResponse(jpeg, "application/octet-stream")):
            data, content_type = download_image("https://img.example/x")
        self.assertEqual(data, jpeg)
        self.assertEqual(content_type, "image/jpeg")

        with patch("src.techbrief.urllib.request.urlopen", return_value=_FakeBytesResponse(b"<html>nope</html>", "text/html")):
            self.assertEqual(download_image("https://img.example/x"), (None, None))

    def test_ensure_hashtags_and_encode_multipart(self):
        self.assertTrue(ensure_hashtags("Hello world").endswith("#TechNews #Technology"))
        self.assertEqual(ensure_hashtags("Hello #AI"), "Hello #AI")

        body, content_type = encode_multipart("cap", b"\xff\xd8\xffx", "image/jpeg")
        self.assertIn(b"------TechBrief", body)
        self.assertIn(b'name="source"; filename="image.jpg"', body)
        self.assertTrue(body.rstrip().endswith(b"--"))
        self.assertIn("boundary=", content_type)

    def test_select_and_publish_skips_rejected_and_publishes_next(self):
        s1 = Story("Deal: 50% off laptop", "https://a.example/deal", "Src", "2026-11-29T11:00:00+00:00", "Buy now", 15)
        s2 = Story("NVIDIA announces new GPU", "https://a.example/gpu", "Src", "2026-11-29T10:00:00+00:00", "Specs details", 14)
        history = {"last_posted_at": None, "posts": []}

        ai_results = [
            (None, "rejected_by_ai", "Shopping deal"),
            ("NVIDIA unveiled its new GPU today with upgraded memory bandwidth.\n\n#NVIDIA #GPU", "approved", "Primary announcement"),
        ]
        with patch("src.techbrief.generate_ai_caption", side_effect=ai_results), \
             patch("src.techbrief.publish_to_facebook", return_value=(True, "123_999", "published")):
            evaluated, summary = select_and_publish(
                stories=[s1, s2],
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
            return _FakeHTTPResponse({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "approved": True,
                            "reason": "Primary tech announcement",
                            "caption": "OpenAI released a new developer tool today with lower latency for production apps.\n\n#OpenAI #TechNews",
                        })
                    }
                }]
            })

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-key", "OPENROUTER_MODEL": "bad/model:free,openrouter/free"}, clear=False), \
             patch("src.techbrief.urllib.request.urlopen", side_effect=fake_urlopen):
            caption, status, reason = generate_ai_caption(story)

        self.assertEqual(status, "approved")
        self.assertEqual(reason, "Primary tech announcement")
        self.assertIn("#OpenAI", caption)
        self.assertEqual(captured_urls, [
            "https://openrouter.ai/api/v1/chat/completions",
            "https://openrouter.ai/api/v1/chat/completions",
        ])


if __name__ == "__main__":
    unittest.main()
