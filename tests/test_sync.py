from __future__ import annotations

import pytest

from ldkk.karakeep import ASSET_PRECRAWLED, ASSET_USER_UPLOADED
from ldkk.sync import Syncer, SyncOptions


def run(linkding, karakeep, state, **opts):
    options = SyncOptions(**opts)
    syncer = Syncer(linkding, karakeep, state, options)
    return syncer.run()


def test_creates_bookmark_with_tags_and_seeds_the_archive(linkding, karakeep, state):
    linkding.add_bookmark(
        1,
        "https://example.com/a",
        title="An article",
        description="short blurb",
        notes="my notes",
        tag_names=["python", "reading"],
        date_added="2023-05-06T07:08:09Z",
    )
    linkding.add_asset(1, 10, date_created="2023-05-06T07:08:09Z", display_name="a.html")

    stats = run(linkding, karakeep, state)

    assert stats.bookmarks_created == 1
    bookmark = karakeep.only_bookmark()
    assert karakeep.url_of(bookmark) == "https://example.com/a"
    assert bookmark["title"] == "An article"
    # linkding's `description` is site metadata and maps to Karakeep's
    # crawler-owned description, not into the user note.
    assert bookmark["note"] == "my notes"
    assert bookmark["content"]["description"] == "short blurb"
    assert bookmark["createdAt"] == "2023-05-06T07:08:09Z"
    assert bookmark["archived"] is False
    assert {t["name"] for t in bookmark["tags"]} == {"python", "reading"}
    assert stats.tags_attached == 2

    # The archive was handed over at creation time, so Karakeep never has to
    # fetch the live URL.
    precrawled = karakeep.precrawled_of(bookmark["id"])
    assert precrawled is not None
    assert precrawled["fileName"] == "2023-05-06_a_ld10.html"


