"""HK-series hooks validation rules (HK001-HK006).

HK001-HK006 detection lives here.  ``HookValidator`` in ``validators/hooks.py``
is a thin wrapper that calls these functions and packages the result; it
retains the auto-fix, which mutates the filesystem and is a validator concern
rather than a rule concern.

Detection reads the hook mapping from hooks.json or frontmatter (and, for
HK004/HK005, the filesystem), so signatures state the input each rule reads.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | HK001 | Invalid hooks.json structure                              | error     |
    | HK002 | Invalid event type in hooks.json                          | error     |
    | HK003 | Invalid hook entry structure                               | error     |
    | HK004 | Hook script referenced but not found                      | error     |
    | HK005 | Hook script exists but is not executable                  | warning   |
    | HK006 | Hook configuration is ignored or unsupported             | warning   |
    +-------+-----------------------------------------------------------+-----------+

Import note: ValidationIssue comes from the dependency-light ``models`` module,
so this rule module does not depend on the legacy validation/CLI module.
"""

from __future__ import annotations

import os
import re
import shlex
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from skilllint.boundary.hooks_json_ingest import HooksJsonDefect, ingest_hooks_json
from skilllint.rule_registry import _make_issue, skilllint_rule

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from pydantic import JsonValue

    from skilllint.models import ValidationIssue

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

# Rule data for HK002: the event names Claude Code dispatches hooks for.
# Source: https://code.claude.com/docs/en/hooks.md#hook-events, retrieved
# 2026-12-06. PreSkillShellCommand requires Claude Code v2.1.332 or later.
# Provenance claim HK002.valid_event_types; refreshed by refresh_claim_values.py.
VALID_EVENT_TYPES: frozenset[str] = frozenset({
    "SessionStart",
    "Setup",
    "InstructionsLoaded",
    "UserPromptSubmit",
    "UserPromptExpansion",
    "PreSkillShellCommand",
    "PreToolUse",
    "PermissionRequest",
    "PermissionDenied",
    "PostToolUse",
    "PostToolUseFailure",
    "PostToolBatch",
    "Notification",
    "MessageDisplay",
    "SubagentStart",
    "SubagentStop",
    "Stop",
    "StopFailure",
    "TeammateIdle",
    "TaskCreated",
    "TaskCompleted",
    "ConfigChange",
    "CwdChanged",
    "DirectoryAdded",
    "FileChanged",
    "WorktreeCreate",
    "WorktreeRemove",
    "PreCompact",
    "PostCompact",
    "PreModelSwitch",
    "PostModelSwitch",
    "Elicitation",
    "ElicitationResult",
    "SessionEnd",
})

# Rule data for HK003: the accepted values of a hook entry's "type" field.
# Source: .claude/vendor/sources/hooks-2026-08-28-0408.md, "Common fields" table.
# Provenance claim HK003.valid_hook_types.
VALID_HOOK_TYPES: frozenset[str] = frozenset({"command", "http", "mcp_tool", "prompt", "agent"})

# Rule data for HK003: the companion field(s) each hook type requires.
# mcp_tool requires both "server" and "tool" (source: "MCP tool hook fields"
# section of the same doc), which a single-field mapping cannot express.
_REQUIRED_FIELDS_BY_HOOK_TYPE: dict[str, tuple[str, ...]] = {
    "command": ("command",),
    "prompt": ("prompt",),
    "http": ("url",),
    "agent": ("prompt",),
    "mcp_tool": ("server", "tool"),
}

# Claude Code hooks reference, "Common fields", "Command hook fields", "HTTP
# hook fields", "MCP tool hook fields", and "Prompt hook configuration":
# https://code.claude.com/docs/en/hooks.md#hook-handler-fields
# No numeric range is imposed: the reference defines seconds, not a bound.
_COMMON_FIELDS = frozenset({"type", "if", "timeout", "statusMessage", "once"})
_FIELDS_BY_HOOK_TYPE: dict[str, frozenset[str]] = {
    "command": frozenset({"command", "args", "async", "asyncRewake", "shell", "onFailure"}),
    "http": frozenset({"url", "headers", "allowedEnvVars", "onFailure"}),
    "mcp_tool": frozenset({"server", "tool", "input", "onFailure"}),
    "prompt": frozenset({"prompt", "model", "continueOnBlock"}),
    "agent": frozenset({"prompt", "model"}),
}
_STRING_FIELDS = frozenset({"command", "url", "prompt", "server", "tool", "model", "if", "statusMessage"})
_BOOLEAN_FIELDS = frozenset({"async", "asyncRewake", "once", "continueOnBlock"})
_STRING_LIST_FIELDS = frozenset({"args", "allowedEnvVars"})
_ENUM_FIELDS: dict[str, frozenset[str]] = {
    "shell": frozenset({"bash", "powershell"}),
    "onFailure": frozenset({"continue", "block"}),
}
_KNOWN_FIELDS = _COMMON_FIELDS | frozenset().union(*_FIELDS_BY_HOOK_TYPE.values())

