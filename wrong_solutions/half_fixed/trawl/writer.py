"""Committing: marking deleted documents as dead and building a segment from the new ones."""

from __future__ import annotations

from typing import NamedTuple

from trawl import layout
from trawl.layout import DocumentRow, Manifest, Posting, Segment, SegmentContents
from trawl.store import Store


class PendingDocument(NamedTuple):
    """A document that was added and waits for the next commit."""

    number: int
    key: str
    words: list[str]


def commit(store: Store, manifest: Manifest, pending: list[PendingDocument], touched: set[str]) -> None:
    """Apply the changes that wait and write the manifest.

    ``pending`` are the new documents by number; ``touched`` are all keys that were added or
    deleted since the last commit, whose older documents die now.
    """
    for segment in manifest.segments:
        bury(store, segment, touched)
    if pending:
        contents = build_contents(pending)
        manifest.segments.append(layout.write_segment(store, manifest.take_segment_name(), contents))
    layout.write_manifest(store, manifest)


def bury(store: Store, segment: Segment, keys: set[str]) -> None:
    """Mark the live documents of a segment that have one of the keys as dead."""
    dead = layout.read_dead(store, segment)
    rows = [row for row in layout.read_documents(store, segment) if row.key in keys and row.number not in dead]
    found = {row.number for row in rows}
    if found:
        segment.length -= sum(row.length for row in rows)
        layout.write_dead(store, segment, dead | found)
        segment.dead += len(found)


def build_contents(documents: list[PendingDocument]) -> SegmentContents:
    """Invert new documents, given by number, into the contents of a segment."""
    contents = SegmentContents()
    for document in documents:
        positions: dict[str, list[int]] = {}
        for position, word in enumerate(document.words):
            positions.setdefault(word, []).append(position)
        length = len(document.words)
        contents.documents.append(DocumentRow(document.number, document.key, length))
        contents.forward.append((document.number, sorted(positions)))
        for word, places in positions.items():
            contents.add_posting(word, Posting(document.number, len(places), length), places)
    return contents
