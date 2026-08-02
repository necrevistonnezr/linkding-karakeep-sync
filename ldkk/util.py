"""Shared helpers: logging, retries, filename handling."""

from __future__ import annotations

import hashlib
import logging
import os
import random
import re
import time
from typing import Any, Callable, TypeVar

log = logging.getLogger("ldkk")

T = TypeVar("T")

# Karakeep replaces every byte outside 0x20-0x7E in an uploaded filename with
# "_", so we only ever build ASCII names and keep the mapping reversible.
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")

# Every file we upload carries the id it had on the other side, which is what
# makes a re-run able to tell "already synced" from "new version" without any
# local state - and what stops a mirrored archive from being sent back where it
# came from.
#   linkding -> Karakeep : 2024-03-15_example-article_ld1234.html
#   Karakeep -> linkding : kk_9e800bd5-...-30364235b35c__example-article.html
_LD_MARKER = re.compile(r"_ld(\d+)(?:\.[^.]*)?$")
# Non-greedy up to the first "__": Karakeep asset ids never contain one, so the
# id can be recovered even when the readable part does.
_KK_MARKER = re.compile(r"^kk_(.+?)__")


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    # requests/urllib3 are chatty at DEBUG and drown out our own output.
    logging.getLogger("urllib3").setLevel(logging.WARNING)


class SyncError(Exception):
    """Fatal, non-retryable problem."""


class RetryableError(Exception):
    """Transient problem; the caller should back off and try again."""


def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 4,
    base_delay: float = 1.0,
    what: str = "request",
) -> T:
    """Run `fn`, retrying `RetryableError` with exponential backoff + jitter."""
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except RetryableError as exc:
            last = exc
            if attempt == attempts:
                break
            delay = base_delay * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            log.warning(
                "%s failed (attempt %d/%d): %s - retrying in %.1fs",
                what,
                attempt,
                attempts,
                exc,
                delay,
            )
            time.sleep(delay)
    raise SyncError(f"{what} failed after {attempts} attempts: {last}") from last


def sha256_file(path: str, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def human_size(num: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(num) < 1024.0:
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024.0
    return f"{num:.1f} TiB"


EXTENSION_BY_CONTENT_TYPE = {
    "text/html": ".html",
    "application/pdf": ".pdf",
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
}


def build_asset_filename(
    ld_asset_id: int,
    display_name: str | None,
    date_created: str | None,
    content_type: str | None,
) -> str:
    """Build a stable, ASCII-only, human-readable upload filename.

    The date comes first so the attachment list in Karakeep sorts and reads
    chronologically; the `_ld<id>` suffix is the reconciliation key.
    """
    date = _UNSAFE.sub("-", (date_created or "")[:10]) or "unknown-date"

    # The extension follows the content type, never the display name: linkding
    # labels its own captures "HTML snapshot from 01.08.2026", and splitext
    # would happily read that trailing year as the extension.
    ext = EXTENSION_BY_CONTENT_TYPE.get((content_type or "").split(";")[0].strip(), "")

    stem = display_name or ""
    if ext and stem.lower().endswith(ext):
        stem = stem[: -len(ext)]
    if not ext:
        _, raw_ext = os.path.splitext(stem)
        ext = _UNSAFE.sub("", raw_ext.lower()) or ".bin"
        if raw_ext:
            stem = stem[: -len(raw_ext)]

    stem = _UNSAFE.sub("-", stem).strip("-._")[:60] or "archive"
    return f"{date}_{stem}_ld{ld_asset_id}{ext}"


def build_mirrored_filename(
    kk_asset_id: str, file_name: str | None, content_type: str | None
) -> str:
    """Name for an archive going the other way, Karakeep -> linkding.

    linkding stores the uploaded filename verbatim as the asset's display name,
    so the embedded Karakeep asset id survives the round trip.
    """
    ext = EXTENSION_BY_CONTENT_TYPE.get((content_type or "").split(";")[0].strip(), "")

    stem = file_name or ""
    if ext and stem.lower().endswith(ext):
        stem = stem[: -len(ext)]
    if not ext:
        _, raw_ext = os.path.splitext(stem)
        ext = _UNSAFE.sub("", raw_ext.lower()) or ".bin"
        if raw_ext:
            stem = stem[: -len(raw_ext)]

    stem = _UNSAFE.sub("-", stem).strip("-._")[:60] or "archive"
    marker = _UNSAFE.sub("-", kk_asset_id)
    return f"kk_{marker}__{stem}{ext}"


def ld_asset_id_from_filename(filename: str | None) -> int | None:
    """Recover the linkding asset id from a filename built above."""
    if not filename:
        return None
    match = _LD_MARKER.search(filename)
    return int(match.group(1)) if match else None


def kk_asset_id_from_filename(filename: str | None) -> str | None:
    """Recover the Karakeep asset id from a mirrored filename."""
    if not filename:
        return None
    match = _KK_MARKER.match(filename)
    return match.group(1) if match else None


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}
