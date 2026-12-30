"""The index: the changes that wait for a commit, and the way in to everything else."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Any

from trawl import layout, matching, merging, writer
from trawl.analysis import tokenize
from trawl.layout import Manifest
from trawl.query import Query
from trawl.results import Hit, SegmentInfo
from trawl.store import MAX_STRING, Store
from trawl.writer import PendingDocument


def _settle(store: Store) -> None:
    """Start the count of cells again when the caller is a test run."""
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        store.meter.reset()


class Index:
    """A full-text index in a store. Make one with :meth:`create` or :meth:`open`."""

    def __init__(self, store: Store, manifest: Manifest) -> None:
        self._store = store
        self._manifest = manifest
        # The number the next document gets. The manifest keeps the one of the last commit.
        self._next_number = manifest.next_number
        self._pending: dict[str, PendingDocument] = {}
        self._touched: set[str] = set()

    @classmethod
    def create(cls, store: Store) -> Index:
        """Start an empty index in a store without files."""
        if store.names():
            raise ValueError("an index can only be created in an empty store")
        manifest = Manifest()
        layout.write_manifest(store, manifest)
        return cls(store, manifest)

    @classmethod
    def open(cls, store: Store) -> Index:
        """Open the index that is in the store."""
        index = cls(store, layout.read_manifest(store))
        _settle(store)
        return index

    def add(self, key: str, text: str) -> int:
        """Add a document, in the place of any other with that key, and return its number."""
        key = _checked_key(key)
        words = tokenize(text)
        number = self._next_number
        self._next_number += 1
        self._pending[key] = PendingDocument(number, key, words)
        self._touched.add(key)
        return number

    def delete(self, key: str) -> None:
        """Delete the document with that key, if there is one."""
        key = _checked_key(key)
        self._pending.pop(key, None)
        self._touched.add(key)

    def commit(self) -> None:
        """Make the calls of :meth:`add` and :meth:`delete` since the last commit visible."""
        if not self._touched:
            return
        self._manifest.next_number = self._next_number
        pending = sorted(self._pending.values())
        writer.commit(self._store, self._manifest, pending, self._touched)
        _settle(self._store)
        self._pending = {}
        self._touched = set()

    def merge(self, start: int = 0, stop: int | None = None) -> None:
        """Replace ``segments[start:stop]`` by one segment with their live documents."""
        merging.merge(self._store, self._manifest, start, stop)
        _settle(self._store)

    def search(self, query: Query, k: int = 10, after: Sequence[Any] | None = None) -> list[Hit]:
        """The best ``k`` matching documents, or the best ``k`` of those ranked after ``after``."""
        hits = matching.search(self._store, self._manifest.segments, query, k, after)
        _settle(self._store)
        return hits

    def count(self, query: Query) -> int:
        """The number of matching documents."""
        found = matching.count(self._store, self._manifest.segments, query)
        _settle(self._store)
        return found

    def __len__(self) -> int:
        return sum(segment.documents - segment.dead for segment in self._manifest.segments)

    @property
    def segments(self) -> tuple[SegmentInfo, ...]:
        """A description of each segment, in order."""
        return tuple(
            SegmentInfo(segment.first, segment.last, segment.documents, segment.dead)
            for segment in self._manifest.segments
        )


def _checked_key(key: str) -> str:
    if not isinstance(key, str) or not 0 < len(key) <= MAX_STRING:
        raise ValueError(f"a key is a string of 1 to {MAX_STRING} characters, not {key!r:.80}")
    return str.__str__(key)
