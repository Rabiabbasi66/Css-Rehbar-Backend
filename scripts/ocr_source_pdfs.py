"""OCR scanned PDFs in the source library (local Tesseract + PyMuPDF).

For every ``library.jsonl`` record whose PDF produced no usable text
layer, render pages with PyMuPDF and OCR them with Tesseract (``eng``).
Writes ``raw/<id>.ocr.txt`` and updates the record's ``savedAs`` and
``textSource: "ocr"``. Local only — no network access.

Prereqs: ``pip install pymupdf`` and Tesseract OCR installed
(``winget install UB-Mannheim.TesseractOCR``); override the binary with
``--tesseract``.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/ocr_source_pdfs.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/ocr_source_pdfs.py
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts import build_source_library as lib  # noqa: E402

MIN_TEXT_BYTES = 200
MAX_PAGES = 80
DPI = 200


def _tesseract_cmd(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    found = shutil.which("tesseract")
    if found:
        return [found]
    default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if default.is_file():
        return [str(default)]
    raise SystemExit(
        "tesseract not found — install with: "
        "winget install UB-Mannheim.TesseractOCR"
    )


def _needs_ocr(record: dict) -> bool:
    if not record.get("pdfAs"):
        return False
    saved = record.get("savedAs") or ""
    path = lib.RAW_DIR / saved if saved else None
    if path is None or not path.is_file():
        return True
    return path.stat().st_size < MIN_TEXT_BYTES


def _ocr_pdf(pdf_path: Path, out_txt: Path, tesseract: list[str], dpi: int) -> str:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    pages_text = []
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        for i, page in enumerate(doc):
            if i >= MAX_PAGES:
                pages_text.append(f"\n[... {len(doc) - MAX_PAGES} more pages not OCR'd ...]")
                break
            pix = page.get_pixmap(dpi=dpi)
            img = tmpdir / f"page_{i:03d}.png"
            pix.save(str(img))
            txt_file = tmpdir / f"page_{i:03d}"
            subprocess.run(
                tesseract + [str(img), str(txt_file), "-l", "eng", "--psm", "6"],
                check=True, capture_output=True, timeout=300,
            )
            ocr_txt = Path(str(txt_file) + ".txt")
            pages_text.append(ocr_txt.read_text(encoding="utf-8", errors="replace"))
    text = "\n\n".join(pages_text).strip()
    out_txt.write_text(text[: lib.MAX_TEXT_BYTES], encoding="utf-8")
    return text


def run(args) -> dict:
    tesseract = _tesseract_cmd(args.tesseract)
    records = lib.load_existing()
    todo = [r for r in records.values() if _needs_ocr(r)]
    summary = {"candidates": len(todo), "dryRun": bool(args.dry_run), "ocrd": 0, "failed": []}
    for rec in todo:
        pdf_path = lib.RAW_DIR / rec["pdfAs"]
        if not pdf_path.is_file():
            summary["failed"].append({"id": rec["id"], "error": "pdf missing"})
            continue
        if args.dry_run:
            continue
        out_txt = lib.RAW_DIR / f"{rec['id']}.ocr.txt"
        try:
            text = _ocr_pdf(pdf_path, out_txt, tesseract, args.dpi)
        except Exception as exc:
            summary["failed"].append({"id": rec["id"], "error": str(exc)[:200]})
            continue
        rec["savedAs"] = out_txt.name
        rec["textSource"] = "ocr"
        rec["ocrChars"] = len(text)
        summary["ocrd"] += 1
        print(f"ocrd {rec['id']}: {len(text)} chars", flush=True)
    if not args.dry_run:
        lib.save_library(records)
    summary["librarySize"] = len(records)
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--tesseract", default=None, help="path to tesseract.exe")
    p.add_argument("--dpi", type=int, default=DPI)
    args = p.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
