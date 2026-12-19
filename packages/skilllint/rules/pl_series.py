"""PL-series plugin structure rules (PL001-PL006).

PL001-PL006 detection lives here. ``PluginStructureValidator`` in
``validators/plugins.py`` is a thin wrapper: it locates the plugin directory,
runs the ``claude plugin validate`` subprocess, calls these rule functions,
and packages the result into a ``ValidationResult``.  PL006 has no auto-fix:
an earlier relocation fix (``_fix_marketplace_json_metadata_keys``) moved
documented root fields into ``metadata`` and silently rewrote valid
``marketplace.json`` files; it was deleted rather than repaired
(github.com/bitflight-devops/skilllint#114).

Detection sources per code — the PL family has two, and several codes use
both:

* **Direct inspection** of files under ``.claude-plugin/``:
  PL002 (``plugin.json`` syntax, object and field shapes) and PL006 (``marketplace.json`` root keys,
  which also reports PL002 when the file itself cannot be parsed).
* **Subprocess output** — regex matches against combined stdout/stderr of
  ``claude plugin validate``: PL001, PL002, PL003, PL004, PL005, and the
  PL006 fallback in ``claude_validation_failure_issue``. PL003 also checks
  manifest objects directly. PL004 also checks local component paths, and
  PL005 checks additional component path existence independently of the CLI.

Signatures state the input each rule actually reads rather than a uniform
frontmatter triple, which the PL family never had access to.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | PL001 | Missing plugin.json file                                  | error     |
    | PL002 | Invalid JSON syntax in plugin.json / marketplace.json     | error     |
    | PL003 | Missing required field 'name' in plugin.json              | error     |
    | PL004 | Component path does not start with './'                   | error     |
    | PL005 | Referenced component file does not exist                  | error     |
    | PL006 | marketplace.json has invalid top-level keys               | split*    |
    +-------+-----------------------------------------------------------+-----------+

    * PL006 severity is not uniform: unrecognized top-level keys are a
      **warning** (verified against ``claude plugin validate`` v2.1.263, see
      issue #145), while a non-object ``marketplace.json`` root is a genuine
      structural defect and stays an **error**. ``@skilllint_rule`` still
      registers PL006's nominal default as ``error`` (see ``check_pl006``).

Import note: ValidationIssue comes from the dependency-light ``models`` module,
so this rule module does not depend on the legacy validation/CLI module.
"""

from __future__ import annotations

import itertools
import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

import msgspec
from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

from skilllint.boundary.component_references import command_source_references_from_raw
from skilllint.boundary.plugin_manifest_ingest import PluginManifestDefect, ingest_plugin_manifest
from skilllint.limits import DEPENDENCY_LOCK_NAMES, MAX_DEPENDENCY_LOCK_BYTES, MAX_SOURCE_FILE_BYTES
from skilllint.rule_registry import _make_issue, rule_reference, skilllint_rule
from skilllint.scan_runtime import EXCLUDED_DIR_NAMES, _is_ignored, _load_ignore_patterns
from skilllint.source_location import SourceLocation

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import JsonValue

    from skilllint.models import ValidationIssue, YamlValue

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

# Official plugin.json schema (plugin manifest)
PLUGIN_MANIFEST_SCHEMA_URL = "https://code.claude.com/docs/en/plugins/manifest-reference.md#fields"
# Claude Code marketplace.json top-level keys (not plugin-manifest fields at root)
MARKETPLACE_MANIFEST_SCHEMA_URL = "https://code.claude.com/docs/en/plugin-marketplaces.md#marketplace-schema"
# Documented marketplace.json root keys. Source: cached via
# `skilllint docs fetch <MARKETPLACE_MANIFEST_SCHEMA_URL>` into
# .claude/vendor/sources/plugin-marketplaces-*.md, section "Marketplace schema"
# > "Required fields" / "Optional fields".
#
# Historical note (github.com/bitflight-devops/skilllint#114): a writer keyed
# off this constant once existed (`_fix_marketplace_json_metadata_keys` in
# plugin_validator.py) and relocated any key outside this set into `metadata`.
# It silently rewrote valid marketplace.json files that carried documented
# root-level `description`/`version`, so it was deleted rather than repaired.
# Widening this set is safe only because no writer consumes it anymore --
# do not reintroduce one keyed off this list without reading that history
# (`git log -p` on this constant).
MARKETPLACE_JSON_ROOT_KEYS: frozenset[str] = frozenset({
    "name",  # Required fields -- marketplace identifier
    "owner",  # Required fields -- maintainer info object (see "Owner fields")
    "plugins",  # Required fields -- list of available plugins
    "metadata",  # Optional fields -- accepts description/version for backward compatibility
    "$schema",  # Optional fields -- JSON Schema URL, ignored by Claude Code at load time
    "description",  # Optional fields -- brief marketplace description
    "version",  # Optional fields -- marketplace manifest version
    "allowCrossMarketplaceDependenciesOn",  # Optional fields -- cross-marketplace dependency allowlist
    "renames",  # Optional fields -- former plugin name -> current name (or null) map
})

