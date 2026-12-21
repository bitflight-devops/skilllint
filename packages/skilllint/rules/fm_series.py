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
    severity="error",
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
    registration_only=True,
)
def check_fm001(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM001 — Missing required field

    ## What it does
    Checks that required `name` and `description` fields are present and
    non-empty in frontmatter: missing `description` on skills and missing
    `name` or `description` on agents are reported as errors (missing `name`
    on skills is reported separately by `AS001`).

    ## Why is this bad?
    Without `name` and `description`, clients cannot reliably identify,
    display, or route the skill or subagent.

    ## Example
    ```yaml
    ---
    name: my-skill
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: Summarize pull requests concisely
    ---
    ```

    ## Client behaviour
    The AgentSkills client-implementation guide's lenient-validation bullets
    cover only the missing/empty-`description` branch of this rule:
    "Description is missing or empty → skip the skill (a description is
    essential for disclosure), log the error"
    (https://agentskills.io/client-implementation/adding-skills-support#lenient-validation).
    FM001 also fires on a missing `name` and on agent files (where both fields
    are error-severity, not warning) — the guide does not classify those
    branches, so `client_load_behavior` describes only the description branch.

    ## References
    - [Claude Code Skills](https://docs.anthropic.com/en/docs/claude-code/skills)
    - [Claude Code Sub-agents](https://docs.anthropic.com/en/docs/claude-code/sub-agents)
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
    registration_only=True,
)
def check_fm002(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM002 — Invalid YAML syntax

    ## What it does
    Reports frontmatter blocks between `---` markers that cannot be parsed as
    valid YAML.

    ## Why is this bad?
    When frontmatter YAML fails to parse, no metadata fields can be extracted
    and the runtime cannot load or interpret the file.

    ## Example
    ```yaml
    ---
    name: my-skill
    description: "Unterminated quoted description
    metadata: {invalid: [unclosed
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: "Valid quoted description"
    metadata:
      owner: platform
    ---
    ```

    ## Client behaviour
    The AgentSkills client-implementation guide's lenient-validation bullets
    state: "YAML is completely unparseable → skip the skill, log the error"
    (https://agentskills.io/client-implementation/adding-skills-support#lenient-validation).
    FM002 fires on completely unparseable frontmatter YAML, so this
    classification covers the whole of what FM002 checks.

    ## References
    - [Claude Code Skills](https://docs.anthropic.com/en/docs/claude-code/skills)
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
    registration_only=True,
)
def check_fm003(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM003 — Frontmatter block not found or not closed

    ## What it does
    Checks that a capability file starts with a `---` YAML frontmatter fence
    and closes it with a matching `---` line.

    ## Why is this bad?
    Without a closed frontmatter block, the runtime cannot separate metadata
    from Markdown instructions and will not load the capability.

    ## Example
    ```markdown
    name: my-skill
    description: Summarize pull requests
    ```

    Use instead:

    ```markdown
    ---
    name: my-skill
    description: Summarize pull requests
    ---
    ```

    ## References
    - [Claude Code Skills](https://docs.anthropic.com/en/docs/claude-code/skills)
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

    ## What it does
    Flags `description` fields that use YAML block scalar indicators (`|`, `>`,
    `|-`, or `>-`) or contain embedded newlines.

    ## Why is this bad?
    While the Claude Code runtime accepts block scalars, single-line strings
    are the documented convention and keep skill listings compact and
    consistent.

    ## Example
    ```yaml
    ---
    name: my-skill
    description: >-
      This skill does something useful.
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: This skill does something useful.
    ---
    ```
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
    registration_only=True,
)
def check_fm005(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM005 — Field type mismatch

    ## What it does
    Reports frontmatter fields whose YAML value does not match the expected
    schema type (for example, a string where a boolean or integer is expected).

    ## Why is this bad?
    Type mismatches cause schema validation failures or unexpected runtime
    coercion when loading skills and subagents.

    ## Example
    ```yaml
    ---
    name: my-skill
    description: Use this skill when verifying frontmatter types.
    metadata: not-a-dict
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: Use this skill when verifying frontmatter types.
    metadata:
      version: "1"
    ---
    ```

    ## References
    - [Claude Code Sub-agents](https://docs.anthropic.com/en/docs/claude-code/sub-agents)
    - [AgentSkills Specification: Frontmatter](https://agentskills.io/specification.md#frontmatter)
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
    registration_only=True,
)
def check_fm006(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM006 — Invalid field value (enum violation)

    ## What it does
    Reports frontmatter fields such as `effort`, `context`, `model`,
    `permissionMode`, or `isolation` whose value is outside the allowed
    enumeration.

    ## Why is this bad?
    Unrecognized enum values are rejected by the runtime or silently fall back
    to default behavior instead of applying the intended configuration.

    ## Example
    In `agents/reviewer.md`:

    ```yaml
    ---
    name: reviewer
    description: Use when reviewing pull requests.
    permissionMode: alien
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: reviewer
    description: Use when reviewing pull requests.
    permissionMode: plan
    ---
    ```

    ## References
    - [Claude Code Sub-agents](https://docs.anthropic.com/en/docs/claude-code/sub-agents)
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

    ## What it does
    Flags `tools`, `allowed-tools`, and `disallowedTools` frontmatter fields
    written as a YAML sequence rather than a comma-separated string.

    ## Why is this bad?
    Although the Claude Code runtime accepts YAML arrays, a comma-separated
    string is the documented convention across skills and subagents.

    ## Example
    ```yaml
    ---
    name: my-agent
    tools:
      - Read
      - Grep
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-agent
    tools: Read, Grep
    ---
    ```

    ## References
    - [Claude Code Skills](https://docs.anthropic.com/en/docs/claude-code/skills)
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
    registration_only=True,
)
def check_fm009(frontmatter: dict, path: Path, file_type: str) -> list[ValidationIssue]:
    """## FM009 — Unquoted value containing colon

    ## What it does
    Reports unquoted frontmatter string values that contain a colon (`:`),
    which the linter recovers by quoting during YAML parsing.

    ## Why is this bad?
    In YAML, an unquoted colon followed by a space is parsed as a nested
    mapping key separator, causing syntax errors or corrupted field values.

    ## Example
    ```yaml
    ---
    name: my-skill
    description: This skill: does something
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: "This skill: does something"
    ---
    ```

    ## References
    - [Claude Code Skills](https://docs.anthropic.com/en/docs/claude-code/skills)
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

    ## What it does
    Checks that a present `name` field uses only lowercase letters, numbers,
    and single hyphens (no leading, trailing, or consecutive hyphens, max 64
    characters) and, for skills, matches the parent directory name.

    ## Why is this bad?
    Invalid characters or directory-name mismatches break skill discovery,
    slash-command naming, and cross-client portability.

    ## Example
    ```yaml
    ---
    name: My_Skill--v2
    description: Summarize pull requests
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill-v2
    description: Summarize pull requests
    ---
    ```

    ## Client behaviour
    The AgentSkills client-implementation guide's lenient-validation bullets
    classify two of FM010's four branches: "Name doesn't match the parent
    directory name → warn, load anyway" and "Name exceeds 64 characters →
    warn, load anyway"
    (https://agentskills.io/client-implementation/adding-skills-support#lenient-validation).
    FM010 also fires on disallowed characters and consecutive hyphens —
    branches the guide's bullets do not enumerate — so `client_load_behavior`
    describes only the directory-mismatch and length branches.

    ## References
    - [AgentSkills Specification: Frontmatter](https://agentskills.io/specification#frontmatter)
    - [Claude Code Skills](https://docs.anthropic.com/en/docs/claude-code/skills)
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