# Event/type support and ignored options come directly from the reference:
# https://code.claude.com/docs/en/hooks.md#prompt-based-hooks
_ALL_TYPES_EVENTS = frozenset({
    "PermissionDenied",
    "PostToolBatch",
    "PostToolUse",
    "PostToolUseFailure",
    "PreToolUse",
    "Stop",
    "SubagentStop",
    "TaskCompleted",
    "TaskCreated",
    "TeammateIdle",
    "UserPromptExpansion",
    "UserPromptSubmit",
})
_IF_EVENTS = frozenset({
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionRequest",
    "PermissionDenied",
    "PreSkillShellCommand",
})
# https://code.claude.com/docs/en/hooks.md#matcher-patterns
_NO_MATCHER_EVENTS = frozenset({
    "CwdChanged",
    "UserPromptSubmit",
    "PostToolBatch",
    "Stop",
    "TeammateIdle",
    "TaskCreated",
    "TaskCompleted",
    "WorktreeCreate",
    "WorktreeRemove",
    "MessageDisplay",
})
# https://code.claude.com/docs/en/hooks.md#block-the-action-when-a-hook-fails
_NO_FAILURE_CONTROL_EVENTS = frozenset({"Stop", "SubagentStop", "TaskCompleted", "TeammateIdle"})

# Claude Code v2.1.304+: each source's invoked skills share these per-session
# registration budgets. One skill exceeding either budget cannot register any
# of its hooks, regardless of what else has already loaded.
# https://code.claude.com/docs/en/hooks.md#limits-on-skill-hooks
MAX_SKILL_HOOKS_PER_SOURCE = 1024
MAX_SKILL_HOOK_MATCHER_CHARACTERS_PER_SOURCE = 16384


def _hook_issue(
    *, field: str, severity: Literal["error", "warning", "info"], message: str, code: str, suggestion: str | None = None
) -> ValidationIssue:
    """Attach the owning harness to both JSON and embedded hook findings."""
    return _make_issue(field=field, severity=severity, message=message, code=code, suggestion=suggestion).model_copy(
        update={"platform": "claude-code"}
    )


# ---------------------------------------------------------------------------
# Shared scanning helpers
#
# Used by both detection (below) and repair (``HookValidator.fix``) so the two
# can never disagree about which hook entries and scripts are in scope.
# ---------------------------------------------------------------------------


def is_file_path_reference(command: str) -> bool:
    """Return True if *command* looks like a file path rather than a bare shell command.

    File path references start with ``./``, ``../``, ``/`` (absolute), or
    ``${CLAUDE_PLUGIN_ROOT}/``.  Bare shell commands (e.g. ``echo hello``,
    ``python3 -m pytest``) do not match.

    Args:
        command: The ``command`` value from a hook entry.

    Returns:
        True if command is a file path reference, False otherwise.
    """
    return bool(command) and (command.startswith(("./", "../", "/", "${CLAUDE_PLUGIN_ROOT}/")))


def find_hook_plugin_dir(base_dir: Path) -> Path:
    """Find the hook plugin directory by checking .claude-plugin/ directory existence.

    Unlike find_plugin_dir, this checks for the presence of the
    ``.claude-plugin/`` directory rather than ``plugin.json``.  It also returns
    *base_dir* as a fallback rather than None, because hook files may exist in a
    plugin directory even when plugin.json is absent or malformed.

    Args:
        base_dir: Base directory to search from.

    Returns:
        Plugin directory path if .claude-plugin/ exists, otherwise base_dir.
    """
    current = base_dir.resolve()
    for parent in [current, *current.parents]:
        if (parent / ".claude-plugin").is_dir():
            return parent
    return base_dir


def iter_hook_entries(hooks_dict: Mapping[str, JsonValue]) -> Iterator[JsonValue]:
    """Yield every hook entry dict in a hooks configuration mapping.

    Walks ``{event_type: [{"hooks": [entry, ...]}, ...]}``, skipping anything
    not shaped that way.  Structural complaints about the skipped values are
    HK003's job, not this helper's.

    Args:
        hooks_dict: Hooks configuration mapping event types to hook groups.

    Yields:
        Each hook entry dict found, in document order.
    """
    for groups in hooks_dict.values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            hook_entries = group.get("hooks", [])
            if not isinstance(hook_entries, list):
                continue
            for entry in hook_entries:
                if isinstance(entry, dict):
                    yield entry