def test_archived_linkding_bookmarks_land_archived_in_karakeep(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/live")
    linkding.add_bookmark(2, "https://example.com/old", archived=True)

    run(linkding, karakeep, state)

    by_url = {karakeep.url_of(b): b for b in karakeep.store.values()}
    assert by_url["https://example.com/live"]["archived"] is False
    assert by_url["https://example.com/old"]["archived"] is True


def test_only_flag_restricts_the_section(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/live")
    linkding.add_bookmark(2, "https://example.com/old", archived=True)

    run(linkding, karakeep, state, include_active=False)

    assert [karakeep.url_of(b) for b in karakeep.store.values()] == ["https://example.com/old"]


def test_all_archive_versions_are_kept_newest_is_the_rendered_one(
    linkding, karakeep, state
):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z", display_name="v1.html")
    linkding.add_asset(1, 11, date_created="2023-06-01T00:00:00Z", display_name="v2.html")
    linkding.add_asset(1, 12, date_created="2024-02-01T00:00:00Z", display_name="v3.html")

    stats = run(linkding, karakeep, state)

    bookmark = karakeep.only_bookmark()
    assets = karakeep.assets_of(bookmark["id"])
    assert stats.assets_uploaded == 3
    assert len(assets) == 3

    by_type = {a["assetType"]: a for a in assets if a["assetType"] == ASSET_PRECRAWLED}
    assert by_type[ASSET_PRECRAWLED]["fileName"] == "2024-02-01_v3_ld12.html"

    older = sorted(a["fileName"] for a in assets if a["assetType"] == ASSET_USER_UPLOADED)
    assert older == ["2023-01-01_v1_ld10.html", "2023-06-01_v2_ld11.html"]


def test_latest_mode_uploads_only_the_newest_version(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")
    linkding.add_asset(1, 11, date_created="2024-02-01T00:00:00Z")

    stats = run(linkding, karakeep, state, archive_mode="latest")

    assert stats.assets_uploaded == 1
    bookmark = karakeep.only_bookmark()
    assert len(karakeep.assets_of(bookmark["id"])) == 1
    assert karakeep.precrawled_of(bookmark["id"])["fileName"].endswith("_ld11.html")


def test_none_mode_syncs_metadata_only(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["x"])
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")

    stats = run(linkding, karakeep, state, archive_mode="none")

    assert stats.assets_uploaded == 0
    assert karakeep.uploads == []
    assert karakeep.only_bookmark()["tags"][0]["name"] == "x"


def test_rerun_is_a_no_op(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="T", tag_names=["x"])
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")
    linkding.add_asset(1, 11, date_created="2023-02-01T00:00:00Z")

    run(linkding, karakeep, state)
    uploads_after_first = list(karakeep.uploads)

    stats = run(linkding, karakeep, state)

    assert len(karakeep.store) == 1
    assert karakeep.uploads == uploads_after_first
    assert stats.assets_uploaded == 0
    assert stats.tags_attached == 0
    assert stats.bookmarks_created == 0
    assert stats.bookmarks_unchanged == 1


def test_rerun_without_state_reuses_the_existing_bookmark_and_archives(
    linkding, karakeep, state, tmp_path
):
    """The `_ld<id>` filename marker has to carry idempotency on its own."""
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")
    linkding.add_asset(1, 11, date_created="2023-02-01T00:00:00Z")

    run(linkding, karakeep, state)
    uploads_after_first = list(karakeep.uploads)

    from ldkk.state import State

    with State(str(tmp_path / "fresh.sqlite3")) as fresh_state:
        stats = run(linkding, karakeep, fresh_state)

    assert len(karakeep.store) == 1
    assert karakeep.uploads == uploads_after_first
    assert stats.bookmarks_adopted == 1
    assert stats.assets_uploaded == 0


def test_a_newer_version_is_promoted_and_the_old_one_is_preserved(
    linkding, karakeep, state
):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z", display_name="v1.html")

    run(linkding, karakeep, state)
    bookmark_id = karakeep.only_bookmark()["id"]
    assert karakeep.precrawled_of(bookmark_id)["fileName"] == "2023-01-01_v1_ld10.html"

    # SingleFile saves the page again a year later.
    linkding.add_asset(1, 11, date_created="2024-01-01T00:00:00Z", display_name="v2.html")
    stats = run(linkding, karakeep, state)

    assert stats.assets_promoted == 1
    assets = karakeep.assets_of(bookmark_id)
    assert karakeep.precrawled_of(bookmark_id)["fileName"] == "2024-01-01_v2_ld11.html"

    # The old capture survived the destructive replace as a plain attachment.
    kept = [a for a in assets if a["assetType"] == ASSET_USER_UPLOADED]
    assert [a["fileName"] for a in kept] == ["2023-01-01_v1_ld10.html"]
    preserved_id = kept[0]["id"]
    assert karakeep.assets[preserved_id]["content"] == linkding.blobs[10]


def test_promotion_settles_and_does_not_repeat(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")
    run(linkding, karakeep, state)

    linkding.add_asset(1, 11, date_created="2024-01-01T00:00:00Z")
    run(linkding, karakeep, state)
    uploads = list(karakeep.uploads)

    stats = run(linkding, karakeep, state)

    assert stats.assets_promoted == 0
    assert karakeep.uploads == uploads


def test_incomplete_and_unsupported_assets_are_ignored(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z", status="pending")
    linkding.add_asset(
        1,
        11,
        date_created="2023-01-02T00:00:00Z",
        display_name="notes.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    linkding.add_asset(1, 12, date_created="2023-01-03T00:00:00Z")

    stats = run(linkding, karakeep, state)

    assert stats.assets_uploaded == 1
    assert karakeep.uploads == ["2023-01-03_page_ld12.html"]
    # The one Karakeep cannot take is reported rather than silently dropped.
    assert stats.assets_skipped == 1
    assert [row["ld_asset_id"] for row in state.skipped()] == [11]


def test_files_attached_by_hand_in_linkding_are_synced_too(linkding, karakeep, state):
    """Not just SingleFile captures - anything Karakeep accepts as an upload."""
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z", display_name="page.html")
    linkding.add_asset(
        1,
        11,
        date_created="2023-02-01T00:00:00Z",
        display_name="paper.pdf",
        content_type="application/pdf",
        body=b"%PDF-1.4",
    )
    linkding.add_asset(
        1,
        12,
        date_created="2023-03-01T00:00:00Z",
        display_name="diagram.png",
        content_type="image/png",
        body=b"\x89PNG",
    )

    stats = run(linkding, karakeep, state)

    assert stats.assets_uploaded == 3
    assert sorted(karakeep.uploads) == [
        "2023-01-01_page_ld10.html",
        "2023-02-01_paper_ld11.pdf",
        "2023-03-01_diagram_ld12.png",
    ]


def test_a_file_added_later_lands_on_the_existing_bookmark(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")
    run(linkding, karakeep, state)
    bookmark_id = karakeep.only_bookmark()["id"]

    # A PDF is attached to the same linkding bookmark afterwards.
    linkding.add_asset(
        1,
        11,
        date_created="2024-05-01T00:00:00Z",
        display_name="report.pdf",
        content_type="application/pdf",
        body=b"%PDF-1.4",
    )
    stats = run(linkding, karakeep, state)

    assert stats.bookmarks_created == 0
    assert len(karakeep.store) == 1
    assert stats.assets_uploaded == 1
    names = [a["fileName"] for a in karakeep.assets_of(bookmark_id)]
    assert "2024-05-01_report_ld11.pdf" in names
    # The HTML archive still renders; the PDF is an attachment next to it.
    assert karakeep.precrawled_of(bookmark_id)["fileName"].endswith("_ld10.html")


def test_pdf_assets_are_attached_as_plain_files(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(
        1,
        10,
        date_created="2023-01-01T00:00:00Z",
        display_name="paper.pdf",
        content_type="application/pdf",
        body=b"%PDF-1.4 fake",
    )

    run(linkding, karakeep, state)

    bookmark_id = karakeep.only_bookmark()["id"]
    assets = karakeep.assets_of(bookmark_id)
    assert [a["assetType"] for a in assets] == [ASSET_USER_UPLOADED]
    assert karakeep.precrawled_of(bookmark_id) is None


def test_oversized_archives_are_skipped_and_recorded(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(
        1, 10, date_created="2023-01-01T00:00:00Z", body=b"x" * (2 * 1024 * 1024)
    )

    stats = run(linkding, karakeep, state, max_asset_mb=1)

    assert stats.assets_skipped == 1
    assert stats.assets_uploaded == 0
    assert karakeep.uploads == []
    skipped = state.skipped()
    assert len(skipped) == 1
    assert skipped[0]["ld_asset_id"] == 10
    # The bookmark itself still made it across.
    assert len(karakeep.store) == 1
    # And the too-large file was pulled from linkding exactly once, not once
    # for the seeding pass and again for the asset pass.
    assert linkding.downloads == [10]


def test_the_one_way_import_ignores_a_synced_summary_block(linkding, karakeep, state):
    """The mirror can park a Karakeep summary at the end of the linkding note.
    `sync` must not push that back as if the user had typed it."""
    linkding.add_bookmark(
        1,
        "https://example.com/a",
        notes="my note\n\n<!-- ldkk:summary -->\n**Karakeep summary**\n\nAI text.",
    )

    run(linkding, karakeep, state)

    assert karakeep.only_bookmark()["note"] == "my note"


def test_metadata_changes_in_linkding_are_pushed(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="Old", tag_names=["a"])
    run(linkding, karakeep, state)

    linkding.bookmarks_by_id[1]["title"] = "New"
    linkding.bookmarks_by_id[1]["tag_names"] = ["a", "b"]
    stats = run(linkding, karakeep, state)

    bookmark = karakeep.only_bookmark()
    assert bookmark["title"] == "New"
    assert {t["name"] for t in bookmark["tags"]} == {"a", "b"}
    assert stats.bookmarks_updated == 1


def test_tags_added_inside_karakeep_are_never_removed(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["a"])
    run(linkding, karakeep, state)

    bookmark_id = karakeep.only_bookmark()["id"]
    karakeep.store[bookmark_id]["tags"].append(
        {"id": "ai1", "name": "ai-topic", "attachedBy": "ai"}
    )

    run(linkding, karakeep, state)

    assert {t["name"] for t in karakeep.only_bookmark()["tags"]} == {"a", "ai-topic"}


def test_archiving_in_linkding_later_is_mirrored(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    run(linkding, karakeep, state)
    assert karakeep.only_bookmark()["archived"] is False

    linkding.bookmarks_by_id[1]["is_archived"] = True
    stats = run(linkding, karakeep, state)

    assert karakeep.only_bookmark()["archived"] is True
    assert stats.bookmarks_updated == 1


def test_dry_run_writes_nothing(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", tag_names=["x"])
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")

    stats = run(linkding, karakeep, state, dry_run=True)

    assert karakeep.store == {}
    assert karakeep.uploads == []
    assert stats.bookmarks_seen == 1
    assert state.counts()["bookmarks"] == 0


def test_a_deleted_karakeep_bookmark_is_recreated(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a")
    linkding.add_asset(1, 10, date_created="2023-01-01T00:00:00Z")
    run(linkding, karakeep, state)

    karakeep.store.clear()
    stats = run(linkding, karakeep, state)

    assert stats.bookmarks_created == 1
    assert len(karakeep.store) == 1
    assert karakeep.precrawled_of(karakeep.only_bookmark()["id"]) is not None


def test_a_failing_bookmark_does_not_stop_the_run(linkding, karakeep, state, monkeypatch):
    linkding.add_bookmark(1, "https://example.com/bad")
    linkding.add_bookmark(2, "https://example.com/good")

    from ldkk.util import SyncError

    original = karakeep.create_bookmark

    def flaky(body):
        if body["url"].endswith("/bad"):
            raise SyncError("HTTP 500")
        return original(body)

    monkeypatch.setattr(karakeep, "create_bookmark", flaky)

    stats = run(linkding, karakeep, state)

    assert stats.bookmarks_created == 1
    assert len(stats.errors) == 1
    assert "example.com/bad" in stats.errors[0]


def test_fail_fast_aborts(linkding, karakeep, state, monkeypatch):
    linkding.add_bookmark(1, "https://example.com/bad")

    from ldkk.util import SyncError

    monkeypatch.setattr(
        karakeep, "create_bookmark", lambda body: (_ for _ in ()).throw(SyncError("boom"))
    )

    with pytest.raises(SyncError):
        run(linkding, karakeep, state, continue_on_error=False)


def test_limit_stops_early(linkding, karakeep, state):
    for i in range(1, 6):
        linkding.add_bookmark(i, f"https://example.com/{i}")

    stats = run(linkding, karakeep, state, limit=2)

    assert stats.bookmarks_seen == 2
    assert len(karakeep.store) == 2


def test_modified_since_filters(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/old", date_modified="2023-01-01T00:00:00Z")
    linkding.add_bookmark(2, "https://example.com/new", date_modified="2025-01-01T00:00:00Z")

    run(linkding, karakeep, state, modified_since="2024-01-01T00:00:00Z")

    assert [karakeep.url_of(b) for b in karakeep.store.values()] == ["https://example.com/new"]


def test_website_title_is_used_when_the_user_set_no_title(linkding, karakeep, state):
    linkding.add_bookmark(1, "https://example.com/a", title="", website_title="Crawled")

    run(linkding, karakeep, state)

    assert karakeep.only_bookmark()["title"] == "Crawled"


def test_unknown_archive_mode_is_rejected(linkding, karakeep, state):
    from ldkk.util import SyncError

    with pytest.raises(SyncError):
        run(linkding, karakeep, state, archive_mode="nonsense")
