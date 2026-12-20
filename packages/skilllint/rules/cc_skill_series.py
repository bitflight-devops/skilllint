"""Claude Code skill metadata and loading diagnostics.

These checks describe the local Claude Code skill contract, not the stricter
AgentSkills upload/packaging contract. Runtime effects are named explicitly:
ignored fields and fallback values are warnings; a reserved local folder that
will not load is an error. No check runs an injected shell command.
"""

from __future__ import annotations

import difflib
import os
import unicodedata
from enum import StrEnum
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import ValidationError

from skilllint.boundary.component_references import command_source_references_from_raw, component_references_from_raw
from skilllint.claude_command_context import (
    plugin_command_context,
    plugin_command_directory_skill,
    registered_plugin_skill,
)
from skilllint.frontmatter_core import ClaudeSkillFrontmatter, CommandFrontmatter
from skilllint.models import ValidationIssue, YamlValue
from skilllint.plugin_manifest import load_plugin_json
from skilllint.rule_registry import rule_reference, skilllint_rule
from skilllint.source_location import SourceLocation

_SKILLS_URL = "https://code.claude.com/docs/en/skills.md"
_PATHS_URL = "https://code.claude.com/docs/en/memory.md#path-specific-rules"
# skills.md Frontmatter reference / Skill descriptions are cut short. This is a
# listing default, not a loader rejection limit, and settings can override it.
DEFAULT_LISTING_DESCRIPTION_CHARS = 1536
# errors.md Skill or command name refused: over 256 characters is refused.
MAX_RUNTIME_SKILL_NAME_CHARS = 256
# memory.md Path-specific rules: the whole paths list shares these budgets.
PATH_EXPANSION_COUNT = 1000
PATH_EXPANSION_BYTES = 4 * 1024 * 1024
# derive exact supported YAML names from the profile model (not Python aliases).
CLAUDE_SKILL_FIELDS = frozenset(field.alias or name for name, field in ClaudeSkillFrontmatter.model_fields.items())
CLAUDE_COMMAND_FIELDS = frozenset(field.alias or name for name, field in CommandFrontmatter.model_fields.items())


class ClaudeMetadataProfile(StrEnum):
    """Native metadata behavior independent of portable file classification."""

    SKILL = "skill"
    COMMAND = "command"
    COMMAND_DIRECTORY_SKILL = "command-directory-skill"


def _issue(
    code: str,
    field: str,
    message: str,
    *,
    severity: Literal["error", "warning", "info"] = "warning",
    suggestion: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        field=field,
        severity=severity,
        message=message,
        suggestion=suggestion,
        docs_url=rule_reference(code),
        platform="claude-code",
    )


@skilllint_rule(
    "CC001",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _SKILLS_URL + "#frontmatter-reference"},
)
def check_cc001(
    data: dict[str, YamlValue], *, command: bool = False, profile: ClaudeMetadataProfile | None = None
) -> list[ValidationIssue]:
    """## CC001 — Invalid Claude Code skill or command metadata

    ## What it does
    Checks that known Claude Code skill and command frontmatter fields match
    the types and value shapes defined in Claude Code's frontmatter reference.

    ## Why is this bad?
    Malformed frontmatter values (such as a non-map `metadata` block or an
    invalid `context` value) are silently dropped or rejected at load time,
    causing expected skill options to have no effect.

    ## Example
    ```yaml
    ---
    name: my-skill
    metadata: "not-a-mapping"
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    metadata:
      owner: platform
    ---
    ```

    ## References
    - [Claude Code skills frontmatter reference](https://code.claude.com/docs/en/skills.md#frontmatter-reference)
    """
    try:
        selected = profile or (ClaudeMetadataProfile.COMMAND if command else ClaudeMetadataProfile.SKILL)
        model = ClaudeSkillFrontmatter if selected == ClaudeMetadataProfile.SKILL else CommandFrontmatter
        model.model_validate(data)
    except ValidationError as exc:
        # Union validation can emit multiple branches for one bad field.
        by_field: dict[str, str] = {}
        for error in exc.errors():
            field = str(error["loc"][0])
            by_field.setdefault(field, str(error["msg"]))
        kind = "command" if command else "skill"
        return [
            _issue("CC001", field, f"Invalid Claude Code {kind} field '{field}': {message}")
            for field, message in by_field.items()
        ]
    return []


