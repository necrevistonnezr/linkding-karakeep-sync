"""Client for the Karakeep v1 REST API.

Reference: https://docs.karakeep.app/api/karakeep-api/
"""

from __future__ import annotations

import os
from typing import Any, Iterator

import requests

from .util import RetryableError, SyncError, log, retry

PAGE_SIZE = 100

# Asset classifications Karakeep understands. The newest SingleFile archive is
# attached as `precrawledArchive` (that is the one the reader view renders and
# it also stops the crawler from re-fetching the live URL); older versions are
# attached as `userUploaded`, which is the only type whose filename Karakeep
# shows in the attachment list.
ASSET_PRECRAWLED = "precrawledArchive"
ASSET_USER_UPLOADED = "userUploaded"


class KarakeepClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 60.0,
        verify_tls: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api = f"{self.base_url}/api/v1"
        self.timeout = timeout
        self.session = requests.Session()
        self.session.verify = verify_tls
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": "linkding-karakeep-sync",
            }
        )

    # -- plumbing ---------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        url = f"{self.api}{path}"
        kwargs.setdefault("timeout", self.timeout)

        def call() -> requests.Response:
            try:
                resp = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                raise RetryableError(str(exc)) from exc
            if resp.status_code == 401:
                raise SyncError(
                    "Karakeep rejected the token (401). Check KARAKEEP_TOKEN "
                    "(Settings > API Keys) and that the key has read/write "
                    "scope for bookmarks, tags and assets."
                )
            if resp.status_code == 413:
                raise SyncError(
                    f"Karakeep refused the upload as too large (413) for {url}. "
                    "Raise MAX_ASSET_SIZE_MB on the Karakeep instance."
                )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise RetryableError(f"HTTP {resp.status_code} for {url}")
            if resp.status_code >= 400:
                raise SyncError(f"HTTP {resp.status_code} for {url}: {resp.text[:400]}")
            return resp

        return retry(call, what=f"karakeep {method} {path}")

    # -- API --------------------------------------------------------------

    def ping(self) -> dict:
        return self._request("GET", "/users/me").json()

    def bookmarks(self, *, archived: bool | None = None) -> Iterator[dict]:
        params: dict[str, Any] = {"limit": PAGE_SIZE}
        if archived is not None:
            params["archived"] = "true" if archived else "false"
        cursor: str | None = None
        while True:
            if cursor:
                params["cursor"] = cursor
            payload = self._request("GET", "/bookmarks", params=params).json()
            yield from payload.get("bookmarks", [])
            cursor = payload.get("nextCursor")
            if not cursor:
                return

    def get_bookmark(self, bookmark_id: str) -> dict | None:
        try:
            return self._request("GET", f"/bookmarks/{bookmark_id}").json()
        except SyncError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise

    def check_url(self, url: str) -> str | None:
        """Return the id of an existing bookmark for `url`, if any."""
        payload = self._request("GET", "/bookmarks/check-url", params={"url": url}).json()
        return payload.get("bookmarkId")

    def upload_asset(self, path: str, filename: str, content_type: str) -> dict:
        """POST /assets. Returns {assetId, contentType, size, fileName}."""
        with open(path, "rb") as fh:
            files = {"file": (filename, fh, content_type)}
            resp = self._request("POST", "/assets", files=files)
        payload = resp.json()
        log.debug("uploaded %s -> asset %s", filename, payload.get("assetId"))
        return payload

    def create_bookmark(self, body: dict) -> dict:
        return self._request("POST", "/bookmarks", json=body).json()

    def update_bookmark(self, bookmark_id: str, body: dict) -> dict:
        return self._request("PATCH", f"/bookmarks/{bookmark_id}", json=body).json()

    def attach_asset(self, bookmark_id: str, asset_id: str, asset_type: str) -> dict:
        return self._request(
            "POST",
            f"/bookmarks/{bookmark_id}/assets",
            json={"id": asset_id, "assetType": asset_type},
        ).json()

    def replace_asset(self, bookmark_id: str, old_asset_id: str, new_asset_id: str) -> Any:
        """Move `new_asset_id` into the slot (and type) of `old_asset_id`.

        Destructive: Karakeep deletes the old asset. Only call this once the
        old content is preserved elsewhere.
        """
        resp = self._request(
            "PUT",
            f"/bookmarks/{bookmark_id}/assets/{old_asset_id}",
            json={"assetId": new_asset_id},
        )
        return resp.json() if resp.content else None

    def attach_tags(self, bookmark_id: str, tag_names: list[str]) -> dict:
        return self._request(
            "POST",
            f"/bookmarks/{bookmark_id}/tags",
            json={"tags": [{"tagName": name, "attachedBy": "human"} for name in tag_names]},
        ).json()

    def detach_tags(self, bookmark_id: str, tag_names: list[str]) -> dict:
        return self._request(
            "DELETE",
            f"/bookmarks/{bookmark_id}/tags",
            json={"tags": [{"tagName": name} for name in tag_names]},
        ).json()

    def download_asset(self, asset_id: str, dest_path: str) -> int:
        def call() -> int:
            try:
                with self.session.get(
                    f"{self.api}/assets/{asset_id}", stream=True, timeout=self.timeout
                ) as resp:
                    if resp.status_code == 429 or resp.status_code >= 500:
                        raise RetryableError(f"HTTP {resp.status_code}")
                    if resp.status_code >= 400:
                        raise SyncError(
                            f"HTTP {resp.status_code} downloading asset {asset_id}"
                        )
                    resp.raw.decode_content = True
                    with open(dest_path, "wb") as fh:
                        for chunk in resp.iter_content(1024 * 256):
                            fh.write(chunk)
            except requests.RequestException as exc:
                raise RetryableError(str(exc)) from exc
            return os.path.getsize(dest_path)

        return retry(call, what=f"karakeep download asset {asset_id}")
