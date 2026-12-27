"""Generate a benchmark fixture zip with fixable skill and agent frontmatter.

Creates ``tests/fixtures/benchmark-plugin-violations.zip`` (or a custom path via
``--output``) with 200 documents that exercise the CLI's auto-fixable rules:

- FM004: agent description using a multiline YAML indicator
- FM007: agent ``tools:`` written as a YAML list
- FM009: skill description containing an unquoted colon

Usage::

    uv run python scripts/generate_violations_fixture.py
    uv run python scripts/generate_violations_fixture.py --output path/to/out.zip --count 50
"""

from __future__ import annotations

import argparse
import json
import zipfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_OUTPUT: Final[Path] = Path("tests/fixtures/benchmark-plugin-violations.zip")
DEFAULT_COUNT: Final[int] = 200

CAPABILITY_BODY: Final[str] = """\
# {title}

## Overview

This document demonstrates violation pattern **{violation}** for benchmark testing.
It contains realistic markdown body content so that the linter processes a
representative file size when scanning the plugin.

## Role Identification (Mandatory)

The model must identify its ROLE_TYPE before proceeding with any task.

## When to Use This Skill

Use this skill when you need to:

- Perform the primary task associated with {title}
- Coordinate related sub-tasks across multiple agents
- Validate outputs against acceptance criteria
- Report results in a structured format

## Core Behaviour

1. Receive the task description from the orchestrator.
2. Analyse the inputs and identify required resources.
3. Execute the task using available tools.
4. Return structured results with clear success/failure indicators.

## Output Format

Results are always returned as a structured summary containing:

- Status: success or failure
- Details: human-readable explanation
- Artifacts: any files or data produced

## Notes

- Always verify inputs before processing.
- Prefer idempotent operations where possible.
- Log progress at each major step.
- This file is intentionally verbose for benchmark purposes.
"""


# ---------------------------------------------------------------------------
# Violation types
# ---------------------------------------------------------------------------


class ViolationType(StrEnum):
    """Enumeration of the supported violation types."""

    FM004 = "FM004"
    FM007 = "FM007"
    FM009 = "FM009"


# Cycle order matches the task specification (1-indexed skill numbering).
VIOLATION_CYCLE: Final[list[ViolationType]] = [ViolationType.FM004, ViolationType.FM007, ViolationType.FM009]


# ---------------------------------------------------------------------------
# Frontmatter builders
# ---------------------------------------------------------------------------


def _fm004_frontmatter(n: int) -> str:
    """Return frontmatter with a multiline YAML indicator in description (FM004).

    Args:
        n: Document number (1-based).

    Returns:
        YAML frontmatter string without surrounding ``---`` delimiters.
    """
    return f"""\
name: violations-{n}
description: >-
  Use when exercising the multiline description fixer for benchmark case {n}."""


def _fm007_frontmatter(n: int) -> str:
    """Return agent frontmatter with ``tools:`` as a YAML list instead of CSV.

    Args:
        n: Document number (1-based).

    Returns:
        YAML frontmatter string without surrounding ``---`` delimiters.
    """
    return f"""\
name: violations-{n}
description: Use when exercising the agent tool list fixer for benchmark case {n}.
tools:
  - Read
  - Write
  - Edit"""


def _fm009_frontmatter(n: int) -> str:
    """Return frontmatter with an unquoted colon in the description value (FM009).

    Args:
        n: Document number (1-based).

    Returns:
        YAML frontmatter string without surrounding ``---`` delimiters.
    """
    return f"""\
name: violations-{n}
description: Use when exercising benchmark case {n}: quote this description."""


_FRONTMATTER_BUILDERS = {
    ViolationType.FM004: _fm004_frontmatter,
    ViolationType.FM007: _fm007_frontmatter,
    ViolationType.FM009: _fm009_frontmatter,
}


# ---------------------------------------------------------------------------
# Skill content assembly
# ---------------------------------------------------------------------------


