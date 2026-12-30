"""The numbers that scores are made of (contract 3.1)."""

from __future__ import annotations

import math
from typing import NamedTuple

from trawl import layout
from trawl.layout import DeadRow, WordRow
from trawl.results import SegmentInfo
from trawl.store import Store


class Entry(NamedTuple):
    """What the dictionaries of one segment say about a word."""

    row: WordRow
    dead: DeadRow | None


def look_up(store: Store, segment: int, info: SegmentInfo, word: str) -> Entry | None:
    row = layout.find_word(store, segment, word)
    if row is None:
        return None
    return Entry(row, layout.find_dead(store, segment, word) if info.dead else None)


def document_frequency(entries: list[Entry | None]) -> int:
    """The number of live documents with a word, from its entries in all segments."""
    return sum(entry.row.postings - (entry.dead.dead if entry.dead else 0) for entry in entries if entry)


def weight(documents: int, frequency: int) -> int:
    return math.floor(1000 * math.log(1 + (documents - frequency + 0.5) / (frequency + 0.5)))


def contribution(word_weight: int, count: int, length: int, documents: int, total_length: int) -> int:
    return word_weight * count * 22 * total_length // ((10 * count + 3) * total_length + 9 * length * documents)
