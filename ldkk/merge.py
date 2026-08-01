"""Three-way merge against the last agreed-on state.

Timestamps cannot decide who changed a field: Karakeep's crawler rewrites
bookmark rows on its own, and linkding bumps `date_modified` whenever an asset
is uploaded. So the mirror remembers the values it last saw both sides agree on
and compares against those instead.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any


class Decision(enum.Enum):
    NOTHING = "nothing"
    WRITE_KARAKEEP = "write_karakeep"
    WRITE_LINKDING = "write_linkding"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class FieldMerge:
    decision: Decision
    value: Any = None

    @property
    def writes(self) -> bool:
        return self.decision in (Decision.WRITE_KARAKEEP, Decision.WRITE_LINKDING)


def merge_field(
    base: Any, linkding: Any, karakeep: Any, *, empty_is_absent: bool = False
) -> FieldMerge:
    """Decide what to do with one scalar field.

    With no baseline (a pair being mirrored for the first time) differing values
    are a conflict rather than a guess - neither side is known to be newer.

    `empty_is_absent` marks fields where a blank value means "nothing here"
    rather than a deliberate choice, which is true of text but not of flags.
    On first contact the filled side then wins, because taking it cannot lose
    anything. Once a baseline exists a cleared field is a real edit and merges
    like any other value.
    """
    if linkding == karakeep:
        return FieldMerge(Decision.NOTHING, linkding)
    if base is None:
        if empty_is_absent and not linkding:
            return FieldMerge(Decision.WRITE_LINKDING, karakeep)
        if empty_is_absent and not karakeep:
            return FieldMerge(Decision.WRITE_KARAKEEP, linkding)
        return FieldMerge(Decision.CONFLICT)
    if linkding == base:
        return FieldMerge(Decision.WRITE_LINKDING, karakeep)
    if karakeep == base:
        return FieldMerge(Decision.WRITE_KARAKEEP, linkding)
    return FieldMerge(Decision.CONFLICT)


def merge_tags(
    base: set[str] | None, linkding: set[str], karakeep: set[str]
) -> set[str]:
    """Merge tag sets, honouring additions and removals from both sides.

    Never conflicts: relative to a common ancestor a single tag can only be
    added or removed, not both. Without a baseline the union is taken, which is
    the only choice that cannot lose a tag.
    """
    if base is None:
        return _dedupe(linkding | karakeep)

    added = (linkding - base) | (karakeep - base)
    removed = (base - linkding) | (base - karakeep)
    return _dedupe((base | added) - removed)


def _dedupe(tags: set[str]) -> set[str]:
    """Collapse case-variants, keeping the first spelling seen."""
    seen: dict[str, str] = {}
    for tag in sorted(tags):
        seen.setdefault(tag.casefold(), tag)
    return set(seen.values())
