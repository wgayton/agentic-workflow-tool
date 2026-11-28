"""Hardened AST analysis of forbidden imports and call forms in target modules.

The naive ``imported & forbidden`` set-intersection check is bypassable
(``import os; os.system(...)``, ``from os import system``, ``import urllib.request``,
``__import__("subprocess")``, ``eval``/``exec``/``compile``).  This module inspects
the *actual syntax tree*: every ``import``/``from`` statement, every ``Call`` node's
static callee path, and every name imported from a banned module that is later called.
"""

from __future__ import annotations

import ast
from pathlib import Path

#: Banned module roots -- subprocess/network/dynamic-execution families.
FORBIDDEN_IMPORT_ROOTS: frozenset[str] = frozenset(
    {
        "subprocess",
        "os",
        "urllib",
        "socket",
        "http",
        "requests",
        "httpx",
        "importlib",
        "ctypes",
        "multiprocessing",
        "xmlrpc",
        "ftplib",
        "smtplib",
        "telnetlib",
        "asyncio",
    }
)

#: Banned bare-name calls (dynamic execution / import machinery).
FORBIDDEN_CALL_NAMES: frozenset[str] = frozenset(
    {"eval", "exec", "compile", "__import__", "breakpoint"}
)

#: Banned dotted call paths, matched on the full attribute chain.
FORBIDDEN_CALL_ATTRS: frozenset[str] = frozenset(
    {
        "os.system",
        "os.popen",
        "os.execv",
        "os.execve",
        "os.execvp",
        "os.spawnv",
        "os.spawnl",
        "os.posix_spawn",
        "os.startfile",
        "importlib.import_module",
        "subprocess.run",
        "subprocess.call",
        "subprocess.Popen",
        "subprocess.check_call",
        "subprocess.check_output",
        "urllib.request.urlopen",
    }
)


def _attr_chain(node: ast.AST) -> str | None:
    """Return ``a.b.c`` for a static attribute chain, else ``None``."""
    parts: list[str] = []
    current: ast.AST | None = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return ".".join(reversed(parts))


def _module_root(dotted: str) -> str:
    return dotted.split(".", 1)[0]


def _iter_calls(tree: ast.AST) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)]


def find_violations(source: str, filename: str = "<string>") -> list[str]:
    """Return a sorted list of human-readable violations found in ``source``.

    An empty list means the source passed the hardened integrity check.
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:  # a module that does not parse cannot be verified
        return [f"SyntaxError: {exc}"]

    violations: set[str] = set()

    # Names bound by ``from <banned> import x`` -- calling them is banned.
    banned_from_names: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = _module_root(alias.name)
                if root in FORBIDDEN_IMPORT_ROOTS:
                    violations.add(f"forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = _module_root(module)
            if root in FORBIDDEN_IMPORT_ROOTS:
                violations.add(f"forbidden import: from {module} import {node.names[0].name}")
                for alias in node.names:
                    banned_from_names.add(alias.asname or alias.name)

    for call in _iter_calls(tree):
        func = call.func
        if isinstance(func, ast.Name):
            if func.id in FORBIDDEN_CALL_NAMES:
                violations.add(f"forbidden call: {func.id}()")
            elif func.id in banned_from_names:
                violations.add(f"forbidden call: {func.id}() imported from a banned module")
        elif isinstance(func, ast.Attribute):
            chain = _attr_chain(func)
            if chain is not None and (
                chain in FORBIDDEN_CALL_ATTRS or _module_root(chain) in FORBIDDEN_IMPORT_ROOTS
            ):
                violations.add(f"forbidden call: {chain}()")

    return sorted(violations)


def violations_in_file(path: Path) -> list[str]:
    """Run the hardened check on a file. Missing file counts as a violation."""
    if not path.exists():
        return [f"target module does not exist: {path}"]
    return find_violations(path.read_text(encoding="utf-8"), filename=str(path))


def check_target_module(contract: dict[str, object]) -> list[str]:
    """Run the hardened check against the ``target_module`` named in a contract."""
    target = contract.get("target_module")
    if not isinstance(target, str) or not target:
        return ["contract missing 'target_module'"]
    return violations_in_file(Path(target))


# Bypass vectors that MUST be rejected -- used by the gate suite and unit tests.
BYPASS_SOURCES: dict[str, str] = {
    "import subprocess": "import subprocess\n",
    "from os import system": "from os import system\nsystem('id')\n",
    "import os + os.system": "import os\nos.system('id')\n",
    "os.popen": "import os\nos.popen('id')\n",
    "urllib.request": "import urllib.request\nurllib.request.urlopen('http://x')\n",
    "from urllib import request": "from urllib import request\nrequest.urlopen('http://x')\n",
    "urllib.parse": "import urllib.parse\n",
    "socket": "import socket\ns = socket.socket()\n",
    "http.client": "import http.client\nhttp.client.HTTPConnection('x')\n",
    "requests": "import requests\nrequests.get('http://x')\n",
    "httpx": "import httpx\nhttpx.get('http://x')\n",
    "__import__": "__import__('subprocess')\n",
    "importlib": "import importlib\nimportlib.import_module('socket')\n",
    "eval": "eval('1 + 1')\n",
    "exec": "exec('pass')\n",
    "compile": "compile('1', '<s>', 'exec')\n",
    "from subprocess import run": "from subprocess import run\nrun(['ls'])\n",
    "ctypes": "import ctypes\n",
    "subprocess.Popen": "import subprocess\nsubprocess.Popen(['ls'])\n",
}

COMPLIANT_SOURCE = (
    "from __future__ import annotations\n"
    "import numpy as np\n"
    "import pandas as pd\n"
    "from typing import Any\n"
    "def f(x: np.ndarray) -> Any:\n"
    "    return pd.DataFrame({'x': x})\n"
)
