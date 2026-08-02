"""Command line interface."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import DEFAULT_ENV_FILE, Config, load_config
from .karakeep import KarakeepClient
from .linkding import LinkdingClient
from .mirror import Mirror, MirrorOptions
from .state import State
from .sync import ARCHIVE_MODES, Syncer, SyncOptions
from .util import SyncError, log, setup_logging


def build_parser() -> argparse.ArgumentParser:
    # Shared options live on a parent parser so they are accepted on either side
    # of the subcommand: `ldkk --state x sync` and `ldkk sync --state x` both work.
    # Their default is SUPPRESS, otherwise the subparser would re-apply its own
    # defaults on top of whatever was already given before the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--env-file",
        default=argparse.SUPPRESS,
        help=f"path to the .env file (default: {DEFAULT_ENV_FILE})",
    )
    common.add_argument(
        "--state",
        default=argparse.SUPPRESS,
        help="path to the sync state database (default: LDKK_STATE_DB or state.sqlite3)",
    )
    common.add_argument(
        "--log-level",
        default=argparse.SUPPRESS,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="log verbosity (default: INFO)",
    )

    parser = argparse.ArgumentParser(
        prog="ldkk",
        parents=[common],
        description="Sync bookmarks, tags and SingleFile archives from linkding to Karakeep.",
    )
    parser.add_argument("--version", action="version", version=f"ldkk {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "check",
        parents=[common],
        help="verify both APIs are reachable and the tokens work",
    )
    sub.add_parser(
        "status", parents=[common], help="show what the local state database knows"
    )

    run = sub.add_parser("sync", parents=[common], help="run the sync")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would happen without writing to Karakeep",
    )
    run.add_argument(
        "--archive-mode",
        default="all",
        choices=list(ARCHIVE_MODES),
        help=(
            "all: every stored SingleFile version; latest: only the newest; "
            "none: bookmarks and tags only (default: all)"
        ),
    )
    run.add_argument(
        "--only",
        default="both",
        choices=["active", "archived", "both"],
        help="which linkding section to sync (default: both)",
    )
    run.add_argument(
        "--modified-since",
        metavar="ISO8601",
        help="only sync bookmarks modified since this timestamp, e.g. 2026-01-01T00:00:00Z",
    )
    run.add_argument(
        "--limit",
        type=int,
        metavar="N",
        help="stop after N bookmarks (useful for a first trial run)",
    )
    run.add_argument(
        "--max-asset-mb",
        type=float,
        help="skip archives larger than this (default: LDKK_MAX_ASSET_MB or 50)",
    )
    run.add_argument(
        "--fail-fast",
        action="store_true",
        help="abort on the first bookmark that fails instead of carrying on",
    )

    mirror = sub.add_parser(
        "mirror",
        parents=[common],
        help="two-way sync; run this once the one-way import is complete",
        description=(
            "Keep both sides in step: new bookmarks, metadata, tags and SingleFile "
            "archives travel in both directions. Fields edited on both sides since "
            "the last run are reported as conflicts and left alone; deletions are "
            "reported but never mirrored."
        ),
    )
    mirror.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would happen without writing to either side",
    )
    mirror.add_argument(
        "--max-new",
        type=int,
        default=50,
        metavar="N",
        help=(
            "refuse to run if more than N bookmarks would be newly created on "
            "either side (default: 50). Guards against mirroring before the "
            "initial `sync` import is done."
        ),
    )
    mirror.add_argument(
        "--no-archives",
        action="store_true",
        help="mirror bookmarks, metadata and tags only, no attached files",
    )
    mirror.add_argument(
        "--no-ai-tags",
        action="store_true",
        help=(
            "keep Karakeep's AI-generated tags out of linkding. They are also "
            "never removed then, whereas by default they merge like any other tag"
        ),
    )
    mirror.add_argument(
        "--summaries",
        action="store_true",
        help=(
            "append Karakeep's AI summary to the linkding note, behind a marker. "
            "linkding has no summary field; the block is managed by the sync and "
            "stays out of the note merge"
        ),
    )
    mirror.add_argument(
        "--max-asset-mb",
        type=float,
        help="skip archives larger than this (default: LDKK_MAX_ASSET_MB or 50)",
    )
    mirror.add_argument(
        "--fail-fast",
        action="store_true",
        help="abort on the first failure instead of carrying on",
    )
    return parser


def make_clients(cfg: Config) -> tuple[LinkdingClient, KarakeepClient]:
    linkding = LinkdingClient(
        cfg.linkding_url,
        cfg.linkding_token,
        timeout=cfg.timeout,
        verify_tls=cfg.verify_tls,
    )
    karakeep = KarakeepClient(
        cfg.karakeep_url,
        cfg.karakeep_token,
        timeout=cfg.timeout,
        verify_tls=cfg.verify_tls,
    )
    return linkding, karakeep


def cmd_check(cfg: Config) -> int:
    linkding, karakeep = make_clients(cfg)

    profile = linkding.ping()
    log.info("linkding OK  %s", cfg.linkding_url)
    log.info("  theme=%s  tag_search=%s", profile.get("theme"), profile.get("tag_search"))

    active = next(linkding.bookmarks(archived=False), None)
    archived = next(linkding.bookmarks(archived=True), None)
    log.info("  has active bookmarks: %s", "yes" if active else "no")
    log.info("  has archived bookmarks: %s", "yes" if archived else "no")

    me = karakeep.ping()
    log.info("karakeep OK  %s", cfg.karakeep_url)
    log.info("  user=%s (%s)", me.get("name"), me.get("email"))
    log.info(
        "archives larger than %.0f MiB will be skipped "
        "(must stay under Karakeep's MAX_ASSET_SIZE_MB)",
        cfg.max_asset_mb,
    )
    return 0


def cmd_status(cfg: Config, state_path: str) -> int:
    with State(state_path) as state:
        counts = state.counts()
        log.info("state database: %s", state_path)
        for key, value in counts.items():
            log.info("  %-15s %d", key, value)
        skipped = state.skipped()
        if skipped:
            log.info("skipped archives:")
            for row in skipped:
                log.info(
                    "  ld asset %s (bookmark %s): %s",
                    row["ld_asset_id"],
                    row["ld_bookmark_id"],
                    row["reason"],
                )
    return 0


def cmd_sync(cfg: Config, state_path: str, args: argparse.Namespace) -> int:
    linkding, karakeep = make_clients(cfg)
    options = SyncOptions(
        archive_mode=args.archive_mode,
        include_active=args.only in ("active", "both"),
        include_archived=args.only in ("archived", "both"),
        modified_since=args.modified_since,
        limit=args.limit,
        dry_run=args.dry_run,
        max_asset_mb=args.max_asset_mb or cfg.max_asset_mb,
        continue_on_error=not args.fail_fast,
    )

    with State(state_path) as state:
        syncer = Syncer(linkding, karakeep, state, options)
        try:
            stats = syncer.run()
        except KeyboardInterrupt:
            log.warning("interrupted - progress so far is saved, just run sync again")
            log.info("partial result:\n%s", syncer.stats.render())
            return 130

    log.info("done:\n%s", stats.render())
    if stats.errors:
        log.warning("%d bookmark(s) failed:", len(stats.errors))
        for msg in stats.errors[:20]:
            log.warning("  %s", msg)
        if len(stats.errors) > 20:
            log.warning("  ... and %d more", len(stats.errors) - 20)
        return 1
    return 0


def cmd_mirror(cfg: Config, state_path: str, args: argparse.Namespace) -> int:
    linkding, karakeep = make_clients(cfg)
    options = MirrorOptions(
        dry_run=args.dry_run,
        max_asset_mb=args.max_asset_mb or cfg.max_asset_mb,
        mirror_archives=not args.no_archives,
        include_ai_tags=not args.no_ai_tags,
        sync_summaries=args.summaries,
        max_new=args.max_new,
        continue_on_error=not args.fail_fast,
    )

    with State(state_path) as state:
        mirror = Mirror(linkding, karakeep, state, options)
        try:
            stats = mirror.run()
        except KeyboardInterrupt:
            log.warning("interrupted - progress so far is saved, just run mirror again")
            return 130

    log.info("done:\n%s", stats.render())

    for title, entries in (
        ("conflicts - left untouched on both sides", stats.conflicts),
        ("deleted in linkding - kept in Karakeep", stats.deleted_in_linkding),
        ("deleted in Karakeep - kept in linkding", stats.deleted_in_karakeep),
        ("skipped", stats.skipped),
    ):
        if not entries:
            continue
        log.warning("%s (%d):", title, len(entries))
        for entry in entries[:20]:
            log.warning("  %s", entry)
        if len(entries) > 20:
            log.warning("  ... and %d more", len(entries) - 20)

    if stats.errors:
        log.warning("%d failure(s):", len(stats.errors))
        for msg in stats.errors[:20]:
            log.warning("  %s", msg)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(getattr(args, "log_level", "INFO"))

    try:
        cfg = load_config(getattr(args, "env_file", DEFAULT_ENV_FILE))
        state_path = getattr(args, "state", None) or cfg.state_db

        if args.command == "check":
            return cmd_check(cfg)
        if args.command == "status":
            return cmd_status(cfg, state_path)
        if args.command == "sync":
            return cmd_sync(cfg, state_path, args)
        if args.command == "mirror":
            return cmd_mirror(cfg, state_path, args)
    except SyncError as exc:
        log.error("%s", exc)
        return 2
    except KeyboardInterrupt:
        return 130

    return 2


if __name__ == "__main__":
    sys.exit(main())
