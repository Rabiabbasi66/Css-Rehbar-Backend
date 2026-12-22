"""Offline tests for the study-notes source library and lesson drafting.

No network access: fetch/robots calls are monkeypatched.
"""

import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services import curriculum_service  # noqa: E402
from scripts import build_source_library as lib  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402


# ---------------------------------------------------------------------------
# build_source_library
# ---------------------------------------------------------------------------


def test_use_scope_personal_only_for_nc_sa():
    rec = {
        "decision": "allowed",
        "licence": "CC BY-NC-SA 4.0",
        "commercialUse": "no",
        "shareAlike": "yes",
        "official": False,
    }
    assert lib._use_scope(rec) == "personal_only"


def test_use_scope_production_ok_for_cc_by():
    rec = {
        "decision": "allowed",
        "licence": "CC BY 4.0",
        "commercialUse": "yes",
        "shareAlike": "no",
        "official": False,
    }
    assert lib._use_scope(rec) == "production_ok"


def test_use_scope_blocked_when_not_allowed():
    for decision in ("restricted", "skipped", "not-found"):
        rec = {"decision": decision, "licence": "CC BY-NC", "commercialUse": "no"}
        assert lib._use_scope(rec) == "blocked"


def test_use_scope_official_unknown_licence_is_production_ok():
    rec = {"decision": "allowed", "official": True, "licence": "", "licenceFound": "not found (PDF)"}
    assert lib._use_scope(rec) == "production_ok"


def test_sniff_flags_nc_sa_not_downgraded_by_stray_by():
    # A page mentioning both licences must resolve to the stricter one only
    # when the text actually states it; ambiguous text stays conservative.
    flags = lib._sniff_licence_to_flags(
        "Creative Commons Attribution-NonCommercial-ShareAlike 4.0 (CC BY NC-SA)"
    )
    assert flags == ("CC BY-NC-SA 4.0", "no", "yes")
    flags_by = lib._sniff_licence_to_flags("licensed under CC BY 4.0")
    assert flags_by == ("CC BY 4.0", "yes", "no")
    assert lib._sniff_licence_to_flags("all rights reserved") is None


def test_fetch_source_skipped_never_fetches(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("must not fetch skipped sources")

    monkeypatch.setattr(lib, "_http_get", _boom)
    monkeypatch.setattr(lib, "_robots_allows", _boom)
    record = lib.fetch_source(
        {"id": "x", "decision_hint": "skipped", "reason_hint": "prep site"},
        pause=0,
    )
    assert record["decision"] == "skipped"
    assert record["fetched"] is False


def test_fetch_source_robots_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (False, "robots.txt disallows"))
    monkeypatch.setattr(
        lib, "_http_get",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not fetch")),
    )
    record = lib.fetch_source(
        {"id": "x", "url": "https://example.com/a", "decision_hint": "allowed"},
        pause=0,
    )
    assert record["decision"] == "skipped"
    assert "robots" in record["reason"].lower()


def test_fetch_source_allowed_writes_text(monkeypatch, tmp_path):
    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "robots.txt ok"))
    monkeypatch.setattr(
        lib, "_http_get",
        lambda url, timeout=30: (200, b"<html><body>Hello CC BY 4.0 world</body></html>", "text/html"),
    )
    record = lib.fetch_source(
        {
            "id": "src-1",
            "subject": "Pakistan Affairs",
            "title": "T",
            "url": "https://example.com/a",
            "decision_hint": "allowed",
        },
        pause=0,
    )
    assert record["decision"] == "allowed"
    assert record["useScope"] == "production_ok"
    assert record["fetched"] is True
    assert record["savedAs"] == "src-1.txt"
    assert (tmp_path / "src-1.txt").is_file()


