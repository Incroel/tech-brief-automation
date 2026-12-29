"""Find Commons photos for visual review. Search filters alone never grant reuse."""

from __future__ import annotations

import json
import re
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from typing import Any
from urllib.parse import unquote, urlencode

_AGENT = "TheTechBriefBot/1.0 (https://github.com/Incroel/tech-brief-automation)"
_LIMIT = 128 * 1024
_UPLOAD = "https://upload.wikimedia.org/wikipedia/commons/"
_FILE = "https://commons.wikimedia.org/wiki/File:"
_METADATA = (
    "LicenseShortName|License|LicenseUrl|UsageTerms|AttributionRequired|"
    "Attribution|Copyrighted|Restrictions|NonFree"
)
_ASSET = re.compile(
    r"(thumb/)?([a-f0-9])/\2[a-f0-9]/"
    r"([a-zA-Z0-9_.,~!$&'()+;=@%-]+\.(?i:jpe?g|png))"
    r"(?(1)/[1-9][0-9]{1,4}px-\3)"
)


def is_commons_image(url: str) -> bool:
    """Accept only direct Commons JPEG/PNG originals or matching thumbnails."""
    if not isinstance(url, str) or not url.startswith(_UPLOAD) or len(url) > 2048:
        return False
    match = _ASSET.fullmatch(url[len(_UPLOAD) :])
    if not match:
        return False
    name = unquote(match[3])
    return name.isprintable() and not re.search(r"[/\\%?#\ufffd]", name)


def _license(metadata: dict[str, Any]) -> str | None:
    fields = {key: item["value"] for key, item in metadata.items()}
    if (
        fields.get("AttributionRequired") != "false"
        or fields.get("Restrictions") != ""
        or fields.get("Attribution", "") != ""
        or fields.get("NonFree", "false") != "false"
    ):
        return None
    label = fields.get("LicenseShortName")
    code = fields.get("License")
    terms = fields.get("UsageTerms")
    link = fields.get("LicenseUrl", "")
    if (
        label == "Public domain"
        and code == "pd"
        and terms == "Public domain"
        and fields.get("Copyrighted") == "False"
        and link == ""
    ):
        return "Public domain"
    # Commons marks CC0 works as copyrighted even with the explicit waiver.
    if (
        label == "CC0"
        and code == "cc0"
        and terms == "Creative Commons Zero, Public Domain Dedication"
        and fields.get("Copyrighted") in ("True", "False")
        and re.fullmatch(
            r"https?://creativecommons\.org/publicdomain/zero/1\.0/(deed\.en)?", link
        )
    ):
        return "CC0"
    return None


def _photo(page: dict[str, Any]) -> tuple[str, str, str] | None:
    info = page["imageinfo"][0]
    if page["ns"] != 6 or not isinstance(info["extmetadata"], dict):
        return None
    label = _license(info["extmetadata"])
    w, h = info["width"], info["height"]
    if not label or type(w) is not int or type(h) is not int:
        return None
    if w < 800 or h < 450 or max(w, h) > 3 * min(w, h):
        return None

    # Drop API tracking parameters and bind the attribution page and thumbnail
    # to the very same original, even when Commons uses its separate thumb host.
    original = info["url"].partition("?")[0]
    if not is_commons_image(original) or original.startswith(_UPLOAD + "thumb/"):
        return None
    name = original.rsplit("/", 1)[1]
    source = _FILE + name
    mime = "image/png" if name.lower().endswith(".png") else "image/jpeg"
    # File pages leave some punctuation literal where upload URLs encode it.
    if info["mime"] != mime or unquote(info["descriptionurl"]) != unquote(source):
        return None
    if w <= 1280:
        return original, source, label
    thumb = info["thumburl"].partition("?")[0]
    thumb = thumb.replace(
        "https://thumb.wikimedia.org/", "https://upload.wikimedia.org/", 1
    )
    expected = _UPLOAD + "thumb/" + original[len(_UPLOAD) :] + "/1280px-" + name
    if thumb == expected and is_commons_image(thumb):
        return thumb, source, label
    return None


def _request(**params: Any) -> dict[str, Any]:
    path = "/w/api.php?" + urlencode(
        dict(
            action="query",
            format="json",
            formatversion=2,
            prop="imageinfo",
            iiprop="url|mime|size|extmetadata",
            iiurlwidth=1280,
            iiextmetadatafilter=_METADATA,
            **params,
        )
    )
    # HTTPSConnection makes a single request and never follows redirects.
    with closing(HTTPSConnection("commons.wikimedia.org", timeout=8)) as client:
        client.request("GET", path, headers={"User-Agent": _AGENT})
        with client.getresponse() as response:
            if response.status != 200:
                return {}
            raw = response.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def commons_photos(query: str) -> list[tuple[str, str, str]]:
    """Return (image URL, Commons file page, license) candidates in relevance order."""
    if not isinstance(query, str) or len(query) > 160:
        return []
    query = " ".join(re.findall(r"[^\W_]+", query))
    if not query:
        return []
    # Keep short phrases like "data center" together. Longer searches may
    # combine several distinct keywords, such as a manufacturer and a product.
    search = f'"{query}"' if query.count(" ") == 1 else query
    try:
        # Wikidata: CC0 license or public-domain copyright status.
        data = _request(
            generator="search",
            gsrsearch=f"{search} filetype:bitmap haswbstatement:P275=Q6938433|P6216=Q19652",
            gsrnamespace=6,
            gsrlimit=15,
        )
        error = data.get("error")
        prefix = data == {"batchcomplete": True} or (
            isinstance(error, dict)
            and error.get("code") == "cirrussearch-too-busy-error"
        )
        if prefix:
            # The filename index is independent of the full-text search service.
            data = _request(
                generator="allimages",
                gaiprefix=query[0].upper() + query[1:] + "_",
                gailimit=25,
            )
    except (HTTPException, OSError, ValueError, RecursionError):
        return []
    result = data.get("query")
    if "error" in data or not isinstance(result, dict):
        return []
    pages = result.get("pages")
    if not isinstance(pages, list):
        return []
    ranked = []
    for page in pages:
        try:
            photo = _photo(page)
            if not photo:
                continue
            if prefix:
                # Prefix matches have no relevance score; favor short JPEG titles.
                rank = (photo[0].lower().endswith(".png"), len(photo[1]))
            else:
                index = page["index"]
                if type(index) is not int or index < 1:
                    continue
                rank = (False, index)
            ranked.append((rank, photo))
        except (AttributeError, IndexError, KeyError, TypeError):
            continue
    return [photo for _, photo in sorted(ranked)]
