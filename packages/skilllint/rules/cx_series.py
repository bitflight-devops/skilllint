"""CX-series Codex platform file validation rules (CX001-CX002).

Architectural note — adapter-backed series:
    CX is one of two rule series (the other is CU) where detection was
    originally owned by a platform adapter rather than the core validator.
    Per architect spec §3.3, the resolution is: this series module OWNS the
    validator logic and the @skilllint_rule registration; the codex adapter
    imports ``validate_codex_content`` and converts its output to
    ``list[dict]`` at the adapter boundary.

    Unlike CU (which validates frontmatter dicts), CX validates raw file
    content strings: CX001 checks AGENTS.md non-emptiness and CX002 checks
    prefix_rule() field names in .rules files.

    CX001/CX002 were previously inlined in that adapter as raw dict
    construction, bypassing ``@skilllint_rule`` registration entirely; this
    module lifted that logic into the registry so both are discoverable via
    ``skilllint rule CX001`` and appear in ``RULE_REGISTRY``.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | CX001 | AGENTS.md content is empty                                | error     |
    | CX002 | Unknown field in prefix_rule() block                      | error     |
    +-------+-----------------------------------------------------------+-----------+
"""

from __future__ import annotations

import re

from skilllint.models import ValidationIssue
from skilllint.rule_registry import rule_reference, skilllint_rule

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

_CODEX_AUTHORITY_URL = "https://github.com/openai/codex"
# Matches: prefix_rule(\n    key = value,\n    ...\n)
# Captures the body between the outer parentheses.
# Source: adapters/codex/adapter.py — same regex, moved here with the logic.
_PREFIX_RULE_RE = re.compile(r"prefix_rule\s*\(([^)]*)\)", re.DOTALL)
# Matches individual key = value pairs inside a prefix_rule() body.
_FIELD_RE = re.compile(r"^\s*(\w+)\s*=", re.MULTILINE)


# ---------------------------------------------------------------------------
# CX001 — AGENTS.md content is empty
# ---------------------------------------------------------------------------


@skilllint_rule(
    "CX001",
    severity="error",
    category="codex",
    platforms=["codex"],
    authority={"origin": "openai/codex", "reference": _CODEX_AUTHORITY_URL},
)
def check_cx001(content: str) -> list[ValidationIssue]:
    """## CX001 — AGENTS.md content is empty

    ## What it does
    Checks that `AGENTS.md` contains non-whitespace content.

    ## Why is this bad?
    An empty `AGENTS.md` file provides no agent context or instructions to
    Codex.

    ## Example
    ```markdown
    ```

    Use instead:

    ```markdown
    # Agent Instructions

    You are an assistant working in this repository.
    ```

    ## References
    - [OpenAI Codex](https://github.com/openai/codex)
    """
    if not content.strip():
        return [
            ValidationIssue(
                field="content",
                severity="error",
                message="AGENTS.md is empty",
                code="CX001",
                docs_url=rule_reference("CX001"),
            )
        ]
    return []


# ---------------------------------------------------------------------------
# CX002 — Unknown field in prefix_rule() block
# ---------------------------------------------------------------------------


@skilllint_rule(
    "CX002",
    severity="error",
    category="codex",
    platforms=["codex"],
    authority={"origin": "openai/codex", "reference": _CODEX_AUTHORITY_URL},
)
def check_cx002(content: str, schema: dict[str, object]) -> list[ValidationIssue]:
    """## CX002 — Unknown field in prefix_rule() block

    ## What it does
    Checks `prefix_rule()` calls in `.rules` files for fields not declared in
    the Codex provider schema's `prefix_rule.fields` object.

    ## Why is this bad?
    Unknown fields are not recognized by the Codex execution policy engine
    and are silently ignored or cause parse errors.

    ## Example
    ```python
    prefix_rule(pattern=["git", "status"], owner="backend-team")
    ```

    Use instead:

    ```python
    prefix_rule(pattern=["git", "status"], decision="allow")
    ```

    ## References
    - [OpenAI Codex](https://github.com/openai/codex)
    """
    fields_val: object = schema.get("fields", {})
    if not isinstance(fields_val, dict):
        return []
    known_fields: set[str] = {k for k in fields_val if isinstance(k, str)}

    issues: list[ValidationIssue] = []
    for match in _PREFIX_RULE_RE.finditer(content):
        body = match.group(1)
        for field_match in _FIELD_RE.finditer(body):
            field = field_match.group(1)
            if field not in known_fields:
                issues.append(
                    ValidationIssue(
                        field=field,
                        severity="error",
                        message=f"Unknown field '{field}' in prefix_rule() (known fields: {sorted(known_fields)})",
                        code="CX002",
                        docs_url=rule_reference("CX002"),
                    )
                )
    return issues


# ---------------------------------------------------------------------------
# Public entry point for the codex adapter
# ---------------------------------------------------------------------------


def validate_codex_content(
    content: str, file_type: str, schema: dict[str, object] | None = None
) -> list[ValidationIssue]:
    """Public entry point for the codex adapter. Covers CX001 and CX002.

    Dispatches to the appropriate validator based on ``file_type``:
    - ``"agents_md"``: runs CX001 (AGENTS.md non-empty check)
    - ``"prefix_rule"``: runs CX002 (unknown field check, requires ``schema``)

    Args:
        content: Raw file content string.
        file_type: One of ``"agents_md"`` or ``"prefix_rule"``.
        schema: The provider schema sub-object for ``prefix_rule`` file type.
                Required when ``file_type`` is ``"prefix_rule"``; ignored
                otherwise.

    Returns:
        List of ValidationIssue objects from the applicable CX check, or an
        empty list when ``file_type`` is not recognised or ``schema`` is None
        for a ``prefix_rule`` check.
    """
    if file_type == "agents_md":
        return check_cx001(content)
    if file_type == "prefix_rule":
        if schema is None:
            return []
        return check_cx002(content, schema)
    return []


__all__ = ["check_cx001", "check_cx002", "validate_codex_content"]
