from ldkk.util import build_asset_filename, human_size, ld_asset_id_from_filename


def test_filename_roundtrips_the_linkding_asset_id():
    name = build_asset_filename(1234, "Example Article.html", "2024-03-15T10:11:12Z", "text/html")
    assert name == "2024-03-15_Example-Article_ld1234.html"
    assert ld_asset_id_from_filename(name) == 1234


def test_filename_is_ascii_only_so_karakeep_does_not_rewrite_it():
    name = build_asset_filename(7, "Süßes Ärgernis – 日本.html", "2024-03-15T00:00:00Z", "text/html")
    assert name.isascii()
    assert ld_asset_id_from_filename(name) == 7


def test_linkdings_own_snapshot_names_keep_the_html_extension():
    """linkding labels its captures "HTML snapshot from 01.08.2026" - the
    trailing year must not be mistaken for the file extension."""
    name = build_asset_filename(
        6267, "HTML snapshot from 01.08.2026", "2026-08-01T04:54:22.721133Z", "text/html"
    )
    assert name == "2026-08-01_HTML-snapshot-from-01.08.2026_ld6267.html"
    assert ld_asset_id_from_filename(name) == 6267


def test_an_existing_matching_extension_is_not_doubled():
    name = build_asset_filename(5, "page.HTML", "2024-01-02T00:00:00Z", "text/html")
    assert name == "2024-01-02_page_ld5.html"


def test_unknown_content_types_fall_back_to_the_display_name_extension():
    name = build_asset_filename(6, "clip.webm", "2024-01-02T00:00:00Z", "video/webm")
    assert name == "2024-01-02_clip_ld6.webm"
    assert ld_asset_id_from_filename(name) == 6


def test_filename_falls_back_when_linkding_has_no_display_name():
    name = build_asset_filename(9, None, None, "application/pdf")
    assert name == "unknown-date_archive_ld9.pdf"
    assert ld_asset_id_from_filename(name) == 9


def test_long_display_names_are_truncated_but_stay_identifiable():
    name = build_asset_filename(42, "x" * 300 + ".html", "2024-01-02T00:00:00Z", "text/html")
    assert len(name) < 100
    assert ld_asset_id_from_filename(name) == 42


def test_unmarked_filenames_are_not_claimed_as_ours():
    assert ld_asset_id_from_filename("screenshot.png") is None
    assert ld_asset_id_from_filename(None) is None
    # Karakeep's own naming must not be mistaken for a linkding marker.
    assert ld_asset_id_from_filename("precrawled-archive.html") is None


def test_human_size():
    assert human_size(512) == "512 B"
    assert human_size(2048) == "2.0 KiB"