def _plugin_root(path: Path) -> Path | None:
    return next((parent for parent in path.parents if (parent / ".claude-plugin" / "plugin.json").is_file()), None)


def _plugin_command_prefixes(path: Path) -> tuple[str, ...] | None:
    """Identify plugin command ownership without promoting nested local files.

    None means no plugin command registration. An empty tuple preserves that
    ownership when the manifest supplies no usable authored plugin namespace.
    """
    context = plugin_command_context(path)
    if context is None:
        return None
    names = tuple(target.initial_name for target in context.targets)
    plugin_name = context.plugin_name
    if not isinstance(plugin_name, str) or not plugin_name or _refused_name(plugin_name):
        return ()
    # An initial identity refused before alias processing cannot make a valid
    # authored alias defective. Keep its own filename/map-key diagnostic.
    prefixes = (
        initial.rpartition(":")[0] + ":"
        for name in names
        if not _refused_plugin_alias(initial := f"{plugin_name}:{name}")
    )
    return tuple(dict.fromkeys(prefixes))


def _check_plugin_command_alias(data: dict[str, YamlValue], prefixes: tuple[str, ...]) -> list[ValidationIssue]:
    """Check a source alias independently of initial filename/map identities."""
    name = data.get("name")
    if not isinstance(name, str) or not name:
        return []
    # Prefix comparison also uses JavaScript code units: escaped pairs and
    # literal astral characters name the same namespace. Refusal handles unpaired units.
    name = name.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le", errors="surrogatepass")
    refused = _refused_plugin_alias(name) or (
        bool(prefixes)
        and all(_refused_plugin_alias(name if name.startswith(prefix) else prefix + name) for prefix in prefixes)
    )
    if not refused:
        return []
    return [
        _issue(
            "CC002",
            "name",
            f"Claude Code does not offer this plugin command alias because its name contains refused characters or exceeds {MAX_RUNTIME_SKILL_NAME_CHARS} UTF-16 code units including its namespace; the command retains its filename or map-key identity",
        )
    ]


def _refused_plugin_alias(name: str) -> bool:
    # Claude2.1.337 validates raw and displayed aliases with JavaScript String.length
    # (UTF-16 code units, two bytes each). See the versioned contract and source inventory:
    # docs/runtime-contracts/claude-code-plugin-command-aliases-2026-12-08.md
    encoded = name.encode("utf-16-le", errors="surrogatepass")
    try:
        # YAML escapes may arrive as two Python surrogate characters. A valid
        # pair is one astral character in JavaScript; an unpaired unit is refused.
        normalized = encoded.decode("utf-16-le")
    except UnicodeDecodeError:
        return True
    return _refused_name(normalized) or len(encoded) // 2 > MAX_RUNTIME_SKILL_NAME_CHARS


def _local_skill_folder(path: Path) -> bool:
    # Normalize lexical .. spellings without resolving a skill-folder symlink:
    # its installed location, not its external target, establishes this source.
    folder = Path(os.path.normpath(path.absolute())).parent
    return folder.parent.name == "skills" and folder.parent.parent.name == ".claude"


def claude_skill_folder_repair(path: Path) -> str | None:
    """Remove refused characters only from a known local Claude skill folder.

    The guide tells authors to rename the folder to remove refused characters.
    Preserve accepted case, hyphens, spaces and aliases; never invent a name for
    reserved namespaces, truncate length, or rename a plugin's sanitized folder.
    """
    if not _local_skill_folder(path) or _plugin_root(path) is not None:
        return None
    original = path.parent.name
    repaired = "".join(
        character
        for character in original
        if not (
            unicodedata.category(character).startswith("C")
            or character in "<>"
            or (character.isspace() and character != " ")
        )
    )
    if (
        repaired == original
        or not repaired
        or _refused_name(repaired)
        or _reserved_namespace(repaired)
        or repaired.casefold() == "synced"
    ):
        return None
    return repaired


def _refused_name(name: str) -> bool:
    # skills.md Characters a skill name can't hold: Unicode control/format,
    # private-use/unassigned characters, directionality, nonplain whitespace,
    # repeated/edge spaces, and angle brackets. One plain interior space is OK.
    return (
        len(name) > MAX_RUNTIME_SKILL_NAME_CHARS
        or "<" in name
        or ">" in name
        or name.startswith(" ")
        or name.endswith(" ")
        or "  " in name
        or any(unicodedata.category(char).startswith("C") or (char.isspace() and char != " ") for char in name)
    )


