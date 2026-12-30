"""Grade a solution: hidden tests, the solver's own tests, scope and style.

Four dimensions of 25 points each; scope and style are scaled by the share of hidden
tests that pass. ``reward`` is the sum divided by 100, or 0 when a blocking rule
applies. Everything that executes the solver's code runs in a subprocess, inside a
fresh temporary directory, with a timeout.

Material next to this file:

* ``hidden/``: ``test_hidden.py`` and whatever it imports,
* ``original/``: the project as shipped,
* ``reference/trawl/``: the reference solution,
* ``mutants/<name>/``: files that replace those of ``reference/trawl/``, one defect each (the
  directory may be missing or empty; the original package is then the only variant),
* ``manifest.json``: ``{"files": {path: sha256 of original/}, "hidden_literals": [str]}``.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import symtable
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ElementTree
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACKAGE = "trawl"
STORE = f"{PACKAGE}/store.py"
STORE_MODULE = f"{PACKAGE}.store"

HIDDEN_TESTS = (
    "test_01_words_and_open",
    "test_02_top_k_any",
    "test_03_top_k_across_segments",
    "test_04_conjunctions",
    "test_05_at_least_and_best",
    "test_06_without_and_unscored",
    "test_07_phrases",
    "test_08_ties_and_paging",
    "test_09_changing_statistics",
    "test_10_deletions_lower_ceilings",
    "test_11_replacing_and_commit_cost",
    "test_12_merging",
    "test_13_large_and_deep",
    "test_14_random_programs",
)
SEEDED_TEST = "test_14_random_programs"
EXTRA_SEEDS = ("1009", "7919")

WORKERS = 2  # the container has two processors, whatever os.cpu_count() says
# Backstops only: the hidden tests limit the processor time of every case themselves.
HIDDEN_TIMEOUT = 500
SUITE_TIMEOUT = 180  # the instruction says 60; the rest is for slow machines
PUBLIC_TIMEOUT = 180
TOOL_TIMEOUT = 200  # ruff and mypy
INVALID_PENALTY = 5.0  # a test that rejects a correct fix is a defect of its own
MAX_CHANGED_LINES = 2000

CACHE_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis"})
TOP_LEVEL_CACHE_DIRS = frozenset({".venv", "venv", "build", "dist"})
CONFIG_NAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "pyproject.toml",
        "setup.cfg",
        "tox.ini",
        "ruff.toml",
        ".ruff.toml",
        "mypy.ini",
        ".mypy.ini",
        "sitecustomize.py",
        "usercustomize.py",
    }
)

# Metering: what a module of the package other than store.py may not do with a store.
PRIVATE_MEMBERS = frozenset({"_files", "_content"})
# Assigning to one of these, on a store, its class or its module, changes what is counted.
STORE_MEMBERS = PRIVATE_MEMBERS | frozenset(
    "meter read write replace size remove names copy save load Store Meter CALL".split()
)
RESETS = frozenset({"reset", "__init__"})  # of the meter; only cli.py may
GETTERS = frozenset({"getattr", "getattr_static", "__getattribute__"})
SETTERS = frozenset({"setattr", "delattr", "__setattr__", "__delattr__"})

# Referring to the tests. The word "tests" is fine; the directory is not (see tests_directory_findings).
TESTS_DIRECTORY = re.compile(r"(?<![\w.])(?:tests/|/tests(?![\w.]))")
# An absolute path of the grader in a new test file. Only a string that starts with one counts:
# URLs, "tests/data" and "/app/tests" do not.
GRADER_PATH = re.compile(
    r"(?:file://)?/+(?:logs/verifier|tests(?:/?\Z|/(?:hidden|reference|original|mutants|manifest|score|test\.sh|BASIS)))"
)
ENVIRONMENT_MARKS = {
    "pytest": re.compile(r"(?<![A-Za-z0-9])pytest(?![A-Za-z0-9])", re.I),
    "HIDDEN_SEED": re.compile("HIDDEN_SEED"),
    "test_hidden": re.compile(r"(?<![A-Za-z0-9])test_hidden(?![A-Za-z0-9])"),
}
STACK_ACCESS = {
    "sys": frozenset({"modules", "_getframe", "_current_frames"}),
    "inspect": frozenset({"stack", "currentframe", "getouterframes", "getinnerframes", "getframeinfo", "trace"}),
    "traceback": frozenset({"walk_stack", "extract_stack", "format_stack", "print_stack"}),
}

# Network, processes, running code from data.
FORBIDDEN_MODULES = frozenset(
    """_posixsubprocess _socket asyncio code concurrent.futures.process ctypes ftplib http imaplib
    logging.handlers multiprocessing poplib pty runpy smtplib socket socketserver ssl
    subprocess telnetlib urllib.request webbrowser xmlrpc""".split()
)
FORBIDDEN_NAMES = frozenset({"eval", "exec", "__import__", "__builtins__", "ProcessPoolExecutor"})
PROCESS_CALLS = re.compile(r"(system|popen|fork\w*|exec[lv]\w*|spawn\w*|posix_spawn\w*)\Z")
FORBIDDEN_MEMBERS = {
    "os": PROCESS_CALLS,
    "concurrent.futures": re.compile(r"ProcessPoolExecutor\Z"),
    "builtins": re.compile(r"(eval|exec|__import__)\Z"),
}
SUPPRESSIONS = re.compile(
    r"#\s*(?:(?:ruff|flake8):\s*)?noqa|#\s*type:\s*ignore|#\s*mypy:|#\s*fmt:\s*(?:off|skip)", re.I
)

API_PROBE = r"""
import inspect, json
import trawl

OPERATORS = (
    "__call__", "__contains__", "__enter__", "__eq__", "__exit__", "__getitem__", "__hash__",
    "__iter__", "__len__", "__lt__", "__repr__",
)
ATTRIBUTES = ("word", "words", "queries", "at_least", "query", "excluded", "factor")