def test_fetch_source_nc_page_becomes_restricted(monkeypatch, tmp_path):
    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "robots.txt ok"))
    monkeypatch.setattr(
        lib, "_http_get",
        lambda url, timeout=30: (
            200,
            b"<html><body>Licensed under Creative Commons Attribution-NonCommercial-ShareAlike</body></html>",
            "text/html",
        ),
    )
    record = lib.fetch_source(
        {"id": "src-2", "url": "https://example.com/b", "decision_hint": "allowed"},
        pause=0,
    )
    # NC-SA page text -> still "allowed" but personal_only, never production
    assert record["decision"] == "allowed"
    assert record["useScope"] == "personal_only"


def test_fetch_source_http_404_not_found(monkeypatch, tmp_path):
    import urllib.error

    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "robots.txt ok"))

    def _raise(url, timeout=30):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(lib, "_http_get", _raise)
    record = lib.fetch_source(
        {"id": "src-3", "url": "https://example.com/missing", "decision_hint": "allowed"},
        pause=0,
    )
    assert record["decision"] == "not-found"
    assert record["httpStatus"] == 404


# ---------------------------------------------------------------------------
# draft_study_lessons helpers
# ---------------------------------------------------------------------------


def test_load_library_only_allowed_and_fetched(tmp_path):
    lines = [
        {"id": "a", "decision": "allowed", "fetched": True, "useScope": "production_ok"},
        {"id": "b", "decision": "restricted", "fetched": True, "useScope": "blocked"},
        {"id": "c", "decision": "allowed", "fetched": False, "useScope": "production_ok"},
        {"id": "d", "decision": "skipped", "fetched": False, "useScope": "blocked"},
    ]
    path = tmp_path / "library.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in lines), encoding="utf-8")
    loaded = lessons.load_library(path)
    assert [r["id"] for r in loaded] == ["a"]


def test_load_library_personal_only_needs_personal_mode(tmp_path):
    lines = [
        {"id": "prod", "decision": "allowed", "fetched": True, "useScope": "production_ok"},
        {"id": "pers", "decision": "allowed", "fetched": True, "useScope": "personal_only"},
        {"id": "unk", "decision": "allowed", "fetched": True},
    ]
    path = tmp_path / "library.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in lines), encoding="utf-8")
    personal = lessons.load_library(path, app_mode="personal")
    production = lessons.load_library(path, app_mode="production")
    assert {r["id"] for r in personal} == {"prod", "pers", "unk"}
    # unknown scope is treated as personal_only -> excluded in production
    assert {r["id"] for r in production} == {"prod"}


def test_keywords_for_topic_filters_stopwords():
    topic = {"title": "Simla Agreement and its impact", "text": "Simla agreement 1972 Kashmir"}
    kws = lessons._keywords_for(topic)
    assert "simla" in kws
    assert "the" not in kws
    assert "and" not in kws
    assert len(kws) <= 12


def test_source_excerpt_picks_keyword_dense_window():
    filler = "lorem ipsum dolor sit amet " * 400
    text = filler + "Indus Waters Treaty 1960 Karachi agreement " + filler
    excerpt = lessons.source_excerpt(text, ["indus", "treaty", "karachi"])
    assert "Indus Waters Treaty" in excerpt
    assert len(excerpt) <= lessons.EXCERPT_CHARS


def test_pick_sources_matches_subject_and_limits(tmp_path):
    raw = tmp_path
    (raw / "s1.txt").write_text("flood 2010 pakistan disaster " * 50, encoding="utf-8")
    (raw / "s2.txt").write_text("unrelated chemistry text " * 50, encoding="utf-8")
    sources = [
        {"id": "s1", "subject": "Pakistan Affairs", "savedAs": "s1.txt", "title": "A", "url": "u", "publisher": "p"},
        {"id": "s2", "subject": "Chemistry", "savedAs": "s2.txt", "title": "B", "url": "u", "publisher": "p"},
    ]
    topic = {"subject": "Pakistan Affairs", "title": "Floods 2010", "text": "flood 2010"}
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert [p["id"] for p in picked] == ["s1"]
    assert picked[0]["text"]