def _reserved_namespace(name: str) -> bool:
    normalized = unicodedata.normalize("NFKC", name).casefold()
    return normalized == "anthropic-skills" or normalized.startswith("anthropic-skills:")


def _command_name_parts(path: Path, plugin: Path | None) -> tuple[tuple[str, ...], ...]:
    """Find filename-derived names outside command-map registrations."""
    if (context := plugin_command_context(path)) is not None:
        return tuple((target.initial_name,) for target in context.targets)
    if plugin is not None:
        manifest = load_plugin_json(plugin)
        declared = manifest.get("commands") if manifest is not None else None
        references = component_references_from_raw(declared, "commands")
        if references is not None:
            parts: list[tuple[str, ...]] = []
            for reference in references:
                target = reference.resolve_target(plugin)
                if target == path:
                    parts.append((path.stem,))
                elif target is not None and target.is_dir() and path.is_relative_to(target):
                    parts.append(path.relative_to(target).with_suffix("").parts)
            return tuple(parts)
    commands = next(
        (parent for parent in path.parents if parent.name == "commands" and parent.parent.name == ".claude"), None
    )
    if commands is None and plugin is not None and path.is_relative_to(plugin / "commands"):
        commands = plugin / "commands"
    if commands is None:
        # A bare COMMAND input establishes its basename, but no installed
        # namespace root. An arbitrary ancestor named commands may belong to
        # a containing repository, so do not derive folder or full-name limits.
        return ((path.stem,),)
    return (path.relative_to(commands).with_suffix("").parts,)


def check_claude_mapped_command_names(path: Path) -> list[ValidationIssue] | None:
    """Check registrations independently of a source's other capability roles.

    None means no command map governs this path; an empty list means a map
    exists but has no refused name for this source. No filename rule applies
    to an unmapped file merely because a command map exists in its plugin.
    """
    path = Path(os.path.normpath(path.absolute()))
    plugin = _plugin_root(path)
    if plugin is None:
        return None
    manifest = load_plugin_json(plugin)
    named = command_source_references_from_raw(manifest.get("commands") if manifest is not None else None)
    if named is None:
        return None
    return [
        issue
        for name, reference in named
        if reference.resolve_target(plugin) == path
        for issue in check_claude_command_map_name(name, plugin / ".claude-plugin" / "plugin.json")
    ]


def check_claude_shared_directory_command_names(path: Path) -> list[ValidationIssue]:
    """Keep raw command identities independent of an explicit skill metadata role."""
    context = plugin_command_context(path)
    if context is None or not registered_plugin_skill(Path(os.path.normpath(path.absolute())), context.plugin):
        return []
    return [
        issue.model_copy(update={"source_location": SourceLocation(path=path)})
        for target in context.targets
        if target.role == "directory-skill"
        for issue in _command_name_issues((target.initial_name,), local=False)
    ]


def check_claude_command_name(path: Path) -> list[ValidationIssue]:
    """Check initial command filenames/map names independently of any aliases.

    skills.md names command files from their relative path, with colons between
    subdirectories. Plugin manifest source maps replace that name with the map
    key. Unlike plugin skill folders, refused command names are not sanitized.
    The synced folder reservation applies to skills, not command files.
    Bare command inputs have no established namespace root; only their
    basename is checked, without inferring folder or combined-length defects.
    """
    path = Path(os.path.normpath(path.absolute()))
    mapped = check_claude_mapped_command_names(path)
    if mapped is not None:
        return mapped
    plugin = _plugin_root(path)
    local = plugin is None and any(
        parent.name == "commands" and parent.parent.name == ".claude" for parent in path.parents
    )
    issues: list[ValidationIssue] = []
    for parts in _command_name_parts(path, plugin):
        issues.extend(_command_name_issues(parts, local=local))
    return issues


def check_claude_command_invocation_name(name: str) -> list[ValidationIssue]:
    """Check a plugin command-map key without inventing a filesystem path."""
    return _command_name_issues((name,), local=False)


def check_claude_command_map_name(name: str, manifest: Path) -> list[ValidationIssue]:
    """Locate a map-key defect at its authored JSON source from any entrypoint."""
    manifest = Path(os.path.normpath(manifest.absolute()))
    return [
        issue.model_copy(update={"field": f"commands.{name}", "source_location": SourceLocation(path=manifest)})
        for issue in check_claude_command_invocation_name(name)
    ]


