"""FM-series frontmatter validation rules (FM001-FM010).

Functions receive the parsed frontmatter dict, the file path, and the
detected file type string.

Severities:
    "error"   — FM002, FM003, FM005, FM006; FM010 when the name pattern is invalid
    "warning" — FM001 (skills), FM004, FM007; FM010 when skill name mismatches parent directory
    "error"   — FM001 (agents)
    "info"    — FM009
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from skilllint._spec_constants import MAX_NAME_LENGTH
from skilllint.models import ValidationIssue
from skilllint.rule_registry import rule_reference, skilllint_rule

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

_SKILLS_SPEC_URL = "https://docs.anthropic.com/en/docs/claude-code/skills"
_AGENTS_SPEC_URL = "https://docs.anthropic.com/en/docs/claude-code/sub-agents"
# Name pattern: lowercase alphanumeric with hyphens, no leading/trailing/consecutive hyphens.
# Source: skills.md frontmatter reference table — "Lowercase letters, numbers, and hyphens only (max 64 characters)"
# Source: sub-agents.md — "Unique identifier using lowercase letters and hyphens"
_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_CONSECUTIVE_HYPHENS_RE = re.compile(r"--")

# Tool allow/deny field defined by the AgentSkills specification.
# Source: packages/skilllint/schemas/agentskills_io/v1.json — the schema declares
# `allowed-tools` and no other tool field. Named separately from the full set so
# the provenance registry can load exactly the fields this authority defines.
_AGENTSKILLS_TOOL_FIELD_NAMES: tuple[str, ...] = ("allowed-tools",)

# Tool allow/deny fields Claude Code adds on top of the specification.
# Source: sub-agents.md — agent frontmatter declares `tools` and `disallowedTools`.
# Provider-specific, so not drift-checkable against the AgentSkills schema.
_CLAUDE_CODE_TOOL_FIELD_NAMES: tuple[str, ...] = ("tools", "disallowedTools")

# Every field FM007 inspects, across both sources.
_TOOL_FIELD_NAMES: tuple[str, ...] = _AGENTSKILLS_TOOL_FIELD_NAMES + _CLAUDE_CODE_TOOL_FIELD_NAMES


def _make_issue(
    *,
    field: str,
    severity: Literal["error", "warning", "info"],
    message: str,
    code: str,
    suggestion: str | None = None,
    line: int | None = None,
) -> ValidationIssue:
    """Construct a ValidationIssue.

    Args:
        field: Frontmatter field name (or "(file)" / "(yaml)" for structural errors).
        severity: Issue severity.
        message: Human-readable description.
        code: Rule code (e.g., "FM001").
        suggestion: Optional auto-fix hint.
        line: Optional 1-based line number.

    Returns:
        A frozen ValidationIssue instance.
    """
    return ValidationIssue(
        field=field,
        severity=severity,
        message=message,
        code=code,
        docs_url=rule_reference(code),
        suggestion=suggestion,
        line=line,
    )


# ---------------------------------------------------------------------------
# FM001 — Missing required field (name / description)
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM001",
    severity="warning",  # default severity; FM001 is file-type-aware (see function body)
    category="frontmatter",
    platforms=["agentskills"],
    # `reference` omitted: this rule serves skills, agents and commands, whose
    # frontmatter is defined by different vendor pages, so no single URL is
    # correct for every finding it emits. The per-context sources stay in the
    # docstring that `skilllint rule <CODE>` renders, and claim-level provenance
    # lives in schemas/provenance-registry.json.
    authority={"origin": "anthropic.com"},
    # Only the missing/empty-description branch matches the guide's classified
    # behavior — see the "Client behaviour" docstring paragraph below.
    client_load_behavior="skip-skill",
)
def check_fm001(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM001 — Missing required field

    For **agents** (`sub-agents.md`): both `name` and `description` are
    Required: Yes — missing either is a schema error.

    For **skills** (`skills.md`): `name` is optional (falls back to directory
    name) and `description` is "Recommended" — missing either is a warning,
    not a schema error.

    **Source (agents):** sub-agents.md — "name — Required: Yes", "description — Required: Yes"

    **Source (skills):** skills.md — "name — Required: No (uses directory name)",
    "description — Required: Recommended"

    **Fix:** Add the missing `name` and/or `description` field to the frontmatter.

    **Client behaviour:** the client-implementation guide's lenient-validation
    bullets cover only the missing/empty-**description** branch of this rule:
    "Description is missing or empty → skip the skill (a description is
    essential for disclosure), log the error"
    (https://agentskills.io/client-implementation/adding-skills-support#lenient-validation).
    FM001 also fires on a missing `name` and on agent files (where both fields
    are error-severity, not warning) — the guide does not classify those
    branches, so `client_load_behavior` describes only the description branch,
    not everything this rule checks.

    Returns:
        List of ValidationIssue objects, one per missing field; empty when both
        fields are present and non-empty.

    <!-- examples: FM001 -->
    """
    is_agent = file_type == "agent"
    severity: Literal["error", "warning"] = "error" if is_agent else "warning"

    issues: list[ValidationIssue] = []

    name_val = frontmatter.get("name")
    if name_val is None or (isinstance(name_val, str) and not name_val.strip()):
        issues.append(
            _make_issue(
                field="name",
                severity=severity,
                message="Missing required field: name",
                code="FM001",
                suggestion="Add `name: your-name` to the frontmatter block",
            )
        )

    desc_val = frontmatter.get("description")
    if desc_val is None or (isinstance(desc_val, str) and not desc_val.strip()):
        issues.append(
            _make_issue(
                field="description",
                severity=severity,
                message="Missing required field: description",
                code="FM001",
                suggestion="Add `description: <what this does>` to the frontmatter block",
            )
        )

    return issues


