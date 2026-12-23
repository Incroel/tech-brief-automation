"""Shared data model."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Story:
    title: str
    link: str
    source: str
    published: str
    summary: str
    score: int
    image_url: str | None = None
    image_hash: str = ""
    ai_caption: str | None = None
    ai_status: str = "not_requested"
    ai_reason: str | None = None
    post_status: str = "not_attempted"
    post_id: str | None = None
    story_status: str = ""
    story_post_id: str | None = None
    category: str = ""
    categories: list[str] = field(default_factory=list)
    region: str = ""
    first_seen_at: str = ""
    corroborated_at: str = ""
    ai_evaluated_at: str = ""