def _command_name_issues(parts: tuple[str, ...], *, local: bool) -> list[ValidationIssue]:
    name = ":".join(parts)
    if local and any(_reserved_namespace(part) for part in parts):
        message = (
            "Claude Code does not load this command: its file or subfolder uses the reserved anthropic-skills namespace"
        )
        suggestion = "Rename the command file or subfolder outside the anthropic-skills namespace"
    elif _refused_name(name) or any(_refused_name(part) for part in parts):
        message = (
            f"Claude Code does not load command '{name}': its name contains "
            f"refused characters or exceeds {MAX_RUNTIME_SKILL_NAME_CHARS} characters"
        )
        suggestion = "Rename the command file or map key to remove refused characters or shorten its name"
    else:
        return []
    return [_issue("CC002", "(file)", message, severity="error", suggestion=suggestion)]


@skilllint_rule(
    "CC002",
    severity="error",
    fixable=True,
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _SKILLS_URL + "#characters-a-skill-name-cant-hold"},
)
def check_cc002(data: dict[str, YamlValue], path: Path) -> list[ValidationIssue]:
    """## CC002 — Claude Code refuses a command name or sanitizes a skill name

    ## What it does
    Checks Claude Code skill and command names (frontmatter `name`, local
    skill folder names, command filenames, and plugin command-map keys) for
    refused characters, reserved namespaces (`synced`, `anthropic-skills`), or
    names exceeding 256 UTF-16 code units.

    ## Why is this bad?
    Claude Code refuses command names with invalid characters or reserved
    namespaces, preventing the command from loading. Refused skill frontmatter
    names are ignored or sanitized to a fallback name, causing invocation
    mismatches.

    ## Example
    ```yaml
    ---
    name: "bad<name>"
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: good-name
    ---
    ```

    ## Fix
    `skilllint check --fix` can repair local skill folder names, but command
    filenames require a manual rename.

    ## References
    - [Claude Code skills: characters a skill name can't hold](https://code.claude.com/docs/en/skills.md#characters-a-skill-name-cant-hold)
    """
    issues: list[ValidationIssue] = []
    plugin = _plugin_root(path)
    local_folder = _local_skill_folder(path)
    folder = path.parent.name
    if local_folder and plugin is None:
        if folder.casefold() == "synced" or _reserved_namespace(folder):
            issues.append(
                _issue(
                    "CC002",
                    "directory",
                    f"Claude Code does not load local skill folder '{folder}': the name is reserved",
                    severity="error",
                    suggestion="Choose a folder name outside the reserved synced and anthropic-skills namespaces",
                )
            )
        elif _refused_name(folder):
            issues.append(
                _issue(
                    "CC002",
                    "directory",
                    "Claude Code does not load this local skill: its folder name contains refused characters",
                    severity="error",
                    suggestion="Rename the folder to remove refused characters; --fix can remove them from a local .claude/skills folder",
                )
            )
    elif plugin is not None and _refused_name(folder):
        issues.append(
            _issue(
                "CC002",
                "directory",
                "Claude Code replaces refused characters in this plugin skill folder's command name with hyphens",
            )
        )
    name = data.get("name")
    if isinstance(name, str):
        if plugin is None and _reserved_namespace(name):
            issues.append(
                _issue(
                    "CC002",
                    "name",
                    "Claude Code does not load this skill: its name uses the reserved anthropic-skills namespace",
                    severity="error",
                    suggestion="Choose a name outside the reserved anthropic-skills namespace",
                )
            )
        elif _refused_name(name):
            issues.append(
                _issue(
                    "CC002",
                    "name",
                    f"Claude Code ignores this frontmatter name because it contains refused characters or exceeds {MAX_RUNTIME_SKILL_NAME_CHARS} characters; the skill uses its fallback name",
                )
            )
    return issues


@skilllint_rule(
    "CC003",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _SKILLS_URL + "#run-skills-in-a-subagent"},
)
def check_cc003(data: dict[str, YamlValue]) -> list[ValidationIssue]:
    """## CC003 — Skill execution field has no forked context

    ## What it does
    Checks whether `agent` or `background` is set in skill frontmatter without
    `context: fork`.

    ## Why is this bad?
    Claude Code only applies `agent` and `background` when `context: fork` is
    set. Without `context: fork`, those fields are silently ignored and the
    skill runs inline in the main conversation.

    ## Example
    ```yaml
    ---
    name: my-skill
    agent: Explore
    background: true
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    context: fork
    agent: Explore
    background: true
    ---
    ```

    ## References
    - [Claude Code skills: run skills in a subagent](https://code.claude.com/docs/en/skills.md#run-skills-in-a-subagent)
    """
    if data.get("context") == "fork":
        return []
    return [
        _issue("CC003", field, f"Claude Code applies '{field}' only with context: fork")
        for field in ("agent", "background")
        if field in data
    ]