def iter_command_scripts(hook_entries: Iterable[object], base_dir: Path) -> Iterator[tuple[str, Path]]:
    """Yield ``(command, resolved_path)`` for every file-path command reference.

    Entries that are not ``type: command``, or whose command is a bare shell
    command rather than a file path, are skipped.  ``${CLAUDE_PLUGIN_ROOT}`` is
    substituted with the detected plugin root and relative paths are resolved
    against *base_dir*.  Existence is not checked here — callers decide what a
    missing file means.

    Args:
        hook_entries: Hook entry objects to inspect.
        base_dir: Directory used as the resolution base for relative paths.

    Yields:
        Tuples of the original command string and its resolved filesystem path.
    """
    plugin_root = find_hook_plugin_dir(base_dir)

    for entry in hook_entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "command":
            continue

        command = entry.get("command", "")
        if not isinstance(command, str):
            continue
        executable = _literal_hook_executable(command, entry)
        if executable is None or not is_file_path_reference(executable):
            continue

        # Substitute ${CLAUDE_PLUGIN_ROOT} with the detected plugin root
        resolved_command = executable.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin_root))
        # Unknown environment/user-config expansions and globbing cannot be
        # resolved from this file alone. Never invent a missing literal path.
        if any(character in resolved_command for character in "$`*?[]"):
            continue

        resolved_path = Path(resolved_command)
        if not resolved_path.is_absolute():
            resolved_path = base_dir / resolved_command
            # Invalid Unicode/NUL and symlink loops cannot name a usable
            # executable. Keep the lexical path so HK004 reports it;
            # Path.exists() safely returns False for these failures.
            with suppress(ValueError, RuntimeError):
                resolved_path = resolved_path.resolve()

        yield command, resolved_path


def _without_shell_comments(command: str) -> str:
    """Remove unquoted comments that start a shell word, retaining literal #."""
    result: list[str] = []
    quote = ""
    escaped = False
    word_start = True
    comment = False
    for character in command:
        if comment and character != "\n":
            continue
        comment = False
        if escaped:
            escaped = False
            if character != "\n":
                word_start = False
        elif quote:
            escaped = character == "\\" and quote == '"'
            quote = "" if character == quote else quote
        elif character == "\\":
            escaped = True
        elif character in "\"'":
            quote = character
            word_start = False
        elif character == "#" and word_start:
            comment = True
            continue
        else:
            word_start = character in " \t\n;&|<>()"
        result.append(character)
    return "".join(result)


def _literal_hook_executable(command: str, entry: Mapping[str, object]) -> str | None:
    """Extract a literal executable without evaluating shell syntax.

    Exec form uses ``command`` verbatim. For simple POSIX shell form, shlex
    separates arguments and quotes, so ``./check.sh --check`` checks only the
    script. Compound commands, substitutions and PowerShell need a shell's
    runtime context and are deliberately skipped.

    Source: https://code.claude.com/docs/en/hooks.md#exec-form-and-shell-form
    """
    if "args" in entry:
        return command
    if entry.get("shell") == "powershell":
        return None
    command = _without_shell_comments(command)
    if "`" in command or "$(" in command:
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lexer.commenters = ""
        lexer.whitespace = " \t\n"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    if not tokens or any(token and all(character in ";&|<>()" for character in token) for token in tokens):
        return None
    return tokens[0]


def load_hooks_object(path: Path) -> tuple[dict[str, JsonValue] | None, list[ValidationIssue]]:
    """Read *path* and return its validated top-level ``"hooks"`` object.

    Ingestion happens in :mod:`skilllint.boundary.hooks_json_ingest`, which
    validates the untrusted payload with Pydantic and returns either a concrete
    mapping or a :class:`~skilllint.boundary.hooks_json_ingest.HooksJsonDefect`.
    This function only turns a defect into the HK001 issue that reports it --
    the wording, severity and docs anchor belong to the rule, not the boundary.

    Args:
        path: Path to a hooks.json file.

    Returns:
        ``(hooks_object, [])`` when the file is structurally valid, otherwise
        ``(None, [issue])`` with the HK001 issue describing the failure.
    """
    result = ingest_hooks_json(path)
    if isinstance(result, HooksJsonDefect):
        return None, [
            _hook_issue(
                field=result.field, severity="error", message=result.message, code="HK001", suggestion=result.suggestion
            )
        ]
    return result, []


# ---------------------------------------------------------------------------
# HK001 — Invalid hooks.json structure
# ---------------------------------------------------------------------------


