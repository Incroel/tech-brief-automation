"""Branded Facebook Story (1080x1920) and Feed (1080x1080) card renderer."""

from __future__ import annotations

import io
from pathlib import Path

from .models import Story

CARD_WIDTH = 1080
CARD_HEIGHT = 1920
FEED_WIDTH = 1080
FEED_HEIGHT = 1080

_BG_COLOR = (11, 18, 32)  # #0B1220 deep slate navy
_GLOW_COLOR = (22, 42, 74)  # subtle top accent panel
_CARD_BG = (17, 27, 46)  # #111B2E
_CARD_BORDER = (46, 65, 98)  # #2E4162
_ACCENT = (56, 189, 248)  # #38BDF8 cyan
_TEXT_PRIMARY = (248, 250, 252)  # #F8FAFC
_TEXT_MUTED = (148, 163, 184)  # #94A3B8
_DIVIDER = (38, 52, 77)  # #26344D

_BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)
_REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def _load_font(size: int, *, bold: bool = False):
    from PIL import ImageFont

    candidates = _BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    for candidate in candidates:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fit_cover_image(image_bytes: bytes, target_w: int, target_h: int):
    """Resize and center-crop source image to exact (target_w, target_h)."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        return ImageOps.fit(
            rgb,
            (target_w, target_h),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )


def _round_mask(size: tuple[int, int], radius: int):
    from PIL import Image, ImageDraw

    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, size[0], size[1]), radius=radius, fill=255)
    return mask


def _wrap_text(
    draw,
    text: str,
    font,
    max_width: int,
    max_lines: int,
) -> list[str]:
    """Wrap text by measured pixel width using draw.textlength()."""
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) == max_lines:
                break
    else:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
    if len(lines) == max_lines and len(" ".join(words)) > len(" ".join(lines)):
        last = lines[-1]
        while last and draw.textlength(f"{last}...", font=font) > max_width:
            last = last[:-1].rstrip()
        lines[-1] = f"{last}..." if last else "..."
    return lines


def _format_category_label(category: str) -> str:
    slug = (category or "").strip().lower()
    labels = {
        "artificial-intelligence": "AI",
        "defence-technology": "DEFENCE",
        "technology-finance": "FINANCE",
        "venture-capital-startups": "STARTUPS",
        "semiconductors-hardware": "CHIPS",
        "cybersecurity-privacy": "SECURITY",
        "robotics-automation": "ROBOTICS",
        "geopolitics-policy": "POLICY",
        "space-aerospace": "SPACE",
        "quantum-computing": "QUANTUM",
        "fintech-blockchain": "FINTECH",
        "biotechnology-medtech": "BIOTECH",
        "energy-storage": "ENERGY",
        "electric-vehicles-transport": "EV",
        "telecommunications": "TELECOM",
        "software-developer-tools": "DEV",
        "consumer-electronics": "DEVICES",
        "gaming": "GAMING",
        "scientific-research": "SCIENCE",
        "agriculture-manufacturing-education": "AGRITECH",
    }
    if slug in labels:
        return labels[slug]
    if slug and slug != "other-technology":
        return slug.split("-", 1)[0].upper()[:12]
    return "TECH"


def _render_card(
    story: Story,
    width: int,
    height: int,
    image_bytes: bytes | None = None,
) -> tuple[bytes, str]:
    """Render a branded The Tech Brief card as JPEG bytes."""
    from PIL import Image, ImageDraw

    canvas = Image.new("RGB", (width, height), _BG_COLOR)
    draw = ImageDraw.Draw(canvas)

    # Subtle top accent band for visual depth.
    draw.ellipse((-220, -320, width + 220, int(height * 0.24)), fill=_GLOW_COLOR)

    is_story = height > width
    card_x = 72 if is_story else 56
    card_w = width - card_x * 2
    pad_x = 48
    inner_w = card_w - pad_x * 2

    # Prepare photo (16:9) if provided and decodable.
    photo = None
    photo_h = 472 if is_story else 360
    if image_bytes:
        try:
            photo = _fit_cover_image(image_bytes, inner_w, photo_h)
        except Exception:
            photo = None

    # Fonts & pixel-measured wrapped copy.
    brand_font = _load_font(30, bold=True)
    meta_font = _load_font(24, bold=False)
    pill_font = _load_font(22, bold=True)
    title_text = story.title.strip()
    if len(title_text) > 95:
        title_font = _load_font(44, bold=True)
        title_line_h = 58
        title_max_lines = 5
    elif photo is None:
        title_font = _load_font(56 if is_story else 52, bold=True)
        title_line_h = 72 if is_story else 68
        title_max_lines = 5
    else:
        title_font = _load_font(50, bold=True)
        title_line_h = 64
        title_max_lines = 4
    title_lines = _wrap_text(draw, title_text, title_font, inner_w, title_max_lines)

    summary_font = _load_font(30, bold=False)
    summary_lines = _wrap_text(
        draw,
        story.summary,
        summary_font,
        inner_w,
        max_lines=3 if photo is None else 2,
    )
    summary_line_h = 42
    footer_font = _load_font(26, bold=True)
    footer_sub_font = _load_font(22, bold=False)

    # Measure dynamic card height so content stays tightly centered.
    header_h = 64
    gap = 32
    content_h = 44 + header_h + gap
    if photo is not None:
        content_h += photo_h + gap
    content_h += len(title_lines) * title_line_h
    if summary_lines:
        content_h += 22 + len(summary_lines) * summary_line_h
    content_h += 40 + 1 + 28 + 64 + 44  # divider + footer + bottom padding

    min_margin = 210 if is_story else 64
    card_top = max(min_margin, (height - content_h) // 2)
    card_bottom = min(height - min_margin, card_top + content_h)

    # Card container with crisp border.
    draw.rounded_rectangle(
        (card_x, card_top, card_x + card_w, card_bottom),
        radius=36,
        fill=_CARD_BG,
        outline=_CARD_BORDER,
        width=3,
    )

    y = card_top + 44

    # Header: cyan badge + brand title + source label.
    badge_size = 52
    draw.rounded_rectangle(
        (card_x + pad_x, y, card_x + pad_x + badge_size, y + badge_size),
        radius=14,
        fill=_ACCENT,
    )
    draw.text(
        (card_x + pad_x + 12, y + 10),
        "TB",
        font=_load_font(24, bold=True),
        fill=_BG_COLOR,
    )
    draw.text(
        (card_x + pad_x + badge_size + 18, y + 2),
        "THE TECH BRIEF",
        font=brand_font,
        fill=_TEXT_PRIMARY,
    )
    source_label = f"Source: {(story.source or 'Tech News').strip()}"[:36]
    draw.text(
        (card_x + pad_x + badge_size + 18, y + 36),
        source_label,
        font=meta_font,
        fill=_TEXT_MUTED,
    )
    # Category pill on the top-right of the card header.
    pill_text = _format_category_label(story.category)
    pill_w = int(draw.textlength(pill_text, font=pill_font)) + 34
    pill_h = 40
    pill_x = card_x + card_w - pad_x - pill_w
    pill_y = y + 8
    draw.rounded_rectangle(
        (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
        radius=20,
        fill=_GLOW_COLOR,
        outline=_ACCENT,
        width=2,
    )
    draw.text((pill_x + 17, pill_y + 7), pill_text, font=pill_font, fill=_ACCENT)
    y += header_h + gap

    # Optional article image with rounded corners.
    if photo is not None:
        mask = _round_mask((inner_w, photo_h), radius=24)
        canvas.paste(photo, (card_x + pad_x, y), mask)
        y += photo_h + gap

    # Headline.
    for line in title_lines:
        draw.text((card_x + pad_x, y), line, font=title_font, fill=_TEXT_PRIMARY)
        y += title_line_h

    # Short summary excerpt.
    if summary_lines:
        y += 22
        for line in summary_lines:
            draw.text((card_x + pad_x, y), line, font=summary_font, fill=_TEXT_MUTED)
            y += summary_line_h

    # Footer divider + CTA.
    footer_y = card_bottom - 44 - 64
    draw.line(
        (card_x + pad_x, footer_y - 24, card_x + card_w - pad_x, footer_y - 24),
        fill=_DIVIDER,
        width=2,
    )
    cta = (
        "Read the full post on our page" if is_story else "Follow The Tech Brief"
    )
    draw.text(
        (card_x + pad_x, footer_y),
        cta,
        font=footer_font,
        fill=_ACCENT,
    )
    draw.text(
        (card_x + pad_x, footer_y + 34),
        "Daily AI, chip & tech updates",
        font=footer_sub_font,
        fill=_TEXT_MUTED,
    )

    out = io.BytesIO()
    canvas.save(out, format="JPEG", quality=90, optimize=True)
    return out.getvalue(), "image/jpeg"


def render_story_card(
    story: Story,
    image_bytes: bytes | None = None,
) -> tuple[bytes, str]:
    """Render a vertical 1080x1920 post-style Story card as JPEG bytes."""
    return _render_card(story, CARD_WIDTH, CARD_HEIGHT, image_bytes=image_bytes)


def render_feed_card(story: Story) -> tuple[bytes, str]:
    """Render a square 1080x1080 branded Feed card (no third-party images)."""
    return _render_card(story, FEED_WIDTH, FEED_HEIGHT, image_bytes=None)