@skilllint_rule(
    "CC004",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _SKILLS_URL + "#frontmatter-reference"},
)
def check_cc004(
    data: dict[str, YamlValue],
    *,
    command: bool = False,
    plugin_command: bool = False,
    profile: ClaudeMetadataProfile | None = None,
) -> list[ValidationIssue]:
    """## CC004 — Ignored Claude Code frontmatter or possible spelling mistake

    ## What it does
    Reports top-level frontmatter keys that Claude Code ignores for the
    file's profile (skill, local command, or plugin command) and suggests a
    supported field name when a close spelling match exists.

    ## Why is this bad?
    Misspelled or unsupported frontmatter keys (such as `tools:` instead of
    `allowed-tools:`) are silently ignored by Claude Code, so intended tool
    restrictions or invocation settings never take effect.

    ## Example
    ```yaml
    ---
    name: my-skill
    tools: Read, Grep
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    allowed-tools: Read, Grep
    ---
    ```

    ## References
    - [Claude Code skills frontmatter reference](https://code.claude.com/docs/en/skills.md#frontmatter-reference)
    """
    issues: list[ValidationIssue] = []
    aliases = {"tools": "allowed-tools", "disallowedTools": "disallowed-tools", "when-to-use": "when_to_use"}
    selected = profile or (ClaudeMetadataProfile.COMMAND if command else ClaudeMetadataProfile.SKILL)
    supported = CLAUDE_SKILL_FIELDS if selected == ClaudeMetadataProfile.SKILL else CLAUDE_COMMAND_FIELDS
    if selected == ClaudeMetadataProfile.COMMAND_DIRECTORY_SKILL:
        # The command-directory loader has skill metadata but a separate
        # rendering mode. Paths activation is not established by this review;
        # recognize the authored key without inventing a shape/ignored effect.
        supported |= {"name", "paths"}
    elif command and plugin_command:
        supported |= {"name"}
    for field in data.keys() - supported:
        if not isinstance(field, str):
            # CC001 reports Pydantic invalid_key diagnostics. Never treat a
            # malformed YAML mapping key as an authored field spelling.
            continue
        if command and field in {"name", "paths"}:
            effect = (
                "the filename supplies its command name"
                if field == "name"
                else "path activation requires a skill directory"
            )
            issues.append(_issue("CC004", field, f"Claude Code ignores '{field}' in command files; {effect}"))
            continue
        normalized = field.replace("_", "-")
        candidate = aliases.get(field)
        if candidate is None and normalized in supported:
            candidate = normalized
        if candidate is None:
            # Use difflib's documented default similarity cutoff; return one
            # suggested spelling so the diagnostic has a concrete correction.
            matches = difflib.get_close_matches(field, sorted(supported), n=1)
            candidate = matches[0] if matches else None
        if candidate:
            issues.append(
                _issue(
                    "CC004",
                    field,
                    f"Claude Code ignores unrecognized field '{field}'; did you mean '{candidate}'?",
                    suggestion=f"Use the exact field name '{candidate}' if that was intended",
                )
            )
    return issues