@skilllint_rule(
    "HK001",
    severity="error",
    category="hook",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": "https://code.claude.com/docs/en/hooks.md#configuration"},
)
def check_hk001(path: Path) -> list[ValidationIssue]:
    """## HK001 — Invalid hooks.json structure

    The ``hooks.json`` file has an invalid top-level structure.  This rule
    fires when:

    - The file cannot be read (I/O error).
    - The file contains malformed JSON that cannot be parsed.
    - The parsed JSON is not an object, or does not have a top-level
      ``"hooks"`` key.
    - The value of the ``"hooks"`` key is not an object (dict).

    A valid ``hooks.json`` must have the shape:

    ```json
    {
      "hooks": {
        "EventType": [...]
      }
    }
    ```

    HK001 is terminal: when it fires there is no usable hooks object, so
    HK002-HK005 do not run against the file.

    **Fix:** Ensure ``hooks.json`` is valid JSON containing a top-level
    ``"hooks"`` key whose value is an object:

    ```json
    {
      "hooks": {
        "PreToolUse": [
          {
            "hooks": [
              {"type": "command", "command": "./hooks/pre-tool.sh"}
            ]
          }
        ]
      }
    }
    ```

    Args:
        path: Path to the hooks.json file to read and parse.

    Returns:
        A single-issue list describing the structural failure, or an empty list
        when the file parses to a valid top-level hooks object.

    <!-- examples: HK001 -->
    """
    return load_hooks_object(path)[1]


# ---------------------------------------------------------------------------
# HK002 — Invalid event type in hooks.json
# ---------------------------------------------------------------------------


@skilllint_rule(
    "HK002",
    severity="error",
    category="hook",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": "https://code.claude.com/docs/en/hooks.md#hook-events"},
)
def check_hk002(hooks_config: Mapping[str, JsonValue]) -> list[ValidationIssue]:
    """## HK002 — Invalid event type in hooks.json

    A key under ``hooks`` in ``hooks.json`` is not a recognised Claude Code
    event type.  Claude Code silently ignores unknown event types, but
    ``skilllint`` flags them so misspelled or outdated event names are caught
    before deployment.

    Valid event types include: ``SessionStart``, ``Setup``,
    ``InstructionsLoaded``, ``UserPromptSubmit``, ``UserPromptExpansion``,
    ``PreSkillShellCommand``,
    ``PreToolUse``, ``PermissionRequest``, ``PermissionDenied``,
    ``PostToolUse``, ``PostToolUseFailure``, ``PostToolBatch``,
    ``Notification``, ``MessageDisplay``, ``SubagentStart``,
    ``SubagentStop``, ``Stop``, ``StopFailure``, ``TeammateIdle``,
    ``TaskCreated``, ``TaskCompleted``, ``ConfigChange``, ``CwdChanged``,
    ``DirectoryAdded``, ``FileChanged``, ``WorktreeCreate``,
    ``WorktreeRemove``, ``PreCompact``, ``PostCompact``, ``PreModelSwitch``,
    ``PostModelSwitch``, ``Elicitation``, ``ElicitationResult``,
    ``SessionEnd``.

    **Source:** the module-level ``VALID_EVENT_TYPES`` frozenset — the
    canonical set of accepted event type strings.

    **Fix:** Replace the unrecognised event type with a valid one:

    ```json
    {
      "hooks": {
        "PreToolUse": [...]
      }
    }
    ```

    Args:
        hooks_config: The parsed top-level ``"hooks"`` object.

    Returns:
        One issue per key that is not a recognised event type.

    <!-- examples: HK002 -->
    """
    return [
        _hook_issue(
            field=f"hooks.{event_type}",
            severity="error",
            message=f"Invalid event type: '{event_type}'",
            code="HK002",
            suggestion=f"Valid event types: {', '.join(sorted(VALID_EVENT_TYPES))}",
        )
        for event_type in hooks_config
        if event_type not in VALID_EVENT_TYPES
    ]


# ---------------------------------------------------------------------------
# HK003 — Invalid hook entry structure
# ---------------------------------------------------------------------------


def _check_hook_entry(entry: JsonValue, field_prefix: str) -> list[ValidationIssue]:
    """Validate a single hook entry.

    Args:
        entry: The hook entry object to validate.
        field_prefix: JSON path of this entry, used to build issue fields.

    Returns:
        HK003 issues for this entry; empty when it is well formed.
    """
    if not isinstance(entry, dict):
        return [_hook_issue(field=field_prefix, severity="error", message="Hook entry must be an object", code="HK003")]

    hook_type = entry.get("type")
    if not isinstance(hook_type, str) or hook_type not in VALID_HOOK_TYPES:
        return [
            _hook_issue(
                field=f"{field_prefix}.type",
                severity="error",
                message=f"Invalid or missing hook type: '{hook_type}'",
                code="HK003",
                suggestion=f"Hook type must be one of: {', '.join(sorted(VALID_HOOK_TYPES))}",
            )
        ]

    issues = [
        _hook_issue(
            field=f"{field_prefix}.{required_field}",
            severity="error",
            message=f"Hook type '{hook_type}' requires '{required_field}' field",
            code="HK003",
        )
        for required_field in _REQUIRED_FIELDS_BY_HOOK_TYPE[hook_type]
        if required_field not in entry
    ]
    fields = _COMMON_FIELDS | _FIELDS_BY_HOOK_TYPE[hook_type]
    for name in fields & entry.keys():
        expected = _invalid_field_expectation(name, entry[name])
        if expected is not None:
            issues.append(
                _hook_issue(
                    field=f"{field_prefix}.{name}",
                    severity="error",
                    code="HK003",
                    message=f"Hook field '{name}' must be {expected}",
                )
            )
    return issues