# Root keys with no documented marketplace-root or root-`metadata` meaning, but that
# ARE documented fields elsewhere in the Claude Code plugin ecosystem: the plugin
# manifest schema (PLUGIN_MANIFEST_SCHEMA_URL, "Standard fields") and, identically,
# each marketplace `plugins[]` entry (MARKETPLACE_MANIFEST_SCHEMA_URL, "Optional plugin
# fields" > "Standard metadata fields"). A user who puts one of these at the
# marketplace root almost certainly meant it as real information, not garbage --
# telling them to delete it destroys data a rename/remove instruction should not.
#
# The `metadata` destination is NOT itself independently spec-verified: a live
# `claude plugin validate` v2.1.251 run puts `metadata.repository` in the exact same
# "Unknown field ... Claude Code ignores it at load time" warning bucket as a bare
# root `repository` -- moving it there does not silence the CLI. This set and its
# `metadata` destination are inherited from the deleted `_fix_marketplace_json_
# metadata_keys` / original `MARKETPLACE_METADATA_RELOCATABLE_KEYS`
# (github.com/bitflight-devops/skilllint#114); `metadata` is suggested only as a
# manual home strictly less destructive than deletion, not because upstream
# recognizes these keys there (github.com/bitflight-devops/skilllint#141 review).
MARKETPLACE_METADATA_RELOCATABLE_KEYS: frozenset[str] = frozenset({
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
})

# Patterns matched against combined stdout/stderr of `claude plugin validate`.
# Source: PluginStructureValidator._parse_claude_errors, validators/plugins.py.
_CLAUDE_ERROR_PATTERNS: dict[str, str] = {
    "PL001": r"missing.*plugin\.json|plugin\.json.*not found",
    "PL002": r"invalid.*json|json.*syntax|parse.*error",
    "PL003": r"missing.*required.*field.*name|name.*required",
    "PL004": r"path.*must.*start.*with.*\./|invalid.*path.*format",
    "PL005": r"file.*does not exist|referenced.*file.*not found|missing.*file",
}


def analyze_marketplace_root_keys(data: dict[str, YamlValue]) -> tuple[list[str], list[str]]:
    """Classify misplaced top-level keys in marketplace.json.

    PL006's only detection source; there is no accompanying auto-fix (see the
    module docstring and the comment on ``MARKETPLACE_JSON_ROOT_KEYS``). The
    classification exists purely to word the diagnostic accurately -- telling a
    user to delete a recognized field (see ``MARKETPLACE_METADATA_RELOCATABLE_KEYS``)
    would destroy data a move-to-``metadata`` instruction should not.

    Args:
        data: Parsed marketplace.json root object.

    Returns:
        (relocatable, unknown) -- root keys recognized elsewhere in the plugin
        ecosystem that a user should move under ``metadata`` by hand, and root
        keys with no such recognition that a user should remove or rename.
    """
    misplaced = [k for k in data if k not in MARKETPLACE_JSON_ROOT_KEYS]
    relocatable = sorted(k for k in misplaced if k in MARKETPLACE_METADATA_RELOCATABLE_KEYS)
    unknown = sorted(k for k in misplaced if k not in MARKETPLACE_METADATA_RELOCATABLE_KEYS)
    return relocatable, unknown


def _claude_error_message(code: str, output: str) -> str:
    """Get human-readable error message for code.

    Args:
        code: Error code (PL001-PL006)
        output: CLI output containing error details

    Returns:
        Human-readable error message
    """
    lines = output.split("\n")
    for text_line in lines:
        stripped_line = text_line.strip()
        if (
            stripped_line
            and not stripped_line.startswith("#")
            and any(kw in stripped_line.lower() for kw in ["error", "missing", "invalid", "required", "not found"])
        ):
            return stripped_line[:200]

    fallbacks: dict[str, str] = {
        "PL001": "Missing plugin.json file in .claude-plugin/ directory",
        "PL002": "Invalid JSON syntax in plugin.json",
        "PL003": "Missing required field 'name' in plugin.json",
        "PL004": "Component path does not start with './'",
        "PL005": "Referenced component file does not exist",
        "PL006": "marketplace.json has invalid top-level keys (use metadata object)",
    }
    return fallbacks.get(str(code), "Plugin structure validation failed")


def _claude_error_suggestion(code: str) -> str:  # noqa: PLR0911
    """Get suggestion for fixing error.

    Args:
        code: Error code (PL001-PL006)

    Returns:
        Human-readable suggestion for fixing the error
    """
    match code:
        case "PL001":
            return "Create .claude-plugin/plugin.json with required fields"
        case "PL002":
            return "Validate JSON syntax: python3 -m json.tool .claude-plugin/plugin.json"
        case "PL003":
            return 'Add \'name\' field to plugin.json: {"name": "plugin-name"}'
        case "PL004":
            return "Ensure all component paths start with './' (e.g., './skills/skill-name/')"
        case "PL005":
            return "Verify all referenced files exist at specified paths"
        case "PL006":
            return (
                "Keep only documented marketplace root keys (name, owner, plugins, metadata, "
                "$schema, description, version, allowCrossMarketplaceDependenciesOn, renames); "
                f"see {MARKETPLACE_MANIFEST_SCHEMA_URL}"
            )
        case _:
            return "Run 'claude plugin validate' for detailed error information"


def _claude_output_issues(code: str, claude_output: str) -> list[ValidationIssue]:
    """Match one PL pattern against ``claude plugin validate`` output.

    Args:
        code: Rule code whose pattern to apply.
        claude_output: Combined stdout/stderr of the subprocess.

    Returns:
        A single-issue list when the pattern matches, otherwise an empty list.
    """
    if not re.search(_CLAUDE_ERROR_PATTERNS[code], claude_output, re.IGNORECASE):
        return []
    return [
        _make_issue(
            field="plugin.json",
            severity="error",
            message=_claude_error_message(code, claude_output),
            code=code,
            suggestion=_claude_error_suggestion(code),
        )
    ]


