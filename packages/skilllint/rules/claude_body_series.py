"""Deterministic Claude skill preprocessing and permission-rule checks.

These checks never execute commands or infer a session's effective permissions.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from skilllint.models import ValidationIssue
from skilllint.rule_registry import skilllint_rule
from skilllint.source_location import SourceLocation

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# skills.md#inject-dynamic-context: inline !`...` starts a line or follows
# whitespace; multiline commands use a fenced block opened with ```!.
_INLINE_COMMAND = re.compile(r"(?<!\S)!`([^`\n]+)`")
_FENCED_COMMAND = re.compile(r"^[ \t]*(`{3,})![ \t]*\n(.*?)^[ \t]*\1[ \t]*(?:\n|$)", re.MULTILINE | re.DOTALL)
# permissions.md#tool-name-wildcards: allow globs require a literal MCP server.
_GLOB_CHARACTERS = frozenset("*?[")
# permissions.md#read-and-edit and tools-reference.md#configure-tools-with-permission-rules-and-hooks.
_PATH_SPECIFIER_NOOPS = frozenset({"Write", "NotebookEdit", "MultiEdit", "Glob", "Grep"})


@dataclass(frozen=True)
class InjectedCommand:
    """An original-file command span, never interpreted or executed."""

    text: str
    start: int


def injected_commands(content: str, body_start: int = 0) -> Iterator[InjectedCommand]:
    """Yield both documented injection forms with original source offsets."""
    body = content[body_start:]
    fenced = list(_FENCED_COMMAND.finditer(body))
    commands = [InjectedCommand(match.group(2), body_start + match.start(2)) for match in fenced]
    commands.extend(
        InjectedCommand(match.group(1), body_start + match.start(1))
        for match in _INLINE_COMMAND.finditer(body)
        if not any(block.start() <= match.start() < block.end() for block in fenced)
    )
    yield from sorted(commands, key=lambda command: command.start)


@skilllint_rule(
    "CB001",
    severity="error",
    category="skill",
    platforms=["claude-code"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/errors.md#no-shell-command-in-a-skill-or-command-was-run",
    },
)
def check_cb001(content: str, path: Path, *, body_start: int = 0, shell: str | None = None) -> list[ValidationIssue]:
    r"""## CB001 — Forbidden literal character in an injected command

    ## What it does
    Checks inline (`` !`<command>` ``) and fenced (` ```! `) injected shell commands
    for raw control characters other than tab or newline, and for PowerShell-only
    refused characters (`U+FEFF`, `U+180E`) when `shell="powershell"`.

    ## Why is this bad?
    Claude Code refuses to run injected commands that contain forbidden control
    characters, causing skill preprocessing to fail before the prompt reaches
    the model.

    ## Example
    Generate an inline injected command containing a literal ASCII BEL (`\x07`):

    ```python
    skill_md = '---\nname: my-skill\ndescription: Use for status checks.\n---\n\n!`echo "hello\x07"`\n'
    ```

    Use instead:

    ```markdown
    !`echo "hello"`
    ```

    ## References
    - [Claude Code errors: no shell command in a skill or command was run](https://code.claude.com/docs/en/errors.md#no-shell-command-in-a-skill-or-command-was-run)
    """
    issues: list[ValidationIssue] = []
    for command in injected_commands(content, body_start):
        for index, character in enumerate(command.text):
            control = unicodedata.category(character) == "Cc" and character not in "\t\n"
            powershell_only = shell == "powershell" and character in "\ufeff\u180e"
            if not control and not powershell_only:
                continue
            offset = command.start + index
            issues.append(
                ValidationIssue(
                    field="shell-command",
                    severity="error" if control else "warning",
                    message=f"Injected command contains U+{ord(character):04X}, refused by "
                    + ("both shell tools" if control else "the PowerShell tool when selected"),
                    code="CB001",
                    platform="claude-code",
                    line=content.count("\n", 0, offset) + 1,
                    source_location=SourceLocation.from_offsets(path, content, offset, offset + 1),
                    docs_url="https://code.claude.com/docs/en/errors.md#no-shell-command-in-a-skill-or-command-was-run",
                    suggestion="Remove the literal character from the injected command.",
                )
            )
    return issues


def _permission_rules(value: str) -> Iterator[tuple[str, bool]]:
    """Split separators outside specifiers, preserving quoted/nested shell text."""
    start = 0
    depth = 0
    quote = ""
    escaped = False
    for index, character in enumerate(value):
        if escaped:
            escaped = False
            continue
        if character == "\\" and depth:
            escaped = True
            continue
        if quote:
            if character == quote:
                quote = ""
            continue
        if depth and character in "\"'":
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            depth = max(depth, 0)
        elif depth == 0 and (character.isspace() or character == ","):
            if start < index:
                yield value[start:index], False
            start = index + 1
    if start < len(value):
        rule = value[start:]
        # A specifier is a text pattern, not a shell program: unmatched
        # shell quotes or literal parentheses inside it are not invalid.
        yield rule, "(" in rule and ")" not in rule


def _permission_problem(rule: str, *, allow: bool, malformed: bool) -> str | None:
    tool, opening, tail = rule.partition("(")
    if malformed or not tool or ")" in tool:
        return "Permission rules must use Tool or Tool(specifier) syntax"
    if opening and not tail.endswith(")"):
        # A quote in a literal pattern can make boundaries ambiguous. Do not
        # infer a malformed shell command from an opaque permission pattern.
        return None
    specifier = tail[:-1] if opening else None
    if allow and any(character in tool for character in _GLOB_CHARACTERS):
        prefix, separator, _suffix = tool.rpartition("__")
        if not (
            tool.startswith("mcp__")
            and separator
            and prefix != "mcp"
            and not any(c in prefix for c in _GLOB_CHARACTERS)
        ):
            return "Allow tool-name globs require a literal mcp__<server>__ prefix; this grant is ignored"
    if specifier is None or not allow:
        # skills.md defines disallowed-tools as temporary tool removal. The
        # linked permission-grammar contract explicitly names allowed-tools;
        # do not assume every allow-rule no-op also describes pool removal.
        return None
    return _specifier_problem(tool, specifier)


def _specifier_problem(tool: str, specifier: str) -> str | None:
    """Identify documented no-effect forms for tools whose format is known."""
    if tool == "WebSearch":
        return "WebSearch accepts only its bare name; a specifier does not grant or deny a search"
    if tool in _PATH_SPECIFIER_NOOPS and specifier != "*":
        replacement = "Read" if tool in {"Glob", "Grep"} else "Edit"
        return f"{tool}(path) does not match file access; use {replacement}(path) instead"
    if tool.startswith("mcp__"):
        return "An MCP allow rule with a parenthesized specifier matches no call"
    return None


@skilllint_rule(
    "CB002",
    severity="warning",
    category="skill",
    platforms=["claude-code"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/permissions.md#permission-rule-syntax",
    },
)
def check_cb002(allowed_tools: tuple[str, ...], disallowed_tools: tuple[str, ...]) -> list[ValidationIssue]:
    """## CB002 — Malformed or ineffective skill permission rule

    ## What it does
    Checks `allowed-tools` and `disallowed-tools` entries for malformed
    `Tool(specifier)` syntax and known no-effect `allowed-tools` forms (such as
    `WebSearch(...)`, path specifiers on `Write`/`Glob`/`Grep`, unsupported
    allow globs, or MCP allow specifiers).

    ## Why is this bad?
    Malformed or no-effect permission rules are silently ignored or fail to
    grant the intended tool access, leaving the skill either blocked at runtime
    or broader than intended.

    ## Example
    ```yaml
    ---
    name: my-skill
    allowed-tools: Write(src/*)
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    allowed-tools: Edit(src/*)
    ---
    ```

    ## References
    - [Claude Code permissions: permission rule syntax](https://code.claude.com/docs/en/permissions.md#permission-rule-syntax)
    """
    issues: list[ValidationIssue] = []
    for field, values, allow in (("allowed-tools", allowed_tools, True), ("disallowed-tools", disallowed_tools, False)):
        for value in values:
            for rule, malformed in _permission_rules(value):
                problem = _permission_problem(rule, allow=allow, malformed=malformed)
                if problem:
                    issues.append(
                        ValidationIssue(
                            field=field,
                            severity="warning",
                            message=f"{rule!r}: {problem}",
                            code="CB002",
                            platform="claude-code",
                            docs_url="https://code.claude.com/docs/en/permissions.md#permission-rule-syntax",
                        )
                    )
    return issues
