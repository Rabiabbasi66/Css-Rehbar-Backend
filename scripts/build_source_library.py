"""Build the study-notes source library in ``data/sources/``.

Fetches candidate official / openly-licensed sources ONE AT A TIME with a
pause, respects ``robots.txt`` (a ``Disallow: /`` for our user agent or
``*`` stops that host), and records for every source:

- title, URL, access date, publisher
- licence text found on the page (or "not found")
- decision: ``allowed`` / ``restricted`` / ``skipped`` / ``not-found``
- reason

Allowed: FPSC, Constitution of Pakistan (pakistancode/na.gov.pk),
Economic Survey of Pakistan, PID and ministry releases, UN and World
Bank documents, openly licensed books (CC BY, public domain, OpenStax).
Restricted: CC BY-SA, CC BY-NC, share-alike or non-commercial licences —
they are recorded but not used for drafts.
Skipped: prep sites, academy notes, paid/pirated books, Scribd, LibGen,
forums, anything behind a login.

Output (all under gitignored ``data/sources/``):

- ``library.jsonl``  — one JSON record per candidate source
- ``raw/<id>.txt``   — fetched page text (HTML stripped, capped)

Resumable: sources already present in ``library.jsonl`` are skipped
unless ``--refresh`` is passed. ``--subject`` narrows the run.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/build_source_library.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/build_source_library.py
    backend/.venv/Scripts/python.exe backend/scripts/build_source_library.py --subject "Pakistan Affairs"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.pipeline_lib import record_progress, utcnow_iso  # noqa: E402

SOURCES_DIR = REPO_ROOT / "data" / "sources"
RAW_DIR = SOURCES_DIR / "raw"
LIBRARY_PATH = SOURCES_DIR / "library.jsonl"

USER_AGENT = "CSSRehbarBot/1.0 (+personal study library; contact: local)"
REQUEST_PAUSE_SECONDS = 4.0
MAX_TEXT_BYTES = 400_000
FETCH_TIMEOUT = 30

# ---------------------------------------------------------------------------
# Candidate sources. ``licence_hint`` is what we expect; the fetcher still
# records the licence text actually found on the page.
# decision_hint: allowed | restricted | skipped  (not-found is set by fetch)
# ---------------------------------------------------------------------------

CANDIDATES: list[dict] = [
    # ---- Pakistan Affairs -------------------------------------------------
    {
        "id": "pk-constitution",
        "subject": "Pakistan Affairs",
        "title": "Constitution of the Islamic Republic of Pakistan",
        "url": "https://na.gov.pk/uploads/documents/67b5658558e94_594.pdf",
        "publisher": "National Assembly of Pakistan",
        "licence_hint": "government publication",
        "decision_hint": "allowed",
        "reason_hint": "Official constitution PDF (Ninth Edition, 5 Dec 2024) on na.gov.pk.",
    },
    {
        "id": "pk-constitution-na",
        "subject": "Pakistan Affairs",
        "title": "Constitution of Pakistan (Pakistan Code portal copy)",
        "url": "https://pakistancode.gov.pk/english/UY2FqaJw1-apaUY2Fqa-apaUY2Fvbpw%3D-sg-",
        "publisher": "National Assembly of Pakistan",
        "licence_hint": "government publication",
        "decision_hint": "allowed",
        "reason_hint": "Official constitution PDF on na.gov.pk.",
    },
    {
        "id": "pk-fpsc-syllabus",
        "subject": "Pakistan Affairs",
        "title": "FPSC Revised Syllabi for CSS CE-2016 and onwards",
        "url": "https://www.fpsc.gov.pk/uploads/syllabus/1767002683737_Syllabus-for-CE-2016-and-onwards.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "decision_hint": "allowed",
        "reason_hint": "Official syllabus already used for topic extraction.",
    },
    # ---- Optional subjects: sciences & maths ------------------------------
    # NOTE: OpenStax textbooks are CC BY-NC-SA 4.0 (non-commercial +
    # share-alike) — recorded as RESTRICTED, never used for drafts.
    {
        "id": "openstax-biology",
        "subject": "General Science & Ability",
        "title": "OpenStax Biology 2e",
        "url": "https://openstax.org/books/biology-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-chemistry",
        "subject": "General Science & Ability",
        "title": "OpenStax Chemistry 2e",
        "url": "https://openstax.org/books/chemistry-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-physics",
        "subject": "General Science & Ability",
        "title": "OpenStax University Physics Volume 1",
        "url": "https://openstax.org/books/university-physics-volume-1/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-astronomy",
        "subject": "General Science & Ability",
        "title": "OpenStax Astronomy 2e",
        "url": "https://openstax.org/books/astronomy-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    # ---- English technique (Precis & Composition / Essay) -----------------
    {
        "id": "plainlanguage-gov",
        "subject": "English Precis & Composition",
        "title": "PlainLanguage.gov — Federal Plain Language Guidelines",
        "url": "https://www.plainlanguage.gov/guidelines/",
        "publisher": "U.S. Plain Language Action and Information Network",
        "licence_hint": "US government work (public domain)",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain US government guidance on clear writing.",
    },
    {
        "id": "gutenberg-shakespeare",
        "subject": "English Literature",
        "title": "The Complete Works of William Shakespeare (Gutenberg)",
        "url": "https://www.gutenberg.org/files/100/100-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain text; useful for literature/language study.",
    },
    # ---- Current Affairs ---------------------------------------------------
    {
        "id": "pid-releases",
        "subject": "Current Affairs",
        "title": "Press Information Department (PID) releases index",
        "url": "https://pid.gov.pk/press-release",
        "publisher": "Press Information Department, Government of Pakistan",
        "licence_hint": "government publication",
        "decision_hint": "allowed",
        "reason_hint": "Official government press releases for current affairs.",
    },
    {
        "id": "worldbank-pakistan",
        "subject": "Current Affairs",
        "title": "World Bank — Pakistan overview",
        "url": "https://www.worldbank.org/en/country/pakistan/overview",
        "publisher": "The World Bank",
        "licence_hint": "CC BY 4.0 (World Bank open data)",
        "decision_hint": "allowed",
        "reason_hint": "Official development data and reports.",
    },
    {
        "id": "un-pakistan",
        "subject": "Current Affairs",
        "title": "United Nations Pakistan — country page",
        "url": "https://pakistan.un.org/en",
        "publisher": "United Nations",
        "licence_hint": "UN terms of use",
        "decision_hint": "allowed",
        "reason_hint": "Official UN office page for Pakistan.",
    },
    # ---- Islamic Studies ----------------------------------------------------
    {
        "id": "fpsc-islamic-syllabus",
        "subject": "Islamic Studies / Ethics",
        "title": "FPSC syllabus — Islamic Studies & Comparative Religions",
        "url": "https://www.fpsc.gov.pk/uploads/syllabus/1767002683737_Syllabus-for-CE-2016-and-onwards.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "decision_hint": "allowed",
        "reason_hint": "Official syllabus; religious content still needs scholar review.",
    },
    # ---- Optional subjects: sciences & maths (OpenStax — all restricted) ---
    {
        "id": "openstax-microbiology",
        "subject": "Zoology",
        "title": "OpenStax Microbiology",
        "url": "https://openstax.org/books/microbiology/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-precalculus",
        "subject": "Applied Mathematics",
        "title": "OpenStax Precalculus 2e",
        "url": "https://openstax.org/books/precalculus/pages/1-introduction-to-functions",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-statistics",
        "subject": "Statistics",
        "title": "OpenStax Introductory Statistics",
        "url": "https://openstax.org/books/introductory-statistics/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY — free to use with attribution.",
    },
    {
        "id": "openstax-psychology",
        "subject": "Psychology",
        "title": "OpenStax Psychology 2e",
        "url": "https://openstax.org/books/psychology-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-macroeconomics",
        "subject": "Economics",
        "title": "OpenStax Principles of Economics 3e",
        "url": "https://openstax.org/books/principles-economics-3e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    # ---- Restricted examples (recorded, NOT used for drafts) ---------------
    {
        "id": "example-cc-by-sa",
        "subject": "Pakistan Affairs",
        "title": "Example CC BY-SA source (recorded only)",
        "url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "publisher": "Creative Commons",
        "licence_hint": "CC BY-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "Share-alike licence — recorded as restricted, not used for drafts.",
    },
    {
        "id": "example-cc-by-nc",
        "subject": "Pakistan Affairs",
        "title": "Example CC BY-NC source (recorded only)",
        "url": "https://creativecommons.org/licenses/by-nc/4.0/",
        "publisher": "Creative Commons",
        "licence_hint": "CC BY-NC 4.0",
        "decision_hint": "restricted",
        "reason_hint": "Non-commercial licence — recorded as restricted, not used for drafts.",
    },
    # ---- Skipped examples ---------------------------------------------------
    {
        "id": "skipped-prep-site",
        "subject": "Pakistan Affairs",
        "title": "Example prep site (not fetched)",
        "url": "https://www.cssprep.com/",
        "publisher": "unknown",
        "licence_hint": "none",
        "decision_hint": "skipped",
        "reason_hint": "Prep/academy site — not an allowed source.",
    },
    {
        "id": "skipped-scribd",
        "subject": "Pakistan Affairs",
        "title": "Example Scribd document (not fetched)",
        "url": "https://www.scribd.com/",
        "publisher": "Scribd Inc.",
        "licence_hint": "login-required / unclear",
        "decision_hint": "skipped",
        "reason_hint": "Login/document-sharing site — not allowed.",
    },
]

# ---------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    """Very small HTML→text extractor (good enough for licence sniffing)."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"[ \t]+", " ", "\n".join(self.parts))