def claude_validation_failure_issue(stdout: str, stderr: str) -> ValidationIssue:
    """Build the catch-all issue for a failed ``claude plugin validate`` run.

    Used when the subprocess reported failure but no PL001-PL005 pattern
    matched.  Emits PL006 as a **warning** when the output names unrecognized
    marketplace keys (verified against ``claude plugin validate`` v2.1.263,
    see issue #145), otherwise a generic PL002.

    Args:
        stdout: Standard output from claude CLI.
        stderr: Standard error from claude CLI.

    Returns:
        A single ValidationIssue carrying the truncated CLI output.
    """
    detail = (stdout.strip() + "\n" + stderr.strip())[:500] or "(no output)"
    low = detail.lower()
    if "marketplace" in low and "unrecognized keys" in low:
        return _make_issue(
            field="marketplace.json",
            severity="warning",
            message=(
                "marketplace.json: top-level keys rejected by `claude plugin validate` "
                "(see the Claude Code marketplace schema for the documented root keys)"
            ),
            code="PL006",
            suggestion=(
                "Plugin-manifest fields such as `repository`, `homepage`, and `license` are not "
                "documented marketplace root keys, but they hold real data -- move them under "
                "`metadata` by hand rather than deleting them. Remove or rename any other, "
                "genuinely unrecognized key. There is no auto-fix. "
                f"Reference: {MARKETPLACE_MANIFEST_SCHEMA_URL}. CLI output: {detail}"
            ),
        )
    return _make_issue(
        field="plugin.json",
        severity="error",
        message="Plugin validation failed (see claude CLI output for details)",
        code="PL002",
        suggestion=f"Run 'claude plugin validate <plugin-dir>'. CLI output: {detail}",
    )


# ---------------------------------------------------------------------------
# PL001 — Missing plugin.json file
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PL001",
    severity="error",
    category="plugin",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": PLUGIN_MANIFEST_SCHEMA_URL},
)
def check_pl001(claude_output: str) -> list[ValidationIssue]:
    r"""## PL001 — Missing plugin.json file

    The ``.claude-plugin/plugin.json`` file is absent from the plugin
    directory.  Without ``plugin.json``, Claude Code cannot register or
    load the plugin and ``claude plugin validate`` will fail.

    Detection is **subprocess-derived only**: the combined stdout/stderr of
    ``claude plugin validate`` is matched against
    ``missing.*plugin\.json|plugin\.json.*not found``.  There is no direct
    filesystem detector — ``PluginStructureValidator`` reaches this rule only
    after ``find_plugin_dir`` has already located a directory containing
    ``.claude-plugin/plugin.json``.

    ``PL001`` is additionally reused by ``PluginStructureValidator`` as the
    code on several *informational* "validation skipped" messages (nested CLI
    session, Claude CLI absent, CLI failed to start).  Those are emitted by the
    validator, not by this function, and carry ``severity="info"``.

    **Fix:** Create a ``.claude-plugin/plugin.json`` file with the required
    fields:

    ```json
    {
      "name": "my-plugin",
      "version": "1.0.0"
    }
    ```

    Args:
        claude_output: Combined stdout/stderr from ``claude plugin validate``.

    Returns:
        One error issue when the missing-manifest pattern matches, else empty.

    <!-- examples: PL001 -->
    """
    return _claude_output_issues("PL001", claude_output)


def _plugin_manifest_defect_issue(defect: PluginManifestDefect) -> ValidationIssue:
    if defect.kind == "read":
        message = f"Cannot read plugin.json: {defect.detail}"
    elif defect.kind == "syntax":
        message = f"Invalid JSON syntax in plugin.json: {defect.detail}"
    else:
        message = "Invalid JSON: plugin.json top level must be an object"
    return _make_issue(
        field="plugin.json",
        severity="error",
        message=message,
        code="PL002",
        suggestion=f"plugin.json must be a valid JSON object. Schema: {PLUGIN_MANIFEST_SCHEMA_URL}",
    )


# Source: https://code.claude.com/docs/en/plugins/manifest-reference.md#fields
_MANIFEST_STRING_FIELDS = frozenset({
    "$schema",
    "displayName",
    "version",
    "description",
    "homepage",
    "repository",
    "license",
    "icon",
    "documentationUrl",
    "supportUrl",
    "privacyPolicyUrl",
    "termsOfServiceUrl",
})
_MANIFEST_OBJECT_FIELDS = frozenset({"author", "metadata", "userConfig", "engines", "network", "experimental"})
_MANIFEST_PATH_FIELDS = frozenset({"skills", "agents", "outputStyles", "workflows"})
_MANIFEST_CONFIG_FIELDS = frozenset({"hooks", "mcpServers", "lspServers"})


def _manifest_field_issue(field: str, expected: str) -> ValidationIssue:
    return _make_issue(
        field=field,
        severity="error",
        code="PL002",
        message=f"plugin.json field '{field}' must be {expected}",
        suggestion="Use the documented plugin manifest field shape",
    )


