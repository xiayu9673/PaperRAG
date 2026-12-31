"""A narrow read-only projection of the mixed RIS / private Studio note."""

import re


_PRIVATE = re.compile(r"(?:笔记|备注|note)\s*[:：]", re.I)
_LOCATION = re.compile(
    r"(?:Vol\.(?P<volume>[0-9]{1,6}))?"
    r"(?:\((?P<issue>[0-9]{1,6})\))?"
    r"(?::(?P<journal_page_range>[0-9]{1,8}(?: *[-–] *[0-9]{1,8})?))?"
)
# Deliberately narrower than all legal DOIs. In particular a colon, semicolon
# or parenthetical aside may separate a private message from the identifier.
_DOI = re.compile(
    r"DOI: *(10\.[0-9]{4,9}/[a-z0-9]+(?:[-._/][a-z0-9]+|\([0-9]{1,8}\)[a-z0-9]*)*)\.?",
    re.I | re.ASCII,
)


def legacy_ris_fields(note: str | None) -> dict[str, str]:
    """Recognize the ordered locator and DOI from build_annotation_payload.

    Studio has no provenance for the publication slot. Even a perfectly
    formatted locator does not make adjacent free text safe to disclose.
    Typed values are format candidates, not evidence of an actual import.
    """
    if not isinstance(note, str) or not note:
        return {}
    marker = _PRIVATE.search(note)
    header = note
    if marker:
        header = note[:marker.start()]
        # Never turn a malformed identifier such as "…/item.note:…" into
        # a plausible, but different, shorter identifier by cutting it here.
        if not header or not (header[-1].isspace() or header[-1] == "·"):
            return {}
        header = header.rstrip().removesuffix("·")
    header = header.strip()
    if not header or len(header) > 512 or not header.isprintable():
        return {}
    parts = [part.strip() for part in header.split("·")]
    if len(parts) > 3 or not all(parts):
        return {}

    fields = {}
    doi = _DOI.fullmatch(parts[-1])
    if doi:
        if len(doi[1]) > 128:
            return {}
        fields["doi"] = doi[1]
        parts.pop()
    loc = _LOCATION.fullmatch(parts[-1]) if parts else None
    if loc:
        # A lone parenthesized number or ":3" also occurs in ordinary notes.
        if not (doi or loc["volume"] or (loc["issue"] and loc["journal_page_range"])):
            return {}
        fields.update({k: v.replace(" ", "") for k, v in loc.groupdict().items() if v})
        parts.pop()
    # At most one discarded publication slot. Do not skip malformed, repeated
    # or out-of-order fields to resume parsing in a private tail.
    if len(parts) > 1 or (parts and re.match(r"Vol\.|DOI:|[:(]", parts[0], re.I)):
        return {}
    return fields