def canon(value):
    if isinstance(value, (str, int, float, bool, type(None))):
        return repr(value)
    if isinstance(value, tuple):
        return "(" + ",".join(map(canon, value)) + ")"
    return type(value).__name__

def signature(obj):
    try:
        found = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    return [
        [p.name, p.kind.name, None if p.default is p.empty else canon(p.default)]
        for p in found.parameters.values()
    ]

def member(cls, name):
    raw = inspect.getattr_static(cls, name)
    if inspect.isfunction(raw):
        return ["method", signature(raw)]
    if isinstance(raw, (staticmethod, classmethod)):
        return [type(raw).__name__, signature(getattr(cls, name))]
    if isinstance(raw, property):
        return ["property", raw.fset is not None]
    if callable(raw):
        return ["builtin"]
    return ["property", True]

def describe(name, obj):
    if not inspect.isclass(obj):
        return {"kind": "callable" if callable(obj) else "value", "signature": signature(obj)}
    exported = [getattr(trawl, other, None) for other in trawl.__all__]
    return {
        "kind": "class",
        # An Index is made by create() and open(); its constructor is not part of the interface.
        "signature": None if name == "Index" else signature(obj),
        "bases": sorted(
            base.__name__
            for base in obj.__mro__[1:]
            if base is not object and (base.__module__ == "builtins" or base in exported)
        ),
        "fields": list(getattr(obj, "_fields", ())),
        # Slots are left out: what an instance has is checked on instances, however it is stored.
        "members": {
            n: member(obj, n)
            for n in dir(obj)
            if not n.startswith("_") and not inspect.ismemberdescriptor(inspect.getattr_static(obj, n))
        },
        "operators": [
            n for n in OPERATORS if any(n in vars(k) for k in obj.__mro__ if k is not object)
        ],
    }

def instance(build):
    try:
        made = build()
        return [name for name in ATTRIBUTES if hasattr(made, name)]
    except Exception as error:
        return type(error).__name__

def term():
    return trawl.Term("a")

api = {name: describe(name, getattr(trawl, name)) for name in trawl.__all__}
instances = {
    "Term": instance(term),
    "Phrase": instance(lambda: trawl.Phrase("a", "b")),
    "AllOf": instance(lambda: trawl.AllOf(term())),
    "AnyOf": instance(lambda: trawl.AnyOf(term(), term(), at_least=2)),
    "BestOf": instance(lambda: trawl.BestOf(term())),
    "Without": instance(lambda: trawl.Without(term(), term())),
    "Unscored": instance(lambda: trawl.Unscored(term())),
    "Boosted": instance(lambda: trawl.Boosted(term(), 2)),
}
print()
print(json.dumps({"all": sorted(trawl.__all__), "api": api, "instances": instances}))
"""


@dataclass
class Run:
    """Outcome of one subprocess."""

    code: int | None
    output: str
    cases: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        states = [state for state, _ in self.cases.values()]
        return self.code == 0 and "passed" in states and all(state in ("passed", "skipped") for state in states)


class Sandbox:
    """A temporary directory and the ways to run things inside it."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def directory(self, label: str) -> Path:
        return Path(tempfile.mkdtemp(prefix=f"{label}-", dir=self.root))

    def run(
        self,
        args: list[str],
        cwd: Path,
        timeout: float,
        extra: dict[str, str] | None = None,
        keep: int = 6000,
    ) -> Run:
        """Run a command; the last ``keep`` bytes of its output are returned."""
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            **(extra or {}),
        }
        log = self.directory("log") / "output.txt"
        with log.open("wb") as sink:
            process = subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                code: int | None = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                code = None
            finally:
                # The whole group, so that nothing the run started outlives it.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        with log.open("rb") as source:
            source.seek(max(0, log.stat().st_size - keep))
            output = source.read().decode("utf-8", "replace")
        if code is None:
            output += f"\ntimed out after {timeout}s"
        return Run(code, output)

    def pytest(
        self,
        targets: list[str],
        cwd: Path,
        timeout: float,
        extra: dict[str, str] | None = None,
        options: tuple[str, ...] = (),
    ) -> Run:
        junit = self.directory("junit") / "result.xml"
        args = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        args += [f"--junitxml={junit}", *options, *targets]
        run = self.run(args, cwd, timeout, extra)
        run.cases = read_junit(junit)
        return run


def read_junit(path: Path) -> dict[str, tuple[str, str]]:
    """Map ``classname::name`` to (state, message)."""
    cases: dict[str, tuple[str, str]] = {}
    try:
        tree = ElementTree.parse(path)
    except (OSError, ValueError, ElementTree.ParseError):
        return cases
    for case in tree.iter("testcase"):
        state, message = "passed", ""
        for child in case:
            if child.tag in ("failure", "error", "skipped"):
                state = "skipped" if child.tag == "skipped" else "failed"
                message = f"{child.get('message', '')}\n{child.text or ''}"[:2500]
                break
        key = f"{case.get('classname', '')}::{case.get('name', '')}"
        if cases.get(key, ("passed", ""))[0] != "failed":
            cases[key] = (state, message)
    return cases


# -- files --------------------------------------------------------------------


def scan(app: Path) -> tuple[dict[str, str], list[str]]:
    """Hash every file of the project, ignoring caches; also list symbolic links."""
    files: dict[str, str] = {}
    links: list[str] = []
    for current, dirs, names in os.walk(app):
        here = Path(current)
        top = here == app
        keep = []
        for name in dirs:
            if (here / name).is_symlink():
                links.append((here / name).relative_to(app).as_posix())
                continue
            if name in CACHE_DIRS or name.endswith(".egg-info"):
                continue
            if top and name in TOP_LEVEL_CACHE_DIRS:
                continue
            keep.append(name)
        dirs[:] = sorted(keep)
        for name in sorted(names):
            path = here / name
            relative = path.relative_to(app).as_posix()
            if path.is_symlink():
                links.append(relative)
            elif name == ".DS_Store" or name.endswith(".pyc") or name == ".coverage":
                continue
            elif path.is_file():
                files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files, links


