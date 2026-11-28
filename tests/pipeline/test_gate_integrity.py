"""Unit tests for the hardened forbidden-import analyzer (src/pipeline/gate_integrity.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.pipeline.gate_integrity import (
    BYPASS_SOURCES,
    FORBIDDEN_CALL_ATTRS,
    FORBIDDEN_IMPORT_ROOTS,
    find_violations,
    violations_in_file,
)


@pytest.mark.parametrize("name", sorted(BYPASS_SOURCES))
def test_each_bypass_vector_is_flagged(name: str) -> None:
    src = BYPASS_SOURCES[name]
    assert find_violations(src), f"{name} was not flagged"


def test_attribute_chain_detection() -> None:
    v = find_violations("import subprocess\nsubprocess.run(['ls'])\n")
    assert any("subprocess.run" in x for x in v)


def test_bare_banned_call_names() -> None:
    for stmt in ("eval('1')", "exec('pass')", "compile('1','s','exec')", "__import__('os')"):
        assert find_violations(stmt), stmt


def test_clean_module_has_no_violations() -> None:
    assert (
        find_violations(
            "import numpy as np\nfrom math import sqrt\n\ndef f(x): return np.sqrt(x)\n"
        )
        == []
    )


def test_missing_file_is_a_violation(tmp_path: Path) -> None:
    assert violations_in_file(tmp_path / "nope.py")


def test_contract_lists_match_analyzer() -> None:
    """specs/gate_contract.json families must be exactly the analyzer's roots."""
    contract = json.loads(Path("specs/gate_contract.json").read_text(encoding="utf-8"))
    assert set(contract["forbidden_imports"]) == set(FORBIDDEN_IMPORT_ROOTS)
    for call in contract["forbidden_calls"]:
        assert call in FORBIDDEN_CALL_ATTRS or call in {
            "eval",
            "exec",
            "compile",
            "__import__",
            "breakpoint",
        }


def test_target_module_passes(tmp_path: Path) -> None:
    contract = json.loads(Path("specs/gate_contract.json").read_text(encoding="utf-8"))
    target = Path(contract["target_module"])
    assert violations_in_file(target) == [], f"target module {target} has violations"
