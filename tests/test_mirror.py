from __future__ import annotations

import pytest

from ldkk.karakeep import ASSET_PRECRAWLED
from ldkk.mirror import Mirror, MirrorOptions
from ldkk.sync import Syncer, SyncOptions
from ldkk.util import SyncError


def mirror(linkding, karakeep, state, **opts):
    opts.setdefault("max_new", 1000)
    return Mirror(linkding, karakeep, state, MirrorOptions(**opts)).run()


def seed(linkding, karakeep, state):
    """Bring both sides into the state the one-way import leaves behind."""
    Syncer(linkding, karakeep, state, SyncOptions()).run()
    mirror(linkding, karakeep, state)


# -- pairing and creation ------------------------------------------------


def test_a_karakeep_only_bookmark_is_created_in_linkding(linkding, karakeep, state):
    karakeep.add_bookmark(
        "https://example.com/kk",
        title="From Karakeep",
        note="a note",
        tags=[("manual", "human"), ("ai-guess", "ai")],
        description="site summary",
    )

    stats = mirror(linkding, karakeep, state)

    assert stats.created_in_linkding == 1
    created = [b for b in linkding.bookmarks_by_id.values()][0]
    assert created["url"] == "https://example.com/kk"
    assert created["title"] == "From Karakeep"
    assert created["notes"] == "a note"
    assert created["description"] == "site summary"
    # AI-attached tags come along by default.
    assert sorted(created["tag_names"]) == ["ai-guess", "manual"]


def test_an_archived_karakeep_bookmark_lands_archived_in_linkding(linkding, karakeep, state):
    karakeep.add_bookmark("https://example.com/kk", archived=True)

    mirror(linkding, karakeep, state)

    assert list(linkding.bookmarks_by_id.values())[0]["is_archived"] is True