def _http_get(url: str, timeout: int = FETCH_TIMEOUT) -> tuple[int, bytes, str]:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return (
                response.status,
                response.read(MAX_TEXT_BYTES * 2),
                response.headers.get("Content-Type", ""),
            )
    except Exception as exc:
        # Fallback: some hosts (gov sites) fail Python's TLS stack on this
        # machine while curl succeeds. Still read-only, same UA.
        return _curl_get(url, timeout, exc)


def _curl_get(
    url: str, timeout: int, original_exc: Exception
) -> tuple[int, bytes, str]:
    import subprocess
    import tempfile

    with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as tmp:
        tmp_path = tmp.name
    try:
        proc = subprocess.run(
            [
                "curl.exe", "-sS", "-L", "--max-time", str(timeout),
                "-A", USER_AGENT, "-o", tmp_path,
                "-w", "%{http_code}\n%{content_type}", url,
            ],
            capture_output=True, text=True, timeout=timeout + 20,
        )
        out = (proc.stdout or "").strip().splitlines()
        status = int(out[0]) if out and out[0].isdigit() else 0
        content_type = out[1] if len(out) > 1 else ""
        data = Path(tmp_path).read_bytes() if Path(tmp_path).exists() else b""
        if status == 0 or proc.returncode != 0 and not data:
            raise original_exc
        return status, data[: MAX_TEXT_BYTES * 2], content_type
    except Exception:
        raise original_exc
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def _robots_allows(url: str) -> tuple[bool, str]:
    """Return (allowed, note). Fetches robots.txt once per host."""
    parsed = urllib.parse.urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        status, body, _ = _http_get(robots_url, timeout=15)
    except Exception as exc:
        # No robots.txt or unreachable -> assume allowed (standard practice).
        return True, f"robots.txt unavailable ({type(exc).__name__})"
    if status >= 400:
        return True, f"robots.txt HTTP {status}"
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(body.decode("utf-8", errors="replace").splitlines())
    if not parser.can_fetch(USER_AGENT, url):
        return False, "robots.txt disallows this path"
    return True, "robots.txt ok"