def _is_string_list(value: JsonValue) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_manifest_commands(value: dict[str, JsonValue]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name, entry in value.items():
        field = f"commands.{name}"
        if not isinstance(entry, dict):
            issues.append(_manifest_field_issue(field, "an object with exactly one of source or content"))
            continue
        if ("source" in entry) == ("content" in entry):
            issues.append(_manifest_field_issue(field, "an object with exactly one of source or content"))
        issues.extend(
            _manifest_field_issue(f"{field}.{key}", "a string")
            for key in ("source", "content", "description", "argumentHint", "model")
            if key in entry and not isinstance(entry[key], str)
        )
        if "allowedTools" in entry and not _is_string_list(entry["allowedTools"]):
            issues.append(_manifest_field_issue(f"{field}.allowedTools", "an array of strings"))
    return issues


def _manifest_expected_shape(field: str, value: JsonValue) -> str | None:
    valid, expected = True, ""
    if field in _MANIFEST_STRING_FIELDS or field == "types":
        valid, expected = isinstance(value, str), "a string"
    elif field in _MANIFEST_OBJECT_FIELDS:
        valid, expected = isinstance(value, dict), "an object"
    elif field == "defaultEnabled":
        valid, expected = isinstance(value, bool), "a boolean"
    elif field == "keywords":
        valid, expected = _is_string_list(value), "an array of strings"
    elif field in _MANIFEST_PATH_FIELDS:
        valid, expected = isinstance(value, str) or _is_string_list(value), "a path or array of paths"
    elif field in _MANIFEST_CONFIG_FIELDS:
        valid = isinstance(value, (str, dict)) or (
            isinstance(value, list) and all(isinstance(item, (str, dict)) for item in value)
        )
        expected = "a path, object, or array of paths and objects"
    elif field == "commands":
        valid, expected = (
            isinstance(value, (str, dict)) or _is_string_list(value),
            "a path, array of paths, or command map",
        )
    return None if valid else expected


def _check_manifest_field_types(manifest: dict[str, JsonValue]) -> list[ValidationIssue]:
    issues = [
        _manifest_field_issue(field, expected)
        for field, value in manifest.items()
        if (expected := _manifest_expected_shape(field, value)) is not None
    ]
    commands = manifest.get("commands")
    if isinstance(commands, dict):
        issues.extend(_check_manifest_commands(commands))
    author = manifest.get("author")
    if isinstance(author, dict):
        issues.extend(
            _manifest_field_issue(f"author.{field}", "a string")
            for field in ("name", "email", "url")
            if (field == "name" or field in author) and not isinstance(author.get(field), str)
        )
    return issues


def _check_manifest_component_shapes(manifest: dict[str, JsonValue], plugin_dir: Path) -> list[ValidationIssue]:
    # Source: manifest-reference.md#path-only-fields. The permissive resolver
    # remains useful for scanning authored content, even when its declaration
    # violates the runtime's field-specific file/directory shape.
    issues: list[ValidationIssue] = []
    for field in ("skills", "agents"):
        value = manifest.get(field)
        entries = value if isinstance(value, list) else [value]
        for entry in entries:
            if not isinstance(entry, str) or "\x00" in entry:
                continue
            target = plugin_dir / entry
            if not target.exists():
                continue
            valid = target.is_dir() if field == "skills" else target.is_file() and target.suffix == ".md"
            if not valid:
                expected = "a directory" if field == "skills" else "a Markdown file"
                issues.append(_manifest_field_issue(field, expected))
    # Unlike the top-level commands path form, a map's source names a file.
    # https://code.claude.com/docs/en/plugins/manifest-reference.md#commands
    issues.extend(
        _manifest_field_issue(f"commands.{name}.source", "a Markdown file")
        for name, reference in command_source_references_from_raw(manifest.get("commands")) or ()
        if (plugin_dir / reference.relative_path).is_dir()
    )
    return issues


def _additional_manifest_paths(manifest: dict[str, JsonValue]) -> list[tuple[str, str]]:
    paths: list[tuple[str, str]] = []
    # Skills/agents/commands are checked by PluginRegistrationValidator.
    for field in ("hooks", "mcpServers", "lspServers", "outputStyles", "workflows", "types"):
        value = manifest.get(field)
        entries = value if isinstance(value, list) else [value]
        paths.extend((field, entry) for entry in entries if isinstance(entry, str))
    experimental = manifest.get("experimental")
    if isinstance(experimental, dict):
        for key in ("themes", "monitors"):
            value = experimental.get(key)
            entries = value if isinstance(value, list) else [value]
            paths.extend((f"experimental.{key}", entry) for entry in entries if isinstance(entry, str))
    return paths


def _check_additional_manifest_paths(manifest: dict[str, JsonValue], plugin_dir: Path) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for field, entry in _additional_manifest_paths(manifest):
        if field == "mcpServers" and entry.startswith("https://") and entry.endswith((".mcpb", ".dxt")):
            continue
        if "\x00" in entry:
            issues.append(_manifest_field_issue(field, "a path without NUL characters"))
            continue
        target = plugin_dir / entry
        try:
            valid_path = entry.startswith("./") and target.resolve().is_relative_to(plugin_dir.resolve())
        except (OSError, ValueError, RuntimeError) as exc:
            issues.append(
                _make_issue(
                    field=field,
                    severity="error",
                    code="PL005",
                    message=f"Cannot resolve registered {field} path '{entry}': {exc}",
                    suggestion="Correct the component path or its symlink target",
                )
            )
            continue
        if not valid_path:
            issues.append(
                _make_issue(
                    field=field,
                    severity="error",
                    code="PL004",
                    message=f"Registered {field} path '{entry}' must start with './' and stay inside the plugin root",
                    suggestion="Use a component path relative to the plugin root",
                )
            )
        elif not target.exists():
            issues.append(
                _make_issue(
                    field=field,
                    severity="error",
                    code="PL005",
                    message=f"Registered {field} path '{entry}' does not exist",
                    suggestion="Create the referenced component or correct its manifest path",
                )
            )
    return issues


def _check_manifest_name(value: JsonValue) -> list[ValidationIssue]:
    # Source: manifest-reference.md#name. The runtime does not reject reserved
    # identities, but the authoritative validator reports these classifications.
    if (
        not isinstance(value, str)
        or not value
        or any(
            character.isspace()
            or character in "@:/\\\u061c\u200e\u200f"
            or unicodedata.category(character) == "Cc"
            or unicodedata.bidirectional(character) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
            for character in value
        )
    ):
        return [
            _make_issue(
                field="name",
                severity="error",
                code="PL003",
                message="Plugin name must be a nonempty string without spaces, @, :, path separators, or control or bidirectional-formatting characters",
                suggestion="Use a kebab-case plugin identifier",
            )
        ]
    normalized = re.sub(r"[\W_]+", "-", value.casefold()).strip("-")
    words = normalized.split("-")
    reserved = (
        normalized in {"claude", "anthropic", "anthropics", "claude-code", "claude-mods"}
        or normalized.startswith(("claude-", "anthropic-", "anthropics-", "cc-plugin-"))
        or any(
            (left == "official" and right in {"claude", "anthropic"})
            or (right == "official" and left in {"claude", "anthropic"})
            for left, right in itertools.pairwise(words)
        )
    )
    if reserved:
        return [
            _make_issue(
                field="name",
                severity="error",
                code="PL003",
                message=f'Plugin name "{value}" is reserved: it passes as one of Anthropic\'s own',
                suggestion="Choose a plugin name that does not impersonate an Anthropic plugin",
            )
        ]
    if any(word in {"claude", "anthropic", "anthropics"} for word in words):
        return [
            _make_issue(
                field="name",
                severity="warning",
                code="PL003",
                message=f'Plugin name "{value}" reads as one of Anthropic\'s own',
                suggestion="Choose an unambiguous plugin identifier",
            )
        ]
    return []


def _check_plugin_manifest(path: Path) -> list[ValidationIssue]:
    """Read one manifest and run its local structural checks.

    Returns:
        Manifest shape, name, and component-path findings (PL002-PL005).
    """
    manifest = ingest_plugin_manifest(path)
    if isinstance(manifest, PluginManifestDefect):
        return [_plugin_manifest_defect_issue(manifest)]
    plugin_dir = path.parent.parent if path.parent.name == ".claude-plugin" else path.parent
    return (
        check_pl003(manifest=manifest)
        + _check_manifest_field_types(manifest)
        + _check_additional_manifest_paths(manifest, plugin_dir)
        + _check_manifest_component_shapes(manifest, plugin_dir)
    )


# ---------------------------------------------------------------------------
# PL002 — Invalid JSON syntax in plugin.json or marketplace.json
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PL002",
    severity="error",
    category="plugin",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": PLUGIN_MANIFEST_SCHEMA_URL},
)
def check_pl002(plugin_json_path: Path | None = None, claude_output: str = "") -> list[ValidationIssue]:
    """## PL002 — Invalid JSON syntax in plugin.json or marketplace.json

    The ``plugin.json`` or ``marketplace.json`` file contains malformed JSON
    that cannot be parsed, or ``plugin.json`` does not contain a JSON object.
    Claude Code and ``claude plugin validate`` both require valid JSON objects.

    PL002 has two detection sources, and this function owns both:

    - **Direct** — ``plugin_json_path`` enters the strict JSON-object boundary;
      unreadable files, invalid JSON, and non-object roots produce the issue.
    - **Subprocess** — ``claude_output`` is matched against
      ``invalid.*json|json.*syntax|parse.*error``.

    Local manifest contract checks also report PL002 for invalid field types,
    command-map entries, or component file/directory shapes. They are collected
    through ``_check_plugin_manifest``.

    Further PL002 emissions live outside this function because they are
    orchestration outcomes rather than rule detection: ``check_pl006`` reports
    PL002 when ``marketplace.json`` itself cannot be read or decoded, and
    ``PluginStructureValidator`` reports PL002 when the subprocess times out or
    when a failed run matches no pattern at all (see
    ``claude_validation_failure_issue``).

    **Fix:** Validate and repair the JSON syntax:

    ```bash
    python3 -m json.tool .claude-plugin/plugin.json
    python3 -m json.tool .claude-plugin/marketplace.json
    ```

    Args:
        plugin_json_path: ``plugin.json`` to parse, or None to skip the direct check.
        claude_output: Combined stdout/stderr from ``claude plugin validate``.

    Returns:
        One error issue per detection source that fires; empty when the
        manifest parses and the output matches no JSON-syntax pattern.

    <!-- examples: PL002 -->
    """
    issues: list[ValidationIssue] = []

    if plugin_json_path is not None:
        manifest = ingest_plugin_manifest(plugin_json_path)
        if isinstance(manifest, PluginManifestDefect):
            issues.append(_plugin_manifest_defect_issue(manifest))

    if claude_output:
        issues.extend(_claude_output_issues("PL002", claude_output))

    return issues