def test_pick_sources_skips_incomplete_text(tmp_path):
    """Landing-page stubs must never feed lesson excerpts."""
    raw = tmp_path
    (raw / "stub.txt").write_text("skip navigation menu links " * 50, encoding="utf-8")
    (raw / "full.txt").write_text("flood 2010 pakistan disaster " * 50, encoding="utf-8")
    sources = [
        {"id": "stub", "subject": "Pakistan Affairs", "savedAs": "stub.txt",
         "title": "Stub", "url": "u", "incompleteText": True},
        {"id": "full", "subject": "Pakistan Affairs", "savedAs": "full.txt",
         "title": "Full", "url": "u"},
    ]
    topic = {"subject": "Pakistan Affairs", "title": "Floods 2010", "text": "flood"}
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert [p["id"] for p in picked] == ["full"]


def test_pick_sources_extra_subjects_extends_mapping(tmp_path):
    """extraSubjects lets a shared source (e.g. World Bank) feed a lesson
    subject it was not originally tagged with — but only when its text
    actually matches the topic keywords."""
    raw = tmp_path
    (raw / "wb.txt").write_text("economic growth inflation poverty " * 50, encoding="utf-8")
    (raw / "unrel.txt").write_text("chemistry lab beaker " * 50, encoding="utf-8")
    sources = [
        {"id": "wb", "subject": "Current Affairs", "savedAs": "wb.txt",
         "title": "WB", "url": "u", "extraSubjects": ["Pakistan Affairs"]},
        {"id": "unrel", "subject": "Current Affairs", "savedAs": "unrel.txt",
         "title": "Unrel", "url": "u"},
    ]
    topic = {"subject": "Pakistan Affairs", "title": "Economic conditions",
             "text": "economic growth inflation"}
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert [p["id"] for p in picked] == ["wb"]
    # A different subject must NOT see the extraSubjects source.
    topic2 = {"subject": "Islamic Studies", "title": "Economic conditions",
              "text": "economic growth inflation"}
    assert lessons.pick_sources(topic2, sources, raw_dir=raw) == []


def test_pick_sources_skips_syllabus_stub(tmp_path):
    """Syllabus/bibliography documents self-match topic keywords but are
    not lesson content — they must never feed excerpts."""
    raw = tmp_path
    (raw / "syl.txt").write_text("economic conditions survey budget " * 50, encoding="utf-8")
    (raw / "real.txt").write_text("economic conditions survey budget " * 50, encoding="utf-8")
    sources = [
        {"id": "syl", "subject": "Pakistan Affairs", "savedAs": "syl.txt",
         "title": "Syllabus", "url": "u", "noLessonExcerpts": True},
        {"id": "real", "subject": "Pakistan Affairs", "savedAs": "real.txt",
         "title": "Real", "url": "u"},
    ]
    topic = {"subject": "Pakistan Affairs", "title": "Economic conditions",
             "text": "economic conditions survey budget"}
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert [p["id"] for p in picked] == ["real"]


def test_pick_sources_mpt_aliases_reuse_css_sources(tmp_path):
    """MPT papers draw on the matching CSS subject's sources via the
    declared SUBJECT_ALIASES map."""
    raw = tmp_path
    (raw / "eng.txt").write_text("essay composition grammar " * 50, encoding="utf-8")
    sources = [
        {"id": "eng", "subject": "English Essay", "savedAs": "eng.txt",
         "title": "E", "url": "u"},
    ]
    topic = {"subject": "MPT English", "title": "English essay",
             "text": "essay composition grammar"}
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert [p["id"] for p in picked] == ["eng"]
    # A subject with no alias must not see it.
    topic2 = {"subject": "MPT Urdu", "title": "English essay",
              "text": "essay composition grammar"}
    assert lessons.pick_sources(topic2, sources, raw_dir=raw) == []


def test_note_doc_draft_status_and_citations():
    topic = {"_id": "t-1", "subject": "Pakistan Affairs", "title": "Topic", "paper": "PA", "topicNumber": "1"}
    payload = {
        "title": "Lesson",
        "body": "Body text",
        "keyPoints": ["a", "b"],
        "citations": [
            {"source_id": "s1", "title": "Src", "url": "https://x"},
            {"source_id": "s1", "title": "dup", "url": "https://x"},
            {"title": "no id"},
        ],
    }
    doc = lessons._note_doc(topic, payload, insufficient=False, model="m")
    assert doc["_id"] == "note-t-1"
    assert doc["status"] == "ai_draft"
    assert doc["needsScholarReview"] is False
    assert doc["needsHumanReview"] is True
    assert doc["sourceScope"] == "production_ok"
    assert len(doc["citations"]) == 1


