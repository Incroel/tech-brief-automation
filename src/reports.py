"""Run-report generation (news_candidates.md/json, feed_status.json)."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from .ai import fallback_caption, generate_ai_caption
from .config import OUTPUT_DIR
from .models import Story


def write_outputs(
    stories: list[Story],
    feeds: list[dict[str, Any]],
    max_stories: int,
    run_summary: dict[str, Any] | None = None,
) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    selected = stories[:max_stories]
    if run_summary is None:
        for story in selected:
            if story.ai_status == "not_requested":
                caption, status, reason = generate_ai_caption(story)
                story.ai_caption = caption or fallback_caption(story)
                story.ai_status = status
                story.ai_reason = reason

    now = datetime.now(UTC).isoformat()
    report = {
        "generated_at": now,
        "notice": "Candidates are RSS leads. Only AI-approved stories with valid credentials are auto-posted.",
        "run_summary": run_summary or {},
        "feed_status": feeds,
        "candidate_count": len(selected),
        "stories": [asdict(story) for story in selected],
    }
    (OUTPUT_DIR / "news_candidates.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    lines = [
        "# The Tech Brief | Automation run log",
        "",
        f"Generated: {now}",
        "",
    ]
    if run_summary:
        lines += [
            f"- **Auto-post enabled:** {run_summary.get('auto_post_enabled')}",
            f"- **Fresh (unposted) candidates:** {run_summary.get('fresh_candidates')}",
            f"- **Posts published this run:** {run_summary.get('posts_published')}",
            f"- **Cooldown check:** {run_summary.get('cooldown_status')}",
            f"- **Breaking evaluated:** {run_summary.get('breaking_evaluated', 0)}",
            f"- **Pending candidates:** {run_summary.get('pending_candidates', 0)}",
            f"- **AI cache hits (saved calls):** {run_summary.get('ai_cache_hits', 0)}",
            "",
        ]
    if not selected:
        lines += [
            "No fresh stories matched the configured feeds and lookback window.",
            "",
        ]
    for index, story in enumerate(selected, 1):
        lines += [
            f"## {index}. {story.title}",
            "",
            f"- **Publisher:** {story.source}",
            f"- **Published:** {story.published}",
            f"- **Relevance score:** {story.score}",
            f"- **Article:** {story.link}",
            f"- **Visual format:** Branded card (1080x1080 feed / 1080x1920 story)",
            f"- **AI status:** {story.ai_status}",
            f"- **AI decision note:** {story.ai_reason or 'None'}",
            f"- **Facebook post status:** {story.post_status}",
            f"- **Facebook post ID:** {story.post_id or 'None'}",
            f"- **Facebook story status:** {story.story_status or 'not_attempted'}",
            f"- **Facebook story ID:** {story.story_post_id or 'None'}",
            "",
            "### RSS summary",
            story.summary or "No summary supplied.",
            "",
            "### Facebook caption",
            story.ai_caption or "No caption generated.",
            "",
            "---",
            "",
        ]
    (OUTPUT_DIR / "news_candidates.md").write_text("\n".join(lines), encoding="utf-8")
    (OUTPUT_DIR / "feed_status.json").write_text(
        json.dumps({"generated_at": now, "feeds": feeds}, indent=2), encoding="utf-8"
    )