# ---------------------------------------------------------------------------
# PL003 — Missing required field 'name' in plugin.json
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PL003",
    severity="error",
    category="plugin",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": PLUGIN_MANIFEST_SCHEMA_URL},
)
def check_pl003(claude_output: str = "", *, manifest: dict[str, JsonValue] | None = None) -> list[ValidationIssue]:
    """## PL003 — Missing, invalid, or reserved plugin name

    The manifest needs a nonempty string ``name`` without spaces, ``@``,
    ``:``, path separators, control characters, or bidirectional formatting.
    Names that impersonate Anthropic plugins produce the authoritative
    validator's error or warning.
    See https://code.claude.com/docs/en/plugins/manifest-reference.md#name.

    Detection checks the validated manifest object for ``name`` and also
    matches combined ``claude plugin validate`` output against
    ``missing.*required.*field.*name|name.*required``.

    **Fix:** Add the ``name`` field to ``plugin.json``:

    ```json
    {
      "name": "my-plugin"
    }
    ```

    Args:
        claude_output: Combined stdout/stderr from ``claude plugin validate``.
        manifest: Validated manifest object, or None to skip direct detection.

    Returns:
        A name error or identity warning, or the matching CLI-pattern error.

    <!-- examples: PL003 -->
    """
    if manifest is not None and "name" not in manifest:
        return [
            _make_issue(
                field="plugin.json",
                severity="error",
                message="Missing required field 'name' in plugin.json",
                code="PL003",
                suggestion=_claude_error_suggestion("PL003"),
            )
        ]
    if manifest is not None:
        return _check_manifest_name(manifest["name"])
    return _claude_output_issues("PL003", claude_output)


