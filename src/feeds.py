"""RSS/Atom collection, scoring, and sorting.

Feeds are fetched concurrently (network-bound work); cross-feed URL
deduplication still happens afterwards in feed-list order so results are
deterministic regardless of fetch completion order.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .classify import classify_region, classify_story
from .config import (
    AMBIGUOUS_KEYWORD_PATTERNS,
    CORROBORATION_BONUS,
    DESCRIPTION_SCORE_MULTIPLIER,
    FEEDS_FILE,
    FRESHNESS_BONUSES,
    HF_MIN_DOWNLOADS,
    HF_MIN_LIKES,
    HF_SIGNAL_MIN_DOWNLOADS,
    HF_SIGNAL_MIN_LIKES,
    HUGGINGFACE_API_URL,
    KEYWORD_ALIAS_GROUPS,
    KEYWORD_PATTERNS,
    MAX_CORROBORATION_BONUS,
    MODEL_SIGNAL_TERMS,
    MODERATE_BREAKING_BONUS,
    MODERATE_BREAKING_PATTERN,
    NEGATIVE_KEYWORD_PATTERNS,
    OPENROUTER_MODELS_API_URL,
    RETROSPECTIVE_PATTERN,
    STALE_ARTICLE_PENALTY,
    STALE_ARTICLE_PENALTY_HOURS,
    STRONG_BREAKING_BONUS,
    STRONG_BREAKING_PATTERN,
    TITLE_SCORE_MULTIPLIER,
)
from .models import Story
from .state import is_due, parse_retry_after, record_result, save_poll_state
from .utils import (
    _norm_title,
    _similar_from_parts,
    _tokens_from_norm,
    clean_text,
    normalize_url,
)

FEED_FETCH_WORKERS = 8


def load_feeds() -> list[str]:
    if not FEEDS_FILE.exists():
        raise FileNotFoundError(f"Missing feed list: {FEEDS_FILE}")
    return [
        line.strip()
        for line in FEEDS_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def entry_image(entry: Any) -> str | None:
    for media in entry.get("media_content", []) or []:
        url = media.get("url")
        if url and str(media.get("medium", "image")) == "image":
            return url
    for media in entry.get("media_thumbnail", []) or []:
        if media.get("url"):
            return media["url"]
    for link in entry.get("links", []) or []:
        if link.get("rel") == "enclosure" and str(link.get("type", "")).startswith(
            "image/"
        ):
            return link.get("href")
    return None


def parse_published(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        year, month, day, hour, minute, second = parsed[:6]
        return datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def _keyword_matches(
    text_lower: str, context_lower: str | None = None
) -> dict[str, tuple[int, int, int]]:
    """keyword -> (start, end, weight) for the first match of each keyword.

    Ambiguous keywords (glm/falcon/kimi/seed/apertus/flux/sea-lion) only match
    when a technology context term also appears in the context text.
    """
    context = text_lower if context_lower is None else context_lower
    matches: dict[str, tuple[int, int, int]] = {}
    for keyword, (pattern, weight) in KEYWORD_PATTERNS.items():
        match = pattern.search(text_lower)
        if match:
            matches[keyword] = (match.start(), match.end(), weight)
    for keyword, (pattern, weight, contexts) in AMBIGUOUS_KEYWORD_PATTERNS.items():
        match = pattern.search(text_lower)
        if not match:
            continue
        if any(re.search(rf"\b{re.escape(term)}\b", context) for term in contexts):
            matches[keyword] = (match.start(), match.end(), weight)
    return matches


def _collapse_alias_groups(
    matches: dict[str, tuple[int, int, int]],
) -> dict[str, tuple[int, int, int]]:
    """Within each alias group keep only the highest-weight match."""
    collapsed = dict(matches)
    for group in KEYWORD_ALIAS_GROUPS:
        present = [keyword for keyword in group if keyword in collapsed]
        if len(present) <= 1:
            continue
        winner = max(present, key=lambda kw: (collapsed[kw][2], len(kw)))
        for keyword in present:
            if keyword != winner:
                del collapsed[keyword]
    return collapsed


def _kept_weight(matches: dict[str, tuple[int, int, int]]) -> int:
    """Sum weights after alias collapse, dropping matches contained inside a
    longer matched phrase (e.g. "breach" inside "data breach")."""
    matches = _collapse_alias_groups(matches)
    spans = sorted(matches.values(), key=lambda s: (-(s[1] - s[0]), s[0]))
    kept: list[tuple[int, int, int]] = []
    for start, end, weight in spans:
        if any(
            start >= kept_start and end <= kept_end for kept_start, kept_end, _ in kept
        ):
            continue
        kept.append((start, end, weight))
    return sum(weight for _, _, weight in kept)


_MODEL_CONTEXT_PATTERN = re.compile(
    r"\b(?:model|llm|language|gpt|llama|qwen|gemini|claude|ai)\b"
)
_PARAM_SIZE_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(trillion|billion|t|b|m)(?![a-z])")
_MOE_PATTERN = re.compile(r"\b(?:moe|mixture of experts)\b")


def _model_identifier_bonus(text_lower: str) -> int:
    """Bonus for model-scale/architecture signals in identifiers or prose:
    >=100B parameters +6, >=30B +4, MoE architecture +4. Requires an AI/model
    context so unrelated quantities (e.g. a "$100B fine") do not qualify."""
    if not _MODEL_CONTEXT_PATTERN.search(text_lower):
        return 0
    bonus = 0
    largest_billions = 0.0
    for raw_value, unit in _PARAM_SIZE_PATTERN.findall(text_lower):
        value = float(raw_value)
        billions = (
            value * 1000
            if unit == "trillion" or unit == "t"
            else value
            if unit in ("billion", "b")
            else value / 1000
        )
        largest_billions = max(largest_billions, billions)
    if largest_billions >= 100:
        bonus += 6
    elif largest_billions >= 30:
        bonus += 4
    if _MOE_PATTERN.search(text_lower):
        bonus += 4
    return bonus


def score_story(
    title: str, summary: str, published: datetime | None, now: datetime
) -> int:
    """Significance score: title keywords x2, description x1 (each keyword
    counted once; title wins over description), freshness bands, breaking
    headline bonus, minus negative/promotional signals."""
    combined_lower = f"{title or ''} {summary or ''}".lower()
    title_matches = _keyword_matches((title or "").lower(), combined_lower)
    score = _kept_weight(title_matches) * TITLE_SCORE_MULTIPLIER
    description_matches = {
        keyword: span
        for keyword, span in _keyword_matches(
            (summary or "").lower(), combined_lower
        ).items()
        if keyword not in title_matches  # repeated keyword: no additional points
    }
    score += _kept_weight(description_matches) * DESCRIPTION_SCORE_MULTIPLIER

    if published:
        age_hours = max(0.0, (now - published).total_seconds() / 3600)
        if age_hours > STALE_ARTICLE_PENALTY_HOURS:
            score += STALE_ARTICLE_PENALTY
        else:
            for max_age, bonus in FRESHNESS_BONUSES:
                if age_hours <= max_age:
                    score += bonus
                    break

    if STRONG_BREAKING_PATTERN.search(title or ""):
        score += STRONG_BREAKING_BONUS
    elif MODERATE_BREAKING_PATTERN.search(title or ""):
        score += MODERATE_BREAKING_BONUS

    score += _model_identifier_bonus(combined_lower)

    combined = f"{title or ''} {summary or ''}".lower()
    for pattern, weight in NEGATIVE_KEYWORD_PATTERNS.values():
        if pattern.search(combined):
            score += weight  # weights are negative
    return score


def apply_corroboration_bonuses(stories: list[Story]) -> list[Story]:
    """Boost stories covered by multiple independent sources in this batch:
    +8 for 2 distinct sources, +12 for 3+. Similarity uses precomputed title
    norms/tokens with a token inverted index (shared-token candidates only)."""
    if not stories:
        return stories
    norms = [_norm_title(story.title) for story in stories]
    tokens = [_tokens_from_norm(norm) for norm in norms]
    token_index: dict[str, list[int]] = {}
    for index, story_tokens in enumerate(tokens):
        for token in story_tokens:
            token_index.setdefault(token, []).append(index)
    # Very common tokens ("ai", "new") produce huge candidate sets; similar
    # headlines virtually always share a rarer token too. Exact normalized
    # titles are grouped separately below, so skipping ubiquitous tokens
    # keeps this fast on large batches without missing identical headlines.
    max_common = max(20, len(stories) // 4)
    exact_groups: dict[str, list[int]] = {}
    for index, norm in enumerate(norms):
        if norm:
            exact_groups.setdefault(norm, []).append(index)
    for index, story in enumerate(stories):
        candidate_indexes: set[int] = set(exact_groups.get(norms[index], ()))
        for token in tokens[index]:
            if len(token_index.get(token, ())) <= max_common:
                candidate_indexes.update(token_index.get(token, ()))
        sources = {story.source.strip().lower()}
        for other_index in candidate_indexes:
            if other_index == index:
                continue
            other = stories[other_index]
            if other.link == story.link:
                continue
            source_key = other.source.strip().lower()
            if source_key in sources:
                continue
            if _similar_from_parts(
                norms[index], tokens[index], norms[other_index], tokens[other_index]
            ):
                sources.add(source_key)
        if len(sources) >= 3:
            story.score += MAX_CORROBORATION_BONUS
        elif len(sources) == 2:
            story.score += CORROBORATION_BONUS
    return stories


def story_sort_key(story: Story) -> tuple[int, float]:
    if story.published and story.published != "Unknown":
        try:
            return story.score, datetime.fromisoformat(story.published).timestamp()
        except ValueError:
            pass
    return story.score, 0.0


def _header_value(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        for candidate in (name, name.lower(), name.title()):
            try:
                value = getter(candidate)
            except Exception:  # nosec B112
                continue
            if value:
                return str(value)
    return None


def _extract_retry_after(exc: BaseException, now: datetime) -> int | None:
    for attr in ("headers", "hdrs"):
        value = _header_value(getattr(exc, attr, None), "Retry-After")
        if value:
            return parse_retry_after(value, now)
    return None


def _collect_one_feed(
    url: str,
    now: datetime,
    cutoff: datetime,
    state_entry: dict[str, Any] | None = None,
    parse_fn: Any = None,
) -> tuple[dict[str, Any], list[Story], dict[str, Any]]:
    """Fetch+parse one feed into candidate stories (no cross-feed dedup yet).

    When a poll-state entry is supplied, the request is conditional
    (ETag/Last-Modified); a 304 returns no stories with outcome "unchanged"
    and the body is never re-parsed. Returns (feed_result, stories, poll_info).
    """
    poll_info: dict[str, Any] = {
        "outcome": "error",
        "etag": None,
        "modified": None,
        "feed_title": "",
        "retry_after_seconds": None,
    }
    try:
        if parse_fn is None:
            import feedparser

            if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
                raise ValueError(f"Unsupported feed URL scheme: {url}")
            headers = {"User-Agent": "TheTechBriefBot/1.0"}
            if state_entry:
                if state_entry.get("etag"):
                    headers["If-None-Match"] = str(state_entry["etag"])
                if state_entry.get("modified"):
                    headers["If-Modified-Since"] = str(state_entry["modified"])
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310
                    raw_feed = resp.read()
                    resp_headers = resp.headers
                parsed = feedparser.parse(raw_feed, response_headers=dict(resp_headers))
                parsed.headers = resp_headers
            except urllib.error.HTTPError as http_exc:
                if http_exc.code == 304:
                    etag_304 = _header_value(http_exc.headers, "ETag")
                    mod_304 = _header_value(http_exc.headers, "Last-Modified")
                    http_exc.close()
                    poll_info.update(
                        {
                            "outcome": "unchanged",
                            "etag": etag_304 or (state_entry or {}).get("etag"),
                            "modified": mod_304 or (state_entry or {}).get("modified"),
                            "feed_title": str(
                                (state_entry or {}).get("feed_title", "")
                            ),
                        }
                    )
                    return (
                        {
                            "url": url,
                            "status": "unchanged",
                            "stories_added": 0,
                            "feed_title": poll_info["feed_title"],
                        },
                        [],
                        poll_info,
                    )
                raise
        else:
            kwargs: dict[str, Any] = {
                "request_headers": {"User-Agent": "TheTechBriefBot/1.0"},
            }
            if state_entry:
                if state_entry.get("etag"):
                    kwargs["etag"] = state_entry["etag"]
                if state_entry.get("modified"):
                    kwargs["modified"] = state_entry["modified"]
            parsed = parse_fn(url, **kwargs)
        feed_title = clean_text(parsed.feed.get("title", ""))
        etag = getattr(parsed, "etag", None) or _header_value(
            getattr(parsed, "headers", None), "ETag"
        )
        modified = _header_value(getattr(parsed, "headers", None), "Last-Modified")
        poll_info.update({"etag": etag, "modified": modified, "feed_title": feed_title})
        if getattr(parsed, "status", None) == 304:
            poll_info["outcome"] = "unchanged"
            if not feed_title and state_entry:
                feed_title = str(state_entry.get("feed_title", ""))
            return (
                {
                    "url": url,
                    "status": "unchanged",
                    "stories_added": 0,
                    "feed_title": feed_title,
                },
                [],
                poll_info,
            )
        if getattr(parsed, "bozo", False) and not parsed.entries:
            raise ValueError(str(getattr(parsed, "bozo_exception", "Feed parse error")))
        poll_info["outcome"] = "changed"
        source = clean_text(parsed.feed.get("title", urllib.parse.urlparse(url).netloc))
        feed_stories: list[Story] = []
        for entry in parsed.entries:
            title = clean_text(entry.get("title", ""))
            link = str(entry.get("link", "")).strip()
            if not title or not link or RETROSPECTIVE_PATTERN.search(title):
                continue
            published_dt = parse_published(entry)
            if published_dt and not cutoff <= published_dt <= now:
                continue
            summary = clean_text(
                entry.get("summary", "") or entry.get("description", "")
            )[:1200]
            feed_stories.append(
                Story(
                    title=title,
                    link=link,
                    source=source,
                    published=published_dt.isoformat() if published_dt else "Unknown",
                    summary=summary,
                    score=score_story(title, summary, published_dt, now),
                    image_url=entry_image(entry),
                )
            )
        return (
            {
                "url": url,
                "status": "ok",
                "stories_added": 0,  # filled in after cross-feed dedup
                "feed_title": feed_title,
            },
            feed_stories,
            poll_info,
        )
    except Exception as exc:  # keep other feeds running if one feed fails
        poll_info["retry_after_seconds"] = _extract_retry_after(exc, now)
        return {"url": url, "status": "error", "error": str(exc)[:300]}, [], poll_info


# ---------------------------------------------------------------------------
# Model-discovery sources (free public APIs). These are discovery SIGNALS,
# not verified news: neutral titles (no release/breaking verbs), strict
# significance filters, and the normal score/AI gates still decide posting.
# ---------------------------------------------------------------------------

_MODEL_SIGNAL_PATTERN = re.compile(
    r"\b(?:" + "|".join(map(re.escape, MODEL_SIGNAL_TERMS)) + r")\b", re.IGNORECASE
)
_HF_ROUTINE_MARKERS = (
    "gguf",
    "awq",
    "gptq",
    "quantized",
    "quantised",
    "exl2",
    "-int4",
    "-int8",
    "8bit",
    "4bit",
    "-fp8",
    "mirror",
    "testrepo",
    "test-repo",
    "test_repo",
    "-tmp",
    "_tmp",
    "checkpoint",
    "ckpt",
)
_HF_OVERRIDE_DOWNLOADS = 5000


def _fetch_json(url: str, timeout: int = 25) -> Any:
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        return None
    request = urllib.request.Request(
        url, headers={"User-Agent": "TheTechBriefBot/1.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
        return json.loads(response.read().decode("utf-8"))


def _parse_iso_datetime(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _hf_base_key(model_id: str) -> str:
    name = model_id.split("/", 1)[-1].lower()
    for marker in (
        "gguf",
        "awq",
        "gptq",
        "quantized",
        "quantised",
        "exl2",
        "int4",
        "int8",
        "8bit",
        "4bit",
        "fp8",
    ):
        name = name.replace(marker, "")
    return re.sub(r"[^a-z0-9]+", "", name)


def _filter_hf_models(
    models: list[dict[str, Any]],
    cutoff: datetime,
    min_downloads: int = HF_MIN_DOWNLOADS,
    min_likes: int = HF_MIN_LIKES,
    signal_min_downloads: int = HF_SIGNAL_MIN_DOWNLOADS,
    signal_min_likes: int = HF_SIGNAL_MIN_LIKES,
) -> list[dict[str, Any]]:
    """Keep only significant recent HF repos: drop routine quantizations,
    mirrors, test repos and minor checkpoints (unless traction is huge),
    require downloads/likes traction or a model-significance signal with
    modest traction, and deduplicate mirrors to the most-downloaded repo."""
    kept: dict[str, dict[str, Any]] = {}
    for model in models:
        model_id = str(model.get("id", "")).strip()
        if not model_id or "/" not in model_id:
            continue
        created = _parse_iso_datetime(str(model.get("createdAt", "")))
        if created is None or created < cutoff:
            continue
        downloads = int(model.get("downloads") or 0)
        likes = int(model.get("likes") or 0)
        id_lower = model_id.lower()
        routine = any(marker in id_lower for marker in _HF_ROUTINE_MARKERS) or (
            (
                "finetune" in id_lower
                or "fine-tune" in id_lower
                or "fine_tune" in id_lower
            )
            and downloads < _HF_OVERRIDE_DOWNLOADS
        )
        if routine and downloads < _HF_OVERRIDE_DOWNLOADS:
            continue
        signal_text = re.sub(
            r"[-_/]+",
            " ",
            f"{model_id} {' '.join(str(t) for t in model.get('tags', []) or [])} {model.get('pipeline_tag') or ''}".lower(),
        )
        has_signal = bool(_MODEL_SIGNAL_PATTERN.search(signal_text))
        significant = (
            downloads >= _HF_OVERRIDE_DOWNLOADS
            or downloads >= min_downloads
            or likes >= min_likes
            or (
                has_signal
                and (downloads >= signal_min_downloads or likes >= signal_min_likes)
            )
        )
        if not significant:
            continue
        base_key = _hf_base_key(model_id)
        existing = kept.get(base_key)
        if existing is None or (downloads, likes) > (
            int(existing.get("downloads") or 0),
            int(existing.get("likes") or 0),
        ):
            kept[base_key] = model
    return sorted(kept.values(), key=lambda m: -(int(m.get("downloads") or 0)))


def _collect_huggingface(
    now: datetime, cutoff: datetime
) -> tuple[dict[str, Any], list[Story]]:
    try:
        min_downloads = int(os.getenv("HF_MIN_DOWNLOADS", str(HF_MIN_DOWNLOADS)))
        min_likes = int(os.getenv("HF_MIN_LIKES", str(HF_MIN_LIKES)))
        raw_models: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for query in (
            "sort=createdAt&direction=-1&limit=100",
            "sort=downloads&direction=-1&limit=100",
            "sort=trendingScore&direction=-1&limit=100",
        ):
            payload = _fetch_json(f"{HUGGINGFACE_API_URL}?{query}")
            if isinstance(payload, list):
                for model in payload:
                    model_id = str(model.get("id", ""))
                    if model_id and model_id not in seen_ids:
                        seen_ids.add(model_id)
                        raw_models.append(model)
        stories: list[Story] = []
        for model in _filter_hf_models(raw_models, cutoff, min_downloads, min_likes):
            model_id = str(model.get("id", ""))
            created = _parse_iso_datetime(str(model.get("createdAt", ""))) or now
            author = model_id.split("/", 1)[0]
            pipeline = str(model.get("pipeline_tag") or "unspecified")
            tags = ", ".join(str(t) for t in (model.get("tags") or [])[:12])
            downloads = int(model.get("downloads") or 0)
            likes = int(model.get("likes") or 0)
            id_words = re.sub(r"[-_/]+", " ", model_id)
            summary = clean_text(
                f"New Hugging Face model repository {model_id} ({id_words}) by {author}. "
                f"Pipeline: {pipeline}. Tags: {tags}. Downloads: {downloads}, likes: {likes}. "
                "Discovery signal only; not independently verified as a major release."
            )[:1200]
            stories.append(
                Story(
                    title=f"Hugging Face model: {model_id}",
                    link=f"https://huggingface.co/{model_id}",
                    source="Hugging Face",
                    published=created.isoformat(),
                    summary=summary,
                    score=score_story(
                        f"Hugging Face model: {model_id}", summary, created, now
                    ),
                )
            )
        return {
            "url": HUGGINGFACE_API_URL,
            "status": "ok",
            "stories_added": len(stories),
            "feed_title": "Hugging Face model discovery",
        }, stories
    except Exception as exc:  # discovery source failure must not stop the run
        return {
            "url": HUGGINGFACE_API_URL,
            "status": "error",
            "error": str(exc)[:300],
        }, []


def _or_base_key(model_id: str) -> str:
    base = model_id.split(":", 1)[0].lower()
    return re.sub(r"-(free|beta|nitro|extended)$", "", base)


def _filter_openrouter_models(
    models: list[dict[str, Any]], now: datetime, cutoff: datetime
) -> list[dict[str, Any]]:
    """Keep only significant recent OpenRouter listings: new within the
    lookback window AND (model-significance signal in id/name, or a very
    large context window, or a new free listing with large context).
    Variant duplicates (:free/:beta/...) collapse to one entry."""
    kept: dict[str, dict[str, Any]] = {}
    for model in models:
        model_id = str(model.get("id", "")).strip()
        created_ts = model.get("created")
        if not model_id or not isinstance(created_ts, (int, float)):
            continue
        created = datetime.fromtimestamp(created_ts, tz=UTC)
        if created < cutoff:
            continue
        name = str(model.get("name", ""))
        signal_text = re.sub(r"[-_/]+", " ", f"{model_id} {name}".lower())
        has_signal = bool(_MODEL_SIGNAL_PATTERN.search(signal_text))
        context = int(model.get("context_length") or 0)
        pricing = model.get("pricing") or {}
        is_free = model_id.endswith(":free") or (
            str(pricing.get("prompt", "")) == "0"
            and str(pricing.get("completion", "")) == "0"
        )
        if not (has_signal or context >= 262144 or (is_free and context >= 131072)):
            continue
        base_key = _or_base_key(model_id)
        existing = kept.get(base_key)

        # Prefer the canonical (non-variant) listing, then the larger context.
        def _rank(m: dict[str, Any]) -> tuple[int, int]:
            return (
                0 if ":" in str(m.get("id", "")) else 1,
                int(m.get("context_length") or 0),
            )

        if existing is None or _rank(model) > _rank(existing):
            kept[base_key] = model
    return list(kept.values())


def _collect_openrouter(
    now: datetime, cutoff: datetime
) -> tuple[dict[str, Any], list[Story]]:
    try:
        payload = _fetch_json(OPENROUTER_MODELS_API_URL)
        raw_models = payload.get("data", []) if isinstance(payload, dict) else []
        stories: list[Story] = []
        for model in _filter_openrouter_models(raw_models, now, cutoff):
            model_id = str(model.get("id", ""))
            canonical_id = model_id.split(":", 1)[0]
            name = str(model.get("name") or model_id)
            created_ts = model.get("created")
            created = (
                datetime.fromtimestamp(created_ts, tz=UTC)
                if isinstance(created_ts, (int, float))
                else now
            )
            architecture = model.get("architecture") or {}
            modality = str(architecture.get("modality", "unknown"))
            context = int(model.get("context_length") or 0)
            pricing = model.get("pricing") or {}
            summary = clean_text(
                f"OpenRouter lists {name} ({model_id}). Modalities: {modality}. "
                f"Context length: {context} tokens. Pricing per token: prompt {pricing.get('prompt', '?')}, "
                f"completion {pricing.get('completion', '?')}. "
                "Discovery signal only; verify significance independently."
            )[:1200]
            stories.append(
                Story(
                    title=f"OpenRouter model listing: {name}",
                    link=f"https://openrouter.ai/{canonical_id}",
                    source="OpenRouter",
                    published=created.isoformat(),
                    summary=summary,
                    score=score_story(
                        f"OpenRouter model listing: {name}", summary, created, now
                    ),
                )
            )
        return {
            "url": OPENROUTER_MODELS_API_URL,
            "status": "ok",
            "stories_added": len(stories),
            "feed_title": "OpenRouter model discovery",
        }, stories
    except Exception as exc:  # discovery source failure must not stop the run
        return {
            "url": OPENROUTER_MODELS_API_URL,
            "status": "error",
            "error": str(exc)[:300],
        }, []


def collect_stories(
    lookback_hours: int = 72,
    source_filter: list[str] | None = None,
    poll_state: dict[str, dict[str, Any]] | None = None,
    poll_state_path: Path | None = None,
) -> tuple[list[Story], list[dict[str, Any]]]:
    """Collect stories, optionally incrementally.

    With poll_state supplied: only due sources (or source_filter URLs, e.g.
    Worker-reported changes) are fetched, requests are conditional, and the
    state is updated in place and saved when poll_state_path is given.
    Without poll_state the legacy fetch-everything behaviour is preserved.
    """
    try:
        import feedparser  # noqa: F401  (checked once here, used by workers)
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency. Run: pip install -r requirements.txt"
        ) from exc
    now = datetime.now(UTC)
    cutoff = now - timedelta(hours=lookback_hours)
    all_feed_urls = load_feeds()
    filter_set = {u.strip() for u in source_filter} if source_filter else None
    if filter_set is not None:
        feed_urls = [u for u in all_feed_urls if u in filter_set]
        skipped_urls: list[str] = []
    elif poll_state is not None:
        feed_urls = [u for u in all_feed_urls if is_due(poll_state.get(u), now)]
        skipped_urls = [u for u in all_feed_urls if u not in set(feed_urls)]
    else:
        feed_urls = all_feed_urls
        skipped_urls = []

    if feed_urls:
        workers = min(FEED_FETCH_WORKERS, len(feed_urls))
        fetch_args = [
            (u, poll_state.get(u) if poll_state is not None else None)
            for u in feed_urls
        ]
        with ThreadPoolExecutor(max_workers=workers) as executor:
            # map() preserves feed-list order in the results.
            per_feed = list(
                executor.map(
                    lambda item: _collect_one_feed(item[0], now, cutoff, item[1]),
                    fetch_args,
                )
            )
    else:
        per_feed = []

    stories: list[Story] = []
    feed_results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    results_by_url: dict[str, dict[str, Any]] = {}
    for result, feed_stories, poll_info in per_feed:
        url = result["url"]
        if poll_state is not None:
            poll_state[url] = record_result(
                poll_state.get(url, {}),
                poll_info.get("outcome", "error"),
                now,
                etag=poll_info.get("etag"),
                modified=poll_info.get("modified"),
                feed_title=poll_info.get("feed_title") or result.get("feed_title", ""),
                retry_after_seconds=poll_info.get("retry_after_seconds"),
            )
        added = 0
        for story in feed_stories:
            norm_link = normalize_url(story.link)
            if norm_link and norm_link in seen_urls:
                continue
            seen_urls.add(norm_link)
            stories.append(story)
            added += 1
        result["stories_added"] = added
        results_by_url[url] = result
    for url in skipped_urls:
        results_by_url[url] = {
            "url": url,
            "status": "skipped_not_due",
            "stories_added": 0,
            "feed_title": str((poll_state or {}).get(url, {}).get("feed_title", "")),
        }
    ordered_urls = feed_urls + skipped_urls if filter_set is None else feed_urls
    # Preserve original feed order for the full (unfiltered) report.
    if filter_set is None:
        feed_results.extend(
            results_by_url[u] for u in all_feed_urls if u in results_by_url
        )
    else:
        feed_results.extend(
            results_by_url[u] for u in ordered_urls if u in results_by_url
        )

    # Model-discovery sources (Hugging Face, OpenRouter): same dedup/sort
    # treatment as RSS stories; failures degrade to an error feed_status entry.
    # When source_filter is set, only query the discovery sources requested.
    discovery_collectors = [
        ("huggingface", _collect_huggingface),
        ("openrouter", _collect_openrouter),
    ]
    for key, collector in discovery_collectors:
        if filter_set is not None and key not in filter_set:
            continue
        result, discovery_stories = collector(now, cutoff)
        added = 0
        for story in discovery_stories:
            norm_link = normalize_url(story.link)
            if norm_link and norm_link in seen_urls:
                continue
            seen_urls.add(norm_link)
            stories.append(story)
            added += 1
        result["stories_added"] = added
        feed_results.append(result)

    for story in stories:
        primary, secondary = classify_story(story.title, story.summary, story.source)
        story.category = primary
        story.categories = [primary, *secondary]
        story.region = classify_region(
            story.source, story.title, story.link, story.summary
        )

    apply_corroboration_bonuses(stories)
    stories.sort(key=story_sort_key, reverse=True)
    if poll_state is not None and poll_state_path is not None:
        save_poll_state(poll_state, poll_state_path)
    return stories, feed_results
