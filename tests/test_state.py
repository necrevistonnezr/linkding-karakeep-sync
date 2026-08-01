from ldkk.state import State


def test_bookmarks_upsert_and_survive_a_reopen(tmp_path):
    path = str(tmp_path / "s.sqlite3")
    with State(path) as state:
        state.record_bookmark(1, "bm1", "https://a", "2024-01-01T00:00:00Z", False)
        state.record_bookmark(1, "bm2", "https://a", "2024-02-01T00:00:00Z", True)

    with State(path) as state:
        row = state.get_bookmark(1)
        assert row["kk_id"] == "bm2"
        assert row["archived"] == 1
        assert state.counts()["bookmarks"] == 1


def test_forgetting_a_bookmark_drops_its_assets(tmp_path):
    with State(str(tmp_path / "s.sqlite3")) as state:
        state.record_bookmark(1, "bm1", "https://a", None, False)
        state.record_asset(10, 1, "asset1", "precrawledArchive", "f.html", 5, "abc")
        assert len(state.assets_for(1)) == 1

        state.forget_bookmark(1)

        assert state.get_bookmark(1) is None
        assert state.assets_for(1) == []


def test_asset_type_can_be_flipped_on_promotion(tmp_path):
    with State(str(tmp_path / "s.sqlite3")) as state:
        state.record_asset(10, 1, "asset1", "userUploaded", "f.html", 5, "abc")
        state.set_asset_type(10, "precrawledArchive")
        assert state.assets_for(1)[0]["kk_asset_type"] == "precrawledArchive"


def test_skips_are_deduplicated_by_asset(tmp_path):
    with State(str(tmp_path / "s.sqlite3")) as state:
        state.record_skip(10, 1, "too big")
        state.record_skip(10, 1, "still too big")
        rows = state.skipped()
        assert len(rows) == 1
        assert rows[0]["reason"] == "still too big"
