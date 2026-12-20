"""Shared helpers for the RAG chunk pipeline.

Pure functions only — no DB or network — so they are unit-testable
offline. Used by ``scripts/build_rag_chunks.py`` and
``scripts/embed_rag_chunks.py``.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

CHUNK_SIZE = 700
CHUNK_OVERLAP = 100
MIN_CHUNK_CHARS = 200

_URDU_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")
_ALNUM_RE = re.compile(r"[A-Za-z0-9\u0600-\u06FF]")
_WS_RE = re.compile(r"\s+")
_PIPE_RE = re.compile(r"\s*\|\s*")

# Project Gutenberg boilerplate markers — everything before the real
# text start is licence/header noise and is cut before chunking.
_GUTENBERG_START_MARKERS = (
    "*** START OF",
    "***START OF THE PROJECT GUTENBERG",
)


def normalize_text(text: str) -> str:
    """Collapse whitespace and table-pipe artifacts into plain text."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _PIPE_RE.sub(" — ", text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


def meaningful_chars(text: str) -> int:
    return len(_ALNUM_RE.findall(text or ""))


def language_of(text: str) -> str:
    """Cheap language tag: 'ur' when Urdu-script chars dominate."""
    sample = (text or "")[:4000]
    if not sample.strip():
        return "en"
    urdu = len(_URDU_RE.findall(sample))
    latin = len(re.findall(r"[A-Za-z]", sample))
    return "ur" if urdu > latin else "en"


def strip_gutenberg_header(text: str) -> str:
    """Drop Project Gutenberg licence/header boilerplate when present."""
    lower = (text or "").lower()
    cut = -1
    for marker in _GUTENBERG_START_MARKERS:
        idx = lower.find(marker.lower())
        if idx >= 0:
            # keep text after the marker line
            nl = text.find("\n", idx)
            end = nl + 1 if nl >= 0 else len(text)
            cut = max(cut, end)
    if cut > 0:
        return text[cut:]
    # Some PG files end the header with an explicit licence block start
    idx = lower.find("start of the project gutenberg")
    if idx >= 0:
        nl = text.find("\n", idx)
        return text[(nl + 1) if nl >= 0 else len(text):]
    return text


def strip_nav_lines(text: str, min_run: int = 6) -> str:
    """Remove runs of short, punctuation-less lines (nav menus, link
    lists, index pages) from *raw* text before chunking.

    A line counts as nav-like when it has 1-4 words and does not end
    with sentence punctuation; runs of ``min_run`` or more consecutive
    such lines are dropped. Legitimate short lists under the run
    threshold are kept.
    """
    lines = (text or "").split("\n")

    def nav_like(ln: str) -> bool:
        s = ln.strip().strip("|").strip()
        if not s:
            return False
        words = s.split()
        if not (1 <= len(words) <= 8):
            return False
        return not re.search(r"[.!?;:]$", s)

    keep: list[str] = []
    run: list[str] = []

    def flush() -> None:
        nonlocal run
        if len(run) >= min_run:
            return  # drop the whole nav run
        keep.extend(run)
        run = []

    for ln in lines:
        if not ln.strip():
            continue  # blank lines neither join nor break a nav run
        if nav_like(ln):
            run.append(ln)
        else:
            flush()
            keep.append(ln)
    flush()
    return "\n".join(keep)


def is_headline_list(chunk: str) -> bool:
    """True for concatenated Title-Case headlines/link lists: no sentence
    punctuation and mostly Capitalised words. Only applies to latin text."""
    if rc_language_is_urdu(chunk):
        return False
    if re.search(r"[.!?…]", chunk):
        return False
    words = [w for w in chunk.split() if w[:1].isalpha()]
    if len(words) < 12:
        return False
    titled = sum(1 for w in words if w[:1].isupper())
    return titled / len(words) > 0.5


def rc_language_is_urdu(text: str) -> bool:
    return language_of(text) == "ur"


def is_nav_like(chunk: str) -> bool:
    """Heuristic: chunks that are mostly short link/index lines are
    navigation or table-of-contents junk, not study content."""
    lines = [ln.strip() for ln in (chunk or "").split("\n") if ln.strip()]
    if len(lines) < 6:
        return False
    short = sum(1 for ln in lines if len(ln.split()) <= 4)
    return short / len(lines) > 0.7


def clean_chunk_text(text: str) -> str:
    """Normalise one chunk: whitespace, pipes, stray markdown noise."""
    text = normalize_text(text)
    # drop lines that are pure punctuation/digits noise
    lines = [ln for ln in text.split("\n") if meaningful_chars(ln) >= 2]
    return "\n".join(lines).strip()


def chunk_text(
    text: str,
    *,
    size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
    min_chars: int = MIN_CHUNK_CHARS,
) -> list[str]:
    """Split *text* into overlapping chunks on word boundaries.

    Returns cleaned chunks only; callers count drops separately via
    :func:`chunk_with_stats`.
    """
    chunks, _stats = chunk_with_stats(text, size=size, overlap=overlap, min_chars=min_chars)
    return chunks


def chunk_with_stats(
    text: str,
    *,
    size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
    min_chars: int = MIN_CHUNK_CHARS,
) -> tuple[list[str], dict]:
    """Like :func:`chunk_text` but also returns drop statistics."""
    stats = {"raw": 0, "kept": 0, "tooShort": 0, "navLike": 0}
    text = strip_gutenberg_header(text or "")
    words = normalize_text(text).split(" ")
    if not words or words == [""]:
        return [], stats

    chunks: list[str] = []
    start = 0
    n = len(words)
    while start < n:
        # take ~size chars worth of words
        buf: list[str] = []
        chars = 0
        i = start
        while i < n and (chars < size or not buf):
            w = words[i]
            buf.append(w)
            chars += len(w) + 1
            i += 1
            if chars >= size and i < n:
                break
        chunk = clean_chunk_text(" ".join(buf))
        stats["raw"] += 1
        if meaningful_chars(chunk) < min_chars:
            stats["tooShort"] += 1
        elif is_nav_like(chunk) or is_headline_list(chunk):
            stats["navLike"] += 1
        else:
            stats["kept"] += 1
            chunks.append(chunk)
        # advance by roughly (size - overlap) chars
        step_words = max(1, int((size - overlap) / 6))
        start += step_words
        if start >= n:
            break
        # ensure progress even for very long words
        if i <= start:
            start = i
    return chunks, stats


def chunk_hash(text: str) -> str:
    """Stable dedupe hash of a cleaned chunk's normalised text."""
    norm = _WS_RE.sub(" ", (text or "").strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def chunk_id(kind: str, source_id: str, page: str, chash: str) -> str:
    raw = f"{kind}|{source_id}|{page or ''}|{chash}"
    return "chunk-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
