"""Repository-wide contract tests for Ruff-style rule documentation."""

from __future__ import annotations

import pytest

import skilllint.rules  # noqa: F401
from skilllint.fixture_loader import discover_fixtures
from skilllint.rule_docs import render_rule_doc, validate_rule_doc
from skilllint.rule_registry import RULE_REGISTRY, RuleEntry

_ALL_RULES: list[tuple[str, RuleEntry]] = sorted(RULE_REGISTRY.items())


@pytest.mark.parametrize(("code", "entry"), _ALL_RULES, ids=[code for code, _ in _ALL_RULES])
def test_registered_rule_docstring_conforms_to_ruff_contract(code: str, entry: RuleEntry) -> None:
    violations = validate_rule_doc(entry)
    assert violations == [], (
        f"Rule {code} documentation contract failed:\n"
        + "\n".join(f"  - [{v.check}] {v.message}" for v in violations)
    )


@pytest.mark.parametrize(("code", "entry"), _ALL_RULES, ids=[code for code, _ in _ALL_RULES])
def test_rendered_rule_doc_structure_and_fixtures(code: str, entry: RuleEntry) -> None:
    rendered = render_rule_doc(entry)
    assert rendered.startswith(f"## {code} — "), f"{code}: rendered doc must start with '## {code} — '"
    assert "## What it does" in rendered
    assert "## Example" in rendered
    assert "No fixture examples available yet." not in rendered

    fixtures = discover_fixtures(code)
    if fixtures:
        assert "## Fixture examples" in rendered
    else:
        assert "## Fixture examples" not in rendered