# ---------------------------------------------------------------------------
# FM002 — Invalid YAML syntax
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM002",
    severity="error",
    category="frontmatter",
    platforms=["agentskills"],
    authority={"origin": "anthropic.com", "reference": _SKILLS_SPEC_URL},
    client_load_behavior="skip-skill",
)
def check_fm002(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM002 — Invalid YAML syntax

    The frontmatter block between `---` markers must be valid YAML. If the
    YAML cannot be parsed, no frontmatter fields can be extracted and the
    runtime cannot interpret the file.

    **Source:** skills.md — "YAML frontmatter fields between `---` markers"
    implies valid YAML is a structural requirement.

    **Fix:** Correct the YAML syntax in the frontmatter block. Common causes
    are unquoted colons in values (e.g. `description: Foo: bar` — quote it
    as `description: "Foo: bar"`).

    **Client behaviour:** the client-implementation guide's lenient-validation
    bullets state: "YAML is completely unparseable → skip the skill, log the
    error"
    (https://agentskills.io/client-implementation/adding-skills-support#lenient-validation). FM002 fires
    on exactly that condition — completely unparseable frontmatter YAML — so
    this classification covers the whole of what FM002 checks.

    Returns:
        Always an empty list. FM002 is emitted by the YAML parsing layer in
        `validators/frontmatter.py::FrontmatterValidator` before frontmatter is available; this function
        exists for rule metadata registration only.

    <!-- examples: FM002 -->
    """
    return []


# ---------------------------------------------------------------------------
# FM003 — Frontmatter not closed with `---`
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM003",
    severity="error",
    category="frontmatter",
    platforms=["agentskills"],
    authority={"origin": "anthropic.com", "reference": _SKILLS_SPEC_URL},
)
def check_fm003(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM003 — Frontmatter block not found or not closed

    Every capability file must start with a YAML frontmatter block
    delimited by `---` markers. Without this block the runtime cannot
    distinguish configuration from instructions.

    **Source:** skills.md — "Every skill needs a SKILL.md file with two parts:
    YAML frontmatter (between `---` markers)"

    **Fix:** Ensure the file starts with `---`, contains frontmatter fields,
    and is closed with a second `---` line.

    Returns:
        Always an empty list. FM003 is emitted by
        `validators/frontmatter.py::FrontmatterValidator._extract_frontmatter` before frontmatter content
        is available; this function exists for rule metadata registration only.

    <!-- examples: FM003 -->
    """
    return []


# ---------------------------------------------------------------------------
# FM004 — Multiline YAML indicator in description
# ---------------------------------------------------------------------------

# Block-style description (`>-`, `|`, etc.): YAML parsers fold content to a single-line
# string, so we also inspect raw frontmatter text to preserve FM004 coverage.
# YAML's indentation indicator is one digit from 1-9, before or after the
# chomping indicator (ruamel.yaml.scanner.Scanner.scan_block_scalar_indicators).
_FM004_DESCRIPTION_BLOCK_SCALAR = re.compile(
    r"""(?m)^(?:description|'description'|"description")\s*:\s*[|>](?:[1-9][-+]?|[-+][1-9]?)?(?:\s+#.*)?\s*$"""
)


@skilllint_rule(
    "FM004",
    severity="warning",
    category="frontmatter",
    platforms=["agentskills"],
    # No authority: opinion-catalog.json records FM004 as a style preference with
    # no upstream source — the Claude Code runtime accepts block scalars — so
    # violations must not carry a vendor origin.
    fixable=True,
)
def check_fm004(
    frontmatter: dict, path: Path, file_type: str, *, frontmatter_yaml: str | None = None
) -> list[ValidationIssue]:
    """## FM004 — Multiline YAML syntax in description

    The `description` field uses a multiline YAML indicator (`|`, `>`,
    `|-`, or `>-`). The Claude Code runtime accepts this syntax, but
    single-line strings are the documented convention and are easier to read.

    **Source:** skills.md examples show single-line description values.
    No normative clause prohibits multiline syntax — this is a style preference.

    **Fix:** Convert the description to a single-line string:

    ```yaml
    # Before (multiline)
    description: >-
      This skill does something useful.

    # After (single-line)
    description: This skill does something useful.
    ```

    Returns:
        List containing one warning when the description used a block scalar or
        the parsed string still contains a newline; empty otherwise.

    <!-- examples: FM004 -->
    """
    desc = frontmatter.get("description")
    uses_block_scalar = bool(frontmatter_yaml and _FM004_DESCRIPTION_BLOCK_SCALAR.search(frontmatter_yaml))
    folded_multiline = isinstance(desc, str) and ("\n" in desc)
    if uses_block_scalar or folded_multiline:
        return [
            _make_issue(
                field="description",
                severity="warning",
                message="Uses multiline YAML syntax (|, >, |-, >-) — style preference, not a schema requirement",
                code="FM004",
                suggestion="Use single-line string for better readability",
            )
        ]
    return []


# ---------------------------------------------------------------------------
# FM005 — Field type mismatch
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM005",
    severity="error",
    category="frontmatter",
    platforms=["agentskills"],
    authority={"origin": "anthropic.com", "reference": _AGENTS_SPEC_URL},
)
def check_fm005(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM005 — Field type mismatch

    A frontmatter field has the wrong data type. For example, a boolean
    field like `disable-model-invocation` was given a string value, or
    a numeric field like `maxTurns` was given a string.

    **Source:** skills.md frontmatter reference table — each field has an
    expected type (string, boolean, number, specific string values).

    **Source:** sub-agents.md — `model` is string, `maxTurns` is number,
    `background` is boolean.

    **Source:** https://agentskills.io/specification.md#frontmatter — the shared
    skill profile validates the six standard fields. `compatibility` is 1 to 500
    characters, `metadata` maps string keys to string values, and `allowed-tools`
    is a string. Claude-only extension shapes use the separate Claude profile.

    **Fix:** Correct the field value to match the expected type.

    Returns:
        Always an empty list. FM005 is emitted by the Pydantic validation
        layer, `validators/frontmatter.py::_pydantic_error_to_validation_issue`, from ValidationError
        details; this function exists for rule metadata registration only.

    <!-- examples: FM005 -->
    """
    return []


# ---------------------------------------------------------------------------
# FM006 — Invalid enum value
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM006",
    severity="error",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "anthropic.com", "reference": _AGENTS_SPEC_URL},
)
def check_fm006(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM006 — Invalid field value (enum violation)

    A frontmatter field contains a value outside the allowed set. Fields
    like `effort`, `context`, `model`, `permissionMode`, and `isolation`
    have closed enumerations — only specific strings are valid.

    **Source:** skills.md — `effort`: "low", "medium", "high", "max";
    `context`: "fork".

    **Source:** sub-agents.md — `model`: "sonnet", "opus", "haiku", or
    a full model ID or "inherit"; `permissionMode`: "default",
    "acceptEdits", "dontAsk", "bypassPermissions", "plan";
    `isolation`: "worktree".

    **Fix:** Replace the invalid value with one of the allowed values
    listed in the error message.

    Returns:
        Always an empty list. FM006 is emitted by
        `validators/frontmatter.py::_pydantic_error_to_validation_issue` when a Literal constraint fails;
        this function exists for rule metadata registration only.

    <!-- examples: FM006 -->
    """
    return []


# ---------------------------------------------------------------------------
# FM007 — Tools field is a YAML array instead of CSV string
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM007",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "anthropic.com", "reference": _SKILLS_SPEC_URL},
    fixable=True,
)
def check_fm007(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM007 — Tools field is a YAML array (prefer CSV string)

    The `tools` / `allowed-tools` / `disallowedTools` field is written as a
    YAML sequence (list). The Claude Code runtime accepts this, but the
    documented convention is a comma-separated string.

    **Source:** skills.md — `allowed-tools` example: `allowed-tools: Read, Grep, Glob`

    **Source:** sub-agents.md — `tools` example: `tools: Read, Glob, Grep`

    **Fix:** Convert the YAML list to a CSV string:

    ```yaml
    # Before (YAML array — runtime-accepted but non-canonical)
    tools:
      - Read
      - Grep

    # After (CSV string — documented convention)
    tools: Read, Grep
    ```

    Returns:
        List of warning issues, one per tools-variant field that contains a
        YAML list; empty when all tools fields use CSV string format.

    <!-- examples: FM007 -->
    """
    issues: list[ValidationIssue] = []
    for field_name in _TOOL_FIELD_NAMES:
        val = frontmatter.get(field_name)
        if isinstance(val, list):
            issues.append(
                _make_issue(
                    field=field_name,
                    severity="warning",
                    message="Tools field is YAML array — runtime accepts this, but CSV string is preferred style",
                    code="FM007",
                    suggestion="Use format: 'tool1, tool2, tool3'",
                )
            )
    return issues


# ---------------------------------------------------------------------------
# FM009 — Unquoted value containing colon (auto-fixed)
# ---------------------------------------------------------------------------


def _fm009_recovery_warnings(colon_fields: list[str]) -> list[ValidationIssue]:
    """Return one FM009 warning per field that only parsed after colon recovery.

    ``safe_load_yaml_with_colon_fix`` quotes unquoted colon values in memory so
    validation can continue, and returns ``yaml_err=None``. The source file is
    unchanged and still breaks a plain YAML parse, so the recovery has to be
    reported rather than swallowed.

    Args:
        colon_fields: Field names whose values required quoting to parse.

    Returns:
        One FM009 warning per field; empty when no recovery was needed.
    """
    return [
        ValidationIssue(
            field=field_name,
            severity="warning",
            message=(
                f"Unquoted value containing a colon in field '{field_name}' breaks YAML parsing "
                "(parsed here only after quoting it)"
            ),
            code="FM009",
            docs_url=rule_reference("FM009"),
            suggestion=f"Quote the value of '{field_name}', or run with --fix",
        )
        for field_name in colon_fields
    ]


@skilllint_rule(
    "FM009",
    severity="info",
    category="frontmatter",
    platforms=["agentskills"],
    authority={"origin": "anthropic.com", "reference": _SKILLS_SPEC_URL},
    fixable=True,
)
def check_fm009(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM009 — Unquoted value containing colon

    A frontmatter field value contains an unquoted colon (`:`), which breaks
    YAML parsing. The linter recovers by quoting the value so validation can
    continue.

    Reported as a `warning` on a check-only run, where the file on disk is
    still invalid, and as `info` after `--fix` has quoted the value on disk.

    **Source:** YAML specification — colons in unquoted values are interpreted
    as key separators, causing parse errors.

    **Fix:** No action needed — the fix was applied automatically. To prevent
    this in future, quote string values that contain colons:

    ```yaml
    description: "This skill: does something"
    ```

    Returns:
        Always an empty list. FM009 is emitted by `rules/fm_series.py::_fm009_recovery_warnings`
        on a check-only run and by ``validators/frontmatter.py::FrontmatterValidator._queue_fm009_info``
        after auto-fix; this function exists for rule metadata registration
        only.

    <!-- examples: FM009 -->
    """
    return []


# ---------------------------------------------------------------------------
# FM010 — Name field does not match directory name or violates pattern
# ---------------------------------------------------------------------------


@skilllint_rule(
    "FM010",
    severity="error",
    category="frontmatter",
    platforms=["agentskills"],
    # `reference` omitted: this rule serves skills, agents and commands, whose
    # frontmatter is defined by different vendor pages, so no single URL is
    # correct for every finding it emits. The per-context sources stay in the
    # docstring that `skilllint rule <CODE>` renders, and claim-level provenance
    # lives in schemas/provenance-registry.json.
    authority={"origin": "anthropic.com"},
    # Only 2 of FM010's 4 branches (directory mismatch, >64 chars) match the
    # guide's classified behavior — see the "Client behaviour" docstring
    # paragraph below. Charset and consecutive-hyphen branches are unclassified.
    client_load_behavior="warn-and-load",
    fixable=True,
)
def check_fm010(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM010 — Name field does not match directory name or violates naming pattern

    For skills, when the `name` field is present it must match the parent
    directory name. The name must also use only lowercase letters, numbers,
    and hyphens (no consecutive hyphens, no leading/trailing hyphens,
    max 64 characters).

    **Source:** skills.md — "name — Lowercase letters, numbers, and hyphens only
    (max 64 characters)."

    **Source:** sub-agents.md — "name — Unique identifier using lowercase letters
    and hyphens"

    **Fix:** Set `name` to match the parent directory name, using only lowercase
    letters, digits, and hyphens.

    **Client behaviour:** the client-implementation guide's lenient-validation
    bullets classify two of FM010's four branches:
    "Name doesn't match the parent directory name → warn, load anyway" and
    "Name exceeds 64 characters → warn, load anyway"
    (https://agentskills.io/client-implementation/adding-skills-support#lenient-validation).
    FM010 also fires on a disallowed character set and on consecutive hyphens
    — branches the guide's bullets do not enumerate — so `client_load_behavior`
    describes only the directory-mismatch and length branches, not everything
    this rule checks.

    Returns:
        List of error issues describing pattern violations or a directory-name
        mismatch; empty when the name is absent (FM001 covers that case) or
        valid and matching.

    <!-- examples: FM010 -->
    """
    name_val = frontmatter.get("name")
    if name_val is None:
        # FM001 covers the missing-name case; FM010 only fires on present-but-invalid names.
        return []

    name = str(name_val)
    issues: list[ValidationIssue] = []

    # Pattern validation
    if len(name) == 0 or len(name) > MAX_NAME_LENGTH:
        issues.append(
            _make_issue(
                field="name",
                severity="error",
                message=f"Name must be 1-{MAX_NAME_LENGTH} characters (got {len(name)})",
                code="FM010",
                suggestion=f"Shorten the name to {MAX_NAME_LENGTH} characters or less",
            )
        )
    elif _CONSECUTIVE_HYPHENS_RE.search(name):
        issues.append(
            _make_issue(
                field="name",
                severity="error",
                message=f"Name '{name}' must not contain consecutive hyphens",
                code="FM010",
                suggestion="Remove consecutive hyphens from the name",
            )
        )
    elif not _NAME_RE.match(name):
        issues.append(
            _make_issue(
                field="name",
                severity="error",
                message="Must use lowercase letters, numbers, and hyphens only",
                code="FM010",
                suggestion="Use format: lowercase-with-hyphens",
            )
        )

    # Directory name mismatch (skills only; path.name == "SKILL.md")
    if path.name == "SKILL.md" and not issues:
        dir_name = path.parent.name
        if name != dir_name:
            # Error, not warning: the AgentSkills specification requires the match
            # and the retired AS002 graded it an error. FM010 is now its only
            # owner, so downgrading here would leave an invalid layout passing.
            issues.append(
                _make_issue(
                    field="name",
                    severity="error",
                    message=f"'name' field value '{name}' does not match directory name '{dir_name}'",
                    code="FM010",
                    suggestion=f"Set name: {dir_name} to match the directory name",
                )
            )

    return issues


__all__ = [
    "check_fm001",
    "check_fm002",
    "check_fm003",
    "check_fm004",
    "check_fm005",
    "check_fm006",
    "check_fm007",
    "check_fm009",
    "check_fm010",
]