# ---------------------------------------------------------------------------
# PL004 — Component path does not start with './'
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PL004",
    severity="error",
    category="plugin",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": PLUGIN_MANIFEST_SCHEMA_URL},
)
def check_pl004(claude_output: str) -> list[ValidationIssue]:
    r"""## PL004 — Component path does not start with './'

    A component path listed in ``plugin.json`` (skills, agents, or commands
    array) does not start with ``./``.  Claude Code requires all component
    paths to be relative paths that begin with ``./`` to prevent accidental
    absolute-path references.

    Detection combines local manifest-path inspection with matching the
    corresponding ``claude plugin validate`` output.

    **Fix:** Prefix all component paths in ``plugin.json`` with ``./``:

    ```json
    {
      "skills": ["./skills/my-skill/"]
    }
    ```

    Args:
        claude_output: Combined stdout/stderr from ``claude plugin validate``.

    Returns:
        One error issue when the path-format pattern matches, else empty.

    <!-- examples: PL004 -->
    """
    return _claude_output_issues("PL004", claude_output)


def _check_pl004_manifest_paths(manifest: dict[str, YamlValue], plugin_dir: Path) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    root = plugin_dir.resolve()
    for field in ("skills", "agents", "commands"):
        value = manifest.get(field)
        if field == "commands" and isinstance(value, dict):
            value = [entry.get("source") for entry in value.values() if isinstance(entry, dict) and "source" in entry]
        entries = (
            [value]
            if isinstance(value, str)
            else [item for item in value if isinstance(item, str)]
            if isinstance(value, list)
            else []
        )
        for entry in entries:
            if "\x00" in entry:
                display_entry = entry.replace("\x00", "\\0")
                issues.append(
                    _make_issue(
                        field="plugin.json",
                        severity="error",
                        message=f"Registered {field} path contains an invalid NUL character",
                        code="PL004",
                        suggestion=f"Replace '{display_entry}' with a path under ./{field}/",
                    )
                )
                continue
            permitted_root_skill = field == "skills" and entry == "."
            target = (plugin_dir / entry).resolve()
            if permitted_root_skill or (entry.startswith("./") and target.is_relative_to(root)):
                continue
            issues.append(
                _make_issue(
                    field="plugin.json",
                    severity="error",
                    message=f"Registered {field} path '{entry}' must be relative to the plugin root and start with './'",
                    code="PL004",
                    suggestion=f"Replace '{entry}' with a path under ./{field}/",
                )
            )
    return issues


# ---------------------------------------------------------------------------
# PL005 — Referenced component file does not exist
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PL005",
    severity="error",
    category="plugin",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": PLUGIN_MANIFEST_SCHEMA_URL},
)
def check_pl005(claude_output: str) -> list[ValidationIssue]:
    """## PL005 — Referenced component file does not exist

    A component path registered in ``plugin.json`` points to a file or
    directory that does not exist on the filesystem.  Claude Code will fail
    to load the referenced component at runtime.

    The local manifest checker tests existence for hooks, MCP, LSP, output
    style, workflow, type declaration, theme, and monitor paths. Skills, agents,
    and commands have their own registration check (PR002). This function
    additionally matches ``claude plugin validate`` output against
    ``file.*does not exist|referenced.*file.*not found|missing.*file``.

    **Fix:** Either create the missing component at the listed path, or remove
    its entry from ``plugin.json``:

    ```bash
    # Create the missing skill
    mkdir -p skills/my-skill
    touch skills/my-skill/SKILL.md

    # Or remove the broken reference from plugin.json
    ```

    Args:
        claude_output: Combined stdout/stderr from ``claude plugin validate``.

    Returns:
        One error issue when the missing-file pattern matches, else empty.

    <!-- examples: PL005 -->
    """
    return _claude_output_issues("PL005", claude_output)


# ---------------------------------------------------------------------------
# PL006 — marketplace.json has invalid top-level keys
# ---------------------------------------------------------------------------

# Severity split verified against `claude plugin validate` v2.1.263 (issue
# #145): unrecognized top-level keys are a warning; a non-object root stays
# an error. The decorator below keeps "error" as PL006's nominal default,
# matching the check_pa001 precedent for dual-severity rules.


