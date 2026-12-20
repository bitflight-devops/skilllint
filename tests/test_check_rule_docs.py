"""Tests for scripts/check_rule_docs.py enforcement CLI."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from scripts.check_rule_docs import check_rules, main
from skilllint.rule_registry import RuleEntry

REPO_ROOT = Path(__file__).parent.parent


def test_check_rule_docs_passes_for_live_registry(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main([])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "OK: validated" in captured.out
    assert captured.err == ""


def test_check_rule_docs_rejects_malformed_entry() -> None:
    malformed = RuleEntry(
        id="SK099",
        severity="warning",
        category="skill",
        platforms=["agentskills"],
        docstring="Missing heading and required sections.\n\nReturns:\n    Always an empty list.",
    )
    violations = check_rules({"SK099": malformed})
    checks = {v.check for v in violations}
    assert {"title-heading", "missing-section", "leaked-python-section", "stub-boilerplate"} <= checks


def test_check_rule_docs_script_exits_zero_via_subprocess() -> None:
    proc = subprocess.run(
        [sys.executable, "scripts/check_rule_docs.py", "--rule", "SK010"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "OK: validated 1 rule(s)" in proc.stdout