_LICENCE_PATTERNS = [
    (re.compile(r"creative commons[^\n]{0,80}", re.I), "CC licence mention"),
    (re.compile(r"public domain", re.I), "public domain"),
    (re.compile(r"cc by(?:-nc|-sa|-nd)?", re.I), "CC licence code"),
    (re.compile(r"all rights reserved", re.I), "all rights reserved"),
    (re.compile(r"open government licence", re.I), "OGL"),
]


def _sniff_licence(text: str) -> str:
    """Best-effort licence text found on the fetched page."""
    hits = []
    for pattern, label in _LICENCE_PATTERNS:
        match = pattern.search(text or "")
        if match:
            hits.append(match.group(0).strip()[:120])
    return " | ".join(dict.fromkeys(hits)) if hits else "not found"


def _looks_like_pdf(content_type: str, data: bytes) -> bool:
    return "pdf" in (content_type or "").lower() or data[:5] == b"%PDF-"


_RESTRICTIVE_LICENCE = re.compile(r"noncommercial|non-commercial|sharealike|share-alike|by-nc|by-sa|by-nc-sa", re.I)


def _apply_licence_decision(record: dict) -> None:
    """Downgrade to 'restricted' when the page licence is NC/SA — never trust
    the hint alone."""
    found = record.get("licenceFound") or ""
    if record.get("decision") == "allowed" and _RESTRICTIVE_LICENCE.search(found):
        record["decision"] = "restricted"
        record["reason"] = (
            (record.get("reason") or "")
            + f" Licence on page indicates NC/SA terms ({found[:80]}) — restricted."
        ).strip()


