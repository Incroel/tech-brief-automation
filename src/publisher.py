"""Facebook publishing: story-image acquisition and Graph API posts."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from html.parser import HTMLParser
from itertools import islice
from typing import Any

from .ai import GEMINI_IMAGE_LIMIT, photo_query, pick_story_image
from .commons import commons_photos, is_commons_image
from .config import (
    DEFAULT_GRAPH_VERSION,
    IMAGE_EXTENSIONS,
    MAX_HTML_BYTES,
    MAX_IMAGE_BYTES,
    env_bool,
)
from .models import Story
from .story_card import editorial_layout, render_feed_card, render_story_card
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


def _permitted(url: str) -> bool:
    hosts = {h.strip().lower() for h in os.getenv("FB_PHOTO_DOMAINS", "").split(",")}
    try:
        parsed = urllib.parse.urlsplit(url)
        return bool(
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.hostname in hosts
            and parsed.port in (None, 443)
            and parsed.username is None
        )
    except ValueError:
        return False


class _PhotoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _permitted(newurl) or is_commons_image(req.full_url):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_photo_client = urllib.request.build_opener(_PhotoRedirect)


def download_image(url: str, timeout: int = 30) -> tuple[bytes | None, str | None]:
    """Download an image with a size cap; return (bytes, content_type) or (None, None)."""
    if not url or urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        return None, None
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "TheTechBriefBot/1.0 (https://github.com/Incroel/tech-brief-automation)"
        },
        method="GET",
    )
    try:
        with _photo_client.open(request, timeout=timeout) as response:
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
        http.client.HTTPException,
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


_PROMOTIONAL_IMAGE = re.compile(
    r"(?:^|[^a-z0-9])(?:logo|icon|avatar|favicon|sprite|badge|emoji|pixel|tracker|"
    r"spinner|placeholder|author|profile|1x1|banner|advert|ads?|promo|newsletter|"
    r"news[-_ ]?feed|default|fallback|social[-_ ]?share)(?:[^a-z0-9]|$)",
    re.I,
)


def _eligible_image_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parsed.path).lower()
        return bool(
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not path.endswith((".svg", ".ico"))
            and not _PROMOTIONAL_IMAGE.search(path)
        )
    except ValueError:
        return False


class _ArticlePreview(HTMLParser):
    """Only use publisher-declared previews, never inline or related-story images."""

    def __init__(self) -> None:
        super().__init__()
        self.images: dict[str, str] = {}
        self.in_body = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body":
            self.in_body = True
        if tag != "meta" or self.in_body:
            return
        fields = dict(attrs)
        key = (fields.get("property") or fields.get("name") or "").lower()
        url = (fields.get("content") or "").strip()
        if key in {"og:image", "twitter:image"} and url:
            self.images.setdefault(key, url)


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
        with _photo_client.open(request, timeout=timeout) as response:
            raw = response.read(MAX_HTML_BYTES)
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
    ):
        return None
    parser = _ArticlePreview()
    try:
        parser.feed(raw.decode("utf-8", errors="ignore"))
    except (AssertionError, ValueError):
        return None
    for key in ("og:image", "twitter:image"):
        if candidate := parser.images.get(key):
            with contextlib.suppress(ValueError):
                resolved = urllib.parse.urljoin(article_url, candidate)
                if _eligible_image_url(resolved):
                    return resolved
    return None


def image_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _image_dhash(data: bytes) -> int | None:
    """Decode a usable photo and compare adjacent luminances on a 9x8 grid."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "GIF")) as image:
            w, h = image.size
            if (
                min(w, h) < 300
                or max(w, h) < 600
                or w * h > 24_000_000
                or max(w, h) > 3 * min(w, h)
            ):
                return None
            pixels = (
                ImageOps.exif_transpose(image)
                .convert("L")
                .resize((9, 8), Image.Resampling.LANCZOS)
                .tobytes()
            )
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    return sum(
        (pixels[y * 9 + x] > pixels[y * 9 + x + 1]) << (y * 8 + x)
        for y in range(8)
        for x in range(8)
    )


def _image_candidates(story: Story, supplied: bool) -> Iterator[tuple[str, str]]:
    if story.image_url:
        yield story.image_url, ""
    if not supplied and (preview := fetch_og_image(story.link)):
        yield preview, ""