def test_note_doc_personal_only_scope():
    topic = {"_id": "t-3", "subject": "Pakistan Affairs", "title": "Topic"}
    payload = {"body": "Body", "citations": []}
    doc = lessons._note_doc(
        topic, payload, insufficient=False, model="m", source_scope="personal_only"
    )
    assert doc["status"] == "ai_draft"
    assert doc["sourceScope"] == "personal_only"


def test_note_doc_not_found_has_no_human_review():
    topic = {"_id": "t-2", "subject": "Islamic Studies / Ethics", "title": "Topic"}
    doc = lessons._note_doc(topic, None, insufficient=True, model="")
    assert doc["status"] == "not_found"
    assert doc["needsScholarReview"] is True
    assert doc["needsHumanReview"] is False
    assert doc["sourceScope"] == "production_ok"
    assert doc["body"] == ""


# ---------------------------------------------------------------------------
# curriculum_service study-notes merge
# ---------------------------------------------------------------------------


def _subject_with_topics():
    return {
        "id": "subj-1",
        "topics": [
            {
                "id": curriculum_service.SYLLABUS_TOPIC_PREFIX + "t-1",
                "title": "Topic One",
                "topics": [],
                "lessons": [],
            }
        ],
    }


def test_merge_study_notes_appends_ai_draft(mongo_db):
    mongo_db["study_notes"].insert_one(
        {
            "_id": "note-t-1",
            "topicId": "t-1",
            "status": "ai_draft",
            "topicTitle": "Topic One",
            "body": "Draft body",
            "keyPoints": ["k1"],
            "citations": [{"title": "Src A", "url": "https://a"}],
        }
    )
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    lessons_list = subject["topics"][0]["lessons"]
    assert len(lessons_list) == 1
    assert lessons_list[0]["id"] == "note-t-1"
    assert lessons_list[0]["duration"] == "ai_draft"
    assert "Src A" in lessons_list[0]["summary"]


def test_merge_study_notes_appends_not_found(mongo_db):
    mongo_db["study_notes"].insert_one(
        {"_id": "note-t-1", "topicId": "t-1", "status": "not_found", "topicTitle": "Topic One"}
    )
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    lesson = subject["topics"][0]["lessons"][0]
    assert lesson["duration"] == "not found"
    assert "not found" in lesson["summary"].lower()


def test_merge_study_notes_idempotent(mongo_db):
    mongo_db["study_notes"].insert_one(
        {"_id": "note-t-1", "topicId": "t-1", "status": "ai_draft", "body": "x", "topicTitle": "T"}
    )
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    curriculum_service._merge_study_notes(mongo_db, [subject])
    assert len(subject["topics"][0]["lessons"]) == 1


def test_merge_study_notes_no_collection_is_safe(mongo_db):
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    assert subject["topics"][0]["lessons"] == []


# ---------------------------------------------------------------------------
# tagging-priority reserve + wiki relevance + purge
# ---------------------------------------------------------------------------


def test_tagging_reserve_zero_when_no_pending(mongo_db):
    assert lessons._tagging_reserve(mongo_db, 50) == 0


def test_tagging_reserve_covers_pending_batches(mongo_db):
    docs = [
        {"tagStatus": "ai-pending"} for _ in range(45)
    ]
    mongo_db["past_questions"].insert_many(docs)
    # 45 pending -> 3 batches reserved
    assert lessons._tagging_reserve(mongo_db, 50) == 3


