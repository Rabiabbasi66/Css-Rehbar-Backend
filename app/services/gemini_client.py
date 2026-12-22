"""Minimal Gemini REST client for Phase 3 topic tagging.

Uses only the Python standard library (``urllib``) so no extra dependency
is required. The API key comes from settings (``GEMINI_API_KEY`` in the
ignored ``backend/.env``) and is never logged or returned.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(RuntimeError):
    pass


def _build_prompt(subject_title: str, topics: list[dict], question_text: str, options: list[str]) -> str:
    topic_lines = "\n".join(f"- {t['slug']}: {t['title']}" for t in topics)
    option_text = ""
    if options:
        option_text = "\nOptions:\n" + "\n".join(f"  {opt}" for opt in options)
    return (
        "You are tagging one CSS exam question with the single best syllabus topic.\n"
        f"Subject: {subject_title}\n"
        "Allowed topics (slug — title):\n"
        f"{topic_lines}\n\n"
        f"Question:\n{(question_text or '')[:3000]}{option_text}\n\n"
        'Reply with JSON only: {"topic_slug": "<slug>"} or '
        '{"topic_slug": null} if none fits.'
    )


def tag_question_topic(
    *,
    api_key: str,
    model: str,
    subject_title: str,
    topics: list[dict],
    question_text: str,
    options: list[str] | None = None,
    timeout: int = 60,
) -> str | None:
    """Return the chosen topic slug, or None when the model finds no fit.

    Raises :class:`GeminiError` on transport or API failures so callers can
    distinguish a failed call from a legitimate "no topic" answer.
    """
    if not api_key:
        raise GeminiError("Gemini API key is not configured.")
    if not topics:
        return None
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": _build_prompt(
                            subject_title, topics, question_text, options or []
                        )
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
        },
    }
    url = ENDPOINT.format(model=model) + "?key=" + urllib.parse.quote(api_key)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise GeminiError(f"Gemini HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GeminiError(f"Gemini request failed: {type(exc).__name__}") from exc
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini returned invalid JSON envelope.") from exc

    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GeminiError("Gemini response had no text content.") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini reply was not valid JSON.") from exc
    slug = parsed.get("topic_slug") if isinstance(parsed, dict) else None
    if slug is None:
        return None
    slug = str(slug).strip()
    valid = {t["slug"] for t in topics}
    return slug if slug in valid else None


def _build_batch_prompt(
    subject_title: str, topics: list[dict], items: list[dict]
) -> str:
    topic_lines = "\n".join(
        f'- id "{t["id"]}": {t.get("paper", "")} — {t["title"]}' for t in topics
    )
    question_blocks = []
    for item in items:
        options = item.get("options") or []
        option_text = ""
        if options:
            option_text = "\nOptions: " + " | ".join(str(o) for o in options)
        question_blocks.append(
            f'[{item["id"]}]\n{(item.get("text") or "")[:1500]}{option_text}'
        )
    return (
        "You are tagging CSS exam questions with syllabus topics.\n"
        f"Subject: {subject_title}\n"
        "Allowed topics:\n"
        f"{topic_lines}\n\n"
        "Questions:\n" + "\n\n".join(question_blocks) + "\n\n"
        "Reply with a JSON array only. One object per question, same order:\n"
        '[{"id": "<question id>", "topic_id": "<topic id or null>"}]\n'
        "Use null when no topic fits. Never invent topic ids."
    )


def tag_questions_batch(
    *,
    api_key: str,
    model: str,
    subject_title: str,
    topics: list[dict],
    items: list[dict],
    timeout: int = 90,
) -> dict[str, str | None]:
    """Tag up to ~20 questions in ONE Gemini call.

    ``items`` are ``{"id", "text", "options"}`` dicts; ``topics`` are
    ``{"id", "title", "paper"}`` dicts. Returns ``{item_id: topic_id | None}``
    covering every requested id — ids the model skipped map to ``None``.

    Strict validation: a ``topic_id`` outside the subject's allowed list is
    treated as ``None`` (untagged). Raises :class:`GeminiError` on transport
    or API failures.
    """
    if not api_key:
        raise GeminiError("Gemini API key is not configured.")
    if not topics or not items:
        return {item["id"]: None for item in items}
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": _build_batch_prompt(
                            subject_title, topics, items
                        )
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
        },
    }
    url = ENDPOINT.format(model=model) + "?key=" + urllib.parse.quote(api_key)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise GeminiError(f"Gemini HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GeminiError(f"Gemini request failed: {type(exc).__name__}") from exc
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini returned invalid JSON envelope.") from exc

    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GeminiError("Gemini response had no text content.") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini reply was not valid JSON.") from exc
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        raise GeminiError("Gemini reply was not a JSON array.")

    allowed_ids = {item["id"] for item in items}
    allowed_topics = {t["id"] for t in topics}
    result: dict[str, str | None] = {item_id: None for item_id in allowed_ids}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "")
        topic_id = entry.get("topic_id")
        if item_id not in allowed_ids:
            continue
        if topic_id is None:
            result[item_id] = None
            continue
        topic_id = str(topic_id).strip()
        # Strict validation: anything outside the subject's topic list is
        # treated as "untagged" rather than guessed.
        result[item_id] = topic_id if topic_id in allowed_topics else None
    return result


def draft_lesson(
    *,
    api_key: str,
    model: str,
    subject_title: str,
    topic_title: str,
    topic_text: str,
    sources: list[dict],
    timeout: int = 120,
) -> dict:
    """Draft one study lesson from allowed source excerpts.

    ``sources`` are ``{"id", "title", "publisher", "url", "text"}`` dicts.
    Returns ``{"title", "body", "keyPoints", "citations"}`` where each
    citation is ``{"source_id", "title", "url"}``. Raises
    :class:`GeminiError` on transport/API/parse failures.
    """
    if not api_key:
        raise GeminiError("Gemini API key is not configured.")
    source_blocks = []
    for src in sources:
        source_blocks.append(
            f'=== SOURCE id="{src["id"]}" — {src.get("title", "")} '
            f'({src.get("publisher", "")}) {src.get("url", "")} ===\n'
            f'{(src.get("text") or "")[:6000]}'
        )
    prompt = (
        "Write a short study lesson for a CSS exam candidate.\n"
        f"Subject: {subject_title}\n"
        f"Syllabus topic: {topic_title}\n"
        f"Syllabus text: {(topic_text or '')[:1200]}\n\n"
        "Allowed sources (use ONLY these; if they do not cover the topic, "
        "say so in the body and cite nothing):\n"
        + "\n\n".join(source_blocks)
        + "\n\nRules:\n"
        "- Write in your own words; never copy long passages.\n"
        "- Exact quotes are allowed ONLY for laws/legal text; keep them short.\n"
        "- Every factual claim must come from the sources above.\n"
        "- NEVER use material from another subject or paper, even if it "
        "appears inside a source document (e.g. a syllabus that lists "
        "many subjects).\n"
        "- Cite sources inline like [source_id].\n"
        "- If sources are insufficient, set \"insufficient\": true and "
        "explain what is missing.\n"
        "- Structure the lesson as JSON \"sections\" with EXACTLY these "
        "keys: introduction, background, keyPoints, causesOrDevelopments, "
        "impact, examAngle. Any section the sources do not support must "
        "be the exact text \"not covered in our sources\" — never fill "
        "it from your own knowledge.\n"
        'Reply with JSON only: {"title": "...", "body": "...", '
        '"keyPoints": ["..."], "sections": {"introduction": "...", '
        '"background": "...", "keyPoints": "...", '
        '"causesOrDevelopments": "...", "impact": "...", '
        '"examAngle": "..."}, "citations": [{"source_id": "...", '
        '"title": "...", "url": "..."}], "insufficient": false}'
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    url = ENDPOINT.format(model=model) + "?key=" + urllib.parse.quote(api_key)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise GeminiError(f"Gemini HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GeminiError(f"Gemini request failed: {type(exc).__name__}") from exc
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini returned invalid JSON envelope.") from exc

    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GeminiError("Gemini response had no text content.") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini reply was not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise GeminiError("Gemini reply was not a JSON object.")
    return parsed


EMBED_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
)


def l2_normalize(vector: list[float]) -> list[float]:
    """L2-normalise an embedding vector (required for truncated
    Matryoshka dimensions so cosine similarity stays correct)."""
    norm = sum(float(v) * float(v) for v in vector) ** 0.5
    if norm <= 0:
        return vector
    return [float(v) / norm for v in vector]


def embed_texts_batch(
    *,
    api_key: str,
    model: str,
    texts: list[str],
    task_type: str = "RETRIEVAL_DOCUMENT",
    output_dimensionality: int = 768,
    timeout: int = 120,
) -> list[list[float]]:
    """Embed a batch of texts via ``batchEmbedContents``.

    ``task_type`` is ``RETRIEVAL_DOCUMENT`` for chunks being indexed and
    ``RETRIEVAL_QUERY`` for search queries, per the Gemini embedding
    docs. Returned vectors are L2-normalised. Raises
    :class:`GeminiError` on transport/API failures.
    """
    if not api_key:
        raise GeminiError("Gemini API key is not configured.")
    if not texts:
        return []
    payload = {
        "requests": [
            {
                "model": f"models/{model}",
                "content": {"parts": [{"text": t[:8000]}]},
                "taskType": task_type,
                "outputDimensionality": output_dimensionality,
            }
            for t in texts
        ]
    }
    url = EMBED_ENDPOINT.format(model=model) + "?key=" + urllib.parse.quote(api_key)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise GeminiError(f"Gemini embed HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GeminiError(f"Gemini embed request failed: {type(exc).__name__}") from exc
    except json.JSONDecodeError as exc:
        raise GeminiError("Gemini embed returned invalid JSON envelope.") from exc

    try:
        embeddings = body["embeddings"]
        vectors = [list(e["values"]) for e in embeddings]
    except (KeyError, IndexError, TypeError) as exc:
        raise GeminiError("Gemini embed response had no embedding values.") from exc
    if len(vectors) != len(texts):
        raise GeminiError(
            f"Gemini embed returned {len(vectors)} vectors for {len(texts)} texts."
        )
    return [l2_normalize(v) for v in vectors]
