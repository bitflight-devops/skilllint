"""Frontmatter schema validation, normalization, and name repair.

This module owns the Validator-protocol implementations and helper logic that
validate or mutate capability frontmatter. Rule detection remains in ``rules/``;
YAML syntax/round-trip primitives remain in ``frontmatter_yaml``; schema models
remain in ``frontmatter_core``.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from pydantic import ValidationError
from ruamel.yaml import YAMLError

from skilllint.adapters import PlatformPluginDiscovery, load_adapters
from skilllint.boundary.plugin_level_config_ingest import ingest_plugin_component_paths
from skilllint.claude_command_context import plugin_command_directory_skill
from skilllint.file_types import FileType
from skilllint.frontmatter_core import (
    AgentFrontmatter,
    CommandFrontmatter,
    SkillFrontmatter,
    extract_frontmatter,
    fix_skill_name_field,
    get_frontmatter_model,
)
from skilllint.frontmatter_delimiters import markdown_body
from skilllint.frontmatter_yaml import (
    _dump_frontmatter_fixes,
    _dump_yaml,
    _is_losslessly_scalar_tool_list,
    _replace_list_valued_tool_fields,
    _safe_load_yaml,
    frontmatter_source_locations,
    safe_load_yaml_with_colon_fix,
)
from skilllint.models import ValidationIssue, ValidationResult, YamlValue
from skilllint.rule_registry import rule_reference
from skilllint.rules.ag_series import check_ag001, check_ag002, check_ag003
from skilllint.rules.cc_skill_series import (
    check_cc002,
    check_claude_mapped_command_names,
    check_claude_shared_directory_command_names,
    check_claude_skill,
    claude_skill_folder_repair,
)
from skilllint.rules.fm_series import _fm009_recovery_warnings, check_fm004, check_fm007, check_fm010
from skilllint.source_location import SourceLocation, source_digest
from skilllint.validators.hooks import HookValidator

if TYPE_CHECKING:
    from pydantic_core import ErrorDetails

# Local rule identifiers. The legacy ErrorCode enum remains a compatibility
# surface in plugin_validator; this owner depends on the canonical rule IDs.
FM001 = "FM001"
FM002 = "FM002"
FM003 = "FM003"
FM004 = "FM004"
FM005 = "FM005"
FM006 = "FM006"
FM007 = "FM007"
FM009 = "FM009"
FM010 = "FM010"
SK008 = "SK008"

# Name format — matches agentskills.io/specification and init_skill.py convention:
# lowercase a-z/0-9/hyphen, no leading/trailing/consecutive hyphens.
NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"


def _normalize_skill_name(name: str) -> str:
    """Normalize name to schema format: lowercase, hyphens only, no leading/trailing/consecutive hyphens.

    Returns:
        Normalized name string.
    """
    s = name.lower().replace("_", "-")
    while "--" in s:
        s = s.replace("--", "-")
    return s.strip("-")


def _get_pydantic_ctx_val(error: ErrorDetails, key: str, default: str = "") -> str:
    """Extract a string value from Pydantic error ctx dict.

    Returns:
        The ctx value as string, or default if not found.
    """
    ctx = error.get("ctx")
    if isinstance(ctx, dict):
        val = ctx.get(key)
        return str(val) if val is not None else default
    return default


def _pydantic_error_to_validation_issue(error: ErrorDetails, *, portable_skill: bool = False) -> ValidationIssue:
    """Convert a single Pydantic ValidationError item to a ValidationIssue.

    Args:
        error: Pydantic ErrorDetails from ValidationError.errors().

    Returns:
        ValidationIssue with appropriate code and suggestion.
    """
    loc = error.get("loc", ())
    field = ".".join(str(x) for x in (loc if isinstance(loc, (list, tuple)) else (loc,)))
    msg = str(error.get("msg", ""))
    code = FM005
    suggestion: str | None = None

    if "Field required" in msg:
        code = FM001
        msg = f"Missing required field: {field}"
    elif "String should match pattern" in msg:
        code = FM010
        msg = "Must use lowercase letters, numbers, and hyphens only"
        suggestion = "Use format: lowercase-with-hyphens"
    elif "String should have at most" in msg:
        max_len = _get_pydantic_ctx_val(error, "max_length", "unknown")
        msg = f"Exceeds maximum length of {max_len} characters"
        suggestion = f"Shorten to {max_len} characters or less"
        if field == "name":
            # FM010 owns name-length validation (see check_fm010 in fm_series.py).
            # Routing here avoids a duplicate FM005+FM010 finding for the same
            # over-length name (#139); _check_name_field_format's duplicate
            # guard then suppresses the second FM010 source.
            code = FM010
    elif error.get("type") == "literal_error":
        code = FM006
        valid_values = _get_pydantic_ctx_val(error, "expected")
        msg = f"Invalid value. Must be one of: {valid_values}"
    elif portable_skill and field == "allowed-tools":
        suggestion = "Use a space-separated string of tool names"
    elif isinstance(error.get("input"), list) and not portable_skill:
        if "tools" in field.lower():
            code = FM007
            msg = "Tools field is YAML array — runtime accepts this, but CSV string is preferred style"
        suggestion = "Use format: 'tool1, tool2, tool3'"
    elif "colon" in msg.lower():
        code = FM009
        suggestion = "Quote the description or remove colons"

    # FM007 (YAML array for tools) is a runtime-accepted pattern -> warning
    severity: Literal["error", "warning", "info"] = "warning" if code == FM007 else "error"

    return ValidationIssue(
        field=field, severity=severity, message=msg, code=code, docs_url=rule_reference(code), suggestion=suggestion
    )


def _check_list_valued_tool_fields(
    data: dict[str, YamlValue],
    errors: list[ValidationIssue],
    warnings: list[ValidationIssue],
    *,
    file_type: str = "skill",
) -> None:
    """Append warnings for list-valued tools fields that Pydantic may not catch.

    Delegates to check_fm007 from fm_series for issue construction.

    Args:
        data: Parsed frontmatter dict.
        errors: Mutable list to append error issues to (unused, kept for API compat).
        warnings: Mutable list to append warning issues to.
    """
    from pathlib import Path as _Path  # ruff: ignore[import-outside-top-level]

    sentinel_path = _Path()
    warnings.extend(check_fm007(data, sentinel_path, file_type))


def _check_agent_tools_and_skills_fields(
    data: dict[str, YamlValue], path: Path, errors: list[ValidationIssue], warnings: list[ValidationIssue]
) -> None:
    """Append AG001-AG003 issues for agent frontmatter (tools/disallowedTools/skills).

    Only called for ``FileType.AGENT``. Reads the raw parsed dict so a
    YAML-list ``tools``/``skills`` value is inspected before
    ``AgentFrontmatter``'s own field-level CSV coercion of ``tools``/
    ``disallowedTools``.

    Args:
        data: Parsed frontmatter dict.
        path: Path to the agent file (AG002 uses it to discover MCP server config).
        errors: Mutable list to append error issues to.
        warnings: Mutable list to append warning issues to.
    """
    for issue in (*check_ag001(data), *check_ag002(data, path), *check_ag003(data)):
        (errors if issue.severity == "error" else warnings).append(issue)


def _check_name_field_format(
    data: dict[str, YamlValue],
    path: Path,
    file_type: FileType,
    errors: list[ValidationIssue],
    warnings: list[ValidationIssue],
) -> None:
    """Emit FM010 for portable skill and agent ``name`` fields.

    Their models declare the same name pattern, so the Pydantic path usually
    reports FM010 first and the duplicate guard suppresses a second copy.
    Native Claude commands bypass this path because their name is ignored.

    Args:
        data: Parsed frontmatter dict.
        path: Path to the file being validated.
        file_type: Detected file type.
        errors: Mutable list to append errors to.
        warnings: Mutable list to append warnings to.
    """
    if data.get("name") is None or any(issue.code == FM010 for issue in (*errors, *warnings)):
        return

    for issue in check_fm010(data, path, file_type.value):
        (errors if issue.severity == "error" else warnings).append(issue)


def _check_skill_directory_name(path: Path, file_type: FileType, errors: list[ValidationIssue]) -> None:
    """Validate the directory name that contains a SKILL.md file (SK008).

    SK008 constrains the directory layout, not the frontmatter, so it stays
    skill-only while FM010 name-format checking applies to every file type.

    Args:
        path: Path to SKILL.md file.
        file_type: Detected file type.
        errors: Mutable list to append errors to.
    """
    if file_type != FileType.SKILL or path.name != "SKILL.md":
        return

    skill_dir_name = path.parent.name

    if path.parent.parent.name == "skills":
        dir_name_issues = _validate_skill_directory_name(skill_dir_name)
        for issue_msg, issue_suggestion in dir_name_issues:
            errors.append(
                ValidationIssue(
                    field="directory",
                    severity="error",
                    message=issue_msg,
                    code=SK008,
                    docs_url=rule_reference(SK008),
                    suggestion=issue_suggestion,
                )
            )


_SKILL_DIR_CONVENTION_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _validate_skill_directory_name(skill_dir_name: str) -> list[tuple[str, str]]:
    """Validate skill directory name against naming conventions.

    Checks: non-empty, max ``MAX_NAME_LENGTH`` (64) chars per the
    agentskills.io specification, lowercase+digits+hyphens only, no
    leading/trailing/consecutive hyphens, no underscores.

    Source: https://agentskills.io/specification.md — the spec applies the
    same 64-character limit to both the frontmatter ``name`` field and the
    skill directory name (``_spec_constants.MAX_NAME_LENGTH``).

    Args:
        skill_dir_name: Directory name to validate.

    Returns:
        List of (message, suggestion) tuples for each violation found.
        Empty list if the name is valid.
    """
    from skilllint._spec_constants import MAX_NAME_LENGTH  # ruff: ignore[import-outside-top-level]

    if not skill_dir_name:
        return [("Skill directory name cannot be empty", "Provide a non-empty directory name")]

    results: list[tuple[str, str]] = []

    if len(skill_dir_name) > MAX_NAME_LENGTH:
        results.append((
            f"Directory name exceeds maximum length of {MAX_NAME_LENGTH} characters (got {len(skill_dir_name)})",
            f"Shorten directory name to {MAX_NAME_LENGTH} characters or less",
        ))

    if not _SKILL_DIR_CONVENTION_PATTERN.match(skill_dir_name):
        violations: list[str] = []
        if re.search(r"[A-Z]", skill_dir_name):
            violations.append("contains uppercase letters")
        if re.search(r"[^a-z0-9-]", skill_dir_name):
            violations.append("contains invalid characters (only lowercase, digits, hyphens allowed)")
        if skill_dir_name.startswith("-"):
            violations.append("starts with hyphen")
        if skill_dir_name.endswith("-"):
            violations.append("ends with hyphen")
        if "--" in skill_dir_name:
            violations.append("contains consecutive hyphens")
        if "_" in skill_dir_name:
            violations.append("contains underscores (use hyphens instead)")
        violation_msg = "; ".join(violations) if violations else "invalid format"
        results.append((f"Directory name {violation_msg}", "Use lowercase-hyphen-case (e.g., 'my-skill-name')"))

    return results


def _coerce_validation_issues(issues: list[ValidationIssue]) -> list[ValidationIssue]:
    """Rebuild issues as this module's ``ValidationIssue`` instances.

    Deferred imports (e.g. rules calling ``ValidationIssue`` from inside helpers) can
    produce a different class object than the one bound on ``ValidationResult`` in
    edge loads (notably ``python -m skilllint.plugin_validator``). Pydantic then
    rejects nested instances with ``model_type``. Round-tripping through
    ``model_dump`` / ``model_validate`` normalizes to a single class identity.

    Args:
        issues: Issues collected during validation.

    Returns:
        Equivalent issues re-instantiated on the canonical ``ValidationIssue`` model.
    """
    return [ValidationIssue.model_validate({**i.model_dump(), "source_location": i.source_location}) for i in issues]


def _build_validation_result(
    *, errors: list[ValidationIssue], warnings: list[ValidationIssue], info: list[ValidationIssue]
) -> ValidationResult:
    """Build a validation result from accumulated issue lists.

    Args:
        errors: Collected error issues.
        warnings: Collected warning issues.
        info: Collected informational issues.

    Returns:
        ValidationResult with pass/fail derived from whether errors exist.
    """
    return ValidationResult(
        passed=len(errors) == 0,
        errors=_coerce_validation_issues(errors),
        warnings=_coerce_validation_issues(warnings),
        info=_coerce_validation_issues(info),
    )


def _validation_result_with_error(
    *,
    errors: list[ValidationIssue],
    warnings: list[ValidationIssue],
    info: list[ValidationIssue],
    issue: ValidationIssue,
) -> ValidationResult:
    """Append one error issue and return a validation result.

    Args:
        errors: Collected error issues.
        warnings: Collected warning issues.
        info: Collected informational issues.
        issue: Error issue to append before returning.

    Returns:
        ValidationResult containing the appended error.
    """
    errors.append(issue)
    return _build_validation_result(errors=errors, warnings=warnings, info=info)


def _validate_frontmatter_yaml(
    frontmatter_text: str,
    *,
    errors: list[ValidationIssue],
    warnings: list[ValidationIssue],
    info: list[ValidationIssue],
) -> tuple[dict[str, YamlValue] | None, ValidationResult | None]:
    """Validate raw frontmatter YAML and return parsed mapping or failure result.

    Args:
        frontmatter_text: Extracted frontmatter text without outer delimiters.
        errors: Collected error issues.
        warnings: Collected warning issues.
        info: Collected informational issues.

    Returns:
        Tuple of parsed mapping or None, and a terminal ValidationResult when
        validation must stop.
    """
    data, yaml_err, colon_fields, _used_text = safe_load_yaml_with_colon_fix(frontmatter_text)
    # Recovery keeps validation going, but the file on disk is still invalid
    # YAML. Report it, or a check-only run reports nothing at all for a source
    # that only parsed because the colon was quoted for us.
    warnings.extend(_fm009_recovery_warnings(colon_fields))

    if yaml_err is not None:
        result = _validation_result_with_error(
            errors=errors,
            warnings=warnings,
            info=info,
            issue=ValidationIssue(
                field="(yaml)",
                severity="error",
                message=f"Invalid YAML syntax: {yaml_err}",
                code=FM002,
                docs_url=rule_reference(FM002),
            ),
        )
        return None, result

    if not isinstance(data, dict):
        result = _validation_result_with_error(
            errors=errors,
            warnings=warnings,
            info=info,
            issue=ValidationIssue(
                field="(yaml)",
                severity="error",
                message="Frontmatter must be a YAML mapping",
                code=FM002,
                docs_url=rule_reference(FM002),
            ),
        )
        return None, result

    return data, None


def _with_frontmatter_locations(
    result: ValidationResult, path: Path, text: str, *, line_offset: int | None, content: str
) -> ValidationResult:
    """Attach original source locations without changing legacy diagnostic fields.

    Returns:
        Result with source identities for frontmatter-owned findings.
    """
    owner = "claude-code" if FileType.detect_file_type(path) in {FileType.AGENT, FileType.COMMAND} else None
    issues = [*result.errors, *result.warnings, *result.info]
    if not any(issue.code.startswith(("FM", "CC")) for issue in issues):
        return result
    fields, syntax_error = (
        frontmatter_source_locations(text, path, line_offset=line_offset) if line_offset is not None else ({}, None)
    )

    digest = source_digest(content)

    def locate(issue: ValidationIssue) -> ValidationIssue:
        if owner is not None and issue.code.startswith("FM") and issue.platform is None:
            issue = issue.model_copy(update={"platform": owner})
        # Other validators may refer to paths outside this file (e.g. hooks).
        if not issue.code.startswith(("FM", "CC")) or issue.source_location is not None:
            return issue
        # Pydantic flattens nested/union loc tuples with dots. A literal YAML
        # key that happens to match that display label is not its source.
        location = fields.get(issue.field) if "." not in issue.field else None
        if issue.code in {FM002, "CC001"} and issue.field == "(yaml)":
            location = syntax_error
        if location is not None:
            location = location.model_copy(update={"content_digest": digest})
        return issue.model_copy(update={"source_location": location or SourceLocation(path=path)})

    return ValidationResult(
        passed=result.passed,
        errors=[locate(issue) for issue in result.errors],
        warnings=[locate(issue) for issue in result.warnings],
        info=[locate(issue) for issue in result.info],
    )


class ClaudeCommandMapNameValidator:
    """Check independent registered command identities beside skill metadata."""

    def validate(self, path: Path) -> ValidationResult:
        """Keep skill/agent metadata ownership while locating command-map names."""
        issues = check_claude_mapped_command_names(path) or []
        issues.extend(check_claude_shared_directory_command_names(path))
        return ValidationResult(passed=not issues, errors=issues, warnings=[], info=[])

    def can_fix(self) -> bool:
        """Return False; changing an authored invocation name requires intent."""
        return False

    def fix(self, path: Path) -> list[str]:
        """Leave the manifest key and the source file unchanged."""
        raise NotImplementedError("Command-map names require an authored manifest edit")


class FrontmatterValidator:
    """Validates and auto-fixes YAML frontmatter in capability files.

    Implements Validator protocol for frontmatter validation of skills, agents,
    and commands. Uses shared Pydantic models from frontmatter_core.
    """

    def __init__(self, platform: str | None = None) -> None:
        """Initialize frontmatter validator.

        ``_pending_fm009_info`` accumulates FM009 info issues produced by
        :meth:`fix` (via :meth:`_apply_fixes`) so that the next
        :meth:`validate` call can surface them as ``info`` entries.  This lets
        ``--verbose`` output show exactly which fields were silently repaired by
        the unquoted-colon auto-fix.
        """
        self._pending_fm009_info: list[ValidationIssue] = []
        self.platform = platform

    def validate(self, path: Path) -> ValidationResult:
        """Validate frontmatter in file.

        Args:
            path: Path to file with YAML frontmatter

        Returns:
            ValidationResult with errors, warnings, and info issues

        """
        errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        # Drain any FM009 info issues queued by a preceding fix() call so that
        # --verbose output shows what was silently repaired.
        info: list[ValidationIssue] = self._pending_fm009_info
        self._pending_fm009_info = []
        file_type = FileType.detect_file_type(path)
        owner = "claude-code" if file_type in {FileType.AGENT, FileType.COMMAND} else None

        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return _validation_result_with_error(
                errors=errors,
                warnings=warnings,
                info=info,
                issue=ValidationIssue(
                    field="(file)",
                    source_location=SourceLocation(path=path),
                    severity="error",
                    message=f"Could not read file: {e}",
                    code=FM002,
                    docs_url=rule_reference(FM002),
                    platform=owner,
                ),
            )

        if file_type == FileType.COMMAND or (
            self.platform in {"claude-code", "claude_code"} and file_type == FileType.SKILL
        ):
            return self._validate_claude_skill(path, content, info, command=file_type == FileType.COMMAND)

        frontmatter_text, start_line, _end_line = self._extract_frontmatter(content)
        if frontmatter_text is None:
            return _validation_result_with_error(
                errors=errors,
                warnings=warnings,
                info=info,
                issue=ValidationIssue(
                    field="(file)",
                    source_location=SourceLocation(path=path),
                    severity="error",
                    message="No YAML frontmatter found",
                    code=FM003,
                    docs_url=rule_reference(FM003),
                    suggestion="File must start with '---' delimiter",
                    platform=owner,
                ),
            )

        # The legacy extractor tolerates nonstandard opening delimiters. Only
        # a normal delimiter establishes the offset into the original file.
        line_offset = start_line if content.startswith("---\n") else None
        if file_type == FileType.UNKNOWN:
            file_type = FileType.SKILL

        data, yaml_result = _validate_frontmatter_yaml(frontmatter_text, errors=errors, warnings=warnings, info=info)
        if yaml_result is not None:
            return _with_frontmatter_locations(
                yaml_result, path, frontmatter_text, line_offset=line_offset, content=content
            )

        model_class = self._get_model_class(file_type)
        if model_class is None:
            return _with_frontmatter_locations(
                _build_validation_result(errors=errors, warnings=warnings, info=info),
                path,
                frontmatter_text,
                line_offset=line_offset,
                content=content,
            )

        validated_data = cast("dict[str, YamlValue]", data)
        self._validate_pydantic_model(
            model_class, validated_data, file_type, path, frontmatter_text, errors=errors, warnings=warnings
        )

        return _with_frontmatter_locations(
            _build_validation_result(errors=errors, warnings=warnings, info=info),
            path,
            frontmatter_text,
            line_offset=line_offset,
            content=content,
        )

    def _validate_claude_skill(
        self, path: Path, content: str, repair_info: list[ValidationIssue], *, command: bool = False
    ) -> ValidationResult:
        """Check Claude capability metadata without importing packaging constraints.

        Claude Code reads fields only from a first-line delimiter. Missing or
        malformed YAML does not stop the skill body from loading; malformed
        authored frontmatter receives a warning describing lost metadata.
        """
        lines = content.splitlines(keepends=True)
        text = ""
        body = content
        data: dict[str, YamlValue] = {}
        issues: list[ValidationIssue] = []
        kind = "command" if command else "skill"
        syntax_scope = "claude-code" if command else "agentskills"
        if lines and lines[0].rstrip("\r\n") == "---":
            closing = next(
                (index for index, line in enumerate(lines[1:], start=1) if line.rstrip("\r\n").rstrip(" \t") == "---"),
                None,
            )
            if closing is None:
                issues.append(
                    ValidationIssue(
                        code="CC001",
                        field="(yaml)",
                        severity="warning",
                        message=f"Unclosed {kind} frontmatter: Claude Code loads the content without the intended metadata",
                        docs_url=rule_reference("CC001"),
                        platform="claude-code",
                    )
                )
            else:
                text = "".join(lines[1:closing])
                body = "".join(lines[closing + 1 :])
                try:
                    parsed = _safe_load_yaml(text)
                except YAMLError as exc:
                    # Preserve the existing safe syntax repair trigger without
                    # treating recovered fields as metadata Claude actually read.
                    colon_fields = safe_load_yaml_with_colon_fix(text)[2]
                    issues.extend(
                        issue.model_copy(update={"platform": syntax_scope})
                        for issue in _fm009_recovery_warnings(colon_fields)
                    )
                    issues.append(
                        ValidationIssue(
                            code="CC001",
                            field="(yaml)",
                            severity="warning",
                            message=f"Invalid {kind} YAML: Claude Code loads the {kind} with no fields set ({exc})",
                            docs_url=rule_reference("CC001"),
                            platform="claude-code",
                        )
                    )
                else:
                    if isinstance(parsed, dict):
                        data = parsed
                    elif parsed is not None:
                        issues.append(
                            ValidationIssue(
                                code="CC001",
                                field="(yaml)",
                                severity="warning",
                                message=f"Claude Code {kind} frontmatter must be a map for its fields to apply",
                                docs_url=rule_reference("CC001"),
                                platform="claude-code",
                            )
                        )
        issues.extend(check_claude_skill(data, path, body, command=command))
        errors = [issue for issue in issues if issue.severity == "error"]
        warnings = [issue for issue in issues if issue.severity == "warning"]
        info = [issue.model_copy(update={"platform": syntax_scope}) for issue in repair_info]
        info.extend(issue for issue in issues if issue.severity == "info")
        hooks = data.get("hooks")
        if isinstance(hooks, dict):
            hook_result = HookValidator().validate_embedded_hooks(hooks, path.parent, skill=True)
            errors.extend(hook_result.errors)
            warnings.extend(hook_result.warnings)
            info.extend(hook_result.info)
        return _with_frontmatter_locations(
            _build_validation_result(errors=errors, warnings=warnings, info=info),
            path,
            text,
            line_offset=1 if text else None,
            content=content,
        )

    def _validate_pydantic_model(
        self,
        model_class: type[SkillFrontmatter | CommandFrontmatter | AgentFrontmatter],
        data: dict[str, YamlValue],
        file_type: FileType,
        path: Path,
        frontmatter_text: str,
        *,
        errors: list[ValidationIssue],
        warnings: list[ValidationIssue],
    ) -> None:
        """Run Pydantic validation and post-validation checks.

        Args:
            model_class: Pydantic model class to validate against
            data: Parsed frontmatter data
            file_type: Detected file type
            path: Path to the file being validated
            frontmatter_text: Raw YAML frontmatter (between ``---`` delimiters) for FM004 source checks
            errors: Mutable list to append errors to
            warnings: Mutable list to append warnings to

        """
        try:
            model_class.model_validate(data)
            # SK004 (description length) is emitted exclusively by DescriptionValidator,
            # which calls check_sk004 directly. Emitting it here as well produced
            # duplicate warnings for over-length descriptions.
            # AS-series rules do not duplicate parser-owned findings.
        except ValidationError as e:
            for err in e.errors():
                issue = _pydantic_error_to_validation_issue(err, portable_skill=file_type == FileType.SKILL)
                if file_type in {FileType.AGENT, FileType.COMMAND}:
                    # These models describe Claude capability metadata, not
                    # portable Agent Skills SKILL.md frontmatter.
                    issue = issue.model_copy(update={"platform": "claude-code"})
                if issue.severity == "warning":
                    warnings.append(issue)
                else:
                    errors.append(issue)

        post_errors_start, post_warnings_start = len(errors), len(warnings)
        warnings.extend(check_fm004(data, path, file_type.value, frontmatter_yaml=frontmatter_text))
        if file_type != FileType.SKILL:
            # Portable allowed-tools shape errors are owned by its model;
            # Claude agent/command list style is a separate harness opinion.
            _check_list_valued_tool_fields(data, errors, warnings, file_type=file_type.value)
        _check_name_field_format(data, path, file_type, errors, warnings)
        _check_skill_directory_name(path, file_type, errors)
        if file_type == FileType.AGENT:
            _check_agent_tools_and_skills_fields(data, path, errors, warnings)

        hooks_value = data.get("hooks")
        if isinstance(hooks_value, dict):
            HookValidator().validate_hook_script_references_in_hooks_dict(hooks_value, path.parent, errors, warnings)
        if file_type in {FileType.AGENT, FileType.COMMAND}:
            errors[post_errors_start:] = [
                issue.model_copy(update={"platform": "claude-code"}) for issue in errors[post_errors_start:]
            ]
            warnings[post_warnings_start:] = [
                issue.model_copy(update={"platform": "claude-code"}) for issue in warnings[post_warnings_start:]
            ]

    def can_fix(self) -> bool:
        """Check if validator supports auto-fixing.

        Returns:
            True (frontmatter validator supports auto-fixing)
        """
        return True

    def fix(self, path: Path) -> list[str]:
        """Auto-fix frontmatter issues in file.

        Fixes FM004, FM007, FM009 only. Does not fix schema violations.

        Args:
            path: Path to file to fix

        Returns:
            List of human-readable descriptions of fixes applied
        """
        file_type = FileType.detect_file_type(path)
        if file_type == FileType.COMMAND or (
            self.platform in {"claude-code", "claude_code"} and file_type == FileType.SKILL
        ):
            return self._fix_claude_yaml(path)

        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return []

        # Detect file type
        if file_type == FileType.UNKNOWN:
            file_type = FileType.SKILL

        # Apply fixes
        fixed_content, fixes = self._apply_fixes(content, file_type, path)

        if not fixes:
            return []

        # Write fixed content
        try:
            path.write_text(fixed_content, encoding="utf-8")
        except OSError:
            return []

        return fixes

    def _fix_claude_yaml(self, path: Path) -> list[str]:
        """Repair only broken YAML colons, preserving accepted runtime metadata."""
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return []
        if not content.splitlines() or content.splitlines()[0] != "---":
            return []
        original, _start, _end = extract_frontmatter(content)
        if original is None:
            return []
        _data, error, fields, repaired = safe_load_yaml_with_colon_fix(original)
        if error is not None or not fields:
            return []
        try:
            path.write_text(content.replace(original, repaired, 1), encoding="utf-8")
        except OSError:
            return []
        self._queue_fm009_info(fields)
        return [f"Quoted {field} value containing unquoted colon" for field in fields]

    def _extract_frontmatter(self, content: str) -> tuple[str | None, int, int]:
        """Extract YAML frontmatter from content.

        Returns:
            Tuple of (frontmatter_text, start_line, end_line) or (None, 0, 0)

        Deprecated:
            Use module-level extract_frontmatter() function instead.
        """
        return extract_frontmatter(content)

    def _get_model_class(
        self, file_type: FileType
    ) -> type[SkillFrontmatter | CommandFrontmatter | AgentFrontmatter] | None:
        """Get Pydantic model class for file type.

        Delegates to frontmatter_core.get_frontmatter_model().

        Returns:
            Pydantic model class or None if unknown type.
        """
        return get_frontmatter_model(file_type.value)

    def _queue_fm009_info(self, fixed_fields: list[str]) -> None:
        """Append FM009 info issues for fields that were auto-fixed by colon quoting.

        Args:
            fixed_fields: Field names whose values were quoted.
        """
        for field_name in fixed_fields:
            self._pending_fm009_info.append(
                ValidationIssue(
                    field=field_name,
                    severity="info",
                    message=(f"Auto-fixed: unquoted value containing colon was quoted in field '{field_name}'"),
                    code=FM009,
                    docs_url=rule_reference(FM009),
                )
            )

    def _parse_frontmatter_with_colon_fix(
        self, frontmatter_text: str
    ) -> tuple[str, dict[str, YamlValue] | None, list[str]]:
        """Parse frontmatter, applying unquoted-colon fix if YAML parse fails.

        Returns:
            Tuple of (frontmatter_text, parsed_data, colon_fix_descriptions).
            parsed_data is None if parse failed even after colon fix.
        """
        parsed, _yaml_err, colon_fields, used_text = safe_load_yaml_with_colon_fix(frontmatter_text)
        if colon_fields:
            self._queue_fm009_info(colon_fields)
        # Build colon_fixes list (one description per fixed field) to match caller expectations
        colon_fixes = [f"Quoted {field_name} value containing unquoted colon" for field_name in colon_fields]
        return (used_text, cast("dict[str, YamlValue]", parsed), colon_fixes)

    def _compute_frontmatter_fixes(
        self,
        original_data: dict[str, YamlValue],
        frontmatter_text: str,
        *,
        file_type: FileType,
        file_path: Path | None,
        colon_fixes: list[str],
    ) -> tuple[str, list[str]] | None:
        """Plan supported field edits without serializing the validation model.

        Returns:
            Updated YAML and its fix descriptions, or None when no fix applies.
        """
        if self._get_model_class(file_type) is None:
            return None

        updates: dict[str, str] = {}
        fixes = list(colon_fixes)
        if file_type == FileType.SKILL and file_path is not None:
            # Preserve the existing missing/mismatched-name repair, without
            # making its model projection the source of other authored fields.
            name = original_data.get("name")
            # Invalid authored names belong to NameFormatValidator, whose
            # normalization may also move the folder. Do not replace its input.
            if name is None or (isinstance(name, str) and not _validate_skill_directory_name(name)):
                name_data = fix_skill_name_field({"name": name} if name is not None else {}, file_path, fixes)
                fixed_name = name_data.get("name")
                if isinstance(fixed_name, str) and fixed_name != name:
                    updates["name"] = fixed_name

        for field_name in ("tools", "disallowedTools", "allowed-tools"):
            value = original_data.get(field_name)
            if isinstance(value, list) and _is_losslessly_scalar_tool_list(value):
                updates[field_name] = ", ".join(str(item) for item in value if item is not None)
                fixes.append(f"Converted {field_name} from YAML array to comma-separated string")

        description = original_data.get("description")
        if isinstance(description, str) and check_fm004(
            original_data, file_path or Path(), file_type.value, frontmatter_yaml=frontmatter_text
        ):
            updates["description"] = " ".join(description.split())
            fixes.append("Normalized multiline description to single line")

        if not updates:
            return (frontmatter_text, fixes) if fixes else None
        # Keep the existing exact-source fast path for simple tool-list edits.
        if set(updates) <= {"tools", "disallowedTools", "allowed-tools"}:
            rewritten = _replace_list_valued_tool_fields(frontmatter_text, original_data)
            if rewritten is not None:
                return rewritten, fixes
        rewritten = _dump_frontmatter_fixes(frontmatter_text, updates)
        # The emitter's final newline can be part of an unrelated trailing
        # block scalar. Keep it inside the extracted block, before the
        # original newline that separates the closing delimiter.
        return (rewritten, fixes) if rewritten is not None else None

    def _apply_fixes(self, content: str, file_type: FileType, file_path: Path | None = None) -> tuple[str, list[str]]:
        """Apply explicit frontmatter edits without rebuilding the Markdown body.

        Returns:
            Full content and the descriptions of repairs actually applied.
        """
        original_text, _, _ = self._extract_frontmatter(content)
        if original_text is None:
            return content, []

        frontmatter_text, original_data, colon_fixes = self._parse_frontmatter_with_colon_fix(original_text)
        if isinstance(original_data, dict):
            computed = self._compute_frontmatter_fixes(
                original_data, frontmatter_text, file_type=file_type, file_path=file_path, colon_fixes=colon_fixes
            )
            if computed is not None:
                rewritten, fixes = computed
                return content.replace(original_text, rewritten, 1), fixes
        return content, []


# ============================================================================
# NAME FORMAT VALIDATOR
# ============================================================================


@functools.cache
def _plugin_manifest_paths() -> frozenset[str]:
    """Return every plugin manifest location the registered adapters declare.

    Adapters come from installed entry points, which do not change while the process runs, so they
    are loaded once instead of once per skill folder the name fixer considers renaming.

    Returns:
        The manifest paths, relative to a plugin root.
    """
    return frozenset(
        layout.manifest_path
        for adapter in load_adapters()
        if isinstance(adapter, PlatformPluginDiscovery)
        for layout in adapter.plugin_layouts()
    )


class NameFormatValidator:
    """Repairs skill/agent/command name format (FM010).

    Delegates every check to :func:`check_fm010`, the single owner of the
    name-format rule:

    - Lowercase letters, digits and hyphens only
    - No leading/trailing hyphens and no consecutive hyphens
    - 1-64 characters
    - For SKILL.md, ``name`` matching the parent directory name

    In the CLI this validator runs from ``_get_fixers_for_path`` only, so that
    FM010 has exactly one reporter (``FrontmatterValidator``) and exactly one
    fixer (this class). ``validate()`` remains available to callers that want
    the rule in isolation.

    Renaming the skill directory moves the ``SKILL.md`` the fixer was handed;
    the new location is available from :meth:`relocated_path` so the caller
    does not keep using the old one.
    """

    moved_to: Path | None = None

    def __init__(self, platform: str | None = None) -> None:
        """Select portable name repair, or preserve Claude Code runtime aliases."""
        self.platform = platform

    def validate(self, path: Path) -> ValidationResult:
        """Validate name format in frontmatter.

        Args:
            path: Path to file with YAML frontmatter

        Returns:
            ValidationResult with errors for invalid name format
        """
        file_type = FileType.detect_file_type(path)
        if file_type == FileType.COMMAND or plugin_command_directory_skill(path) is not None:
            # Claude command invocation is derived from its filename. The
            # ignored frontmatter name must not become a portable name error.
            return ValidationResult(passed=True, errors=[], warnings=[], info=[])
        if self.platform in {"claude-code", "claude_code"} and file_type == FileType.SKILL:
            issues = check_cc002({}, path)
            return ValidationResult(
                passed=not any(issue.severity == "error" for issue in issues),
                errors=[issue for issue in issues if issue.severity == "error"],
                warnings=[issue for issue in issues if issue.severity == "warning"],
                info=[],
            )

        return self._validate_portable_name(path)

    def _validate_portable_name(self, path: Path) -> ValidationResult:
        """Check authored name values for capabilities with portable name rules."""
        errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        info: list[ValidationIssue] = []
        result: ValidationResult | None = None
        frontmatter_text: str | None = None

        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            errors.append(
                ValidationIssue(
                    field="(file)",
                    severity="error",
                    message=f"Could not read file: {e}",
                    code=FM002,
                    source_location=SourceLocation(path=path),
                    docs_url=rule_reference(FM002),
                )
            )
            result = ValidationResult(passed=False, errors=errors, warnings=warnings, info=info)

        if result is None:
            frontmatter_text, _start_line, _end_line = extract_frontmatter(content)
            if frontmatter_text is None:
                result = ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)

        if result is None and frontmatter_text is not None:
            try:
                data = _safe_load_yaml(frontmatter_text)
            except YAMLError:
                result = ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)
            else:
                if not isinstance(data, dict):
                    result = ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)
                else:
                    name = data.get("name")
                    if name is None or not isinstance(name, str):
                        result = ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)
                    else:
                        file_type = FileType.detect_file_type(path)
                        for issue in check_fm010(data, path, file_type.value):
                            (errors if issue.severity == "error" else warnings).append(issue)
                        result = ValidationResult(passed=len(errors) == 0, errors=errors, warnings=warnings, info=info)

        return (
            result if result is not None else ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)
        )

    def can_fix(self) -> bool:
        """Check if validator supports auto-fixing.

        Returns:
            True (name format is auto-fixable on case-sensitive filesystems)
        """
        return True

    def fix(self, path: Path) -> list[str]:
        """Auto-fix name format issues (uppercase, underscores, hyphens).

        Normalizes the frontmatter name field and, for SKILL.md in a skill
        directory, renames the directory to match. Uses a two-step rename on
        case-insensitive filesystems so Test-Skill -> test-skill works.

        Args:
            path: Path to file to fix

        Returns:
            List of fix descriptions, or empty if nothing was fixed
        """
        self.moved_to = None
        file_type = FileType.detect_file_type(path)
        if file_type == FileType.COMMAND or plugin_command_directory_skill(path) is not None:
            return []
        if self.platform in {"claude-code", "claude_code"} and file_type == FileType.SKILL:
            return self._fix_claude_folder(path)
        fixes = self._try_fix_name_format(path)
        return fixes if fixes is not None else []

    def _fix_claude_folder(self, path: Path) -> list[str]:
        """Repair a refused local folder without applying portable name style."""
        fixed_name = claude_skill_folder_repair(path)
        if fixed_name is None or self._registered_in_plugin_json(path.parent):
            return []
        target = path.parent.with_name(fixed_name)
        if target.exists() or target.is_symlink():
            return []
        # Only a name identical to the refused folder can need the same repair.
        # A valid independent alias is already accepted and must remain intact.
        parsed = None if path.parent.is_symlink() else self._read_name_and_frontmatter(path)
        if not self._rename_directory(path.parent, fixed_name):
            return []
        self.moved_to = target / path.name
        fixes = [f"Renamed directory to '{fixed_name}'"]
        if parsed is not None and parsed[2] == path.parent.name:
            content, _data, name = parsed
            text, _start, _end = extract_frontmatter(content)
            rewritten = _dump_frontmatter_fixes(text, {"name": fixed_name}) if text is not None else None
            if text is not None and rewritten is not None:
                try:
                    self.moved_to.write_text(content.replace(text, rewritten, 1), encoding="utf-8")
                except OSError:
                    return fixes
                fixes.append(f"Removed refused characters from name '{name}'")
        return fixes

    def relocated_path(self) -> Path | None:
        """Return where the latest :meth:`fix` left the file, or None when it did not move.

        Returns:
            The ``SKILL.md`` path inside the renamed directory, or None.
        """
        return self.moved_to

    @staticmethod
    def _registered_in_plugin_json(skill_dir: Path) -> bool:
        """Return whether any enclosing ``plugin.json`` registers a path in or at *skill_dir*.

        ``skills``, ``commands`` and ``agents`` all take paths (``pr_series`` checks the same
        fields), and an entry naming the folder, its ``SKILL.md`` or any file inside it stops
        resolving once the folder is renamed (PR002). Changing only the ``name`` field would
        create a name/folder mismatch (FM010), so the fixer leaves such a skill unchanged.
        Every enclosing plugin is checked, because an inner plugin.json does not stop an outer
        one from registering a path inside it.
        """
        folder = skill_dir.resolve()
        manifest_paths = _plugin_manifest_paths()
        # Every prefix must remain traversable, even when a later symlink resolves outside the folder.
        # The absolute (not resolved) spelling reaches manifests above a relative path's cwd.
        for plugin_dir in skill_dir.absolute().parents:
            for manifest_path in manifest_paths:
                if not (plugin_dir / manifest_path).is_file():
                    continue
                for entry in ingest_plugin_component_paths(plugin_dir, manifest_path):
                    registered = plugin_dir / entry
                    if any(
                        candidate.resolve().is_relative_to(folder) for candidate in (registered, *registered.parents)
                    ):
                        return True
        return False

    @staticmethod
    def _rename_directory(skill_dir: Path, fixed_name: str) -> bool:
        """Rename *skill_dir* to *fixed_name* through a temporary name.

        The two steps make ``Test-Skill`` -> ``test-skill`` work on
        case-insensitive filesystems. When the second step fails (for example
        because the target exists) the first is undone, so the directory is
        never left under the temporary name.

        Returns:
            True when the directory now has *fixed_name*; False when it kept its name.
        """
        parent_dir = skill_dir.parent
        temp_dir = parent_dir / f"{skill_dir.name}.fmtemp"
        try:
            skill_dir.rename(temp_dir)
        except OSError:
            return False  # Directory rename best-effort; frontmatter fix already applied
        try:
            temp_dir.rename(parent_dir / fixed_name)
        except OSError:
            temp_dir.rename(skill_dir)
            return False
        return True

    def _read_name_and_frontmatter(self, path: Path) -> tuple[str, dict[str, YamlValue], str] | None:
        """Read file, parse frontmatter, extract name.

        Returns:
            Tuple of (content, data, name) or None if any step fails.
        """
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        fm_text, _start, _end = extract_frontmatter(content)
        if fm_text is None:
            return None
        try:
            data = _safe_load_yaml(fm_text)
        except YAMLError:
            return None
        if not isinstance(data, dict):
            return None
        name = data.get("name")
        if not isinstance(name, str) or not name:
            return None
        return content, data, name

    def _try_fix_name_format(self, path: Path) -> list[str] | None:
        """Attempt to fix name format.

        Returns:
            List of fix descriptions if fixes were applied, None otherwise.
        """
        parsed = self._read_name_and_frontmatter(path)
        if parsed is None:
            return None
        content, data, name = parsed

        fixed_name = _normalize_skill_name(name)
        if not fixed_name or fixed_name == name or not re.match(NAME_PATTERN, fixed_name):
            return None
        if path.name == "SKILL.md" and path.parent.name != fixed_name and self._registered_in_plugin_json(path.parent):
            return None

        data["name"] = fixed_name
        body = markdown_body(content)
        # `body` starts after the closing delimiter, so the delimiter has to be
        # written back explicitly — omitting it left the file with no closing
        # `---`, which FM003 then reported as missing frontmatter.
        new_content = f"---\n{_dump_yaml(data)}---\n{body}"
        try:
            path.write_text(new_content, encoding="utf-8")
        except OSError:
            return None

        fixes = [f"Normalized name from '{name}' to '{fixed_name}'"]
        # Rename skill directory to match (two-step on case-insensitive filesystems)
        if (
            path.name == "SKILL.md"
            and path.parent.name != fixed_name
            and self._rename_directory(path.parent, fixed_name)
        ):
            fixes.append(f"Renamed directory to '{fixed_name}'")
            self.moved_to = path.parent.with_name(fixed_name) / path.name

        return fixes


__all__ = [
    "NAME_PATTERN",
    "ClaudeCommandMapNameValidator",
    "FrontmatterValidator",
    "NameFormatValidator",
    "_build_validation_result",
    "_check_agent_tools_and_skills_fields",
    "_check_list_valued_tool_fields",
    "_check_name_field_format",
    "_check_skill_directory_name",
    "_coerce_validation_issues",
    "_fm009_recovery_warnings",
    "_get_pydantic_ctx_val",
    "_normalize_skill_name",
    "_pydantic_error_to_validation_issue",
    "_validate_frontmatter_yaml",
    "_validate_skill_directory_name",
    "_validation_result_with_error",
]
