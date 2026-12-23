"""Latency/operations metrics derived from pending records + poll state.

Discovery latency = first_seen_at - published_at (only for records with a
real published timestamp). Publication latency = posted_at - published_at.
Percentiles use linear interpolation over the sorted sample.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def _parse_iso(value: Any) -> datetime | None:
    if not value or value == "Unknown":
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _seconds_between(start: Any, end: Any) -> float | None:
    start_dt = _parse_iso(start)
    end_dt = _parse_iso(end)
    if start_dt is None or end_dt is None:
        return None
    return (end_dt - start_dt).total_seconds()


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    fraction = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * fraction


def _latency_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "mean_seconds": None,
            "median_seconds": None,
            "p95_seconds": None,
        }
    median = percentile(values, 50)
    p95 = percentile(values, 95)
    return {
        "count": len(values),
        "mean_seconds": round(sum(values) / len(values), 1),
        "median_seconds": round(median, 1) if median is not None else None,
        "p95_seconds": round(p95, 1) if p95 is not None else None,
    }


def build_metrics(
    pending_records: list[dict[str, Any]],
    poll_state: dict[str, dict[str, Any]],
    pending_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    discovery: list[float] = []
    to_facebook: list[float] = []
    breaking_detected = 0
    breaking_reasons: dict[str, int] = {}
    for record in pending_records:
        published = record.get("published")
        first_seen = record.get("first_seen_at")
        if published and first_seen:
            delta = _seconds_between(published, first_seen)
            if delta is not None and delta >= 0:
                discovery.append(delta)
        if published and record.get("posted_at"):
            delta = _seconds_between(published, record.get("posted_at"))
            if delta is not None and delta >= 0:
                to_facebook.append(delta)
        reason = record.get("breaking_reason") or ""
        if reason:
            breaking_detected += 1
            breaking_reasons[reason] = breaking_reasons.get(reason, 0) + 1

    sources = []
    total_requests = 0
    total_not_modified = 0
    for url, entry in poll_state.items():
        requests = int(entry.get("requests_total") or 0)
        not_modified = int(entry.get("not_modified_total") or 0)
        total_requests += requests
        total_not_modified += not_modified
        sources.append(
            {
                "url": url,
                "feed_title": entry.get("feed_title", ""),
                "requests_total": requests,
                "not_modified_total": not_modified,
                "changes_total": int(entry.get("changes_total") or 0),
                "cache_hit_rate": round(not_modified / requests, 3)
                if requests
                else None,
                "consecutive_errors": int(entry.get("consecutive_errors") or 0),
                "next_poll_at": entry.get("next_poll_at", ""),
            }
        )
    sources.sort(key=lambda s: -s["requests_total"])

    stats = pending_stats or {}
    return {
        "discovery_latency": _latency_stats(discovery),
        "publication_to_facebook_latency": _latency_stats(to_facebook),
        "breaking_candidates_detected": breaking_detected,
        "breaking_by_reason": breaking_reasons,
        "source_requests_total": total_requests,
        "source_not_modified_total": total_not_modified,
        "overall_cache_hit_rate": round(total_not_modified / total_requests, 3)
        if total_requests
        else None,
        "ai_requests_saved": int(stats.get("ai_cache_hits") or 0),
        "ai_requests_made": int(stats.get("ai_calls") or 0),
        "pending_candidates": len(pending_records),
        "sources": sources,
    }
