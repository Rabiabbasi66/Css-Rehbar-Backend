import pytest

from app.data.subjects import (
    find_optional_subject,
    validate_optional_selection,
)


def test_valid_single_200_group_i_and_group_ii_combination() -> None:
    result = validate_optional_selection(
        [
            "international-relations",  # Group I, 200
            "physics",  # Group II, 200
            "public-administration",  # Group III, 100
            "constitutional-law",  # Group VI, 100
        ]
    )
    assert result.valid is True
    assert result.marks == 600
    assert result.remaining_marks == 0
    assert result.errors == ()


def test_valid_group_ii_two_100_subjects() -> None:
    result = validate_optional_selection(
        [
            "international-relations",  # Group I, 200
            "applied-mathematics",  # Group II, 100
            "statistics",  # Group II, 100
            "public-administration",  # Group III, 100
            "gender-studies",  # Group V, 100
        ]
    )
    assert result.valid is True
    assert result.marks == 600


def test_marks_must_equal_exactly_600() -> None:
    under = validate_optional_selection(["international-relations", "physics"])
    assert under.valid is False
    assert under.marks == 400
    assert any("exactly 600" in error for error in under.errors)

    over = validate_optional_selection(
        [
            "international-relations",  # 200 G1
            "physics",  # 200 G2
            "public-administration",  # 100 G3
            "gender-studies",  # 100 G5
            "constitutional-law",  # 100 G6
        ]
    )
    assert over.valid is False
    assert over.marks == 700
    assert any("cannot exceed 600" in error for error in over.errors)


def test_group_i_allows_at_most_one_200_mark_subject() -> None:
    result = validate_optional_selection(
        [
            "international-relations",  # 200 G1
            "economics",  # 200 G1 (second in same group)
            "physics",  # 200 G2
        ]
    )
    assert result.valid is False
    assert any("Group I" in error for error in result.errors)


def test_group_ii_rejects_200_plus_100_mix() -> None:
    result = validate_optional_selection(
        [
            "international-relations",  # 200 G1
            "physics",  # 200 G2
            "applied-mathematics",  # 100 G2 (mix)
            "public-administration",  # 100 G3
        ]
    )
    assert result.marks == 600
    assert result.valid is False
    assert any("Group II" in error for error in result.errors)


def test_group_ii_rejects_more_than_two_100_subjects() -> None:
    result = validate_optional_selection(
        [
            "international-relations",  # 200 G1
            "applied-mathematics",  # 100 G2
            "statistics",  # 100 G2
            "geology",  # 100 G2 (third 100)
            "public-administration",  # 100 G3
        ]
    )
    assert result.marks == 600
    assert result.valid is False
    assert any("at most two 100-mark" in error for error in result.errors)


@pytest.mark.parametrize(
    "extra_id,group_name",
    [
        ("public-administration", "Group III"),
        ("gender-studies", "Group V"),
        ("journalism", "Group VII"),
    ],
)
def test_groups_iii_to_vii_allow_at_most_one_100_mark_subject(extra_id, group_name) -> None:
    # Two subjects from the same single-100 group plus enough marks elsewhere.
    selection = [
        "international-relations",  # 200 G1
        "physics",  # 200 G2
        extra_id,  # 100 in target group
    ]
    second = {
        "Group III": "town-planning",
        "Group V": "zoology",
        "Group VII": "psychology",
    }[group_name]
    selection = [*selection, second]
    result = validate_optional_selection(selection)
    assert result.marks == 600
    assert result.valid is False
    assert any(group_name in error for error in result.errors)


def test_duplicate_and_unknown_ids_are_rejected() -> None:
    duplicate = validate_optional_selection(
        [
            "international-relations",
            "international-relations",
            "physics",
            "public-administration",
            "constitutional-law",
        ]
    )
    assert duplicate.valid is False
    assert any("Duplicate" in error for error in duplicate.errors)

    unknown = validate_optional_selection(
        ["international-relations", "physics", "made-up-subject"]
    )
    assert unknown.valid is False
    assert any("Unknown optional subject" in error for error in unknown.errors)


def test_empty_selection_is_rejected() -> None:
    result = validate_optional_selection([])
    assert result.valid is False
    assert result.marks == 0
    assert find_optional_subject("international-relations").marks == 200