def _invalid_field_expectation(name: str, value: JsonValue) -> str | None:
    """Return the documented type/value expectation for an invalid field."""
    expected: str | None = None
    if name in _STRING_FIELDS and not isinstance(value, str):
        expected = "a string"
    elif name in _BOOLEAN_FIELDS and not isinstance(value, bool):
        expected = "a boolean"
    elif name == "timeout" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        expected = "a number of seconds"
    elif name in _STRING_LIST_FIELDS and (
        not isinstance(value, list) or any(not isinstance(item, str) for item in value)
    ):
        expected = "an array of strings"
    elif name == "headers" and (
        not isinstance(value, dict) or any(not isinstance(item, str) for item in value.values())
    ):
        expected = "an object with string header values"
    elif name == "input" and not isinstance(value, dict):
        expected = "an object of tool arguments"
    elif name in _ENUM_FIELDS and (not isinstance(value, str) or value not in _ENUM_FIELDS[name]):
        expected = "one of: " + ", ".join(sorted(_ENUM_FIELDS[name]))
    return expected


def _check_hook_group(group: JsonValue, event_type: str, group_idx: int) -> list[ValidationIssue]:
    """Validate a single hook group within an event type.

    Args:
        group: The hook group object to validate.
        event_type: Parent event type name.
        group_idx: Index of this group in the event type array.

    Returns:
        HK003 issues for this group and its entries.
    """
    field = f"hooks.{event_type}[{group_idx}]"

    if not isinstance(group, dict):
        return [_hook_issue(field=field, severity="error", message="Hook group must be an object", code="HK003")]

    hook_entries = group.get("hooks")
    if not isinstance(hook_entries, list):
        return [
            _hook_issue(
                field=field,
                severity="error",
                message="Hook group must have 'hooks' array",
                code="HK003",
                suggestion='Each hook group needs: {"hooks": [...]}',
            )
        ]

    issues: list[ValidationIssue] = []
    if "matcher" in group and not isinstance(group["matcher"], str):
        issues.append(
            _hook_issue(
                field=f"{field}.matcher", severity="error", code="HK003", message="Hook matcher must be a string"
            )
        )
    for entry_idx, entry in enumerate(hook_entries):
        issues.extend(_check_hook_entry(entry, f"{field}.hooks[{entry_idx}]"))
    return issues


@skilllint_rule(
    "HK003",
    severity="error",
    category="hook",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": "https://code.claude.com/docs/en/hooks.md#common-fields"},
)
def check_hk003(hooks_config: Mapping[str, JsonValue]) -> list[ValidationIssue]:
    """## HK003 — Invalid hook entry structure

    A hook group or hook entry in hooks.json or frontmatter is structurally invalid.
    This rule fires when any of the following are true:

    - An event type value is not a list of hook groups.
    - A hook group is not an object.
    - A hook group does not contain a ``"hooks"`` key with a list value.
    - A hook entry is not an object.
    - A hook entry has an invalid or missing ``"type"`` field.  Valid types
      are ``"command"``, ``"http"``, ``"mcp_tool"``, ``"prompt"``, and
      ``"agent"``.
    - A ``"command"`` entry is missing the required ``"command"`` field.
    - A ``"prompt"`` entry is missing the required ``"prompt"`` field.
    - An ``"http"`` entry is missing the required ``"url"`` field.
    - An ``"agent"`` entry is missing the required ``"prompt"`` field.
    - An ``"mcp_tool"`` entry is missing the required ``"server"`` and/or
      ``"tool"`` fields.
    - A handler field or matcher has the wrong documented type or enum value.

    Event types that HK002 rejects are skipped: an unrecognised event name is
    reported once, and its contents are not additionally picked apart here.

    **Fix:** Ensure each hook group and entry follows the required schema:

    ```json
    {
      "hooks": {
        "PreToolUse": [
          {
            "hooks": [
              {"type": "command", "command": "./hooks/pre-tool.sh"},
              {"type": "prompt", "prompt": "Summarise changes before tool use."}
            ]
          }
        ]
      }
    }
    ```

    Args:
        hooks_config: The parsed top-level ``"hooks"`` object.

    Returns:
        One issue per structural defect found in the hook groups and entries.

    <!-- examples: HK003 -->
    """
    issues: list[ValidationIssue] = []

    for event_type, hook_groups in hooks_config.items():
        if event_type not in VALID_EVENT_TYPES:
            # Already reported by HK002; its contents are not inspected.
            continue

        if not isinstance(hook_groups, list):
            issues.append(
                _hook_issue(
                    field=f"hooks.{event_type}",
                    severity="error",
                    message=f"Event type '{event_type}' value must be an array of hook groups",
                    code="HK003",
                )
            )
            continue

        for group_idx, group in enumerate(hook_groups):
            issues.extend(_check_hook_group(group, event_type, group_idx))

    return issues