@skilllint_rule(
    "CC005",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _SKILLS_URL + "#skill-descriptions-are-cut-short"},
)
def check_cc005(data: dict[str, YamlValue], body: str) -> list[ValidationIssue]:
    r"""## CC005 — Skill text exceeds Claude Code's default listing cap

    ## What it does
    Checks whether the combined length of `description` (or the fallback first
    body line) and `when_to_use` exceeds Claude Code's default 1536-character
    listing cap.

    ## Why is this bad?
    Claude Code truncates skill descriptions past 1536 characters in the
    available-skills listing, hiding routing cues or negative exclusions near
    the end of the text.

    ## Example
    Generate a `SKILL.md` whose `description` exceeds 1536 characters:

    ```python
    long_desc = "Use this skill for automated checks. " * 45  # 1,665 chars (> 1,536)
    skill_md = "\\n".join(["---", "name: my-skill", f"description: {long_desc!r}", "---"])
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: "Concise summary of what the skill does and when to use it."
    ---
    ```

    ## References
    - [Claude Code skills: skill descriptions are cut short](https://code.claude.com/docs/en/skills.md#skill-descriptions-are-cut-short)
    """
    description = data.get("description")
    if description is None:
        description = next((line.strip() for line in body.splitlines() if line.strip()), "")
    when = data.get("when_to_use", "")
    if not isinstance(description, str) or not isinstance(when, str):
        return []
    size = len(description) + len(when)
    if size <= DEFAULT_LISTING_DESCRIPTION_CHARS:
        return []
    return [
        _issue(
            "CC005",
            "description",
            f"Combined description and when_to_use text is {size} characters; Claude Code's default listing cap is {DEFAULT_LISTING_DESCRIPTION_CHARS}, so the listing may truncate it (skillListingMaxDescChars can override the default)",
        )
    ]


class _Expansion(NamedTuple):
    count: int
    size: int
    expanded: bool


def _concat(left: _Expansion, right: _Expansion) -> _Expansion:
    return _Expansion(
        min(left.count * right.count, PATH_EXPANSION_COUNT + 1),
        min(left.size * right.count + right.size * left.count, PATH_EXPANSION_BYTES + 1),
        left.expanded or right.expanded,
    )


def _brace_expansion(pattern: str) -> _Expansion:
    """Count brace alternatives and UTF-8 bytes without materializing them.

    A stack keeps deeply nested authored braces from using Python recursion.
    Non-group commas and braces without alternatives remain literal.
    """
    empty = _Expansion(1, 0, False)
    current = empty
    stack: list[tuple[_Expansion, list[_Expansion]]] = []
    escaped = False
    for char in pattern:
        if escaped:
            current = _concat(current, _Expansion(1, len(char.encode("utf-8")), False))
            escaped = False
        elif char == "\\":
            current = _concat(current, _Expansion(1, 1, False))
            escaped = True
        elif char == "{":
            stack.append((current, []))
            current = empty
        elif char == "," and stack:
            stack[-1][1].append(current)
            current = empty
        elif char == "}" and stack:
            prefix, alternatives = stack.pop()
            if alternatives:
                alternatives.append(current)
                group = _Expansion(
                    min(sum(item.count for item in alternatives), PATH_EXPANSION_COUNT + 1),
                    min(sum(item.size for item in alternatives), PATH_EXPANSION_BYTES + 1),
                    True,
                )
            else:
                group = _concat(_Expansion(1, 2, False), current)
            current = _concat(prefix, group)
        else:
            current = _concat(current, _Expansion(1, len(char.encode("utf-8")), False))
    while stack:
        prefix, alternatives = stack.pop()
        # An unmatched brace is literal; its alternatives do not expand.
        literal_size = sum(item.size for item in alternatives) + len(alternatives) + current.size + 1
        current = _concat(prefix, _Expansion(1, literal_size, False))
    return current


def _path_patterns(value: YamlValue) -> list[str]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    if not isinstance(value, str):
        return []
    result: list[str] = []
    current: list[str] = []
    depth = 0
    escaped = False
    for char in value:
        if char == "," and not depth and not escaped:
            result.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth = max(0, depth - 1)
    result.append("".join(current).strip())
    return result


def _unclosed_bracket(pattern: str) -> bool:
    # memory.md explicitly identifies an unreadable '[' expression as a
    # pattern that matches nothing. Only diagnose the demonstrable unmatched
    # opener, leaving richer glob semantics to the harness implementation.
    opened = False
    escaped = False
    for char in pattern:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "[":
            opened = True
        elif char == "]":
            opened = False
    return opened


