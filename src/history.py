"""Posted-story history, deduplication, cooldown, and breaking-lane policy."""

from __future__ import annotations

import difflib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_BREAKING_MAX_AGE_HOURS,
    DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES,
    DEFAULT_BREAKING_MIN_SCORE,
    FIRST_PARTY_SOURCE_MARKERS,
    HISTORY_FILE,
    MODERATE_BREAKING_PATTERN,
    NON_RELEASE_PATTERN,
    RELEASE_VERB_PATTERN,
    RETROSPECTIVE_PATTERN,
    STRONG_BREAKING_PATTERN,
)
from .models import Story
from .utils import (
    _norm_title,
    atomic_write_text,
    normalize_url,
    title_tokens,
    titles_look_similar,
)


def load_history(path: Path = HISTORY_FILE, retention_days: int = 14) -> dict[str, Any]:
    if not path.exists():
        return {"last_posted_at": None, "posts": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"last_posted_at": None, "posts": []}

    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    kept: list[dict[str, Any]] = []
    for item in data.get("posts", []):
        if not isinstance(item, dict):
            continue
        posted_at = item.get("posted_at")
        if posted_at:
            try:
                if datetime.fromisoformat(posted_at) < cutoff:
                    continue
            except ValueError:
                pass
        kept.append(item)

    return {
        "last_posted_at": data.get("last_posted_at"),
        "posts": kept,
    }


def save_history(history: dict[str, Any], path: Path = HISTORY_FILE) -> None:
    atomic_write_text(path, json.dumps(history, indent=2, ensure_ascii=False) + "\n")


class HistoryIndex:
    """Precomputed URL set + title-token index over posted history.

    Matching semantics are identical to comparing every past post with
    ``titles_look_similar``: posts sharing a title token get the full check,
    and for the rest ``SequenceMatcher.quick_ratio()`` (an upper bound on
    ``ratio()``) short-circuits the expensive comparison when it cannot pass.
    Build once per run instead of per candidate.
    """

    def __init__(self, history: dict[str, Any]) -> None:
        self._urls: set[str] = set()
        self._titles: list[tuple[str, str]] = []  # (raw title, normalized title)
        self._token_index: dict[str, list[int]] = {}
        for past in history.get("posts", []):
            if not isinstance(past, dict):
                continue
            past_url = past.get("normalized_url") or normalize_url(
                str(past.get("url", ""))
            )
            if past_url:
                self._urls.add(past_url)
            title = str(past.get("title", ""))
            index = len(self._titles)
            self._titles.append((title, _norm_title(title)))
            for token in title_tokens(title):
                self._token_index.setdefault(token, []).append(index)

    def is_duplicate(self, story: Story) -> bool:
        candidate_url = normalize_url(story.link)
        if candidate_url and candidate_url in self._urls:
            return True
        candidate_norm = _norm_title(story.title)
        if not candidate_norm:
            return False
        candidate_indexes: set[int] = set()
        for token in title_tokens(story.title):
            candidate_indexes.update(self._token_index.get(token, ()))
        for index in candidate_indexes:
            if titles_look_similar(story.title, self._titles[index][0]):
                return True
        for index, (title, norm) in enumerate(self._titles):
            if index in candidate_indexes or not norm:
                continue
            if difflib.SequenceMatcher(None, candidate_norm, norm).quick_ratio() < 0.78:
                continue
            if titles_look_similar(story.title, title):
                return True
        return False


def is_duplicate_story(story: Story, history: dict[str, Any]) -> bool:
    return HistoryIndex(history).is_duplicate(story)


def recent_image_keys(history: dict[str, Any]) -> tuple[set[str], set[str], set[int]]:
    """URLs, exact digests and optional visual fingerprints from posted history."""
    used_urls: set[str] = set()
    used_hashes: set[str] = set()
    used_dhashes: set[int] = set()
    for past in history.get("posts", []):
        if not isinstance(past, dict):
            continue
        image_url = past.get("image_url")
        if image_url:
            norm = normalize_url(str(image_url))
            if norm:
                used_urls.add(norm)
        image_hash = str(past.get("image_hash") or "").strip()
        if image_hash:
            used_hashes.add(image_hash)
        dhash = past.get("image_dhash")
        if isinstance(dhash, int):
            used_dhashes.add(dhash)
    return used_urls, used_hashes, used_dhashes


