"""Deterministic question splitter for FPSC CSS past-paper text.

The parser only extracts what is present in the official paper: question number,
prompt/options, explicit marks, section, type, year and starting page. It never
invents answers or correct options.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.past_paper_extraction import _compact_text

PAGE_FOOTER_RE = re.compile(r"^\s*Page\s+\d+\s+of\s+\d+\s*$", re.I)
SEPARATOR_RE = re.compile(r"^\s*[\*\-_=]{4,}\s*$")
HEADER_NOISE_RE = re.compile(
    r"^\s*(FEDERAL PUBLIC SERVICE|COMPETITIVE EXAMINATION\s*[-–]?\s*\d{4}|"
    r"FOR RECRUITMENT TO POSTS|TO POSTS IN BS-?17|POSTS IN BS-?17|"
    r"UNDER THE FEDERAL GOVERNMENT|Roll\s*Number|TIME ALLOWED\b|"
    r"MAXIMUM MARKS\b)\b",
    re.I,
)
PART_HEADING_RE = re.compile(
    r"^\s*(PART\s*[-–]?\s*(I|II|III|IV))\b(.*)$", re.I
)
SECTION_HEADING_RE = re.compile(
    r"^\s*\(?\s*SECTION\s*[-–]?\s*([A-Z])\s*\)?\s*(.*)$", re.I
)
Q_NUMBER_RE = re.compile(r"^\s*Q\.?\s*(?:No\.?\s*)?(\d+)\s*(?:[\.\)]\s*|\s+)(.*)$", re.I)
EMBEDDED_Q_RE = re.compile(r"Q\.?\s*No\.?\s*(\d{1,2})\s*\.", re.I)
TOP_NUMBER_RE = re.compile(r"^\s*(\d{1,2})(?:\s*[\.\)]|\s)\s*(.+)$")
OPTION_MARKER_RE = re.compile(r"\(([A-D])\)")
MCQ_MARKS_RE = re.compile(r"\(\s*(\d{1,3})\s*[x×X]\s*(\d{1,3})\s*=\s*(\d{1,3})\s*\)")
MARK_TOKEN_RE = re.compile(r"\(\s*(\d{1,3})\s*(?:marks?)?\s*\)\s*$", re.I | re.M)


@dataclass
class ParsedQuestion:
    number: int
    question_type: str
    text: str
    section: str
    page: int
    marks: int | None = None
    options: list[str] = field(default_factory=list)
    subparts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        payload = {
            "number": self.number,
            "questionType": self.question_type,
            "text": self.text,
            "section": self.section,
            "page": self.page,
            "marks": self.marks,
            "options": list(self.options),
        }
        if self.subparts:
            payload["subparts"] = list(self.subparts)
        return payload


@dataclass
class ParsedPaper:
    questions: list[ParsedQuestion]
    warnings: list[str] = field(default_factory=list)
    mcq_marks: int | None = None
    paper_marks: int | None = None


BIDI_CONTROL_RE = re.compile(r"[؜‎‏‪-‮⁦-⁩﻿]")


def _normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _strip_bidi_controls(value: str) -> str:
    return BIDI_CONTROL_RE.sub("", value or "")


def _clean_lines(pages: list[str]) -> list[list[tuple[int, str]]]:
    cleaned_pages: list[list[tuple[int, str]]] = []
    for page_number, page_text in enumerate(pages, start=1):
        page_lines: list[tuple[int, str]] = []
        for raw_line in (page_text or "").split("\n"):
            line = _strip_bidi_controls(raw_line).rstrip()
            stripped = line.strip()
            if not stripped:
                page_lines.append((page_number, ""))
                continue
            if PAGE_FOOTER_RE.match(stripped) or SEPARATOR_RE.match(stripped):
                continue
            if HEADER_NOISE_RE.match(stripped):
                continue
            page_lines.append((page_number, line))
        cleaned_pages.append(page_lines)
    return cleaned_pages


def _extract_options(block: str) -> tuple[str, list[str]]:
    markers = list(OPTION_MARKER_RE.finditer(block))
    if not markers:
        return _normalize_space(block), []

    labels = [match.group(1) for match in markers]
    # Find the first A followed by B, C, D in order.
    option_markers = None
    for index, label in enumerate(labels):
        if label != "A":
            continue
        seen = []
        selected = []
        for later_index in range(index, len(labels)):
            later_label = labels[later_index]
            expected = "ABCD"[len(seen)]
            if later_label == expected:
                seen.append(later_label)
                selected.append(markers[later_index])
                if len(seen) == 4:
                    break
        if len(seen) == 4:
            option_markers = selected
            break

    if option_markers is None:
        return _normalize_space(block), []
    prompt = _normalize_space(block[: option_markers[0].start()])
    options: list[str] = []
    for index in range(4):
        start = option_markers[index].end()
        end = option_markers[index + 1].start() if index < 3 else len(block)
        option_text = _normalize_space(block[start:end])
        if not option_text:
            return prompt, []
        options.append(option_text)
    return prompt, options


def _parse_mark_tokens(block: str) -> int | None:
    tokens = []
    for match in MARK_TOKEN_RE.finditer(block):
        value = int(match.group(1))
        if 1 <= value <= 100:
            tokens.append(value)
    if not tokens:
        return None
    if len(tokens) == 1:
        return tokens[0]
    if len(tokens) >= 3:
        for value in reversed(tokens):
            others = list(tokens)
            others.remove(value)
            if value == sum(others) and value > max(others or [0]):
                return value
    # Subpart-only marks such as (10) + (10) with no printed total.
    if len(tokens) >= 2 and max(tokens) <= 20 and sum(tokens) <= 100:
        return sum(tokens)
    return max(tokens)


def _extract_subparts(block: str) -> list[str]:
    matches = list(re.finditer(r"\(([a-h])\)", block))
    if not matches:
        return []
    parts = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(block)
        text = _normalize_space(block[start:end])
        if text:
            parts.append(text)
    return parts


def _strip_boilerplate_line(line: str, subject_options: tuple[str, ...]) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if PAGE_FOOTER_RE.match(stripped) or SEPARATOR_RE.match(stripped):
        return True
    if HEADER_NOISE_RE.match(stripped):
        return True
    upper = re.sub(r"\s+", " ", stripped.upper())
    for subject in subject_options:
        if subject and upper == re.sub(r"\s+", " ", subject.upper()):
            return True
    if upper.startswith("Q.1.") or upper.startswith("Q. 1."):
        if "SELECT THE BEST OPTION" in upper or "OMR ANSWER SHEET" in upper:
            return True
    return False


def _detect_paper_marks(pages: list[str]) -> int | None:
    joined = "\n".join(pages)
    values: list[int] = []
    for match in re.finditer(r"MAXIMUM MARKS\s*(?:=|:)\s*(\d{1,3})", joined, re.I):
        value = int(match.group(1))
        if 1 <= value <= 1000 and value not in values:
            values.append(value)
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    if len(values) >= 2 and sum(values) <= 1000:
        return sum(values)
    return max(values)


def _detect_mcq_marks(pages: list[str]) -> int | None:
    joined = "\n".join(pages)
    match = MCQ_MARKS_RE.search(joined)
    if match:
        per_question = int(match.group(2))
        if 1 <= per_question <= 10:
            return per_question
    return None


def parse_paper(
    *,
    subject: str,
    year: int,
    pages: list[str],
    canonical_subject: str | None = None,
    filename_stem: str | None = None,
) -> ParsedPaper:
    cleaned_pages = _clean_lines(pages)
    warnings: list[str] = []
    paper_marks = _detect_paper_marks(pages)
    mcq_marks = _detect_mcq_marks(pages)
    subject_keys = tuple(
        key for key in {subject, canonical_subject or "", (filename_stem or "").replace("-", " ")} if key
    )
    is_essay_paper = (canonical_subject or subject).strip().lower() == "english essay"

    questions: list[ParsedQuestion] = []
    seen_mcq_numbers: set[int] = set()
    seen_desc_numbers: set[int] = set()
    essay_seen: set[int] = set()

    mod = "front"
    section_label = ""
    current_mcq_number: int | None = None
    current_mcq_lines: list[tuple[int, str]] = []
    current_desc_number: int | None = None
    current_desc_lines: list[tuple[int, str]] = []
    current_essay_number: int | None = None
    current_essay_lines: list[tuple[int, str]] = []

    def flush_mcq() -> None:
        nonlocal current_mcq_number, current_mcq_lines
        if current_mcq_number is None:
            return
        raw = "\n".join(line for _, line in current_mcq_lines)
        prompt, options = _extract_options(raw)
        if len(_compact_text(prompt)) < 3 and not options:
            current_mcq_number, current_mcq_lines = None, []
            return
        if len(_compact_text(prompt)) < 2:
            prompt = _normalize_space(raw)
        questions.append(
            ParsedQuestion(
                number=current_mcq_number,
                question_type="mcq",
                text=prompt,
                section=section_label or "Part-I (MCQs)",
                page=current_mcq_lines[0][0] if current_mcq_lines else 1,
                marks=mcq_marks,
                options=options,
            )
        )
        current_mcq_number, current_mcq_lines = None, []

    def flush_desc() -> None:
        nonlocal current_desc_number, current_desc_lines
        if current_desc_number is None:
            return
        raw = "\n".join(line for _, line in current_desc_lines)
        text = _normalize_space(raw)
        # Drop leading Q label remnants if any; keep full body.
        if len(_compact_text(text)) >= 8:
            questions.append(
                ParsedQuestion(
                    number=current_desc_number,
                    question_type="descriptive",
                    text=text,
                    section=section_label or "Part-II (Descriptive)",
                    page=current_desc_lines[0][0] if current_desc_lines else 1,
                    marks=_parse_mark_tokens(raw),
                    subparts=_extract_subparts(raw),
                )
            )
        current_desc_number, current_desc_lines = None, []

    def flush_essay() -> None:
        nonlocal current_essay_number, current_essay_lines
        if current_essay_number is None:
            return
        raw = " ".join(line for _, line in current_essay_lines)
        text = _normalize_space(raw)
        if len(_compact_text(text)) >= 3:
            questions.append(
                ParsedQuestion(
                    number=current_essay_number,
                    question_type="descriptive",
                    text=text,
                    section="Essay Topics",
                    page=current_essay_lines[0][0] if current_essay_lines else 1,
                    marks=None,
                )
            )
        current_essay_number, current_essay_lines = None, []

    def flush_all() -> None:
        flush_mcq()
        flush_desc()
        flush_essay()

    for page_number, page_lines in enumerate(cleaned_pages, start=1):
        for _, line in page_lines:
            stripped = line.strip()
            if not stripped:
                if current_mcq_number is not None:
                    current_mcq_lines.append((page_number, line))
                elif current_desc_number is not None:
                    current_desc_lines.append((page_number, line))
                elif current_essay_number is not None:
                    current_essay_lines.append((page_number, line))
                continue

            part_match = PART_HEADING_RE.match(stripped)
            embedded_part = None
            if not part_match:
                embedded = re.search(r"\bPART\s*[-–]?\s*(II|III|IV)\b", stripped, re.I)
                if (
                    embedded
                    and "MAXIMUM MARKS" not in stripped.upper()
                    and "TIME ALLOWED" not in stripped.upper()
                ):
                    embedded_part = embedded.group(1).upper()
            if part_match or embedded_part:
                if part_match:
                    part_label = part_match.group(1).upper().replace(" ", "")
                    remainder = part_match.group(3) or ""
                else:
                    part_label = f"PART-{embedded_part}"
                    remainder = ""
                # Ignore header lines mentioning marks/time.
                if "MAXIMUM MARKS" in stripped.upper() or "TIME ALLOWED" in stripped.upper():
                    continue
                flush_all()
                if part_label.endswith("II") or part_label.endswith("III") or part_label.endswith("IV"):
                    mod = "desc"
                    section_label = "Part-II (Descriptive)"
                else:
                    mod = "mcq"
                    section_label = "Part-I (MCQs)"
                continue

            section_match = SECTION_HEADING_RE.match(stripped)
            if section_match and len(stripped) <= 40:
                flush_mcq()
                flush_desc()
                flush_essay()
                if mod == "front":
                    mod = "desc"
                section_label = f"Section-{section_match.group(1).upper()}"
                continue

            q_match = Q_NUMBER_RE.match(stripped)
            if q_match:
                number = int(q_match.group(1))
                q_rest = (q_match.group(2) or "").strip()
                upper_rest = q_rest.upper()
                is_mcq_instruction = (
                    "SELECT THE BEST OPTION" in upper_rest
                    or "OMR ANSWER SHEET" in upper_rest
                )
                if mod in ("mcq", "desc") and section_label.startswith("Part-I") and is_mcq_instruction:
                    if current_mcq_number is not None:
                        current_mcq_lines.append((page_number, line))
                    continue
                if mod == "front" and not is_essay_paper:
                    mod = "desc"
                if mod == "desc":
                    if not seen_desc_numbers:
                        expected_desc = 2 if seen_mcq_numbers else number
                    else:
                        expected_desc = max(seen_desc_numbers) + 1
                    if number == expected_desc:
                        flush_desc()
                        flush_essay()
                        current_desc_number = number
                        seen_desc_numbers.add(number)
                        current_desc_lines = [(page_number, q_rest)]
                        continue
                if current_mcq_number is not None:
                    current_mcq_lines.append((page_number, line))
                    continue
                if current_desc_number is not None:
                    current_desc_lines.append((page_number, line))
                    continue

            # RTL/bidi text can push "Q. No. N." away from the line start;
            # treat an embedded marker as a boundary when numbering is sequential.
            if mod == "desc":
                embedded_q = EMBEDDED_Q_RE.search(stripped)
                if embedded_q:
                    number = int(embedded_q.group(1))
                    if not seen_desc_numbers:
                        expected_desc = 2 if seen_mcq_numbers else number
                    else:
                        expected_desc = max(seen_desc_numbers) + 1
                    if number == expected_desc:
                        flush_desc()
                        flush_essay()
                        current_desc_number = number
                        seen_desc_numbers.add(number)
                        current_desc_lines = [
                            (page_number, stripped[embedded_q.end() :].strip())
                        ]
                        continue

            if mod == "mcq":
                top_match = TOP_NUMBER_RE.match(line)
                if top_match:
                    number = int(top_match.group(1))
                    expected = max(seen_mcq_numbers, default=0) + 1
                    if number == expected and 1 <= number <= 60:
                        flush_mcq()
                        current_mcq_number = number
                        seen_mcq_numbers.add(number)
                        current_mcq_lines = [(page_number, top_match.group(2))]
                        continue
                if current_mcq_number is not None:
                    current_mcq_lines.append((page_number, line))
                continue

            if is_essay_paper and mod in ("front", "desc"):
                top_match = TOP_NUMBER_RE.match(line)
                if top_match:
                    number = int(top_match.group(1))
                    expected = max(essay_seen, default=0) + 1
                    if number == expected and 1 <= number <= 20:
                        flush_essay()
                        current_essay_number = number
                        essay_seen.add(number)
                        current_essay_lines = [(page_number, top_match.group(2))]
                        mod = "desc"
                        continue
                if current_essay_number is not None:
                    current_essay_lines.append((page_number, line))
                continue

            if mod == "desc" and current_desc_number is not None:
                if not _strip_boilerplate_line(line, subject_keys):
                    current_desc_lines.append((page_number, line))
                continue

            if current_mcq_number is not None:
                current_mcq_lines.append((page_number, line))
            elif current_essay_number is not None:
                current_essay_lines.append((page_number, line))

    flush_all()

    if seen_mcq_numbers and len(seen_mcq_numbers) != max(seen_mcq_numbers):
        warnings.append(
            f"MCQ numbering has gaps: found {len(seen_mcq_numbers)} of max {max(seen_mcq_numbers)}."
        )
    if seen_desc_numbers:
        expected_start = 2 if seen_mcq_numbers else min(seen_desc_numbers)
        expected_set = set(range(expected_start, max(seen_desc_numbers) + 1))
        missing_desc = sorted(expected_set - seen_desc_numbers)
        if missing_desc:
            warnings.append(f"Descriptive question numbers missing: {missing_desc}.")
    if not questions:
        warnings.append("No questions could be split from extracted text.")
    if not mcq_marks and any(q.question_type == "mcq" for q in questions):
        warnings.append("MCQ marks-per-question instruction was not detected.")

    questions.sort(key=lambda q: (q.page, q.number, q.question_type))
    return ParsedPaper(
        questions=questions,
        warnings=warnings,
        mcq_marks=mcq_marks,
        paper_marks=paper_marks,
    )