@skilllint_rule(
    "CC006",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _PATHS_URL},
)
def check_cc006(data: dict[str, YamlValue]) -> list[ValidationIssue]:
    """## CC006 — Skill path pattern cannot expand or match as intended

    ## What it does
    Checks `paths` glob patterns for unclosed `[` bracket expressions and
    brace expansions that exceed Claude Code's shared 1000-pattern or 4 MiB
    expansion budgets.

    ## Why is this bad?
    An unclosed bracket expression matches no files, and a brace expansion
    that exceeds the shared budget is used unexpanded as literal braces,
    preventing path-specific skill activation.

    ## Example
    ```yaml
    ---
    name: my-skill
    paths:
      - "src/[broken/*.ts"
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    paths:
      - "src/**/*.ts"
    ---
    ```

    ## References
    - [Claude Code memory: path-specific rules](https://code.claude.com/docs/en/memory.md#path-specific-rules)
    """
    issues: list[ValidationIssue] = []
    count = size = 0
    for raw_pattern in _path_patterns(data.get("paths")):
        # YAML escape sequences may produce surrogate code units. Combine a
        # valid pair, but diagnose an unpaired surrogate before UTF-8 sizing.
        try:
            pattern = raw_pattern.encode("utf-16", errors="surrogatepass").decode("utf-16")
        except UnicodeDecodeError:
            issues.append(
                _issue(
                    "CC001",
                    "paths",
                    "Path pattern contains an unpaired Unicode surrogate and is not valid Unicode text",
                )
            )
            continue
        if _unclosed_bracket(pattern):
            issues.append(
                _issue(
                    "CC006",
                    "paths",
                    f"Path pattern '{pattern}' has an unclosed bracket expression and matches no files",
                )
            )
        expansion = _brace_expansion(pattern)
        if not expansion.expanded:
            continue
        if count + expansion.count > PATH_EXPANSION_COUNT or size + expansion.size > PATH_EXPANSION_BYTES:
            issues.append(
                _issue(
                    "CC006",
                    "paths",
                    f"Path pattern '{pattern}' exceeds Claude Code's shared brace-expansion budget ({PATH_EXPANSION_COUNT} patterns / 4 MiB); it is used unexpanded and its literal braces match no files",
                )
            )
        else:
            count += expansion.count
            size += expansion.size
    return issues


@skilllint_rule(
    "CC007",
    severity="warning",
    category="frontmatter",
    platforms=["claude-code"],
    authority={"origin": "code.claude.com", "reference": _SKILLS_URL + "#frontmatter-reference"},
)
def check_cc007(data: dict[str, YamlValue]) -> list[ValidationIssue]:
    """## CC007 — Metadata reuses a Claude Code frontmatter field name

    ## What it does
    Checks whether keys inside the `metadata` mapping reuse top-level Claude
    Code frontmatter field names such as `paths` or `allowed-tools`.

    ## Why is this bad?
    Claude Code treats `metadata` as opaque custom data rather than
    configuration, so nesting a frontmatter setting inside `metadata` has no
    runtime effect.

    ## Example
    ```yaml
    ---
    name: my-skill
    metadata:
      paths: "src/**/*.ts"
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    paths: "src/**/*.ts"
    ---
    ```

    ## References
    - [Claude Code skills frontmatter reference](https://code.claude.com/docs/en/skills.md#frontmatter-reference)
    """
    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        return []
    return [
        _issue(
            "CC007",
            f"metadata.{field}",
            f"metadata.{field} is custom data; Claude Code does not apply it as the top-level '{field}' setting",
        )
        for field in sorted(metadata.keys() & CLAUDE_SKILL_FIELDS)
    ]


def check_claude_skill(
    data: dict[str, YamlValue], path: Path, body: str, *, command: bool = False
) -> list[ValidationIssue]:
    """Collect shared Claude metadata checks, plus file-kind loading rules."""
    from skilllint.rules.as_series import _check_as009  # noqa: PLC0415

    directory_skill = plugin_command_directory_skill(path)
    profile = (
        ClaudeMetadataProfile.COMMAND_DIRECTORY_SKILL
        if directory_skill is not None
        else ClaudeMetadataProfile.COMMAND
        if command
        else ClaudeMetadataProfile.SKILL
    )
    plugin_prefixes = _plugin_command_prefixes(path) if profile != ClaudeMetadataProfile.SKILL else None
    issues = [
        *check_cc001(data, command=command, profile=profile),
        *check_cc003(data),
        *check_cc004(data, command=command, plugin_command=plugin_prefixes is not None, profile=profile),
        *check_cc005(data, body),
        *check_cc007(data),
    ]
    if profile != ClaudeMetadataProfile.SKILL:
        issues.extend(check_claude_command_name(path))
        if plugin_prefixes is not None:
            issues.extend(_check_plugin_command_alias(data, plugin_prefixes))
        return issues
    issues.extend(check_cc002(data, path))
    issues.extend(check_cc006(data))
    discovery = _check_as009(path)
    if discovery is not None:
        issues.append(_issue("AS009", "AS009", str(discovery["message"])))
    return issues
