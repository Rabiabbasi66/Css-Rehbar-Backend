"""Extract the official FPSC CSS syllabus (CE-2016 onwards) into topics.

Reads the syllabus PDF(s) in ``data/syllabus/raw/`` (gitignored), uses
``pypdf`` layout-mode extraction, and writes:

- ``data/syllabus/parsed/syllabus_topics.json`` — every topic plus per-subject
  coverage docs, ready for ``import_syllabus.py``
- ``data/syllabus/reports/syllabus_extraction-<ts>.md`` — human report,
  including subjects with no usable syllabus ("not found")

Nothing is invented: topics are copied verbatim from the PDF. Sections the
extractor cannot read (e.g. Urdu Literature, whose text layer is missing)
are reported as ``not-found``.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/extract_syllabus.py
    backend/.venv/Scripts/python.exe backend/scripts/extract_syllabus.py --pdf data/syllabus/raw/<file>.pdf
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.syllabus_topics import (  # noqa: E402
    STATUS_DRAFT,
    STATUS_NOT_FOUND,
    SYLLABUS_SOURCE_NAME,
    SYLLABUS_SOURCE_URL,
    canonical_subject_for_paper,
    clean_topic_text,
    paper_slug,
    syllabus_topic_id,
    topic_keywords,
    topic_title,
)
from scripts.pipeline_lib import ensure_dirs, record_progress, job_finished  # noqa: E402

SYLLABUS_RAW_DIR = REPO_ROOT / "data" / "syllabus" / "raw"
SYLLABUS_PARSED_DIR = REPO_ROOT / "data" / "syllabus" / "parsed"
SYLLABUS_REPORTS_DIR = REPO_ROOT / "data" / "syllabus" / "reports"

PAPER_RE = re.compile(r"PAPER\s*:\s*(.+?)\(\s*(\d+)\s*MARKS\s*\)", re.I | re.S)
READINGS_RE = re.compile(r"^\s*(SUGGESTED|REQUIRED)\s+READINGS\b", re.I)
PART_RE = re.compile(r"^\s*PART\s*[—–\-]\s*([IVXLC]+|\d+)\b", re.I)
PAGE_NUM_RE = re.compile(r"^\s*\d{1,3}\s*$")
FRONT_MATTER_RE = re.compile(r"^\s*-?\s*(i{1,3}v?|iv|v?i{0,3})\s*-?\s*$", re.I)
RUNNING_HEAD_RE = re.compile(r"Revised Scheme and Syllabus", re.I)
STARS_RE = re.compile(r"^\s*\*+\s*$")
BULLET_RE = re.compile(r"^\s*[•▪◦]\s*")
DASH_BULLET_RE = re.compile(r"^\s*-\s+\S")
TOPIC_START_RE = re.compile(
    r"^\s*(?:([IVXLC]{1,7})|([0-9]{1,3})|([A-Z]))\s*[\.\)]\s+(\S.*)$"
)
TRAILING_NUM_RE = re.compile(r"^(.*\S)\s*\.\s*([0-9]{1,3})\s*$")

MAX_TOPIC_CHARS = 4000


def _iter_pages(pdf_path: Path):
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text(extraction_mode="layout") or ""
        except Exception:
            text = ""
        yield index, text


def _paper_heading(page_text: str):
    """Return (title, marks) if this page starts/continues a PAPER section."""
    match = PAPER_RE.search(page_text)
    if not match:
        return None
    title = clean_topic_text(match.group(1))
    return title, match.group(2)


def _is_noise_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if PAGE_NUM_RE.match(stripped) or FRONT_MATTER_RE.match(stripped):
        return True
    if RUNNING_HEAD_RE.search(stripped):
        return True
    if STARS_RE.match(stripped):
        return True
    if stripped.upper().startswith("PAPER:"):
        return True
    return False


def _topic_start(line: str):
    """Return (number, text) when the line begins a numbered syllabus topic."""
    match = TOPIC_START_RE.match(line)
    if match:
        number = next(g for g in match.groups()[:3] if g)
        return number, match.group(4).strip()
    # RTL sheets (e.g. Sindhi) print the number after the text: "text .1"
    trailing = TRAILING_NUM_RE.match(line)
    if trailing:
        number = trailing.group(2)
        if 1 <= int(number) <= 80:
            return number, trailing.group(1).strip()
    return None


class PaperAccumulator:
    def __init__(self, title: str, marks: str, occurrence: int, source_url: str):
        self.title = title
        self.marks = marks
        self.occurrence = occurrence
        self.source_url = source_url
        self.part = ""
        self.page_start = 0
        self.page_end = 0
        self.topics: list[dict] = []
        self.body_parts: list[str] = []
        self.seen_readings = False
        self.current: dict | None = None

    @property
    def slug(self) -> str:
        return paper_slug(self.title, self.occurrence)

    def display_paper(self) -> str:
        paper = self.title if self.occurrence == 1 else f"{self.title} ({self.occurrence})"
        if self.part:
            paper = f"{paper} — PART {self.part}"
        return paper

    def _flush(self):
        if self.current is not None:
            text = clean_topic_text(" ".join(self.current["parts"]))
            if text:
                self.current["text"] = text[:MAX_TOPIC_CHARS]
                self.topics.append(self.current)
            self.current = None

    def _start_topic(self, number: str, first_line: str, page: int):
        self._flush()
        self.current = {
            "number": number,
            "parts": [first_line],
            "page": page,
            "part": self.part,
        }

    def feed_line(self, line: str, page: int):
        stripped = line.strip()
        if not stripped:
            return
        part_match = PART_RE.match(stripped)
        if part_match:
            self._flush()
            self.part = part_match.group(1).upper()
            return
        if READINGS_RE.match(stripped):
            self.seen_readings = True
            self._flush()
            return
        if self.seen_readings:
            return
        self.body_parts.append(stripped)
        start = _topic_start(stripped)
        if start is not None:
            self._start_topic(start[0], start[1], page)
            return
        if self.current is None:
            return
        bullet = BULLET_RE.sub("", stripped) if BULLET_RE.match(stripped) else (
            DASH_BULLET_RE.sub("", stripped, count=1) if DASH_BULLET_RE.match(stripped) else stripped
        )
        self.current["parts"].append(bullet)

    def finalize(self):
        self._flush()
        # Some papers (e.g. English Essay) publish prose instructions with no
        # numbered topic list. Keep the verbatim text as a single topic so the
        # syllabus is not lost; it is clearly labelled by its own title.
        if not self.topics:
            body = clean_topic_text(" ".join(self.body_parts))
            if body:
                self.topics.append(
                    {
                        "number": "",
                        "parts": [body],
                        "text": body[:MAX_TOPIC_CHARS],
                        "page": self.page_start,
                        "part": "",
                    }
                )


def extract_pdf(pdf_path: Path, source_url: str = SYLLABUS_SOURCE_URL) -> list[dict]:
    """Return topic + coverage document dicts for one syllabus PDF."""
    papers: list[PaperAccumulator] = []
    active: PaperAccumulator | None = None
    completed_titles: set[str] = set()

    for page_no, page_text in _iter_pages(pdf_path):
        heading = _paper_heading(page_text)
        if heading:
            title, marks = heading
            norm = clean_topic_text(title)
            if active is not None and norm == active.title and not active.seen_readings:
                pass  # running header on a continuation page
            elif active is not None:
                active.finalize()
                completed_titles.add(active.title)
                if norm in completed_titles:
                    occurrence = sum(1 for p in papers if p.title == norm) + 1
                else:
                    occurrence = 1
                active = PaperAccumulator(norm, marks, occurrence, source_url)
                active.page_start = page_no
                papers.append(active)
            else:
                occurrence = 1
                active = PaperAccumulator(norm, marks, occurrence, source_url)
                active.page_start = page_no
                papers.append(active)
        if active is None:
            continue  # index / scheme pages before the first PAPER
        active.page_end = page_no
        for line in page_text.splitlines():
            if _is_noise_line(line):
                continue
            # skip the PAPER heading line itself
            if re.match(r"^\s*PAPER\s*:", line, re.I):
                continue
            active.feed_line(line, page_no)
    if active is not None:
        active.finalize()

    docs: list[dict] = []
    coverage_by_subject: dict[str, dict] = {}
    now = datetime.now(timezone.utc).isoformat()

    for paper in papers:
        subject = canonical_subject_for_paper(paper.title)
        subject_title = subject["title"] if subject else paper.title
        seq = 0
        paper_status = "ok" if paper.topics else STATUS_NOT_FOUND
        for topic in paper.topics:
            seq += 1
            text = topic["text"]
            title_text = topic_title(text)
            keywords = topic_keywords(title_text, text)
            topic_part = topic.get("part") or ""
            display_paper = paper.title if paper.occurrence == 1 else f"{paper.title} ({paper.occurrence})"
            if topic_part:
                display_paper = f"{display_paper} — PART {topic_part}"
            topic_id = syllabus_topic_id(subject_title, paper.title, paper.occurrence, seq)
            docs.append(
                {
                    "kind": "topic",
                    "_id": topic_id,
                    "id": topic_id,
                    "subject": subject_title,
                    "subjectId": subject["id"] if subject else "",
                    "code": subject.get("code", "") if subject else "",
                    "category": subject.get("category", "") if subject else "",
                    "paper": display_paper,
                    "paperTitle": paper.title,
                    "paperSlug": paper.slug,
                    "occurrence": paper.occurrence,
                    "part": topic.get("part") or paper.part or "",
                    "topicNumber": topic["number"],
                    "title": title_text,
                    "text": text,
                    "keywords": keywords,
                    "marks": int(paper.marks) if str(paper.marks).isdigit() else None,
                    "source": SYLLABUS_SOURCE_NAME,
                    "sourceUrl": paper.source_url,
                    "page": topic["page"],
                    "paperPageStart": paper.page_start,
                    "paperPageEnd": paper.page_end,
                    "status": STATUS_DRAFT,
                    "createdAt": now,
                    "updatedAt": now,
                }
            )
        cov = coverage_by_subject.setdefault(
            subject_title,
            {
                "kind": "coverage",
                "subject": subject_title,
                "subjectId": subject["id"] if subject else "",
                "code": subject.get("code", "") if subject else "",
                "category": subject.get("category", "") if subject else "",
                "papers": [],
                "topicCount": 0,
                "source": SYLLABUS_SOURCE_NAME,
                "sourceUrl": paper.source_url,
                "status": "ok",
                "updatedAt": now,
            },
        )
        cov["papers"].append(
            {
                "paper": paper.title if paper.occurrence == 1 else f"{paper.title} ({paper.occurrence})",
                "paperTitle": paper.title,
                "occurrence": paper.occurrence,
                "pages": f"{paper.page_start}-{paper.page_end}",
                "topics": len(paper.topics),
                "status": paper_status,
            }
        )
        cov["topicCount"] += len(paper.topics)

    # Coverage for canonical subjects that have no PAPER section at all.
    from app.data.subjects import list_all_subjects

    seen_subjects = {d["subject"] for d in coverage_by_subject.values()}
    for subject in list_all_subjects():
        if subject["title"] in seen_subjects:
            continue
        coverage_by_subject[subject["title"]] = {
            "kind": "coverage",
            "_id": f"coverage-{re.sub(r'[^a-z0-9]+', '-', subject['title'].lower()).strip('-')}",
            "id": f"coverage-{re.sub(r'[^a-z0-9]+', '-', subject['title'].lower()).strip('-')}",
            "subject": subject["title"],
            "subjectId": subject["id"],
            "code": subject.get("code", ""),
            "category": subject.get("category", ""),
            "papers": [],
            "topicCount": 0,
            "source": SYLLABUS_SOURCE_NAME,
            "sourceUrl": SYLLABUS_SOURCE_URL,
            "status": STATUS_NOT_FOUND,
            "note": "No syllabus section found in the official PDF.",
            "updatedAt": now,
        }

    for cov in coverage_by_subject.values():
        if cov.get("status") == "ok" and cov["topicCount"] == 0:
            cov["status"] = STATUS_NOT_FOUND
            cov["note"] = "Syllabus section found but no topics could be extracted."
        slug = re.sub(r"[^a-z0-9]+", "-", cov["subject"].lower()).strip("-")
        cov["_id"] = f"coverage-{slug}"
        cov["id"] = cov["_id"]
        docs.append(cov)

    return docs


def write_report(docs: list[dict], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"syllabus_extraction-{stamp}.md"
    topics = [d for d in docs if d.get("kind") == "topic"]
    coverage = [d for d in docs if d.get("kind") == "coverage"]
    lines = [
        "# Syllabus Extraction Report",
        "",
        f"Source: {SYLLABUS_SOURCE_NAME}",
        f"URL: {SYLLABUS_SOURCE_URL}",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        "",
        f"- Topics extracted: **{len(topics)}**",
        f"- Subjects covered: **{sum(1 for c in coverage if c['status'] == 'ok')}** / {len(coverage)}",
        "",
        "## Subjects with NO usable syllabus (not found)",
        "",
    ]
    missing = [c for c in coverage if c["status"] != "ok"]
    if not missing:
        lines.append("_None._")
    for cov in sorted(missing, key=lambda c: c["subject"]):
        detail = cov.get("note") or ""
        papers = ", ".join(p["paper"] for p in cov.get("papers", [])) or "-"
        lines.append(f"- **{cov['subject']}** ({cov.get('code') or 'no code'}) — {detail} Papers seen: {papers}")
    lines += ["", "## Per-subject coverage", "", "| Subject | Code | Papers | Topics | Status |", "| --- | --- | --- | --- | --- |"]
    for cov in sorted(coverage, key=lambda c: (c.get("category") or "", c["subject"])):
        lines.append(
            f"| {cov['subject']} | {cov.get('code') or '-'} | {len(cov.get('papers', []))} | "
            f"{cov['topicCount']} | {cov['status']} |"
        )
    lines += ["", "## Papers with zero extracted topics", ""]
    empty_papers = [
        (cov["subject"], p) for cov in coverage for p in cov.get("papers", []) if p["topics"] == 0
    ]
    if not empty_papers:
        lines.append("_None._")
    for subject, paper in empty_papers:
        lines.append(f"- {subject} — {paper['paper']} (pages {paper['pages']})")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run(args) -> dict:
    raw_dir = Path(args.raw_dir)
    pdfs = sorted(raw_dir.glob("*.pdf")) if raw_dir.is_dir() else []
    if args.pdf:
        pdfs = [Path(args.pdf)]
    ensure_dirs()
    SYLLABUS_PARSED_DIR.mkdir(parents=True, exist_ok=True)
    SYLLABUS_REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    all_docs: list[dict] = []
    per_pdf = []
    for pdf in pdfs:
        docs = extract_pdf(pdf, source_url=args.source_url or SYLLABUS_SOURCE_URL)
        all_docs.extend(docs)
        per_pdf.append(
            {
                "file": pdf.name,
                "topics": sum(1 for d in docs if d.get("kind") == "topic"),
                "coverage": sum(1 for d in docs if d.get("kind") == "coverage"),
            }
        )
        record_progress(
            "extract-syllabus",
            status="running",
            progress=f"{pdf.name}: {sum(1 for d in docs if d.get('kind') == 'topic')} topics",
        )

    out_json = SYLLABUS_PARSED_DIR / "syllabus_topics.json"
    out_json.write_text(
        json.dumps(
            {
                "source": SYLLABUS_SOURCE_NAME,
                "sourceUrl": args.source_url or SYLLABUS_SOURCE_URL,
                "generatedAt": datetime.now(timezone.utc).isoformat(),
                "documents": all_docs,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    report = write_report(all_docs, SYLLABUS_REPORTS_DIR)

    topics = [d for d in all_docs if d.get("kind") == "topic"]
    coverage = [d for d in all_docs if d.get("kind") == "coverage"]
    summary = {
        "pdfs": per_pdf,
        "topics": len(topics),
        "subjectsCovered": sum(1 for c in coverage if c["status"] == "ok"),
        "subjectsTotal": len(coverage),
        "subjectsNotFound": sorted(c["subject"] for c in coverage if c["status"] != "ok"),
        "json": str(out_json),
        "report": str(report),
        "status": "done",
    }
    job_finished(
        "extract-syllabus",
        progress=(
            f"{len(topics)} topics, {summary['subjectsCovered']}/"
            f"{summary['subjectsTotal']} subjects covered"
        ),
        topics=len(topics),
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", default=str(SYLLABUS_RAW_DIR))
    parser.add_argument("--pdf", default="", help="Single PDF path (overrides --raw-dir).")
    parser.add_argument("--source-url", default="", help="Override recorded source URL.")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
