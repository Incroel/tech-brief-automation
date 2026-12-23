"""Text and URL helpers shared by every stage."""

from __future__ import annotations

import difflib
import html
import os
import re
import tempfile
import urllib.parse
from pathlib import Path

from .config import TITLE_STOPWORDS, TRACKING_QUERY_PARAMS


def clean_text(value: str) -> str:
    value = re.sub(r"<[^>]*>", " ", value or "")
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.rstrip("/")
    filtered_query = [
        (key, val)
        for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
        and key.lower() not in TRACKING_QUERY_PARAMS
    ]
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            urllib.parse.urlencode(filtered_query),
            "",
        )
    )


def _norm_title(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return {word for word in words if len(word) > 1 and word not in TITLE_STOPWORDS}


def _tokens_from_norm(norm: str) -> set[str]:
    return {w for w in norm.split() if len(w) > 1 and w not in TITLE_STOPWORDS}


def _similar_from_parts(
    norm_a: str, tokens_a: set[str], norm_b: str, tokens_b: set[str]
) -> bool:
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    # Token-overlap path first (cheap set math, result is OR-ed with ratio).
    if len(tokens_a) >= 4 and len(tokens_b) >= 4:
        overlap = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
        if overlap >= 0.6:
            return True
    # Length upper bound: ratio = 2*M/(len_a+len_b) and M <= min(len_a, len_b),
    # so when the bound is < 0.78 the expensive SequenceMatcher cannot match.
    shortest, longest = (
        (len(norm_a), len(norm_b))
        if len(norm_a) <= len(norm_b)
        else (len(norm_b), len(norm_a))
    )
    if 2 * shortest / (shortest + longest) < 0.78:
        return False
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.78


def titles_look_similar(title_a: str, title_b: str) -> bool:
    norm_a = _norm_title(title_a)
    norm_b = _norm_title(title_b)
    return _similar_from_parts(
        norm_a, _tokens_from_norm(norm_a), norm_b, _tokens_from_norm(norm_b)
    )


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a same-directory temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