# ---------------------------------------------------------------------------
# HK006 — Hook configuration has no effect or is unsupported on this event
# ---------------------------------------------------------------------------


def _supported_hook_types(event: str) -> frozenset[str]:
    if event in _ALL_TYPES_EVENTS:
        return VALID_HOOK_TYPES
    if event == "PermissionRequest":
        return VALID_HOOK_TYPES - {"agent"}
    if event == "Setup":
        return frozenset({"command"})
    if event == "SessionStart":
        return frozenset({"command", "mcp_tool"})
    return frozenset({"command", "http", "mcp_tool"})


def _hook_option_warnings(
    entry: Mapping[str, JsonValue], event: str, field: str, *, skill: bool
) -> list[ValidationIssue]:
    hook_type = entry.get("type")
    if not isinstance(hook_type, str) or hook_type not in VALID_HOOK_TYPES:
        return []
    notes: list[tuple[str, str]] = []
    if hook_type not in _supported_hook_types(event):
        consequence = "blocks injected commands" if event == "PreSkillShellCommand" else "does not run"
        notes.append(("type", f"Hook type '{hook_type}' {consequence} on {event}"))
    fields = _COMMON_FIELDS | _FIELDS_BY_HOOK_TYPE[hook_type]
    notes.extend(
        (name, f"Hook field '{name}' does not apply to type '{hook_type}'")
        for name in (_KNOWN_FIELDS & entry.keys()) - fields
    )
    condition = entry.get("if")
    if isinstance(condition, str) and event not in _IF_EVENTS:
        notes.append(("if", f"A hook with 'if' set does not run on {event}"))
    if "once" in entry and not skill:
        notes.append(("once", "Hook 'once' is honored only in skill frontmatter"))
    if hook_type == "command":
        notes.extend(_command_option_warnings(entry, event))
    elif hook_type == "http":
        notes.extend(_http_option_warnings(entry))
    if entry.get("onFailure") == "block" and event in _NO_FAILURE_CONTROL_EVENTS:
        notes.append(("onFailure", f"Hook 'onFailure' has no effect on {event}"))
    return [
        _hook_issue(field=f"{field}.{name}", severity="warning", code="HK006", message=message)
        for name, message in notes
    ]


def _command_option_warnings(entry: Mapping[str, JsonValue], event: str) -> list[tuple[str, str]]:
    notes: list[tuple[str, str]] = []
    if "args" in entry:
        if "shell" in entry:
            notes.append(("shell", "Hook 'shell' is ignored in exec form when 'args' is set"))
        command = entry.get("command")
        if (
            isinstance(command, str)
            and "/" not in command
            and "\\" not in command
            and any(character.isspace() for character in command)
        ):
            notes.append(("command", "Exec-form command contains whitespace; move arguments into 'args'"))
    if entry.get("onFailure") == "block" and (entry.get("async") is True or entry.get("asyncRewake") is True):
        notes.append(("onFailure", "Background command hooks cannot enforce 'onFailure: block'"))
    if event == "PreSkillShellCommand" and (entry.get("async") is True or entry.get("asyncRewake") is True):
        notes.append(("async", "Background PreSkillShellCommand hooks cannot block injected commands"))
    return notes


def _http_option_warnings(entry: Mapping[str, JsonValue]) -> list[tuple[str, str]]:
    headers = entry.get("headers")
    allowed = entry.get("allowedEnvVars", [])
    if not isinstance(headers, dict) or not isinstance(allowed, list):
        return []
    names = {
        match.group(1) or match.group(2)
        for value in headers.values()
        if isinstance(value, str)
        for match in re.finditer(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}|\$([A-Za-z_][A-Za-z_0-9]*)", value)
    }
    unlisted = names - {value for value in allowed if isinstance(value, str)}
    if not unlisted:
        return []
    return [
        ("allowedEnvVars", "HTTP hook header variables become empty unless allowed: " + ", ".join(sorted(unlisted)))
    ]