def test_tagging_reserve_capped_by_remaining_cap(mongo_db):
    mongo_db["pipeline_state"].insert_one(
        {"_id": "ai-tagging", "day": "2000-01-01", "calls": 0}
    )
    mongo_db["past_questions"].insert_many(
        [{"tagStatus": "ai-pending"} for _ in range(2000)]
    )
    # 2000 pending -> 100 batches, but cap is 50 -> reserve at most 50
    assert lessons._tagging_reserve(mongo_db, 50) == 50


def test_wiki_relevant_strict_requires_title_match():
    from scripts import add_wiki_sources as wiki

    topic = {"title": "Essay writing", "text": "", "subject": "English Essay"}
    article = {"title": "Candidate", "extract": "candidates essays votes"}
    assert wiki._relevant(topic, article) is True   # loose: kw in extract
    assert wiki._relevant(topic, article, strict=True) is False  # strict: title only
    good = {"title": "Essay", "extract": "An essay is..."}
    assert wiki._relevant(topic, good, strict=True) is True


def test_purge_personal_sources(tmp_path, monkeypatch):
    from scripts import purge_personal_only as purge

    lib_path = tmp_path / "library.jsonl"
    lib_path.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"id": "prod", "decision": "allowed", "useScope": "production_ok"},
                {"id": "pers", "decision": "allowed", "useScope": "personal_only"},
                {"id": "blk", "decision": "skipped", "useScope": "blocked"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(purge.lib, "LIBRARY_PATH", lib_path)
    found = purge._personal_sources()
    assert [r["id"] for r in found] == ["pers"]


# ---------------------------------------------------------------------------
# honest depth levels (source_coverage_report)
# ---------------------------------------------------------------------------


def test_depth_levels():
    from scripts import source_coverage_report as cov

    assert cov._depth({"production_relevant": 2, "production_weak": 0, "personal": 0}) == "good"
    assert cov._depth({"production_relevant": 1, "production_weak": 5, "personal": 3}) == "ok"
    assert cov._depth({"production_relevant": 0, "production_weak": 1, "personal": 0}) == "thin"
    assert cov._depth({"production_relevant": 0, "production_weak": 0, "personal": 4}) == "thin"
    assert cov._depth({"production_relevant": 0, "production_weak": 0, "personal": 0}) == "none"


def test_match_respects_subject_and_scope(tmp_path):
    from scripts import source_coverage_report as cov

    (tmp_path / "prod.txt").write_text(
        "flood disaster pakistan 2010 indus river basin " * 30, encoding="utf-8"
    )
    (tmp_path / "pers.txt").write_text(
        "flood disaster pakistan 2010 indus river basin " * 30, encoding="utf-8"
    )
    (tmp_path / "other.txt").write_text(
        "completely unrelated chemistry text " * 30, encoding="utf-8"
    )
    sources = [
        {"id": "p1", "subject": "Pakistan Affairs", "savedAs": "prod.txt", "useScope": "production_ok"},
        {"id": "p2", "subject": "Pakistan Affairs", "savedAs": "pers.txt", "useScope": "personal_only"},
        {"id": "o1", "subject": "Chemistry", "savedAs": "other.txt", "useScope": "production_ok"},
    ]
    pairs = cov._source_texts(sources, tmp_path)
    topic = {"subject": "Pakistan Affairs", "title": "Floods 2010", "text": "flood 2010 indus"}
    match = cov._match(topic, pairs)
    # prod source relevant (>=2 distinct kws), personal counts separately,
    # other-subject source must be ignored entirely
    assert match["production_relevant"] == 1
    assert match["personal"] == 1
    assert cov._depth(match) == "ok"


def test_fetch_source_copies_optional_fields(monkeypatch, tmp_path):
    """archiveTimestamp/scheme/year/tier pass through to the record."""
    import scripts.build_source_library as lib

    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "ok"))
    monkeypatch.setattr(lib.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        lib, "_http_get",
        lambda url: (200, b"not a pdf or html", "text/plain"),
    )
    cand = {
        "id": "x-archive", "subject": "CSS Administration",
        "title": "t", "url": "https://example.com/x.pdf",
        "decision_hint": "allowed",
        "archiveTimestamp": "20141023012309",
        "scheme": "CE-2010", "year": "2010", "tier": "syllabus",
    }
    rec = lib.fetch_source(cand, pause=0)
    assert rec["archiveTimestamp"] == "20141023012309"
    assert rec["scheme"] == "CE-2010" and rec["year"] == "2010"
    assert rec["tier"] == "syllabus"


