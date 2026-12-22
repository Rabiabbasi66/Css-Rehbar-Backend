"""Phase 3 reports: sample questions, per-paper counts, topic frequency, coverage.

Subcommands (combine freely):

- ``--sample [N]``   N random questions per subject group (compulsory /
                     optional) with paper, year, page and extracted text,
                     for manual checking. Default N=10.
- ``--counts``       per-paper question counts with flags for suspicious
                     splits (reads the parsed cache; ``--source db`` uses
                     the database instead).
- ``--frequency``    topic frequency by year per subject (database only,
                     needs tagged questions).
- ``--coverage``     pipeline coverage summary: papers, questions, tag
                     status, extraction stats, database size.

``--source parsed`` (default for --sample/--counts) reads
``data/past_papers/parsed/*.json`` so reports work before the MongoDB
import; ``--source db`` reads MongoDB (uses ``backend/.env``).

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/past_paper_reports.py --sample
    backend/.venv/Scripts/python.exe backend/scripts/past_paper_reports.py --counts --coverage
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.content_service import PAST_PAPERS_COLLECTION  # noqa: E402
from app.services.past_questions import (  # noqa: E402
    PAST_QUESTIONS_COLLECTION,
    subject_group,
    topic_frequency,
)
from scripts.import_past_questions import load_parsed  # noqa: E402
from scripts.pipeline_lib import (  # noqa: E402
    PARSED_DIR,
    REPORTS_DIR,
    TEXT_DIR,
    ensure_dirs,
    utcnow_iso,
)

TEXT_PREVIEW_CHARS = 1500


def _md_escape(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _question_block(index: int, q: dict, paper: dict) -> str:
    lines = [
        f"### {index}. {paper.get('title') or paper.get('fileName')}",
        "",
        f"- **Subject:** {paper.get('subject') or paper.get('canonicalSubject') or '?'} "
        f"({subject_group(paper.get('subject') or paper.get('canonicalSubject') or '')})",
        f"- **Year:** {paper.get('year') or '?'} • **Page:** {q.get('page') or '?'} "
        f"• **Type:** {q.get('questionType') or '?'} "
        f"• **Marks:** {q.get('marks') if q.get('marks') is not None else '?'} "
        f"• **Section:** {q.get('section') or '-'} • **Q#{q.get('number')}",
        "",
    ]
    text = (q.get("text") or "").strip()
    if len(text) > TEXT_PREVIEW_CHARS:
        text = text[:TEXT_PREVIEW_CHARS] + " …[truncated]"
    lines.append(text)
    options = q.get("options") or []
    if options:
        lines.append("")
        for letter, opt in zip("ABCD", options):
            lines.append(f"- ({letter}) {_md_escape(opt)}")
    subparts = q.get("subparts") or []
    if subparts:
        lines.append("")
        lines.append("Subparts: " + " | ".join(_md_escape(p) for p in subparts))
    lines.append("")
    return "\n".join(lines)


def sample_from_parsed(entries: dict[str, dict], count: int, seed: int) -> str:
    rng = random.Random(seed)
    buckets: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
    for entry in entries.values():
        if entry.get("parserStatus") != "ok":
            continue
        subject = entry.get("canonicalSubject") or entry.get("manifestSubject") or ""
        group = subject_group(subject)
        for q in entry.get("questions") or []:
            buckets[group].append((entry, q))
    out = [
        "# Past-paper sample questions",
        "",
        f"Generated: {utcnow_iso()} • seed={seed} • {count} per group",
        "",
        "Check these extracted questions by hand against the PDFs in "
        "`data/past_papers/raw/`.",
        "",
    ]
    for group in ("compulsory", "optional"):
        pool = buckets.get(group, [])
        out.append(f"## {group.capitalize()} subjects ({len(pool)} questions available)")
        out.append("")
        picks = rng.sample(pool, min(count, len(pool))) if pool else []
        if not picks:
            out.append("_No questions available._")
            out.append("")
            continue
        for i, (entry, q) in enumerate(picks, start=1):
            paper_view = {
                "title": entry.get("title") or entry.get("fileName"),
                "fileName": entry.get("fileName"),
                "subject": entry.get("canonicalSubject") or entry.get("manifestSubject"),
                "year": entry.get("year"),
            }
            out.append(_question_block(i, q, paper_view))
    return "\n".join(out)


def sample_from_db(db, count: int, seed: int) -> str:
    rng = random.Random(seed)
    papers = {
        str(p.get("_id")): p
        for p in db[PAST_PAPERS_COLLECTION].find({}, {"title": 1, "subject": 1, "year": 1, "fileName": 1})
    }
    buckets: dict[str, list[dict]] = defaultdict(list)
    for q in db[PAST_QUESTIONS_COLLECTION].find({}):
        buckets[q.get("subjectGroup") or subject_group(q.get("subject") or "")].append(q)
    out = [
        "# Past-paper sample questions (database)",
        "",
        f"Generated: {utcnow_iso()} • seed={seed} • {count} per group",
        "",
    ]
    for group in ("compulsory", "optional"):
        pool = buckets.get(group, [])
        out.append(f"## {group.capitalize()} subjects ({len(pool)} questions available)")
        out.append("")
        picks = rng.sample(pool, min(count, len(pool))) if pool else []
        if not picks:
            out.append("_No questions available._")
            out.append("")
            continue
        for i, q in enumerate(picks, start=1):
            paper = papers.get(str(q.get("paperId")), {})
            out.append(_question_block(i, q, paper))
    return "\n".join(out)


def counts_report(entries: dict[str, dict]) -> str:
    lines = [
        "# Per-paper question counts",
        "",
        f"Generated: {utcnow_iso()}",
        "",
        "| File | Subject | Year | Status | MCQ | Descriptive | Total | Flags |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | --- |",
    ]
    flagged = 0
    for file_name in sorted(entries):
        e = entries[file_name]
        counts = e.get("counts") or {}
        flags = ", ".join(e.get("flags") or []) or "-"
        if e.get("flags"):
            flagged += 1
        lines.append(
            f"| {_md_escape(file_name)} | {_md_escape(e.get('canonicalSubject') or e.get('manifestSubject') or '?')} "
            f"| {e.get('year') or '?'} | {e.get('parserStatus') or '?'} "
            f"| {counts.get('mcq', 0)} | {counts.get('descriptive', 0)} | {counts.get('total', 0)} "
            f"| {flags} |"
        )
    lines += ["", f"Papers flagged for review: **{flagged}**", ""]
    return "\n".join(lines)


def frequency_report(db) -> str:
    rows = topic_frequency(db)
    by_subject: dict[str, dict[int, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    titles: dict[str, str] = {}
    groups: dict[str, str] = {}
    for row in rows:
        subject = row["subject"]
        groups[subject] = row.get("subjectGroup") or groups.get(subject, "")
        titles[row["topicId"]] = row.get("topicTitle") or row["topicId"]
        by_subject[subject][row.get("year") or 0][row["topicId"]] += row["count"]
    lines = [
        "# Topic frequency by year",
        "",
        f"Generated: {utcnow_iso()} • {len(rows)} subject-year-topic rows",
        "",
    ]
    for subject in sorted(by_subject):
        lines.append(f"## {subject} ({groups.get(subject, '')})")
        lines.append("")
        years = sorted(by_subject[subject], reverse=True)
        topic_ids = sorted(
            {tid for y in years for tid in by_subject[subject][y]},
            key=lambda t: -sum(by_subject[subject][y][t] for y in years),
        )
        header = "| Topic | " + " | ".join(str(y) for y in years) + " | Total |"
        lines.append(header)
        lines.append("| --- | " + " | ".join("---:" for _ in years) + " | ---: |")
        for tid in topic_ids:
            cells = [str(by_subject[subject][y].get(tid, 0) or "") for y in years]
            total = sum(by_subject[subject][y].get(tid, 0) for y in years)
            lines.append(f"| {titles.get(tid, tid)} | " + " | ".join(cells) + f" | {total} |")
        lines.append("")
    return "\n".join(lines)


def coverage_report(db, entries: dict[str, dict]) -> str:
    lines = ["# Pipeline coverage", "", f"Generated: {utcnow_iso()}", ""]
    if db is not None:
        try:
            paper_stats = list(
                db[PAST_PAPERS_COLLECTION].aggregate(
                    [
                        {"$group": {"_id": "$parserStatus", "count": {"$sum": 1}}},
                    ]
                )
            )
            lines.append("## past_papers (database)")
            lines.append("")
            lines.append("| parserStatus | Papers |")
            lines.append("| --- | ---: |")
            for row in sorted(paper_stats, key=lambda r: str(r["_id"])):
                lines.append(f"| {row['_id'] or 'not-run'} | {row['count']} |")
            lines.append("")
            q_stats = list(
                db[PAST_QUESTIONS_COLLECTION].aggregate(
                    [
                        {"$group": {"_id": "$tagStatus", "count": {"$sum": 1}}},
                    ]
                )
            )
            lines.append("## past_questions tag status")
            lines.append("")
            lines.append("| tagStatus | Questions |")
            lines.append("| --- | ---: |")
            for row in sorted(q_stats, key=lambda r: str(r["_id"])):
                lines.append(f"| {row['_id'] or 'untagged'} | {row['count']} |")
            lines.append("")
            try:
                stats = db.command("dbStats")
                lines.append("## Database size")
                lines.append("")
                lines.append(f"- dataSize: {stats.get('dataSize')} bytes")
                lines.append(f"- storageSize: {stats.get('storageSize')} bytes")
                lines.append(f"- collections: {stats.get('collections')}")
                lines.append("")
            except Exception:
                pass
        except Exception as exc:
            lines.append(f"_Database stats unavailable: {exc}_")
            lines.append("")
    else:
        lines.append("_Run with --source db for database stats._")
        lines.append("")

    # File-based extraction stats.
    report_path = REPORTS_DIR / "extraction_report.json"
    if report_path.is_file():
        try:
            rep = json.loads(report_path.read_text(encoding="utf-8"))
            lines.append("## Text extraction (last run)")
            lines.append("")
            lines.append(f"- PDFs: {rep.get('total')}")
            lines.append(f"- Extracted: {rep.get('extracted')}")
            lines.append(f"- OCR used: {rep.get('usedOcr')}")
            lines.append(f"- OCR required but unavailable: {rep.get('ocrRequired')}")
            lines.append(f"- Failed: {len(rep.get('failed') or [])}")
            lines.append(f"- Poor extractions: {len(rep.get('poorExtractions') or [])}")
            lines.append("")
            poor = rep.get("poorExtractions") or []
            if poor:
                lines.append("Poor extraction files:")
                for name in poor[:50]:
                    lines.append(f"- {name}")
                lines.append("")
        except (OSError, json.JSONDecodeError):
            pass

    # Parsed-cache stats.
    statuses: dict[str, int] = defaultdict(int)
    total_q = 0
    for e in entries.values():
        statuses[e.get("parserStatus") or "?"] += 1
        total_q += int((e.get("counts") or {}).get("total") or 0)
    lines.append("## Parsed cache")
    lines.append("")
    lines.append(f"- Papers parsed: {len(entries)}")
    lines.append(f"- Questions split: {total_q}")
    lines.append("")
    lines.append("| parserStatus | Papers |")
    lines.append("| --- | ---: |")
    for status, count in sorted(statuses.items()):
        lines.append(f"| {status} | {count} |")
    lines.append("")
    return "\n".join(lines)


def _write_report(name: str, content: str) -> Path:
    ensure_dirs()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = REPORTS_DIR / f"{name}-{stamp}.md"
    path.write_text(content, encoding="utf-8")
    latest = REPORTS_DIR / f"{name}.md"
    latest.write_text(content, encoding="utf-8")
    return path


def run(args) -> dict:
    entries = load_parsed(Path(args.parsed_dir))
    outputs = {}
    db = None
    if args.source == "db" or args.frequency:
        from app.db import close_client, get_database

        db = get_database()

    if args.sample is not None:
        count = args.sample if isinstance(args.sample, int) else 10
        if args.source == "db":
            content = sample_from_db(db, count, args.seed)
        else:
            content = sample_from_parsed(entries, count, args.seed)
        outputs["sample"] = str(_write_report("sample_questions", content))

    if args.counts:
        outputs["counts"] = str(_write_report("paper_counts", counts_report(entries)))

    if args.frequency:
        outputs["frequency"] = str(_write_report("topic_frequency", frequency_report(db)))

    if args.coverage:
        outputs["coverage"] = str(_write_report("coverage", coverage_report(db, entries)))

    if db is not None:
        from app.db import close_client

        close_client()
    return {"source": args.source, "parsedEntries": len(entries), "outputs": outputs}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", nargs="?", const=10, type=int, default=None,
                        help="Sample N questions per group (default 10).")
    parser.add_argument("--counts", action="store_true")
    parser.add_argument("--frequency", action="store_true")
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--source", choices=["parsed", "db"], default="parsed")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--parsed-dir", default=str(PARSED_DIR))
    args = parser.parse_args()
    if not (args.sample is not None or args.counts or args.frequency or args.coverage):
        parser.error("choose at least one report: --sample, --counts, --frequency, --coverage")
    summary = run(args)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