@skilllint_rule(
    "PL006",
    severity="error",
    category="plugin",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": MARKETPLACE_MANIFEST_SCHEMA_URL},
)
def check_pl006(plugin_dir: Path) -> list[ValidationIssue]:
    """## PL006 — marketplace.json has invalid top-level keys

    The ``marketplace.json`` file contains a top-level key that is not part
    of the documented Claude Code marketplace schema: ``name``, ``owner``,
    ``plugins``, ``metadata``, ``$schema``, ``description``, ``version``,
    ``allowCrossMarketplaceDependenciesOn``, or ``renames`` (see
    ``MARKETPLACE_JSON_ROOT_KEYS``).

    **Severity is split by branch**, verified against ``claude plugin
    validate`` v2.1.263 (issue #145):

    - Unrecognized/misplaced top-level keys -> **warning**: the vendor CLI
      reports these under ``warnings`` with ``errors: []`` and exits 0.
    - A non-object ``marketplace.json`` root -> **error**: a genuine
      structural defect: the vendor CLI still reports a real error and a
      non-zero exit for this case.

    Detection is **direct**: ``.claude-plugin/marketplace.json`` is read and
    decoded, then its root keys are classified by
    ``analyze_marketplace_root_keys``.  Because the file must be parsed before
    its keys can be judged, this function also emits **PL002** when the file
    cannot be read or decoded.

    A second, **subprocess-derived** PL006 lives in
    ``claude_validation_failure_issue``: a failed ``claude plugin validate``
    run whose output mentions a marketplace with "unrecognized keys" and that
    matched no PL001-PL005 pattern.

    Missing ``marketplace.json`` is not an issue — most plugins have none.

    **Fix:** There is no auto-fix (github.com/bitflight-devops/skilllint#114:
    an earlier relocation fix silently rewrote valid files carrying documented
    root fields).  Correct the file by hand, and correct it two different ways
    depending on the key (see ``MARKETPLACE_METADATA_RELOCATABLE_KEYS``):

    - A key recognized elsewhere in the plugin ecosystem (``author``,
      ``homepage``, ``repository``, ``license``, ``keywords``) almost
      certainly holds real data -- move it under ``metadata`` instead of
      deleting it:

      ```json
      {
        "name": "my-catalog",
        "owner": {"name": "my-org"},
        "plugins": [],
        "metadata": {
          "repository": "https://github.com/my-org/my-plugin"
        }
      }
      ```

    - A genuinely unrecognized key (a typo, or a field with no meaning
      anywhere in the schema) should be removed or renamed.

    Args:
        plugin_dir: Plugin root directory containing ``.claude-plugin/``.

    Returns:
        Issues describing an unparseable (PL002) or schema-violating (PL006)
        ``marketplace.json``; empty when the file is absent or conforming.

    <!-- examples: PL006 -->
    """
    mp_path = plugin_dir / ".claude-plugin" / "marketplace.json"
    if not mp_path.exists():
        return []
    try:
        raw = msgspec.json.decode(mp_path.read_bytes())
    except msgspec.DecodeError as e:
        return [
            _make_issue(
                field="marketplace.json",
                severity="error",
                message=f"Invalid JSON syntax in marketplace.json: {e}",
                code="PL002",
                suggestion=f"marketplace.json must be valid JSON. Schema: {MARKETPLACE_MANIFEST_SCHEMA_URL}",
            )
        ]
    except OSError as e:
        return [
            _make_issue(
                field="marketplace.json", severity="error", message=f"Cannot read marketplace.json: {e}", code="PL002"
            )
        ]
    if not isinstance(raw, dict):
        return [
            _make_issue(
                field="marketplace.json",
                severity="error",
                message="marketplace.json must be a JSON object at the root",
                code="PL006",
                suggestion=f"See: {MARKETPLACE_MANIFEST_SCHEMA_URL}",
            )
        ]
    relocatable, unknown = analyze_marketplace_root_keys(raw)
    if not relocatable and not unknown:
        return []
    parts: list[str] = []
    if relocatable:
        relocatable_keys = ", ".join(f"`{k}`" for k in relocatable)
        parts.append(f"move these under `metadata` by hand (there is no auto-fix): {relocatable_keys}")
    if unknown:
        unknown_keys = ", ".join(f"`{k}`" for k in unknown)
        parts.append(f"remove or rename these unrecognized top-level keys: {unknown_keys}")
    detail = "; ".join(parts)
    suggestion = (
        "Claude Code marketplace manifests only allow top-level `name`, `owner`, `plugins`, `metadata`, "
        "`$schema`, `description`, `version`, `allowCrossMarketplaceDependenciesOn`, and `renames`. "
        # Capitalize only the leading letter -- str.capitalize() would lowercase a
        # user's own camelCase key name embedded later in `detail`.
        f"{detail[:1].upper()}{detail[1:]}. Reference: {MARKETPLACE_MANIFEST_SCHEMA_URL}"
    )
    return [
        _make_issue(
            field="marketplace.json",
            severity="warning",
            message=f"marketplace.json violates the Claude Code marketplace schema: {detail}.",
            code="PL006",
            suggestion=suggestion,
        )
    ]


@dataclass(frozen=True, slots=True)
class SourceEntry:
    """Regular non-symlinked source file inside a plugin directory."""

    path: Path
    rel_path: str
    size_bytes: int


def _has_symlink_component(plugin_abs: Path, rel_path: Path) -> bool:
    """Return True if any directory segment between *plugin_abs* and *rel_path* is a symlink."""
    current = plugin_abs
    for part in rel_path.parts[:-1]:
        current /= part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                return True
        except OSError:
            return True
    return False


def _iter_plugin_candidate_paths(plugin_root: Path) -> list[Path]:
    """Return candidate paths under *plugin_root* via git index/worktree or pruned os.walk."""
    plugin_abs = Path(os.path.normpath(plugin_root.absolute()))
    try:
        repo = Repo(plugin_abs, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError):
        repo = None

    if repo is not None and repo.working_tree_dir is not None:
        repo_root = Path(os.path.normpath(Path(repo.working_tree_dir).absolute()))
        if plugin_abs.is_relative_to(repo_root):
            rel_prefix = plugin_abs.relative_to(repo_root).as_posix()
            ls_args = ["-z", "--cached", "--others", "--exclude-standard"]
            if rel_prefix != ".":
                ls_args.extend(["--", f":(literal){rel_prefix}"])
            try:
                raw = repo.git.ls_files(*ls_args, stdout_as_string=False, strip_newline_in_stdout=False)
                if isinstance(raw, bytes):
                    return [repo_root / os.fsdecode(item) for item in raw.split(b"\0") if item]
            except GitCommandError:
                pass

    candidates: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(plugin_root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]
        base = Path(dirpath)
        candidates.extend(base / name for name in filenames)
    return candidates


