"""The index: the manifest, the changes that wait for a commit, and the calls on both.

The file ``manifest`` holds the next document number, the next segment id, the total length
of the live documents, and (id, first, last, documents, dead) for every segment.
"""

from __future__ import annotations

from trawl import layout, matching, merging
from trawl.analysis import tokenize
from trawl.query import Query
from trawl.results import Hit, SegmentInfo
from trawl.store import Store
from trawl.writer import Document, kill, write_segment

MANIFEST = "manifest"
HEADER = 3
ENTRY = 5


def _check_key(key: str) -> str:
    if not isinstance(key, str) or not 1 <= len(key) <= 64:
        raise ValueError(f"not a key: {key!r:.80}")
    return str.__str__(key)


class Index:
    """A search index in a store. Use ``create`` or ``open``."""

    def __init__(self, store: Store, cells: list[int]) -> None:
        self._store = store
        self._committed_number, self._next_segment, self._total_length = cells[:HEADER]
        self._next_number = self._committed_number
        self._segments: list[matching.Segment] = [
            (cells[at], SegmentInfo(*cells[at + 1 : at + ENTRY])) for at in range(HEADER, len(cells), ENTRY)
        ]
        # key -> (number, words) of the document to add, or None to only delete
        self._pending: dict[str, tuple[int, list[str]] | None] = {}

    @classmethod
    def create(cls, store: Store) -> Index:
        if store.names():
            raise ValueError("the store is not empty")
        store.write(MANIFEST, (0, 0, 0))
        return cls(store, [0, 0, 0])

    @classmethod
    def open(cls, store: Store) -> Index:
        if MANIFEST not in store.names():
            raise LookupError("there is no index in the store")
        return cls(store, layout.numbers(store, MANIFEST))

    def _write_manifest(self) -> None:
        cells = [self._committed_number, self._next_segment, self._total_length]
        for segment, info in self._segments:
            cells += (segment, *info)
        self._store.replace(MANIFEST, cells)

    def __len__(self) -> int:
        return sum(info.documents - info.dead for _, info in self._segments)

    @property
    def segments(self) -> tuple[SegmentInfo, ...]:
        return tuple(info for _, info in self._segments)

    def add(self, key: str, text: str) -> int:
        """Add a document, or replace the one with this key, at the next commit. Returns its number."""
        key = _check_key(key)
        words = tokenize(text)
        number = self._next_number
        self._next_number += 1
        self._pending[key] = (number, words)
        return number

    def delete(self, key: str) -> None:
        """Delete the document with this key, if there is one, at the next commit."""
        self._pending[_check_key(key)] = None

    def commit(self) -> None:
        if not self._pending:
            return
        dying: dict[int, list[int]] = {}  # place of the segment -> ordinals
        for key in self._pending:
            found = self._find(key)
            if found:
                dying.setdefault(found[0], []).append(found[1])
        for place, ordinals in sorted(dying.items()):
            segment, info = self._segments[place]
            self._total_length -= kill(self._store, segment, info.dead, ordinals)
            self._segments[place] = (segment, info._replace(dead=info.dead + len(ordinals)))
        self._add_segment()
        self._committed_number = self._next_number
        self._pending = {}
        self._write_manifest()

    def _find(self, key: str) -> tuple[int, int] | None:
        """(place of the segment, ordinal) of the live document with a key."""
        for place in range(len(self._segments) - 1, -1, -1):
            segment, info = self._segments[place]
            name = layout.file(segment, "keys")
            keys = self._store.read(name, 0, info.documents)
            if key not in keys:
                continue
            at = keys.index(key)
            tree = self._store.size(name) - info.documents
            ordinal = int(self._store.read(name, tree + at, tree + at + 1)[0])
            gone = layout.file(segment, "gone")
            if not info.dead or layout.search_tree(self._store, gone, info.dead, ordinal) is None:
                return place, ordinal
        return None

    def _add_segment(self) -> None:
        new = sorted((change[0], key, change[1]) for key, change in self._pending.items() if change)
        if not new:
            return
        docs = []
        postings: dict[str, list[tuple[int, list[int]]]] = {}
        for ordinal, (number, key, words) in enumerate(new):
            docs.append(Document(number, key, len(words)))
            self._total_length += len(words)
            where: dict[str, list[int]] = {}
            for position, word in enumerate(words):
                where.setdefault(word, []).append(position)
            for word, positions in where.items():
                postings.setdefault(word, []).append((ordinal, positions))
        self._segments.append(self._new_segment(docs, postings))

    def _new_segment(self, docs: list[Document], postings: dict[str, list[tuple[int, list[int]]]]) -> matching.Segment:
        segment = self._next_segment
        self._next_segment += 1
        write_segment(self._store, segment, docs, postings)
        return segment, SegmentInfo(docs[0].number, docs[-1].number, len(docs), 0)

    def merge(self, start: int = 0, stop: int | None = None) -> None:
        """Replace the segments ``segments[start:stop]`` by one with their live documents."""
        chosen = range(len(self._segments))[start:stop]
        if not chosen:
            return
        old = self._segments[chosen.start : chosen.stop]
        docs, postings = merging.read_live(self._store, [(segment, info.dead) for segment, info in old])
        new = [self._new_segment(docs, postings)] if docs else []
        self._segments[chosen.start : chosen.stop] = new
        self._write_manifest()
        for segment, info in old:
            for part in layout.FIXED_FILES + (layout.DEAD_FILES if info.dead else ()):
                self._store.remove(layout.file(segment, part))

    def search(self, query: Query, k: int = 10, after: tuple[int, ...] | None = None) -> list[Hit]:
        if k < 1:
            raise ValueError("k must be at least 1")
        place = None if after is None else (after[0], after[1])
        return matching.search(self._store, self._segments, self._total_length, query, k, place)

    def count(self, query: Query) -> int:
        return matching.count(self._store, self._segments, self._total_length, query)