def story_image_bytes(
    story: Story,
    used_image_urls: set[str] | None = None,
    used_image_hashes: set[str] | None = None,
    used_image_dhashes: set[int] | None = None,
    *,
    supplied: bytes | None = None,
) -> tuple[bytes | None, str | None]:
    """Prefer a cleared publisher photo, then try Gemini-reviewed Commons photos."""
    story.image_notes.clear()
    story.image_credit = ""
    story.layout = "link"

    def no_photo(reason: str) -> tuple[None, None]:
        story.image_notes.append(reason)
        story.image_url, story.image_hash, story.image_dhash = None, "", None
        return None, None

    if post_mode() == "card":
        story.layout = editorial_layout(story)
        return no_photo("Original graphic selected by card mode.")
    if post_mode() == "link":
        return no_photo("Link mode selected.")
    rank = env_bool("GEMINI_PICK_IMAGE")
    if rank and not (
        os.getenv("GEMINI_API_KEY", "").strip()
        and os.getenv("GEMINI_MODEL", "").strip()
    ):
        return no_photo("Visual review is enabled but unconfigured.")
    seen_urls = set(used_image_urls or ())
    seen_hashes = set(used_image_hashes or ())
    seen_visuals = set(used_image_dhashes or ())

    def check(url: str, credit: str, label: str) -> tuple[bytes, str, str, int] | None:
        if not (is_commons_image(url) if credit else _permitted(url)):
            story.image_notes.append(label + "image host outside the reuse list.")
            return None
        if not _eligible_image_url(url):
            story.image_notes.append(label + "unsuitable filename.")
            return None
        norm = normalize_url(url)
        if norm in seen_urls:
            story.image_notes.append(label + "duplicate URL.")
            return None
        seen_urls.add(norm)
        data: bytes | None
        if supplied is not None:
            data, content_type = supplied, _sniff_image_content_type(supplied, "")
        elif credit:
            data, content_type = download_image(url, timeout=10)
        else:
            data, content_type = download_image(url)
        if not data or not content_type or content_type not in IMAGE_EXTENSIONS:
            story.image_notes.append(label + "download or format failed.")
            return None
        digest = image_sha256(data)
        if digest in seen_hashes:
            story.image_notes.append(label + "duplicate file.")
            return None
        dhash = _image_dhash(data)
        if dhash is None:
            story.image_notes.append(label + "failed size or decoding checks.")
            return None
        # ponytail: dHash handles resizing/recompression, not major crops.
        # Flat graphics have no reliable edges; use their exact digest only.
        if 6 <= dhash.bit_count() <= 58:
            if any((dhash ^ old).bit_count() <= 5 for old in seen_visuals):
                story.image_notes.append(label + "visually similar to another image.")
                return None
            seen_visuals.add(dhash)
        seen_hashes.add(digest)
        return data, content_type, digest, dhash

    for source in ("Publisher", "Commons"):
        if source == "Publisher":
            if not _permitted(story.link):
                story.image_notes.append("Publisher outside the photo reuse list.")
                continue
            candidates = _image_candidates(story, supplied is not None)
        else:
            if not rank or supplied is not None or story.ai_status != "approved":
                break
            query = photo_query(story)
            if not query:
                break
            story.image_notes.append(f"Commons search: {query}.")
            candidates = (
                (url, f"Illustrative photo: Wikimedia Commons ({license_name}) {page}")
                for url, page, license_name in commons_photos(query)
                if normalize_url(url) not in seen_urls
            )
        photos = []
        for index, (url, credit) in enumerate(
            islice(candidates, GEMINI_IMAGE_LIMIT), 1
        ):
            checked = check(url, credit, f"{source} candidate {index}: ")
            if checked:
                photos.append((url, credit, checked))
                if not rank:
                    break
        if not photos:
            continue
        choice: int | None = 0
        if rank:
            filenames = None
            if source == "Commons":
                filenames = [
                    urllib.parse.unquote(url.rsplit("/", 1)[-1]) for url, _, _ in photos
                ]
            choice = pick_story_image(
                story, [item[0] for _, _, item in photos], filenames=filenames
            )
        if choice is None:
            return no_photo("Visual review unavailable or inconclusive.")
        if not 0 <= choice < len(photos):
            story.image_notes.append(f"Visual review rejected all {source} photos.")
            continue
        story.image_url, story.image_credit, selected = photos[choice]
        data, content_type, story.image_hash, story.image_dhash = selected
        story.layout = "photo"
        story.image_notes.append(
            "Passed duplicate checks. "
            + ("Gemini selected the photo." if rank else "Visual review disabled.")
        )
        return data, content_type
    return no_photo("No eligible photo. Share the article link.")


