"""Branded Facebook Story (1080x1920) and Feed (1080x1350) card renderer."""

from __future__ import annotations

import io
import math
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .models import Story

CARD_WIDTH = 1080
CARD_HEIGHT = 1920
FEED_WIDTH = 1080
FEED_HEIGHT = 1350

_INK = "#080F1C"
_CYAN = "#22D3EE"
_PAPER = "#F5F7FA"
_MINT = "#49E2AD"
_CORAL = "#FF7969"
_AMBER = "#F5AD42"

_FONTS = Path(__file__).resolve().parents[1] / "assets" / "fonts"


@lru_cache(maxsize=64)
def _load_font(
    size: int, *, bold: bool = False, mono: bool = False
) -> ImageFont.FreeTypeFont:
    path = "inter/Inter[opsz,wght].ttf"
    if mono:
        path = "ibmplexmono/IBMPlexMono-Medium.ttf"
    elif bold:
        path = "spacegrotesk/SpaceGrotesk[wght].ttf"
    # Pillow's default shaping engine differs between Windows and Linux.
    font = ImageFont.truetype(_FONTS / path, size, layout_engine=ImageFont.Layout.BASIC)
    if bold and not mono:
        font.set_variation_by_axes([700])
    return font


def _load_photo(data: bytes) -> Image.Image:
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "GIF")) as img:
        if img.width * img.height > 24_000_000:
            raise ValueError("Oversized image")
        return ImageOps.exif_transpose(img).convert("RGB")


