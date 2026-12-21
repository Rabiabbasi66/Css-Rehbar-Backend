"""Offline tests for the RAG chunk/embed/search/purge pipeline.

No network and no real embeddings: Gemini calls are monkeypatched.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import mongomock
import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services import gemini_client, rag_chunks, rag_search  # noqa: E402
from scripts import build_rag_chunks, embed_rag_chunks, purge_personal_only  # noqa: E402


# ---------------- rag_chunks text helpers ----------------

def test_language_of_detects_urdu() -> None:
    urdu = "یہ اردو متن ہے جو .std.join"
    assert rag_chunks.language_of("یہ ایک اردو جملہ ہے") == "ur"
    assert rag_chunks.language_of("This is an English sentence.") == "en"
    assert rag_chunks.language_of(urdu) == "ur"


def test_meaningful_chars_ignores_punctuation() -> None:
    assert rag_chunks.meaningful_chars("!!! ??? ---") == 0
    assert rag_chunks.meaningful_chars("abc 123") == 6


def test_strip_gutenberg_header() -> None:
    text = "license boilerplate\n*** START OF THE PROJECT GUTENBERG EBOOK ***\nReal content here."
    out = rag_chunks.strip_gutenberg_header(text)
    assert "Real content" in out
    assert "boilerplate" not in out


def test_chunk_with_stats_drops_short_and_counts() -> None:
    text = "word " * 100 + "tiny"
    chunks, stats = rag_chunks.chunk_with_stats(text, size=200, overlap=20,
                                             min_chars=50)
    assert stats["kept"] == len(chunks)
    assert stats["raw"] >= stats["kept"]
    for c in chunks:
        assert rag_chunks.meaningful_chars(c) >= 50


def test_chunk_hash_stable_and_dedupes() -> None:
    a = rag_chunks.chunk_hash("Hello   World")
    b = rag_chunks.chunk_hash("hello world")
    assert a == b
    assert rag_chunks.chunk_hash("different") != a


def test_strip_nav_lines_removes_link_runs() -> None:
    lines = ["Home", "About Us", "Contact", "News", "Sports", "Weather",
             "Finance", "Entertainment", "Health", "Travel",
             "This is a real sentence with a period."]
    out = rag_chunks.strip_nav_lines("\n".join(lines), min_run=5)
    assert "real sentence" in out
    assert "Home" not in out


def test_strip_nav_lines_keeps_short_lists() -> None:
    text = "One\nTwo\nThree\nA full sentence follows here."
    out = rag_chunks.strip_nav_lines(text, min_run=5)
    assert "One" in out


def test_is_headline_list() -> None:
    junk = "NASA Sets Coverage For Crew Mission Control NASA Leaders Discuss Moon Base"
    assert rag_chunks.is_headline_list(junk)
    real = "Our solar system has eight planets, and five dwarf planets."
    assert not rag_chunks.is_headline_list(real)


# ---------------- gemini_client.embed_texts_batch ----------------

class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_embed_texts_batch_normalises_and_returns(monkeypatch) -> None:
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["body"] = json.loads(request.data.decode("utf-8"))
        return _FakeResponse({"embeddings": [{"values": [3.0, 4.0]}]})

    monkeypatch.setattr(gemini_client.urllib.request, "urlopen", fake_urlopen)
    vecs = gemini_client.embed_texts_batch(
        api_key="k", model="gemini-embedding-001", texts=["hello"],
        task_type="RETRIEVAL_DOCUMENT", output_dimensionality=768,
    )
    assert len(vecs) == 1
    assert abs(sum(v * v for v in vecs[0]) ** 0.5 - 1.0) < 1e-6
    req = seen["body"]["requests"][0]
    assert req["taskType"] == "RETRIEVAL_DOCUMENT"
    assert req["outputDimensionality"] == 768


def test_embed_texts_batch_requires_key() -> None:
    with pytest.raises(gemini_client.GeminiError):
        gemini_client.embed_texts_batch(api_key="", model="m", texts=["x"])


def test_l2_normalize_zero_vector_safe() -> None:
    assert gemini_client.l2_normalize([0.0, 0.0]) == [0.0, 0.0]


# ---------------- rag_search pipeline policy ----------------

def _pipeline(**kw):
    return rag_search.build_vector_search_pipeline(
        query_vector=[0.1] * 768, **kw)


def test_pipeline_excludes_lessons_by_default() -> None:
    pipe = _pipeline(k=5)
    flt = pipe[0]["$vectorSearch"]["filter"]
    assert {"kind": {"$ne": "lesson"}} in flt["$and"]


def test_pipeline_allows_explicit_lesson_kind() -> None:
    pipe = _pipeline(k=5, kind="lesson", include_lessons=True)
    flt = pipe[0]["$vectorSearch"]["filter"]
    assert flt["kind"] == "lesson"
    assert "$and" not in flt or not any(
        c.get("kind", {}).get("$ne") == "lesson" for c in flt.get("$and", []))


def test_pipeline_production_excludes_personal_only() -> None:
    pipe = _pipeline(k=5, app_mode="production")
    flt = pipe[0]["$vectorSearch"]["filter"]
    assert {"use_scope": {"$ne": "personal_only"}} in flt["$and"]


def test_pipeline_personal_mode_keeps_personal_scope() -> None:
    pipe = _pipeline(k=5, app_mode="personal")
    flt = pipe[0]["$vectorSearch"]["filter"]
    assert "$and" not in flt or not any(
        "use_scope" in c for c in flt.get("$and", []))


def test_pipeline_subject_year_kind_filters() -> None:
    pipe = _pipeline(k=5, subject="Pakistan Affairs", year=2023, kind="source")
    vs = pipe[0]["$vectorSearch"]
    assert vs["filter"]["subject"] == "Pakistan Affairs"
    assert vs["filter"]["year"] == 2023
    assert vs["filter"]["kind"] == "source"


def test_search_rag_post_filters_ocr_and_lessons() -> None:
    """OCR and lesson docs must be dropped even if the index returns them."""
    db = mongomock.MongoClient().db
    # emulate aggregate by injecting docs through a fake collection
    class FakeCol:
        def aggregate(self, pipeline):
            return [
                {"text": "ocr chunk", "kind": "source", "textKind": "ocr",
                 "use_scope": "production_ok", "score": 0.9},
                {"text": "lesson chunk", "kind": "lesson",
                 "textKind": "text", "use_scope": "production_ok",
                 "score": 0.8},
                {"text": "good chunk", "kind": "source", "textKind": "text",
                 "use_scope": "production_ok", "subject": "X",
                 "sourceId": "s1", "score": 0.7},
            ]
    class FakeDB:
        def __getitem__(self, name):
            return FakeCol()
    out = rag_search.search_rag(
        FakeDB(), query="q", query_vector=[0.0] * 768, k=5,
        app_mode="personal")
    assert [r["text"] for r in out] == ["good chunk"]


def test_search_rag_production_drops_personal_only() -> None:
    class FakeCol:
        def aggregate(self, pipeline):
            return [
                {"text": "personal", "kind": "source", "textKind": "text",
                 "use_scope": "personal_only", "score": 0.9},
                {"text": "prod", "kind": "source", "textKind": "text",
                 "use_scope": "production_ok", "score": 0.5},
            ]
    class FakeDB:
        def __getitem__(self, name):
            return FakeCol()
    out = rag_search.search_rag(
        FakeDB(), query="q", query_vector=[0.0] * 768, k=5,
        app_mode="production")
    assert [r["text"] for r in out] == ["prod"]


# ---------------- build_rag_chunks collect ----------------

def test_collect_chunks_kinds_and_dedupe() -> None:
    db = mongomock.MongoClient().db
    db.syllabus_topics.insert_many([
        {"_id": "t1", "kind": "topic", "subject": "Pakistan Affairs",
         "title": "Topic One", "text": "Some syllabus text about the ideology of Pakistan and its historical development.",
         "source": "FPSC", "sourceUrl": "http://x", "page": "1",
         "category": "compulsory"},
        {"_id": "t2", "kind": "topic", "subject": "MPT Urdu",
         "title": "Urdu", "text": "اردو زبان کا مطالعہ اور اس کے قواعد و ضوابط کی تفصیلی جانچ کا مختصر خلاصہ نصاب کے مطابق", "category": "mpt"},
    ])
    db.past_questions.insert_one({
        "_id": "q1", "text": "What is the capital city of Pakistan and in which province of the country is it located?",
        "options": [], "subject": "Pakistan Affairs", "year": "2023",
        "page": "1", "paperId": "p1", "paperTitle": "PA 2023",
    })
    docs, stats = build_rag_chunks.collect_chunks(db, app_mode="personal")
    kinds = {d["kind"] for d in docs}
    assert "syllabus" in kinds and "mpt" in kinds and "past_question" in kinds
    hashes = [d["chunkHash"] for d in docs]
    assert len(hashes) == len(set(hashes)), "duplicate chunkHash found"
    for d in docs:
        assert d["use_scope"] in ("production_ok", "personal_only")
        assert d["textKind"] in ("text", "ocr")


def test_collect_chunks_holds_urdu_ocr(monkeypatch, tmp_path) -> None:
    raw = tmp_path / "src-ocr"
    raw.mkdir()
    (raw / "urdu-ocr.txt").write_text("یہ اردو OCR متن ہے " * 30,
                                    encoding="utf-8")
    # point the library loader at a fake record is complex; instead test
    # the hold logic through _add directly
    docs, seen, stats = [], set(), {}
    build_rag_chunks._add(
        docs, seen, stats,
        kind="source", source_id="x", text="یہ اردو OCR متن ہے " * 30,
        text_kind="ocr", extra={"ocrReviewed": False})
    assert docs == []
    assert stats["source"]["heldOcrUrdu"] == 1
    assert stats["source"]["heldIds"] == ["x"]
    # reviewed sources pass through
    docs2, seen2, stats2 = [], set(), {}
    build_rag_chunks._add(
        docs2, seen2, stats2,
        kind="source", source_id="x", text="یہ اردو OCR متن ہے " * 30,
        text_kind="ocr", extra={"ocrReviewed": True})
    assert docs2 and docs2[0]["language"] == "ur"


# ---------------- embed_rag_chunks pending logic ----------------

def test_collect_pending_and_dry_run(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    col = db[build_rag_chunks.RAG_CHUNKS_COLLECTION]
    col.insert_many([
        {"_id": "c1", "kind": "source", "text": "a" * 300,
         "chunkHash": "h1", "use_scope": "production_ok"},
        {"_id": "c2", "kind": "source", "text": "b" * 300,
         "chunkHash": "h2", "use_scope": "production_ok",
         "embedding": [0.0] * 768, "embedHash": "h2"},
        {"_id": "c3", "kind": "source", "text": "c" * 300,
         "chunkHash": "h3", "use_scope": "personal_only"},
        {"_id": "c4", "kind": "source", "text": "d" * 300,
         "chunkHash": "h4", "use_scope": "production_ok",
         "embedding": [0.0] * 768, "embedHash": "OLD"},
    ])
    pending, stats = embed_rag_chunks.collect_pending(db, "personal")
    ids = {d["_id"] for d in pending}
    assert ids == {"c1", "c3", "c4"}  # c2 fresh, c4 stale hash
    assert stats["pending"] == 3 and stats["embedded"] == 2

    pending_prod, stats_prod = embed_rag_chunks.collect_pending(db, "production")
    ids_prod = {d["_id"] for d in pending_prod}
    assert "c3" not in ids_prod


def test_embed_run_dry_run_reports(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    db[build_rag_chunks.RAG_CHUNKS_COLLECTION].insert_one(
        {"_id": "c1", "kind": "source", "text": "x" * 300,
         "chunkHash": "h1", "use_scope": "production_ok"})
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    class Args:
        apply = False
    result = embed_rag_chunks.run(Args())
    assert result["dryRun"] is True
    assert result["pending"] == 1
    assert result["callsNeeded"] == 1
    assert result["dims"] == 768


def test_embed_run_apply_with_fake_client(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    col = db[build_rag_chunks.RAG_CHUNKS_COLLECTION]
    col.insert_many([
        {"_id": f"c{i}", "kind": "source", "text": "x" * 300,
         "chunkHash": f"h{i}", "use_scope": "production_ok"}
        for i in range(3)
    ])
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(embed_rag_chunks.time, "sleep", lambda *_: None)

    def fake_embed(*, api_key, model, texts, task_type, output_dimensionality):
        return [[0.5] * output_dimensionality for _ in texts]

    monkeypatch.setattr(gemini_client, "embed_texts_batch", fake_embed)

    class Args:
        apply = True
    result = embed_rag_chunks.run(Args())
    assert result["embeddedNow"] == 3
    assert result["callsUsedToday"] == 1
    doc = col.find_one({"_id": "c0"})
    assert doc["embedding"] and doc["embedHash"] == "h0"
    # re-run embeds nothing new
    result2 = embed_rag_chunks.run(Args())
    assert result2["embeddedNow"] == 0
    assert result2["pending"] == 0


def test_embed_run_size_guard(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    def huge_stats():
        return {"dataSize": 249_000_000, "storageSize": 2_000_000}
    monkeypatch.setattr(embed_rag_chunks, "_db_size_mb",
                        lambda _db: (249e6 + 2e6) / 1e6)
    db[build_rag_chunks.RAG_CHUNKS_COLLECTION].insert_one(
        {"_id": "c1", "kind": "source", "text": "x" * 300,
         "chunkHash": "h1", "use_scope": "production_ok"})

    class Args:
        apply = False
    result = embed_rag_chunks.run(Args())
    # 251MB current + pending vectors > 250MB -> guard
    assert result.get("stoppedBySizeGuard") is True


# ---------------- purge_personal_only rag_chunks ----------------

def test_purge_lists_and_deletes_rag_chunks(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    col = db["rag_chunks"]
    col.insert_many([
        {"_id": "r1", "kind": "source", "use_scope": "personal_only",
         "embedding": [0.1] * 8},
        {"_id": "r2", "kind": "lesson", "sourceScope": "personal_only",
         "use_scope": "production_ok"},
        {"_id": "r3", "kind": "source", "use_scope": "production_ok"},
    ])
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(purge_personal_only.lib, "load_existing",
                        lambda *a, **k: {})

    class Args:
        apply = True
        list_ = False
    result = purge_personal_only.run(Args())
    assert result["ragChunkCount"] == 2
    assert result["removed"]["ragChunks"] == 2
    remaining = {d["_id"] for d in col.find({})}
    assert remaining == {"r3"}


def test_purge_dry_run_keeps_chunks(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    db["rag_chunks"].insert_one(
        {"_id": "r1", "kind": "source", "use_scope": "personal_only"})
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(purge_personal_only.lib, "load_existing",
                        lambda *a, **k: {})

    class Args:
        apply = False
    result = purge_personal_only.run(Args())
    assert result["ragChunkCount"] == 1
    assert result["removed"]["ragChunks"] == 0
    assert db["rag_chunks"].count_documents({}) == 1


def test_source_docs_skip_incomplete_text(tmp_path, monkeypatch):
    """Landing-page stub sources must not produce RAG chunks."""
    import scripts.build_rag_chunks as brc
    import scripts.draft_study_lessons as lessons
    import scripts.build_source_library as lib

    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "full.txt").write_text(
        "Real source content about flood management in Pakistan. " * 30,
        encoding="utf-8")
    (raw / "stub.txt").write_text(
        "Skip navigation menu home about contact links " * 30,
        encoding="utf-8")
    recs = [
        {"id": "full-src", "subject": "Pakistan Affairs",
         "savedAs": "full.txt", "title": "Full", "url": "u",
         "useScope": "production_ok"},
        {"id": "stub-src", "subject": "Pakistan Affairs",
         "savedAs": "stub.txt", "title": "Stub", "url": "u",
         "useScope": "production_ok", "incompleteText": True},
    ]
    monkeypatch.setattr(lib, "RAW_DIR", raw)
    monkeypatch.setattr(lessons, "load_library", lambda app_mode="personal": recs)
    docs, _stats = brc._source_docs("personal")
    source_ids = {d.get("sourceId") for d in docs}
    assert "full-src" in source_ids
    assert "stub-src" not in source_ids


# ---------------- embed priority / blocked / filters ----------------

def test_collect_pending_skips_blocked_scope_and_sources() -> None:
    db = mongomock.MongoClient().db
    col = db[build_rag_chunks.RAG_CHUNKS_COLLECTION]
    col.insert_many([
        {"_id": "ok", "kind": "source", "text": "x" * 300,
         "chunkHash": "h1", "use_scope": "production_ok"},
        {"_id": "blocked-scope", "kind": "source", "text": "x" * 300,
         "chunkHash": "h2", "use_scope": "blocked"},
        {"_id": "blocked-src", "kind": "source", "text": "x" * 300,
         "chunkHash": "h3", "use_scope": "production_ok",
         "sourceId": "is-bible-kjv"},
    ])
    pending, stats = embed_rag_chunks.collect_pending(db, "personal")
    ids = {d["_id"] for d in pending}
    assert ids == {"ok"}
    assert stats["skippedBlocked"] == 2


def test_embed_priority_order_and_filters(monkeypatch) -> None:
    db = mongomock.MongoClient().db
    col = db[build_rag_chunks.RAG_CHUNKS_COLLECTION]
    col.insert_many([
        {"_id": "pq", "kind": "past_question", "text": "x" * 300,
         "chunkHash": "h1", "use_scope": "production_ok",
         "subject": "Pakistan Affairs"},
        {"_id": "prio-src", "kind": "source", "text": "x" * 300,
         "chunkHash": "h2", "use_scope": "production_ok",
         "subject": "Pakistan Affairs"},
        {"_id": "other-src", "kind": "source", "text": "x" * 300,
         "chunkHash": "h3", "use_scope": "production_ok",
         "subject": "Sociology"},
        {"_id": "syl", "kind": "syllabus", "text": "x" * 300,
         "chunkHash": "h4", "use_scope": "production_ok",
         "subject": "Pakistan Affairs"},
    ])
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    class Args:
        apply = False
        kind = None
        subject = None
    result = embed_rag_chunks.run(Args())
    # dry-run does not expose order; test _priority directly instead
    docs = list(col.find({}, {"embedding": 0}))
    docs.sort(key=embed_rag_chunks._priority)
    assert [d["_id"] for d in docs] == ["pq", "prio-src", "other-src", "syl"]
    assert result["priorityTiers"] == {"0": 1, "1": 1, "2": 1, "3": 1}

    class ArgsK:
        apply = False
        kind = ["past_question"]
        subject = None
    result_k = embed_rag_chunks.run(ArgsK())
    assert result_k["filteredPending"] == 1
    assert result_k["pendingByKind"] == {"past_question": 1, "source": 2, "syllabus": 1}

    class ArgsS:
        apply = False
        kind = None
        subject = ["Sociology"]
    result_s = embed_rag_chunks.run(ArgsS())
    assert result_s["filteredPending"] == 1
