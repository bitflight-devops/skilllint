"""PD-series progressive disclosure rules (PD001-PD003).

PD001, PD002, and PD003 detection lives here.  ``ProgressiveDisclosureValidator``
in ``plugin_validator.py`` is a thin wrapper that calls the three rule functions
in order and packages their issues into a ``ValidationResult``; it retains
``can_fix``/``fix``, which are validator concerns rather than rule concerns.

Detection needs filesystem access, not frontmatter, so each rule takes only the
path it inspects.

Rule IDs and default severities:
    +-------+-----------------------------------------------+-----------+
    | ID    | Summary                                       | Severity  |
    +-------+-----------------------------------------------+-----------+
    | PD001 | No references/ directory found                | info      |
    | PD002 | No assets/ directory found                    | info      |
    | PD003 | No scripts/ directory found                   | info      |
    +-------+-----------------------------------------------+-----------+

Import note: ValidationIssue comes from the dependency-light ``models`` module,
so this rule module does not depend on the legacy validation/CLI module.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from skilllint.rule_registry import _make_issue, skilllint_rule
from skilllint.rules.lk_series import _iter_links, _resolve_claude_variables, _strip_code_blocks
from skilllint.source_location import SourceLocation

if TYPE_CHECKING:
    from pathlib import Path

    from skilllint.models import ValidationIssue

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

# PD001 authority: agentskills.io/specification.md, "Optional directories"
# section. Verified via `skilllint docs fetch` — the cached spec's
# `references/` subsection states verbatim: "Contains additional
# documentation that agents can read when needed."
_PD001_REFERENCES_URL = "https://agentskills.io/specification.md#references"

# PD002 authority: agentskills.io/specification.md, "Progressive disclosure"
# section. Verified via `skilllint docs fetch` — the cached spec's `assets/`
# subsection states verbatim: "Contains static resources: Templates ...
# Images ... Data files ...". The spec documents `references/`, `scripts/`,
# and `assets/` as the three optional subdirectories; it never mentions an
# `examples/` directory.
_PD002_ASSETS_URL = "https://agentskills.io/specification.md#assets"

# PD003 authority: agentskills.io/specification.md, "Optional directories"
# section. Verified via `skilllint docs fetch` — the cached spec's
# `scripts/` subsection states verbatim: "Contains executable code that
# agents can run."
_PD003_SCRIPTS_URL = "https://agentskills.io/specification.md#scripts"


def _check_disclosure_dir(path: Path, dir_name: str, code: str) -> list[ValidationIssue]:
    """Report *code* when *dir_name* is missing from a skill directory.

    Shared by PD001-PD003 so the three rules cannot drift on how they locate
    the skill directory or decide a path is out of scope.

    Args:
        path: Skill directory, or a file inside it (a file resolves to its parent).
        dir_name: Progressive disclosure directory to look for.
        code: Rule code to emit when the directory is absent.

    Returns:
        A single info issue when the directory is missing; empty when it exists
        or when the resolved directory is not a skill directory (no SKILL.md).
    """
    skill_dir = path.parent if path.is_file() else path

    # Not a skill directory - skip validation
    if not (skill_dir / "SKILL.md").exists():
        return []

    if (skill_dir / dir_name).exists():
        # No info message needed when directory exists (only report missing directories)
        return []

    return [
        _make_issue(
            field="progressive-disclosure",
            severity="info",
            message=f"No {dir_name}/ directory found (consider adding for documentation)",
            code=code,
            suggestion=f"Create {dir_name}/ directory to organize additional content",
        )
    ]


# ---------------------------------------------------------------------------
# PD001 — No references/ directory found
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PD001",
    severity="info",
    category="progressive-disclosure",
    platforms=["agentskills"],
    authority={"origin": "agentskills.io", "reference": _PD001_REFERENCES_URL},
)
def check_pd001(path: Path) -> list[ValidationIssue]:
    """## PD001 — No references/ directory found

    ## What it does
    Checks whether a skill directory contains a `references/` subdirectory.

    ## Why is this bad?
    Moving detailed documentation into `references/` keeps `SKILL.md` focused
    and supports progressive disclosure.

    ## Example
    ```text
    my-skill/
    └── SKILL.md
    ```

    Use instead:

    ```text
    my-skill/
    ├── SKILL.md
    └── references/
        └── guide.md
    ```

    ## References
    - [Agent Skills Specification: references/](https://agentskills.io/specification.md#references)
    """
    return _check_disclosure_dir(path, "references", "PD001")


# ---------------------------------------------------------------------------
# PD002 — No assets/ directory found
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PD002",
    severity="info",
    category="progressive-disclosure",
    platforms=["agentskills"],
    authority={"origin": "agentskills.io", "reference": _PD002_ASSETS_URL},
)
def check_pd002(path: Path) -> list[ValidationIssue]:
    """## PD002 — No assets/ directory found

    ## What it does
    Checks whether a skill directory contains an `assets/` subdirectory.

    ## Why is this bad?
    Storing static templates, images, and data files in `assets/` keeps
    `SKILL.md` concise and follows the Agent Skills layout.

    ## Example
    ```text
    my-skill/
    └── SKILL.md
    ```

    Use instead:

    ```text
    my-skill/
    ├── SKILL.md
    └── assets/
        └── template.yaml
    ```

    ## References
    - [Agent Skills Specification: assets/](https://agentskills.io/specification.md#assets)
    """
    return _check_disclosure_dir(path, "assets", "PD002")


# ---------------------------------------------------------------------------
# PD003 — No scripts/ directory found
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PD003",
    severity="info",
    category="progressive-disclosure",
    platforms=["agentskills"],
    authority={"origin": "agentskills.io", "reference": _PD003_SCRIPTS_URL},
)
def check_pd003(path: Path) -> list[ValidationIssue]:
    """## PD003 — No scripts/ directory found

    ## What it does
    Checks whether a skill directory contains a `scripts/` subdirectory.

    ## Why is this bad?
    Placing executable helpers in `scripts/` separates runnable code from
    instructions in `SKILL.md`.

    ## Example
    ```text
    my-skill/
    └── SKILL.md
    ```

    Use instead:

    ```text
    my-skill/
    ├── SKILL.md
    └── scripts/
        └── run.py
    ```

    ## References
    - [Agent Skills Specification: scripts/](https://agentskills.io/specification.md#scripts)
    """
    return _check_disclosure_dir(path, "scripts", "PD003")


# Sources: Claude Code skills.md, "Add supporting files"; the linked authoring
# guide, "Structure longer reference files with a table of contents". These are
# recommendations, not loader limits.
SKILL_LINE_RECOMMENDATION = 500
REFERENCE_TOC_LINE_THRESHOLD = 100
_AUTHORING_URL = "https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices"


def _read_markdown(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        # File/read failures have their own diagnostic owners.
        return None


def _local_markdown_links(content: str, origin: Path, skill_root: Path) -> set[Path]:
    targets: set[Path] = set()
    for _, _, destination, _, _, _ in _iter_links(content):
        resolved = _resolve_claude_variables(destination, skill_root)
        if resolved is None:
            continue
        try:
            target = (origin.parent / resolved).resolve()
            if target.suffix.lower() == ".md" and target.is_relative_to(skill_root) and target.is_file():
                targets.add(target)
        except (OSError, ValueError, RuntimeError):
            continue
    return targets


@skilllint_rule(
    "PD004",
    severity="info",
    category="progressive-disclosure",
    platforms=["agentskills"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/skills.md#add-supporting-files",
    },
)
def check_pd004(path: Path) -> list[ValidationIssue]:
    r"""## PD004 — Recommend keeping SKILL.md under 500 lines

    ## What it does
    Checks whether `SKILL.md` exceeds 500 lines.

    ## Why is this bad?
    Oversized `SKILL.md` files consume excessive context window budget on
    every skill invocation instead of loading details on demand.

    ## Example
    Generate a `SKILL.md` with 500 or more lines:

    ```python
    lines = ["---", "name: my-skill", "description: Use when querying the API.", "---"]
    lines.extend(f"- Step {i}" for i in range(1, 510))
    skill_md = "\n".join(lines)
    ```

    Use instead:

    ```markdown
    ---
    name: my-skill
    description: Use when querying the API.
    ---

    See [API reference](references/api.md) for full details.
    ```

    ## References
    - [Claude Code Skills: Add supporting files](https://code.claude.com/docs/en/skills.md#add-supporting-files)
    """
    source = path / "SKILL.md" if path.is_dir() else path
    if source.name != "SKILL.md" or (content := _read_markdown(source)) is None:
        return []
    lines = len(content.splitlines())
    if lines < SKILL_LINE_RECOMMENDATION:
        return []
    return [
        _make_issue(
            field="progressive-disclosure",
            severity="info",
            code="PD004",
            message=f"SKILL.md has {lines} lines; the authoring guide recommends under {SKILL_LINE_RECOMMENDATION}",
            source_location=SourceLocation(path=source),
            suggestion="Move detailed material into directly linked reference files; this is advice, not a loading limit",
        )
    ]


@skilllint_rule(
    "PD005",
    severity="info",
    category="progressive-disclosure",
    platforms=["agentskills"],
    authority={
        "origin": "platform.claude.com",
        "reference": _AUTHORING_URL + "#structure-longer-reference-files-with-a-table-of-contents",
    },
)
def check_pd005(path: Path) -> list[ValidationIssue]:
    r"""## PD005 — Recommend a contents section for linked references over 100 lines

    ## What it does
    Checks whether linked Markdown files under `references/` that exceed 100
    lines include a table of contents or contents heading.

    ## Why is this bad?
    Long reference files without a contents section make it harder for agents
    to scan and jump directly to the relevant section.

    ## Example
    With `SKILL.md` linking to `[API](references/api.md)` where `references/api.md`
    has over 100 lines and no `Contents` / `Table of Contents` section:

    ```python
    ref_md = "# API Reference\n\n## Authentication\n" + ("\nDetails.\n" * 60)
    ```

    Use instead:

    ```markdown
    # API Reference

    ## Contents
    - [Authentication](#authentication)

    ## Authentication
    ...
    ```

    ## References
    - [Agent Skills Best Practices: Structure longer reference files with a table of contents](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices#structure-longer-reference-files-with-a-table-of-contents)
    """
    source = path / "SKILL.md" if path.is_dir() else path
    if source.name != "SKILL.md" or (content := _read_markdown(source)) is None:
        return []
    root = source.parent.resolve()
    issues: list[ValidationIssue] = []
    for target in sorted(_local_markdown_links(content, source, root) - {source.resolve()}):
        reference = _read_markdown(target)
        if reference is None or len(reference.splitlines()) <= REFERENCE_TOC_LINE_THRESHOLD:
            continue
        prose = _strip_code_blocks(reference)
        contents_heading = re.search(r"(?im)^ {0,3}#{1,6}\s+(?:table of contents|contents|toc)\b", prose)
        setext_contents = re.search(r"(?im)^ {0,3}(?:table of contents|contents|toc)[ \t]*\n {0,3}[=-]+[ \t]*$", prose)
        anchor_list = re.search(r"(?m)^\s*(?:[-+*]|\d+[.)])\s+\[[^\]]+\]\(#[^)]+\)", prose)
        if contents_heading or setext_contents or anchor_list:
            continue
        issues.append(
            _make_issue(
                field="progressive-disclosure",
                severity="info",
                code="PD005",
                message=f"Linked reference {target.relative_to(root)} exceeds {REFERENCE_TOC_LINE_THRESHOLD} lines; no contents heading or anchor list detected",
                source_location=SourceLocation(path=target),
                suggestion="Consider a table of contents so a partial read reveals the reference's scope",
            )
        )
    return issues


@skilllint_rule(
    "PD006",
    severity="info",
    category="progressive-disclosure",
    platforms=["agentskills"],
    authority={"origin": "agentskills.io", "reference": "https://agentskills.io/specification.md#file-references"},
)
def check_pd006(path: Path) -> list[ValidationIssue]:
    """## PD006 — Recommend linking nested references directly from SKILL.md

    ## What it does
    Checks for Markdown files in `references/` that are only reachable through
    another reference file rather than linked directly from `SKILL.md`.

    ## Why is this bad?
    Deeply nested reference chains may be missed by agents that only inspect
    links one level deep from `SKILL.md`.

    ## Example
    ```markdown
    <!-- SKILL.md links to references/a.md, which links to references/b.md -->
    See [Guide A](references/a.md).
    ```

    Use instead:

    ```markdown
    <!-- SKILL.md links directly to both reference files -->
    See [Guide A](references/a.md) and [Guide B](references/b.md).
    ```

    ## References
    - [Agent Skills Specification: File references](https://agentskills.io/specification.md#file-references)
    """
    source = path / "SKILL.md" if path.is_dir() else path
    if source.name != "SKILL.md" or (content := _read_markdown(source)) is None:
        return []
    root = source.parent.resolve()
    direct = _local_markdown_links(content, source, root)
    visible = direct | {source.resolve()}
    indirect: set[Path] = set()
    for target in sorted(direct - {source.resolve()}):
        reference = _read_markdown(target)
        if reference is not None:
            indirect.update(_local_markdown_links(reference, target, root) - visible)
    return [
        _make_issue(
            field="progressive-disclosure",
            severity="info",
            code="PD006",
            message=f"Reference {target.relative_to(root)} is linked only through another reference",
            source_location=SourceLocation(path=source),
            suggestion="Link this reference directly from SKILL.md to keep references one level deep",
        )
        for target in sorted(indirect)
    ]


__all__ = ["check_pd001", "check_pd002", "check_pd003", "check_pd004", "check_pd005", "check_pd006"]
