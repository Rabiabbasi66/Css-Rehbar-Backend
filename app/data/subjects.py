"""Server-side FPSC CSS subject configuration and optional-subject rules.

The frontend mirrors this list for display only; the server is the source of
truth for validating every subject selection saved to a study plan.
"""

from dataclasses import dataclass

MAX_COMPULSORY_MARKS = 600
MAX_OPTIONAL_MARKS = 600

GROUP_RULE_SINGLE_200 = "single-200"
GROUP_RULE_ONE_200_OR_TWO_100 = "one-200-or-two-100"
GROUP_RULE_SINGLE_100 = "single-100"

COMPULSORY_SUBJECTS = (
    {"id": "english-essay", "code": "CE-01", "title": "English Essay", "marks": 100},
    {"id": "english-precis", "code": "CE-02", "title": "English Precis & Composition", "marks": 100},
    {"id": "general-science-ability", "code": "CE-03", "title": "General Science & Ability", "marks": 100},
    {"id": "current-affairs", "code": "CE-04", "title": "Current Affairs", "marks": 100},
    {"id": "pakistan-affairs", "code": "CE-05", "title": "Pakistan Affairs", "marks": 100},
    {"id": "islamic-studies", "code": "CE-06", "title": "Islamic Studies / Ethics", "marks": 100},
)

OPTIONAL_GROUPS = (
    {
        "id": "group-1",
        "name": "Group I",
        "rule_type": GROUP_RULE_SINGLE_200,
        "subjects": (
            {"id": "accountancy-auditing", "title": "Accountancy & Auditing", "marks": 200},
            {"id": "economics", "title": "Economics", "marks": 200},
            {"id": "computer-science", "title": "Computer Science", "marks": 200},
            {"id": "political-science", "title": "Political Science", "marks": 200},
            {"id": "international-relations", "title": "International Relations", "marks": 200},
        ),
    },
    {
        "id": "group-2",
        "name": "Group II",
        "rule_type": GROUP_RULE_ONE_200_OR_TWO_100,
        "subjects": (
            {"id": "physics", "title": "Physics", "marks": 200},
            {"id": "chemistry", "title": "Chemistry", "marks": 200},
            {"id": "applied-mathematics", "title": "Applied Mathematics", "marks": 100},
            {"id": "pure-mathematics", "title": "Pure Mathematics", "marks": 100},
            {"id": "statistics", "title": "Statistics", "marks": 100},
            {"id": "geology", "title": "Geology", "marks": 100},
        ),
    },
    {
        "id": "group-3",
        "name": "Group III",
        "rule_type": GROUP_RULE_SINGLE_100,
        "subjects": (
            {"id": "business-administration", "title": "Business Administration", "marks": 100},
            {"id": "public-administration", "title": "Public Administration", "marks": 100},
            {"id": "governance-public-policies", "title": "Governance & Public Policies", "marks": 100},
            {"id": "town-planning", "title": "Town Planning & Urban Management", "marks": 100},
        ),
    },
    {
        "id": "group-4",
        "name": "Group IV",
        "rule_type": GROUP_RULE_SINGLE_100,
        "subjects": (
            {"id": "history-pakistan-india", "title": "History of Pakistan & India", "marks": 100},
            {"id": "islamic-history", "title": "Islamic History & Culture", "marks": 100},
            {"id": "british-history", "title": "British History", "marks": 100},
            {"id": "european-history", "title": "European History", "marks": 100},
            {"id": "history-usa", "title": "History of USA", "marks": 100},
        ),
    },
    {
        "id": "group-5",
        "name": "Group V",
        "rule_type": GROUP_RULE_SINGLE_100,
        "subjects": (
            {"id": "gender-studies", "title": "Gender Studies", "marks": 100},
            {"id": "environmental-science", "title": "Environmental Science", "marks": 100},
            {"id": "agriculture-forestry", "title": "Agriculture & Forestry", "marks": 100},
            {"id": "botany", "title": "Botany", "marks": 100},
            {"id": "zoology", "title": "Zoology", "marks": 100},
            {"id": "english-literature", "title": "English Literature", "marks": 100},
            {"id": "urdu-literature", "title": "Urdu Literature", "marks": 100},
        ),
    },
    {
        "id": "group-6",
        "name": "Group VI",
        "rule_type": GROUP_RULE_SINGLE_100,
        "subjects": (
            {"id": "law", "title": "Law", "marks": 100},
            {"id": "constitutional-law", "title": "Constitutional Law", "marks": 100},
            {"id": "international-law", "title": "International Law", "marks": 100},
            {"id": "muslim-law", "title": "Muslim Law & Jurisprudence", "marks": 100},
            {"id": "mercantile-law", "title": "Mercantile Law", "marks": 100},
            {"id": "criminology", "title": "Criminology", "marks": 100},
            {"id": "philosophy", "title": "Philosophy", "marks": 100},
        ),
    },
    {
        "id": "group-7",
        "name": "Group VII",
        "rule_type": GROUP_RULE_SINGLE_100,
        "subjects": (
            {"id": "journalism", "title": "Journalism & Mass Communication", "marks": 100},
            {"id": "psychology", "title": "Psychology", "marks": 100},
            {"id": "geography", "title": "Geography", "marks": 100},
            {"id": "sociology", "title": "Sociology", "marks": 100},
            {"id": "anthropology", "title": "Anthropology", "marks": 100},
            {"id": "punjabi", "title": "Punjabi", "marks": 100},
            {"id": "sindhi", "title": "Sindhi", "marks": 100},
            {"id": "pashto", "title": "Pashto", "marks": 100},
            {"id": "balochi", "title": "Balochi", "marks": 100},
            {"id": "persian", "title": "Persian", "marks": 100},
            {"id": "arabic", "title": "Arabic", "marks": 100},
        ),
    },
)


