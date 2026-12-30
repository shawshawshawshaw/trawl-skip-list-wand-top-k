"""Queries: small immutable trees. What they mean is written in docs/CONTRACT.md, section 3."""

from __future__ import annotations

from trawl.analysis import tokenize

MAX_FACTOR = 1000


class Query:
    """Base class of all queries."""

    __slots__: tuple[str, ...] = ()

    def _parts(self) -> tuple[object, ...]:
        return tuple(getattr(self, name) for name in self.__slots__)

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other) and isinstance(other, Query) and self._parts() == other._parts()

    def __hash__(self) -> int:
        return hash((type(self).__name__, self._parts()))

    def __repr__(self) -> str:
        inside = ", ".join(f"{name}={getattr(self, name)!r}" for name in self.__slots__)
        return f"{type(self).__name__}({inside})"


def _word(word: str) -> str:
    if not isinstance(word, str) or tokenize(word) != [word]:
        raise ValueError(f"not a word: {word!r}")
    return word


def _queries(queries: tuple[Query, ...]) -> tuple[Query, ...]:
    if not queries:
        raise ValueError("at least one query is needed")
    for query in queries:
        _query(query)
    return queries


def _query(query: Query) -> Query:
    if not isinstance(query, Query):
        raise TypeError(f"not a query: {query!r}")
    return query


class Term(Query):
    """Documents that contain a word."""

    __slots__ = ("word",)

    def __init__(self, word: str) -> None:
        self.word = _word(word)


class Phrase(Query):
    """Documents that contain some words one directly after the other."""

    __slots__ = ("words",)

    def __init__(self, *words: str) -> None:
        if not words:
            raise ValueError("at least one word is needed")
        self.words = tuple(_word(word) for word in words)


class AllOf(Query):
    """Documents that match every one of the queries; the scores are added."""

    __slots__ = ("queries",)

    def __init__(self, *queries: Query) -> None:
        self.queries = _queries(queries)


class AnyOf(Query):
    """Documents that match at least ``at_least`` of the queries; the scores of these are added."""

    __slots__ = ("at_least", "queries")

    def __init__(self, *queries: Query, at_least: int = 1) -> None:
        self.queries = _queries(queries)
        if not 1 <= at_least <= len(queries):
            raise ValueError("at_least must be between 1 and the number of queries")
        self.at_least = at_least


class BestOf(Query):
    """Documents that match any of the queries; the best of their scores counts."""

    __slots__ = ("queries",)

    def __init__(self, *queries: Query) -> None:
        self.queries = _queries(queries)


class Without(Query):
    """Documents that match ``query`` and do not match ``excluded``; the score is that of ``query``."""

    __slots__ = ("excluded", "query")

    def __init__(self, query: Query, excluded: Query) -> None:
        self.query = _query(query)
        self.excluded = _query(excluded)


class Unscored(Query):
    """Documents that match ``query``, all with the score 0."""

    __slots__ = ("query",)

    def __init__(self, query: Query) -> None:
        self.query = _query(query)


class Boosted(Query):
    """Documents that match ``query``, with ``factor`` times the score."""

    __slots__ = ("factor", "query")

    def __init__(self, query: Query, factor: int) -> None:
        self.query = _query(query)
        if type(factor) is not int or not 1 <= factor <= MAX_FACTOR:
            raise ValueError(f"factor must be a whole number from 1 to {MAX_FACTOR}")
        self.factor = factor
