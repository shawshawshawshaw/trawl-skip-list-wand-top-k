"""trawl: a small full-text search engine whose index lives in a metered store.

Documents are added under a key, committed in segments, merged on request and searched with
queries that are small trees. What every call means is written in docs/CONTRACT.md.
"""

from __future__ import annotations

from trawl.analysis import tokenize
from trawl.index import Index
from trawl.query import AllOf, AnyOf, BestOf, Boosted, Phrase, Query, Term, Unscored, Without
from trawl.results import Hit, SegmentInfo
from trawl.store import Store

__all__ = [
    "AllOf",
    "AnyOf",
    "BestOf",
    "Boosted",
    "Hit",
    "Index",
    "Phrase",
    "Query",
    "SegmentInfo",
    "Store",
    "Term",
    "Unscored",
    "Without",
    "tokenize",
]