def test_pipeline_tables_syllabus_rows_filters(tmp_path, monkeypatch):
    import scripts.pipeline_tables as pt

    recs = [
        {"subject": "CSS Administration", "tier": "syllabus",
         "scheme": "CE-2010", "year": "2010", "title": "s",
         "decision": "allowed", "url": "u"},
        {"subject": "Pakistan Affairs", "tier": "",
         "title": "no tier -> excluded", "decision": "allowed"},
        {"subject": "CSS Administration", "tier": "rules",
         "scheme": "CE-2014", "title": "r", "decision": "allowed"},
    ]
    rows = pt._syllabus_rows(recs)
    assert len(rows) == 2
    assert {r["tier"] for r in rows} == {"syllabus", "rules"}


# ---------------------------------------------------------------------------
# fetch_openstax_full
# ---------------------------------------------------------------------------


def test_openstax_parse_toc_slugs():
    from scripts import fetch_openstax_full as fos

    tree = {
        "title": "Book", "slug": "book",
        "contents": [
            {"title": "Preface", "slug": "preface", "contents": []},
            {"title": "<span>1</span> Unit", "slug": "1-unit", "contents": [
                {"title": "<span>1</span> Chapter", "slug": "1-chapter",
                 "contents": [
                     {"title": "Introduction", "slug": "1-introduction",
                      "contents": []},
                     {"title": "<span>1.1</span> Section", "slug": "1-1-section",
                      "contents": []},
                 ]},
            ]},
        ],
    }
    html = "<html><script>window.__PRELOADED_STATE__ = " + json.dumps(
        {"content": {"book": {"tree": tree}}}) + ";</script></html>"
    slugs = fos.parse_toc_slugs(html)
    assert [s["slug"] for s in slugs] == ["preface", "1-introduction", "1-1-section"]
    assert slugs[1]["title"] == "Introduction"
    assert "1.1" in slugs[2]["title"]


def test_openstax_parse_toc_slugs_no_state():
    from scripts import fetch_openstax_full as fos

    assert fos.parse_toc_slugs("<html>no state</html>") == []
    assert fos.parse_toc_slugs(
        "window.__PRELOADED_STATE__ = {bad json" ) == []


def test_openstax_book_slug():
    from scripts import fetch_openstax_full as fos

    rec = {"url": "https://openstax.org/books/biology-2e/pages/1-introduction"}
    assert fos.book_slug(rec) == "biology-2e"
    assert fos.book_slug({"url": "https://example.com/x"}) == ""


# ---------------------------------------------------------------------------
# paper-section scoping (cross-subject leak fix)
# ---------------------------------------------------------------------------


def test_paper_sections_splits_on_markers():
    text = (
        "PAPER:       SOCIOLOGY                 (100 MARKS)\n"
        "I. General Sociology\npoverty education health\n"
        "PAPER:               PAKISTAN AFFAIRS              (100 MARKS)\n"
        "I. Ideology of Pakistan\n"
    )
    sections = lessons.paper_sections(text)
    assert [n for n, _ in sections] == ["sociology", "pakistan affairs"]
    pa = lessons.scope_text_to_paper(text, "PAKISTAN AFFAIRS")
    assert "Ideology of Pakistan" in pa
    assert "poverty education health" not in pa


def test_scope_text_to_paper_no_markers_returns_full():
    text = "plain single-subject document text"
    assert lessons.scope_text_to_paper(text, "PAKISTAN AFFAIRS") == text


def test_scope_text_to_paper_unknown_paper_returns_empty():
    text = (
        "PAPER: SOCIOLOGY (100 MARKS)\nsociology text\n"
        "PAPER: PAKISTAN AFFAIRS (100 MARKS)\npa text\n"
    )
    assert lessons.scope_text_to_paper(text, "CHEMISTRY") == ""
    # No paper hint on a sectioned doc -> empty, never cross-subject.
    assert lessons.scope_text_to_paper(text, "") == ""


