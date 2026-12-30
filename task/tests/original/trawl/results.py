"""The plain values that an index hands back to its caller."""

from __future__ import annotations

from typing import NamedTuple


class Hit(NamedTuple):
    """One document of a search result."""

    score: int
    number: int
    key: str


class SegmentInfo(NamedTuple):
    """What an index tells about one of its segments."""

    first: int  # lowest number of a document in the segment
    last: int  # highest number of a document in the segment
    documents: int  # documents in the segment, dead ones included
    dead: int  # how many of them are dead
