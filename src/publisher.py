"""Facebook publishing: story-image acquisition and Graph API posts."""

from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from .ai import GEMINI_IMAGE_LIMIT, pick_story_image
from .config import (
    DEFAULT_GRAPH_VERSION,
    IMAGE_EXTENSIONS,
    MAX_HTML_BYTES,
    MAX_IMAGE_BYTES,
    env_bool,
)
from .models import Story
from .story_card import render_feed_card, render_story_card
from .utils import normalize_url


def _sniff_image_content_type(data: bytes, header_type: str) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif"
    header_type = (header_type or "").split(";", 1)[0].strip().lower()
    return header_type if header_type in IMAGE_EXTENSIONS else None


def _response_content_type(response: Any) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    get_content_type = getattr(headers, "get_content_type", None)
    if callable(get_content_type):
        with contextlib.suppress(Exception):
            return str(get_content_type() or "")
    getter = getattr(headers, "get", None)
    if callable(getter):
        with contextlib.suppress(Exception):
            return str(getter("Content-Type", "") or "")
    return ""


def download_image(url: str, timeout: int = 30) -> tuple[bytes | None, str | None]:
    """Download an image with a size cap; return (bytes, content_type) or (None, None)."""
    if not url or urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        return None, None
    request = urllib.request.Request(
        url, headers={"User-Agent": "TheTechBriefBot/1.0"}, method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            header_type = _response_content_type(response)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    return None, None
                chunks.append(chunk)
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
    ):
        return None, None
    data = b"".join(chunks)
    content_type = _sniff_image_content_type(data, header_type)
    if not content_type:
        return None, None
    return data, content_type


def fetch_og_image(article_url: str, timeout: int = 20) -> str | None:
    """Best-effort og:image / twitter:image extraction from the article page."""
    if not article_url or urllib.parse.urlsplit(article_url).scheme not in {
        "http",
        "https",
    }:
        return None
    request = urllib.request.Request(
        article_url, headers={"User-Agent": "TheTechBriefBot/1.0"}, method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            raw = response.read(MAX_HTML_BYTES)
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
    ):
        return None
    text = raw.decode("utf-8", errors="ignore")
    patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]*>',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]*>',
    ]
    for pattern in patterns:
        tag_match = re.search(pattern, text, flags=re.IGNORECASE)
        if not tag_match:
            continue
        content_match = re.search(
            r'content=["\']([^"\']+)["\']', tag_match.group(0), flags=re.IGNORECASE
        )
        if not content_match:
            continue
        candidate = html.unescape(content_match.group(1).strip())
        resolved = urllib.parse.urljoin(article_url, candidate)
        if urllib.parse.urlsplit(resolved).scheme in {"http", "https"}:
            return resolved
    return None


def image_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_reused_image(
    url: str,
    data: bytes | None,
    used_image_urls: set[str] | None,
    used_image_hashes: set[str] | None,
) -> bool:
    if used_image_urls and url and normalize_url(url) in used_image_urls:
        return True
    return bool(used_image_hashes and data and image_sha256(data) in used_image_hashes)


def story_image_bytes(
    story: Story,
    used_image_urls: set[str] | None = None,
    used_image_hashes: set[str] | None = None,
) -> tuple[bytes | None, str | None]:
    """Feed image first, then the article's og:image. Skips images already in history.

    Records the chosen og URL and SHA-256 digest on the story.
    """
    if story.image_url and not _is_reused_image(
        story.image_url, None, used_image_urls, None
    ):
        data, content_type = download_image(story.image_url)
        if data and not _is_reused_image(
            story.image_url, data, used_image_urls, used_image_hashes
        ):
            story.image_hash = image_sha256(data)
            return data, content_type
    og_url = fetch_og_image(story.link)
    if (
        og_url
        and og_url != story.image_url
        and not _is_reused_image(og_url, None, used_image_urls, None)
    ):
        data, content_type = download_image(og_url)
        if data and not _is_reused_image(
            og_url, data, used_image_urls, used_image_hashes
        ):
            story.image_url = og_url
            story.image_hash = image_sha256(data)
            return data, content_type
    return None, None


def ensure_hashtags(caption: str) -> str:
    if "#" in caption:
        return caption
    return caption.rstrip() + "\n\n#TechNews #Technology"


def photo_caption(story: Story) -> str:
    caption = ensure_hashtags(story.ai_caption or "")
    if story.source and "Image credit:" not in caption:
        caption += f"\n\nImage credit: {story.source}"
    return caption