@skilllint_rule(
    "HK006",
    severity="warning",
    category="hook",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": "https://code.claude.com/docs/en/hooks.md#configuration"},
)
def check_hk006(hooks_config: Mapping[str, JsonValue], *, skill: bool = False) -> list[ValidationIssue]:
    """## HK006 — Hook configuration is ignored or unsupported

    A structurally valid hook uses an event/type combination or option that
    Claude Code does not run or honor. For example, Setup only runs command
    hooks, ``if`` filters work only on tool events, and ``once`` applies only
    to skill frontmatter. HTTP header variables need ``allowedEnvVars``.

    These are warnings because the declaration can still be loaded while a
    handler or option is ignored. PreSkillShellCommand prompt/agent handlers
    instead block injected commands because those handler types cannot run.
    A skill that alone exceeds either per-source hook registration budget
    also receives a warning: none of that skill's hooks can register.

    **Fix:** Use a supported handler for the event, remove an ignored option,
    or move it to a context where Claude Code honors it.
    """
    warnings: list[ValidationIssue] = []
    hook_count = 0
    matcher_characters = 0
    for event, groups in hooks_config.items():
        if event not in VALID_EVENT_TYPES or not isinstance(groups, list):
            continue
        for index, group in enumerate(groups):
            if not isinstance(group, dict):
                continue
            field = f"hooks.{event}[{index}]"
            if event in _NO_MATCHER_EVENTS and isinstance(group.get("matcher"), str):
                warnings.append(
                    _hook_issue(
                        field=f"{field}.matcher",
                        severity="warning",
                        code="HK006",
                        message=f"Hook matcher is ignored on {event}",
                    )
                )
            entries = group.get("hooks")
            if isinstance(entries, list):
                hook_count += len(entries)
                matcher = group.get("matcher")
                if isinstance(matcher, str):
                    # A matcher's length counts once per handler under it.
                    matcher_characters += len(matcher) * len(entries)
                for entry_index, entry in enumerate(entries):
                    if isinstance(entry, dict):
                        warnings.extend(
                            _hook_option_warnings(entry, event, f"{field}.hooks[{entry_index}]", skill=skill)
                        )
    if skill:
        warnings.extend(_skill_hook_budget_warnings(hook_count, matcher_characters))
    return warnings


def _skill_hook_budget_warnings(hook_count: int, matcher_characters: int) -> list[ValidationIssue]:
    budgets = (
        (hook_count, MAX_SKILL_HOOKS_PER_SOURCE, "hooks"),
        (matcher_characters, MAX_SKILL_HOOK_MATCHER_CHARACTERS_PER_SOURCE, "matcher characters"),
    )
    return [
        _hook_issue(
            field="hooks",
            severity="warning",
            code="HK006",
            message=(
                f"This skill alone declares {count} {unit}, exceeding its source's per-session limit of {limit}; "
                "Claude Code registers none of this skill's frontmatter hooks"
            ),
        )
        for count, limit, unit in budgets
        if count > limit
    ]


# ---------------------------------------------------------------------------
# HK004 — Hook script referenced but not found
# ---------------------------------------------------------------------------


@skilllint_rule(
    "HK004",
    severity="error",
    category="hook",
    platforms=["claude-code"],
    # No authority: Claude Code's hooks docs describe the mechanism (a
    # command-type hook spawns the script at the given path) but never name a
    # missing script as a documented failure mode. This is skilllint's own
    # robustness check, not a claim traceable to an upstream spec.
)
def check_hk004(hook_entries: Iterable[object], base_dir: Path) -> list[ValidationIssue]:
    """## HK004 — Hook script referenced but not found

    A ``"command"`` hook entry points to a file path (starting with ``./``,
    ``../``, ``/``, or ``${CLAUDE_PLUGIN_ROOT}/``) that does not exist on the
    filesystem.  Claude Code will fail to execute the hook at runtime.

    Bare shell commands (e.g. ``echo hello``, ``python3 -m pytest``) are
    intentionally excluded from this check.

    **Fix:** Create the missing script at the referenced path, or update the
    path to point to an existing executable:

    ```bash
    # Create the missing hook script
    mkdir -p hooks
    cat > hooks/pre-tool.sh << 'EOF'
    #!/usr/bin/env bash
    echo "PreToolUse hook triggered"
    EOF
    git add hooks/pre-tool.sh
    git update-index --chmod=+x hooks/pre-tool.sh
    ```

    Args:
        hook_entries: Hook entry objects to inspect.
        base_dir: Directory used as the resolution base for relative paths.

    Returns:
        One issue per file-path command reference that does not exist on disk.

    <!-- examples: HK004 -->
    """
    return [
        _hook_issue(
            field="command",
            severity="error",
            message=f"Hook script not found: {command}",
            code="HK004",
            suggestion=f"Create the script at {resolved_path} or fix the path",
        )
        for command, resolved_path in iter_command_scripts(hook_entries, base_dir)
        if not resolved_path.exists()
    ]