def enumerate_plugin_source_files(plugin_root: Path) -> list[SourceEntry]:
    """Enumerate regular non-symlinked source files in *plugin_root* with worktree byte sizes.

    Uses ``git`` tracked + untracked-non-ignored files when inside a Git
    repository, or ``os.walk(followlinks=False)`` otherwise, applying
    ``EXCLUDED_DIR_NAMES`` and ``.pluginvalidatorignore`` uniformly on both
    branches and skipping symlinks (files and intermediate directories) via
    ``lstat()``.
    """
    if not plugin_root.is_dir():
        return []
    plugin_abs = Path(os.path.normpath(plugin_root.absolute()))
    ignore_patterns = _load_ignore_patterns()
    entries: list[SourceEntry] = []
    seen_rel: set[str] = set()

    for candidate in _iter_plugin_candidate_paths(plugin_root):
        candidate_abs = Path(os.path.normpath(candidate.absolute()))
        if not candidate_abs.is_relative_to(plugin_abs):
            continue
        rel_obj = candidate_abs.relative_to(plugin_abs)
        rel_path = rel_obj.as_posix()
        if not rel_path or rel_path == "." or rel_path in seen_rel:
            continue
        if any(part in EXCLUDED_DIR_NAMES for part in PurePath(rel_path).parts[:-1]):
            continue
        if _has_symlink_component(plugin_abs, rel_obj):
            continue
        if ignore_patterns and _is_ignored(candidate, ignore_patterns):
            continue
        try:
            st = candidate.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        seen_rel.add(rel_path)
        entries.append(SourceEntry(path=candidate, rel_path=rel_path, size_bytes=st.st_size))

    return sorted(entries, key=lambda entry: entry.rel_path)


def check_plugin_markdown_utf8(entries: Sequence[SourceEntry]) -> list[ValidationIssue]:
    """Check every Markdown file in *entries* for strict UTF-8 readability (FM002)."""
    from skilllint.models import ValidationIssue  # noqa: PLC0415

    issues: list[ValidationIssue] = []
    for entry in entries:
        if entry.path.suffix.lower() != ".md":
            continue
        try:
            entry.path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(
                ValidationIssue(
                    field=entry.rel_path,
                    severity="error",
                    message=f"Could not read file: {exc}",
                    code="FM002",
                    source_location=SourceLocation(path=entry.path),
                    docs_url=rule_reference("FM002"),
                )
            )
    return issues


@skilllint_rule(
    "PL008",
    severity="info",
    category="plugin",
    platforms=["agentskills"],
    fixable=False,
    default_enabled=False,
    # No authority: opinion-catalog.json records this byte budget as a lint
    # opinion with no upstream spec, so violations carry no vendor origin.
)
def check_pl008(
    entries: Sequence[SourceEntry],
    *,
    max_source_bytes: int = MAX_SOURCE_FILE_BYTES,
    max_lock_bytes: int = MAX_DEPENDENCY_LOCK_BYTES,
    lock_names: frozenset[str] = DEPENDENCY_LOCK_NAMES,
) -> list[ValidationIssue]:
    """## PL008 — Plugin source file exceeds byte budget

    Oversized source, documentation, or vendored files inside a plugin bundle
    bloat installation payloads and prompt context budgets. Recognized
    dependency lockfiles receive a higher 2 MB cap; all other regular plugin
    files default to 150,000 bytes.

    **Default:** Off (`default_enabled=False`). Enable with `--preset recommended`
    or set `"preset": "recommended"` / `"enable": ["PL008"]` in `.skilllint.json`.
    Configure the source byte threshold via `thresholds.PL008` and optionally
    promote severity to `"error"` via `severity.PL008`.

    **Source:** Lint opinion (no upstream spec).

    **Fix:** Split large files, exclude vendored artifacts via `.gitignore` or
    `.pluginvalidatorignore`, or raise `thresholds.PL008` in `.skilllint.json`.

    <!-- examples: PL008 -->
    """
    from skilllint.models import ValidationIssue  # noqa: PLC0415

    issues: list[ValidationIssue] = []
    for entry in entries:
        limit = max_lock_bytes if entry.path.name in lock_names else max_source_bytes
        if entry.size_bytes <= limit:
            continue
        issues.append(
            ValidationIssue(
                field=entry.rel_path,
                severity="info",
                message=(
                    f"Plugin file '{entry.rel_path}' exceeds byte budget ({entry.size_bytes:,} bytes > {limit:,} bytes)"
                ),
                code="PL008",
                source_location=SourceLocation(path=entry.path),
                docs_url=rule_reference("PL008"),
                suggestion=(
                    "Split large files, exclude generated assets via .gitignore or "
                    ".pluginvalidatorignore, or configure thresholds.PL008 in .skilllint.json"
                ),
            )
        )
    return issues


__all__ = [
    "MARKETPLACE_JSON_ROOT_KEYS",
    "MARKETPLACE_MANIFEST_SCHEMA_URL",
    "MARKETPLACE_METADATA_RELOCATABLE_KEYS",
    "PLUGIN_MANIFEST_SCHEMA_URL",
    "SourceEntry",
    "analyze_marketplace_root_keys",
    "check_pl001",
    "check_pl002",
    "check_pl003",
    "check_pl004",
    "check_pl005",
    "check_pl006",
    "check_pl008",
    "check_plugin_markdown_utf8",
    "claude_validation_failure_issue",
    "enumerate_plugin_source_files",
]
