#!/usr/bin/env -S uv --quiet run --active --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "skilllint",
# ]
#
# [tool.uv.sources]
# skilllint = { path = "..", editable = true }
# ///
"""Validate every registered rule's docstring against the Ruff-style contract.

Usage::

    uv run python scripts/check_rule_docs.py
    uv run python scripts/check_rule_docs.py --rule SK010
"""

from __future__ import annotations

import argparse
import sys

import skilllint.rules  # noqa: F401
from skilllint.rule_docs import RuleDocViolation, validate_rule_doc
from skilllint.rule_registry import RULE_REGISTRY, RuleEntry


def check_rules(
    registry: dict[str, RuleEntry] | None = None,
    *,
    rule_filter: str | None = None,
) -> list[RuleDocViolation]:
    """Return all rule documentation contract violations across *registry*."""
    target_registry = RULE_REGISTRY if registry is None else registry
    if rule_filter is not None:
        normalized = rule_filter.upper()
        entry = target_registry.get(normalized)
        if entry is None:
            return [RuleDocViolation(normalized, "unknown-rule", f"Unknown rule ID: {normalized}")]
        return validate_rule_doc(entry)

    violations: list[RuleDocViolation] = []
    for _code, entry in sorted(target_registry.items()):
        violations.extend(validate_rule_doc(entry))
    return violations


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for validating rule documentation contracts."""
    parser = argparse.ArgumentParser(description="Validate Ruff-style rule documentation contract.")
    parser.add_argument("--rule", help="Validate a single rule code (e.g., SK010).")
    args = parser.parse_args(argv)

    violations = check_rules(rule_filter=args.rule)
    if violations:
        for violation in violations:
            print(f"{violation.rule_id} [{violation.check}]: {violation.message}", file=sys.stderr)
        return 1

    count = 1 if args.rule else len(RULE_REGISTRY)
    print(f"OK: validated {count} rule(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
