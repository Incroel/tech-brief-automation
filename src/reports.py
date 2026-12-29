"""Run-report generation (news_candidates.md/json, feed_status.json)."""

from __future__ import annotations

import base64
import json
from dataclasses import asdict
from datetime import UTC, datetime
from html import escape
from typing import Any
from urllib.parse import urlsplit

from .ai import fallback_caption, generate_ai_caption
from .config import OUTPUT_DIR
from .history import recent_image_keys, story_age_hours
from .models import Story
from .publisher import (
    ensure_hashtags,
    photo_caption,
    post_image,
    post_mode,
    story_image_bytes,
)
from .utils import normalize_url


def _link(url: str, label: str) -> str:
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.username is None
        ):
            return f'<a href="{escape(url)}" rel="noreferrer">{label} ↗</a>'
    except ValueError:
        pass
    return ""


def _preview(stories: list[Story], history: dict[str, Any], now: datetime) -> str:
    """Offline review artifact. Only approved candidates may request photo review."""
    keys = recent_image_keys(history)
    approved = sum(s.ai_status == "approved" for s in stories)
    mode = post_mode()
    rows = []
    for index, story in enumerate(stories, 1):
        age = story_age_hours(story, now)
        when = f"{age:.1f} h old" if age is not None else "Date unknown"
        caption = story.ai_caption or ""
        visuals = []
        links = _link(story.link, "Article")
        if story.ai_status == "approved":
            vertical = story.story_status == "dry_run_preview"
            photo, _ = story_image_bytes(story, *keys)
            if photo and story.image_url:
                links += _link(story.image_url, "Photo")
                keys[0].add(normalize_url(story.image_url))
                keys[1].add(story.image_hash)
                if story.image_dhash is not None:
                    keys[2].add(story.image_dhash)
            caption = photo_caption(story) if photo else ensure_hashtags(caption)
            labels: tuple[str, ...]
            if photo:
                labels = ("Feed and Story" if vertical else "Feed",)
            elif mode == "card":
                labels = ("Feed", "Story") if vertical else ("Feed",)
            else:
                visuals.append("<p>Facebook generates the link preview.</p>")
                if vertical:
                    story.story_status = "skipped_no_image"
                labels = ()
            for label in labels:
                try:
                    data, _ = post_image(story, photo, vertical=label == "Story")
                    if not data:
                        continue
                except (OSError, ValueError, SyntaxError):
                    visuals.append(
                        f'<strong role="alert">{label} could not render. Check text length and assets.</strong>'
                    )
                    continue
                encoded = base64.b64encode(data).decode("ascii")
                visuals.append(
                    f"<figure><figcaption>{label} · {escape(story.layout)}</figcaption>"
                    f'<img alt="{label} design for {escape(story.title)}" src="data:image/jpeg;base64,{encoded}"></figure>'
                )
        notes = " ".join(story.image_notes)
        rows.append(f"""<article id="item-{index}">
          <section><small>{index:02} / {escape(story.ai_status)} · {when} · Score {story.score}</small>
          <h2>{escape(story.title)}</h2><b>{escape(story.publisher_label)}</b> {links}
          <p class="copy">{escape(caption)}</p>
          <p><b>Editorial decision</b><br>{escape(story.ai_reason or story.ai_status)}</p>
          {f"<p><b>Artwork</b><br>{escape(notes)}</p>" if notes else ""}
          </section>{"".join(visuals)}</article>""")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'">
    <title>The Tech Brief | Dry run</title>
    <style>
    body{{margin:auto;max-width:1180px;padding:0 4%;background:#f3f5f8;color:#080f1c;font:16px/1.55 system-ui,sans-serif;overflow-wrap:anywhere}}
    header,article{{display:flex;gap:24px;flex-wrap:wrap;padding:32px 0;border-bottom:1px solid #a8b6c9}}
    header{{justify-content:space-between;align-items:end;border-bottom:3px solid #080f1c}}
    h1,h2{{letter-spacing:-.035em;line-height:1.1;margin:.35em 0;text-wrap:balance}}
    h1{{font-size:clamp(30px,4vw,48px)}} h2{{font-size:26px}}
    section{{flex:1 1 300px;max-width:64ch;min-width:0}}
    figure{{margin:0;width:min(100%,360px)}}figure+figure{{width:min(100%,288px)}}
    img{{display:block;width:100%;margin-top:12px;box-shadow:0 3px 12px #080f1c18}}
    small,figcaption{{font:600 14px/1.6 monospace;color:#36526e}}
    a{{display:inline-block;padding:10px 6px;color:#0751b8}}a:focus-visible{{outline:3px solid #0751b8}}
    .copy{{white-space:pre-wrap;background:white;padding:16px;border-left:4px solid #22d3ee}}
    </style></head><body><header><div><b>The Tech Brief</b> / Dry run<h1>Editorial review</h1>
    <small>{now:%d %b %Y · %H:%M UTC} · Nothing published</small></div>
    <b>{len(stories)} candidates · {approved} AI approved</b></header>
    <main>{"".join(rows) or "<p>No candidates to review.</p>"}</main></body></html>"""


def write_outputs(
    stories: list[Story],
    feeds: list[dict[str, Any]],
    max_stories: int,
    run_summary: dict[str, Any] | None = None,
    history: dict[str, Any] | None = None,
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

    timestamp = datetime.now(UTC)
    now = timestamp.isoformat()
    if (
        run_summary
        and run_summary.get("auto_post_enabled") is False
        and run_summary.get("cooldown_status") != "discovery_only"
    ):
        (OUTPUT_DIR / "preview.html").write_text(
            _preview(selected, history or {}, timestamp), encoding="utf-8"
        )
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
            f"- **Image:** {story.image_url or 'None'}",
            f"- **Image credit:** {story.image_credit or ('Publisher' if story.image_hash else 'None')}",
            f"- **Artwork:** {story.layout or 'Not rendered'} {' '.join(story.image_notes)}",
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
            photo_caption(story)
            if story.image_hash and story.post_status != "published_link"
            else story.ai_caption or "No caption generated.",
            "",
            "---",
            "",
        ]
    (OUTPUT_DIR / "news_candidates.md").write_text("\n".join(lines), encoding="utf-8")
    (OUTPUT_DIR / "feed_status.json").write_text(
        json.dumps({"generated_at": now, "feeds": feeds}, indent=2), encoding="utf-8"
    )