def post_mode() -> str:
    mode = os.getenv("FB_POST_MODE", "").strip().lower()
    return mode if mode in {"photo", "link", "card"} else "photo"


def ensure_hashtags(caption: str) -> str:
    if "#" in caption:
        return caption
    return caption.rstrip() + "\n\n#TechNews #Technology"


def photo_caption(story: Story) -> str:
    caption = ensure_hashtags(story.ai_caption or "")
    if story.link not in caption:
        caption += f"\n\nSource: {story.link}"
    if story.image_credit:
        caption += f"\n\n{story.image_credit}"
    elif story.source and "Image credit:" not in caption:
        caption += f"\n\nImage credit: {story.publisher_label}"
    return caption


def post_image(
    story: Story, photo: bytes | None, *, vertical: bool
) -> tuple[bytes | None, str | None]:
    """Keep the complete photo, removing metadata and any unreviewed GIF frames."""
    from PIL import Image, ImageOps

    if post_mode() == "card":
        renderer = render_story_card if vertical else render_feed_card
        return renderer(story, None)
    if not photo or post_mode() == "link":
        return None, None
    output = io.BytesIO()
    with Image.open(io.BytesIO(photo), formats=("JPEG", "PNG", "GIF")) as image:
        frame = ImageOps.exif_transpose(image).convert("RGB")
        frame.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        frame.info.clear()
        frame.save(output, "JPEG", quality=92)
    return output.getvalue(), "image/jpeg"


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
    used_image_dhashes: set[int] | None = None,
) -> tuple[bool, str | None, str]:
    """Publish a photo story for an approved story (Meta two-step flow).

    1. Upload the image to POST /{page}/photos with published=false.
    2. POST /{page}/photo_stories with the resulting photo_id.
    A photo already used in a published post cannot be reused for a story,
    so the feed-post upload cannot be recycled here. Failure is reported
    to the caller and must never fail the feed post.
    """
    if story.post_status == "published_link" or post_mode() == "link":
        return False, None, "skipped_no_image"
    if story.post_status == "published_photo":
        # A separate Story upload must use the same approved photo, even if
        # the publisher has changed what it serves at that URL.
        if (
            post_mode() == "photo"
            and story.image_hash
            and story.image_url
            and (
                is_commons_image(story.image_url)
                if story.image_credit
                else _permitted(story.link) and _permitted(story.image_url)
            )
        ):
            if image_bytes is None:
                image_bytes, _ = download_image(story.image_url)
            if not image_bytes or image_sha256(image_bytes) != story.image_hash:
                story.image_notes.append("Story skipped: photo changed or unavailable.")
                image_bytes = None
        else:
            image_bytes = None
    else:
        image_bytes, image_content_type = story_image_bytes(
            story,
            used_image_urls,
            used_image_hashes,
            used_image_dhashes,
            supplied=image_bytes,
        )
    try:
        image_bytes, image_content_type = post_image(story, image_bytes, vertical=True)
    except (OSError, ValueError, SyntaxError):
        return False, None, "story_render_failed"
    if (
        not image_bytes
        or not image_content_type
        or image_content_type not in IMAGE_EXTENSIONS
    ):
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


def publish_to_facebook(
    story: Story,
    page_id: str,
    access_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
    image_bytes: bytes | None = None,
    image_content_type: str | None = None,
    used_image_urls: set[str] | None = None,
    used_image_hashes: set[str] | None = None,
    used_image_dhashes: set[int] | None = None,
) -> tuple[bool, str | None, str]:
    """Publish an approved photo, explicit card, or Facebook link share."""
    if not story.ai_caption or story.ai_status != "approved":
        return False, None, "skipped_unapproved_caption"

    effective_token = resolve_page_token(page_id, access_token, graph_version)
    base = (
        f"https://graph.facebook.com/{urllib.parse.quote(graph_version, safe='')}/"
        f"{urllib.parse.quote(page_id, safe='')}"
    )

    if post_mode() != "link":
        photo, _ = story_image_bytes(
            story,
            used_image_urls,
            used_image_hashes,
            used_image_dhashes,
            supplied=image_bytes,
        )
        try:
            image_bytes, image_content_type = post_image(story, photo, vertical=False)
        except (OSError, ValueError, SyntaxError):
            if post_mode() == "card":
                return False, None, "feed_render_failed"
            story.image_notes.append("Photo conversion failed. Share the article link.")
            image_bytes = None
        if (
            image_bytes
            and image_content_type
            and image_content_type in IMAGE_EXTENSIONS
        ):
            caption = (
                photo_caption(story)
                if photo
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