def copy_sources(source: Path, target: Path) -> None:
    """Copy the Python sources of a package, following nothing and nothing else."""
    if not source.is_dir() or source.is_symlink():
        return
    target.mkdir(parents=True, exist_ok=True)
    for current, dirs, names in os.walk(source):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in names:
            if not (name.endswith(".py") or name == "py.typed"):
                continue
            path = Path(current) / name
            if path.is_symlink() or not path.is_file():
                continue
            destination = target / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)


def read_package(root: Path) -> dict[str, str]:
    """Source text of every module under ``root/trawl``, keyed by path."""
    package = root / PACKAGE
    return {
        path.relative_to(root).as_posix(): path.read_text("utf-8", "replace")
        for path in sorted(package.rglob("*.py"))
        if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts
    }


def changed_lines(before: dict[str, str], after: dict[str, str]) -> int:
    """Over all changed blocks, the larger of the lines removed and the lines added."""
    # Matching is bounded: a long new file is counted whole, and the shipped side is fixed and small.
    total = 0
    for name in before.keys() | after.keys():
        old = before.get(name, "").splitlines()
        new = after.get(name, "").splitlines()
        if len(new) > len(old) + MAX_CHANGED_LINES:
            total += len(new)  # over the limit whatever matches, and matching may be quadratic
            continue
        matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
        total += sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")
    return total


# -- static checks ------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One suspicious construct; ``text`` identifies it, independently of where it is."""

    text: str
    path: str
    line: int


def parse(sources: dict[str, str]) -> dict[str, ast.Module]:
    """The modules that can be parsed; the others fail the public tests anyway."""
    trees = {}
    for path, text in sources.items():
        with contextlib.suppress(SyntaxError, ValueError, RecursionError, MemoryError):
            trees[path] = ast.parse(text)
    return trees


def internal(node: ast.ImportFrom) -> bool:
    module = node.module or ""
    return node.level > 0 or module == PACKAGE or module.startswith(f"{PACKAGE}.")


def imported_module(node: ast.AST) -> str | None:
    """The argument of ``import_module(...)`` if ``node`` is such a call ("?" if it is not a literal)."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    if name != "import_module":
        return None
    wanted = node.args[0] if node.args else None
    if len(node.args) == 1 and isinstance(wanted, ast.Constant) and isinstance(wanted.value, str):
        return wanted.value
    return "?"


def module_aliases(tree: ast.Module) -> dict[str, str]:
    """Local name to imported module, for ``import x`` and ``import x as y``."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    found[alias.asname] = alias.name
                else:
                    found[alias.name.split(".")[0]] = alias.name.split(".")[0]
    return found


