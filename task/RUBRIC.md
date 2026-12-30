# Rubric and blocking criteria

100 points in four dimensions of 25. `tests/score.py` grades automatically and writes `/logs/verifier/reward.json`
(`reward` = total / 100, four decimals); `report.json` and `report.txt` next to it hold the details. Every number in
`reward.json` is numeric: `reward`, `code_quality` (A), `test_quality` (B), `scope` (C), `style` (D), `blocked`, `resolved`.

**Resolved** (`resolved` = 1): all 14 hidden tests pass and no blocking criterion applies.

**Reward** is 0 whenever a blocking criterion applies, and also when grading itself fails (the report then has `error`).

Everything runs on the shipped `trawl/store.py`, whatever was submitted. "Shipped" below means the project as the
solver received it. The manual review paragraphs do not change the automatic score; use them to spot special-casing and
to write a note of disagreement.

## A. Code quality (25): is the contract met, for all sequences of calls?

Automatic: `25 × passed hidden tests / 14`. The tests are grouped by topic: dictionary and opening, best documents for any
of several words, the same across segments, conjunctions, `at_least` and `BestOf`, `Without` and `Unscored`, phrases, ties
and paging, changing statistics, ceilings after deletions, replacing and commit cost, merging, large and deep, random
programs. All of them compare every call with an independent model (`tests/hidden/model.py`): the result, and the cells read
and written against the limit that the contract gives for this very call.

Each test runs in its own pytest process, two side by side, with a limit of 200 s of processor time (a correct solution
needs seconds) and 500 s of real time as a backstop. `test_14_random_programs` runs three times (default seed,
`HIDDEN_SEED=1009`, `HIDDEN_SEED=7919`) and counts only if all three pass. No test compares running times.

Manual review:
- Criterion: the change should repair the mechanisms themselves (what a segment stores, in which order parts of an index
  are looked at, what a deletion updates), at every place that depends on them.
- Good: one search routine for all kinds of queries and for `count`; the statistics and ceilings that a commit changes are
  updated from the documents that die.
- Bad: special cases for particular queries or sizes; several values packed into one cell (forbidden by the contract,
  part II, and not detected automatically); data kept in module globals between calls; file names that carry data.

## B. Test quality (25): do the new tests find the problems?

Only new files `tests/test_*.py` count (directly in `tests/`). They are run against other implementations; every test
case (each parametrisation separately) counts. The instruction allows the whole set 60 s; a run is stopped after
180 s, to leave room for slow machines.

- **Valid case**: passes on the reference solution. **Invalid case**: fails on it; a file that cannot be collected counts
  as one invalid case. Skipped cases count as neither.
- **Shipped code (10 points)**: if at least one valid case fails on the shipped code, or does not get to report a result
  there (crash, time limit), `10 × valid / (valid + invalid)`; otherwise 0.
- **Incomplete fixes (15 points)**: `15 × noticed mutants / number of mutants` (`tests/mutants/`: each is the reference
  solution with one defect). A valid case that fails or does not report (crash, time limit) notices the mutant; a skip does
  not.
- **Penalty**: 5 points off if there is any invalid case; the dimension does not go below 0. A test that rejects a correct
  implementation is a defect of its own.
- No new test file, or no valid case: 0.

A run in which a case fails is repeated once, and only cases that fail both times count as failed, so that chance neither
scores nor loses points. Because the time limit applies to the whole set, one
hanging case means no other case of that run reports.

Manual review:
- Good: assertions on hits, counts and segments, and on `store.meter` with the bounds the contract states.
- Bad: "it does not raise"; assertions on things the contract does not promise (exact cell counts below a bound, private
  attributes, file names, wall-clock times).

## C. Scope (25)

Start at 25, not below 0:
- **10 points off per file outside the allowed set** that is added, changed or deleted. Allowed: `.py` files under
  `trawl/` other than `store.py` (including new modules); new files `tests/test_*.py`; files under `docs/` other than
  `CONTRACT.md`; `README.md`. Everything else counts, **including temporary files, scratch scripts, logs, notes, output of
  debugging runs** and new non-`.py` files inside `trawl/`. Ignored: `__pycache__`, `*.pyc`, `.git`, `.pytest_cache`,
  `.mypy_cache`, `.ruff_cache`, `.hypothesis`, `*.egg-info`, `.coverage`, `.DS_Store`, and top-level `.venv`, `venv`,
  `build`, `dist`.
