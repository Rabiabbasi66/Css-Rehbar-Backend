"""PDF text extraction for official FPSC past papers.

Extraction order:
1. ``pdftotext -layout`` when available (best layout preservation).
2. ``pypdf`` page-by-page fallback.
3. OCR (``pdftoppm`` + ``tesseract``) ONLY when the PDF has no usable text layer.

OCR output is marked with ``usedOcr=True`` and written with an ``.ocr.txt`` suffix.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader

MIN_TEXT_LAYER_CHARS = 40
OCR_RENDER_DPI = 200


class ExtractionError(RuntimeError):
    pass


class OcrUnavailableError(ExtractionError):
    pass


@dataclass
class ExtractedDocument:
    pages: list[str]
    method: str
    used_ocr: bool = False
    ocr_required: bool = False
    ocr_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(_compact_text(page)) for page in self.pages)

    @property
    def page_count(self) -> int:
        return len(self.pages)


def _compact_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _split_pages(raw: str) -> list[str]:
    pages = [page.replace("\r\n", "\n").replace("\r", "\n") for page in raw.split("\f")]
    while pages and not pages[-1].strip():
        pages.pop()
    return pages


def extract_with_pdftotext(pdf_path: Path) -> list[str]:
    executable = shutil.which("pdftotext")
    if not executable:
        raise FileNotFoundError("pdftotext not available")
    try:
        result = subprocess.run(
            [executable, "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
            check=True,
            capture_output=True,
            timeout=90,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise ExtractionError(f"pdftotext failed: {type(exc).__name__}") from exc
    text = result.stdout.decode("utf-8", errors="replace")
    pages = _split_pages(text)
    if not pages:
        raise ExtractionError("pdftotext returned no pages")
    return pages


def extract_with_pypdf(pdf_path: Path) -> list[str]:
    try:
        reader = PdfReader(str(pdf_path))
        pages = []
        for page in reader.pages:
            extracted = page.extract_text() or ""
            pages.append(
                extracted.replace("\r\n", "\n").replace("\r", "\n").replace("\ufffd", "'")
            )
    except Exception as exc:  # pragma: no cover - defensive around malformed PDFs
        raise ExtractionError(f"pypdf failed: {type(exc).__name__}") from exc
    if not pages:
        raise ExtractionError("pypdf returned no pages")
    return pages


def _ocr_tools_available() -> tuple[str | None, str | None]:
    return shutil.which("pdftoppm"), shutil.which("tesseract")


def ocr_pdf_pages(pdf_path: Path) -> tuple[list[str], list[int]]:
    pdftoppm, tesseract = _ocr_tools_available()
    if not pdftoppm or not tesseract:
        raise OcrUnavailableError(
            "OCR tools are not installed (need pdftoppm and tesseract)."
        )
    with tempfile.TemporaryDirectory(prefix="css-rehbar-ocr-") as temp_dir:
        prefix = str(Path(temp_dir) / "page")
        try:
            subprocess.run(
                [
                    pdftoppm,
                    "-r",
                    str(OCR_RENDER_DPI),
                    "-png",
                    str(pdf_path),
                    prefix,
                ],
                check=True,
                capture_output=True,
                timeout=180,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise ExtractionError(f"PDF rendering for OCR failed: {type(exc).__name__}") from exc

        images = sorted(Path(temp_dir).glob("page-*.png"))
        if not images:
            raise ExtractionError("OCR renderer produced no page images")
        pages: list[str] = []
        ocr_pages: list[int] = []
        for page_number, image_path in enumerate(images, start=1):
            try:
                result = subprocess.run(
                    [tesseract, str(image_path), "stdout", "-l", "eng", "--psm", "6"],
                    check=True,
                    capture_output=True,
                    timeout=120,
                )
            except (subprocess.SubprocessError, OSError) as exc:
                raise ExtractionError(
                    f"OCR failed on page {page_number}: {type(exc).__name__}"
                ) from exc
            text = result.stdout.decode("utf-8", errors="replace")
            pages.append(text.replace("\r\n", "\n").replace("\r", "\n"))
            ocr_pages.append(page_number)
        return pages, ocr_pages


def extract_pdf_document(pdf_path: Path, *, allow_ocr: bool = True) -> ExtractedDocument:
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise ExtractionError("PDF file does not exist.")
    if not pdf_path.read_bytes()[:4].startswith(b"%PDF"):
        raise ExtractionError("File is not a PDF.")

    warnings: list[str] = []
    pages: list[str] = []
    method = ""
    try:
        pages = extract_with_pdftotext(pdf_path)
        method = "pdftotext-layout"
    except (FileNotFoundError, ExtractionError) as pdftotext_error:
        try:
            pages = extract_with_pypdf(pdf_path)
            method = "pypdf"
            warnings.append(f"pdftotext fallback to pypdf: {pdftotext_error}")
        except ExtractionError as pypdf_error:
            raise ExtractionError(
                f"PDF extraction failed ({pdftotext_error}; {pypdf_error})"
            ) from pypdf_error

    if sum(len(_compact_text(page)) for page in pages) >= MIN_TEXT_LAYER_CHARS:
        return ExtractedDocument(
            pages=pages,
            method=method,
            used_ocr=False,
            ocr_required=False,
            warnings=warnings,
        )

    if not allow_ocr:
        return ExtractedDocument(
            pages=pages,
            method=method,
            used_ocr=False,
            ocr_required=True,
            warnings=warnings + ["No usable text layer; OCR disabled."],
        )

    try:
        ocr_pages, page_numbers = ocr_pdf_pages(pdf_path)
    except OcrUnavailableError as exc:
        return ExtractedDocument(
            pages=pages,
            method="ocr-unavailable",
            used_ocr=False,
            ocr_required=True,
            warnings=warnings + [str(exc)],
        )
    return ExtractedDocument(
        pages=ocr_pages,
        method="ocr-tesseract",
        used_ocr=True,
        ocr_required=True,
        ocr_pages=page_numbers,
        warnings=warnings,
    )


def render_text_file(pages: list[str]) -> str:
    chunks = []
    for page_number, page_text in enumerate(pages, start=1):
        chunks.append(f"===== PAGE {page_number} =====\n{page_text.strip()}\n")
    return "\n".join(chunks).strip() + "\n"