@dataclass(frozen=True)
class OptionalSubject:
    id: str
    title: str
    marks: int
    group_id: str
    group_name: str
    rule_type: str


_OPTIONAL_INDEX: dict[str, OptionalSubject] = {
    subject["id"]: OptionalSubject(
        id=subject["id"],
        title=subject["title"],
        marks=subject["marks"],
        group_id=group["id"],
        group_name=group["name"],
        rule_type=group["rule_type"],
    )
    for group in OPTIONAL_GROUPS
    for subject in group["subjects"]
}


@dataclass(frozen=True)
class SelectionValidation:
    valid: bool
    marks: int
    remaining_marks: int
    errors: tuple[str, ...]


def find_optional_subject(subject_id: str) -> OptionalSubject | None:
    return _OPTIONAL_INDEX.get(subject_id)


def validate_optional_selection(selected_ids: list[str]) -> SelectionValidation:
    errors: list[str] = []
    ids = list(selected_ids) if isinstance(selected_ids, list) else []

    if len(set(ids)) != len(ids):
        errors.append("Duplicate optional subjects selected.")

    subjects: list[OptionalSubject] = []
    for subject_id in ids:
        subject = find_optional_subject(subject_id)
        if subject is None:
            errors.append(f"Unknown optional subject: {subject_id}")
        else:
            subjects.append(subject)

    for group in OPTIONAL_GROUPS:
        chosen = [subject for subject in subjects if subject.group_id == group["id"]]
        if not chosen:
            continue

        group_name = group["name"]
        rule_type = group["rule_type"]
        if rule_type == GROUP_RULE_SINGLE_200:
            if len(chosen) > 1:
                errors.append(f"{group_name}: select at most one 200-mark subject.")
            elif any(subject.marks != 200 for subject in chosen):
                errors.append(f"{group_name}: selected subject must be 200 marks.")
        elif rule_type == GROUP_RULE_ONE_200_OR_TWO_100:
            has_200 = any(subject.marks == 200 for subject in chosen)
            all_100 = all(subject.marks == 100 for subject in chosen)
            if has_200 and len(chosen) > 1:
                errors.append(
                    f"{group_name}: choose either one 200-mark subject or up to two 100-mark subjects."
                )
            elif not all_100 and not has_200:
                errors.append(f"{group_name}: invalid subject combination.")
            elif all_100 and len(chosen) > 2:
                errors.append(f"{group_name}: select at most two 100-mark subjects.")
        elif rule_type == GROUP_RULE_SINGLE_100:
            if len(chosen) > 1:
                errors.append(f"{group_name}: select at most one 100-mark subject.")
            elif any(subject.marks != 100 for subject in chosen):
                errors.append(f"{group_name}: selected subject must be 100 marks.")

    marks = sum(subject.marks for subject in subjects)
    if marks < MAX_OPTIONAL_MARKS:
        errors.append(
            f"Optional subjects must total exactly {MAX_OPTIONAL_MARKS} marks (currently {marks})."
        )
    elif marks > MAX_OPTIONAL_MARKS:
        errors.append(
            f"Optional subjects cannot exceed {MAX_OPTIONAL_MARKS} marks (currently {marks})."
        )

    return SelectionValidation(
        valid=not errors,
        marks=marks,
        remaining_marks=MAX_OPTIONAL_MARKS - marks,
        errors=tuple(errors),
    )

def list_all_subjects() -> list[dict]:
    subjects: list[dict] = [
        {
            "id": subject["id"],
            "code": subject["code"],
            "title": subject["title"],
            "marks": subject["marks"],
            "category": "compulsory",
            "group": "Compulsory",
        }
        for subject in COMPULSORY_SUBJECTS
    ]
    for group_index, group in enumerate(OPTIONAL_GROUPS, start=1):
        for subject_index, subject in enumerate(group["subjects"], start=1):
            subjects.append(
                {
                    "id": subject["id"],
                    "code": f"OP-{group_index:02d}-{subject_index:02d}",
                    "title": subject["title"],
                    "marks": subject["marks"],
                    "category": "optional",
                    "group": group["name"],
                }
            )
    return subjects


_SUBJECT_BY_TITLE: dict[str, dict] = {
    subject["title"].strip().lower(): subject for subject in list_all_subjects()
}


def find_subject_by_title(title: str) -> dict | None:
    if not isinstance(title, str):
        return None
    return _SUBJECT_BY_TITLE.get(title.strip().lower())
