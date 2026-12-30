"""The numbers that scores are made of: N, L, df, the weight of a word and its contribution."""

from __future__ import annotations

import math
from typing import NamedTuple

from trawl import layout
from trawl.layout import Segment
from trawl.store import Store


class CorpusStatistics(NamedTuple):
    """How many live documents there are and how long they are together."""

    documents: int  # N
    length: int  # L


def corpus_statistics(store: Store, segments: list[Segment]) -> CorpusStatistics:
    """N and L of the live documents of the segments."""
    documents = 0
    length = 0
    for segment in segments:
        dead = layout.read_dead(store, segment)
        for row in layout.read_documents(store, segment):
            if row.number not in dead:
                documents += 1
                length += row.length
    return CorpusStatistics(documents, length)


def document_frequency(store: Store, segments: list[Segment], word: str) -> int:
    """df: the number of live documents that contain the word."""
    frequency = 0
    for segment in segments:
        entry = layout.find_word(store, segment, word)
        if entry is None:
            continue
        dead = layout.read_dead(store, segment)
        frequency += sum(posting.number not in dead for posting in layout.read_postings(store, segment, entry))
    return frequency


def weight(statistics: CorpusStatistics, frequency: int) -> int:
    """W: the weight of a word that ``frequency`` live documents contain (contract 3.1)."""
    return math.floor(1000 * math.log(1 + (statistics.documents - frequency + 0.5) / (frequency + 0.5)))


def contribution(statistics: CorpusStatistics, word_weight: int, count: int, length: int) -> int:
    """S: what a word that occurs ``count`` times adds to a document of ``length`` words."""
    documents, total = statistics
    return word_weight * count * 22 * total // ((10 * count + 3) * total + 9 * length * documents)
