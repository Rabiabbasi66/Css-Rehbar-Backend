"""Fetch the FULL text of OpenStax books into ``data/sources/raw/``.

Why: ``build_source_library.py`` saved only each book's chapter-1 page
(``/pages/1-introduction``, ~5 KB of text). OpenStax books are CC BY
(Precalculus, Introductory Statistics) or CC BY-NC-SA (the rest —
``personal_only`` either way per ``library.jsonl``), so the full text is
legally fetchable page by page.

How: every OpenStax page embeds ``window.__PRELOADED_STATE__`` with the
book's full table of contents (``content.book.tree``). This script:

1. fetches the book's first page once and parses every page slug from
   the TOC tree;
2. fetches each ``/books/<book>/pages/<slug>`` page ONE AT A TIME with
   the standard pause and robots.txt check;
3. extracts text with the same ``_TextExtractor`` used by
   ``build_source_library.py`` and concatenates it into
   ``raw/<id>-full.txt``;
4. updates the ``library.jsonl`` record: ``savedAs`` -> ``<id>-full.txt``,
   ``fullTextPages`` -> count, and removes ``incompleteText``.

Resumable: done page slugs are stored in
``raw/<id>-full.done.json``; re-running skips them. ``--dry-run`` prints
the page count per book without fetching. ``--book`` limits to one
record id, ``--max-pages`` caps pages per book (safety).

Run from the project root (owner machine — ~150 pages/book, polite):
    backend/.venv/Scripts/python.exe backend/scripts/fetch_openstax_full.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/fetch_openstax_full.py --book openstax-biology
    backend/.venv/Scripts/python.exe backend/scripts/fetch_openstax_full.py
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.build_source_library import (  # noqa: E402
    LIBRARY_PATH,
    RAW_DIR,
    REQUEST_PAUSE_SECONDS,
    _http_get,
    _robots_allows,
    _TextExtractor,
)
from scripts.pipeline_lib import record_progress, utcnow_iso  # noqa: E402

STATE_SUFFIX = "-full.done.json"
MAX_TEXT_BYTES = 8_000_000  # full books are large; cap generously

_PRELOADED = re.compile(
    r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\})\s*;?\s*</script>", re.S
)


def openstax_records() -> list[dict]:
    """Library records whose URL is an OpenStax book page."""
    records = []
    if not LIBRARY_PATH.is_file():
        return records
    for line in LIBRARY_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        url = rec.get("url") or ""
        if "openstax.org/books/" in url:
            records.append(rec)
    return records


def book_slug(rec: dict) -> str:
    m = re.search(r"openstax\.org/books/([^/]+)/pages/", rec.get("url") or "")
    return m.group(1) if m else ""


def parse_toc_slugs(html: str) -> list[dict]:
    """Return ``[{slug, title}]`` for every leaf page in the TOC tree."""
    m = _PRELOADED.search(html)
    if not m:
        return []
    try:
        state = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []
    tree = ((state.get("content") or {}).get("book") or {}).get("tree") or {}
    out: list[dict] = []

    def _title(raw: str) -> str:
        # Titles contain HTML spans with section numbers; keep it readable.
        text = re.sub(r"<[^>]+>", " ", raw or "")
        return re.sub(r"\s+", " ", text).strip()

    def walk(node):
        if not isinstance(node, dict):
            return
        slug = node.get("slug")
        children = node.get("contents") or []
        if slug and not children:
            out.append({"slug": slug, "title": _title(node.get("title") or "")})
        for child in children:
            walk(child)

    walk(tree)
    return out


def _load_done(raw_dir: Path, rec_id: str) -> set[str]:
    path = raw_dir / f"{rec_id}{STATE_SUFFIX}"
    if path.is_file():
        try:
            return set(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            return set()
    return set()


def _save_done(raw_dir: Path, rec_id: str, done: set[str]) -> None:
    (raw_dir / f"{rec_id}{STATE_SUFFIX}").write_text(
        json.dumps(sorted(done)), encoding="utf-8"
    )


def _extract_text(html: str) -> str:
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        return extractor.text().strip()
    except Exception:
        return ""


def _update_library_record(rec_id: str, saved_as: str, pages: int) -> None:
    """Point the library record at the full text and clear the stub flag."""
    if not LIBRARY_PATH.is_file():
        return
    lines = LIBRARY_PATH.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            out.append(line)
            continue
        if rec.get("id") == rec_id:
            rec["savedAs"] = saved_as
            rec["fullTextPages"] = pages
            rec.pop("incompleteText", None)
            rec["fullTextFetchedAt"] = utcnow_iso()
            line = json.dumps(rec, ensure_ascii=False)
        out.append(line)
    LIBRARY_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")


def fetch_book(rec: dict, all_recs: list[dict], *, apply: bool,
               pause: float, max_pages: int,
               raw_dir: Path = RAW_DIR) -> dict:
    """Fetch all TOC pages of one OpenStax book. Returns a summary dict.

    Several library records can point at the same book (e.g. the GSA and
    Applied Mathematics copies of Precalculus). The text is fetched once
    under the first record's id and every record for that book slug is
    updated to point at it.
    """
    rec_id = rec.get("id") or ""
    slug = book_slug(rec)
    sibling_ids = [
        r.get("id") for r in all_recs
        if book_slug(r) == slug and r.get("id") != rec_id
    ]
    summary = {"id": rec_id, "book": slug, "pages": 0, "fetched": 0,
               "skippedDone": 0, "errors": []}
    if not slug:
        summary["errors"].append("no book slug in url")
        return summary

    # The stored URL is the chapter-1 page; reuse it for the TOC fetch.
    first_url = rec.get("url") or f"https://openstax.org/books/{slug}"
    allowed, robots_note = _robots_allows(first_url)
    if not allowed:
        summary["errors"].append(f"robots: {robots_note}")
        return summary

    try:
        _status, data, _ct = _http_get(first_url)
    except Exception as exc:
        summary["errors"].append(f"toc fetch: {type(exc).__name__}: {exc}"[:200])
        return summary
    time.sleep(pause)

    html = data.decode("utf-8", errors="replace")
    toc = parse_toc_slugs(html)
    if not toc:
        summary["errors"].append("no TOC found in __PRELOADED_STATE__")
        return summary
    if max_pages > 0:
        toc = toc[:max_pages]
    summary["pages"] = len(toc)

    done = _load_done(raw_dir, rec_id)
    parts_path = raw_dir / f"{rec_id}-full.txt"
    existing = parts_path.read_text(encoding="utf-8", errors="replace") \
        if parts_path.is_file() else ""

    fetched_any = False
    for entry in toc:
        page_slug = entry["slug"]
        if page_slug in done:
            summary["skippedDone"] += 1
            continue
        if not apply:
            continue
        url = f"https://openstax.org/books/{slug}/pages/{page_slug}"
        try:
            _s, pdata, _c = _http_get(url)
        except Exception as exc:
            summary["errors"].append(
                f"{page_slug}: {type(exc).__name__}"[:120])
            time.sleep(pause)
            continue
        time.sleep(pause)
        phtml = pdata.decode("utf-8", errors="replace")
        text = _extract_text(phtml)
        if text:
            header = f"\n\n===== {entry['title'] or page_slug} =====\n\n"
            block = header + text
            if len(existing) + len(block) > MAX_TEXT_BYTES:
                summary["errors"].append("MAX_TEXT_BYTES reached")
                break
            existing += block
            fetched_any = True
        done.add(page_slug)
        summary["fetched"] += 1
        _save_done(raw_dir, rec_id, done)

    if apply and fetched_any:
        parts_path.write_text(existing.strip() + "\n", encoding="utf-8")
    if apply and (fetched_any or (not fetched_any and done)):
        # All pages already fetched earlier, or new pages written above:
        # point every record for this book at the full text.
        for rid in [rec_id, *sibling_ids]:
            _update_library_record(rid, parts_path.name, len(done))
    summary["alsoUpdates"] = sibling_ids
    return summary


def run(args) -> dict:
    records = openstax_records()
    if args.book:
        records = [r for r in records if r.get("id") == args.book]
    # Fetch each distinct book once even if several records share it.
    seen_slugs: set[str] = set()
    unique = []
    for r in records:
        s = book_slug(r)
        if s and s not in seen_slugs:
            seen_slugs.add(s)
            unique.append(r)
    results = []
    for rec in unique:
        summary = fetch_book(
            rec, records, apply=args.apply, pause=args.pause,
            max_pages=args.max_pages,
        )
        results.append(summary)
        record_progress(
            "fetch-openstax-full",
            status="running",
            progress=f"{summary['id']}: {summary['fetched']} pages fetched",
        )
    total_pages = sum(r["pages"] for r in results)
    total_fetched = sum(r["fetched"] for r in results)
    out = {
        "dryRun": not args.apply,
        "books": len(results),
        "totalPages": total_pages,
        "fetchedNow": total_fetched,
        "results": results,
    }
    record_progress(
        "fetch-openstax-full",
        status="done",
        finishedAt=utcnow_iso(),
        progress=f"books={out['books']} pages={total_pages} fetched={total_fetched}",
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="actually fetch pages (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="explicit no-op (default behaviour)")
    parser.add_argument("--book", default=None, help="only this record id")
    parser.add_argument("--pause", type=float, default=REQUEST_PAUSE_SECONDS)
    parser.add_argument("--max-pages", type=int, default=0,
                        help="cap pages per book (0 = no cap)")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
