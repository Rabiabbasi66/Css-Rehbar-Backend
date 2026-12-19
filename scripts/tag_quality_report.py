"""Human-checkable quality report for the code-based question tagger.

Runs the deterministic ``tag_with_topics`` matcher over every parsed
question (offline — no database, no API keys) and writes
``data/past_papers/reports/tag_quality.md``:

- a summary table: per subject, how many questions the code tagger
  tagged cleanly, how many were flagged *ambiguous* (sent to the AI
  queue), and how many had no match;
- for the 6 compulsory and 4 optional subjects with the most code-tagged
  questions, 10 random tagged questions each (fixed seed) showing the
  subject, year, paper, question text, assigned syllabus topic and the
  keyword(s) that matched — so the tags can be checked by hand.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/tag_quality_report.py
    backend/.venv/Scripts/python.exe backend/scripts/tag_quality_report.py --seed 7 --per-subject 15
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.syllabus_topics import tag_with_topics  # noqa: E402
from scripts.pipeline_lib import (  # noqa: E402
    PARSED_DIR,
    REPORTS_DIR,
    record_progress,
    utcnow_iso,
)

SYLLABUS_PARSED_PATH = REPO_ROOT / "data" / "syllabus" / "parsed" / "syllabus_topics.json"
DEFAULT_SEED = 42
DEFAULT_PER_SUBJECT = 10
COMPULSORY_COUNT = 6
OPTIONAL_COUNT = 4
TEXT_SNIPPET_CHARS = 500


def load_syllabus_topics(path: Path = SYLLABUS_PARSED_PATH) -> list[dict]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    docs = data.get("documents") if isinstance(data, dict) else data
    return [d for d in (docs or []) if d.get("kind") == "topic"]


def iter_parsed_questions(parsed_dir: Path = PARSED_DIR):
    """Yield (entry, question_dict) for every successfully parsed paper."""
    for path in sorted(parsed_dir.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if entry.get("parserStatus") != "ok":
            continue
        subject = entry.get("canonicalSubject") or ""
        for question in entry.get("questions") or []:
            yield entry, subject, question


def collect_tagged(
    topics: list[dict], parsed_dir: Path = PARSED_DIR
) -> tuple[dict, dict, dict]:
    """Run the code tagger over all parsed questions.

    Returns ``(tagged, ambiguous, unmatched)`` — each maps subject to a
    list of ``{"entry", "question", "result"}`` records.
    """
    tagged: dict[str, list[dict]] = defaultdict(list)
    ambiguous: dict[str, list[dict]] = defaultdict(list)
    unmatched: dict[str, list[dict]] = defaultdict(list)
    for entry, subject, question in iter_parsed_questions(parsed_dir):
        result = tag_with_topics(
            subject,
            question.get("text") or "",
            question.get("options") or [],
            topics,
        )
        record = {"entry": entry, "question": question, "result": result}
        if result is None:
            unmatched[subject].append(record)
        elif result.get("ambiguous"):
            ambiguous[subject].append(record)
        else:
            tagged[subject].append(record)
    return tagged, ambiguous, unmatched


def pick_subjects(
    tagged: dict[str, list[dict]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (compulsory, optional) subject lists sorted by tagged count."""
    compulsory = []
    optional = []
    for subject, records in tagged.items():
        categories = {
            (r["entry"].get("category") or "") for r in records
        }
        # Use the manifest category; papers without it fall back by group.
        group = "compulsory" if "compulsory" in categories else "optional"
        row = (subject, len(records))
        (compulsory if group == "compulsory" else optional).append(row)
    compulsory.sort(key=lambda kv: (-kv[1], kv[0]))
    optional.sort(key=lambda kv: (-kv[1], kv[0]))
    return compulsory[:COMPULSORY_COUNT], optional[:OPTIONAL_COUNT]


