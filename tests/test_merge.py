from ldkk.merge import Decision, FieldMerge, merge_field, merge_tags


def test_equal_values_need_no_write():
    assert merge_field("a", "a", "a").decision is Decision.NOTHING


def test_only_linkding_changed_goes_to_karakeep():
    result = merge_field("old", "new", "old")
    assert result.decision is Decision.WRITE_KARAKEEP
    assert result.value == "new"


def test_only_karakeep_changed_goes_to_linkding():
    result = merge_field("old", "old", "new")
    assert result.decision is Decision.WRITE_LINKDING
    assert result.value == "new"


def test_both_changed_differently_is_a_conflict():
    assert merge_field("old", "mine", "theirs").decision is Decision.CONFLICT


def test_both_changed_to_the_same_thing_is_not_a_conflict():
    assert merge_field("old", "same", "same").decision is Decision.NOTHING


def test_without_a_baseline_differing_values_are_a_conflict():
    """Nothing identifies which side is newer, so guessing is not an option."""
    assert merge_field(None, "mine", "theirs").decision is Decision.CONFLICT
    assert merge_field(None, "same", "same").decision is Decision.NOTHING


def test_booleans_merge_like_any_other_value():
    assert merge_field(False, True, False).decision is Decision.WRITE_KARAKEEP
    assert merge_field(False, False, True).decision is Decision.WRITE_LINKDING


def test_on_first_contact_the_filled_side_wins_for_text():
    """Taking a value over a blank cannot lose anything."""
    assert merge_field(None, "", "theirs", empty_is_absent=True) == FieldMerge(
        Decision.WRITE_LINKDING, "theirs"
    )
    assert merge_field(None, "mine", "", empty_is_absent=True) == FieldMerge(
        Decision.WRITE_KARAKEEP, "mine"
    )


def test_two_filled_values_are_still_a_conflict_on_first_contact():
    assert (
        merge_field(None, "mine", "theirs", empty_is_absent=True).decision
        is Decision.CONFLICT
    )


def test_the_filled_side_rule_never_applies_to_flags():
    """`archived=False` means not archived, not "unset"."""
    assert merge_field(None, False, True).decision is Decision.CONFLICT


def test_once_a_baseline_exists_clearing_a_field_is_a_real_edit():
    assert merge_field("was here", "", "was here", empty_is_absent=True) == FieldMerge(
        Decision.WRITE_KARAKEEP, ""
    )


def test_tags_additions_from_both_sides_are_kept():
    assert merge_tags({"a"}, {"a", "b"}, {"a", "c"}) == {"a", "b", "c"}


def test_a_tag_removed_on_one_side_is_removed_everywhere():
    assert merge_tags({"a", "b"}, {"a"}, {"a", "b"}) == {"a"}
    assert merge_tags({"a", "b"}, {"a", "b"}, {"a"}) == {"a"}


def test_removal_and_addition_combine():
    assert merge_tags({"a", "b"}, {"a", "new"}, {"b"}) == {"new"}


def test_without_a_baseline_tags_are_unioned_so_nothing_is_lost():
    assert merge_tags(None, {"a"}, {"b"}) == {"a", "b"}


def test_case_variants_collapse_to_one_spelling():
    merged = merge_tags(None, {"Python"}, {"python"})
    assert len(merged) == 1
