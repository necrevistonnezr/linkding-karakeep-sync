"""In-memory doubles for both APIs, faithful enough to test the sync logic."""

from __future__ import annotations

import itertools
import os
from typing import Any, Iterator

import pytest

from ldkk.karakeep import ASSET_PRECRAWLED
from ldkk.util import SyncError


class FakeLinkding:
    """Holds bookmarks and their assets exactly like linkding serves them."""

    def __init__(self) -> None:
        self.bookmarks_by_id: dict[int, dict] = {}
        self.assets_by_bookmark: dict[int, list[dict]] = {}
        self.blobs: dict[int, bytes] = {}
        self.downloads: list[int] = []

    # -- fixture helpers --------------------------------------------------

    def add_bookmark(self, ld_id: int, url: str, *, archived: bool = False, **fields: Any) -> dict:
        bookmark = {
            "id": ld_id,
            "url": url,
            "title": fields.get("title", ""),
            "description": fields.get("description", ""),
            "notes": fields.get("notes", ""),
            "website_title": fields.get("website_title", ""),
            "is_archived": archived,
            "tag_names": fields.get("tag_names", []),
            "date_added": fields.get("date_added", "2024-01-01T00:00:00Z"),
            "date_modified": fields.get("date_modified", "2024-01-01T00:00:00Z"),
        }
        self.bookmarks_by_id[ld_id] = bookmark
        self.assets_by_bookmark.setdefault(ld_id, [])
        return bookmark

    def add_asset(
        self,
        ld_id: int,
        asset_id: int,
        *,
        date_created: str,
        display_name: str = "page.html",
        content_type: str = "text/html",
        status: str = "complete",
        body: bytes | None = None,
    ) -> dict:
        asset = {
            "id": asset_id,
            "bookmark": ld_id,
            "date_created": date_created,
            "display_name": display_name,
            "content_type": content_type,
            "asset_type": "upload",
            "status": status,
            "file_size": len(body or b""),
        }
        self.assets_by_bookmark.setdefault(ld_id, []).append(asset)
        self.blobs[asset_id] = body if body is not None else b"<html>%d</html>" % asset_id
        return asset

    # -- LinkdingClient surface -------------------------------------------

    def bookmarks(self, *, archived: bool = False, modified_since: str | None = None) -> Iterator[dict]:
        for bookmark in sorted(self.bookmarks_by_id.values(), key=lambda b: b["id"]):
            if bool(bookmark["is_archived"]) != archived:
                continue
            if modified_since and (bookmark.get("date_modified") or "") < modified_since:
                continue
            yield dict(bookmark)

    def assets(self, bookmark_id: int) -> list[dict]:
        # linkding does not promise an order; return them shuffled-ish so the
        # syncer cannot rely on it.
        return [dict(a) for a in reversed(self.assets_by_bookmark.get(bookmark_id, []))]

    def download_asset(self, bookmark_id: int, asset_id: int, dest_path: str) -> int:
        self.downloads.append(asset_id)
        with open(dest_path, "wb") as fh:
            fh.write(self.blobs[asset_id])
        return os.path.getsize(dest_path)


