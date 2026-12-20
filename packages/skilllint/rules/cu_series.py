"""CU-series Cursor .mdc frontmatter validation rules (CU001-CU002).

Architectural note — adapter-backed series:
    CU is one of two rule series (the other is CX) where detection was
    originally owned by a platform adapter rather than the core validator.
    Per architect spec §3.3, the resolution is: this series module OWNS the
    validator logic and the @skilllint_rule registration; the cursor adapter
    imports ``validate_mdc_source`` and converts its output to
    ``list[dict]`` at the adapter boundary.

    CU001/CU002 were previously inlined in that adapter as raw dict
    construction, bypassing ``@skilllint_rule`` registration entirely; this
    module lifted that logic into the registry so both are discoverable via
    ``skilllint rule CU001`` and appear in ``RULE_REGISTRY``.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | CU001 | Required field missing from .mdc frontmatter              | error     |
    | CU002 | Unknown field in .mdc frontmatter                         | error     |
    +-------+-----------------------------------------------------------+-----------+
"""

from __future__ import annotations

from pydantic import TypeAdapter, ValidationError

from skilllint.frontmatter_core import extract_frontmatter
from skilllint.frontmatter_yaml import safe_load_yaml_with_colon_fix
from skilllint.models import ValidationIssue
from skilllint.rule_registry import rule_reference, skilllint_rule
from skilllint.rules.fm_series import _fm009_recovery_warnings

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

_CURSOR_DOCS_URL = "https://docs.cursor.com/context/rules-for-ai"
_MDC_FRONTMATTER = TypeAdapter(dict[str, object])


# ---------------------------------------------------------------------------
# CU001 — Required field missing from .mdc frontmatter
# ---------------------------------------------------------------------------


@skilllint_rule(
    "CU001",
    severity="error",
    category="cursor",
    platforms=["cursor"],
    authority={"origin": "cursor.com", "reference": _CURSOR_DOCS_URL},
)
def check_cu001(frontmatter: dict[str, object], mdc_schema: dict[str, object]) -> list[ValidationIssue]:
    """## CU001 — Required field missing from .mdc frontmatter

    ## What it does
    Checks that `.mdc` rule frontmatter includes every field marked as
    required in the Cursor provider schema (`file_types.mdc.required`). Under
    the bundled Cursor schema (`schemas/cursor/v1.json`), `required` is
    currently `[]` so CU001 does not fire unless a custom schema specifies
    required keys.

    ## Why is this bad?
    When a Cursor schema marks frontmatter keys as required, omitting them
    prevents Cursor from loading or attaching the `.mdc` rule reliably.

    ## Example
    With a schema declaring `required: ["description", "alwaysApply"]`:

    ```yaml
    ---
    globs: "**/*.ts"
    ---
    ```

    Use instead:

    ```yaml
    ---
    description: What this rule does
    globs: "**/*.ts"
    alwaysApply: false
    ---
    ```

    ## References
    - [Cursor Rules for AI](https://docs.cursor.com/context/rules-for-ai)
    """
    required_val: object = mdc_schema.get("required", [])
    required_fields: list[str] = (
        [f for f in required_val if isinstance(f, str)] if isinstance(required_val, list) else []
    )
    return [
        ValidationIssue(
            field=field,
            severity="error",
            message=f"Required field '{field}' is missing from .mdc frontmatter",
            code="CU001",
            docs_url=rule_reference("CU001"),
        )
        for field in required_fields
        if field not in frontmatter
    ]


# ---------------------------------------------------------------------------
# CU002 — Unknown field in .mdc frontmatter
# ---------------------------------------------------------------------------


