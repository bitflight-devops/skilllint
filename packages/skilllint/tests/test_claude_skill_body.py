"""Claude preprocessing contracts through rule functions and public scans."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.boundary.claude_skill_body_ingest import ingest_claude_body_metadata
from skilllint.plugin_validator import app
from skilllint.rules.claude_body_series import check_cb001, check_cb002

if TYPE_CHECKING:
    from typer.testing import CliRunner


def test_original_injection_forms_preserve_forbidden_character_locations(tmp_path: Path) -> None:
    content = "Prose.\n!`echo bad\x01value`\n\n```!\necho bad\x7fvalue\n```\nKEY=!`echo literal\x01value`\n"
    issues = check_cb001(content, tmp_path / "SKILL.md")
    assert [(issue.code, issue.line) for issue in issues] == [("CB001", 2), ("CB001", 5)]
    assert all(issue.platform == "claude-code" for issue in issues)
    assert all(issue.source_location is not None for issue in issues)


def test_multiline_commands_allow_newlines_and_tabs_without_execution(tmp_path: Path) -> None:
    assert not check_cb001("```!\nprintf '\\t'\n\techo healthy\n```\n", tmp_path / "SKILL.md")


def test_powershell_invisible_character_has_conditional_severity(tmp_path: Path) -> None:
    content = "!`echo bad\ufeffvalue`\n"
    assert not check_cb001(content, tmp_path / "SKILL.md", shell="bash")
    issues = check_cb001(content, tmp_path / "SKILL.md", shell="powershell")
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert "when selected" in issues[0].message


@pytest.mark.parametrize(
    "rule",
    [
        "*",
        "B*",
        "mcp__*",
        "mcp__bad*__tool",
        "WebSearch(example.com)",
        "Write(src/**)",
        "mcp__db__read(x)",
        "Bash(echo hi",
    ],
)
def test_ineffective_or_malformed_grants_are_diagnosed(rule: str) -> None:
    issues = check_cb002((rule,), ())
    assert len(issues) == 1
    assert issues[0].code == "CB002"
    assert issues[0].severity == "warning"


def test_valid_permission_rules_preserve_parentheses_quotes_and_dynamic_names() -> None:
    assert not check_cb002(
        (
            "Bash(echo 'one,two (x)') Read, mcp__reports__v2__*",
            "CustomTool(arg)",
            "mcp__server",
            "WebSearch",
            "Bash(echo '*) Read",
            "Bash(echo (wild*)",
        ),
        ("* mcp__* B*", "TaskOutput", "Read(secrets/**)"),
    )


def test_disallowed_tool_entries_do_not_assume_allow_rule_semantics() -> None:
    assert not check_cb002((), ("WebSearch(example.com), Write(src/**), mcp__db__read(x)",))


def test_metadata_boundary_skips_malformed_or_unrecognized_frontmatter() -> None:
    content = "---\nallowed-tools: [\n---\n\n!`echo bad\x01`\n"
    metadata = ingest_claude_body_metadata(content)
    assert not metadata.allowed_tools
    assert metadata.body_start > 0
    assert content[metadata.body_start :] == "\n!`echo bad\x01`\n"
    assert ingest_claude_body_metadata("\n---\nallowed-tools: '*'\n---\n").body_start == 0
    metadata = ingest_claude_body_metadata("---\nallowed-tools: {Bash: true}\n---\n\nBody.\n")
    assert not metadata.allowed_tools


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_metadata_boundary_preserves_original_body_offset(newline: str, tmp_path: Path) -> None:
    header = newline.join(["---", 'allowed-tools: "Read"', "shell: powershell", "---", ""])
    body = newline + "!`echo bad\x01`" + newline
    content = header + body
    metadata = ingest_claude_body_metadata(content)
    assert metadata.allowed_tools == ("Read",)
    assert metadata.shell == "powershell"
    assert content[metadata.body_start :] == body
    issues = check_cb001(content, tmp_path / "SKILL.md", body_start=metadata.body_start, shell=metadata.shell)
    assert len(issues) == 1
    assert issues[0].line == 6
    assert issues[0].source_location is not None
    assert issues[0].source_location.start.line == 6


def _issues(value: object) -> list[dict]:
    if isinstance(value, dict):
        return ([value] if "code" in value else []) + [issue for child in value.values() for issue in _issues(child)]
    if isinstance(value, list):
        return [issue for child in value for issue in _issues(child)]
    return []


@pytest.mark.parametrize("platform", [None, "claude-code", "codex"])
def test_public_skill_injection_reports_claude_scope_without_running_commands(
    cli_runner: CliRunner, tmp_path: Path, platform: str | None
) -> None:
    skill = tmp_path / "skills" / "body-contract" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    sentinel = tmp_path / "never-execute"
    skill.write_text(
        "---\nname: body-contract\ndescription: Inspect command behavior. Use when testing preprocessing.\n---\n\n"
        + f"!`touch {sentinel}; echo bad\x01value`\n"
    )
    args = ["check", "--json", "--verbose", "--no-color"]
    if platform:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, [*args, str(skill)])
    assert not sentinel.exists()
    issues = [issue for issue in _issues(json.loads(result.stdout)) if issue.get("code") == "CB001"]
    if platform == "codex":
        assert not issues
    else:
        assert result.exit_code == 1, result.stdout
        assert len(issues) == 1
        assert issues[0]["platform"] == "claude-code"


@pytest.mark.parametrize(
    ("allowed_tools", "expected"), [("WebSearch(domain:example.com)", 1), ("Bash(echo *) Read", 0)]
)
def test_public_permission_rule_pass_fail_fixtures(
    cli_runner: CliRunner, tmp_path: Path, allowed_tools: str, expected: int
) -> None:
    skill = tmp_path / "skills" / "permission-contract" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: permission-contract\ndescription: Inspect permission rules. Use when checking a grant.\n"
        + f"allowed-tools: {allowed_tools}\n---\n\nInspect the current rules.\n"
    )
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--json", "--no-color", str(skill)])
    assert result.exit_code == 0, result.stdout
    issues = [issue for issue in _issues(json.loads(result.stdout)) if issue.get("code") == "CB002"]
    assert len(issues) == expected


@pytest.mark.parametrize("ending", ["", "\n"])
@pytest.mark.parametrize(("allowed_tools", "expected"), [("*", 1), ("Read", 0)])
def test_public_permission_rules_are_checked_when_frontmatter_ends_at_eof(
    cli_runner: CliRunner, tmp_path: Path, ending: str, allowed_tools: str, expected: int
) -> None:
    skill = tmp_path / "permission-contract" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text(
        "---\nname: permission-contract\ndescription: Use when checking permission grants.\n"
        f'allowed-tools: "{allowed_tools}"\n---' + ending
    )
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(skill)])
    assert result.exit_code == 0, result.stdout
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert [finding["code"] for finding in findings] == ["CB002"] * expected
    assert all(finding["platform"] == "claude-code" for finding in findings)


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
@pytest.mark.parametrize("frontmatter", [False, True])
def test_public_command_injection_reports_claude_scope_without_execution(
    cli_runner: CliRunner, tmp_path: Path, platform: str | None, frontmatter: bool
) -> None:
    command = tmp_path / ".claude" / "commands" / "body-contract.md"
    command.parent.mkdir(parents=True)
    sentinel = tmp_path / "never-execute"
    header = "---\ndescription: Use when checking injected commands.\n---\n\n" if frontmatter else ""
    command.write_text(header + f"!`touch {sentinel}; echo bad\x01value`\n")
    args = ["check", "--output-format", "json-lines"]
    if platform:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, [*args, str(command)])
    assert not sentinel.exists()
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    if platform in {"codex", "cursor"}:
        assert result.exit_code == 0, result.stdout
        assert findings == []
    else:
        issues = [finding for finding in findings if finding["code"] == "CB001"]
        assert len(issues) == 1, result.stdout
        assert result.exit_code == 1, result.stdout
        assert issues[0]["platform"] == "claude-code"
        assert issues[0]["source_location"]["start"]["line"] == (5 if frontmatter else 1)


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize(("allowed_tools", "expected"), [("WebSearch(domain:example.com)", 1), ("Read", 0)])
def test_public_command_permission_rules_keep_warning_severity(
    cli_runner: CliRunner, tmp_path: Path, platform: str | None, allowed_tools: str, expected: int
) -> None:
    command = tmp_path / ".claude" / "commands" / "permission-contract.md"
    command.parent.mkdir(parents=True)
    command.write_text(
        "---\ndescription: Use when checking permission rules.\n"
        f"allowed-tools: {allowed_tools}\n---\n\nReview permission grants.\n"
    )
    args = ["check", "--output-format", "json-lines"]
    if platform:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, [*args, str(command)])
    assert result.exit_code == 0, result.stdout
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert [finding["code"] for finding in findings] == ["CB002"] * expected
    assert all(finding["platform"] == "claude-code" and finding["severity"] == "warning" for finding in findings)


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_command_metadata_is_not_scanned_as_an_injected_command(
    cli_runner: CliRunner, tmp_path: Path, platform: str | None
) -> None:
    command = tmp_path / ".claude" / "commands" / "metadata-contract.md"
    command.parent.mkdir(parents=True)
    # U+FEFF is allowed YAML text and refused only when the PowerShell tool
    # actually receives it in an injected command, never in metadata.
    command.write_text(
        "---\ndescription: 'Use when documenting !`echo literal\ufeffvalue`.'\nshell: powershell\n---\n\nReview text.\n"
    )
    args = ["check", "--output-format", "json-lines"]
    if platform:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, [*args, str(command)])
    assert result.exit_code == 0, result.stdout
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert not any(finding["code"] == "CB001" for finding in findings)