def should_publish_story(mode: str, breaking: bool, image_url: str | None) -> bool:
    """FB_STORY_MODE gate: all | breaking | off. A story needs a public image URL."""
    normalized = (mode or "all").strip().lower()
    if normalized == "off" or not image_url:
        return False
    if normalized == "all":
        return True
    if normalized == "breaking":
        return bool(breaking)
    return False


def publish_photo_story(
    story: Story,
    page_id: str,
    access_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
    image_bytes: bytes | None = None,
    image_content_type: str | None = None,
    used_image_urls: set[str] | None = None,
    used_image_hashes: set[str] | None = None,
) -> tuple[bool, str | None, str]:
    """Publish a photo story for an approved story (Meta two-step flow).

    1. Upload the image to POST /{page}/photos with published=false.
    2. POST /{page}/photo_stories with the resulting photo_id.
    A photo already used in a published post cannot be reused for a story,
    so the feed-post upload cannot be recycled here. Failure is reported
    to the caller and must never fail the feed post.
    """
    if image_bytes is None:
        image_bytes, image_content_type = story_image_bytes(
            story, used_image_urls, used_image_hashes
        )
    # Render a branded 1080x1920 Story card with the real article photo inside.
    with contextlib.suppress(
        Exception
    ):  # fall back to raw image if card rendering fails
        image_bytes, image_content_type = render_story_card(story, image_bytes)
    if not image_bytes or image_content_type not in IMAGE_EXTENSIONS:
        return False, None, "skipped_no_image"
    effective_token = resolve_page_token(page_id, access_token, graph_version)
    base = (
        f"https://graph.facebook.com/{urllib.parse.quote(graph_version, safe='')}/"
        f"{urllib.parse.quote(page_id, safe='')}"
    )
    upload_body, multipart_type = encode_multipart(
        "", image_bytes, image_content_type, published=False
    )
    ok, photo_id, status = _fb_post(
        f"{base}/photos", upload_body, multipart_type, effective_token
    )
    if not ok:
        return False, None, status
    if not photo_id:
        return False, None, "story_upload_no_photo_id"
    body = urllib.parse.urlencode({"photo_id": photo_id}).encode("utf-8")
    ok, story_id, status = _fb_post(
        f"{base}/photo_stories",
        body,
        "application/x-www-form-urlencoded",
        effective_token,
    )
    if ok:
        return True, story_id, "published_story"
    return False, None, status


def encode_multipart(
    message: str,
    data: bytes,
    content_type: str,
    published: bool | None = None,
) -> tuple[bytes, str]:
    boundary = f"----TechBrief{uuid.uuid4().hex}"
    filename = f"image{IMAGE_EXTENSIONS[content_type]}"
    parts: list[bytes] = [
        f"--{boundary}\r\n".encode(),
        b'Content-Disposition: form-data; name="message"\r\n\r\n',
        message.encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="source"; filename="{filename}"\r\n'.encode(),
        f"Content-Type: {content_type}\r\n\r\n".encode(),
        data,
        b"\r\n",
    ]
    if published is not None:
        parts += [
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="published"\r\n\r\n',
            ("true" if published else "false").encode(),
            b"\r\n",
        ]
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _fb_post(
    endpoint: str, body: bytes, content_type: str, token: str
) -> tuple[bool, str | None, str]:
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": content_type,
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:  # nosec B310
            data = json.loads(response.read().decode("utf-8"))
        post_id = str(data.get("id") or data.get("post_id") or "").strip() or None
        return True, post_id, "ok"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
            detail = str(err_body.get("error", {}).get("message", ""))[:200]
        except Exception:
            detail = str(exc.reason)[:200]
        with contextlib.suppress(Exception):
            exc.close()
        return False, None, f"fb_http_{exc.code}: {detail}"
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as exc:
        return False, None, f"fb_error: {str(exc)[:200]}"


_TOKEN_CACHE: dict[tuple[str, str, str], str] = {}


def resolve_page_token(page_id: str, token: str, graph_version: str) -> str:
    cache_key = (page_id, token, graph_version)
    if cache_key in _TOKEN_CACHE:
        return _TOKEN_CACHE[cache_key]
    endpoint = (
        f"https://graph.facebook.com/{urllib.parse.quote(graph_version, safe='')}/"
        f"{urllib.parse.quote(page_id, safe='')}?fields=access_token"
    )
    request = urllib.request.Request(
        endpoint,
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
            data = json.loads(response.read().decode("utf-8"))
        resolved = str(data.get("access_token", "")).strip() or token
        _TOKEN_CACHE[cache_key] = resolved
        return resolved
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        json.JSONDecodeError,
        TimeoutError,
    ):
        # Fall back to the provided token directly (works for Page tokens and direct System User tokens).
        return token


