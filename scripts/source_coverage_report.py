"""Honest source-coverage report for the six compulsory subjects.

Each syllabus topic is classified into a depth level:

- ``good``  — 2+ ``production_ok`` sources (official / CC BY / public
  domain) each with a *relevant* passage (>=2 distinct topic keywords);
- ``ok``    — 1 such source;
- ``thin``  — only weak keyword matches (1 keyword) and/or only
  ``personal_only`` sources (NC/SA licences, Wikipedia/Wikibooks);
- ``none``  — no usable source matched at all.

``--before-wiki`` excludes ``wiki-*`` library records to show the gap-fill
effect. ``--list-thin-none`` prints the thin/none topic titles, and
``--only-personal`` lists topics whose ONLY matches are personal_only.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/source_coverage_report.py
    backend/.venv/Scripts/python.exe backend/scripts/source_coverage_report.py --before-wiki
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.data.subjects import COMPULSORY_SUBJECTS  # noqa: E402
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402
from scripts import build_source_library as lib  # noqa: E402

RELEVANT_KW_MIN = 2

# Manual audit overrides (see data/sources/reports/depth_audit_*.md,
# audited 2026-12-20). Topics whose automated "good" rating rested on
# keyword hits inside navigation/index text — not real passages — were
# downgraded by hand. Value: (forced_depth, reason).
DEPTH_OVERRIDES = {
    # GSA — matched passages were MedlinePlus topic-index link text,
    # NASA/NIST page chrome or Mill's-Logic TOC, not real coverage.
    "syl-general-science-ability-general-science-ability-001": (
        "ok", "Physical Sciences: NASA solar-system page has real on-topic text but other 'relevant' hits are generic keywords"),
    "syl-general-science-ability-general-science-ability-006": (
        "thin", "Quantitative Ability: every production hit is a generic keyword ('ability','basic','concepts'); no maths passage"),
    "syl-general-science-ability-general-science-ability-002": (
        "thin", "Biological Sciences: matches are index/link text, no cell-biology passage"),
    "syl-general-science-ability-general-science-ability-003": (
        "thin", "Quantitative Ability: generic keyword hits ('ability','basic'), no math-skills passage"),
    "syl-general-science-ability-general-science-ability-004": (
        "ok", "Food Science: MedlinePlus nutrition index is topically exact but shallow"),
    "syl-general-science-ability-general-science-ability-005": (
        "ok", "IT: NIST ITL page is on-topic but is a lab overview, not computer fundamentals"),
    "syl-general-science-ability-general-science-ability-007": (
        "ok", "Logical Reasoning: Mill's System of Logic is genuinely relevant; other hits are noise"),
    "syl-general-science-ability-general-science-ability-008": (
        "thin", "Mental Abilities: all matches coincidental keywords in nav/TOC text"),
    # Precis — grammar/usage books matched generic words; no précis or
    # comprehension or Urdu-translation content exists in the library.
    "syl-english-precis-composition-english-precis-composition-001": (
        "ok", "Precis Writing: plainlanguage.gov is the only borderline-relevant source"),
    "syl-english-precis-composition-english-precis-composition-002": (
        "thin", "Reading Comprehension: no comprehension passage matched; keyword noise only"),
    "syl-english-precis-composition-english-precis-composition-005": (
        "thin", "Grouping of Words: only generic 'list/words' hits, no grouping content"),
    "syl-english-precis-composition-english-precis-composition-006": (
        "thin", "Pairs of Words: matches are generic ('different','meanings','shall'), excerpts are unrelated chapters"),
    "syl-english-precis-composition-english-precis-composition-007": (
        "thin", "Translation: sources cover English usage, not Urdu-to-English translation"),
}


def _source_texts(sources: list[dict], raw_dir: Path) -> list[tuple[dict, str]]:
    out = []
    for src in sources:
        saved = src.get("savedAs") or ""
        path = raw_dir / saved if saved else None
        if path is None or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if text.strip():
            out.append((src, text))
    return out


def _match(topic: dict, pairs: list[tuple[dict, str]]) -> dict:
    """Return per-source match stats for one topic.

    ``{"production_relevant", "production_weak", "personal"}`` counts.
    """
    kws = lessons._keywords_for(topic)
    subject = topic.get("subject") or ""
    prod_rel = prod_weak = personal = 0
    for src, text in pairs:
        if (src.get("subject") or "") != subject:
            continue
        excerpt = lessons.source_excerpt(text, kws)
        if not excerpt:
            continue
        low = excerpt.lower()
        distinct = sum(1 for kw in kws if kw in low)
        hits = sum(low.count(kw) for kw in kws)
        if hits == 0:
            continue
        scope = src.get("useScope") or "personal_only"
        if scope == "production_ok":
            if distinct >= RELEVANT_KW_MIN:
                prod_rel += 1
            else:
                prod_weak += 1
        else:
            personal += 1
    return {
        "production_relevant": prod_rel,
        "production_weak": prod_weak,
        "personal": personal,
    }


def _depth(match: dict) -> str:
    if match["production_relevant"] >= 2:
        return "good"
    if match["production_relevant"] >= 1:
        return "ok"
    if match["production_weak"] or match["personal"]:
        return "thin"
    return "none"


def run(args) -> dict:
    from app.db import close_client, get_database

    settings = get_settings()
    db = get_database()
    sources = lessons.load_library(app_mode=settings.app_mode)
    if args.before_wiki:
        sources = [s for s in sources if not str(s.get("id") or "").startswith("wiki-")]
    pairs = _source_texts(sources, lib.RAW_DIR)

    titles = [s["title"] for s in COMPULSORY_SUBJECTS]
    topics = list(
        db[SYLLABUS_TOPICS_COLLECTION].find(
            {"kind": "topic", "subject": {"$in": titles}}
        ).sort([("subject", 1), ("_id", 1)])
    )

    rows = []
    thin_none = []
    only_personal = []
    for title in titles:
        subject_topics = [t for t in topics if t.get("subject") == title]
        counts = {"good": 0, "ok": 0, "thin": 0, "none": 0}
        for topic in subject_topics:
            match = _match(topic, pairs)
            depth = _depth(match)
            topic_id = str(topic.get("_id") or topic.get("id"))
            if topic_id in DEPTH_OVERRIDES:
                depth = DEPTH_OVERRIDES[topic_id][0]
            counts[depth] += 1
            if depth in ("thin", "none"):
                thin_none.append(
                    {"subject": title, "topicId": topic_id,
                     "title": topic.get("title") or "", "depth": depth,
                     "match": match}
                )
            if match["personal"] and not match["production_relevant"] and not match["production_weak"]:
                only_personal.append(
                    {"subject": title, "topicId": topic_id,
                     "title": topic.get("title") or ""}
                )
        total = len(subject_topics)
        rows.append({
            "subject": title,
            "topics": total,
            "good": counts["good"],
            "ok": counts["ok"],
            "thin": counts["thin"],
            "none": counts["none"],
        })

    totals = {k: sum(r[k] for r in rows) for k in ("topics", "good", "ok", "thin", "none")}
    close_client()
    return {
        "appMode": settings.app_mode,
        "beforeWiki": bool(args.before_wiki),
        "usableSources": len(sources),
        "matchedSourceTexts": len(pairs),
        "rows": rows,
        "totals": totals,
        "thinNone": thin_none,
        "onlyPersonal": only_personal,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before-wiki", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--list-thin-none", action="store_true")
    parser.add_argument("--only-personal", action="store_true")
    args = parser.parse_args()
    result = run(args)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    print(
        f"APP_MODE={result['appMode']}  beforeWiki={result['beforeWiki']}  "
        f"usableSources={result['usableSources']}  sourceTexts={result['matchedSourceTexts']}"
    )
    print(f"{'Subject':38} {'Topics':>6} {'good':>5} {'ok':>4} {'thin':>5} {'none':>5}")
    for r in result["rows"]:
        print(
            f"{r['subject']:38} {r['topics']:>6} {r['good']:>5} {r['ok']:>4} "
            f"{r['thin']:>5} {r['none']:>5}"
        )
    t = result["totals"]
    print(
        f"{'TOTAL':38} {t['topics']:>6} {t['good']:>5} {t['ok']:>4} "
        f"{t['thin']:>5} {t['none']:>5}"
    )
    if args.list_thin_none or args.only_personal:
        if args.list_thin_none:
            print("\n--- thin / none topics ---")
            for item in result["thinNone"]:
                m = item["match"]
                print(
                    f"[{item['depth']:>4}] {item['subject']} :: {item['title']} "
                    f"(prodRel={m['production_relevant']} prodWeak={m['production_weak']} pers={m['personal']})"
                )
        if args.only_personal:
            print("\n--- topics with ONLY personal_only sources ---")
            for item in result["onlyPersonal"]:
                print(f"{item['subject']} :: {item['title']}")


if __name__ == "__main__":
    main()
