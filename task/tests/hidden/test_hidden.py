"""Hidden tests: behaviour and cost against docs/CONTRACT.md.

A failure is a BehaviourError (a wrong result) or a CostError (more read, written or kept than allowed). HIDDEN_SEED
chooses other random programs.
"""

from __future__ import annotations

import os
import signal
from collections.abc import Iterator
from types import FrameType

import pytest

import cases

CPU_SECONDS = 200  # per test: a guard against programs that hang, many times what a good solution needs


class CpuTimeExceeded(BaseException):
    """Not an Exception, so that the code under test does not catch it by accident."""


def _expired(signum: int, frame: FrameType | None) -> None:
    raise CpuTimeExceeded(f"the test used more than {CPU_SECONDS} seconds of CPU time")


@pytest.fixture(autouse=True)
def cpu_limit() -> Iterator[None]:
    before = signal.signal(signal.SIGPROF, _expired)
    signal.setitimer(signal.ITIMER_PROF, CPU_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.signal(signal.SIGPROF, before)


def test_01_words_and_open() -> None:
    cases.words_and_open()


def test_02_top_k_any() -> None:
    cases.top_k_any()


def test_03_top_k_across_segments() -> None:
    cases.top_k_across_segments()


def test_04_conjunctions() -> None:
    cases.conjunctions()


def test_05_at_least_and_best() -> None:
    cases.at_least_and_best()


def test_06_without_and_unscored() -> None:
    cases.without_and_unscored()


def test_07_phrases() -> None:
    cases.phrases()


def test_08_ties_and_paging() -> None:
    cases.ties_and_paging()


def test_09_changing_statistics() -> None:
    cases.changing_statistics()


def test_10_deletions_lower_ceilings() -> None:
    cases.deletions_lower_ceilings()


def test_11_replacing_and_commit_cost() -> None:
    cases.replacing_and_commit_cost()


def test_12_merging() -> None:
    cases.merging()


def test_13_large_and_deep() -> None:
    cases.large_and_deep()


def test_14_random_programs() -> None:
    cases.random_programs(int(os.environ.get("HIDDEN_SEED", "1")))