def _snippet(text: str, limit: int = TEXT_SNIPPET_CHARS) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def render_report(
    tagged: dict[str, list[dict]],
    ambiguous: dict[str, list[dict]],
    unmatched: dict[str, list[dict]],
    per_subject: int = DEFAULT_PER_SUBJECT,
    seed: int = DEFAULT_SEED,
) -> str:
    rng = random.Random(seed)
    compulsory, optional = pick_subjects(tagged)
    chosen = compulsory + optional

    lines = [
        "# Code Tagger Quality Report",
        "",
        f"Generated: {utcnow_iso()}  ",
        f"Seed: `{seed}` — samples are reproducible.  ",
        "Source: offline run of `tag_with_topics` over `data/past_papers/parsed/` "
        "and the official syllabus topics in `data/syllabus/parsed/`.",
        "",
        "## Summary (all parsed questions)",
        "",
        "| Subject | Group | Code-tagged | Ambiguous (→ AI) | No match (→ AI) |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    subjects = sorted(
        set(tagged) | set(ambiguous) | set(unmatched),
        key=lambda s: (-len(tagged.get(s, [])), s),
    )
    group_by_subject: dict[str, str] = {}
    for bucket in (tagged, ambiguous, unmatched):
        for subject, records in bucket.items():
            categories = {(r["entry"].get("category") or "") for r in records}
            if subject not in group_by_subject:
                group_by_subject[subject] = (
                    "compulsory" if "compulsory" in categories else "optional"
                )
            elif "compulsory" in categories:
                group_by_subject[subject] = "compulsory"
    for subject in subjects:
        group = group_by_subject.get(subject, "optional")
        lines.append(
            f"| {subject} | {group} | {len(tagged.get(subject, []))} | "
            f"{len(ambiguous.get(subject, []))} | {len(unmatched.get(subject, []))} |"
        )
    lines += [
        "",
        "Ambiguous = the code matcher found two syllabus topics scoring almost "
        "equally; those questions are sent to the AI queue instead of keeping "
        "a possibly wrong code tag.",
        "",
        "## Sample tagged questions",
        "",
    ]
    for index, (subject, _count) in enumerate(chosen, start=1):
        records = tagged.get(subject) or []
        lines.append(f"### {index}. {subject} ({len(records)} code-tagged)")
        lines.append("")
        if not records:
            lines.append("_No code-tagged questions._")
            lines.append("")
            continue
        sample = rng.sample(records, min(per_subject, len(records)))
        for record in sample:
            entry = record["entry"]
            question = record["question"]
            result = record["result"]
            qtype = question.get("questionType") or "?"
            lines.append(
                f"- **{entry.get('title') or entry.get('stem')}** — "
                f"Q{question.get('number')} ({qtype}), p.{question.get('page')}, "
                f"{question.get('marks') or '?'} marks"
            )
            lines.append(f"  - Text: {_snippet(question.get('text') or '')}")
            if question.get("options"):
                options = "; ".join(str(o) for o in question["options"])
                lines.append(f"  - Options: {_snippet(options, 200)}")
            lines.append(
                f"  - Code tag → **{result.get('topicTitle')}** "
                f"(topic {result.get('topicNumber') or '?'}, paper "
                f"{result.get('paper') or '?'}) — confidence "
                f"{result.get('confidence')}"
            )
            terms = ", ".join(result.get("matchedTerms") or [])
            lines.append(f"  - Matched keywords: {terms or '(none recorded)'}")
        lines.append("")
    return "\n".join(lines)


def run(args) -> dict:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    topics = load_syllabus_topics()
    tagged, ambiguous, unmatched = collect_tagged(topics)
    report = render_report(
        tagged, ambiguous, unmatched,
        per_subject=args.per_subject, seed=args.seed,
    )
    out_path = Path(args.out) if args.out else REPORTS_DIR / "tag_quality.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")

    compulsory, optional = pick_subjects(tagged)
    summary = {
        "syllabusTopics": len(topics),
        "questionsScanned": sum(len(v) for v in tagged.values())
        + sum(len(v) for v in ambiguous.values())
        + sum(len(v) for v in unmatched.values()),
        "codeTagged": sum(len(v) for v in tagged.values()),
        "ambiguous": sum(len(v) for v in ambiguous.values()),
        "unmatched": sum(len(v) for v in unmatched.values()),
        "subjectsShown": [s for s, _ in compulsory + optional],
        "reportPath": str(out_path),
    }
    record_progress(
        "tag-quality-report",
        status="done",
        finishedAt=utcnow_iso(),
        progress=(
            f"code={summary['codeTagged']} ambiguous={summary['ambiguous']} "
            f"unmatched={summary['unmatched']} -> {out_path.name}"
        ),
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-subject", type=int, default=DEFAULT_PER_SUBJECT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
