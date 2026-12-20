"""SL-series symlink validation rules (SL001).

SL001 detection lives here. ``SymlinkTargetValidator`` in
``validators/symlinks.py`` is a thin wrapper that calls ``check_sl001`` and
packages the result; it retains the auto-fix, which mutates the filesystem
and is a validator concern rather than a rule concern.

Detection needs filesystem access, not frontmatter, so ``check_sl001`` takes
the path it inspects.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | SL001 | Symlink target has trailing whitespace/newlines           | error     |
    +-------+-----------------------------------------------------------+-----------+

Import note: ValidationIssue comes from the dependency-light ``models`` module,
so this rule module does not depend on the legacy validation/CLI module.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from skilllint.rule_registry import _make_issue, skilllint_rule

if TYPE_CHECKING:
    from skilllint.models import ValidationIssue

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------


def iter_symlinks(path: Path) -> list[Path]:
    """Return every symlink at or under *path*.

    When *path* is itself a symlink, returns ``[path]``. When *path* is a
    directory, returns all symlinks found by ``os.walk``, which does not
    follow symlinks by default.

    Shared with ``SymlinkTargetValidator.fix``, so detection and repair always
    agree on which symlinks are in scope.

    Args:
        path: Starting path to search for symlinks.

    Returns:
        List of symlink paths found.
    """
    symlinks: list[Path] = []

    if path.is_symlink():
        symlinks.append(path)
        return symlinks

    if path.is_dir():
        for root, dirs, files in os.walk(path, followlinks=False):
            root_path = Path(root)
            for name in dirs + files:
                candidate = root_path / name
                if candidate.is_symlink():
                    symlinks.append(candidate)

    return symlinks


# ---------------------------------------------------------------------------
# SL001 — Symlink target has trailing whitespace/newlines
# ---------------------------------------------------------------------------


@skilllint_rule(
    "SL001",
    severity="error",
    category="symlink",
    platforms=["agentskills"],
    # No authority: no vendor doc addresses malformed symlink targets. A
    # trailing-whitespace/newline target is skilllint's own filesystem
    # robustness check, not a claim traceable to an upstream spec.
    fixable=True,
)
def check_sl001(path: Path) -> list[ValidationIssue]:
    r"""## SL001 — Symlink target has trailing whitespace or newlines

    ## What it does
    Checks symlinks under the validated path for target strings containing
    trailing whitespace or newline characters.

    ## Why is this bad?
    Symlinks with trailing whitespace or newlines in their target cause
    `Path.resolve()`, `is_file()`, and `is_dir()` to fail silently or raise
    errors, producing false-positive failures in downstream validators.

    ## Example
    ```bash
    ln -s $'../../skills/uv\n' path/to/symlink
    ```

    Use instead:

    ```bash
    ln -s ../../skills/uv path/to/symlink
    ```

    ## Fix
    Run `skilllint check --fix` to strip trailing whitespace and recreate the
    symlink automatically when the cleaned target resolves to an existing path.
    """
    issues: list[ValidationIssue] = []

    for symlink_path in iter_symlinks(path):
        try:
            raw_target = str(Path(symlink_path).readlink())
        except OSError:
            continue

        if raw_target != raw_target.rstrip():
            clean_target = raw_target.rstrip()
            issues.append(
                _make_issue(
                    field=str(symlink_path),
                    severity="error",
                    message=(
                        f"Symlink target has trailing whitespace: "
                        f"{symlink_path!s} -> {raw_target!r} "
                        f"(should be {clean_target!r})"
                    ),
                    code="SL001",
                    suggestion=(
                        "Run with --fix to strip trailing whitespace and recreate the symlink, "
                        'or run: python3 -c "'
                        f"import os; p='{symlink_path}'; t=os.readlink(p).rstrip(); "
                        'os.remove(p); os.symlink(t, p)"'
                    ),
                )
            )

    return issues


__all__ = ["check_sl001", "iter_symlinks"]
