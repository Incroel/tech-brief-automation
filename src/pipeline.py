"""Selection + publishing orchestration (AI gate, cooldowns, breaking lane)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from .ai import fallback_caption, generate_ai_caption
from .classify import classify_story
from .config import (
    CATEGORY_DIVERSITY_MAX_SHARE,
    CATEGORY_DIVERSITY_PENALTY,
    CATEGORY_DIVERSITY_WINDOW_POSTS,
    DEFAULT_BREAKING_COOLDOWN_MINUTES,
    DEFAULT_BREAKING_MAX_AGE_HOURS,
    DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES,
    DEFAULT_BREAKING_MIN_SCORE,
    MAX_ARTICLE_AGE_HOURS,
)
from .history import (
    HistoryIndex,
    can_post_now,
    is_breaking_story,
    is_current_news,
    recent_image_keys,
)
from .models import Story
from .pending import PendingStore
from .publisher import (
    post_mode,
    publish_photo_story,
    publish_to_facebook,
    should_publish_story,
)
from .utils import normalize_url


def _ensure_category(story: Story) -> str:
    if not story.category:
        primary, secondary = classify_story(
            story.title, summary=story.summary, source=story.source
        )
        story.category = primary
        story.categories = [primary, *secondary]
    return story.category


def _recent_category_counts(history: dict[str, Any], window: int) -> Counter:
    counts: Counter = Counter()
    if window <= 0:
        return counts
    for post in history.get("posts", [])[-window:]:
        if not isinstance(post, dict):
            continue
        category = (
            post.get("category")
            or classify_story(
                str(post.get("title", "")), source=str(post.get("source", ""))
            )[0]
        )
        counts[category] += 1
    return counts


def _diversity_adjusted_order(
    candidates: list[Story],
    history: dict[str, Any],
    now: datetime,
    breaking_min_score: int,
    breaking_max_age_hours: float,
    breaking_min_independent_sources: int,
    diversity_window: int,
    diversity_max_share: float,
    diversity_penalty: int,
) -> list[Story]:
    """Soft editorial diversity: candidates whose primary category already
    dominates the recent publishing window are demoted in evaluation order.
    Breaking-eligible stories are exempt — genuine breaking news is never
    suppressed for diversity. Ordering only; scores are untouched."""
    counts = _recent_category_counts(history, diversity_window)
    total = sum(counts.values())
    keyed: list[tuple[int, int, int, Story]] = []
    for index, story in enumerate(candidates):
        category = _ensure_category(story)
        effective = story.score
        if total >= 4 and counts.get(category, 0) / total >= diversity_max_share:
            # is_breaking_story short-circuits cheaply on age/score before any
            # corroboration counting, so this stays fast on large batches.
            breaking, _ = is_breaking_story(
                story,
                candidates,
                now,
                min_score=breaking_min_score,
                max_age_hours=breaking_max_age_hours,
                min_independent_sources=breaking_min_independent_sources,
            )
            if not breaking:
                effective -= diversity_penalty
        keyed.append((-effective, -story.score, index, story))
    keyed.sort(key=lambda item: item[:3])
    return [story for _, _, _, story in keyed]


def select_and_publish(
    stories: list[Story],
    history: dict[str, Any],
    auto_post: bool,
    min_post_score: int,
    min_hours_between_posts: float,
    max_posts_per_run: int,
    max_ai_candidates: int,
    page_id: str,
    fb_token: str,
    graph_version: str,
    breaking_min_score: int = DEFAULT_BREAKING_MIN_SCORE,
    breaking_max_age_hours: float = DEFAULT_BREAKING_MAX_AGE_HOURS,
    breaking_cooldown_minutes: float = DEFAULT_BREAKING_COOLDOWN_MINUTES,
    breaking_min_independent_sources: int = DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES,
    diversity_window: int = CATEGORY_DIVERSITY_WINDOW_POSTS,
    diversity_max_share: float = CATEGORY_DIVERSITY_MAX_SHARE,
    diversity_penalty: int = CATEGORY_DIVERSITY_PENALTY,
    pending_store: PendingStore | None = None,
    pending_min_score: int = 18,
    story_mode: str = "all",
    run_id: str = "",
    lookback_hours: float = MAX_ARTICLE_AGE_HOURS,
) -> tuple[list[Story], dict[str, Any]]:
    now = datetime.now(UTC)
    cooldown_ok, cooldown_reason = can_post_now(history, now, min_hours_between_posts)
    breaking_cooldown_ok, breaking_cooldown_reason = can_post_now(
        history, now, breaking_cooldown_minutes / 60
    )
    seen = HistoryIndex(history)
    used_image_urls, used_image_hashes, used_image_dhashes = recent_image_keys(history)

    def eligible(story: Story) -> bool:
        return is_current_news(story, now, lookback_hours) and not seen.is_duplicate(
            story
        )

    fresh_candidates = [story for story in stories if eligible(story)]
    if pending_store is not None:
        merged = pending_store.upsert_stories(fresh_candidates, now, pending_min_score)
        fresh_candidates = [story for story in merged if eligible(story)]
    evaluation_order = _diversity_adjusted_order(
        fresh_candidates,
        history,
        now,
        breaking_min_score=breaking_min_score,
        breaking_max_age_hours=breaking_max_age_hours,
        breaking_min_independent_sources=breaking_min_independent_sources,
        diversity_window=diversity_window,
        diversity_max_share=diversity_max_share,
        diversity_penalty=diversity_penalty,
    )

    evaluated: list[Story] = []
    posts_made = 0
    stories_made = 0
    breaking_evaluated = 0

    for story in evaluation_order[:max_ai_candidates]:
        breaking = False
        breaking_reason = ""
        if auto_post:
            if posts_made >= max_posts_per_run:
                story.post_status = "skipped_run_limit"
                evaluated.append(story)
                continue
            if posts_made and seen.is_duplicate(story):
                story.post_status = "skipped_duplicate"
                evaluated.append(story)
                continue
            breaking, breaking_reason = is_breaking_story(
                story,
                fresh_candidates,
                now,
                min_score=breaking_min_score,
                max_age_hours=breaking_max_age_hours,
                min_independent_sources=breaking_min_independent_sources,
            )
            if breaking:
                breaking_evaluated += 1
                if pending_store is not None:
                    pending_store.set_breaking_reason(story.link, breaking_reason)
            effective_cooldown_ok = cooldown_ok or (breaking and breaking_cooldown_ok)
            if not effective_cooldown_ok:
                reason = breaking_cooldown_reason if breaking else cooldown_reason
                story.post_status = f"skipped_{reason}"
                evaluated.append(story)
                continue
            if story.score < min_post_score:
                story.post_status = (
                    f"skipped_low_score ({story.score} < {min_post_score})"
                )
                evaluated.append(story)
                continue

        caption: str | None = None
        recent = [
            post for post in history.get("posts", [])[-10:] if isinstance(post, dict)
        ]
        cached = (
            pending_store.cached_ai_result(story) if pending_store is not None else None
        )
        # A dry-run approval may predate new coverage of the same event.
        if (
            cached
            and cached[1] == "approved"
            and any(str(post.get("posted_at") or "") > cached[3] for post in recent)
        ):
            cached = None
        if cached is not None:
            caption, ai_status, ai_reason, _evaluated_at = cached
            if pending_store is not None:
                pending_store.mark_ai_evaluated(
                    story, ai_status, ai_reason, caption or None, now, was_cached=True
                )
        else:
            headlines = tuple(
                str(post["title"])[:200] for post in recent if post.get("title")
            )
            caption, ai_status, ai_reason = generate_ai_caption(story, headlines)
            if pending_store is not None:
                pending_store.mark_ai_evaluated(
                    story, ai_status, ai_reason, caption, now
                )
        story.ai_caption = caption or fallback_caption(story)
        story.ai_status = ai_status
        story.ai_reason = (
            f"{breaking_reason}: {ai_reason}" if breaking_reason else ai_reason
        )

        if not auto_post:
            story.post_status = "dry_run_auto_post_disabled"
            if ai_status == "approved":
                if story_mode == "breaking":
                    breaking, _ = is_breaking_story(
                        story,
                        fresh_candidates,
                        now,
                        min_score=breaking_min_score,
                        max_age_hours=breaking_max_age_hours,
                        min_independent_sources=breaking_min_independent_sources,
                    )
                if post_mode() != "link" and should_publish_story(
                    story_mode, breaking, "preview"
                ):
                    story.story_status = "dry_run_preview"
        elif ai_status != "approved":
            story.post_status = f"skipped_{ai_status}"
        elif not page_id or not fb_token:
            story.post_status = "skipped_missing_fb_credentials"
        elif pending_store is not None and not pending_store.claim(
            story.link, run_id or f"selection-{now.timestamp()}", now
        ):
            story.post_status = "skipped_already_claimed"
        else:
            ok, post_id, fb_status = publish_to_facebook(
                story,
                page_id,
                fb_token,
                graph_version,
                used_image_urls=used_image_urls,
                used_image_hashes=used_image_hashes,
                used_image_dhashes=used_image_dhashes,
            )
            story.post_status = fb_status
            story.post_id = post_id
            if ok:
                posts_made += 1
                if fb_status == "published_photo" and should_publish_story(
                    story_mode, breaking, story.image_url or "card"
                ):
                    try:
                        story_ok, story_id, story_status = publish_photo_story(
                            story,
                            page_id,
                            fb_token,
                            graph_version,
                            used_image_urls=used_image_urls,
                            used_image_hashes=used_image_hashes,
                            used_image_dhashes=used_image_dhashes,
                        )
                    except (
                        Exception
                    ) as exc:  # story failure must never fail the feed post
                        story_ok, story_id, story_status = (
                            False,
                            None,
                            f"story_error: {str(exc)[:120]}",
                        )
                    story.story_status = story_status
                    story.story_post_id = story_id
                    if story_ok:
                        stories_made += 1
                elif (
                    story_mode or "all"
                ).strip().lower() != "off" and fb_status == "published_link":
                    story.story_status = "skipped_no_image"
                posted_at = datetime.now(UTC).isoformat()
                history["last_posted_at"] = posted_at
                recorded_image_url = (
                    story.image_url
                    if story.image_hash
                    and (
                        fb_status == "published_photo"
                        or story.story_status == "published_story"
                    )
                    else None
                )
                if recorded_image_url:
                    used_image_urls.add(normalize_url(recorded_image_url))
                    used_image_hashes.add(story.image_hash)
                    if story.image_dhash is not None:
                        used_image_dhashes.add(story.image_dhash)
                history.setdefault("posts", []).append(
                    {
                        "url": story.link,
                        "normalized_url": normalize_url(story.link),
                        "title": story.title,
                        "source": story.source,
                        "posted_at": posted_at,
                        "post_id": post_id,
                        "layout": story.layout
                        if fb_status == "published_photo"
                        else "link",
                        "story_post_id": story.story_post_id,
                        "story_status": story.story_status,
                        "image_url": recorded_image_url,
                        "image_credit": story.image_credit
                        if recorded_image_url
                        else "",
                        "image_hash": story.image_hash if recorded_image_url else "",
                        "image_dhash": story.image_dhash
                        if recorded_image_url
                        else None,
                        "category": _ensure_category(story),
                        "categories": story.categories,
                        "region": story.region,
                        "published_at": story.published,
                        "first_seen_at": story.first_seen_at,
                        "corroborated_at": story.corroborated_at,
                        "ai_evaluated_at": story.ai_evaluated_at,
                    }
                )
                if posts_made < max_posts_per_run:
                    seen = HistoryIndex(history)
                if pending_store is not None:
                    pending_store.mark_published(
                        story.link,
                        post_id,
                        now,
                        story_post_id=story.story_post_id,
                        story_status=story.story_status,
                    )
            elif pending_store is not None:
                pending_store.release_claim(story.link, fb_status)
        evaluated.append(story)

    summary = {
        "auto_post_enabled": auto_post,
        "fresh_candidates": len(fresh_candidates),
        "evaluated_candidates": len(evaluated),
        "posts_published": posts_made,
        "stories_published": stories_made,
        "breaking_evaluated": breaking_evaluated,
        "cooldown_status": cooldown_reason,
        "ai_cache_hits": pending_store.stats.get("ai_cache_hits", 0)
        if pending_store
        else 0,
        "pending_candidates": pending_store.pending_count() if pending_store else 0,
    }
    return evaluated, summary