def fixture_path(n: int, violation: ViolationType) -> str:
    """Return a portable archive path for an input the CLI can repair."""
    if violation is ViolationType.FM009:
        return f"skills/violations-{n}/SKILL.md"
    # The CLI preserves accepted block scalars and list metadata in Claude skills.
    return f"agents/violations-{n}.md"


def build_capability_md(n: int, violation: ViolationType) -> str:
    """Assemble Markdown with one intended fixable violation.

    Args:
        n: Document number (1-based).
        violation: The violation type to inject into the frontmatter.

    Returns:
        Full file content including YAML frontmatter and markdown body.
    """
    frontmatter = _FRONTMATTER_BUILDERS[violation](n)
    title = f"Benchmark Violation {n}"
    body = CAPABILITY_BODY.format(title=title, violation=violation.value)
    return f"---\n{frontmatter}\n---\n\n{body}"


# ---------------------------------------------------------------------------
# Plugin JSON
# ---------------------------------------------------------------------------


def build_plugin_json(count: int) -> str:
    """Build the ``plugin.json`` content describing the generated inputs.

    The schema matches the existing benchmark fixture exactly.

    Args:
        count: Total number of documents in the plugin.

    Returns:
        JSON string for the ``plugin.json`` file.
    """
    data = {
        "name": "benchmark-violations-plugin",
        "version": "1.0.0",
        "description": f"Synthetic plugin with {count} skills and agents containing fixable frontmatter violations for benchmarking skilllint auto-fix performance",
    }
    return json.dumps(data, indent=2)


# ---------------------------------------------------------------------------
# Zip generation
# ---------------------------------------------------------------------------


@dataclass
class ViolationSummary:
    """Summary of injected violations produced during zip generation.

    Attributes:
        total_files: Total number of documents written.
        counts: Per-violation count mapping.
    """

    total_files: int = 0
    counts: dict[ViolationType, int] = field(default_factory=dict)

    def record(self, violation: ViolationType) -> None:
        """Record one occurrence of *violation*.

        Args:
            violation: The violation type that was injected.
        """
        self.total_files += 1
        self.counts[violation] = self.counts.get(violation, 0) + 1


def generate_zip(output: Path, count: int) -> ViolationSummary:
    """Generate the violations benchmark fixture zip file.

    Args:
        output: Destination path for the zip file.
        count: Number of documents to generate.

    Returns:
        Summary of injected violations.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    summary = ViolationSummary()

    with zipfile.ZipFile(output, "w") as zf:
        zf.writestr(zipfile.ZipInfo("plugin.json"), build_plugin_json(count), compress_type=zipfile.ZIP_DEFLATED)

        for n in range(1, count + 1):
            violation = VIOLATION_CYCLE[(n - 1) % len(VIOLATION_CYCLE)]
            content = build_capability_md(n, violation)
            zf.writestr(zipfile.ZipInfo(fixture_path(n, violation)), content, compress_type=zipfile.ZIP_DEFLATED)
            summary.record(violation)

    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args() -> argparse.Namespace:
    """Parse command-line arguments.

    Returns:
        Parsed argument namespace.
    """
    parser = argparse.ArgumentParser(
        description="Generate a benchmark fixture zip with fixable frontmatter violations.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT, help="Destination path for the generated zip file."
    )
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="Number of documents to generate.")
    return parser.parse_args()


def main() -> None:
    """Entry point: parse arguments, generate the zip, and print a summary."""
    args = _parse_args()
    output: Path = args.output
    count: int = args.count

    print(f"Generating {count} documents -> {output}")
    summary = generate_zip(output, count)

    print(f"\nDone. Wrote {output} ({output.stat().st_size:,} bytes)")
    print(f"Total files: {summary.total_files}")
    print("\nViolation breakdown:")
    for violation_type in VIOLATION_CYCLE:
        n = summary.counts.get(violation_type, 0)
        print(f"  {violation_type.value:<12} {n:>4} files")


if __name__ == "__main__":
    main()