def _place_photo(
    canvas: Image.Image, photo: Image.Image, top: int, height: int
) -> None:
    """Keep the complete subject, including text at the edges of screenshots."""
    photo = ImageOps.contain(
        photo, (canvas.width, height), method=Image.Resampling.LANCZOS
    )
    if photo.size != (canvas.width, height):
        backdrop = ImageOps.fit(photo, (108, height // 10)).filter(
            ImageFilter.GaussianBlur(6)
        )
        backdrop = Image.blend(Image.new("RGB", backdrop.size, _INK), backdrop, 0.48)
        canvas.paste(backdrop.resize((canvas.width, height)), (0, top))
    canvas.paste(
        photo, ((canvas.width - photo.width) // 2, top + (height - photo.height) // 2)
    )


def _wrap_text(
    draw,
    text: str,
    font,
    max_width: int,
    max_lines: int,
) -> list[str]:
    """Minimize raggedness; return no lines if the complete text won't fit."""
    words = re.findall(
        r"(?:Grok|GPT|Gemini|Claude|Sonnet|Opus|iPhone|Pixel|Android|Windows|iOS) \d\S*"
        r"|[$€£]?\d[\d,.]* (?:thousand|million|billion|trillion|percent|GB|TB|GHz|hours?)\b\S*"
        r"|\S+",
        " ".join(text.split()),
        re.I,
    )
    if not words or len(words) > 60 or max_lines < 1:
        return []
    widths = [draw.textlength(word, font=font) for word in words]
    space = draw.textlength(" ", font=font)
    if max(widths) > max_width or sum(widths) > max_width * max_lines:
        return []
    best: dict[int, tuple[float, list[str]]] = {0: (0, [])}
    for start in range(len(words)):
        if start not in best:
            continue
        score, lines = best[start]
        if len(lines) >= max_lines:
            continue
        width = -space
        for end in range(start + 1, len(words) + 1):
            width += widths[end - 1] + space
            if width > max_width:
                break
            cost = score + (1 - width / max_width) ** 2
            if words[end - 1].lower() in {
                "a",
                "an",
                "the",
                "of",
                "to",
                "for",
                "in",
                "on",
                "and",
                "with",
            }:
                cost += 0.18
            if (
                start
                and end == len(words)
                and end == start + 1
                and " " not in words[start]
            ):
                cost += 0.4
            if end not in best or cost < best[end][0]:
                best[end] = (cost, [*lines, " ".join(words[start:end])])
    return best.get(len(words), (0, []))[1]


def _block(
    draw,
    text: str,
    top: int,
    bottom: int,
    size: int,
    color: str,
    *,
    bold: bool = True,
    max_lines: int = 5,
    minimum: int = 58,
) -> bool:
    """Fit whole lines in a bounded area, allowing a smaller, better break."""
    best = None
    for px in range(size, minimum - 1, -2):
        if best and px < best[1].size * 0.82:
            break
        font = _load_font(px, bold=bold)
        step = round(px * (1.05 if bold else 1.2))
        lines = _wrap_text(
            draw, text, font, 948, min(max_lines, (bottom - top) // step)
        )
        if not lines or " ".join(lines) != " ".join(text.split()):
            continue
        widths = [font.getlength(line) for line in lines]
        if max(widths) > 948:
            continue
        score = px - 14 * len(lines) - 24 * (1 - min(widths) / max(1, max(widths)))
        if len(lines) > 1 and " " not in lines[-1]:
            score -= 14
        if any(" " not in line for line in lines[1:-1]):
            score -= 12
        if best is None or score > best[0]:
            best = (score, font, step, lines)
    if not best:
        return False
    _, font, step, lines = best
    y = (top + bottom - (len(lines) - 1) * step) // 2
    for line in lines:
        draw.text((66, y), line, font=font, fill=color, anchor="lm")
        y += step
    return True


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


def _headline(story: Story) -> str:
    if story.ai_status == "approved" and story.ai_caption:
        first, sep, _ = story.ai_caption.strip().partition("\n")
        if sep and 4 <= len(first.split()) <= 15 and not first.startswith("#"):
            return first.strip()
    return story.title.strip()


def _figures(story: Story) -> list[tuple[str, str]]:
    """Use only complete amounts or labelled pairs actually present in the lead."""
    if story.ai_status != "approved" or not story.ai_caption:
        return []
    source = f"{story.title} {story.summary}"
    pairs = re.findall(
        r"^([^:\n#]{1,28}): ([$€£]\d{1,5}(?:\.\d\d)?|\d{1,3}(?:\.\d)?%)$",
        story.ai_caption,
        re.M,
    )
    if len(pairs) == 2 and pairs[0][0].casefold() != pairs[1][0].casefold():
        units = {value[0] if value[0] in "$€£" else "%" for _, value in pairs}
        pair_pattern = r"\s*(?:[;,]|\n)\s*".join(
            re.escape(f"{label}: {value}") for label, value in pairs
        )
        if (
            len(units) == 1
            and all(_load_font(45).getlength(label) <= 948 for label, _ in pairs)
            and re.search(r"(?<!\w)" + pair_pattern + r"(?=$|[;,]|\.(?:\s|$))", source)
        ):
            return pairs
    headline = _headline(story)
    amount = r"(?<![\w~+\-])[$€£]\d{1,3}(?:\.\d{1,2})? (?:million|billion|trillion)\b"
    amounts = re.findall(amount, headline, re.I)
    if (
        len(amounts) == 1
        and set(re.findall(amount, source, re.I)) == set(amounts)
        and not re.search(
            r"\b(?:up to|about|around|could|at least|nearly|over|more than|less than|estimated|may|reportedly|roughly|approximately|as much as|projected|potential|expects?|plans? to|seeks?|under)\b",
            headline + " " + source,
            re.I,
        )
    ):
        number, scale = amounts[0].split()
        return [(scale, number)]
    return []


def editorial_layout(story: Story, has_photo: bool = False) -> str:
    if story.category == "cybersecurity-privacy":
        return "security"
    figures = _figures(story)
    if figures:
        return "comparison" if len(figures) == 2 else "number"
    return "photo" if has_photo else "headline"


def _illustration(draw, y: int, accent: str, category: str) -> None:
    """Original editorial artwork, with no external assets or factual labels."""
    for x in range(0, 1080, 36):
        for row in range(-6, 7):
            draw.ellipse(
                (x - 2, y + row * 36 - 2, x + 2, y + row * 36 + 2), fill="#31435A"
            )
    if category == "cybersecurity-privacy":
        for r in range(202, 470, 38):
            draw.arc(
                (540 - r, y - r // 2, 540 + r, y + r // 2),
                0,
                360,
                fill="#633846",
                width=3,
            )
        draw.arc((424, y - 197, 656, y + 35), 180, 360, fill=accent, width=38)
        draw.rectangle((424, y - 82, 460, y + 10), fill=accent)
        draw.rectangle((619, y - 82, 656, y + 10), fill=accent)
        draw.rounded_rectangle((369, y - 45, 711, y + 182), 34, fill=accent)
        draw.ellipse((500, y + 2, 580, y + 82), fill=_INK)
        draw.polygon(
            [(528, y + 46), (552, y + 46), (568, y + 134), (512, y + 134)], fill=_INK
        )
    elif category in {
        "artificial-intelligence",
        "quantum-computing",
        "scientific-research",
        "space-aerospace",
    }:
        for i in range(27):
            angle = i * math.pi / 26
            radius = 180 + 226 * math.cos(angle) ** 2
            x = round(540 + 72 * math.cos(angle))
            draw.ellipse(
                (x - radius, y - 194, x + radius, y + 194), outline=accent, width=3
            )
        draw.ellipse((490, y - 50, 590, y + 50), fill=accent)
    elif category == "software-developer-tools":
        for x, direction in ((200, 1), (880, -1)):
            draw.line(
                [
                    (x + direction * 168, y - 154),
                    (x, y),
                    (x + direction * 168, y + 154),
                ],
                fill=accent,
                width=50,
                joint="curve",
            )
        draw.polygon(
            [(432, y + 180), (590, y - 180), (648, y - 180), (490, y + 180)],
            fill=_PAPER,
        )
    else:
        for i in range(4):
            baseline = y + 105 - i * 70
            points = [
                (540, baseline - 133),
                (930, baseline),
                (540, baseline + 133),
                (150, baseline),
            ]
            draw.polygon(
                points, fill=accent if i == 3 else "#10263D", outline=accent, width=5
            )
        for i in range(1, 10):
            for side in (-1, 1):
                x = 540 + side * i * 39
                draw.line(
                    (x, baseline - 133 + i * 13.3, x - side * 390, baseline + i * 13.3),
                    fill=_INK,
                    width=3,
                )


def _render_card(
    story: Story, width: int, height: int, image_bytes: bytes | None = None
) -> tuple[bytes, str]:
    layout = editorial_layout(story, bool(image_bytes))
    vertical = height == CARD_HEIGHT
    light = layout == "comparison"
    ink, background = (_INK, _PAPER) if light else (_PAPER, _INK)
    muted = "#485870" if light else "#B9C9DE"
    accent = {"security": _CORAL, "number": _MINT, "comparison": "#0751CD"}.get(
        layout, _AMBER if story.category == "semiconductors-hardware" else _CYAN
    )
    canvas = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(canvas)
    # Reserve controls at both ends of a Story; use the remaining space for
    # a complete supporting sentence from the approved caption when available.
    header, footer = (260, 1630) if vertical else (88, 1265)
    for x in (66, 92, 118):
        draw.polygon(
            [
                (x, header + 25),
                (x + 18, header - 25),
                (x + 36, header - 25),
                (x + 18, header + 25),
            ],
            fill=accent,
        )
    draw.text(
        (174, header),
        "The Tech Brief",
        font=_load_font(56, bold=True),
        fill=ink,
        anchor="lm",
    )
    draw.text(
        (1014, header),
        _format_category_label(story.category),
        font=_load_font(38, mono=True),
        fill=accent,
        anchor="rm",
    )
    top, bottom = header + 82, footer - 78
    headline = _headline(story)
    photo = _load_photo(image_bytes) if layout == "photo" and image_bytes else None
    portrait = photo is not None and photo.height >= photo.width
    if (
        (vertical or layout == "security")
        and not portrait
        and story.ai_status == "approved"
        and story.ai_caption
    ):
        for line in story.ai_caption.splitlines()[1:]:
            line = line.strip()
            if (
                line
                and not line.startswith("#")
                and line.endswith((".", "!", "?"))
                and len(line) <= 118
                and line != headline
            ):
                if _block(
                    draw,
                    line,
                    bottom - 215,
                    bottom,
                    48,
                    muted,
                    bold=False,
                    minimum=42,
                    max_lines=4,
                ):
                    bottom -= 223
                break
    title_top, title_bottom = top, bottom
    if photo is not None:
        title_top = bottom - (380 if portrait and len(headline) <= 60 else 456)
        _place_photo(canvas, photo, top, title_top - top - 26)
    elif layout == "number":
        scale, number = _figures(story)[0]
        title_top = top + 565
        draw.rectangle((0, top, width, title_top - 30), fill=accent)
        for x in range(66, 1015, 24):
            draw.line(
                (x, top, x, top + (53 if (x - 66) % 120 == 0 else 25)),
                fill=_INK,
                width=4,
            )
        size = min(300, int(935 / _load_font(100, bold=True).getlength(number) * 100))
        draw.text(
            (60, top + 214),
            number,
            font=_load_font(size, bold=True),
            fill=_INK,
            anchor="lm",
        )
        draw.text(
            (70, top + 435),
            scale.lower(),
            font=_load_font(96, bold=True),
            fill=_INK,
            anchor="lm",
        )
    elif light:
        title_bottom = bottom - 540
        for i, (label, value) in enumerate(_figures(story)):
            y = title_bottom + 22 + i * 258
            draw.line((66, y, 1014, y), fill=ink, width=3)
            draw.text((66, y + 56), label, font=_load_font(45), fill=ink, anchor="lm")
            draw.text(
                (60, y + 167),
                value,
                font=_load_font(146, mono=True),
                fill=accent if i else ink,
                anchor="lm",
            )
    elif layout == "security":
        _illustration(draw, top + 230, accent, story.category)
        title_top = top + 488
    else:
        title_bottom = bottom - 483
        _illustration(draw, bottom - 230, accent, story.category)
    if len(headline) > 300 or not _block(
        draw, headline, title_top, title_bottom, 112, ink
    ):
        raise ValueError("Headline requires a shorter editorial rewrite")
    draw.line((66, footer - 62, 1014, footer - 62), fill=muted, width=2)
    if story.publisher_label and not _block(
        draw,
        f"Source: {story.publisher_label}",
        footer - 54,
        footer + 54,
        42,
        muted,
        bold=False,
        max_lines=2,
        minimum=36,
    ):
        raise ValueError("Publisher credit is too long")

    out = io.BytesIO()
    canvas.save(out, format="JPEG", quality=90, optimize=True)
    return out.getvalue(), "image/jpeg"


def render_story_card(
    story: Story,
    image_bytes: bytes | None = None,
) -> tuple[bytes, str]:
    """Render a vertical 1080x1920 post-style Story card as JPEG bytes."""
    return _render_card(story, CARD_WIDTH, CARD_HEIGHT, image_bytes=image_bytes)


def render_feed_card(
    story: Story, image_bytes: bytes | None = None
) -> tuple[bytes, str]:
    """Render a 4:5 branded feed card."""
    return _render_card(story, FEED_WIDTH, FEED_HEIGHT, image_bytes)