def can_post_now(
    history: dict[str, Any],
    now: datetime,
    min_hours_between_posts: float,
) -> tuple[bool, str]:
    if min_hours_between_posts <= 0:
        return True, "ok"
    last_posted_raw = history.get("last_posted_at")
    if not last_posted_raw:
        return True, "ok"
    try:
        last_posted = datetime.fromisoformat(str(last_posted_raw))
        if last_posted.tzinfo is None:
            last_posted = last_posted.replace(tzinfo=UTC)
    except ValueError:
        return True, "ok"

    elapsed_hours = (now - last_posted).total_seconds() / 3600
    if elapsed_hours < min_hours_between_posts:
        remaining = min_hours_between_posts - elapsed_hours
        return False, f"cooldown_active ({remaining:.1f}h remaining)"
    return True, "ok"


def story_age_hours(story: Story, now: datetime) -> float | None:
    if not story.published or story.published == "Unknown":
        return None
    try:
        published = datetime.fromisoformat(story.published)
    except ValueError:
        return None
    if published.tzinfo is None:
        published = published.replace(tzinfo=UTC)
    return (now - published).total_seconds() / 3600


def is_current_news(story: Story, now: datetime, max_age_hours: float) -> bool:
    """Recheck queued leads too: first-seen time may be much newer than the event."""
    age = story_age_hours(story, now)
    return (
        age is not None
        and 0 <= age <= max_age_hours
        and not RETROSPECTIVE_PATTERN.search(story.title)
    )


def count_independent_sources(story: Story, candidates: list[Story]) -> int:
    """Distinct sources (including this story's own) covering the same story."""
    sources = {story.source.strip().lower()}
    story_tokens = title_tokens(story.title)
    story_norm = _norm_title(story.title)
    for other in candidates:
        if other is story or other.link == story.link:
            continue
        source_key = other.source.strip().lower()
        if source_key in sources:
            continue
        # Cheap reject: no shared token and the ratio upper bound cannot pass.
        if story_tokens.isdisjoint(title_tokens(other.title)):
            other_norm = _norm_title(other.title)
            if (
                not other_norm
                or difflib.SequenceMatcher(None, story_norm, other_norm).quick_ratio()
                < 0.78
            ):
                continue
        if titles_look_similar(story.title, other.title):
            sources.add(source_key)
    return len(sources)


def has_corroboration(story: Story, candidates: list[Story]) -> bool:
    """True when a *different* source in the same batch covers the same story."""
    return count_independent_sources(story, candidates) >= 2


def _is_first_party_source(story: Story) -> bool:
    return any(marker in story.source.lower() for marker in FIRST_PARTY_SOURCE_MARKERS)


def is_breaking_story(
    story: Story,
    candidates: list[Story],
    now: datetime,
    min_score: int = DEFAULT_BREAKING_MIN_SCORE,
    max_age_hours: float = DEFAULT_BREAKING_MAX_AGE_HOURS,
    min_independent_sources: int = DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES,
) -> tuple[bool, str]:
    """Classify a story for the breaking lane (cooldown bypass only).

    Breaking = fresh (<= max_age_hours) and score >= min_score, AND either a
    STRONG breaking headline signal (qualifies alone), a MODERATE signal
    corroborated by >= min_independent_sources independent sources, or a
    MODERATE release announcement from a verified first-party (vendor/lab)
    source true release verbs with no rumor/preview/leak language. Generic
    words like "exploit" alone therefore never trigger the lane.
    """
    if not is_current_news(story, now, max_age_hours):
        return False, ""
    if story.score < min_score:
        return False, ""
    if STRONG_BREAKING_PATTERN.search(story.title or ""):
        return True, "breaking_strong"
    if MODERATE_BREAKING_PATTERN.search(story.title or ""):
        if count_independent_sources(story, candidates) >= min_independent_sources:
            return True, "breaking_corroborated"
        if (
            _is_first_party_source(story)
            and RELEASE_VERB_PATTERN.search(story.title or "")
            and not NON_RELEASE_PATTERN.search(story.title or "")
        ):
            return True, "breaking_first_party"
    return False, ""
