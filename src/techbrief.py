"""Entrypoint (`python -m src.techbrief`) and backwards-compatible re-exports.

Implementation lives in focused submodules:
  config    paths, constants, keyword/breaking config, env helpers
  models    Story dataclass
  utils     text/URL normalization and title similarity
  feeds     RSS collection (parallel), scoring, sorting
  history   posted-history store, indexed dedup, cooldown/breaking policy
  ai        Editorial gate + caption drafting
  publisher story-image download + Facebook Graph API publishing
  pipeline  candidate selection + publishing orchestration
  reports   run-report (md/json) generation

This module re-exports the public names so existing imports such as
``from src.techbrief import Story, collect_stories, publish_to_facebook``
keep working. Note: when patching in tests, patch the defining module
(e.g. ``src.pipeline.generate_ai_caption``), not this shim.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request  # noqa: F401
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .ai import (
    extract_openrouter_content,
    fallback_caption,
    generate_ai_caption,
    openrouter_model_candidates,
    parse_ai_response,
    sanitize_caption,
)
from .classify import classify_region, classify_story
from .config import (
    CATEGORY_DIVERSITY_MAX_SHARE,
    CATEGORY_DIVERSITY_PENALTY,
    CATEGORY_DIVERSITY_WINDOW_POSTS,
    DEFAULT_BREAKING_COOLDOWN_MINUTES,
    DEFAULT_BREAKING_MAX_AGE_HOURS,
    DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES,
    DEFAULT_BREAKING_MIN_SCORE,
    DEFAULT_GRAPH_VERSION,
    DEFAULT_MIN_SCORE,
    MAX_ARTICLE_AGE_HOURS,
    OUTPUT_DIR,
    env_bool,
    load_dotenv,
)
from .feeds import (
    apply_corroboration_bonuses,
    collect_stories,
    entry_image,
    load_feeds,
    parse_published,
    score_story,
    story_sort_key,
)
from .history import (
    HistoryIndex,
    can_post_now,
    count_independent_sources,
    has_corroboration,
    is_breaking_story,
    is_current_news,
    is_duplicate_story,
    load_history,
    save_history,
    story_age_hours,
)
from .metrics import build_metrics
from .models import Story
from .pending import PENDING_FILE, PendingStore, record_to_story
from .pipeline import select_and_publish
from .publisher import (
    download_image,
    encode_multipart,
    ensure_hashtags,
    fetch_og_image,
    photo_caption,
    publish_to_facebook,
    resolve_page_token,
    story_image_bytes,
)
from .reports import write_outputs
from .state import POLL_STATE_FILE, load_poll_state
from .utils import clean_text, normalize_url, title_tokens, titles_look_similar

__all__ = [
    "HistoryIndex",
    "PendingStore",
    "Story",
    "apply_corroboration_bonuses",
    "build_metrics",
    "can_post_now",
    "classify_region",
    "classify_story",
    "clean_text",
    "collect_stories",
    "count_independent_sources",
    "download_image",
    "encode_multipart",
    "ensure_hashtags",
    "entry_image",
    "env_bool",
    "extract_openrouter_content",
    "fallback_caption",
    "fetch_og_image",
    "generate_ai_caption",
    "has_corroboration",
    "is_breaking_story",
    "is_duplicate_story",
    "load_dotenv",
    "load_feeds",
    "load_history",
    "normalize_url",
    "openrouter_model_candidates",
    "parse_ai_response",
    "parse_published",
    "photo_caption",
    "publish_to_facebook",
    "resolve_page_token",
    "sanitize_caption",
    "save_history",
    "score_story",
    "select_and_publish",
    "story_age_hours",
    "story_image_bytes",
    "story_sort_key",
    "title_tokens",
    "titles_look_similar",
    "write_outputs",
]


def main() -> int:
    load_dotenv()
    lookback = int(float(os.getenv("LOOKBACK_HOURS", str(MAX_ARTICLE_AGE_HOURS))))
    maximum = int(os.getenv("MAX_STORIES", "15"))
    auto_post = env_bool("AUTO_POST", default=False)
    min_post_score = int(os.getenv("MIN_POST_SCORE", str(DEFAULT_MIN_SCORE)))
    min_hours_between_posts = float(os.getenv("MIN_HOURS_BETWEEN_POSTS", "4"))
    max_posts_per_run = int(os.getenv("MAX_POSTS_PER_RUN", "1"))
    max_ai_candidates = int(os.getenv("MAX_AI_CANDIDATES", "5"))
    breaking_min_score = int(
        os.getenv("BREAKING_MIN_SCORE", str(DEFAULT_BREAKING_MIN_SCORE))
    )
    breaking_max_age_hours = float(
        os.getenv("BREAKING_MAX_AGE_HOURS", str(DEFAULT_BREAKING_MAX_AGE_HOURS))
    )
    breaking_cooldown_minutes = float(
        os.getenv("BREAKING_COOLDOWN_MINUTES", str(DEFAULT_BREAKING_COOLDOWN_MINUTES))
    )
    breaking_min_independent_sources = int(
        os.getenv(
            "BREAKING_MIN_INDEPENDENT_SOURCES",
            str(DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES),
        )
    )
    diversity_window = int(
        os.getenv(
            "CATEGORY_DIVERSITY_WINDOW_POSTS", str(CATEGORY_DIVERSITY_WINDOW_POSTS)
        )
    )
    diversity_max_share = float(
        os.getenv("CATEGORY_DIVERSITY_MAX_SHARE", str(CATEGORY_DIVERSITY_MAX_SHARE))
    )
    diversity_penalty = int(
        os.getenv("CATEGORY_DIVERSITY_PENALTY", str(CATEGORY_DIVERSITY_PENALTY))
    )
    page_id = os.getenv("FB_PAGE_ID", "").strip()
    fb_token = os.getenv("FB_PAGE_ACCESS_TOKEN", "").strip()
    graph_version = (
        os.getenv("FB_GRAPH_VERSION", DEFAULT_GRAPH_VERSION).strip()
        or DEFAULT_GRAPH_VERSION
    )
    story_mode = (os.getenv("FB_STORY_MODE", "all") or "all").strip().lower()
    if story_mode not in {"all", "breaking", "off"}:
        story_mode = "all"

    publish_pending_mode = "--publish-pending" in sys.argv
    discovery_only = env_bool("DISCOVERY_ONLY", default=False)
    incremental = env_bool("INCREMENTAL_POLLING", default=False)
    pending_enabled = env_bool("PENDING_QUEUE", default=True)
    pending_min_score = int(os.getenv("PENDING_MIN_SCORE", "18"))
    poll_state_path = Path(os.getenv("POLL_STATE_FILE", str(POLL_STATE_FILE)))
    pending_path = Path(os.getenv("PENDING_FILE", str(PENDING_FILE)))
    poll_state = load_poll_state(poll_state_path) if incremental else None
    pending_store = PendingStore(pending_path) if pending_enabled else None
    source_filter_raw = os.getenv("SOURCE_FILTER", "").strip()
    source_filter = [
        s.strip() for s in source_filter_raw.split(",") if s.strip()
    ] or None
    history = load_history()
    now = datetime.now(UTC)
    run_id = os.getenv("GITHUB_RUN_ID", "") or f"local-{now.timestamp()}"

    def _write_metrics() -> None:
        try:
            metrics = build_metrics(
                list(pending_store.records.values()) if pending_store else [],
                poll_state or {},
                pending_store.stats if pending_store else None,
            )
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            (OUTPUT_DIR / "metrics.json").write_text(
                json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as exc:  # observability must never break a run
            print(f"Metrics write failed: {exc}")

    def _save_pending() -> None:
        if pending_store is not None:
            pending_store.prune(now)
            if pending_store.dirty:
                pending_store.save()

    select_kwargs: dict[str, Any] = dict(
        lookback_hours=lookback,
        min_post_score=min_post_score,
        min_hours_between_posts=min_hours_between_posts,
        max_posts_per_run=max_posts_per_run,
        max_ai_candidates=max_ai_candidates,
        page_id=page_id,
        fb_token=fb_token,
        graph_version=graph_version,
        breaking_min_score=breaking_min_score,
        breaking_max_age_hours=breaking_max_age_hours,
        breaking_cooldown_minutes=breaking_cooldown_minutes,
        breaking_min_independent_sources=breaking_min_independent_sources,
        diversity_window=diversity_window,
        diversity_max_share=diversity_max_share,
        diversity_penalty=diversity_penalty,
        pending_store=pending_store,
        pending_min_score=pending_min_score,
        story_mode=story_mode,
        run_id=run_id,
    )

    if publish_pending_mode:
        pool = (
            [record_to_story(r) for r in pending_store.pending_records()]
            if pending_store
            else []
        )
        stories = pool
        feed_status: list[dict] = []
        evaluated, run_summary = select_and_publish(
            stories=pool, history=history, auto_post=auto_post, **select_kwargs
        )
        if run_summary["posts_published"] > 0:
            save_history(history)
        _save_pending()
        write_outputs(
            evaluated, feed_status, maximum, run_summary=run_summary, history=history
        )
        _write_metrics()
        print(
            f"Publish-pending: pool={len(pool)} published={run_summary['posts_published']} pending={run_summary.get('pending_candidates')} ai_cache_hits={run_summary.get('ai_cache_hits')}"
        )
        for story in evaluated:
            print(
                f"[CANDIDATE score={story.score}] {story.title} -> ai={story.ai_status}, post={story.post_status}"
            )
        return 0

    stories, feed_status = collect_stories(
        lookback,
        source_filter=source_filter,
        poll_state=poll_state,
        poll_state_path=poll_state_path if incremental else None,
    )

    if discovery_only:
        seen = HistoryIndex(history)
        fresh = [
            s
            for s in stories
            if is_current_news(s, now, lookback) and not seen.is_duplicate(s)
        ]
        pool = []
        breaking_count = 0
        if pending_store is not None:
            pool = pending_store.upsert_stories(fresh, now, pending_min_score)
            pool = [
                s
                for s in pool
                if is_current_news(s, now, lookback) and not seen.is_duplicate(s)
            ]
            pool.sort(key=lambda s: -s.score)
            for story in pool:
                breaking, reason = is_breaking_story(
                    story,
                    pool,
                    now,
                    min_score=breaking_min_score,
                    max_age_hours=breaking_max_age_hours,
                    min_independent_sources=breaking_min_independent_sources,
                )
                if breaking:
                    breaking_count += 1
                    pending_store.set_breaking_reason(story.link, reason)
            _save_pending()
        run_summary = {
            "auto_post_enabled": False,
            "fresh_candidates": len(fresh),
            "evaluated_candidates": 0,
            "posts_published": 0,
            "breaking_evaluated": breaking_count,
            "cooldown_status": "discovery_only",
            "ai_cache_hits": pending_store.stats.get("ai_cache_hits", 0)
            if pending_store
            else 0,
            "pending_candidates": pending_store.pending_count() if pending_store else 0,
        }
        write_outputs(pool, feed_status, maximum, run_summary=run_summary)
        _write_metrics()
        github_output = os.getenv("GITHUB_OUTPUT", "").strip()
        if github_output:
            with open(github_output, "a", encoding="utf-8") as handle:
                handle.write(f"breaking_count={breaking_count}\n")
                handle.write(f"pending_count={run_summary['pending_candidates']}\n")
        successful = sum(1 for item in feed_status if item["status"] == "ok")
        unchanged = sum(1 for item in feed_status if item["status"] == "unchanged")
        skipped = sum(1 for item in feed_status if item["status"] == "skipped_not_due")
        failed = sum(1 for item in feed_status if item["status"] == "error")
        print(
            f"Discovery: ok={successful} unchanged={unchanged} skipped_not_due={skipped} failed={failed}"
        )
        print(
            f"Stories collected: {len(stories)}; fresh: {len(fresh)}; pending: {run_summary['pending_candidates']}; breaking: {breaking_count}"
        )
        for item in feed_status:
            detail = (
                item.get("error", "")
                if item["status"] == "error"
                else item.get("stories_added", "")
            )
            print(f"[{item['status'].upper()}] {item['url']} - {detail}")
        for story in pool[:5]:
            print(f"[PENDING score={story.score}] {story.title}")
        return 0

    evaluated, run_summary = select_and_publish(
        stories=stories,
        history=history,
        auto_post=auto_post,
        **select_kwargs,
    )

    if run_summary["posts_published"] > 0:
        save_history(history)
    _save_pending()

    write_outputs(
        evaluated, feed_status, maximum, run_summary=run_summary, history=history
    )
    _write_metrics()

    successful = sum(1 for item in feed_status if item["status"] == "ok")
    failed = len(feed_status) - successful
    print(f"Feeds: {successful} successful, {failed} failed")
    print(
        f"Stories collected: {len(stories)}; fresh: {run_summary['fresh_candidates']}; "
        f"evaluated: {len(evaluated)}; published: {run_summary['posts_published']}"
    )
    for item in feed_status:
        detail = (
            item.get("error", "")
            if item["status"] == "error"
            else item.get("stories_added", "")
        )
        print(f"[{item['status'].upper()}] {item['url']} - {detail}")
    for story in evaluated:
        print(
            f"[CANDIDATE score={story.score}] {story.title} -> ai={story.ai_status}, post={story.post_status}"
        )

    if not stories and not publish_pending_mode:
        print("No stories collected. Check feed_status.json and feeds.txt.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