def test_a_linkding_only_bookmark_is_created_in_karakeep(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/ld", title="From linkding")
    linkding.add_asset(1, 10, date_created="2024-01-01T00:00:00Z")

    stats = mirror(linkding, karakeep, state)

    assert stats.created_in_karakeep == 1
    bookmark = karakeep.only_bookmark()
    assert bookmark["title"] == "From linkding"
    assert karakeep.precrawled_of(bookmark["id"]) is not None


def test_the_same_url_on_both_sides_is_paired_not_duplicated(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/x/", title="T")
    karakeep.add_bookmark("https://example.com/x#frag", title="T")

    stats = mirror(linkding, karakeep, state)

    assert stats.pairs == 1
    assert stats.created_in_linkding == 0
    assert stats.created_in_karakeep == 0
    assert len(linkding.bookmarks_by_id) == 1
    assert len(karakeep.store) == 1


def test_two_linkding_bookmarks_for_one_karakeep_one_are_not_both_mirrored(
    linkding, karakeep, state
):
    """linkding keeps /path and /path/ apart; Karakeep folds them together.
    Mirroring both into the same target would overwrite it on every run."""
    linkding.add_bookmark(1, "https://example.com/a", title="First")
    linkding.add_bookmark(2, "https://example.com/a/", title="Second")

    stats = mirror(linkding, karakeep, state)

    assert len(karakeep.store) == 1
    assert stats.pairs + stats.created_in_karakeep == 1
    assert any("shares a Karakeep bookmark" in s for s in stats.skipped)

    # The loser is not re-created as a separate bookmark on the next run either.
    stats = mirror(linkding, karakeep, state)
    assert len(karakeep.store) == 1
    assert stats.created_in_karakeep == 0


def test_the_same_linkding_bookmark_stays_the_mirrored_one(linkding, karakeep, state):
    linkding.add_bookmark(5, "https://example.com/a", title="Lower id")
    linkding.add_bookmark(9, "https://example.com/a/", title="Higher id")
    seed(linkding, karakeep, state)

    linkding.bookmarks_by_id[5]["title"] = "Changed"
    mirror(linkding, karakeep, state)

    assert karakeep.only_bookmark()["title"] == "Changed"


def test_bookmarks_without_a_url_are_skipped_with_a_reason(linkding, karakeep, state):
    karakeep.add_bookmark("", type="text")

    stats = mirror(linkding, karakeep, state)

    assert stats.created_in_linkding == 0
    assert len(stats.skipped) == 1
    assert "no URL" in stats.skipped[0]


def test_a_bookmark_karakeep_turned_into_an_asset_is_not_seen_as_deleted(
    linkding, karakeep, state
):
    """When a URL points at a PDF, Karakeep's crawler converts the bookmark to
    type `asset` and moves the address to sourceUrl. It is the same bookmark."""
    linkding.add_bookmark(1, "https://example.com/paper.pdf")
    seed(linkding, karakeep, state)
    kk_id = karakeep.only_bookmark()["id"]

    content = karakeep.store[kk_id]["content"]
    content["type"] = "asset"
    content["sourceUrl"] = content.pop("url")

    stats = mirror(linkding, karakeep, state)

    assert stats.deleted_in_karakeep == []
    assert stats.pairs == 1
    assert stats.created_in_karakeep == 0
    assert len(karakeep.store) == 1


def test_an_asset_bookmark_still_merges_its_metadata(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/paper.pdf", title="Original")
    seed(linkding, karakeep, state)
    kk_id = karakeep.only_bookmark()["id"]
    content = karakeep.store[kk_id]["content"]
    content["type"] = "asset"
    content["sourceUrl"] = content.pop("url")

    karakeep.store[kk_id]["title"] = "Renamed in Karakeep"
    mirror(linkding, karakeep, state)

    assert linkding.bookmarks_by_id[1]["title"] == "Renamed in Karakeep"


# -- field merging -------------------------------------------------------


def test_a_karakeep_edit_flows_back_to_linkding(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="Original")
    seed(linkding, karakeep, state)

    karakeep.only_bookmark()["title"] = "Edited in Karakeep"
    stats = mirror(linkding, karakeep, state)

    assert linkding.bookmarks_by_id[1]["title"] == "Edited in Karakeep"
    assert stats.updated_in_linkding == 1
    assert stats.conflicts == []


def test_a_linkding_edit_still_flows_to_karakeep(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="Original")
    seed(linkding, karakeep, state)

    linkding.bookmarks_by_id[1]["title"] = "Edited in linkding"
    stats = mirror(linkding, karakeep, state)

    assert karakeep.only_bookmark()["title"] == "Edited in linkding"
    assert stats.updated_in_karakeep == 1


def test_notes_travel_in_both_directions(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="from linkding")
    seed(linkding, karakeep, state)
    assert karakeep.only_bookmark()["note"] == "from linkding"

    karakeep.only_bookmark()["note"] = "rewritten in Karakeep"
    mirror(linkding, karakeep, state)

    assert linkding.bookmarks_by_id[1]["notes"] == "rewritten in Karakeep"


def test_archiving_in_karakeep_archives_in_linkding(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    seed(linkding, karakeep, state)

    karakeep.only_bookmark()["archived"] = True
    mirror(linkding, karakeep, state)

    assert linkding.bookmarks_by_id[1]["is_archived"] is True


def test_both_sides_edited_is_reported_and_nothing_is_touched(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="Original")
    seed(linkding, karakeep, state)

    linkding.bookmarks_by_id[1]["title"] = "linkding wins?"
    karakeep.only_bookmark()["title"] = "Karakeep wins?"
    stats = mirror(linkding, karakeep, state)

    assert len(stats.conflicts) == 1
    assert "title" in stats.conflicts[0]
    assert linkding.bookmarks_by_id[1]["title"] == "linkding wins?"
    assert karakeep.only_bookmark()["title"] == "Karakeep wins?"


def test_a_conflict_is_reported_again_until_it_is_resolved(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="Original")
    seed(linkding, karakeep, state)
    linkding.bookmarks_by_id[1]["title"] = "mine"
    karakeep.only_bookmark()["title"] = "theirs"

    assert len(mirror(linkding, karakeep, state).conflicts) == 1
    assert len(mirror(linkding, karakeep, state).conflicts) == 1

    # Resolving it on one side lets the other follow.
    karakeep.only_bookmark()["title"] = "mine"
    stats = mirror(linkding, karakeep, state)
    assert stats.conflicts == []


def test_both_sides_making_the_same_edit_is_not_a_conflict(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="Original")
    seed(linkding, karakeep, state)

    linkding.bookmarks_by_id[1]["title"] = "Agreed"
    karakeep.only_bookmark()["title"] = "Agreed"
    stats = mirror(linkding, karakeep, state)

    assert stats.conflicts == []
    assert stats.updated_in_linkding == 0
    assert stats.updated_in_karakeep == 0


def test_a_note_folded_by_the_old_importer_is_repaired_not_reported(
    linkding, karakeep, state
):
    """ldkk <= 1.0.1 wrote description+notes into Karakeep's note. That is an
    artefact of the importer, not somebody editing the note in Karakeep."""
    linkding.add_bookmark(1, "https://example.com/a", description="site blurb", notes="")
    karakeep.add_bookmark("https://example.com/a", note="site blurb", source="import")

    stats = mirror(linkding, karakeep, state)

    assert stats.legacy_notes_repaired == 1
    assert stats.conflicts == []
    assert karakeep.only_bookmark()["note"] == ""
    # linkding is untouched - the text still lives in its description.
    assert linkding.bookmarks_by_id[1]["description"] == "site blurb"
    assert linkding.bookmarks_by_id[1]["notes"] == ""


def test_the_repair_moves_the_text_rather_than_dropping_it(linkding, karakeep, state):
    """Karakeep has no crawled description here, so clearing the note without
    filling the description would make the text disappear on that side."""
    linkding.add_bookmark(1, "https://example.com/a", description="site blurb", notes="")
    karakeep.add_bookmark("https://example.com/a", note="site blurb", description=None)

    mirror(linkding, karakeep, state)

    bookmark = karakeep.only_bookmark()
    assert bookmark["note"] == ""
    assert bookmark["content"]["description"] == "site blurb"


def test_the_repair_leaves_an_existing_description_alone(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", description="from linkding", notes="")
    karakeep.add_bookmark(
        "https://example.com/a", note="from linkding", description="crawled by Karakeep"
    )

    mirror(linkding, karakeep, state)

    assert karakeep.only_bookmark()["content"]["description"] == "crawled by Karakeep"


def test_the_folded_form_with_both_parts_is_also_recognised(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", description="blurb", notes="mine")
    karakeep.add_bookmark("https://example.com/a", note="blurb\n\nmine", source="import")

    stats = mirror(linkding, karakeep, state)

    assert stats.legacy_notes_repaired == 1
    assert karakeep.only_bookmark()["note"] == "mine"


def test_a_genuine_karakeep_note_is_not_mistaken_for_the_old_format(
    linkding, karakeep, state
):
    linkding.add_bookmark(1, "https://example.com/a", description="site blurb", notes="")
    karakeep.add_bookmark("https://example.com/a", note="I actually typed this")

    stats = mirror(linkding, karakeep, state)

    # Not the folded form, so it is a real note - and since linkding has none,
    # copying it over cannot lose anything.
    assert stats.legacy_notes_repaired == 0
    assert stats.conflicts == []
    assert karakeep.only_bookmark()["note"] == "I actually typed this"
    assert linkding.bookmarks_by_id[1]["notes"] == "I actually typed this"


def test_a_note_equal_to_the_crawled_description_counts_as_an_artefact(
    linkding, karakeep, state
):
    """The old importer's fold can carry a *duplicate* bookmark's description,
    so it will not match this bookmark's own. Nobody types a note that is
    byte-identical to the site summary sitting right next to it."""
    linkding.add_bookmark(1, "https://example.com/a", description="mine", notes="")
    karakeep.add_bookmark(
        "https://example.com/a", note="the sibling's blurb", description="the sibling's blurb"
    )

    stats = mirror(linkding, karakeep, state)

    assert stats.legacy_notes_repaired == 1
    assert karakeep.only_bookmark()["note"] == ""
    assert linkding.bookmarks_by_id[1]["notes"] == ""


def test_two_real_differing_notes_are_still_a_conflict(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="typed in linkding")
    karakeep.add_bookmark("https://example.com/a", note="typed in Karakeep")

    stats = mirror(linkding, karakeep, state)

    assert len(stats.conflicts) == 1
    assert linkding.bookmarks_by_id[1]["notes"] == "typed in linkding"
    assert karakeep.only_bookmark()["note"] == "typed in Karakeep"


def test_a_crawled_title_is_not_read_as_an_edit(linkding, karakeep, state):
    """linkding has no title; Karakeep shows the one its crawler found. That is
    not somebody renaming the bookmark."""
    linkding.add_bookmark(1, "https://example.com/a", title="")
    kk = karakeep.add_bookmark("https://example.com/a", crawled_title="Crawled headline")

    stats = mirror(linkding, karakeep, state)

    assert stats.conflicts == []
    assert kk["title"] is None  # user title untouched
    # The crawled title is still good enough to fill linkding's empty one.
    assert linkding.bookmarks_by_id[1]["title"] == ""


def test_a_karakeep_only_bookmark_falls_back_to_its_crawled_title(
    linkding, karakeep, state
):
    karakeep.add_bookmark("https://example.com/kk", crawled_title="Crawled headline")

    mirror(linkding, karakeep, state)

    assert list(linkding.bookmarks_by_id.values())[0]["title"] == "Crawled headline"


def test_the_repair_only_applies_before_a_baseline_exists(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", description="blurb", notes="")
    seed(linkding, karakeep, state)

    # Once a baseline exists, typing the old folded text by hand in Karakeep is
    # a real edit and must flow back rather than be silently discarded.
    karakeep.only_bookmark()["note"] = "blurb"
    stats = mirror(linkding, karakeep, state)

    assert stats.legacy_notes_repaired == 0
    assert linkding.bookmarks_by_id[1]["notes"] == "blurb"


# -- tags ----------------------------------------------------------------


def test_tags_added_in_karakeep_reach_linkding(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["keep"])
    seed(linkding, karakeep, state)

    karakeep.attach_tags(karakeep.only_bookmark()["id"], ["added-there"])
    mirror(linkding, karakeep, state)

    assert sorted(linkding.bookmarks_by_id[1]["tag_names"]) == ["added-there", "keep"]


def test_ai_tags_reach_linkding_by_default(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["keep"])
    seed(linkding, karakeep, state)

    karakeep.only_bookmark()["tags"].append(
        {"id": "ai1", "name": "robot-topic", "attachedBy": "ai"}
    )
    mirror(linkding, karakeep, state)

    assert sorted(linkding.bookmarks_by_id[1]["tag_names"]) == ["keep", "robot-topic"]
    # ... and it stays in Karakeep too.
    assert "robot-topic" in {t["name"] for t in karakeep.only_bookmark()["tags"]}


def test_no_ai_tags_keeps_them_out_of_linkding(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["keep"])
    seed(linkding, karakeep, state)

    karakeep.only_bookmark()["tags"].append(
        {"id": "ai1", "name": "robot-topic", "attachedBy": "ai"}
    )
    mirror(linkding, karakeep, state, include_ai_tags=False)

    assert linkding.bookmarks_by_id[1]["tag_names"] == ["keep"]
    assert "robot-topic" in {t["name"] for t in karakeep.only_bookmark()["tags"]}


def test_an_ai_tag_is_never_removed_from_karakeep_when_excluded(
    linkding, karakeep, state
):
    """With --no-ai-tags they are invisible to the merge, so a tag missing on
    the linkding side can never be read as "remove it"."""
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["keep"])
    seed(linkding, karakeep, state)
    karakeep.only_bookmark()["tags"].append(
        {"id": "ai1", "name": "robot-topic", "attachedBy": "ai"}
    )

    mirror(linkding, karakeep, state, include_ai_tags=False)
    mirror(linkding, karakeep, state, include_ai_tags=False)

    assert "robot-topic" in {t["name"] for t in karakeep.only_bookmark()["tags"]}


def test_a_tag_removed_in_linkding_is_removed_in_karakeep(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["stay", "go"])
    seed(linkding, karakeep, state)
    assert {t["name"] for t in karakeep.only_bookmark()["tags"]} == {"stay", "go"}

    linkding.bookmarks_by_id[1]["tag_names"] = ["stay"]
    mirror(linkding, karakeep, state)

    assert {t["name"] for t in karakeep.only_bookmark()["tags"]} == {"stay"}


def test_a_tag_removed_in_karakeep_is_removed_in_linkding(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["stay", "go"])
    seed(linkding, karakeep, state)

    karakeep.detach_tags(karakeep.only_bookmark()["id"], ["go"])
    mirror(linkding, karakeep, state)

    assert linkding.bookmarks_by_id[1]["tag_names"] == ["stay"]


# -- AI summaries --------------------------------------------------------


def test_summaries_are_off_by_default(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="my note")
    karakeep.add_bookmark("https://example.com/a", note="my note")
    karakeep.only_bookmark()["summary"] = "The AI thinks this is about X."

    mirror(linkding, karakeep, state)

    assert linkding.bookmarks_by_id[1]["notes"] == "my note"


def test_a_summary_is_appended_behind_the_marker(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="my note")
    karakeep.add_bookmark("https://example.com/a", note="my note")
    karakeep.only_bookmark()["summary"] = "The AI thinks this is about X."

    mirror(linkding, karakeep, state, sync_summaries=True)

    notes = linkding.bookmarks_by_id[1]["notes"]
    assert notes.startswith("my note")
    assert "<!-- ldkk:summary -->" in notes
    assert "The AI thinks this is about X." in notes


def test_the_summary_block_never_leaks_into_karakeeps_note(linkding, karakeep, state):
    """The note is a mirrored field, so an unstripped block would bounce back
    into Karakeep and then be appended to again on the next run."""
    linkding.add_bookmark(1, "https://example.com/a", notes="my note")
    karakeep.add_bookmark("https://example.com/a", note="my note")
    karakeep.only_bookmark()["summary"] = "Summary text."

    for _ in range(3):
        mirror(linkding, karakeep, state, sync_summaries=True)

    assert karakeep.only_bookmark()["note"] == "my note"
    assert linkding.bookmarks_by_id[1]["notes"].count("<!-- ldkk:summary -->") == 1


def test_a_changed_summary_is_refreshed_in_place(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="my note")
    karakeep.add_bookmark("https://example.com/a", note="my note")
    karakeep.only_bookmark()["summary"] = "First take."
    mirror(linkding, karakeep, state, sync_summaries=True)

    karakeep.only_bookmark()["summary"] = "Better take."
    mirror(linkding, karakeep, state, sync_summaries=True)

    notes = linkding.bookmarks_by_id[1]["notes"]
    assert "Better take." in notes
    assert "First take." not in notes
    assert notes.count("<!-- ldkk:summary -->") == 1


def test_editing_the_note_around_a_summary_block_still_merges(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="original")
    karakeep.add_bookmark("https://example.com/a", note="original")
    karakeep.only_bookmark()["summary"] = "Summary text."
    mirror(linkding, karakeep, state, sync_summaries=True)

    # The user rewrites their own note in linkding, leaving the block alone.
    raw = linkding.bookmarks_by_id[1]["notes"]
    linkding.bookmarks_by_id[1]["notes"] = raw.replace("original", "rewritten")
    mirror(linkding, karakeep, state, sync_summaries=True)

    assert karakeep.only_bookmark()["note"] == "rewritten"
    assert "Summary text." in linkding.bookmarks_by_id[1]["notes"]


def test_turning_summaries_off_removes_the_block_again(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="my note")
    karakeep.add_bookmark("https://example.com/a", note="my note")
    karakeep.only_bookmark()["summary"] = "Summary text."
    mirror(linkding, karakeep, state, sync_summaries=True)

    mirror(linkding, karakeep, state, sync_summaries=False)

    assert linkding.bookmarks_by_id[1]["notes"] == "my note"


def test_a_summary_with_no_note_stands_on_its_own(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", notes="")
    karakeep.add_bookmark("https://example.com/a")
    karakeep.only_bookmark()["summary"] = "Summary text."

    mirror(linkding, karakeep, state, sync_summaries=True)

    notes = linkding.bookmarks_by_id[1]["notes"]
    assert notes.startswith("<!-- ldkk:summary -->")
    assert "Summary text." in notes
    assert karakeep.only_bookmark()["note"] in (None, "")


# -- archives ------------------------------------------------------------


def test_a_karakeep_only_archive_is_copied_into_linkding(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    seed(linkding, karakeep, state)
    kk_id = karakeep.only_bookmark()["id"]
    asset_id = karakeep.add_archive(kk_id, "saved-in-karakeep.html", b"<html>kk</html>")

    stats = mirror(linkding, karakeep, state)

    assert stats.archives_to_linkding == 1
    names = [a["display_name"] for a in linkding.assets(1)]
    mirrored = [n for n in names if n.startswith("kk_")]
    assert mirrored == [f"kk_{asset_id}__saved-in-karakeep.html"]
    assert linkding.blobs[max(linkding.blobs)] == b"<html>kk</html>"


def test_a_mirrored_archive_is_not_sent_back_and_forth(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    seed(linkding, karakeep, state)
    kk_id = karakeep.only_bookmark()["id"]
    karakeep.add_archive(kk_id, "saved-in-karakeep.html")

    mirror(linkding, karakeep, state)
    uploads_to_kk = list(karakeep.uploads)
    ld_asset_count = len(linkding.assets(1))

    stats = mirror(linkding, karakeep, state)

    assert stats.archives_to_linkding == 0
    assert stats.archives_to_karakeep == 0
    assert karakeep.uploads == uploads_to_kk
    assert len(linkding.assets(1)) == ld_asset_count


def test_a_new_linkding_archive_still_reaches_karakeep(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2024-01-01T00:00:00Z")
    seed(linkding, karakeep, state)

    linkding.add_asset(1, 11, date_created="2025-01-01T00:00:00Z")
    stats = mirror(linkding, karakeep, state)

    assert stats.archives_to_karakeep >= 1
    kk_id = karakeep.only_bookmark()["id"]
    assert karakeep.precrawled_of(kk_id)["fileName"].endswith("_ld11.html")


def test_only_singlefile_archives_come_back_not_crawler_artefacts(
    linkding, karakeep, state
):
    linkding.add_bookmark(1, "https://example.com/a")
    seed(linkding, karakeep, state)
    kk_id = karakeep.only_bookmark()["id"]
    karakeep.store[kk_id]["assets"] += [
        {"id": "shot1", "assetType": "screenshot", "fileName": "screenshot.jpeg"},
        {"id": "html1", "assetType": "linkHtmlContent", "fileName": None},
        {"id": "banner1", "assetType": "bannerImage", "fileName": None},
    ]
    karakeep.add_archive(kk_id, "real-capture.html")

    stats = mirror(linkding, karakeep, state)

    # Exactly the SingleFile capture, none of the three artefacts next to it.
    assert stats.archives_to_linkding == 1
    mirrored = [a["display_name"] for a in linkding.assets(1) if a["display_name"].startswith("kk_")]
    assert len(mirrored) == 1
    assert mirrored[0].endswith("__real-capture.html")


def test_no_archives_flag_mirrors_metadata_only(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2024-01-01T00:00:00Z")

    stats = mirror(linkding, karakeep, state, mirror_archives=False)

    assert stats.created_in_karakeep == 1
    assert stats.archives_to_karakeep == 0
    assert karakeep.uploads == []


# -- deletions, safety, dry run ------------------------------------------


def test_a_deletion_is_reported_but_never_applied(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    seed(linkding, karakeep, state)
    kk_id = karakeep.only_bookmark()["id"]

    del linkding.bookmarks_by_id[1]
    stats = mirror(linkding, karakeep, state)

    assert len(stats.deleted_in_linkding) == 1
    assert kk_id in karakeep.store  # still there


def test_a_karakeep_deletion_is_reported_but_never_applied(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    seed(linkding, karakeep, state)

    karakeep.store.clear()
    stats = mirror(linkding, karakeep, state)

    assert len(stats.deleted_in_karakeep) == 1
    assert 1 in linkding.bookmarks_by_id


def test_bulk_creation_is_refused_until_confirmed(linkding, karakeep, state):
    for i in range(1, 8):
        linkding.add_bookmark(i, f"https://example.com/{i}")

    with pytest.raises(SyncError, match="--max-new"):
        mirror(linkding, karakeep, state, max_new=5)

    assert karakeep.store == {}


def test_raising_max_new_lets_it_through(linkding, karakeep, state):
    for i in range(1, 8):
        linkding.add_bookmark(i, f"https://example.com/{i}")

    stats = mirror(linkding, karakeep, state, max_new=7)

    assert stats.created_in_karakeep == 7


def test_dry_run_touches_neither_side(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="T")
    karakeep.add_bookmark("https://example.com/kk")
    before_ld = dict(linkding.bookmarks_by_id)
    before_kk = dict(karakeep.store)

    mirror(linkding, karakeep, state, dry_run=True)

    assert linkding.bookmarks_by_id == before_ld
    assert karakeep.store == before_kk
    assert karakeep.uploads == []


def test_dry_run_reports_what_it_would_do_not_zeros(linkding, karakeep, state):
    """A dry run whose counters all read zero is worse than useless - the
    numbers are the whole point of running it."""
    linkding.add_bookmark(1, "https://example.com/new-here")
    karakeep.add_bookmark("https://example.com/new-there")
    linkding.add_bookmark(2, "https://example.com/paired", title="Original")
    seed(linkding, karakeep, state)
    linkding.bookmarks_by_id[2]["title"] = "Changed in linkding"

    stats = mirror(linkding, karakeep, state, dry_run=True)

    assert stats.created_in_karakeep == 0  # already seeded across
    assert stats.updated_in_karakeep == 1
    assert karakeep.only_bookmark  # nothing actually written
    assert linkding.bookmarks_by_id[2]["title"] == "Changed in linkding"


def test_dry_run_counts_creations_on_both_sides(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/only-in-linkding")
    karakeep.add_bookmark("https://example.com/only-in-karakeep")

    stats = mirror(linkding, karakeep, state, dry_run=True)

    assert stats.created_in_karakeep == 1
    assert stats.created_in_linkding == 1
    assert karakeep.store  # the pre-existing one only
    assert len(karakeep.store) == 1
    assert len(linkding.bookmarks_by_id) == 1


def test_dry_run_is_not_blocked_by_max_new(linkding, karakeep, state):
    for i in range(1, 20):
        linkding.add_bookmark(i, f"https://example.com/{i}")

    mirror(linkding, karakeep, state, dry_run=True, max_new=2)

    assert karakeep.store == {}


def test_a_settled_mirror_run_writes_nothing(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="T", tag_names=["x"])
    linkding.add_asset(1, 10, date_created="2024-01-01T00:00:00Z")
    karakeep.add_bookmark("https://example.com/kk", title="K")
    seed(linkding, karakeep, state)

    stats = mirror(linkding, karakeep, state)

    assert stats.updated_in_linkding == 0
    assert stats.updated_in_karakeep == 0
    assert stats.created_in_linkding == 0
    assert stats.created_in_karakeep == 0
    assert stats.archives_to_karakeep == 0
    assert stats.archives_to_linkding == 0
    assert stats.conflicts == []
    assert stats.errors == []
