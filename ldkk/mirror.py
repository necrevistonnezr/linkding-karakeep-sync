"""Two-way mirror between linkding and Karakeep.

Complements the one-way import in `sync.py`, which is what gets everything
across in the first place. Run this afterwards to keep both sides in step:
new bookmarks, metadata, tags and SingleFile archives travel in both
directions.

Two things it deliberately never does: apply a change when both sides edited
the same field since the last run, and delete anything. Both are reported at
the end and left to the user.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from typing import Any

from . import mapping
from .karakeep import ASSET_PRECRAWLED, KarakeepClient
from .linkding import LinkdingClient
from .merge import Decision, merge_field, merge_tags
from .state import State
from .sync import Syncer, SyncOptions, _is_html
from .util import (
    SyncError,
    build_mirrored_filename,
    human_size,
    kk_asset_id_from_filename,
    ld_asset_id_from_filename,
    log,
)

# Only Karakeep's precrawled archives travel back: those are the SingleFile
# captures. Screenshots, banner images and the crawler's own HTML extraction
# are Karakeep-internal artefacts with no counterpart in linkding.
MIRRORED_BACK_ASSET_TYPES = {ASSET_PRECRAWLED}


def _shared_target(ld_id: int, url: str, owner: int) -> str:
    return (
        f"linkding #{ld_id} ({url}) shares a Karakeep bookmark with #{owner}; "
        f"only #{owner} is mirrored"
    )


@dataclass
class MirrorStats:
    pairs: int = 0
    created_in_karakeep: int = 0
    created_in_linkding: int = 0
    updated_in_karakeep: int = 0
    updated_in_linkding: int = 0
    archives_to_karakeep: int = 0
    archives_to_linkding: int = 0
    legacy_notes_repaired: int = 0
    conflicts: list[str] = field(default_factory=list)
    deleted_in_linkding: list[str] = field(default_factory=list)
    deleted_in_karakeep: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def render(self) -> str:
        return "\n".join(
            [
                f"  pairs in sync         : {self.pairs}",
                f"  created in Karakeep   : {self.created_in_karakeep}",
                f"  created in linkding   : {self.created_in_linkding}",
                f"  updated in Karakeep   : {self.updated_in_karakeep}",
                f"  updated in linkding   : {self.updated_in_linkding}",
                f"  archives -> Karakeep  : {self.archives_to_karakeep}",
                f"  archives -> linkding  : {self.archives_to_linkding}",
                f"  legacy notes repaired : {self.legacy_notes_repaired}",
                f"  conflicts (untouched) : {len(self.conflicts)}",
                f"  deleted in linkding   : {len(self.deleted_in_linkding)}",
                f"  deleted in Karakeep   : {len(self.deleted_in_karakeep)}",
                f"  skipped               : {len(self.skipped)}",
                f"  errors                : {len(self.errors)}",
            ]
        )


@dataclass
class MirrorOptions:
    dry_run: bool = False
    max_asset_mb: float = 50.0
    mirror_archives: bool = True
    # Karakeep's AI tags travel to linkding by default. Turning this off keeps
    # linkding free of them - and also stops the mirror from ever removing one.
    include_ai_tags: bool = True
    # Karakeep's AI summary has no counterpart in linkding, so it is appended to
    # the note behind a marker rather than merged into it. Off by default: it
    # writes text into a field the user owns.
    sync_summaries: bool = False
    # Creating bookmarks in bulk cannot be undone in one step, so a run that
    # would create an unexpected number of them stops and asks first.
    max_new: int = 50
    continue_on_error: bool = True


class Mirror:
    def __init__(
        self,
        linkding: LinkdingClient,
        karakeep: KarakeepClient,
        state: State,
        options: MirrorOptions,
    ) -> None:
        self.ld = linkding
        self.kk = karakeep
        self.state = state
        self.opt = options
        self.stats = MirrorStats()
        # linkding bookmarks that share a Karakeep counterpart with another one.
        # Neither mirrored nor re-created, or they would fight over the target.
        self.ambiguous: set[int] = set()
        self._importer = Syncer(
            linkding,
            karakeep,
            state,
            SyncOptions(
                dry_run=options.dry_run,
                max_asset_mb=options.max_asset_mb,
                archive_mode="all" if options.mirror_archives else "none",
            ),
        )

    # -- entry point ------------------------------------------------------

    def run(self) -> MirrorStats:
        if self.opt.dry_run:
            log.info("DRY RUN - neither side will be written to")

        log.info("reading both sides ...")
        ld_bookmarks = self._read_linkding()
        kk_bookmarks = self._read_karakeep()
        log.info(
            "linkding: %d bookmarks, Karakeep: %d link bookmarks",
            len(ld_bookmarks),
            len(kk_bookmarks),
        )

        pairs = self._pair(ld_bookmarks, kk_bookmarks)
        self._report_deletions(ld_bookmarks, kk_bookmarks)

        paired_ld = {p[0] for p in pairs}
        new_in_karakeep = [
            b
            for lid, b in ld_bookmarks.items()
            if lid not in paired_ld and lid not in self.ambiguous
        ]
        new_in_linkding = [
            b for kid, b in kk_bookmarks.items() if kid not in {p[1] for p in pairs}
        ]
        self._guard_bulk_creation(len(new_in_karakeep), len(new_in_linkding))

        for ld_id, kk_id in pairs:
            try:
                self._mirror_pair(ld_bookmarks[ld_id], kk_bookmarks[kk_id])
            except SyncError as exc:
                self._record_error(f"pair ld#{ld_id}/{kk_id}: {exc}")

        # Karakeep folds URLs that linkding keeps apart, so two of these can
        # still collide on the way in - the first one to be created wins.
        # Seeded with the URLs already spoken for, so a new bookmark cannot
        # slip in and take over a target that is part of an existing pair.
        created_urls: dict[str, int] = {
            self._normalise(ld_bookmarks[lid]["url"]): lid for lid in paired_ld
        }
        # Backstop for any path that reaches the importer directly.
        self._importer._claimed = {kk_id: ld_id for ld_id, kk_id in pairs}
        for ld_bm in sorted(new_in_karakeep, key=lambda b: int(b["id"])):
            ld_id = int(ld_bm["id"])
            key = self._normalise(ld_bm["url"])
            if key in created_urls:
                self.ambiguous.add(ld_id)
                self.stats.skipped.append(
                    _shared_target(ld_id, ld_bm["url"], created_urls[key])
                )
                continue
            try:
                self._create_in_karakeep(ld_bm)
                created_urls[key] = ld_id
            except SyncError as exc:
                self._record_error(f"linkding #{ld_id}: {exc}")

        for kk_bm in new_in_linkding:
            try:
                self._create_in_linkding(kk_bm)
            except SyncError as exc:
                self._record_error(f"karakeep {kk_bm['id']}: {exc}")

        return self.stats

    def _record_error(self, message: str) -> None:
        self.stats.errors.append(message)
        log.error("%s", message)
        if not self.opt.continue_on_error:
            raise SyncError(message)

    # -- reading ----------------------------------------------------------

    def _read_linkding(self) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for archived in (False, True):
            for bookmark in self.ld.bookmarks(archived=archived):
                bookmark["is_archived"] = archived
                out[int(bookmark["id"])] = bookmark
        return out

    def _read_karakeep(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for archived in (False, True):
            for bookmark in self.kk.bookmarks(archived=archived):
                # Anything with an address is fair game, not just type `link`:
                # Karakeep converts a bookmark to type `asset` when the URL
                # turns out to be a PDF or an image, and dropping those here
                # would make an existing bookmark look deleted and get
                # re-created on the next run.
                if not mapping.kk_url(bookmark):
                    self.stats.skipped.append(
                        f"karakeep {bookmark['id']}: no URL "
                        f"(type {(bookmark.get('content') or {}).get('type')}), "
                        "nothing to match a linkding bookmark on"
                    )
                    continue
                out[bookmark["id"]] = bookmark
        return out

    # -- pairing ----------------------------------------------------------

    def _pair(
        self, ld_bookmarks: dict[int, dict], kk_bookmarks: dict[str, dict]
    ) -> list[tuple[int, str]]:
        """Match the two sides up one-to-one: known pairs first, then by URL.

        Several linkding bookmarks can legitimately end up pointing at the same
        Karakeep one - linkding keeps `/path` and `/path/` apart (and tolerates
        outright duplicates) while Karakeep folds them together. Mirroring more
        than one source into the same target would write them over each other
        on every run, so only the first is paired and the rest are reported.
        """
        pairs: list[tuple[int, str]] = []
        taken_kk: set[str] = set()
        claimed_by: dict[str, int] = {}

        for row in sorted(self.state.all_bookmarks(), key=lambda r: int(r["ld_id"])):
            ld_id, kk_id = int(row["ld_id"]), row["kk_id"]
            if ld_id not in ld_bookmarks or kk_id not in kk_bookmarks:
                continue
            if kk_id in taken_kk:
                self.ambiguous.add(ld_id)
                self.stats.skipped.append(
                    _shared_target(ld_id, ld_bookmarks[ld_id]["url"], claimed_by[kk_id])
                )
                continue
            pairs.append((ld_id, kk_id))
            taken_kk.add(kk_id)
            claimed_by[kk_id] = ld_id

        paired_ld = {p[0] for p in pairs}
        by_url = {
            self._normalise(mapping.kk_url(b)): kid
            for kid, b in kk_bookmarks.items()
            if kid not in taken_kk
        }
        for ld_id, ld_bm in sorted(ld_bookmarks.items()):
            if ld_id in paired_ld or ld_id in self.ambiguous:
                continue
            kk_id = by_url.get(self._normalise(ld_bm["url"]))
            if kk_id and kk_id in taken_kk:
                self.ambiguous.add(ld_id)
                self.stats.skipped.append(
                    _shared_target(ld_id, ld_bm["url"], claimed_by[kk_id])
                )
            elif kk_id:
                pairs.append((ld_id, kk_id))
                taken_kk.add(kk_id)
                claimed_by[kk_id] = ld_id
                self.state.record_bookmark(
                    ld_id,
                    kk_id,
                    ld_bm["url"],
                    ld_bm.get("date_modified"),
                    mapping.ld_archived(ld_bm),
                )

        self.stats.pairs = len(pairs)
        return pairs

    @staticmethod
    def _normalise(url: str) -> str:
        return url.split("#")[0].rstrip("/").casefold()

    def _report_deletions(
        self, ld_bookmarks: dict[int, dict], kk_bookmarks: dict[str, dict]
    ) -> None:
        for row in self.state.all_bookmarks():
            ld_id, kk_id = int(row["ld_id"]), row["kk_id"]
            if ld_id not in ld_bookmarks and kk_id in kk_bookmarks:
                self.stats.deleted_in_linkding.append(
                    f"linkding #{ld_id} is gone; Karakeep {kk_id} ({row['url']}) kept"
                )
            elif kk_id not in kk_bookmarks and ld_id in ld_bookmarks:
                self.stats.deleted_in_karakeep.append(
                    f"Karakeep {kk_id} is gone; linkding #{ld_id} ({row['url']}) kept"
                )

    def _guard_bulk_creation(self, to_karakeep: int, to_linkding: int) -> None:
        biggest = max(to_karakeep, to_linkding)
        if biggest <= self.opt.max_new or self.opt.dry_run:
            return
        raise SyncError(
            f"this run would create {to_karakeep} bookmark(s) in Karakeep and "
            f"{to_linkding} in linkding, which is more than --max-new "
            f"({self.opt.max_new}). Check with --dry-run first; if that is "
            f"right, re-run with --max-new {biggest}. Use `ldkk sync` for the "
            "initial one-way import."
        )

    # -- one pair ---------------------------------------------------------

    def _mirror_pair(self, ld_bm: dict, kk_bm: dict) -> None:
        ld_id, kk_id = int(ld_bm["id"]), kk_bm["id"]
        base = self.state.get_baseline(ld_id)

        ld_values = {
            "title": mapping.ld_title(ld_bm),
            "note": mapping.ld_note(ld_bm),
            "archived": mapping.ld_archived(ld_bm),
        }
        kk_values = {
            "title": mapping.kk_title(kk_bm),
            "note": mapping.kk_note(kk_bm),
            "archived": mapping.kk_archived(kk_bm),
        }

        # A note the old one-way importer folded together is not a user edit.
        # Treat it as agreeing with linkding and queue the repair. Matching the
        # bookmark's own crawled description as well catches the cases where
        # the folded text came from a duplicate linkding bookmark pointing at
        # the same Karakeep one - nobody types a note that is byte-identical to
        # the site's own summary.
        repair_note = (
            base is None
            and kk_values["note"]
            and kk_values["note"] != ld_values["note"]
            and kk_values["note"]
            in (mapping.legacy_folded_note(ld_bm), mapping.kk_description(kk_bm))
        )
        if repair_note:
            kk_values["note"] = ld_values["note"]

        ld_patch: dict[str, Any] = {}
        kk_patch: dict[str, Any] = {}
        agreed: dict[str, Any] = {}
        conflicted = False

        for name in ("title", "note", "archived"):
            result = merge_field(
                None if base is None else base[name],
                ld_values[name],
                kk_values[name],
                # A blank flag means "not archived", not "unset".
                empty_is_absent=name != "archived",
            )
            if result.decision is Decision.CONFLICT:
                conflicted = True
                self.stats.conflicts.append(
                    f"{name} differs on both sides - ld#{ld_id} "
                    f"{ld_values[name]!r} vs karakeep {kk_id} {kk_values[name]!r}"
                )
                agreed[name] = ld_values[name]
                continue
            agreed[name] = result.value
            if result.decision is Decision.WRITE_KARAKEEP:
                kk_patch[name] = result.value
            elif result.decision is Decision.WRITE_LINKDING:
                ld_patch[name] = result.value

        if repair_note:
            kk_patch["note"] = ld_values["note"]
            self.stats.legacy_notes_repaired += 1
            # Move the text to the field it belongs in rather than dropping it
            # from Karakeep: a handful of these have no crawled description, so
            # clearing the note alone would make them vanish on this side.
            if not mapping.kk_description(kk_bm) and mapping.ld_description(ld_bm):
                kk_patch["description"] = mapping.ld_description(ld_bm)

        # The summary rides along at the end of linkding's note, so the note it
        # should end up with depends on both the merge result and the summary.
        ld_patch.pop("note", None)
        desired_notes = mapping.compose_notes(
            agreed["note"],
            mapping.kk_summary(kk_bm) if self.opt.sync_summaries else "",
        )
        notes_differ = desired_notes != mapping.ld_notes_raw(ld_bm)

        ld_tags = mapping.ld_tags(ld_bm)
        kk_tags = mapping.kk_tags(kk_bm, include_ai=self.opt.include_ai_tags)
        target_tags = merge_tags(None if base is None else base["tags"], ld_tags, kk_tags)
        agreed["tags"] = target_tags

        if self.opt.dry_run:
            if notes_differ:
                ld_patch["notes"] = desired_notes
            self._log_plan(ld_id, kk_id, ld_patch, kk_patch, ld_tags, kk_tags, target_tags)
            if kk_patch or not mapping.same_tags(target_tags, kk_tags):
                self.stats.updated_in_karakeep += 1
            if ld_patch or not mapping.same_tags(target_tags, ld_tags):
                self.stats.updated_in_linkding += 1
            return

        if kk_patch:
            self.kk.update_bookmark(kk_id, kk_patch)
            self.stats.updated_in_karakeep += 1
            log.info("[ld#%s] -> Karakeep: %s", ld_id, ", ".join(sorted(kk_patch)))
        if notes_differ:
            ld_patch["notes"] = desired_notes
        if ld_patch:
            self._write_linkding(ld_id, ld_patch)
            self.stats.updated_in_linkding += 1
            log.info("[ld#%s] <- Karakeep: %s", ld_id, ", ".join(sorted(ld_patch)))

        self._apply_tags(ld_id, kk_id, kk_bm, ld_tags, kk_tags, target_tags)

        if self.opt.mirror_archives:
            self._mirror_archives(ld_id, kk_id, kk_bm)

        # A conflicting field keeps its old baseline, so the conflict is still
        # reported next run instead of being silently accepted.
        if conflicted:
            self.state.clear_baseline(ld_id)
        else:
            self.state.record_baseline(
                ld_id,
                agreed["title"],
                agreed["note"],
                bool(agreed["archived"]),
                agreed["tags"],
            )

    def _log_plan(
        self,
        ld_id: int,
        kk_id: str,
        ld_patch: dict,
        kk_patch: dict,
        ld_tags: set[str],
        kk_tags: set[str],
        target: set[str],
    ) -> None:
        for name in sorted(kk_patch):
            log.info("[ld#%s] would write %s to Karakeep", ld_id, name)
        for name in sorted(ld_patch):
            log.info("[ld#%s] would write %s to linkding", ld_id, name)
        if not mapping.same_tags(target, ld_tags):
            log.info("[ld#%s] would set linkding tags to %s", ld_id, sorted(target))
        if not mapping.same_tags(target, kk_tags):
            log.info("[ld#%s] would set Karakeep tags to %s", ld_id, sorted(target))

    def _write_linkding(self, ld_id: int, patch: dict) -> None:
        body: dict[str, Any] = {}
        if "title" in patch:
            body["title"] = patch["title"][: mapping.MAX_TITLE]
        if "notes" in patch:
            body["notes"] = patch["notes"]
        if body:
            self.ld.update_bookmark(ld_id, body)
        if "archived" in patch:
            # linkding has dedicated endpoints for this rather than a field.
            self.ld.set_archived(ld_id, bool(patch["archived"]))

    def _apply_tags(
        self,
        ld_id: int,
        kk_id: str,
        kk_bm: dict,
        ld_tags: set[str],
        kk_tags: set[str],
        target: set[str],
    ) -> None:
        if not mapping.same_tags(target, ld_tags):
            # PATCH replaces the whole set, which is exactly what the merge result is.
            self.ld.update_bookmark(ld_id, {"tag_names": sorted(target)})
            self.stats.updated_in_linkding += 1
            log.info("[ld#%s] linkding tags -> %s", ld_id, sorted(target))

        if not mapping.same_tags(target, kk_tags):
            folded = {t.casefold() for t in target}
            missing = [t for t in target if t.casefold() not in {k.casefold() for k in kk_tags}]
            surplus = [t for t in kk_tags if t.casefold() not in folded]
            if missing:
                self.kk.attach_tags(kk_id, missing)
            if surplus:
                # AI-attached tags are not in `kk_tags` and stay untouched.
                self.kk.detach_tags(kk_id, surplus)
            self.stats.updated_in_karakeep += 1
            log.info("[ld#%s] Karakeep tags +%s -%s", ld_id, missing, surplus)

    # -- creating ---------------------------------------------------------

    def _create_in_karakeep(self, ld_bm: dict) -> None:
        archived = mapping.ld_archived(ld_bm)
        if self.opt.dry_run:
            log.info(
                "[ld#%s] would create in Karakeep: %s", ld_bm["id"], ld_bm["url"]
            )
            self.stats.created_in_karakeep += 1
            return
        # The importer already knows how to seed the archive and attach tags.
        self._importer._sync_bookmark(ld_bm, archived=archived)
        self.stats.created_in_karakeep += 1
        self._seed_baseline_from_linkding(ld_bm)

    def _seed_baseline_from_linkding(self, ld_bm: dict) -> None:
        ld_id = int(ld_bm["id"])
        if self.state.get_bookmark(ld_id) is None:
            return
        self.state.record_baseline(
            ld_id,
            mapping.ld_title(ld_bm),
            mapping.ld_note(ld_bm),
            mapping.ld_archived(ld_bm),
            mapping.ld_tags(ld_bm),
        )

    def _create_in_linkding(self, kk_bm: dict) -> None:
        url = mapping.kk_url(kk_bm)
        if not url:
            self.stats.skipped.append(f"karakeep {kk_bm['id']}: no URL")
            return

        # A Karakeep-only bookmark often has just the crawled title, and a new
        # linkding bookmark is better off with that than with nothing.
        title = mapping.kk_best_title(kk_bm)
        note = mapping.kk_note(kk_bm)
        tags = mapping.kk_tags(kk_bm, include_ai=self.opt.include_ai_tags)
        archived = mapping.kk_archived(kk_bm)

        if self.opt.dry_run:
            log.info("[kk %s] would create in linkding: %s", kk_bm["id"], url)
            self.stats.created_in_linkding += 1
            return

        existing = self.ld.check_url(url)
        if existing:
            log.info("[kk %s] linkding already had %s", kk_bm["id"], url)
            ld_bm = existing
        else:
            body: dict[str, Any] = {
                "url": url,
                "is_archived": archived,
                "tag_names": sorted(tags),
            }
            if title:
                body["title"] = title[: mapping.MAX_TITLE]
            notes = mapping.compose_notes(
                note, mapping.kk_summary(kk_bm) if self.opt.sync_summaries else ""
            )
            if notes:
                body["notes"] = notes
            description = ((kk_bm.get("content") or {}).get("description") or "").strip()
            if description:
                body["description"] = description
            ld_bm = self.ld.create_bookmark(body)
            self.stats.created_in_linkding += 1
            log.info("[kk %s] created linkding #%s", kk_bm["id"], ld_bm["id"])

        ld_id = int(ld_bm["id"])
        self.state.record_bookmark(
            ld_id, kk_bm["id"], url, ld_bm.get("date_modified"), archived
        )

        if self.opt.mirror_archives:
            self._mirror_archives(ld_id, kk_bm["id"], kk_bm)

        self.state.record_baseline(ld_id, title, note, archived, tags)

    # -- archives ---------------------------------------------------------

    def _mirror_archives(self, ld_id: int, kk_id: str, kk_bm: dict) -> None:
        self._archives_to_karakeep(ld_id, kk_id, kk_bm)
        self._archives_to_linkding(ld_id, kk_id, kk_bm)

    def _archives_to_karakeep(self, ld_id: int, kk_id: str, kk_bm: dict) -> None:
        """Hand the importer anything linkding has that Karakeep does not."""
        candidates = self._importer._candidate_assets(ld_id)
        if not candidates:
            return
        newest = next((a for a in reversed(candidates) if _is_html(a)), None)
        before = self._importer.stats.assets_uploaded
        fresh = self.kk.get_bookmark(kk_id) or kk_bm
        self._importer._sync_assets(ld_id, kk_id, fresh, candidates, newest)
        self.stats.archives_to_karakeep += (
            self._importer.stats.assets_uploaded - before
        )

    def _archives_to_linkding(self, ld_id: int, kk_id: str, kk_bm: dict) -> None:
        """Copy Karakeep-only SingleFile archives into linkding."""
        fresh = self.kk.get_bookmark(kk_id) or kk_bm
        already = {
            kk_asset_id_from_filename(a.get("display_name"))
            for a in self.ld.assets(ld_id)
        }
        already.discard(None)

        for asset in fresh.get("assets") or []:
            if asset.get("assetType") not in MIRRORED_BACK_ASSET_TYPES:
                continue
            if ld_asset_id_from_filename(asset.get("fileName")) is not None:
                continue  # this one came from linkding in the first place
            if asset["id"] in already:
                continue

            filename = build_mirrored_filename(
                asset["id"], asset.get("fileName"), "text/html"
            )
            if self.opt.dry_run:
                log.info("[ld#%s] would copy archive %s to linkding", ld_id, filename)
                continue

            with tempfile.TemporaryDirectory(prefix="ldkk-") as tmp:
                path = os.path.join(tmp, filename)
                size = self.kk.download_asset(asset["id"], path)
                if size > int(self.opt.max_asset_mb * 1024 * 1024):
                    self.stats.skipped.append(
                        f"karakeep asset {asset['id']}: {human_size(size)} too large"
                    )
                    continue
                self.ld.upload_asset(ld_id, path, filename, "text/html")

            self.stats.archives_to_linkding += 1
            log.info("[ld#%s] <- archive %s (%s)", ld_id, filename, human_size(size))
