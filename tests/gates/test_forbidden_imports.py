"""Red-phase gate: forbidden-import / forbidden-call integrity checks.

Replaces the bypassable ``imported & forbidden`` set intersection with a hardened
AST analysis (:mod:`src.pipeline.gate_integrity`): module families, attribute
chains, and names imported from banned modules that are later called.

Import in the target module named by ``specs/gate_contract.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.pipeline.gate_integrity import (
    BYPASS_SOURCES,
    COMPLIANT_SOURCE,
    find_violations,
    violations_in_file,
)

CONTRACT_PATH = Path("specs/gate_contract.json")


@pytest.mark.parametrize("name", sorted(BYPASS_SOURCES))
def test_known_bypass_vectors_are_rejected(name: str) -> None:
    """Every documented bypass vector must be flagged."""
    source = BYPASS_SOURCES[name]
    violations = find_violations(source, filename=f"<vector:{name}>")
    assert violations, f"Bypass vector not detected: {name}"


def test_compliant_module_passes() -> None:
    """A clean scientific module (numpy/pandas/typing only) has no violations."""
    assert find_violations(COMPLIANT_SOURCE, filename="<compliant>") == []


def test_syntax_error_is_a_violation() -> None:
    """Unparseable target code cannot silently pass verification."""
    assert find_violations("def broken(:\n", filename="<broken>")


def test_target_module_has_no_violations() -> None:
    """The contract's target module must satisfy the hardened integrity rules."""
    assert CONTRACT_PATH.exists(), f"Missing gate contract at {CONTRACT_PATH}"
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    target = contract.get("target_module")
    assert target, "gate contract must define 'target_module'"
    violations = violations_in_file(Path(target))
    if not Path(target).exists():
        pytest.fail(f"Red-phase gate failure: target module {target} does not exist.")
    assert not violations, f"Forbidden imports detected in {target}: {violations}"
