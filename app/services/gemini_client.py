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
