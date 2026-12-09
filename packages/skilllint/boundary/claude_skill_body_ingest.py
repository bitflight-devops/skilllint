"""Read the limited metadata consumed by Claude skill body checks."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import TypeAdapter, ValidationError

from skilllint.frontmatter_core import extract_frontmatter
from skilllint.frontmatter_delimiters import frontmatter_boundary
from skilllint.frontmatter_yaml import safe_load_yaml_with_colon_fix

_TOOLS: TypeAdapter[str | list[str]] = TypeAdapter(str | list[str])


@dataclass(frozen=True)
class ClaudeBodyMetadata:
    """Validated metadata plus the original body's character offset."""

    allowed_tools: tuple[str, ...]
    disallowed_tools: tuple[str, ...]
    shell: str | None
    body_start: int


def _tool_values(value: object) -> tuple[str, ...]:
    try:
        validated = _TOOLS.validate_python(value, strict=True)
    except ValidationError:
        # Declaration-shape diagnostics belong to the frontmatter validator.
        return ()
    return (validated,) if isinstance(validated, str) else tuple(validated)


def ingest_claude_body_metadata(content: str) -> ClaudeBodyMetadata:
    """Read metadata only when the runtime can recognize and parse frontmatter.

    Claude skills.md#frontmatter-reference requires the opening delimiter on
    the first line, and malformed YAML loads with empty metadata. Do not use
    recovered colon syntax as an effective permission grant.
    """
    empty = ClaudeBodyMetadata((), (), None, 0)
    if content.partition("\n")[0].removesuffix("\r") != "---":
        return empty
    text, _start, _end = extract_frontmatter(content)
    boundary = frontmatter_boundary(content)
    if text is None or boundary is None:
        return empty
    body_start = boundary.body_start
    parsed, error, colon_fields, _used = safe_load_yaml_with_colon_fix(text)
    if error or colon_fields or not isinstance(parsed, dict):
        return ClaudeBodyMetadata((), (), None, body_start)
    shell = parsed.get("shell")
    return ClaudeBodyMetadata(
        _tool_values(parsed.get("allowed-tools")),
        _tool_values(parsed.get("disallowed-tools")),
        shell if isinstance(shell, str) else None,
        body_start,
    )
