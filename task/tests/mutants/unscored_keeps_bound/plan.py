"""A query as a list of nodes in which every node comes after its parts.

A query object that occurs several times is one node, so that the work does not grow
exponentially with the depth, and nothing here recurses.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from trawl.query import AllOf, AnyOf, BestOf, Boosted, Phrase, Query, Term, Unscored, Without


class Node(NamedTuple):
    kind: type[Query]
    parts: tuple[int, ...]  # word ids for Term and Phrase, node ids otherwise
    argument: int  # ``at_least`` or ``factor``


class Plan(NamedTuple):
    words: list[str]  # every word of the query once
    nodes: list[Node]  # the last one is the whole query


def _children(query: Query) -> tuple[Query, ...]:
    if isinstance(query, AllOf | AnyOf | BestOf):
        return query.queries
    if isinstance(query, Without):
        return (query.query, query.excluded)
    if isinstance(query, Unscored | Boosted):
        return (query.query,)
    return ()


def make_plan(query: Query) -> Plan:
    if not isinstance(query, Query):
        raise TypeError(f"not a query: {query!r}")
    words: dict[str, int] = {}
    nodes: list[Node] = []
    done: dict[int, int] = {}  # id of a query object -> node id
    stack = [query]
    while stack:
        current = stack[-1]
        if id(current) in done:
            stack.pop()
            continue
        children = _children(current)
        waiting = [child for child in children if id(child) not in done]
        if waiting:
            stack.extend(reversed(waiting))
            continue
        stack.pop()
        argument = 0
        if isinstance(current, Term):
            kind: type[Query] = Term
            parts: tuple[int, ...] = (words.setdefault(current.word, len(words)),)
        elif isinstance(current, Phrase):
            kind = Phrase
            parts = tuple(words.setdefault(word, len(words)) for word in current.words)
        else:
            parts = tuple(done[id(child)] for child in children)
            if isinstance(current, AnyOf):
                kind, argument = AnyOf, current.at_least
            elif isinstance(current, Boosted):
                kind, argument = Boosted, current.factor
            else:
                kind = next(base for base in (AllOf, BestOf, Without, Unscored) if isinstance(current, base))
        done[id(current)] = len(nodes)
        nodes.append(Node(kind, parts, argument))
    return Plan(list(words), nodes)


def combine(
    plan: Plan,
    term: Callable[[int], int | None],
    phrase: Callable[[tuple[int, ...]], int | None],
    exact: bool,
) -> int | None:
    """The score of one document (``exact``), or the bound for a range of numbers; None: no match."""
    values: list[int | None] = []
    for kind, parts, argument in plan.nodes:
        value: int | None = None
        if kind is Term:
            value = term(parts[0])
        elif kind is Phrase:
            value = phrase(parts)
        elif kind is Without:
            if not exact or values[parts[1]] is None:
                value = values[parts[0]]
        elif kind is Unscored:
            value = values[parts[0]]
            if exact and value is not None:
                value = 0
        else:
            found = [v for part in parts if (v := values[part]) is not None]
            if kind is AllOf:
                value = sum(found) if len(found) == len(parts) else None
            elif kind is AnyOf:
                value = sum(found) if len(found) >= argument else None
            elif kind is BestOf:
                value = max(found, default=None)
            elif found:
                value = argument * found[0]
        values.append(value)
    return values[-1]


def leads(plan: Plan, sizes: list[int]) -> set[int]:
    """The lead words of the query in a segment where the words have ``sizes`` postings (contract 4.5)."""
    found: list[tuple[int, int]] = []  # (size, bit set of lead words) per node
    for kind, parts, argument in plan.nodes:
        if kind is Term:
            result = (sizes[parts[0]], 1 << parts[0])
        elif kind is Phrase:
            best = min(parts, key=sizes.__getitem__)
            result = (sizes[best], 1 << best)
        elif kind is AllOf:
            result = min((found[part] for part in parts), key=lambda pair: pair[0])
        elif kind is AnyOf or kind is BestOf:
            ordered = sorted((found[part] for part in parts), key=lambda pair: pair[0])
            size, mask = 0, 0
            for part_size, part_mask in ordered[: len(parts) - max(argument, 1) + 1]:
                size, mask = size + part_size, mask | part_mask
            result = (size, mask)
        else:
            result = found[parts[0]]
        found.append(result)
    return {word for word in range(len(plan.words)) if found[-1][1] >> word & 1}
