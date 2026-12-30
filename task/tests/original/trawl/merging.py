"""Merging neighbouring segments into one that holds only their live documents."""

from __future__ import annotations

from typing import NamedTuple

from trawl import layout
from trawl.layout import Manifest, Segment, SegmentContents
from trawl.store import Store


class _Source(NamedTuple):
    """A segment that is being merged."""

    segment: Segment
    dead: set[int]
    words: set[str]  # the words of its live documents


def merge(store: Store, manifest: Manifest, start: int, stop: int | None) -> None:
    """Replace ``manifest.segments[start:stop]`` by one segment, or by none if nothing in it is live.

    The files of the old segments are removed after the manifest has been written.
    """
    chosen = range(len(manifest.segments))[start:stop]
    if not chosen:
        return
    old = manifest.segments[chosen.start : chosen.stop]
    merged = combine(store, manifest, old)
    manifest.segments[chosen.start : chosen.stop] = [] if merged is None else [merged]
    layout.write_manifest(store, manifest)
    for segment in old:
        layout.remove_segment(store, segment)


def combine(store: Store, manifest: Manifest, segments: list[Segment]) -> Segment | None:
    """Write a segment with the live documents of the segments; ``None`` if there are none."""
    contents = SegmentContents()
    sources = [_collect(store, segment, contents) for segment in segments]
    if not contents.documents:
        return None
    # The sources are neighbours in order, so the postings of a word stay sorted by number.
    for word in sorted(set().union(*(source.words for source in sources))):
        for source in sources:
            if word in source.words:
                _copy_word(store, source, word, contents)
    return layout.write_segment(store, manifest.take_segment_name(), contents)


def _collect(store: Store, segment: Segment, contents: SegmentContents) -> _Source:
    """Take over the live documents of a segment and note which words they have."""
    dead = layout.read_dead(store, segment)
    contents.documents += [row for row in layout.read_documents(store, segment) if row.number not in dead]
    vocabulary: set[str] = set()
    for number, words in layout.read_forward(store, segment):
        if number not in dead:
            contents.forward.append((number, words))
            vocabulary.update(words)
    return _Source(segment, dead, vocabulary)


def _copy_word(store: Store, source: _Source, word: str, contents: SegmentContents) -> None:
    """Carry the live postings of one word over from a source segment."""
    entry = layout.find_word(store, source.segment, word)
    assert entry is not None, f"{word!r} is in a document but not in the dictionary"
    postings = layout.read_postings(store, source.segment, entry)
    positions = layout.read_positions(store, source.segment, entry, postings)
    for posting, places in zip(postings, positions, strict=True):
        if posting.number not in source.dead:
            contents.add_posting(word, posting, places)
