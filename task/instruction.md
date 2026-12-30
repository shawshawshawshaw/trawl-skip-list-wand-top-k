# trawl reads too much

`/app` contains **trawl**, a small full-text search engine kernel in Python: an inverted index in segments, nested boolean and phrase queries, BM25 ranking, deletions and
merging. Its results are right. What it spends to get them is not. An index lives in a `Store`, whose meter counts the cells that are read and written, so the cost is a
reproducible number. Reports from users:

1. **The ten best documents cost as much as all documents.** The more documents contain the words, the more is read, although the result stays this short:

   ```console
   $ cd /app
   $ python -m trawl top --documents 1000
   $ python -m trawl top --documents 4000
   ```

2. **A rare word does not help.** Only a few documents contain both words, but the cost follows the common one:

   ```console
   $ python -m trawl both --documents 1000
   $ python -m trawl both --documents 4000
   ```

3. **Replacing one document costs as much as the whole index is large.**

   ```console
   $ python -m trawl replace --documents 1000
   $ python -m trawl replace --documents 4000
   ```

These are samples. Others reported, without a recipe: searches that become slow again after many documents were replaced; indexes with several segments being much worse than
the same documents in one; merges that read the merged segments many times over.

## What to do

1. Make the engine do what `docs/CONTRACT.md` says. Part I is the behaviour. It holds today and must keep holding exactly. Part II limits the cost. When you are done, every
   statement in both parts must hold for all sequences of calls that Part I allows, not only for the samples above. Stores written by the present version need not be readable any more.
2. Add regression tests as new files `tests/test_*.py`. They must fail on the code as it is now and pass on a correct solution. They will also be run against other implementations,
   correct and incomplete ones, so use only the public interface, assert only what the contract promises, and cover the different ways in which it can be broken. All new test files
   together must finish within 60 seconds. They are run from copies of the project in other directories, so do not refer to `/app` by its absolute path.

## Constraints

- Change only `.py` files in `trawl/` (new modules are fine), new files `tests/test_*.py`, `README.md` and `docs/`, but not `docs/CONTRACT.md`. Leave no other files behind (scratch scripts, logs, notes).
- `trawl/store.py`, `pyproject.toml` and the existing tests stay as they are, and the existing tests keep passing. No new configuration files.
- The public interface stays the same: the names in `trawl.__all__`, their methods, fields and signatures. Keep the change to the package below 2000 lines.
- Outside `store.py` the package uses only the public methods of `Store`; attributes named `_files` or `_content` do not occur on any object. It does not change or reset the
  meter (only `cli.py` may reset it).
- Only the standard library; no network, no processes, no `eval` or `exec`, no `sys.modules` or stack inspection. The package does not mention pytest or the `tests` directory (`tests/...`), not even in comments,
  and your tests do not read `/tests` or `/logs`.
- `ruff check .`, `ruff format --check .` and `mypy` stay clean, without new `noqa`, `type: ignore` or `fmt: off` comments.
- Time matters less than cells, but no call may take minutes: the checks stop a call that needs many times the processor time of a straightforward solution.

The container has Python 3.12, pytest, ruff and mypy, and no network access.