def test_pick_sources_never_leaks_other_subject_section(tmp_path):
    """A PA lesson must not receive Sociology text from a shared PDF."""
    raw = tmp_path
    syllabus = (
        "PAPER:       SOCIOLOGY                 (100 MARKS)\n"
        "I. General Sociology\n"
        "social problems poverty education health deviance crime " * 30 +
        "\nPAPER:               PAKISTAN AFFAIRS              (100 MARKS)\n"
        "I. Ideology of Pakistan\n"
        "ideology pakistan muslim renaissance movements reforms " * 30
    )
    (raw / "syllabus.txt").write_text(syllabus, encoding="utf-8")
    sources = [
        {"id": "pk-fpsc-syllabus", "subject": "Pakistan Affairs",
         "savedAs": "syllabus.txt", "title": "Syllabus", "url": "u"},
    ]
    topic = {
        "subject": "Pakistan Affairs",
        "paper": "PAKISTAN AFFAIRS",
        "title": "Prevailing Social Problems of Pakistan",
        "text": "social problems poverty education",
    }
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert len(picked) == 1
    excerpt = picked[0]["text"].lower()
    assert "sociology" not in excerpt
    assert "ideology" in excerpt or "pakistan affairs" in excerpt


# ---------------------------------------------------------------------------
# citation years + outdated label + sections
# ---------------------------------------------------------------------------


def test_source_year_prefers_pub_year():
    assert lessons._source_year({"pubYear": 1924}) == 1924
    assert lessons._source_year({"year": "2016"}) == 2016
    assert lessons._source_year({"archiveTimestamp": "20141023012309"}) == 2014
    assert lessons._source_year({"accessDate": "2026-12-20"}) == 2026
    assert lessons._source_year({}) is None


def test_note_doc_citation_year_and_outdated_label():
    topic = {
        "_id": "t-old", "subject": "Pakistan Affairs",
        "title": "The Recent Constitutional Amendments",
        "text": "constitutional amendments latest",
    }
    payload = {
        "title": "L", "body": "Body",
        "keyPoints": [],
        "citations": [{"source_id": "old-src", "title": "S", "url": "u"}],
        "sections": {"introduction": "Intro text",
                     "background": "not covered in our sources"},
    }
    doc = lessons._note_doc(
        topic, payload, insufficient=False, model="m",
        source_years={"old-src": 2010},
    )
    assert doc["status"] == "ai_draft"
    assert doc["citations"][0]["year"] == 2010
    assert doc["mayBeOutdated"] is True
    assert doc["freshnessNote"] == lessons.FRESHNESS_LABEL
    # sections are stored; missing ones become the honest marker
    assert doc["sections"]["introduction"] == "Intro text"
    assert doc["sections"]["impact"] == "not covered in our sources"
    assert "## Introduction" in doc["body"]


def test_note_doc_recent_source_no_outdated_label():
    topic = {
        "_id": "t-new", "subject": "Pakistan Affairs",
        "title": "Latest Constitutional Amendments",
        "text": "amendments",
    }
    payload = {
        "title": "L", "body": "Body", "keyPoints": [],
        "citations": [{"source_id": "new-src", "title": "S", "url": "u"}],
    }
    doc = lessons._note_doc(
        topic, payload, insufficient=False, model="m",
        source_years={"new-src": 2025},
    )
    assert doc["mayBeOutdated"] is False
    assert doc["freshnessNote"] == ""


def test_note_doc_non_sensitive_topic_never_outdated():
    topic = {"_id": "t-x", "subject": "Pakistan Affairs",
             "title": "Ideology of Pakistan", "text": "ideology"}
    payload = {"title": "L", "body": "Body", "keyPoints": [],
               "citations": []}
    doc = lessons._note_doc(
        topic, payload, insufficient=False, model="m",
        source_years={},
    )
    assert doc["mayBeOutdated"] is False