_SKIP_IMG_MARKERS = (
    "logo",
    "icon",
    "avatar",
    "favicon",
    "sprite",
    "badge",
    "emoji",
    "pixel",
    "tracker",
    "spinner",
    "placeholder",
    "author",
    "profile",
    "1x1",
)
_MIN_ARTICLE_IMAGE_BYTES = 12 * 1024  # skip tiny thumbnails/UI icons


def fetch_article_images(
    article_url: str, max_urls: int = 12, timeout: int = 20
) -> list[str]:
    """Extract candidate image URLs from an article page (og/twitter first, then <img>)."""
    if not article_url or urllib.parse.urlsplit(article_url).scheme not in {
        "http",
        "https",
    }:
        return []
    request = urllib.request.Request(
        article_url, headers={"User-Agent": "TheTechBriefBot/1.0"}, method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            raw = response.read(MAX_HTML_BYTES)
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
    ):
        return []
    text = raw.decode("utf-8", errors="ignore")
    found: list[str] = []
    seen_norm: set[str] = set()

    def _add(raw_url: str) -> None:
        if len(found) >= max_urls:
            return
        candidate = html.unescape(raw_url.strip())
        if not candidate or candidate.startswith("data:"):
            return
        resolved = urllib.parse.urljoin(article_url, candidate)
        parsed = urllib.parse.urlsplit(resolved)
        if parsed.scheme not in {"http", "https"}:
            return
        lower = resolved.lower()
        if lower.endswith((".svg", ".ico")) or any(
            m in parsed.path.lower() for m in _SKIP_IMG_MARKERS
        ):
            return
        norm = normalize_url(resolved)
        if norm in seen_norm:
            return
        seen_norm.add(norm)
        found.append(resolved)

    for pattern in (
        r'<meta[^>]+property=["\']og:image["\'][^>]*>',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]*>',
    ):
        for tag_match in re.finditer(pattern, text, flags=re.IGNORECASE):
            content_match = re.search(
                r'content=["\']([^"\']+)["\']', tag_match.group(0), flags=re.IGNORECASE
            )
            if content_match:
                _add(content_match.group(1))
    for img_match in re.finditer(r"<img\b[^>]*>", text, flags=re.IGNORECASE):
        if len(found) >= max_urls:
            break
        src_match = re.search(
            r'\b(?:data-src|src)=["\']([^"\']+)["\']',
            img_match.group(0),
            flags=re.IGNORECASE,
        )
        if src_match:
            _add(src_match.group(1))
    return found


def story_images(
    story: Story,
    used_image_urls: set[str] | None = None,
    used_image_hashes: set[str] | None = None,
    max_images: int = 5,
) -> list[tuple[str, bytes, str]]:
    """Collect up to max_images unique (url, bytes, content_type) for a story.

    Checks RSS image first, then og:image / article <img> candidates.
    Rejects images already used in history or duplicated within this post.
    """
    rank_images = env_bool("GEMINI_PICK_IMAGE")
    candidate_limit = max(max_images, GEMINI_IMAGE_LIMIT) if rank_images else max_images
    candidates: list[str] = []
    if story.image_url:
        candidates.append(story.image_url)
    candidates.extend(fetch_article_images(story.link, max_urls=candidate_limit * 3))

    collected: list[tuple[str, bytes, str]] = []
    seen_urls: set[str] = set(used_image_urls or ())
    seen_hashes: set[str] = set(used_image_hashes or ())
    for url in candidates:
        if len(collected) >= candidate_limit:
            break
        norm = normalize_url(url)
        if norm and norm in seen_urls:
            continue
        data, content_type = download_image(url)
        if not data or content_type not in IMAGE_EXTENSIONS:
            continue
        if len(data) < _MIN_ARTICLE_IMAGE_BYTES and collected:
            continue
        digest = image_sha256(data)
        if digest in seen_hashes:
            continue
        seen_urls.add(norm)
        seen_hashes.add(digest)
        collected.append((url, data, content_type))
    if rank_images and len(collected) > 1:
        lead_index = pick_story_image(story, [data for _, data, _ in collected])
        if lead_index is not None:
            collected.insert(0, collected.pop(lead_index))
    if collected:
        story.image_url = collected[0][0]
        story.image_hash = image_sha256(collected[0][1])
    return collected[:max_images]