def fetch_source(candidate: dict, pause: float = REQUEST_PAUSE_SECONDS) -> dict:
    """Fetch one candidate and return its library record."""
    record = {
        "id": candidate["id"],
        "subject": candidate.get("subject") or "",
        "title": candidate.get("title") or "",
        "url": candidate.get("url") or "",
        "accessDate": datetime.now(timezone.utc).date().isoformat(),
        "publisher": candidate.get("publisher") or "",
        "licenceText": candidate.get("licence_hint") or "",
        "licenceFound": "",
        "decision": candidate.get("decision_hint") or "allowed",
        "reason": candidate.get("reason_hint") or "",
        "fetched": False,
        "httpStatus": None,
        "bytes": 0,
        "error": "",
        "robots": "",
    }
    if record["decision"] == "skipped":
        record["fetched"] = False
        record["reason"] = record["reason"] or "Skipped by policy."
        return record

    allowed, robots_note = _robots_allows(record["url"])
    record["robots"] = robots_note
    if not allowed:
        record["decision"] = "skipped"
        record["reason"] = f"Blocked by robots.txt ({robots_note})."
        return record

    try:
        status, data, content_type = _http_get(record["url"])
    except urllib.error.HTTPError as exc:
        record["httpStatus"] = exc.code
        record["decision"] = "not-found" if exc.code == 404 else "skipped"
        record["error"] = f"HTTP {exc.code}"
        record["reason"] = record["reason"] or f"HTTP {exc.code} on fetch."
        return record
    except Exception as exc:
        record["decision"] = "not-found"
        record["error"] = f"{type(exc).__name__}: {exc}"[:200]
        record["reason"] = record["reason"] or "Fetch failed."
        return record
    finally:
        time.sleep(pause)

    record["httpStatus"] = status
    record["bytes"] = len(data)
    record["fetched"] = True

    if _looks_like_pdf(content_type, data):
        out = RAW_DIR / f"{record['id']}.pdf"
        out.write_bytes(data[:MAX_TEXT_BYTES * 4])
        record["savedAs"] = out.name
        record["licenceFound"] = "not found (PDF)"
        _apply_licence_decision(record)
        return record

    text = data.decode("utf-8", errors="replace")
    extractor = _TextExtractor()
    try:
        extractor.feed(text)
        page_text = extractor.text()
    except Exception:
        page_text = text
    page_text = page_text.strip()
    record["licenceFound"] = _sniff_licence(page_text[:200_000])
    (RAW_DIR / f"{record['id']}.txt").write_text(
        page_text[:MAX_TEXT_BYTES], encoding="utf-8"
    )
    record["savedAs"] = f"{record['id']}.txt"
    _apply_licence_decision(record)
    return record


def load_existing() -> dict[str, dict]:
    records: dict[str, dict] = {}
    if LIBRARY_PATH.is_file():
        for line in LIBRARY_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            records[rec.get("id") or ""] = rec
    return records


def save_library(records: dict[str, dict]) -> None:
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(records[key], ensure_ascii=False)
        for key in sorted(records)
    ]
    LIBRARY_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args) -> dict:
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    records = {} if args.refresh else load_existing()
    todo = [
        c
        for c in CANDIDATES
        if (args.subject is None or c.get("subject") == args.subject)
        and (args.refresh or c["id"] not in records)
    ]
    summary = {
        "candidates": len(CANDIDATES),
        "toFetch": len(todo),
        "dryRun": bool(args.dry_run),
        "pausedSeconds": args.pause,
        "fetched": 0,
        "byDecision": {},
    }
    for candidate in todo:
        if args.dry_run:
            record = {
                "id": candidate["id"],
                "subject": candidate.get("subject"),
                "url": candidate.get("url"),
                "decision": candidate.get("decision_hint"),
            }
        else:
            record = fetch_source(candidate, pause=args.pause)
            records[record["id"]] = record
            summary["fetched"] += 1 if record.get("fetched") else 0
            record_progress(
                "build-source-library",
                status="running",
                progress=f"{summary['fetched']}/{len(todo)} sources fetched",
            )
        decision = record.get("decision") or "?"
        summary["byDecision"][decision] = summary["byDecision"].get(decision, 0) + 1
    if not args.dry_run:
        save_library(records)
        record_progress(
            "build-source-library",
            status="done",
            finishedAt=utcnow_iso(),
            progress=(
                f"{len(records)} sources in library; "
                f"{summary['byDecision']}"
            ),
        )
    summary["librarySize"] = len(records)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--pause", type=float, default=REQUEST_PAUSE_SECONDS)
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