# ---------------------------------------------------------------------------
# HK005 — Hook script exists but is not executable
# ---------------------------------------------------------------------------


_GIT_MODE_EXECUTABLE = 0o100755  # Git index mode for an executable regular file.


def _git_file_has_execute_bit(file_path: Path) -> bool | None:
    """Return the executable bit recorded by Git for a tracked file.

    Git's index mode is used rather than os.access so the result is portable
    across Windows and Unix checkouts. None means the path is not tracked in a
    readable Git working tree.
    """
    # Keep GitPython internals off the rule-registry import path.
    from git import Repo  # noqa: PLC0415
    from git.exc import InvalidGitRepositoryError, NoSuchPathError  # noqa: PLC0415
    from git.index.fun import entry_key  # noqa: PLC0415

    resolved = file_path.resolve()
    try:
        repo = Repo(resolved.parent, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError, OSError):
        return None

    if repo.working_tree_dir is None:
        return None
    try:
        rel = resolved.relative_to(Path(repo.working_tree_dir))
    except ValueError:
        return None

    rel_str = str(rel).replace("\\", "/")
    entry = repo.index.entries.get(entry_key(rel_str, 0))
    if entry is not None:
        return entry.mode == _GIT_MODE_EXECUTABLE

    try:
        blob = repo.head.commit.tree[rel_str]
    except KeyError:
        return None
    return blob.mode == _GIT_MODE_EXECUTABLE


@skilllint_rule(
    "HK005",
    severity="warning",
    category="hook",
    platforms=["claude-code"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/plugins-reference.md#hook-troubleshooting",
    },
    fixable=True,
)
def check_hk005(hook_entries: Iterable[object], base_dir: Path) -> list[ValidationIssue]:
    """## HK005 — Hook script exists but is not executable

    A ``"command"`` hook entry references a script that exists on disk but
    does not have the execute permission bit set.  Claude Code will fail to
    run the script at hook invocation time.

    The execute bit is checked via the Git index when the file is tracked by
    Git (cross-platform reliable), falling back to ``os.access(X_OK)`` when
    the file is not tracked.

    **Fix:** Mark the script executable.  Prefer the Git method for
    portability:

    ```bash
    # Git-tracked scripts (works on Windows too)
    git update-index --chmod=+x hooks/pre-tool.sh

    # Untracked / non-git scripts
    chmod +x hooks/pre-tool.sh
    ```

    This issue is auto-fixable: run ``skilllint check --fix`` to apply the
    executable bit automatically.  The repair lives on ``HookValidator.fix``.

    Args:
        hook_entries: Hook entry objects to inspect.
        base_dir: Directory used as the resolution base for relative paths.

    Returns:
        One warning per existing script that lacks the execute bit.

    <!-- examples: HK005 -->
    """
    issues: list[ValidationIssue] = []

    for command, resolved_path in iter_command_scripts(hook_entries, base_dir):
        if not resolved_path.exists():
            continue

        # Use Git's tracked mode when available for cross-platform consistency.
        # On Windows, os.access(X_OK) is unreliable; Git check ensures plugins
        # that pass on Windows will also pass on Linux.
        git_exec = _git_file_has_execute_bit(resolved_path)
        if git_exec is False:
            issues.append(
                _hook_issue(
                    field="command",
                    severity="warning",
                    message=f"Hook script is not executable in Git: {command}",
                    code="HK005",
                    suggestion=f"Run: git update-index --chmod=+x {resolved_path}",
                )
            )
        elif git_exec is None and not os.access(resolved_path, os.X_OK):
            # Fallback when not in Git: os.access works on Unix only
            issues.append(
                _hook_issue(
                    field="command",
                    severity="warning",
                    message=f"Hook script is not executable: {command}",
                    code="HK005",
                    suggestion=f"Run: chmod +x {resolved_path}",
                )
            )

    return issues


__all__ = [
    "MAX_SKILL_HOOKS_PER_SOURCE",
    "MAX_SKILL_HOOK_MATCHER_CHARACTERS_PER_SOURCE",
    "VALID_EVENT_TYPES",
    "VALID_HOOK_TYPES",
    "check_hk001",
    "check_hk002",
    "check_hk003",
    "check_hk004",
    "check_hk005",
    "check_hk006",
    "find_hook_plugin_dir",
    "is_file_path_reference",
    "iter_command_scripts",
    "iter_hook_entries",
    "load_hooks_object",
]