class FakeKarakeep:
    """Models the parts of Karakeep the syncer touches, including its quirks."""

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.bookmarks: dict[str, dict] = {}
        self.assets: dict[str, dict] = {}  # unattached uploads live here too
        self.uploads: list[str] = []
        self.deleted_assets: list[str] = []
        self.max_upload_bytes: int | None = None

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    @staticmethod
    def _normalise(url: str) -> str:
        return url.split("#")[0].rstrip("/")

    # -- KarakeepClient surface -------------------------------------------

    def get_bookmark(self, bookmark_id: str) -> dict | None:
        bookmark = self.bookmarks.get(bookmark_id)
        return _deepcopy(bookmark) if bookmark else None

    def check_url(self, url: str) -> str | None:
        target = self._normalise(url)
        for bookmark in self.bookmarks.values():
            if self._normalise(bookmark["url"]) == target:
                return bookmark["id"]
        return None

    def upload_asset(self, path: str, filename: str, content_type: str) -> dict:
        size = os.path.getsize(path)
        if self.max_upload_bytes is not None and size > self.max_upload_bytes:
            raise SyncError("HTTP 413 upload too large")
        asset_id = self._new_id("asset")
        with open(path, "rb") as fh:
            content = fh.read()
        self.assets[asset_id] = {
            "id": asset_id,
            "fileName": filename,
            "contentType": content_type,
            "content": content,
            "bookmarkId": None,
            "assetType": None,
        }
        self.uploads.append(filename)
        return {
            "assetId": asset_id,
            "contentType": content_type,
            "size": size,
            "fileName": filename,
        }

    def create_bookmark(self, body: dict) -> dict:
        existing_id = self.check_url(body["url"])
        if existing_id:
            # Karakeep exempts source="import" from the re-save path: the
            # existing bookmark comes back untouched.
            assert body.get("source") == "import", "non-import source would re-save"
            return {**_deepcopy(self.bookmarks[existing_id]), "alreadyExists": True}

        bookmark_id = self._new_id("bm")
        bookmark = {
            "id": bookmark_id,
            "url": body["url"],
            "title": body.get("title"),
            "note": body.get("note"),
            "archived": bool(body.get("archived")),
            "createdAt": body.get("createdAt"),
            "source": body.get("source"),
            "tags": [],
            "assets": [],
            "description": None,
        }
        self.bookmarks[bookmark_id] = bookmark
        precrawled = body.get("precrawledArchiveId")
        if precrawled:
            self._attach(bookmark_id, precrawled, ASSET_PRECRAWLED)
        return _deepcopy(bookmark)

    def update_bookmark(self, bookmark_id: str, body: dict) -> dict:
        self.bookmarks[bookmark_id].update(body)
        return _deepcopy(self.bookmarks[bookmark_id])

    def _attach(self, bookmark_id: str, asset_id: str, asset_type: str) -> None:
        asset = self.assets[asset_id]
        asset["bookmarkId"] = bookmark_id
        asset["assetType"] = asset_type
        self.bookmarks[bookmark_id]["assets"].append(
            {"id": asset_id, "assetType": asset_type, "fileName": asset["fileName"]}
        )

    def attach_asset(self, bookmark_id: str, asset_id: str, asset_type: str) -> dict:
        self._attach(bookmark_id, asset_id, asset_type)
        return {"assetId": asset_id}

    def replace_asset(self, bookmark_id: str, old_asset_id: str, new_asset_id: str) -> None:
        bookmark = self.bookmarks[bookmark_id]
        old_type = self.assets[old_asset_id]["assetType"]

        # Karakeep deletes the outgoing asset outright.
        bookmark["assets"] = [a for a in bookmark["assets"] if a["id"] != old_asset_id]
        del self.assets[old_asset_id]
        self.deleted_assets.append(old_asset_id)

        self.assets[new_asset_id]["assetType"] = old_type
        for entry in bookmark["assets"]:
            if entry["id"] == new_asset_id:
                entry["assetType"] = old_type
                break
        else:
            self._attach(bookmark_id, new_asset_id, old_type)

    def attach_tags(self, bookmark_id: str, tag_names: list[str]) -> dict:
        bookmark = self.bookmarks[bookmark_id]
        known = {t["name"].casefold() for t in bookmark["tags"]}
        for name in tag_names:
            if name.casefold() in known:
                continue
            bookmark["tags"].append(
                {"id": self._new_id("tag"), "name": name, "attachedBy": "human"}
            )
        return {"ok": True}

    # -- assertions helpers -----------------------------------------------

    def only_bookmark(self) -> dict:
        assert len(self.bookmarks) == 1, self.bookmarks
        return next(iter(self.bookmarks.values()))

    def assets_of(self, bookmark_id: str) -> list[dict]:
        return self.bookmarks[bookmark_id]["assets"]

    def precrawled_of(self, bookmark_id: str) -> dict | None:
        return next(
            (a for a in self.assets_of(bookmark_id) if a["assetType"] == ASSET_PRECRAWLED),
            None,
        )


def _deepcopy(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _deepcopy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deepcopy(v) for v in value]
    return value


@pytest.fixture
def linkding() -> FakeLinkding:
    return FakeLinkding()


@pytest.fixture
def karakeep() -> FakeKarakeep:
    return FakeKarakeep()


@pytest.fixture
def state(tmp_path):
    from ldkk.state import State

    with State(str(tmp_path / "state.sqlite3")) as st:
        yield st