def publish_multi_photo(
    story: Story,
    images: list[tuple[str, bytes, str]],
    base: str,
    effective_token: str,
) -> tuple[bool, str | None, str]:
    """Publish 2+ images in one Facebook feed post using attached_media[]."""
    media_ids: list[str] = []
    for _url, data, content_type in images:
        upload_body, multipart_type = encode_multipart(
            "", data, content_type, published=False
        )
        ok, photo_id, status = _fb_post(
            f"{base}/photos", upload_body, multipart_type, effective_token
        )
        if ok and photo_id:
            media_ids.append(photo_id)
        elif not media_ids:
            return False, None, status
    if len(media_ids) < 2:
        return False, None, "multi_photo_insufficient_uploads"
    payload: dict[str, str] = {"message": photo_caption(story)}
    for idx, media_id in enumerate(media_ids):
        payload[f"attached_media[{idx}]"] = json.dumps({"media_fbid": media_id})
    body = urllib.parse.urlencode(payload).encode("utf-8")
    ok, post_id, status = _fb_post(
        f"{base}/feed", body, "application/x-www-form-urlencoded", effective_token
    )
    if ok:
        return True, post_id, f"published_multi_photo_{len(media_ids)}"
    return False, None, status


def publish_to_facebook(
    story: Story,
    page_id: str,
    access_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
    image_bytes: bytes | None = None,
    image_content_type: str | None = None,
    used_image_urls: set[str] | None = None,
    used_image_hashes: set[str] | None = None,
) -> tuple[bool, str | None, str]:
    """Publish an approved story.

    Default mode ("photo", FB_POST_MODE=photo): download the story image and
    upload it to POST /{page}/photos with the caption (hashtags + image
    credit) — no outbound link in the post. Falls back to the previous
    link-share post (POST /{page}/feed) when no usable image exists or the
    photo upload fails, so a story is never lost over an image problem.
    FB_POST_MODE=link restores link-only posting.
    """
    if not story.ai_caption or story.ai_status != "approved":
        return False, None, "skipped_unapproved_caption"

    effective_token = resolve_page_token(page_id, access_token, graph_version)
    base = (
        f"https://graph.facebook.com/{urllib.parse.quote(graph_version, safe='')}/"
        f"{urllib.parse.quote(page_id, safe='')}"
    )

    mode = (os.getenv("FB_POST_MODE", "photo") or "photo").strip().lower()
    if mode == "photo":
        is_article_photo = image_bytes is not None
        if image_bytes is None:
            max_images = 5
            with contextlib.suppress(ValueError):
                max_images = max(1, int(os.getenv("FB_MAX_POST_IMAGES", "5")))
            collected = story_images(
                story, used_image_urls, used_image_hashes, max_images=max_images
            )
            if len(collected) >= 2:
                ok, post_id, status = publish_multi_photo(
                    story, collected, base, effective_token
                )
                if ok:
                    return True, post_id, status
            if collected:
                _url, image_bytes, image_content_type = collected[0]
                is_article_photo = True
        if image_bytes is None:
            # Fall back to a branded 1080x1080 card when no unique photo exists.
            with contextlib.suppress(Exception):
                image_bytes, image_content_type = render_feed_card(story)
        if image_bytes and image_content_type in IMAGE_EXTENSIONS:
            caption = (
                photo_caption(story)
                if is_article_photo
                else ensure_hashtags(story.ai_caption or "")
            )
            body, multipart_type = encode_multipart(
                caption, image_bytes, image_content_type
            )
            ok, post_id, _status = _fb_post(
                f"{base}/photos", body, multipart_type, effective_token
            )
            if ok:
                return True, post_id, "published_photo"
            # Fall through to the link post below.
    elif mode == "card":
        card_bytes, card_type = None, None
        with contextlib.suppress(Exception):
            card_bytes, card_type = render_feed_card(story)
        if card_bytes and card_type in IMAGE_EXTENSIONS:
            body, multipart_type = encode_multipart(
                ensure_hashtags(story.ai_caption or ""), card_bytes, card_type
            )
            ok, post_id, _status = _fb_post(
                f"{base}/photos", body, multipart_type, effective_token
            )
            if ok:
                return True, post_id, "published_photo"

    body = urllib.parse.urlencode(
        {
            "message": ensure_hashtags(story.ai_caption),
            "link": story.link,
        }
    ).encode("utf-8")
    ok, post_id, status = _fb_post(
        f"{base}/feed", body, "application/x-www-form-urlencoded", effective_token
    )
    if ok:
        return True, post_id, "published_link"
    return False, None, status
