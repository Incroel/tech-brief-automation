"""Persistent per-source polling state for incremental discovery.

State file (JSON, gitignored locally; persisted in CI via actions/cache):
  {source_url: {etag, modified, feed_title, last_checked_at, last_changed_at,
                next_poll_at, consecutive_errors, requests_total,
                not_modified_total, changes_total, last_retry_after_seconds}}

Adaptive intervals: sources that changed recently are re-checked in 5 min,
quiet sources decay to 30-60 min, errors back off exponentially, and a
Retry-After header always wins. All timestamps are ISO-8601 UTC strings.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .config import ROOT

POLL_STATE_FILE = ROOT / "data" / "poll_state.json"

MIN_POLL_INTERVAL_MINUTES = 5
MAX_POLL_INTERVAL_MINUTES = 60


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


def parse_retry_after(value: str | None, now: datetime) -> int | None:
    """Parse a Retry-After header (delta-seconds or HTTP-date) to seconds."""
    if not value:
        return None
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, int((when - now).total_seconds()))


def poll_interval_minutes(entry: dict[str, Any], changed: bool, now: datetime) -> float:
    """Adaptive interval (minutes) until this source is next due."""
    errors = int(entry.get("consecutive_errors") or 0)
    if errors > 0:
        retry_after = entry.get("last_retry_after_seconds")
        backoff = min(
            MAX_POLL_INTERVAL_MINUTES,
            MIN_POLL_INTERVAL_MINUTES * (2 ** min(errors - 1, 4)),
        )
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            return max(backoff, min(retry_after / 60, 1440))
        return backoff
    if changed:
        return MIN_POLL_INTERVAL_MINUTES
    last_changed = _parse_iso(entry.get("last_changed_at"))
    if last_changed is None:
        return 15.0  # never seen a change yet: moderate cadence
    age_hours = (now - last_changed).total_seconds() / 3600
    if age_hours <= 1:
        return 5.0
    if age_hours <= 6:
        return 15.0
    if age_hours <= 24:
        return 30.0
    return float(MAX_POLL_INTERVAL_MINUTES)


def is_due(entry: dict[str, Any] | None, now: datetime) -> bool:
    if not entry:
        return True
    next_poll = _parse_iso(entry.get("next_poll_at"))
    return next_poll is None or next_poll <= now


def record_result(
    entry: dict[str, Any],
    outcome: str,
    now: datetime,
    etag: str | None = None,
    modified: str | None = None,
    feed_title: str | None = None,
    retry_after_seconds: int | None = None,
) -> dict[str, Any]:
    """Update one source's state in place. outcome: changed|unchanged|error."""
    entry = entry or {}
    entry["requests_total"] = int(entry.get("requests_total") or 0) + 1
    entry["last_checked_at"] = _iso(now)
    if feed_title:
        entry["feed_title"] = feed_title
    if outcome == "unchanged":
        entry["not_modified_total"] = int(entry.get("not_modified_total") or 0) + 1
        entry["consecutive_errors"] = 0
        entry.pop("last_retry_after_seconds", None)
    elif outcome == "changed":
        entry["changes_total"] = int(entry.get("changes_total") or 0) + 1
        entry["last_changed_at"] = _iso(now)
        entry["consecutive_errors"] = 0
        entry.pop("last_retry_after_seconds", None)
        if etag:
            entry["etag"] = etag
        if modified:
            entry["modified"] = modified
    else:  # error
        entry["consecutive_errors"] = int(entry.get("consecutive_errors") or 0) + 1
        if retry_after_seconds is not None:
            entry["last_retry_after_seconds"] = retry_after_seconds
    if etag and outcome != "error":
        entry["etag"] = etag
    if modified and outcome != "error":
        entry["modified"] = modified
    interval = poll_interval_minutes(entry, outcome == "changed", now)
    entry["next_poll_at"] = _iso(now + timedelta(minutes=interval))
    return entry


def load_poll_state(path: Path = POLL_STATE_FILE) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def save_poll_state(
    state: dict[str, dict[str, Any]], path: Path = POLL_STATE_FILE
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
