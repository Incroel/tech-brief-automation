"""Persistent pending-candidate queue with AI cache and publish claiming.

File format (v2): {"records": {normalized_url: record}, "stats": {...}}
A legacy bare list is also accepted on load. Records persist across runs so
promising-but-unconfirmed candidates survive cooldowns, gain corroboration
when a second independent source arrives, and never re-call the AI for
unchanged content. Publishing claims a record before the Facebook call to
prevent duplicate posts from overlapping runs.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .ai import sanitize_image_query
from .config import ROOT
from .models import Story
from .utils import atomic_write_text, normalize_url, titles_look_similar

PENDING_FILE = ROOT / "data" / "pending_candidates.json"
TERMINAL_RETENTION_DAYS = 7
PENDING_RETENTION_HOURS = 72


def content_hash(story: Story) -> str:
    payload = f"{story.title}\n{story.link}\n{story.summary}".encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def story_to_record(story: Story, now: datetime) -> dict[str, Any]:
    return {
        "normalized_url": normalize_url(story.link),
        "url": story.link,
        "title": story.title,
        "source": story.source,
        "published": story.published,
        "summary": story.summary,
        "score": story.score,
        "image_url": story.image_url,
        "image_query": sanitize_image_query(story.image_query),
        "category": story.category,
        "categories": list(story.categories),
        "region": story.region,
        "sources": [story.source],
        "status": "pending",
        "first_seen_at": _iso(now),
        "corroborated_at": "",
        "ai_status": "not_requested",
        "ai_reason": None,
        "ai_caption": None,
        "ai_content_hash": "",
        "ai_evaluated_at": "",
        "claimed_at": "",
        "claim_run_id": "",
        "posted_at": "",
        "post_id": None,
        "story_post_id": story.story_post_id,
        "story_status": story.story_status,
        "breaking_reason": "",
        "attempts": 0,
    }


def record_to_story(record: dict[str, Any]) -> Story:
    return Story(
        title=str(record.get("title", "")),
        link=str(record.get("url", "")),
        source=str(record.get("source", "")),
        published=str(record.get("published", "Unknown")),
        summary=str(record.get("summary", "")),
        score=int(record.get("score") or 0),
        image_url=record.get("image_url"),
        image_query=sanitize_image_query(record.get("image_query")),
        ai_caption=record.get("ai_caption"),
        ai_status=str(record.get("ai_status") or "not_requested"),
        ai_reason=record.get("ai_reason"),
        post_status=str(record.get("status") or "not_attempted"),
        post_id=record.get("post_id"),
        story_status=str(record.get("story_status") or ""),
        story_post_id=record.get("story_post_id"),
        category=str(record.get("category") or ""),
        categories=list(record.get("categories") or []),
        region=str(record.get("region") or ""),
        first_seen_at=str(record.get("first_seen_at") or ""),
        corroborated_at=str(record.get("corroborated_at") or ""),
        ai_evaluated_at=str(record.get("ai_evaluated_at") or ""),
    )


class PendingStore:
    def __init__(self, path: Path = PENDING_FILE) -> None:
        self.path = path
        self.records: dict[str, dict[str, Any]] = {}
        self.stats: dict[str, int] = {"ai_calls": 0, "ai_cache_hits": 0}
        self.dirty = False
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            records = data.get("records") or {}
            if isinstance(records, dict):
                self.records = {
                    str(k): v for k, v in records.items() if isinstance(v, dict)
                }
            stats = data.get("stats") or {}
            if isinstance(stats, dict):
                for key in self.stats:
                    if isinstance(stats.get(key), int):
                        self.stats[key] = stats[key]
        elif isinstance(data, list):  # legacy bare-list format
            for record in data:
                if isinstance(record, dict) and record.get("normalized_url"):
                    self.records[str(record["normalized_url"])] = record

    def save(self) -> None:
        payload = {"records": self.records, "stats": self.stats}
        atomic_write_text(
            self.path,
            json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        )
        self.dirty = False

    def get(self, url: str) -> dict[str, Any] | None:
        return self.records.get(normalize_url(url))

    def pending_records(self) -> list[dict[str, Any]]:
        records = [
            r
            for r in self.records.values()
            if r.get("status") in ("pending", "claimed")
        ]
        return sorted(records, key=lambda r: -(int(r.get("score") or 0)))

    def pending_count(self) -> int:
        return len(self.pending_records())

    def upsert_stories(
        self, stories: list[Story], now: datetime, min_score: int
    ) -> list[Story]:
        """Merge fresh stories into the queue; return the pending pool as
        Story objects (existing pending candidates included, so corroboration
        and previously-discovered candidates are not lost between runs)."""
        merged_this_run: set[str] = set()
        for story in stories:
            if story.score < min_score:
                continue
            key = normalize_url(story.link)
            if not key:
                continue
            record = self.records.get(key)
            if record is None:
                # Same development from a different publisher: merge into the
                # existing pending record instead of creating a duplicate.
                for existing in self.records.values():
                    if existing.get("status") not in ("pending", "claimed"):
                        continue
                    if (
                        existing.get("source", "").strip().lower()
                        == story.source.strip().lower()
                    ):
                        continue
                    if titles_look_similar(story.title, str(existing.get("title", ""))):
                        record = existing
                        key = str(existing.get("normalized_url", key))
                        break
            if record is None:
                record = story_to_record(story, now)
                self.records[key] = record
                self.dirty = True
            else:
                sources = record.setdefault("sources", [record.get("source", "")])
                source_key = story.source.strip().lower()
                if source_key not in {str(s).strip().lower() for s in sources}:
                    sources.append(story.source)
                    if not record.get("corroborated_at"):
                        record["corroborated_at"] = _iso(now)
                    self.dirty = True
                if story.score > int(record.get("score") or 0):
                    record["score"] = story.score
                    # Corroboration can raise the score, but the article, copy,
                    # photo and publisher credit must belong to the same URL.
                    if normalize_url(story.link) == record["normalized_url"]:
                        record["title"] = story.title
                        record["summary"] = story.summary
                        record["image_url"] = story.image_url
                        if record.get("ai_content_hash") != content_hash(story):
                            record["image_query"] = ""
                    self.dirty = True
                # A materially updated rejected story may be reconsidered;
                # never reopen already-published stories over minor RSS edits.
                if record.get("status") == "rejected" and record.get(
                    "ai_content_hash"
                ) != content_hash(story):
                    record["status"] = "pending"
                    record["ai_status"] = "not_requested"
                    self.dirty = True
            merged_this_run.add(key)
            # Reflect merged state back onto the in-memory story.
            story.first_seen_at = str(record.get("first_seen_at") or "")
            story.corroborated_at = str(record.get("corroborated_at") or "")
        # Pool = this run's merged stories (live objects) + still-pending
        # records not seen this run (converted back to Story objects).
        pool = [
            s
            for s in stories
            if normalize_url(s.link) in merged_this_run or s.score >= min_score
        ]
        seen_keys = {normalize_url(s.link) for s in pool}
        for record in self.pending_records():
            if record.get("normalized_url") not in seen_keys:
                pool.append(record_to_story(record))
        return pool

    def cached_ai_result(self, story: Story) -> tuple[str, str, str | None, str] | None:
        record = self.get(story.link)
        if not record:
            return None
        if record.get("ai_content_hash") == content_hash(story) and record.get(
            "ai_status"
        ) in (
            "approved",
            "rejected_by_ai",
        ):
            story.image_query = sanitize_image_query(record.get("image_query"))
            return (
                str(record.get("ai_caption") or ""),
                str(record.get("ai_status")),
                record.get("ai_reason"),
                str(record.get("ai_evaluated_at") or ""),
            )
        return None

    def mark_ai_evaluated(
        self,
        story: Story,
        ai_status: str,
        ai_reason: str | None,
        caption: str | None,
        now: datetime,
        was_cached: bool = False,
    ) -> None:
        record = self.get(story.link)
        if record is None:
            return
        if was_cached:
            self.stats["ai_cache_hits"] += 1
        else:
            self.stats["ai_calls"] += 1
            record["ai_status"] = ai_status
            record["ai_reason"] = ai_reason
            record["ai_caption"] = caption
            record["image_query"] = (
                sanitize_image_query(story.image_query)
                if ai_status == "approved"
                else ""
            )
            record["ai_content_hash"] = content_hash(story)
            record["ai_evaluated_at"] = _iso(now)
            if ai_status == "rejected_by_ai":
                record["status"] = "rejected"
        story.ai_evaluated_at = str(record.get("ai_evaluated_at") or "")
        self.dirty = True

    def claim(self, url: str, run_id: str, now: datetime) -> bool:
        """Atomically (within this run's serialized store) claim a pending
        record for publishing. Returns False if already claimed/rejected."""
        record = self.get(url)
        if record is None:
            return True  # no queue configured for this story: proceed as before
        if record.get("status") == "claimed":
            claimed_at = _parse_iso(str(record.get("claimed_at") or ""))
            if claimed_at is not None and (now - claimed_at) < timedelta(minutes=15):
                return False
        if record.get("status") in ("published", "rejected"):
            return False
        record["status"] = "claimed"
        record["claimed_at"] = _iso(now)
        record["claim_run_id"] = run_id
        record["attempts"] = int(record.get("attempts") or 0) + 1
        self.dirty = True
        return True

    def mark_published(
        self,
        url: str,
        post_id: str | None,
        now: datetime,
        story_post_id: str | None = None,
        story_status: str = "",
    ) -> None:
        record = self.get(url)
        if record is None:
            return
        record["status"] = "published"
        record["posted_at"] = _iso(now)
        record["post_id"] = post_id
        if story_post_id is not None or story_status:
            record["story_post_id"] = story_post_id
            record["story_status"] = story_status
        self.dirty = True

    def release_claim(self, url: str, reason: str = "") -> None:
        record = self.get(url)
        if record is None or record.get("status") != "claimed":
            return
        record["status"] = "pending"
        record["claimed_at"] = ""
        record["claim_run_id"] = ""
        if reason:
            record["last_failure"] = reason
        self.dirty = True

    def set_breaking_reason(self, url: str, reason: str) -> None:
        record = self.get(url)
        if record is not None and record.get("breaking_reason") != reason:
            record["breaking_reason"] = reason
            self.dirty = True

    def prune(self, now: datetime) -> int:
        removed = 0
        for key, record in list(self.records.items()):
            status = record.get("status")
            stamp = (
                record.get("posted_at")
                if status in ("published", "rejected")
                else record.get("first_seen_at")
            )
            parsed = _parse_iso(str(stamp or ""))
            if parsed is None:
                continue
            age = now - parsed
            if (
                status in ("published", "rejected")
                and age > timedelta(days=TERMINAL_RETENTION_DAYS)
            ) or (
                status == "pending" and age > timedelta(hours=PENDING_RETENTION_HOURS)
            ):
                del self.records[key]
                removed += 1
        if removed:
            self.dirty = True
        return removed
