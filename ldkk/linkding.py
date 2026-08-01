"""Client for the linkding REST API.

The one-way import only ever reads; the write methods exist for the two-way
mirror.

Reference: https://linkding.link/api/
"""

from __future__ import annotations

import os
import shutil
from typing import Any, Iterator

import requests

from .util import RetryableError, SyncError, log, retry

PAGE_SIZE = 100

# linkding's own periodic snapshots are produced by the SingleFile CLI, so both
# asset types are SingleFile HTML as far as we are concerned.
ASSET_TYPE_UPLOAD = "upload"
ASSET_TYPE_SNAPSHOT = "snapshot"

STATUS_COMPLETE = "complete"


class LinkdingClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 60.0,
        verify_tls: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.verify = verify_tls
        self.session.headers.update(
            {
                "Authorization": f"Token {token}",
                "Accept": "application/json",
                "User-Agent": "linkding-karakeep-sync",
            }
        )

    # -- plumbing ---------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        kwargs.setdefault("timeout", self.timeout)

        def call() -> requests.Response:
            try:
                resp = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                raise RetryableError(str(exc)) from exc
            if resp.status_code == 401:
                raise SyncError(
                    "linkding rejected the token (401). Check LINKDING_TOKEN "
                    "(Settings > Integrations > REST API)."
                )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise RetryableError(f"HTTP {resp.status_code} for {url}")
            if resp.status_code >= 400:
                raise SyncError(f"HTTP {resp.status_code} for {url}: {resp.text[:400]}")
            return resp

        return retry(call, what=f"linkding {method} {path}")

    def _paginate(self, path: str, params: dict[str, Any] | None = None) -> Iterator[dict]:
        params = dict(params or {})
        params.setdefault("limit", PAGE_SIZE)
        params.setdefault("offset", 0)
        url: str | None = path
        while url:
            resp = self._request("GET", url, params=params)
            payload = resp.json()
            if isinstance(payload, list):  # endpoints without pagination
                yield from payload
                return
            yield from payload.get("results", [])
            url = payload.get("next")
            params = None  # `next` already carries the query string

    # -- API --------------------------------------------------------------

    def ping(self) -> dict:
        return self._request("GET", "/api/user/profile/").json()

    def bookmarks(
        self,
        *,
        archived: bool = False,
        modified_since: str | None = None,
    ) -> Iterator[dict]:
        """Yield bookmarks. linkding keeps active and archived on separate paths."""
        path = "/api/bookmarks/archived/" if archived else "/api/bookmarks/"
        params: dict[str, Any] = {}
        if modified_since:
            params["modified_since"] = modified_since
        yield from self._paginate(path, params)

    def assets(self, bookmark_id: int) -> list[dict]:
        return list(self._paginate(f"/api/bookmarks/{bookmark_id}/assets/"))

    def tags(self) -> Iterator[dict]:
        yield from self._paginate("/api/tags/")

    def get_bookmark(self, bookmark_id: int) -> dict | None:
        try:
            return self._request("GET", f"/api/bookmarks/{bookmark_id}/").json()
        except SyncError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise

    def check_url(self, url: str) -> dict | None:
        """Return the existing bookmark for `url`, or None.

        `/check/` also reports scraped metadata and auto-tag suggestions; only
        the bookmark itself is of interest here.
        """
        payload = self._request("GET", "/api/bookmarks/check/", params={"url": url}).json()
        return payload.get("bookmark")

    def create_bookmark(self, body: dict) -> dict:
        return self._request("POST", "/api/bookmarks/", json=body).json()

    def update_bookmark(self, bookmark_id: int, body: dict) -> dict:
        """PATCH a bookmark. Note that `tag_names` replaces the whole tag set."""
        return self._request("PATCH", f"/api/bookmarks/{bookmark_id}/", json=body).json()

    def set_archived(self, bookmark_id: int, archived: bool) -> None:
        action = "archive" if archived else "unarchive"
        self._request("POST", f"/api/bookmarks/{bookmark_id}/{action}/")

    def upload_asset(self, bookmark_id: int, path: str, filename: str, content_type: str) -> dict:
        """Upload a file. linkding keeps `filename` verbatim as the display name
        and gzips the content on disk by itself."""
        with open(path, "rb") as fh:
            files = {"file": (filename, fh, content_type)}
            resp = self._request(
                "POST", f"/api/bookmarks/{bookmark_id}/assets/upload/", files=files
            )
        payload = resp.json()
        log.debug("uploaded %s to linkding bookmark %s", filename, bookmark_id)
        return payload

    def download_asset(self, bookmark_id: int, asset_id: int, dest_path: str) -> int:
        """Stream an asset to disk. Returns the number of bytes written.

        linkding gzips large assets on disk but the download endpoint
        decompresses them, so what lands here is always the plain file.
        """
        path = f"/api/bookmarks/{bookmark_id}/assets/{asset_id}/download/"

        def call() -> int:
            try:
                with self.session.get(
                    f"{self.base_url}{path}", stream=True, timeout=self.timeout
                ) as resp:
                    if resp.status_code == 401:
                        raise SyncError("linkding rejected the token (401).")
                    if resp.status_code == 429 or resp.status_code >= 500:
                        raise RetryableError(f"HTTP {resp.status_code} for {path}")
                    if resp.status_code >= 400:
                        raise SyncError(
                            f"HTTP {resp.status_code} for {path}: {resp.text[:400]}"
                        )
                    resp.raw.decode_content = True
                    with open(dest_path, "wb") as fh:
                        shutil.copyfileobj(resp.raw, fh, length=1024 * 256)
            except requests.RequestException as exc:
                raise RetryableError(str(exc)) from exc
            return os.path.getsize(dest_path)

        size = retry(call, what=f"linkding download asset {asset_id}")
        log.debug("downloaded linkding asset %s (%d bytes)", asset_id, size)
        return size
