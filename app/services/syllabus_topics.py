"""Official FPSC CSS syllabus topics (CE-2016 onwards scheme).

Topics are extracted from the single official syllabus PDF published on
fpsc.gov.pk by ``scripts/extract_syllabus.py`` and stored in the
``syllabus_topics`` collection by ``scripts/import_syllabus.py``.

Rules:

- Topics are copied verbatim from the syllabus — nothing is invented.
- Every topic doc has ``status: "draft"`` until a human reviews it.
- Subjects or papers with no extractable syllabus stay ``not-found``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.data.subjects import find_subject_by_title, list_all_subjects

SYLLABUS_TOPICS_COLLECTION = "syllabus_topics"
SYLLABUS_SOURCE_URL = (
    "https://www.fpsc.gov.pk/uploads/syllabus/"
    "1767002683737_Syllabus-for-CE-2016-and-onwards.pdf"
)
SYLLABUS_SOURCE_NAME = "FPSC Revised Syllabi for CSS CE-2016 and onwards"

STATUS_DRAFT = "draft"
STATUS_NOT_FOUND = "not-found"

# PAPER headings in the syllabus PDF that map to a canonical subject but
# whose titles do not match ``app.data.subjects`` 1:1.
PAPER_SUBJECT_ALIASES = {
    "islamic studies": "Islamic Studies / Ethics",
    "comparative study of major religions": "Islamic Studies / Ethics",
}

_SUBJECT_TITLE_NORM = {
    re.sub(r"[^A-Z0-9]+", " ", (s["title"] or "").upper()).strip(): s
    for s in list_all_subjects()
}
_SUBJECT_ALIAS_NORM = {
    re.sub(r"[^A-Z0-9]+", " ", k.upper()).strip(): v for k, v in PAPER_SUBJECT_ALIASES.items()
}


def normalize_paper_title(title: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", (title or "").upper()).strip()


def canonical_subject_for_paper(paper_title: str) -> dict | None:
    """Map a syllabus ``PAPER:`` heading to a canonical subject record."""
    norm = normalize_paper_title(paper_title)
    if norm in _SUBJECT_TITLE_NORM:
        return _SUBJECT_TITLE_NORM[norm]
    alias = _SUBJECT_ALIAS_NORM.get(norm)
    if alias:
        return find_subject_by_title(alias)
    # Fall back to a looser contains-match for titles like
    # "ENGLISH (PRECIS & COMPOSITION)" vs "English Precis & Composition".
    compact = norm.replace(" ", "")
    for key, subject in _SUBJECT_TITLE_NORM.items():
        if compact == key.replace(" ", ""):
            return subject
    return None


def subject_key_for(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-") or "subject"


def paper_slug(paper: str, occurrence: int = 1) -> str:
    slug = subject_key_for(paper)
    return slug if occurrence <= 1 else f"{slug}-{occurrence}"


def syllabus_topic_id(subject_title: str, paper: str, occurrence: int, seq: int) -> str:
    return (
        f"syl-{subject_key_for(subject_title)}-"
        f"{paper_slug(paper, occurrence)}-{seq:03d}"
    )


# ---------------------------------------------------------------------------
# Topic text helpers (shared by the extractor and tests)
# ---------------------------------------------------------------------------

_DASH_SPLIT = re.compile(r"\s*-{2,}\s*|\s+—\s+|\s+–\s+")
_WS = re.compile(r"\s+")


def clean_topic_text(text: str) -> str:
    return _WS.sub(" ", (text or "")).strip()


def topic_title(text: str, *, max_len: int = 120) -> str:
    """Short human title for a syllabus topic.

    Prefers the segment before a dash separator (``-----`` style); otherwise
    the first sentence; always capped at ``max_len`` characters.
    """
    cleaned = clean_topic_text(text)
    if not cleaned:
        return ""
    head = _DASH_SPLIT.split(cleaned, maxsplit=1)[0].strip()
    if not head:
        head = cleaned
    sentence = re.split(r"(?<=[.!?])\s+", head, maxsplit=1)[0].strip()
    candidate = sentence or head
    if len(candidate) > max_len:
        candidate = candidate[:max_len].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return candidate.rstrip(" .") or candidate


# ---------------------------------------------------------------------------
# Keyword matcher rebuilt from real syllabus topic titles
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "its", "his",
        "her", "their", "are", "was", "were", "has", "have", "had", "not",
        "but", "all", "any", "can", "will", "would", "should", "into", "over",
        "under", "between", "through", "about", "against", "during", "each",
        "other", "such", "than", "then", "them", "they", "there", "these",
        "those", "what", "when", "where", "which", "while", "who", "whom",
        "why", "how", "also", "been", "being", "does", "did", "done", "only",
        "very", "just", "more", "most", "some", "same", "both", "few", "own",
        "off", "out", "per", "via", "etc", "ie", "eg", "or", "of", "in", "on",
        "at", "to", "by", "as", "is", "it", "be", "an", "a", "no", "so",
    }
)

_WORD = re.compile(r"[a-z][a-z0-9]+", re.I)


def topic_keywords(title: str, text: str = "", *, limit: int = 30) -> list[str]:
    """Derive match keywords from a topic title plus the head of its text.

    Title words come first (they are the most specific); words from the
    opening of the official topic text follow, so dense syllabi like Law —
    where one numbered item lists many Acts — still produce usable keywords.
    Only real words from the official syllabus text are used.
    """
    words = [w.lower() for w in _WORD.findall(title or "")]
    words += [w.lower() for w in _WORD.findall((text or "")[:600])]
    keywords: list[str] = []
    for word in words:
        if len(word) < 4 or word in _STOPWORDS or word in keywords:
            continue
        keywords.append(word)
        if len(keywords) >= limit:
            break
    return keywords


@dataclass(frozen=True)
class TopicMatchRule:
    topic_id: str
    title: str
    keywords: tuple[str, ...]
    pattern: "re.Pattern[str]"

    @property
    def slug(self) -> str:
        return self.topic_id


def _keyword_pattern(keywords: list[str]) -> "re.Pattern[str]":
    parts = []
    for keyword in keywords:
        parts.append(re.escape(keyword).replace(r"\ ", r"\s+") + r"\w*")
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.I)


def build_match_rule(topic: dict) -> TopicMatchRule | None:
    """Compile one syllabus topic doc into a matcher rule."""
    topic_id = topic.get("_id") or topic.get("id")
    title = topic.get("title") or ""
    keywords = topic.get("keywords") or topic_keywords(title, topic.get("text") or "")
    if not topic_id or not keywords:
        return None
    return TopicMatchRule(
        topic_id=topic_id,
        title=title,
        keywords=tuple(keywords),
        pattern=_keyword_pattern(list(keywords)),
    )


def topics_for_subject(topics: list[dict], subject_title: str) -> list[dict]:
    return [t for t in topics if (t.get("subject") or "") == subject_title]


def _topic_hits(topic: dict, lowered: str) -> tuple[set[str], bool]:
    """Return (matched keywords, has_long_hit) for one topic."""
    keywords = topic.get("keywords") or topic_keywords(
        topic.get("title") or "", topic.get("text") or ""
    )
    hits = {
        kw
        for kw in keywords
        if re.search(r"(?<!\w)" + re.escape(kw) + r"\w*", lowered)
    }
    strong = any(len(kw) >= 9 for kw in hits)
    return hits, strong


def _passes_threshold(hits: set[str], strong: bool) -> bool:
    # Require either two distinct keyword hits or one long distinctive hit.
    return bool(hits) and (len(hits) >= 2 or strong)


def tag_with_topics(
    subject_title: str,
    text: str,
    options: list[str] | None,
    topics: list[dict],
) -> dict | None:
    """Deterministic tagger driven by real syllabus topic titles.

    Returns a result dict for the best match, or ``None`` when no topic
    reaches the threshold. When two different topics match almost equally
    well the result has ``ambiguous=True`` — callers should send the
    question to the AI queue instead of trusting the code tag.
    """
    candidates = topics_for_subject(topics, subject_title)
    if not candidates:
        return None
    content = text or ""
    if options:
        content = content + "\n" + " ".join(options)
    if not content.strip():
        return None
    lowered = content.lower()

    scored: list[tuple[int, dict, set[str], bool]] = []
    for topic in candidates:
        hits, strong = _topic_hits(topic, lowered)
        if not _passes_threshold(hits, strong):
            continue
        keywords = topic.get("keywords") or topic_keywords(
            topic.get("title") or "", topic.get("text") or ""
        )
        score = len(hits) * 10 + sum(len(kw) for kw in hits)
        scored.append((score, topic, hits, strong))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_topic, best_hits, _ = scored[0]

    # Ambiguity: a second distinct topic scores nearly as well with its
    # own independent keyword evidence — the question sits on a boundary
    # between two syllabus areas and should go to the AI queue.
    ambiguous = False
    runner_up = None
    for score, topic, hits, _strong in scored[1:]:
        if (
            topic.get("_id") != best_topic.get("_id")
            and score >= best_score * 0.85
            and len(hits) >= 2
        ):
            ambiguous = True
            runner_up = topic
            break

    keywords = best_topic.get("keywords") or topic_keywords(
        best_topic.get("title") or "", best_topic.get("text") or ""
    )
    denom = max(1, min(len(keywords), 6))
    confidence = round(min(1.0, len(best_hits) / denom), 2)
    result = {
        "topicId": best_topic.get("_id") or best_topic.get("id"),
        "topicTitle": best_topic.get("title") or "",
        "topicSlug": best_topic.get("paperSlug") or "",
        "paper": best_topic.get("paper") or "",
        "topicNumber": best_topic.get("topicNumber") or "",
        "confidence": confidence,
        "matchedTerms": tuple(sorted(best_hits))[:5],
        "ambiguous": ambiguous,
    }
    if ambiguous and runner_up is not None:
        result["ambiguousTopicId"] = runner_up.get("_id") or runner_up.get("id")
        result["ambiguousTopicTitle"] = runner_up.get("title") or ""
    return result
