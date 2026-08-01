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

    # -- write surface (only the mirror uses these) ------------------------

    @staticmethod
    def _normalise(url: str) -> str:
        return url.split("#")[0].rstrip("/").casefold()

    def get_bookmark(self, bookmark_id: int) -> dict | None:
        bookmark = self.bookmarks_by_id.get(bookmark_id)
        return dict(bookmark) if bookmark else None

    def check_url(self, url: str) -> dict | None:
        target = self._normalise(url)
        for bookmark in self.bookmarks_by_id.values():
            if self._normalise(bookmark["url"]) == target:
                return dict(bookmark)
        return None

    def create_bookmark(self, body: dict) -> dict:
        ld_id = max(self.bookmarks_by_id, default=1000) + 1
        return self.add_bookmark(
            ld_id,
            body["url"],
            archived=bool(body.get("is_archived")),
            title=body.get("title", ""),
            notes=body.get("notes", ""),
            description=body.get("description", ""),
            tag_names=list(body.get("tag_names") or []),
        )

    def update_bookmark(self, bookmark_id: int, body: dict) -> dict:
        bookmark = self.bookmarks_by_id[bookmark_id]
        if "title" in body:
            bookmark["title"] = body["title"]
        if "notes" in body:
            bookmark["notes"] = body["notes"]
        if "description" in body:
            bookmark["description"] = body["description"]
        if "tag_names" in body:
            # linkding replaces the whole set on PATCH.
            bookmark["tag_names"] = list(body["tag_names"])
        return dict(bookmark)

    def set_archived(self, bookmark_id: int, archived: bool) -> None:
        self.bookmarks_by_id[bookmark_id]["is_archived"] = archived

    def upload_asset(self, bookmark_id: int, path: str, filename: str, content_type: str) -> dict:
        asset_id = max(self.blobs, default=9000) + 1
        with open(path, "rb") as fh:
            body = fh.read()
        # linkding keeps the uploaded filename verbatim as the display name.
        return self.add_asset(
            bookmark_id,
            asset_id,
            date_created="2026-01-01T00:00:00Z",
            display_name=filename,
            content_type=content_type,
            body=body,
        )


class FakeKarakeep:
    """Models the parts of Karakeep the syncer touches, including its quirks."""

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.store: dict[str, dict] = {}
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

    def bookmarks(self, *, archived: bool | None = None) -> Iterator[dict]:
        for bookmark in list(self.store.values()):
            if archived is not None and bool(bookmark["archived"]) != archived:
                continue
            yield _deepcopy(bookmark)

    def get_bookmark(self, bookmark_id: str) -> dict | None:
        bookmark = self.store.get(bookmark_id)
        return _deepcopy(bookmark) if bookmark else None

    @staticmethod
    def url_of(bookmark: dict) -> str:
        """Karakeep keeps the URL on the content object, never at the top level."""
        return (bookmark.get("content") or {}).get("url") or ""

    def check_url(self, url: str) -> str | None:
        target = self._normalise(url)
        for bookmark in self.store.values():
            if self._normalise(self.url_of(bookmark)) == target:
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
            return {**_deepcopy(self.store[existing_id]), "alreadyExists": True}

        bookmark_id = self._new_id("bm")
        bookmark = {
            "id": bookmark_id,
            "title": body.get("title"),
            "note": body.get("note"),
            "archived": bool(body.get("archived")),
            "createdAt": body.get("createdAt"),
            "modifiedAt": body.get("createdAt"),
            "source": body.get("source"),
            "tags": [],
            "assets": [],
            "content": {"type": "link", "url": body["url"], "title": None, "description": None},
        }
        self.store[bookmark_id] = bookmark
        precrawled = body.get("precrawledArchiveId")
        if precrawled:
            self._attach(bookmark_id, precrawled, ASSET_PRECRAWLED)
        return _deepcopy(bookmark)

    def update_bookmark(self, bookmark_id: str, body: dict) -> dict:
        bookmark = self.store[bookmark_id]
        for key, value in body.items():
            # `description` belongs to the crawled content, not the bookmark.
            if key == "description":
                bookmark["content"]["description"] = value
            else:
                bookmark[key] = value
        return _deepcopy(bookmark)

    def _attach(self, bookmark_id: str, asset_id: str, asset_type: str) -> None:
        asset = self.assets[asset_id]
        asset["bookmarkId"] = bookmark_id
        asset["assetType"] = asset_type
        self.store[bookmark_id]["assets"].append(
            {"id": asset_id, "assetType": asset_type, "fileName": asset["fileName"]}
        )

    def attach_asset(self, bookmark_id: str, asset_id: str, asset_type: str) -> dict:
        self._attach(bookmark_id, asset_id, asset_type)
        return {"assetId": asset_id}

    def replace_asset(self, bookmark_id: str, old_asset_id: str, new_asset_id: str) -> None:
        bookmark = self.store[bookmark_id]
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
        bookmark = self.store[bookmark_id]
        known = {t["name"].casefold() for t in bookmark["tags"]}
        for name in tag_names:
            if name.casefold() in known:
                continue
            bookmark["tags"].append(
                {"id": self._new_id("tag"), "name": name, "attachedBy": "human"}
            )
        return {"ok": True}

    def detach_tags(self, bookmark_id: str, tag_names: list[str]) -> dict:
        bookmark = self.store[bookmark_id]
        drop = {n.casefold() for n in tag_names}
        bookmark["tags"] = [
            t for t in bookmark["tags"] if t["name"].casefold() not in drop
        ]
        return {"ok": True}

    def download_asset(self, asset_id: str, dest_path: str) -> int:
        with open(dest_path, "wb") as fh:
            fh.write(self.assets[asset_id]["content"])
        return os.path.getsize(dest_path)

    def add_bookmark(self, url: str, **fields) -> dict:
        """Fixture helper: a bookmark that originated inside Karakeep."""
        bookmark_id = self._new_id("bm")
        bookmark = {
            "id": bookmark_id,
            "title": fields.get("title"),
            "note": fields.get("note"),
            "archived": bool(fields.get("archived")),
            "createdAt": fields.get("createdAt", "2026-01-01T00:00:00Z"),
            "modifiedAt": fields.get("createdAt", "2026-01-01T00:00:00Z"),
            "source": fields.get("source", "web"),
            "tags": [
                {"id": self._new_id("tag"), "name": n, "attachedBy": by}
                for n, by in fields.get("tags", [])
            ],
            "assets": [],
            "content": {
                "type": fields.get("type", "link"),
                "url": url,
                "title": fields.get("crawled_title"),
                "description": fields.get("description"),
            },
        }
        self.store[bookmark_id] = bookmark
        return bookmark

    def add_archive(self, bookmark_id: str, filename: str, body: bytes = b"<html/>") -> str:
        asset_id = self._new_id("asset")
        self.assets[asset_id] = {
            "id": asset_id,
            "fileName": filename,
            "contentType": "text/html",
            "content": body,
            "bookmarkId": bookmark_id,
            "assetType": ASSET_PRECRAWLED,
        }
        self.store[bookmark_id]["assets"].append(
            {"id": asset_id, "assetType": ASSET_PRECRAWLED, "fileName": filename}
        )
        return asset_id

    # -- assertions helpers -----------------------------------------------

    def only_bookmark(self) -> dict:
        assert len(self.store) == 1, self.store
        return next(iter(self.store.values()))

    def assets_of(self, bookmark_id: str) -> list[dict]:
        return self.store[bookmark_id]["assets"]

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
