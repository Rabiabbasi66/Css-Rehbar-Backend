"""Human-audit report for ``good``/``ok`` depth ratings.

For each syllabus topic in the chosen subjects, prints the topic title,
the keywords used, and — for every source that matched — the source id,
use_scope, distinct-keyword count and the exact excerpt window that
matched. Lets a human judge whether a "good" rating is real coverage or
just a keyword hit.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/depth_audit_report.py \
        --subject "General Science & Ability" --count 10 --seed 42
    backend/.venv/Scripts/python.exe backend/scripts/depth_audit_report.py \
        --subject "English Precis & Composition" --all-good
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db import close_client, get_database  # noqa: E402
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402
from scripts import build_source_library as lib  # noqa: E402
from scripts import source_coverage_report as cov  # noqa: E402

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")


def _topic_sources(topic: dict, pairs: list[tuple[dict, str]]) -> list[dict]:
    """Per-source match detail for one topic (same logic as cov._match)."""
    kws = lessons._keywords_for(topic)
    subject = topic.get("subject") or ""
    out = []
    for src, text in pairs:
        if (src.get("subject") or "") != subject:
            continue
        excerpt = lessons.source_excerpt(text, kws)
        if not excerpt:
            continue
        low = excerpt.lower()
        distinct = sorted(kw for kw in kws if kw in low)
        hits = sum(low.count(kw) for kw in kws)
        if hits == 0:
            continue
        out.append({
            "sourceId": src.get("id"),
            "title": src.get("title"),
            "useScope": src.get("useScope"),
            "distinct": distinct,
            "distinctCount": len(distinct),
            "hits": hits,
            "excerpt": excerpt[:2500],
        })
    return out


def run(args) -> dict:
    settings = get_settings()
    db = get_database()
    sources = lessons.load_library(app_mode=settings.app_mode)
    pairs = cov._source_texts(sources, lib.RAW_DIR)
    topics = list(
        db[SYLLABUS_TOPICS_COLLECTION].find(
            {"kind": "topic", "subject": args.subject}
        ).sort("_id", 1)
    )

    rated = []
    for topic in topics:
        match = cov._match(topic, pairs)
        depth = cov._depth(match)
        if args.all_good:
            if depth != "good":
                continue
        else:
            if depth != "good":
                continue
        rated.append((topic, match, depth))

    if args.all_good:
        selected = rated
    else:
        rng = random.Random(args.seed)
        selected = rng.sample(rated, min(args.count, len(rated)))

    lines = [
        f"# Depth audit — {args.subject}",
        "",
        f"APP_MODE={settings.app_mode}  topics={len(topics)}  "
        f"good={len(rated)}  selected={len(selected)}",
        "",
    ]
    entries = []
    for topic, match, depth in selected:
        detail = _topic_sources(topic, pairs)
        prod = [d for d in detail if d["useScope"] == "production_ok"]
        entries.append({
            "topicId": str(topic.get("_id") or topic.get("id")),
            "title": topic.get("title") or "",
            "depth": depth,
            "match": match,
            "sources": detail,
        })
        lines += [
            "=" * 100,
            f"TOPIC: {topic.get('title')}",
            f"topicId: {topic.get('_id') or topic.get('id')}  depth={depth}  "
            f"prodRel={match['production_relevant']} prodWeak={match['production_weak']} "
            f"personal={match['personal']}",
            f"keywords: {lessons._keywords_for(topic)}",
            "",
        ]
        for d in sorted(detail, key=lambda x: (x["useScope"] != "production_ok", -x["distinctCount"])):
            lines += [
                f"--- SOURCE {d['sourceId']} | {d['title']} | scope={d['useScope']} "
                f"| distinctKws={d['distinctCount']} hits={d['hits']}",
                f"    matched keywords: {', '.join(d['distinct'])}",
                "    excerpt:",
            ]
            for ln in d["excerpt"].splitlines():
                lines.append("    | " + ln[:180])
            lines.append("")
        lines.append("")
    close_client()
    out = lib.SOURCES_DIR / "reports" / f"depth_audit_{_slug(args.subject)}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    return {"report": str(out), "selected": len(selected),
            "goodTotal": len(rated)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--subject", required=True)
    p.add_argument("--count", type=int, default=10)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--all-good", action="store_true",
                   help="audit every 'good' topic instead of sampling")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    result = run(args)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
