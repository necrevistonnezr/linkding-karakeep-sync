"""One-way sync: linkding -> Karakeep.

linkding is the source of truth. Bookmarks, tags and every SingleFile HTML
archive are pushed to Karakeep; nothing is ever written back to linkding and
nothing is deleted in Karakeep.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from typing import Any, Iterable, NamedTuple

from . import mapping
from .karakeep import ASSET_PRECRAWLED, ASSET_USER_UPLOADED, KarakeepClient
from .linkding import LinkdingClient
from .state import State
from .util import (
    SyncError,
    build_asset_filename,
    human_size,
    kk_asset_id_from_filename,
    ld_asset_id_from_filename,
    log,
    sha256_file,
)

# Everything Karakeep accepts as an upload. linkding lets you attach any file
# to a bookmark, so anything outside this set is reported as skipped rather
# than failing the run with a 400.
SUPPORTED_CONTENT_TYPES = {
    "text/html",
    "application/pdf",
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
    "video/mp4",
    "video/webm",
    "video/x-matroska",
}

ARCHIVE_MODES = ("all", "latest", "none")

# Karakeep treats "import" as a bulk source: re-creating a bookmark that already
# exists returns the existing one untouched instead of unarchiving it and
# bumping it to the top of the list. That is what makes re-runs safe.
BOOKMARK_SOURCE = "import"


class Upload(NamedTuple):
    ld_asset_id: int
    kk_asset_id: str
    filename: str
    size: int
    digest: str


@dataclass
class Stats:
    bookmarks_seen: int = 0
    bookmarks_created: int = 0
    bookmarks_adopted: int = 0
    bookmarks_updated: int = 0
    bookmarks_unchanged: int = 0
    duplicates: int = 0
    tags_attached: int = 0
    assets_uploaded: int = 0
    assets_skipped: int = 0
    assets_promoted: int = 0
    bytes_uploaded: int = 0
    errors: list[str] = field(default_factory=list)

    def render(self) -> str:
        return "\n".join(
            [
                f"  bookmarks seen      : {self.bookmarks_seen}",
                f"  bookmarks created   : {self.bookmarks_created}",
                f"  bookmarks adopted   : {self.bookmarks_adopted}",
                f"  bookmarks updated   : {self.bookmarks_updated}",
                f"  bookmarks unchanged : {self.bookmarks_unchanged}",
                f"  duplicate URLs      : {self.duplicates}",
                f"  tags attached       : {self.tags_attached}",
                f"  archives uploaded   : {self.assets_uploaded}"
                f" ({human_size(self.bytes_uploaded)})",
                f"  archives promoted   : {self.assets_promoted}",
                f"  archives skipped    : {self.assets_skipped}",
                f"  errors              : {len(self.errors)}",
            ]
        )


@dataclass
class SyncOptions:
    archive_mode: str = "all"
    include_active: bool = True
    include_archived: bool = True
    modified_since: str | None = None
    limit: int | None = None
    dry_run: bool = False
    max_asset_mb: float = 50.0
    continue_on_error: bool = True


def _content_type(asset: dict) -> str:
    return (asset.get("content_type") or "").split(";")[0].strip()


def _is_html(asset: dict) -> bool:
    return _content_type(asset) == "text/html"


class Syncer:
    def __init__(
        self,
        linkding: LinkdingClient,
        karakeep: KarakeepClient,
        state: State,
        options: SyncOptions,
    ) -> None:
        self.ld = linkding
        self.kk = karakeep
        self.state = state
        self.opt = options
        self.stats = Stats()
        # linkding assets this run already gave up on, so the seeding pass and
        # the asset pass do not both download the same oversized file.
        self._unusable: set[int] = set()
        # Which linkding bookmark owns which Karakeep bookmark this run.
        # linkding keeps `/path` and `/path/` apart and tolerates outright
        # duplicates; Karakeep folds them into one. Without this, the last
        # linkding bookmark of such a group would overwrite the others' title
        # and notes on every single run.
        self._claimed: dict[str, int] = {}

    # -- entry point ------------------------------------------------------

    def run(self) -> Stats:
        if self.opt.archive_mode not in ARCHIVE_MODES:
            raise SyncError(
                f"unknown archive mode {self.opt.archive_mode!r} "
                f"(expected one of {', '.join(ARCHIVE_MODES)})"
            )
        if self.opt.dry_run:
            log.info("DRY RUN - nothing will be written to Karakeep")

        processed = 0
        for archived in self._sections():
            log.info("--- %s bookmarks ---", "archived" if archived else "active")
            for bookmark in self.ld.bookmarks(
                archived=archived, modified_since=self.opt.modified_since
            ):
                if self.opt.limit is not None and processed >= self.opt.limit:
                    log.info("reached --limit %d, stopping", self.opt.limit)
                    return self.stats
                processed += 1
                self.stats.bookmarks_seen += 1
                try:
                    self._sync_bookmark(bookmark, archived=archived)
                except SyncError as exc:
                    msg = f"bookmark {bookmark.get('id')} ({bookmark.get('url')}): {exc}"
                    self.stats.errors.append(msg)
                    log.error("%s", msg)
                    if not self.opt.continue_on_error:
                        raise
        return self.stats

    def _sections(self) -> Iterable[bool]:
        if self.opt.include_active:
            yield False
        if self.opt.include_archived:
            yield True

    # -- bookmarks --------------------------------------------------------

    def _sync_bookmark(self, ld_bm: dict, *, archived: bool) -> None:
        ld_id = int(ld_bm["id"])
        url = ld_bm["url"]
        log.info("[%s] %s", ld_id, url)

        candidates = (
            self._candidate_assets(ld_id) if self.opt.archive_mode != "none" else []
        )
        newest_html = next((a for a in reversed(candidates) if _is_html(a)), None)
        if self.opt.archive_mode == "latest":
            candidates = [newest_html] if newest_html else candidates[-1:]

        kk_bm = self._resolve_target(ld_id, url)
        if kk_bm is not None and not self._claim(kk_bm["id"], ld_id):
            return

        seeded: Upload | None = None

        if kk_bm is None:
            kk_bm, seeded = self._create(
                ld_bm, archived=archived, newest_html=newest_html
            )
            if kk_bm is None:  # dry run
                return
            if not self._claim(kk_bm["id"], ld_id):
                return
        else:
            self._update_if_needed(kk_bm, ld_bm, archived=archived)

        kk_id = kk_bm["id"]
        self.state.record_bookmark(
            ld_id, kk_id, url, ld_bm.get("date_modified"), archived
        )

        if seeded is not None:
            self._record(ld_id, seeded, ASSET_PRECRAWLED)

        self._sync_tags(kk_id, kk_bm, ld_bm.get("tag_names") or [])

        if candidates:
            # Re-read so we act on what the server actually holds, including
            # anything an earlier interrupted run left behind.
            fresh = self.kk.get_bookmark(kk_id) or kk_bm
            self._sync_assets(ld_id, kk_id, fresh, candidates, newest_html)

    def _claim(self, kk_id: str, ld_id: int) -> bool:
        """Record who owns a Karakeep bookmark this run. False if taken."""
        owner = self._claimed.setdefault(kk_id, ld_id)
        if owner == ld_id:
            return True
        log.warning(
            "  Karakeep %s already belongs to linkding #%s this run; "
            "leaving it alone so the two do not overwrite each other",
            kk_id,
            owner,
        )
        self.stats.duplicates += 1
        return False

    def _resolve_target(self, ld_id: int, url: str) -> dict | None:
        """Find the Karakeep bookmark for this linkding bookmark, if it exists."""
        row = self.state.get_bookmark(ld_id)
        if row is not None:
            kk_bm = self.kk.get_bookmark(row["kk_id"])
            if kk_bm is not None:
                return kk_bm
            log.info("  known Karakeep bookmark %s is gone, re-creating", row["kk_id"])
            self.state.forget_bookmark(ld_id)

        found_id = self.kk.check_url(url)
        if found_id:
            kk_bm = self.kk.get_bookmark(found_id)
            if kk_bm is not None:
                log.info("  adopting existing Karakeep bookmark %s", found_id)
                self.stats.bookmarks_adopted += 1
                return kk_bm
        return None

    def _create(
        self, ld_bm: dict, *, archived: bool, newest_html: dict | None
    ) -> tuple[dict | None, Upload | None]:
        ld_id = int(ld_bm["id"])
        title = self._title(ld_bm)

        if self.opt.dry_run:
            log.info("  would create bookmark (archived=%s, title=%r)", archived, title)
            if newest_html is not None:
                log.info("  would seed it with archive ld#%s", newest_html["id"])
            return None, None

        # Handing Karakeep the archive up front means its crawler never fetches
        # the live URL: it parses title, description and reader content straight
        # out of the SingleFile capture. That also keeps dead links working.
        seeded = self._upload(ld_id, newest_html) if newest_html is not None else None

        body: dict[str, Any] = {
            "type": "link",
            "url": ld_bm["url"],
            "archived": archived,
            "source": BOOKMARK_SOURCE,
            # A bulk import should not crowd out interactive crawls.
            "crawlPriority": "low",
        }
        if title:
            body["title"] = title[:1000]
        note = self._note(ld_bm)
        if note:
            body["note"] = note
        if ld_bm.get("date_added"):
            body["createdAt"] = ld_bm["date_added"]
        if seeded is not None:
            body["precrawledArchiveId"] = seeded.kk_asset_id

        created = self.kk.create_bookmark(body)

        if created.get("alreadyExists"):
            # Karakeep found the URL under a form check-url did not match. It
            # returns the existing bookmark untouched and ignores the archive we
            # uploaded; the regular asset pass below re-attaches what is needed.
            log.info("  Karakeep already had this URL as %s", created.get("id"))
            self.stats.bookmarks_adopted += 1
            seeded = None
        else:
            self.stats.bookmarks_created += 1

        description = (ld_bm.get("description") or "").strip()
        if description:
            # Best effort: the crawler re-derives this from the archived HTML and
            # may overwrite it. The note above is the durable copy.
            try:
                self.kk.update_bookmark(created["id"], {"description": description})
            except SyncError as exc:
                log.debug("  could not set description: %s", exc)

        return (self.kk.get_bookmark(created["id"]) or created), seeded

    def _update_if_needed(self, kk_bm: dict, ld_bm: dict, *, archived: bool) -> None:
        patch: dict[str, Any] = {}

        if bool(kk_bm.get("archived")) != archived:
            patch["archived"] = archived

        title = self._title(ld_bm)
        if title and (kk_bm.get("title") or "") != title[:1000]:
            patch["title"] = title[:1000]

        note = self._note(ld_bm)
        if note and (kk_bm.get("note") or "") != note:
            patch["note"] = note

        if not patch:
            self.stats.bookmarks_unchanged += 1
            return

        if self.opt.dry_run:
            log.info("  would update %s", ", ".join(sorted(patch)))
            return

        self.kk.update_bookmark(kk_bm["id"], patch)
        kk_bm.update(patch)
        self.stats.bookmarks_updated += 1
        log.info("  updated %s", ", ".join(sorted(patch)))

    _title = staticmethod(mapping.ld_title)
    _note = staticmethod(mapping.ld_note)

    # -- tags -------------------------------------------------------------

    def _sync_tags(self, kk_id: str, kk_bm: dict, ld_tags: list[str]) -> None:
        """Attach tags Karakeep does not have yet.

        Additive only: tags added inside Karakeep (including AI-generated ones)
        are never removed.
        """
        if not ld_tags:
            return
        existing = {(t.get("name") or "").casefold() for t in kk_bm.get("tags") or []}
        missing = [t for t in ld_tags if t and t.casefold() not in existing]
        if not missing:
            return
        if self.opt.dry_run:
            log.info("  would attach tags: %s", ", ".join(missing))
            return
        self.kk.attach_tags(kk_id, missing)
        self.stats.tags_attached += len(missing)
        log.info("  attached tags: %s", ", ".join(missing))

    # -- assets -----------------------------------------------------------

    def _candidate_assets(self, ld_id: int) -> list[dict]:
        """linkding assets worth syncing, oldest first.

        Covers both of linkding's asset types - `upload` is what the SingleFile
        extension sends and what you attach by hand, `snapshot` is what linkding
        captures itself with the SingleFile CLI - and every file type Karakeep
        will accept, not just the HTML archives.
        """
        usable = []
        for asset in self.ld.assets(ld_id):
            if asset.get("status") != "complete":
                log.debug("  ignoring ld asset %s (status=%s)", asset.get("id"), asset.get("status"))
                continue
            if kk_asset_id_from_filename(asset.get("display_name")) is not None:
                # This one was mirrored here from Karakeep; sending it back
                # would duplicate it.
                log.debug("  ignoring ld asset %s (came from Karakeep)", asset.get("id"))
                continue
            content_type = _content_type(asset)
            if content_type not in SUPPORTED_CONTENT_TYPES:
                ld_asset_id = int(asset["id"])
                if ld_asset_id not in self._unusable:
                    reason = f"Karakeep does not accept {content_type or 'unknown type'}"
                    log.warning(
                        "  skipping ld asset %s (%s): %s",
                        ld_asset_id,
                        asset.get("display_name"),
                        reason,
                    )
                    self.state.record_skip(ld_asset_id, ld_id, reason)
                    self.stats.assets_skipped += 1
                    self._unusable.add(ld_asset_id)
                continue
            usable.append(asset)
        usable.sort(key=lambda a: (a.get("date_created") or "", a["id"]))
        return usable

    def _sync_assets(
        self,
        ld_id: int,
        kk_id: str,
        kk_bm: dict,
        candidates: list[dict],
        newest_html: dict | None,
    ) -> None:
        kk_assets = list(kk_bm.get("assets") or [])

        # The `_ld<id>` marker in the uploaded filename is what lets a re-run
        # tell "already synced" from "new version" with no local state at all.
        synced: dict[int, dict] = {}
        for asset in kk_assets:
            marker = ld_asset_id_from_filename(asset.get("fileName"))
            if marker is not None:
                synced[marker] = asset

        precrawled = next(
            (a for a in kk_assets if a.get("assetType") == ASSET_PRECRAWLED), None
        )
        precrawled_ld_id = (
            ld_asset_id_from_filename(precrawled.get("fileName")) if precrawled else None
        )

        for asset in candidates:
            ld_asset_id = int(asset["id"])
            if ld_asset_id in synced:
                log.debug("  archive ld#%s already in Karakeep", ld_asset_id)
                continue

            is_newest = newest_html is not None and ld_asset_id == int(newest_html["id"])
            asset_type = (
                ASSET_PRECRAWLED
                if (is_newest and precrawled is None)
                else ASSET_USER_UPLOADED
            )

            if self.opt.dry_run:
                log.info("  would upload archive ld#%s as %s", ld_asset_id, asset_type)
                continue

            upload = self._upload(ld_id, asset)
            if upload is None:
                continue
            self.kk.attach_asset(kk_id, upload.kk_asset_id, asset_type)
            self._record(ld_id, upload, asset_type)

            entry = {
                "id": upload.kk_asset_id,
                "assetType": asset_type,
                "fileName": upload.filename,
            }
            synced[ld_asset_id] = entry
            if asset_type == ASSET_PRECRAWLED:
                precrawled = entry
                precrawled_ld_id = ld_asset_id

        self._promote_newest(
            ld_id, kk_id, newest_html, candidates, synced, precrawled, precrawled_ld_id
        )

    def _upload(self, ld_id: int, asset: dict) -> Upload | None:
        """Download one linkding asset and push it to Karakeep (unattached)."""
        ld_asset_id = int(asset["id"])
        if ld_asset_id in self._unusable:
            return None
        content_type = _content_type(asset) or "text/html"
        filename = build_asset_filename(
            ld_asset_id,
            asset.get("display_name"),
            asset.get("date_created"),
            content_type,
        )
        max_bytes = int(self.opt.max_asset_mb * 1024 * 1024)

        with tempfile.TemporaryDirectory(prefix="ldkk-") as tmp:
            path = os.path.join(tmp, filename)
            size = self.ld.download_asset(ld_id, ld_asset_id, path)

            # linkding reports the on-disk (possibly gzipped) size, so only the
            # downloaded file tells us what Karakeep will actually receive.
            if size > max_bytes:
                reason = (
                    f"{human_size(size)} exceeds the {self.opt.max_asset_mb:g} MiB limit"
                )
                log.warning("  skipping %s: %s", filename, reason)
                self.state.record_skip(ld_asset_id, ld_id, reason)
                self.stats.assets_skipped += 1
                self._unusable.add(ld_asset_id)
                return None

            digest = sha256_file(path)
            uploaded = self.kk.upload_asset(path, filename, content_type)

        self.stats.assets_uploaded += 1
        self.stats.bytes_uploaded += size
        log.info("  uploaded %s (%s)", filename, human_size(size))
        return Upload(ld_asset_id, uploaded["assetId"], filename, size, digest)

    def _record(self, ld_id: int, upload: Upload, asset_type: str) -> None:
        self.state.record_asset(
            upload.ld_asset_id,
            ld_id,
            upload.kk_asset_id,
            asset_type,
            upload.filename,
            upload.size,
            upload.digest,
        )

    def _promote_newest(
        self,
        ld_id: int,
        kk_id: str,
        newest_html: dict | None,
        candidates: list[dict],
        synced: dict[int, dict],
        precrawled: dict | None,
        precrawled_ld_id: int | None,
    ) -> None:
        """Keep the newest SingleFile archive as the one Karakeep renders.

        Karakeep shows the `precrawledArchive` asset in its reader view. When a
        newer version turns up on a later run, the outgoing archive is copied
        back as a plain attachment first - a replace deletes the old asset - and
        only then swapped out.
        """
        if newest_html is None or precrawled is None or self.opt.dry_run:
            return
        newest_ld_id = int(newest_html["id"])
        if precrawled_ld_id == newest_ld_id:
            return
        newest_kk = synced.get(newest_ld_id)
        if newest_kk is None:
            return

        if precrawled_ld_id is None:
            log.warning(
                "  the rendered archive did not come from this sync; leaving it alone"
            )
            return

        outgoing = next(
            (a for a in candidates if int(a["id"]) == precrawled_ld_id), None
        )
        if outgoing is None:
            log.warning(
                "  previous archive ld#%s is no longer in linkding; not promoting "
                "so it is not lost",
                precrawled_ld_id,
            )
            return

        preserved = self._upload(ld_id, outgoing)
        if preserved is None:
            log.warning("  could not preserve the previous archive; skipping promotion")
            return
        self.kk.attach_asset(kk_id, preserved.kk_asset_id, ASSET_USER_UPLOADED)
        self._record(ld_id, preserved, ASSET_USER_UPLOADED)

        self.kk.replace_asset(kk_id, precrawled["id"], newest_kk["id"])
        self.state.set_asset_type(newest_ld_id, ASSET_PRECRAWLED)
        self.stats.assets_promoted += 1
        log.info("  promoted archive ld#%s to the rendered archive", newest_ld_id)
