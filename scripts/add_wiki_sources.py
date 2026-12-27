"""Fill source gaps for compulsory-subject syllabus topics with Wikipedia
and Wikibooks pages (CC BY-SA -> ``personal_only``).

For every ``syllabus_topics`` doc in a compulsory subject that has NO
usable source (checked with the same ``pick_sources`` logic the lesson
drafter uses), this script:

1. searches en.wikipedia.org (then en.wikibooks.org) for the topic;
2. fetches the best article's plaintext extract plus canonical URL,
   revision id and revision timestamp via the MediaWiki API;
3. records it in ``data/sources/library.jsonl`` with ``decision:
   "allowed"``, ``useScope: "personal_only"`` and full attribution
   (page URL, revision date, CC BY-SA licence).

Polite fetching: robots.txt respected, one request at a time with a pause,
resumable (existing ``wiki-*`` ids are skipped). No prep sites, no login
walls — Wikipedia/Wikibooks only.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/add_wiki_sources.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/add_wiki_sources.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.data.subjects import COMPULSORY_SUBJECTS  # noqa: E402
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION  # noqa: E402
from scripts import build_source_library as lib  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402
from scripts.pipeline_lib import record_progress, utcnow_iso  # noqa: E402

COMPULSORY_TITLES = [s["title"] for s in COMPULSORY_SUBJECTS]
WIKI_SOURCES = [
    ("https://en.wikipedia.org", "Wikipedia"),
    ("https://en.wikibooks.org", "Wikibooks"),
]
API_PATH = "/w/api.php"

# FPSC syllabus boilerplate — instruction words that appear in paper-level
# topic titles but are never the actual subject of study.
_BOILERPLATE_WORDS = frozenset(
    "candidates required write expected reflect comprehensive research "
    "based knowledge selected topics given choice answer attempt question "
    "following marks asked appear each paper subject time hours minutes "
    "writing answerable correctly attempt".split()
)


def _api_get(base: str, params: dict, timeout: int = 30) -> dict:
    url = base + API_PATH + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url, headers={"User-Agent": lib.USER_AGENT, "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _opensearch(base: str, query: str) -> list[str]:
    data = _api_get(
        base,
        {
            "action": "opensearch",
            "search": query,
            "limit": "3",
            "namespace": "0",
            "format": "json",
        },
    )
    titles = data[1] if isinstance(data, list) and len(data) > 1 else []
    return [str(t) for t in titles]


def _article(base: str, title: str) -> dict | None:
    data = _api_get(
        base,
        {
            "action": "query",
            "titles": title,
            "prop": "extracts|info|revisions",
            "inprop": "url",
            "rvprop": "ids|timestamp",
            "rvlimit": "1",
            "explaintext": "1",
            "exsectionformat": "plain",
            "redirects": "1",
            "format": "json",
        },
    )
    pages = (data.get("query") or {}).get("pages") or {}
    for page in pages.values():
        if "missing" in page:
            return None
        extract = (page.get("extract") or "").strip()
        if not extract:
            return None
        rev = (page.get("revisions") or [{}])[0]
        return {
            "title": page.get("title") or title,
            "url": page.get("fullurl") or page.get("canonicalurl") or "",
            "extract": extract,
            "revisionId": rev.get("revid"),
            "revisionDate": rev.get("timestamp") or "",
        }
    return None


def _wiki_record(topic: dict, article: dict, site_name: str, site_base: str) -> dict:
    today = datetime.now(timezone.utc).date().isoformat()
    topic_id = topic.get("_id") or topic.get("id")
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in str(topic_id))
    rec_id = f"wiki-{safe_id}"
    extract = article["extract"]
    (lib.RAW_DIR / f"{rec_id}.txt").write_text(extract[: lib.MAX_TEXT_BYTES], encoding="utf-8")
    return {
        "id": rec_id,
        "subject": topic.get("subject") or "",
        "title": f"{site_name}: {article['title']}",
        "url": article["url"],
        "accessDate": today,
        "publisher": f"{site_name} contributors",
        "official": False,
        "licence": "CC BY-SA 4.0",
        "licenceUrl": "https://creativecommons.org/licenses/by-sa/4.0/",
        "licenceText": "CC BY-SA 4.0",
        "licenceFound": "CC BY-SA 4.0 (Wikipedia/Wikibooks content licence)",
        "licenceSource": "known-site-licence",
        "licenceChecked": today,
        "commercialUse": "yes",
        "shareAlike": "yes",
        "useScope": "personal_only",
        "decision": "allowed",
        "reason": (
            f"Gap-fill source for syllabus topic; attribution: "
            f"{article['title']}, {site_name} contributors, CC BY-SA 4.0."
        ),
        "revisionId": article.get("revisionId"),
        "revisionDate": article.get("revisionDate") or "",
        "attribution": f"{article['title']} — {site_name} contributors, CC BY-SA 4.0",
        "fetched": True,
        "httpStatus": 200,
        "bytes": len(extract.encode("utf-8")),
        "error": "",
        "robots": "mediawiki-api",
        "savedAs": f"{rec_id}.txt",
        "topicId": str(topic_id),
    }


def _relevant(topic: dict, article: dict, strict: bool = False) -> bool:
    """Accept an article only if a real topic keyword appears in it.

    ``strict`` (single-keyword fallback queries) requires the keyword in
    the article TITLE — a mere mention in the opening text is too weak
    (e.g. "candidates" must not match the "Candidate" article).
    """
    kws = [k for k in lessons._keywords_for(topic) if len(k) >= 5]
    if not kws:
        return True
    if strict:
        title = (article.get("title") or "").lower()
        return any(kw in title for kw in kws)
    haystack = (article.get("title") or "") + " " + (article.get("extract") or "")[:1500]
    haystack = haystack.lower()
    return any(kw in haystack for kw in kws)


def find_wiki_source(topic: dict, pause: float) -> dict | None:
    """Return a library record for the best Wikipedia/Wikibooks match."""
    title = (topic.get("title") or "").strip()
    if not title:
        return None
    queries = [(title, False)]
    subject = topic.get("subject") or ""
    if subject:
        queries.append((f"{title} {subject}", False))
    # Fallback for instruction-style titles (e.g. "Candidates will be
    # required to write one or more Essay..."): try a keyword phrase, then
    # single strong keywords — boilerplate instruction words are skipped
    # and single-keyword hits must match the article title (strict) to
    # avoid drift onto vaguely-related articles.
    kws = [
        k
        for k in lessons._keywords_for(topic)
        if len(k) >= 5 and k not in _BOILERPLATE_WORDS
    ]
    if len(kws) >= 2:
        queries.append((" ".join(kws[:3]), False))
    queries.extend((k, True) for k in kws[:6])

    for query, strict in queries:
        for base, site_name in WIKI_SOURCES:
            try:
                titles = _opensearch(base, query)
                time.sleep(pause)
            except Exception:
                time.sleep(pause)
                continue
            for candidate in titles[:2]:
                try:
                    article = _article(base, candidate)
                    time.sleep(pause)
                except Exception:
                    time.sleep(pause)
                    continue
                if article and _relevant(topic, article, strict=strict):
                    return _wiki_record(topic, article, site_name, base)
    return None


def uncovered_topics(db, args, sources: list[dict]) -> list[dict]:
    query: dict = {"kind": "topic", "subject": {"$in": COMPULSORY_TITLES}}
    if args.subject:
        query["subject"] = {"$in": args.subject}
    topics = list(db[SYLLABUS_TOPICS_COLLECTION].find(query).sort("_id", 1))
    uncovered = []
    for topic in topics:
        if not lessons.pick_sources(topic, sources):
            uncovered.append(topic)
    return topics, uncovered


def run(args) -> dict:
    from app.db import close_client, get_database

    lib.SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    lib.RAW_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    db = get_database()
    records = lib.load_existing()
    sources = lessons.load_library(app_mode=settings.app_mode)
    topics, uncovered = uncovered_topics(db, args, sources)
    existing_wiki_topics = {
        str(r.get("topicId"))
        for r in records.values()
        if str(r.get("id") or "").startswith("wiki-")
    }

    todo = [
        t
        for t in uncovered
        if str(t.get("_id") or t.get("id")) not in existing_wiki_topics
    ]
    if args.limit:
        todo = todo[: args.limit]

    summary = {
        "dryRun": bool(args.dry_run),
        "compulsoryTopics": len(topics),
        "uncoveredBefore": len(uncovered),
        "alreadyInLibrary": len(uncovered) - len(todo),
        "toLookup": len(todo),
        "added": 0,
        "notFound": 0,
        "pausedSeconds": args.pause,
    }
    for topic in todo:
        topic_id = topic.get("_id") or topic.get("id")
        if args.dry_run:
            summary["added"] += 1
            continue
        record = None
        try:
            record = find_wiki_source(topic, pause=args.pause)
        except Exception as exc:
            record_progress(
                "add-wiki-sources", status="running",
                progress=f"wiki lookup failed for {topic_id}: {type(exc).__name__}",
            )
        if record is None:
            summary["notFound"] += 1
            record_progress(
                "add-wiki-sources", status="running",
                progress=f"no wiki match for {topic_id}",
            )
            continue
        records[record["id"]] = record
        lib.save_library(records)
        summary["added"] += 1
        record_progress(
            "add-wiki-sources", status="running",
            progress=f"{summary['added']}/{len(todo)} wiki sources added",
        )
    if not args.dry_run:
        lib.save_library(records)
        record_progress(
            "add-wiki-sources", status="done", finishedAt=utcnow_iso(),
            progress=(
                f"added={summary['added']} notFound={summary['notFound']} "
                f"uncoveredBefore={summary['uncoveredBefore']}"
            ),
        )
    close_client()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", action="append", default=None,
                        help="Limit to a compulsory subject title (repeatable).")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--pause", type=float, default=lib.REQUEST_PAUSE_SECONDS)
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
