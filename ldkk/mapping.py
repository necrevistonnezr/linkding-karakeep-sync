"""Field mapping between linkding and Karakeep.

Both directions read fields through here, so the one-way import and the
two-way mirror can never disagree about what maps to what. Every mirrored
field is 1:1 - anything folded together would be impossible to split apart
again on the way back.
"""

from __future__ import annotations

MAX_TITLE = 1000


def ld_title(ld_bm: dict) -> str:
    """linkding shows `title`, falling back to the crawled `website_title`."""
    for key in ("title", "website_title"):
        value = (ld_bm.get(key) or "").strip()
        if value:
            return value
    return ""


def ld_note(ld_bm: dict) -> str:
    """linkding's hand-written note.

    Deliberately *not* merged with `description`: that one holds the site's own
    summary, mirrors Karakeep's crawler-owned `content.description`, and folding
    the two together could not be undone when writing back.
    """
    return (ld_bm.get("notes") or "").strip()


def ld_description(ld_bm: dict) -> str:
    return (ld_bm.get("description") or "").strip()


def legacy_folded_note(ld_bm: dict) -> str:
    """What ldkk <= 1.0.1 wrote into Karakeep's note field.

    That version merged `description` into the note, which the split mapping
    would otherwise read as somebody having edited the note inside Karakeep.
    Recognising the exact old value lets the mirror repair it instead.
    """
    parts = [ld_description(ld_bm), ld_note(ld_bm)]
    return "\n\n".join(p for p in parts if p)


def ld_tags(ld_bm: dict) -> set[str]:
    return {t.strip() for t in (ld_bm.get("tag_names") or []) if t and t.strip()}


def ld_archived(ld_bm: dict) -> bool:
    return bool(ld_bm.get("is_archived"))


def kk_title(kk_bm: dict) -> str:
    """Karakeep's user title - the only one that counts as an edit.

    `content.title` is what the crawler pulled out of the page and changes on
    its own, so comparing against it would report a bookmark with no title in
    linkding as a two-sided edit.
    """
    return (kk_bm.get("title") or "").strip()


def kk_crawled_title(kk_bm: dict) -> str:
    return ((kk_bm.get("content") or {}).get("title") or "").strip()


def kk_best_title(kk_bm: dict) -> str:
    """User title, or the crawled one as a fallback.

    Only for creating a linkding bookmark that has no title of its own yet -
    never for deciding whether something changed.
    """
    return kk_title(kk_bm) or kk_crawled_title(kk_bm)


def kk_description(kk_bm: dict) -> str:
    return ((kk_bm.get("content") or {}).get("description") or "").strip()


def kk_note(kk_bm: dict) -> str:
    return (kk_bm.get("note") or "").strip()


def kk_url(kk_bm: dict) -> str:
    """Karakeep keeps the URL on the content object, not at the top level."""
    return ((kk_bm.get("content") or {}).get("url") or "").strip()


def kk_is_link(kk_bm: dict) -> bool:
    return (kk_bm.get("content") or {}).get("type") == "link"


def kk_archived(kk_bm: dict) -> bool:
    return bool(kk_bm.get("archived"))


def kk_human_tags(kk_bm: dict) -> set[str]:
    """Only tags a human attached.

    Karakeep records `attachedBy` per tag. Tags its AI added stay out of the
    merge entirely: they are never written to linkding and never removed here.
    """
    return {
        (t.get("name") or "").strip()
        for t in (kk_bm.get("tags") or [])
        if t.get("attachedBy") != "ai" and (t.get("name") or "").strip()
    }


def kk_ai_tags(kk_bm: dict) -> set[str]:
    return {
        (t.get("name") or "").strip()
        for t in (kk_bm.get("tags") or [])
        if t.get("attachedBy") == "ai" and (t.get("name") or "").strip()
    }


def same_tags(left: set[str], right: set[str]) -> bool:
    """Tag comparison is case-insensitive; both sides treat tags that way."""
    return {t.casefold() for t in left} == {t.casefold() for t in right}
