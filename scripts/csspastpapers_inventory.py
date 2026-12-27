"""Inventory csspastpapers.pk papers for MANUAL fetching (2016-2022).

IMPORTANT: csspastpapers.pk's Disclaimer grants no licence for copying or
automated download (it only claims fair use for the site's own
republication). This script therefore fetches ONLY the public HTML subject
pages (allowed by robots.txt) to list which paper PDFs exist — it never
downloads a PDF. The output is a manual-fetch checklist for the user.

Writes ``data/sources/reports/csspastpapers_pk_manual_fetch.md``.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/csspastpapers_inventory.py
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts import build_source_library as lib  # noqa: E402

BASE = "https://csspastpapers.pk"
USER_AGENT = "CSSRehbarBot/1.0 (+personal study inventory; contact: local)"
PAUSE = 2.5
YEARS = [str(y) for y in range(2016, 2023)]
OUT = lib.SOURCES_DIR / "reports" / "csspastpapers_pk_manual_fetch.md"

_YEAR_LINK_RE = re.compile(r"past-paper-(20\d{2})/?", re.I)
_PDF_RE = re.compile(r'https://csspastpapers\.pk/wp-content/uploads/[^"]+?\.pdf', re.I)


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read(600_000).decode("utf-8", errors="replace")


def _subject_pages(home_html: str) -> list[str]:
    links = set(re.findall(r'href="(https://csspastpapers\.pk/[^"]+)"', home_html))
    pages = set()
    for link in links:
        path = link[len(BASE):].strip("/")
        if not path or path in ("", "blog", "css-books", "css-mcqs-tests",
                                "css-solved-past-papers", "css-syllabus",
                                "mpt-practice", "css-mpt-exam-preparation",
                                "css-exam-in-pakistan"):
            continue
        # subject landing pages end with -past-papers or are year pages
        if "-past-papers" in path or path.startswith("css-past-papers-"):
            pages.add(link)
    return sorted(pages)


def run() -> dict:
    home = _get(BASE + "/")
    time.sleep(PAUSE)
    subjects = _subject_pages(home)

    inventory: dict[str, dict[str, list[str]]] = {}
    for page in subjects:
        slug = page[len(BASE):].strip("/")
        try:
            html = _get(page)
        except Exception as exc:
            inventory[slug] = {"_error": [f"{type(exc).__name__}: {exc}"]}
            time.sleep(PAUSE)
            continue
        time.sleep(PAUSE)
        # year sub-pages listed on the subject page
        year_links = sorted(set(_YEAR_LINK_RE.findall(html)))
        # also scan for direct pdf links and their surrounding year hints
        pdfs = sorted(set(_PDF_RE.findall(html)))
        entry = {}
        for y in YEARS:
            if y in year_links:
                entry[y] = [f"{BASE}/{slug.replace('-css-past-papers','')}-past-paper-{y}/"]
            elif any(re.search(rf"{y}", p) for p in pdfs):
                entry[y] = [p for p in pdfs if y in p]
        if pdfs and not entry:
            entry["_pdfs"] = pdfs
        inventory[slug] = entry

    # write markdown
    lines = [
        "# csspastpapers.pk — manual fetch list (2016–2022)",
        "",
        "Terms check (quoted from https://csspastpapers.pk/disclaimer/):",
        "",
        "> 'The Company believes this constitutes a \"fair use\" of any such "
        "copyrighted material as provided for in section 107 of the United "
        "States Copyright law. If You wish to use copyrighted material from "
        "the Service for your own purposes that go beyond fair use, You must "
        "obtain permission from the copyright owner.'",
        "",
        "robots.txt only disallows /wp-admin/ and /wp-includes/ — content "
        "pages are crawlable, but no licence for automated download is "
        "granted, so NO PDFs were downloaded. Fetch by hand if you approve.",
        "",
        "| Subject page | Years with papers | Paper page / PDF |",
        "|---|---|---|",
    ]
    total = 0
    for slug, years_map in sorted(inventory.items()):
        ys = [y for y in YEARS if y in years_map]
        if not ys and "_error" not in years_map:
            continue
        for y in ys:
            total += 1
            target = years_map[y][0] if years_map[y] else ""
            lines.append(f"| {slug} | {y} | {target} |")
        if "_error" in years_map:
            lines.append(f"| {slug} | ERROR | {years_map['_error'][0]} |")
    lines += [
        "",
        f"Total subject-year paper pages found: **{total}**.",
        "",
        "To fetch manually: open each paper page and download the PDF "
        "(links look like `https://csspastpapers.pk/wp-content/uploads/...pdf`), "
        "then save into `data/thirdparty_restricted/` — they stay hidden from "
        "students until you approve each one.",
        "",
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    return {"report": str(OUT), "subjectPages": len(subjects),
            "subjectYearEntries": total}


def main() -> None:
    print(json.dumps(run(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