@skilllint_rule(
    "CU002",
    severity="error",
    category="cursor",
    platforms=["cursor"],
    authority={"origin": "cursor.com", "reference": _CURSOR_DOCS_URL},
)
def check_cu002(frontmatter: dict[str, object], mdc_schema: dict[str, object]) -> list[ValidationIssue]:
    """## CU002 — Unknown field in .mdc frontmatter

    ## What it does
    Checks `.mdc` frontmatter for fields not defined in the Cursor provider
    schema when `additionalProperties` is `false`.

    ## Why is this bad?
    Unknown fields are rejected by Cursor under strict schema validation and
    often indicate a misspelled frontmatter key.

    ## Example
    ```yaml
    ---
    description: My rule
    unknown_key: value
    ---
    ```

    Use instead:

    ```yaml
    ---
    description: My rule
    ---
    ```

    ## References
    - [Cursor Rules for AI](https://docs.cursor.com/context/rules-for-ai)
    """
    additional_properties: object = mdc_schema.get("additionalProperties", True)
    if additional_properties is not False:
        return []

    properties_val: object = mdc_schema.get("properties", {})
    if not isinstance(properties_val, dict):
        return []
    known_fields: set[str] = {k for k in properties_val if isinstance(k, str)}
    if not known_fields:
        return []
    return [
        ValidationIssue(
            field=field,
            severity="error",
            message=f"Unknown field '{field}' in .mdc frontmatter (additionalProperties is false)",
            code="CU002",
            docs_url=rule_reference("CU002"),
        )
        for field in frontmatter
        if field not in known_fields
    ]


# ---------------------------------------------------------------------------
# Public entry point for the cursor adapter
# ---------------------------------------------------------------------------


def validate_mdc_frontmatter(frontmatter: dict[str, object], mdc_schema: dict[str, object]) -> list[ValidationIssue]:
    """Public entry point for the cursor adapter. Covers CU001 and CU002.

    Args:
        frontmatter: Parsed frontmatter dict from the .mdc file.
        mdc_schema: The provider schema sub-object for the ``mdc`` file type.

    Returns:
        Combined list of ValidationIssue objects from CU001 and CU002 checks.
    """
    issues: list[ValidationIssue] = []
    issues.extend(check_cu001(frontmatter, mdc_schema))
    issues.extend(check_cu002(frontmatter, mdc_schema))
    return issues


def validate_mdc_source(content: str, mdc_schema: dict[str, object]) -> list[ValidationIssue]:
    """Recover and validate Cursor source using the shared frontmatter parser.

    Args:
        content: Authored .mdc source, optionally containing frontmatter.
        mdc_schema: The Cursor provider schema for .mdc frontmatter.

    Returns:
        Syntax/recovery findings and CU findings when parsing can continue.
    """
    # Longer hyphen runs are Markdown thematic breaks, not YAML delimiters.
    if content.partition("\n")[0].rstrip(" \t") != "---":
        return validate_mdc_frontmatter({}, mdc_schema)

    # The shared extractor expects a newline after the closing delimiter;
    # Cursor also accepts it at EOF.
    frontmatter_text, _start, _end = extract_frontmatter(content + "\n")
    if frontmatter_text is None:
        return [
            ValidationIssue(
                field="(file)",
                code="FM003",
                severity="error",
                message="YAML frontmatter block not closed with '---'",
                docs_url=rule_reference("FM003"),
            )
        ]

    fm, yaml_error, colon_fields, _used_text = safe_load_yaml_with_colon_fix(frontmatter_text)
    issues = [
        issue.model_copy(update={"suggestion": f"Quote the value of '{issue.field}'"})
        for issue in _fm009_recovery_warnings(colon_fields)
    ]
    try:
        frontmatter = _MDC_FRONTMATTER.validate_python(fm, strict=True)
    except ValidationError as exc:
        if yaml_error:
            message = f"Invalid YAML syntax: {yaml_error}"
        elif fm is None:
            message = "Frontmatter must be a YAML mapping"
        else:
            message = f"Frontmatter keys must be strings: {exc}"
        return [
            *issues,
            ValidationIssue(
                field="(yaml)", code="FM002", severity="error", message=message, docs_url=rule_reference("FM002")
            ),
        ]

    issues.extend(validate_mdc_frontmatter(frontmatter, mdc_schema))
    return issues


__all__ = ["check_cu001", "check_cu002", "validate_mdc_frontmatter", "validate_mdc_source"]
