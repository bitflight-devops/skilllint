"""Regression cases from the documented Claude Code skill hook contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, strategies as st
from pydantic import JsonValue

from skilllint.boundary.hooks_json_ingest import HooksJsonDefect, ingest_embedded_hooks
from skilllint.models import ValidationResult
from skilllint.plugin_validator import app
from skilllint.validators.hooks import HookValidator

if TYPE_CHECKING:
    from typer.testing import CliRunner


def _hooks(entry: dict[str, JsonValue], event: str = "PreToolUse") -> dict[str, JsonValue]:
    return {event: [{"hooks": [entry]}]}


def _codes(result: ValidationResult) -> set[str]:
    return {issue.code for issue in result.errors + result.warnings + result.info}


@given(st.one_of(st.none(), st.booleans(), st.integers(), st.text(), st.lists(st.integers())))
def test_embedded_hooks_reject_non_objects_without_coercion(value: object) -> None:
    assert isinstance(ingest_embedded_hooks(value), HooksJsonDefect)


def test_current_preskillshellcommand_event_is_valid(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        _hooks({"type": "command", "command": "echo okay"}, "PreSkillShellCommand"), tmp_path
    )
    assert result.passed
    assert not result.errors


@pytest.mark.parametrize(
    ("configuration", "code"),
    [
        ({"InvalidEvent": []}, "HK002"),
        ({"PreToolUse": "not an array"}, "HK003"),
        (_hooks({"type": "invalid"}), "HK003"),
        (_hooks({"type": "command"}), "HK003"),
    ],
)
def test_embedded_hooks_report_malformed_configuration(
    tmp_path: Path, configuration: dict[str, JsonValue], code: str
) -> None:
    result = HookValidator().validate_embedded_hooks(configuration, tmp_path)
    assert not result.passed
    assert code in _codes(result)
    assert all(issue.platform == "claude-code" for issue in result.errors)


@pytest.mark.parametrize("missing", ["server", "tool"])
def test_mcp_tool_hooks_require_both_fields(tmp_path: Path, missing: str) -> None:
    entry: dict[str, JsonValue] = {"type": "mcp_tool", "server": "demo", "tool": "check"}
    validator = HookValidator()
    assert validator.validate_embedded_hooks(_hooks(entry), tmp_path).passed

    del entry[missing]
    result = validator.validate_embedded_hooks(_hooks(entry), tmp_path)
    assert not result.passed
    assert any(issue.code == "HK003" and issue.field.endswith("." + missing) for issue in result.errors)


@pytest.mark.parametrize(
    ("entry", "field"),
    [
        ({"type": "command", "command": 12}, "command"),
        ({"type": "command", "command": "echo okay", "timeout": "wrong"}, "timeout"),
        ({"type": "command", "command": "echo okay", "timeout": True}, "timeout"),
        ({"type": "command", "command": "echo okay", "args": "--check"}, "args"),
        ({"type": "command", "command": "echo okay", "async": "true"}, "async"),
        ({"type": "command", "command": "echo okay", "shell": "fish"}, "shell"),
        ({"type": "command", "command": "echo okay", "onFailure": "deny"}, "onFailure"),
        ({"type": "http", "url": False}, "url"),
        ({"type": "http", "url": "https://example.com", "headers": {"Authorization": 12}}, "headers"),
        ({"type": "http", "url": "https://example.com", "allowedEnvVars": [12]}, "allowedEnvVars"),
        ({"type": "prompt", "prompt": []}, "prompt"),
        ({"type": "mcp_tool", "server": "example", "tool": 12}, "tool"),
    ],
)
def test_hook_field_types_are_checked(tmp_path: Path, entry: dict[str, JsonValue], field: str) -> None:
    result = HookValidator().validate_embedded_hooks(_hooks(entry), tmp_path)
    assert any(issue.code == "HK003" and issue.field.endswith("." + field) for issue in result.errors)


def test_matcher_must_be_a_string(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        {"PreToolUse": [{"matcher": 12, "hooks": [{"type": "command", "command": "echo okay"}]}]}, tmp_path
    )
    assert any(issue.code == "HK003" and issue.field.endswith(".matcher") for issue in result.errors)


@pytest.mark.parametrize(
    ("event", "hook_type"), [("Setup", "prompt"), ("SessionStart", "http"), ("Notification", "agent")]
)
def test_unsupported_event_handler_is_a_warning(tmp_path: Path, event: str, hook_type: str) -> None:
    entry: dict[str, JsonValue] = {"type": hook_type, "prompt": "Check", "url": "https://example.com"}
    result = HookValidator().validate_embedded_hooks(_hooks(entry, event), tmp_path)
    assert result.passed
    assert not result.errors
    assert any(issue.code == "HK006" and issue.field.endswith(".type") for issue in result.warnings)


def test_preskillshellcommand_prompt_explains_that_commands_are_blocked(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        _hooks({"type": "prompt", "prompt": "Check"}, "PreSkillShellCommand"), tmp_path
    )
    assert any("blocks injected commands" in issue.message for issue in result.warnings)


def test_once_is_honored_only_in_skill_frontmatter(tmp_path: Path) -> None:
    configuration = _hooks({"type": "command", "command": "echo okay", "once": True})
    skill = HookValidator().validate_embedded_hooks(configuration, tmp_path, skill=True)
    other = HookValidator().validate_embedded_hooks(configuration, tmp_path, skill=False)
    assert not skill.warnings
    assert any(issue.field.endswith(".once") for issue in other.warnings)


def test_ignored_if_and_matcher_are_reported(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        {"Stop": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo okay", "if": "Bash(git *)"}]}]},
        tmp_path,
    )
    assert result.passed
    assert {issue.field.rsplit(".", 1)[-1] for issue in result.warnings} == {"matcher", "if"}


def test_if_shell_pattern_is_not_parsed_as_rule_composition(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        _hooks({"type": "command", "command": "echo okay", "if": 'Bash(echo "a && b")'}), tmp_path
    )
    assert not result.errors
    assert not result.warnings


@pytest.mark.parametrize(
    ("entry", "field"),
    [
        ({"type": "prompt", "prompt": "Check", "async": True}, "async"),
        ({"type": "agent", "prompt": "Check", "continueOnBlock": True}, "continueOnBlock"),
        ({"type": "command", "command": "echo", "args": ["okay"], "shell": "powershell"}, "shell"),
        ({"type": "command", "command": "echo okay", "args": []}, "command"),
        ({"type": "command", "command": "echo okay", "async": True, "onFailure": "block"}, "onFailure"),
    ],
)
def test_ignored_options_are_reported(tmp_path: Path, entry: dict[str, JsonValue], field: str) -> None:
    result = HookValidator().validate_embedded_hooks(_hooks(entry), tmp_path)
    assert result.passed
    assert any(issue.code == "HK006" and issue.field.endswith("." + field) for issue in result.warnings)


def test_http_header_variables_require_their_allowlist(tmp_path: Path) -> None:
    entry: dict[str, JsonValue] = {
        "type": "http",
        "url": "https://example.com",
        "headers": {"Authorization": "Bearer ${TOKEN}"},
    }
    missing = HookValidator().validate_embedded_hooks(_hooks(entry), tmp_path)
    assert any(issue.field.endswith(".allowedEnvVars") and "TOKEN" in issue.message for issue in missing.warnings)
    entry["allowedEnvVars"] = ["TOKEN"]
    assert not HookValidator().validate_embedded_hooks(_hooks(entry), tmp_path).warnings


def test_shell_script_arguments_and_quotes_are_not_part_of_its_path(tmp_path: Path) -> None:
    script = tmp_path / "check script.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    configuration = _hooks({"type": "command", "command": "'./check script.sh' --check"})
    result = HookValidator().validate_embedded_hooks(configuration, tmp_path)
    assert not {"HK004", "HK005"} & _codes(result)


def test_exec_form_paths_with_spaces_are_literal(tmp_path: Path) -> None:
    script = tmp_path / "check script.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    result = HookValidator().validate_embedded_hooks(
        _hooks({"type": "command", "command": str(script), "args": ["--check"]}), tmp_path
    )
    assert not result.errors
    assert not result.warnings


def test_missing_quoted_script_still_reports_hk004(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        _hooks({"type": "command", "command": "'./missing script.sh' --check"}), tmp_path
    )
    assert "HK004" in _codes(result)


def test_compound_shell_command_is_not_assumed_to_be_one_script(tmp_path: Path) -> None:
    result = HookValidator().validate_embedded_hooks(
        _hooks({"type": "command", "command": "./optional.sh || echo fallback"}), tmp_path
    )
    assert "HK004" not in _codes(result)


def test_public_cli_shows_warning_for_unsupported_hook_type(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = tmp_path / "hooks.json"
    path.write_text(json.dumps({"hooks": _hooks({"type": "prompt", "prompt": "Check"}, "Setup")}))
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 0, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(finding["code"] == "HK006" and finding["platform"] == "claude-code" for finding in findings)


def test_public_skill_reports_invalid_embedded_hook(cli_runner: CliRunner, tmp_path: Path) -> None:
    skill_dir = tmp_path / "hook-test"
    skill_dir.mkdir()
    path = skill_dir / "SKILL.md"
    path.write_text(
        "---\nname: hook-test\ndescription: Use when testing embedded hooks.\n"
        "hooks:\n  PreToolUse:\n    - hooks:\n        - type: command\n---\n\nFollow the instructions.\n"
    )
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 1, result.output
    assert any(json.loads(line)["code"] == "HK003" for line in result.stdout.splitlines())


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("exec_form", [False, True])
@pytest.mark.parametrize("escaped_path", ["./missing\\0script.sh", "./bad\\uD800script.sh"])
def test_public_skill_reports_nul_hook_path_without_crashing(
    cli_runner: CliRunner, tmp_path: Path, platform: str | None, exec_form: bool, escaped_path: str
) -> None:
    path = tmp_path / "probe" / "SKILL.md"
    path.parent.mkdir()
    args_field = "\n          args: []" if exec_form else ""
    path.write_text(
        "---\nname: probe\ndescription: Use when checking hook path diagnostics.\n"
        "hooks:\n  PreToolUse:\n    - hooks:\n        - type: command\n"
        f'          command: "{escaped_path}"' + args_field + "\n---\nFollow the instructions.\n"
    )
    args = ["check", "--output-format", "json-lines", str(path)]
    if platform:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, args)
    assert result.exit_code == 1
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(finding["code"] == "HK004" and finding["platform"] == "claude-code" for finding in findings)
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "command", ["./script#one.sh --check", "'./script#one.sh' --check", "./script#one.sh # ignored && ./missing.sh"]
)
def test_public_hook_keeps_midword_hash_and_ignores_boundary_comment(
    cli_runner: CliRunner, tmp_path: Path, command: str
) -> None:
    script = tmp_path / "script#one.sh"
    # This file would create a sentinel if a validator executed it.
    sentinel = tmp_path / "never-run"
    script.write_text(f"#!/bin/sh\ntouch '{sentinel}'\n")
    script.chmod(0o755)
    path = tmp_path / "hooks.json"
    path.write_text(json.dumps({"hooks": _hooks({"type": "command", "command": command})}))
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 0, result.output
    assert not sentinel.exists()
    assert not result.stdout


def test_public_hook_still_reports_missing_script_before_boundary_comment(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    path = tmp_path / "hooks.json"
    path.write_text(
        json.dumps({"hooks": _hooks({"type": "command", "command": "./missing#one.sh # ignored && ./other.sh"})})
    )
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 1, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert [finding["code"] for finding in findings] == ["HK004"]
    assert "missing#one.sh" in findings[0]["suggestion"]


def test_public_hook_reports_symlink_loop_without_crashing(cli_runner: CliRunner, tmp_path: Path) -> None:
    script = tmp_path / "loop.sh"
    script.symlink_to(script.name)
    path = tmp_path / "hooks.json"
    path.write_text(json.dumps({"hooks": _hooks({"type": "command", "command": "./loop.sh"})}))
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 1
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert [finding["code"] for finding in findings] == ["HK004"]


@pytest.mark.parametrize(("count", "exceeds"), [(1024, False), (1025, True)])
def test_single_skill_hook_count_budget_warns_only_above_limit(tmp_path: Path, count: int, exceeds: bool) -> None:
    handlers: list[JsonValue] = [{"type": "command", "command": "echo okay"} for _ in range(count)]
    configuration: dict[str, JsonValue] = {"PreToolUse": [{"hooks": handlers}]}
    result = HookValidator().validate_embedded_hooks(configuration, tmp_path)
    assert result.passed
    budget_warnings = [issue for issue in result.warnings if "registers none" in issue.message]
    assert bool(budget_warnings) is exceeds
    if exceeds:
        assert "1024" in budget_warnings[0].message
    assert not HookValidator().validate_embedded_hooks(configuration, tmp_path, skill=False).warnings


@pytest.mark.parametrize(("handler_count", "exceeds"), [(256, False), (257, True)])
def test_skill_matcher_budget_counts_each_handler(tmp_path: Path, handler_count: int, exceeds: bool) -> None:
    # 64 matcher characters * 256 handlers is exactly the documented 16,384.
    handlers: list[JsonValue] = [{"type": "command", "command": "echo okay"} for _ in range(handler_count)]
    configuration: dict[str, JsonValue] = {"PreToolUse": [{"matcher": "Bash" * 16, "hooks": handlers}]}
    result = HookValidator().validate_embedded_hooks(configuration, tmp_path)
    assert result.passed
    budget_warnings = [issue for issue in result.warnings if "matcher characters" in issue.message]
    assert bool(budget_warnings) is exceeds
    if exceeds:
        assert "16384" in budget_warnings[0].message