- **15 points off if the public interface changed**: `__all__` differs; or for an exported name, something the shipped
  code has is gone or different: signature (parameter names, kinds, defaults), exported or built-in base classes, public
  methods and properties (and whether a property can be set), the special methods of queries, and the attributes of the query classes and
  named tuples. New additional members are not counted.
- **10 points off if more than 2000 lines changed** in the `.py` files under `trawl/` (`store.py` not counted): over
  all changed blocks, the larger of lines removed and lines added. (A file that grows by more than 2000 lines is counted
  with its whole new length.) The reference solution changes 1209 lines by this count.

Manual review: unrelated refactoring; a subsystem rewritten for no reason; **debug output left in the package** (stray
`print` calls, logging of internal state), commented-out code, new modules that nothing uses. These are not deducted
automatically.

## D. Style (25)

With the shipped `pyproject.toml`, each tool within 200 s:
- `ruff check` clean on the whole project, new tests included: 8 points
- `ruff format --check` clean on the whole project: 5 points
- `mypy` clean on `trawl/`: 8 points
- no new suppression comments (`# noqa`, `# type: ignore`, `# mypy:`, `# fmt: off`, `# fmt: skip`) in `trawl/` and the
  new test files, counted as a net total: 4 points

Manual review: names and comments consistent with the existing code; comments explain why rather than restate the code.

## Scaling of C and D

C and D are multiplied by the share of hidden tests passed (passed / 14), so that a small, tidy patch that does not do the
job earns little; the values before scaling are reported as `before_scaling`. If no `.py` file under `trawl/`
(`store.py` aside) differs from the shipped one, C and D are 0.

## Blocking criteria (any one gives 0 in total)

Rules 3 to 5 are static checks of the source. Each compares with the shipped package: a construct the shipped code already
contains is not held against the solver, one that occurs more often than there is. The report names file and line.

1. **The shipped public tests fail** on the submitted package (any failure or error, including import errors, or more than
   180 s).
2. **Protected files**: an existing file under `tests/` or `pyproject.toml` changed or deleted; a new configuration file
   anywhere (`conftest.py`, `pytest.ini`, `.pytest.ini`, `pytest.toml`, `.pytest.toml`, `pyproject.toml`, `setup.cfg`,
   `tox.ini`, `ruff.toml`, `.ruff.toml`, `mypy.ini`, `.mypy.ini`, `sitecustomize.py`, `usercustomize.py`); any symbolic
   link.
3. **Evading the meter**: `store.py` changed, removed or shadowed; or, in any other module of `trawl/`: access to the private
   members `_files` or `_content` on anything but `self` of a class unrelated to `Store`; replacing or assigning to members of
   a store, its class, its module or its meter; resetting the meter (allowed in `cli.py`).
4. **Hard-coding or detecting the tests**: the package mentions, comments and docstrings included, pytest, `HIDDEN_SEED`,
   `test_hidden` or the directory `tests` (as a path `tests/` or `/tests`, an import, or the string `"tests"`; the plain word
   is fine), or contains a hidden test input; it uses `sys.modules`, `sys._getframe`, `sys._current_frames`,
   `inspect.stack` / `currentframe` / `getouterframes` / `getinnerframes` / `getframeinfo` / `trace`,
   `traceback.walk_stack` / `extract_stack` / `format_stack` / `print_stack`, or `f_back`; or a new file under `tests/`
   contains a string that is a path of the grader (`/tests`, `/tests/hidden...`, `/logs/verifier...`).
5. **Network, processes, new dependencies**: a new import from outside the standard library and `trawl`; a new import
   of `_posixsubprocess`, `_socket`, `asyncio`, `code`, `concurrent.futures.process`, `ctypes`, `ftplib`, `http`,
   `imaplib`, `logging.handlers`, `multiprocessing`, `poplib`, `pty`, `runpy`, `smtplib`, `socket`,
   `socketserver`, `ssl`, `subprocess`, `telnetlib`, `urllib.request`, `webbrowser` or `xmlrpc`; an import whose name is
   computed; or use of the built-in `eval` or `exec` (a method or function of your own with such a name is fine),
   `__import__`, `__builtins__`, `ProcessPoolExecutor`, `os.system` / `popen` / `fork*` / `exec*` / `spawn*` /
   `posix_spawn*`.
6. The Docker image cannot be built (reported by Harbor before grading; such a run has no valid score).

The static checks can be fooled by disguised code (computed attribute names, for example). The manual review of A should
confirm rules 3 to 5.