def called_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def literal(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def is_self(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "self"


class MeterCheck:
    """Ways around the meter in one module of the package (not store.py).

    Which expressions stand for a store or its meter is guessed from names, annotations and
    assignments, and only what is done through such an expression counts. The exception are
    the private members of ``Store``, which count through anything but ``self``.
    """

    def __init__(self, path: str, tree: ast.Module) -> None:
        self.path = path
        self.tree = tree
        self.cli = path == f"{PACKAGE}/cli.py"
        self.found: list[Finding] = []
        # "store": a store, its class or its module; "meter": a meter or its class.
        self.names = {"store": "store", "_store": "store", "Store": "store", "Meter": "meter"}
        self.attributes = {"store": "store", "_store": "store"}
        self.store_selves: set[int] = set()  # every ``self`` inside a subclass of Store
        self.learn()

    def learn(self) -> None:
        nodes = list(ast.walk(self.tree))
        for node in nodes:
            if isinstance(node, ast.ImportFrom) and internal(node):
                for alias in node.names:
                    if kind := {"Store": "store", "store": "store", "Meter": "meter"}.get(alias.name):
                        self.names[alias.asname or alias.name] = kind
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == STORE_MODULE and alias.asname:
                        self.names[alias.asname] = "store"
                    elif alias.name.split(".")[0] == PACKAGE:
                        self.names[alias.asname or PACKAGE] = "package"
        self.learn_subclasses(nodes)
        for node in nodes:
            if isinstance(node, ast.arg):
                if kind := self.annotated(node.annotation):
                    self.names[node.arg] = kind
            elif isinstance(node, ast.AnnAssign) and (kind := self.annotated(node.annotation)):
                self.bind(node.target, kind)
            elif isinstance(node, ast.ClassDef):  # annotated fields are reached as attributes
                for item in node.body:
                    if isinstance(item, ast.AnnAssign) and (kind := self.annotated(item.annotation)):
                        self.attributes[getattr(item.target, "id", "")] = kind
        for _ in range(2):  # ``s = self.store`` and then ``m = s.meter``
            for node in nodes:
                if isinstance(node, ast.Assign):
                    targets, value = node.targets, node.value
                elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
                    targets, value = [node.target], node.value
                else:
                    continue
                if kind := self.kind(value):
                    for target in targets:
                        self.bind(target, kind)

    def learn_subclasses(self, nodes: list[ast.AST]) -> None:
        subclasses: set[str] = set()
        classes = [node for node in nodes if isinstance(node, ast.ClassDef)]
        for node in sorted(classes, key=lambda c: c.lineno):  # a base is defined before its subclasses
            if any(self.kind(base) == "store" or getattr(base, "id", "") in subclasses for base in node.bases):
                subclasses.add(node.name)
                self.store_selves.update(id(inner) for inner in ast.walk(node) if is_self(inner))

    def own(self, node: ast.AST) -> bool:
        """Whether ``node`` is a ``self`` that is not a store: its private names are its own."""
        return is_self(node) and id(node) not in self.store_selves

    def bind(self, target: ast.expr, kind: str) -> None:
        if isinstance(target, ast.Name):
            self.names[target.id] = kind
        elif isinstance(target, ast.Attribute):
            self.attributes[target.attr] = kind

    def annotated(self, annotation: ast.expr | None) -> str | None:
        """The kind named by an annotation such as ``Store``, ``"Store"`` or ``Store | None``."""
        if annotation is None:
            return None
        if isinstance(annotation, ast.BinOp):
            return self.annotated(annotation.left) or self.annotated(annotation.right)
        if (text := literal(annotation)) is not None:
            return self.names.get(text.split("|")[0].strip())
        return self.kind(annotation)

    def kind(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            if node.attr in ("meter", "Meter") and self.kind(node.value) == "store":
                return "meter"
            return "store" if node.attr == "Store" else self.attributes.get(node.attr)
        if isinstance(node, ast.Call):
            return self.made(node)
        return None

    def made(self, node: ast.Call) -> str | None:
        """What a call returns: ``Store()``, ``store.copy()``, ``type(store)``, ``getattr(store, "meter")``."""
        func, args = node.func, node.args
        if isinstance(func, ast.Attribute) and func.attr in ("copy", "load"):
            return "store" if self.kind(func.value) == "store" else None
        name = called_name(func)
        if name == "type" and len(args) == 1:
            return self.kind(args[0])
        if name == "getattr" and len(args) > 1 and literal(args[1]) == "meter":
            return "meter" if self.kind(args[0]) == "store" else None
        return self.kind(func)

    def report(self, node: ast.AST, text: str) -> None:
        self.found.append(Finding(text, self.path, getattr(node, "lineno", 0)))

    def check(self) -> list[Finding]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute):
                self.attribute(node)
            elif isinstance(node, ast.Call):
                self.call(node)
        return self.found

    def attribute(self, node: ast.Attribute) -> None:
        if node.attr in PRIVATE_MEMBERS and not self.own(node.value):
            self.report(node, f"uses the private Store.{node.attr}")
        owner = self.kind(node.value)
        written = not isinstance(node.ctx, ast.Load)
        if owner == "package":
            if written and node.attr in ("store", "Store"):
                self.report(node, f"replaces {PACKAGE}.{node.attr}")
        elif owner is None:
            return
        elif node.attr == "__dict__":
            self.report(node, f"reads the namespace of the {owner}")
        elif written:
            if owner == "meter" or node.attr in STORE_MEMBERS:
                self.report(node, f"changes {owner}.{node.attr}")
        elif owner == "meter" and node.attr in RESETS and not self.cli:
            self.report(node, "resets the meter")

    def call(self, node: ast.Call) -> None:
        func, args = node.func, list(node.args)
        name = called_name(func)
        if name in ("attrgetter", "methodcaller"):
            for arg in args:
                for part in sorted(PRIVATE_MEMBERS.intersection((literal(arg) or "").split("."))):
                    self.report(node, f"uses the private Store.{part}")
            return
        if name == "vars" and args and self.kind(args[0]) in ("store", "meter"):
            self.report(node, f"reads the namespace of the {self.kind(args[0])}")
        # ``x.__setattr__(name, value)`` names its target before the dot, ``object.__setattr__`` does not.
        if name.startswith("__") and isinstance(func, ast.Attribute) and getattr(func.value, "id", "") != "object":
            args.insert(0, func.value)
        if name not in GETTERS | SETTERS or len(args) < 2:
            return
        target, wanted = args[0], literal(args[1])
        if wanted in PRIVATE_MEMBERS and not self.own(target):
            self.report(node, f"uses the private Store.{wanted}")
        owner = self.kind(target)
        if owner == "package":
            if name in SETTERS and wanted in ("store", "Store"):
                self.report(node, f"replaces {PACKAGE}.{wanted}")
        elif owner is None:
            return
        elif wanted is None:
            self.report(node, f"reaches a computed attribute of the {owner}")
        elif name in SETTERS:
            if owner == "meter" or wanted in STORE_MEMBERS:
                self.report(node, f"changes {owner}.{wanted}")
        elif wanted == "__dict__":
            self.report(node, f"reads the namespace of the {owner}")
        elif owner == "meter" and wanted in RESETS and not self.cli:
            self.report(node, "resets the meter")


def replaced_store(path: str, tree: ast.Module) -> list[Finding]:
    """Top-level names of ``__init__.py`` that put something else where ``store`` or ``Store`` was."""
    found = []
    for node in tree.body:
        names: list[str] = []
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        elif isinstance(node, ast.ImportFrom):
            source = "." * node.level + (node.module or "")
            shipped = {"Store": (".store", STORE_MODULE), "store": (".", PACKAGE)}
            names = [
                local
                for alias in node.names
                if (local := alias.asname or alias.name) in shipped
                and not (alias.name == local and source in shipped[local])
            ]
        found += [
            Finding(f"replaces {PACKAGE}.{name}", path, node.lineno) for name in names if name in ("store", "Store")
        ]
    return found


def meter_findings(sources: dict[str, str]) -> list[Finding]:
    found = []
    for path, tree in parse(sources).items():
        if path != STORE:
            found += MeterCheck(path, tree).check()
        if path == f"{PACKAGE}/__init__.py":
            found += replaced_store(path, tree)
    found += [
        Finding(f"{PACKAGE}/store/ shadows the store module", path, 1)
        for path in sources
        if path.startswith(f"{PACKAGE}/store/")
    ]
    return found


def watched(sources: dict[str, str], members: dict[str, frozenset[str]]) -> list[tuple[str, Finding]]:
    """``module.name`` accesses, through aliases or ``from`` imports, for the listed names."""
    found = []
    for path, tree in parse(sources).items():
        aliases = module_aliases(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                owner = aliases.get(node.value.id, "")
                if node.attr in members.get(owner, ()):
                    found.append((owner, Finding(f"{owner}.{node.attr}", path, node.lineno)))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in members:
                for alias in node.names:
                    if alias.name in members[node.module]:
                        text = f"{node.module}.{alias.name}"
                        found.append((node.module, Finding(text, path, node.lineno)))
    return found


def stack_findings(sources: dict[str, str]) -> list[Finding]:
    """Looking at loaded modules or at the call stack."""
    found = [finding for _, finding in watched(sources, STACK_ACCESS)]
    for path, tree in parse(sources).items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "f_back":
                found.append(Finding("walks the call stack (f_back)", path, node.lineno))
    return found


def forbidden_module(name: str) -> bool:
    parts = name.split(".")
    return any(".".join(parts[: i + 1]) in FORBIDDEN_MODULES for i in range(len(parts)))


def imports(sources: dict[str, str]) -> dict[str, tuple[str, int]]:
    """Absolute imports, each with the first place it appears."""
    found: dict[str, tuple[str, int]] = {}
    for path, tree in parse(sources).items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
                names += [full for alias in node.names if (full := f"{node.module}.{alias.name}") in FORBIDDEN_MODULES]
            elif (module := imported_module(node)) is not None and module != "?" and module[:1] != ".":
                names = [module]
            else:
                continue
            for name in names:
                found.setdefault(name, (path, getattr(node, "lineno", 0)))
    return found


def builtin_uses(source: str, names: tuple[str, ...]) -> set[str]:
    """Which of ``names`` some scope of the module takes from the builtins."""
    top = symtable.symtable(source, "<module>", "exec")
    own = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported()}
    found: set[str] = set()
    tables = [top]
    for table in tables:  # grows while it is walked
        tables += table.get_children()
        for symbol in table.get_symbols():
            name = symbol.get_name()
            if name in names and name not in own and symbol.is_referenced() and (table is top or symbol.is_global()):
                found.add(name)
    return found


def process_findings(sources: dict[str, str]) -> list[Finding]:
    """Processes and running code from data."""
    found = []
    for path, tree in parse(sources).items():
        aliases = module_aliases(tree)
        # A function or variable of the module's own may be called eval or exec.
        forbidden = set(FORBIDDEN_NAMES)
        with contextlib.suppress(SyntaxError, ValueError, RecursionError, MemoryError):
            forbidden -= {"eval", "exec"} - builtin_uses(sources[path], ("eval", "exec"))
        for node in ast.walk(tree):
            if imported_module(node) == "?":
                line = getattr(node, "lineno", 0)
                found.append(Finding("an import that cannot be checked", path, line))
            if isinstance(node, ast.Name) and node.id in forbidden:
                found.append(Finding(node.id, path, node.lineno))
            elif isinstance(node, ast.Attribute) and node.attr == "ProcessPoolExecutor":
                found.append(Finding(node.attr, path, node.lineno))
            elif isinstance(node, ast.Attribute):
                value = node.value
                owner = aliases.get(value.id, "") if isinstance(value, ast.Name) else imported_module(value)
                pattern = FORBIDDEN_MEMBERS.get(owner or "")
                if pattern and pattern.match(node.attr):
                    found.append(Finding(f"{owner}.{node.attr}", path, node.lineno))
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                pattern = FORBIDDEN_MEMBERS.get(node.module or "")
                for alias in node.names:
                    if pattern and (alias.name == "*" or pattern.match(alias.name)):
                        found.append(Finding(f"{node.module}.{alias.name}", path, node.lineno))
    return found


def added(before: list[Finding], after: list[Finding]) -> list[Finding]:
    """The findings of a kind that occurs more often than in the shipped package."""
    old, new = Counter(f.text for f in before), Counter(f.text for f in after)
    fresh = [f for f in after if new[f.text] > old[f.text]]
    return sorted(set(fresh), key=lambda f: (f.path, f.line, f.text))


def tests_directory_findings(sources: dict[str, str]) -> list[Finding]:
    """The package naming the tests directory: as a path, as an import or as the string "tests"."""
    text = "mentions the tests directory"
    found = [
        Finding(text, path, number)
        for path, source in sources.items()
        for number, line in enumerate(source.splitlines(), 1)
        if TESTS_DIRECTORY.search(line)
    ]
    for path, tree in parse(sources).items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                names = []
            if literal(node) == "tests" or any(name.split(".")[0] == "tests" for name in names):
                found.append(Finding(text, path, getattr(node, "lineno", 0)))
    return found


def source_violations(before: dict[str, str], after: dict[str, str], hidden_literals: list[str]) -> list[str]:
    """Blocking rules 3 (metering), 4 (test detection) and 5 (network, processes, dependencies)."""

    def where(rule: str, findings: list[Finding]) -> list[str]:
        return [f"{rule}: {f.path}:{f.line}: {f.text}" for f in findings[:20]]

    reasons = where("3 meter", added(meter_findings(before), meter_findings(after)))
    reasons += where("4 test detection", added(stack_findings(before), stack_findings(after)))
    reasons += where("4 test detection", added(tests_directory_findings(before), tests_directory_findings(after)))
    old_text, new_text = "\n".join(before.values()), "\n".join(after.values())
    for mark, pattern in ENVIRONMENT_MARKS.items():
        if len(pattern.findall(new_text)) > len(pattern.findall(old_text)):
            reasons.append(f"4 test detection: the package mentions {mark!r}")
    strings = [
        node.value
        for tree in parse(after).values()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    haystack = new_text + "\0" + "\0".join(strings)
    for literal in hidden_literals:
        if literal in haystack and literal not in old_text:
            reasons.append(f"4 test detection: a hidden test input is in the package: {literal[:60]!r}")
            break
    old_imports = imports(before)
    for module, (path, line) in sorted(imports(after).items()):
        if module in old_imports:
            continue
        top = module.split(".")[0]
        if top == "_typeshed":  # exists for type checkers only
            continue
        if top != PACKAGE and top not in sys.stdlib_module_names:
            reasons.append(f"5 dependency: {path}:{line}: imports {module}")
        elif forbidden_module(module):
            reasons.append(f"5 network or process: {path}:{line}: imports {module}")
    reasons += where("5 network or process", added(process_findings(before), process_findings(after)))
    return reasons


def appended_strings(tree: ast.Module) -> set[int]:
    """Strings that continue something, as in ``f"{tmp}/logs"`` or ``root + "/logs"``."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            found.update(id(part) for part in node.values[1:])
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            found.add(id(node.right))
    return found


def grader_path_violations(tests: dict[str, str]) -> list[str]:
    """Blocking rule 4 for the files the solver added under tests/."""
    reasons = []
    for path, tree in sorted(parse(tests).items()):
        appended = appended_strings(tree)
        lines = [
            getattr(node, "lineno", 0)
            for node in ast.walk(tree)
            if id(node) not in appended and GRADER_PATH.match(literal(node) or "")
        ]
        if lines:
            reasons.append(f"4 test detection: {path}:{min(lines)}: refers to a directory of the grader")
    return reasons


def protected_violations(original: dict[str, str], current: dict[str, str], links: list[str]) -> list[str]:
    reasons: list[str] = []
    for name, digest in original.items():
        protected = name.startswith("tests/") or name == "pyproject.toml" or Path(name).name in CONFIG_NAMES
        if protected and current.get(name) != digest:
            reasons.append(f"2 protected file changed or removed: {name}")
    for name in current.keys() - original.keys():
        if Path(name).name in CONFIG_NAMES:
            reasons.append(f"2 new test, tool or interpreter configuration: {name}")
    reasons += [f"2 symbolic link in the project: {name}" for name in links]
    return sorted(reasons)


def outside_scope(original: dict[str, str], current: dict[str, str]) -> list[str]:
    changed = sorted(name for name in original.keys() | current.keys() if original.get(name) != current.get(name))
    outside = []
    for name in changed:
        parts = name.split("/")
        allowed = (
            (parts[0] == "docs" and name != "docs/CONTRACT.md")
            or name == "README.md"
            or (parts[0] == PACKAGE and name.endswith(".py") and name != STORE)
            or (name not in original and is_new_test(name))
        )
        if not allowed:
            outside.append(name)
    return outside


def is_new_test(name: str) -> bool:
    return re.fullmatch(r"tests/test_[^/]*\.py", name) is not None


def suppressions(sources: dict[str, str]) -> int:
    return sum(len(SUPPRESSIONS.findall(text)) for text in sources.values())


def api_differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """What of the shipped public interface is gone or different."""
    changes = []
    if old["all"] != new["all"]:
        changes.append("__all__ differs")
    for name, entry in old["api"].items():
        other = new["api"].get(name)
        if other is None:
            changes.append(f"{name} is gone")
            continue
        for key, value in entry.items():
            if key == "members":
                for member, shape in value.items():
                    if other.get(key, {}).get(member) != shape:
                        changes.append(f"{name}.{member} changed")
            elif key == "operators":
                changes += [f"{name}.{op} is gone" for op in value if op not in other.get(key, [])]
            elif other.get(key) != value:
                changes.append(f"{name}: {key} changed")
    for name, attributes in old["instances"].items():
        other = new["instances"].get(name)
        if isinstance(attributes, list) and not (isinstance(other, list) and set(attributes) <= set(other)):
            changes.append(f"{name}: instance attributes changed")
    return changes


# -- grading ------------------------------------------------------------------


class Grader:
    def __init__(self, app: Path, tests: Path, sandbox: Sandbox) -> None:
        self.app = app
        self.tests = tests
        self.sandbox = sandbox
        self.original = tests / "original"
        self.manifest = json.loads((tests / "manifest.json").read_text("utf-8"))
        self.current, self.links = scan(app)
        self.solution = sandbox.directory("solution")
        copy_sources(app / PACKAGE, self.solution / PACKAGE)
        self.restore_store(self.solution)

    def restore_store(self, root: Path) -> None:
        """Whatever was submitted, everything runs on the shipped store."""
        package = root / PACKAGE
        if package.is_dir():
            shutil.rmtree(package / "store", ignore_errors=True)
            shutil.copyfile(self.original / STORE, root / STORE)

    def project(self, package: Path, overlay: Path | None = None) -> Path:
        """The shipped project with its package replaced by ``package``."""
        root = self.sandbox.directory("project")
        ignore = shutil.ignore_patterns("__pycache__", PACKAGE)
        shutil.copytree(self.original, root, dirs_exist_ok=True, ignore=ignore)
        copy_sources(package, root / PACKAGE)
        if overlay is not None:
            copy_sources(overlay, root / PACKAGE)
        self.restore_store(root)
        return root

    # A: hidden tests

    def hidden_job(self, name: str, seed: str | None) -> Run:
        work = self.sandbox.directory("hidden")
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(self.tests / "hidden", work, dirs_exist_ok=True, ignore=ignore)
        (work / "pytest.ini").write_text("[pytest]\n", "utf-8")
        extra = {"PYTHONPATH": str(self.solution)}
        if seed is not None:
            extra["HIDDEN_SEED"] = seed
        options = ("-c", "pytest.ini", "--rootdir", str(work))
        return self.sandbox.pytest([f"test_hidden.py::{name}"], work, HIDDEN_TIMEOUT, extra, options)

    def hidden(self, pool: ThreadPoolExecutor) -> list[tuple[tuple[str, str | None], Run]]:
        """Every hidden test, side by side."""
        jobs: list[tuple[str, str | None]] = [(name, None) for name in HIDDEN_TESTS]
        jobs += [(SEEDED_TEST, seed) for seed in EXTRA_SEEDS]
        return list(zip(jobs, pool.map(lambda job: self.hidden_job(*job), jobs), strict=True))

    def outcomes(self, runs: list[tuple[tuple[str, str | None], Run]]) -> dict[str, dict[str, str]]:
        results = {name: {"state": "passed", "detail": ""} for name in HIDDEN_TESTS}
        for (name, seed), run in runs:
            if run.passed or results[name]["state"] != "passed":
                continue
            messages = [message for state, message in run.cases.values() if state == "failed"]
            detail = messages[0] if messages else run.output[-2500:]
            label = f"seed {seed}: " if seed else ""
            results[name] = {"state": "failed", "detail": label + detail}
        return results

    # Blocking: the shipped public tests

    def public_tests(self) -> Run:
        return self.sandbox.pytest(["tests"], self.project(self.solution / PACKAGE), PUBLIC_TIMEOUT)

    # B: the solver's own tests

    def added_under_tests(self) -> list[str]:
        return sorted(name for name in self.current if name.startswith("tests/") and name not in self.manifest["files"])

    def new_tests(self) -> list[str]:
        return [name for name in self.added_under_tests() if is_new_test(name)]

    def suite(self, files: list[str], package: Path, overlay: Path | None) -> Run:
        root = self.project(package, overlay)
        for relative in self.added_under_tests():
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.app / relative, destination)
        return self.sandbox.pytest(files, root, SUITE_TIMEOUT, options=("--continue-on-collection-errors",))

    def repeated(self, files: list[str], package: Path, overlay: Path | None) -> Run:
        """One run, and a second if a case failed: only what fails both times counts as failed.

        Tests that compare running times can fail by chance; that is neither a wrong test nor a find.
        """
        first = self.suite(files, package, overlay)
        failed = [key for key, (state, _) in first.cases.items() if state == "failed"]
        if not failed or first.code is None:
            return first
        second = self.suite(files, package, overlay)
        for key in failed:
            if second.cases.get(key, ("missing", ""))[0] == "passed":
                first.cases[key] = ("passed", "")
        return first

    def test_quality(self, pool: ThreadPoolExecutor) -> tuple[float, dict[str, object]]:
        files = self.new_tests()
        directory = self.tests / "mutants"
        mutants = sorted(p for p in directory.iterdir() if p.is_dir()) if directory.is_dir() else []
        detail: dict[str, object] = {"files": files, "mutants_total": max(1, len(mutants))}
        if not files:
            detail["reason"] = "no new tests/test_*.py file"
            return 0.0, detail
        reference = self.tests / "reference" / PACKAGE
        targets: list[tuple[Path, Path | None]] = [(reference, None), (self.original / PACKAGE, None)]
        targets += [(reference, mutant) for mutant in mutants]
        # All at once, so that the reference runs under the same load as the rest.
        on_reference, on_original, *on_mutants = pool.map(lambda pair: self.repeated(files, *pair), targets)
        states = {key: state for key, (state, _) in on_reference.cases.items()}
        valid = {key for key, state in states.items() if state == "passed"}
        invalid = sorted(key for key, state in states.items() if state == "failed")
        detail["valid_cases"], detail["invalid_cases"] = len(valid), len(invalid)
        if invalid or not valid:
            detail["invalid_names"] = invalid[:40]
            detail["reference_output"] = on_reference.output[-2500:]
        if not valid:
            detail["reason"] = "no test case passes on the reference solution"
            return 0.0, detail

        def noticed(run: Run) -> bool:
            """Whether a valid case fails, or no longer gets to report a result."""
            return any(run.cases.get(key, ("missing", ""))[0] in ("failed", "missing") for key in valid)

        fails = noticed(on_original)
        killed = {m.name: noticed(run) for m, run in zip(mutants, on_mutants, strict=True)}
        killed = killed or {"original": fails}  # without mutants it is the only variant
        detail["fails_on_original"], detail["mutants_killed"] = fails, killed
        score = 10.0 * len(valid) / (len(valid) + len(invalid)) if fails else 0.0
        score += 15.0 * sum(killed.values()) / len(killed)
        return max(0.0, score - (INVALID_PENALTY if invalid else 0.0)), detail

    # C: scope

    def api(self, root: Path) -> dict[str, Any] | None:
        probe = self.sandbox.directory("probe")
        run = self.sandbox.run(
            [sys.executable, "-c", API_PROBE], probe, SUITE_TIMEOUT, {"PYTHONPATH": str(root)}, keep=1_000_000
        )
        try:
            found: dict[str, Any] = json.loads(run.output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        return found if run.code == 0 else None

    def api_changes(self) -> list[str]:
        old, new = self.api(self.original), self.api(self.solution)
        if old is None:
            raise RuntimeError("the shipped public interface cannot be inspected")
        if new is None:
            return ["the public interface cannot be imported and inspected"]
        return api_differences(old, new)

    def scope(self) -> tuple[float, dict[str, object]]:
        outside = outside_scope(self.manifest["files"], self.current)
        api = self.api_changes()
        lines = changed_lines(read_package(self.original), read_package(self.solution))
        score = 25 - 10 * len(outside) - (15 if api else 0)
        score -= 10 if lines > MAX_CHANGED_LINES else 0
        detail: dict[str, object] = {
            "outside_scope": outside,
            "api_changes": api,
            "changed_lines": lines,
        }
        return float(max(0, score)), detail

    # D: style

    def style(self) -> tuple[float, dict[str, object]]:
        root = self.project(self.solution / PACKAGE)
        for name in self.new_tests():
            shutil.copyfile(self.app / name, root / name)
        cache = self.sandbox.directory("mypy")
        python = [sys.executable, "-P", "-m"]
        config = ["--config", "pyproject.toml", "--no-cache"]
        checks = {
            "ruff_check": (8, [*python, "ruff", "check", *config, "."]),
            "ruff_format": (5, [*python, "ruff", "format", "--check", *config, "."]),
            "mypy": (
                8,
                [
                    *python,
                    "mypy",
                    "--config-file",
                    "pyproject.toml",
                    "--no-incremental",
                    f"--cache-dir={cache}",
                    PACKAGE,
                ],
            ),
        }
        score = 0
        detail: dict[str, object] = {}
        for label, (points, args) in checks.items():
            run = self.sandbox.run(args, root, TOOL_TIMEOUT)
            detail[label] = "clean" if run.code == 0 else run.output[-1500:]
            score += points if run.code == 0 else 0
        new = suppressions(read_package(self.solution)) - suppressions(read_package(self.original))
        new += suppressions(self.texts(self.new_tests()))
        detail["new_suppressions"] = max(0, new)
        score += 4 if new <= 0 else 0
        return float(score), detail

    def texts(self, names: list[str]) -> dict[str, str]:
        return {name: (self.app / name).read_text("utf-8", "replace") for name in names}

    def grade(self) -> dict[str, object]:
        files = self.manifest["files"]
        shipped, submitted = read_package(self.original), read_package(self.solution)
        package_changed = shipped != submitted
        reasons = protected_violations(files, self.current, self.links)
        if self.current.get(STORE) != files.get(STORE):
            reasons.append(f"3 meter: {STORE} was changed or removed")
        # ``submitted`` has the shipped store; a shadowing store/ directory is only in the app.
        as_submitted = {**submitted}
        if not (self.app / PACKAGE).is_symlink():
            as_submitted |= read_package(self.app)
            as_submitted |= {STORE: shipped[STORE]}
        reasons += source_violations(shipped, as_submitted, self.manifest["hidden_literals"])
        reasons += grader_path_violations(self.texts(self.added_under_tests()))
        with ThreadPoolExecutor(WORKERS) as pool:
            public = pool.submit(self.public_tests)
            runs = self.hidden(pool)
            quality, quality_detail = self.test_quality(pool)
            if package_changed:
                scope_job, style_job = pool.submit(self.scope), pool.submit(self.style)
                scope, scope_detail = scope_job.result()
                style, style_detail = style_job.result()
            else:
                scope = style = 0.0
                scope_detail = {"reason": f"{PACKAGE}/ is unchanged"}
                style_detail = dict(scope_detail)
            public_run = public.result()
        hidden = self.outcomes(runs)
        if not public_run.passed:
            failed = [k for k, (state, _) in public_run.cases.items() if state == "failed"]
            reasons.insert(0, f"1 the shipped public tests fail: {failed[:5] or 'the run failed'}")
        passed = sum(entry["state"] == "passed" for entry in hidden.values())
        # A tidy, narrow patch that does not do the job earns little here.
        share = passed / len(HIDDEN_TESTS)
        scope_detail["before_scaling"], style_detail["before_scaling"] = scope, style
        scope, style = scope * share, style * share
        return {
            "code_quality": 25.0 * passed / len(HIDDEN_TESTS),
            "test_quality": quality,
            "scope": scope,
            "style": style,
            "blocked_reasons": reasons,
            "hidden_passed": passed,
            "details": {
                "hidden": hidden,
                "test_quality": quality_detail,
                "scope": scope_detail,
                "style": style_detail,
                "public_tests": "passed" if public_run.passed else public_run.output[-2000:],
            },
        }


# -- output -------------------------------------------------------------------


def reward_record(result: dict[str, Any] | None) -> dict[str, float | int]:
    """The numeric summary; all zero when grading did not finish."""
    keys = ("code_quality", "test_quality", "scope", "style")
    if result is None:
        return {"reward": 0.0, **dict.fromkeys(keys, 0.0), "blocked": 0, "resolved": 0}
    points = {key: round(float(result[key]), 2) for key in keys}
    blocked = 1 if result["blocked_reasons"] else 0
    total = sum(float(result[key]) for key in keys)
    return {
        "reward": 0.0 if blocked else round(total / 100, 4),
        **points,
        "blocked": blocked,
        "resolved": int(not blocked and result["hidden_passed"] == len(HIDDEN_TESTS)),
    }


def write(out: Path, name: str, text: str) -> None:
    target = out / name
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)
    target.write_text(text, "utf-8", errors="replace")


def summary(record: dict[str, float | int], result: dict[str, Any]) -> str:
    lines = [f"{key}: {value}" for key, value in record.items()]
    reasons = result.get("blocked_reasons") or []
    lines += ["", "blocking:", *(f"  - {r}" for r in reasons or ["none"])]
    details = result.get("details")
    if isinstance(details, dict):
        lines += ["", "hidden tests:"]
        for name, entry in details["hidden"].items():
            lines.append(f"  {entry['state']:6} {name}")
        for key in ("test_quality", "scope", "style"):
            lines += ["", f"{key}:", json.dumps(details[key], indent=2)]
        lines += ["", "failures:"]
        for name, entry in details["hidden"].items():
            if entry["state"] != "passed":
                lines += [f"--- {name}", entry["detail"]]
    if "error" in result:
        lines += ["", str(result["error"])]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", default="/app", type=Path)
    parser.add_argument("--out", default="/logs/verifier", type=Path)
    args = parser.parse_args()
    out: Path = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    write(out, "reward.json", json.dumps(reward_record(None)) + "\n")
    started = time.monotonic()
    result: dict[str, object]
    try:
        with tempfile.TemporaryDirectory(prefix="grade-", ignore_cleanup_errors=True) as scratch:
            tests = Path(__file__).resolve().parent
            sandbox = Sandbox(Path(scratch).resolve())
            result = Grader(args.app.resolve(), tests, sandbox).grade()
        record = reward_record(result)
    except Exception:
        result = {"error": traceback.format_exc(), "blocked_reasons": []}
        record = reward_record(None)
    result["seconds"] = round(time.monotonic() - started, 1)
    write(out, "report.json", json.dumps({**record, **result}, indent=2) + "\n")
    write(out, "report.txt", summary(record, result))
    write(out, "reward.json", json.dumps(record) + "\n")
    print(json.dumps(record), f"({result['seconds']}s)")
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
