"""Portable metadata constraints and harness extensions have distinct owners."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.plugin_validator import app


def _skill(root: Path, extra: str) -> Path:
    target = root / "demo/SKILL.md"
    target.parent.mkdir()
    target.write_text(
        "---\nname: demo\ndescription: Use when checking portable metadata contracts.\n" + extra + "\n---\nBody\n"
    )
    return target


def _check(target: Path, platform: str | None) -> tuple[int, list[dict]]:
    args = ["check", str(target), "--output-format", "json-lines"]
    if platform is not None:
        args.extend(["--platform", platform])
    result = CliRunner().invoke(app, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
@pytest.mark.parametrize(
    ("field", "value"), [("context", "invalid"), ("model", "{provider: test}"), ("disable-model-invocation", "invalid")]
)
def test_claude_extension_shapes_are_not_portable_spec_errors(
    tmp_path: Path, platform: str | None, field: str, value: str
) -> None:
    target = _skill(tmp_path, f"{field}: {value}")

    status, findings = _check(target, platform)

    assert status == 0
    assert not any(issue["platform"] == "agentskills" and issue["field"] == field for issue in findings)
    runtime = [issue for issue in findings if issue["code"] == "CC001" and issue["field"] == field]
    if platform in {None, "claude-code"}:
        assert len(runtime) == 1
        assert runtime[0]["platform"] == "claude-code"
        assert runtime[0]["severity"] == "warning"
    else:
        assert runtime == []


@pytest.mark.parametrize("platform", [None, "codex", "cursor"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("compatibility", "''"),
        ("compatibility", "x" * 501),  # Agent Skills: maximum 500 characters.
        ("metadata", "not-a-map"),
        ("metadata", "{version: 1}"),
        ("metadata", "{1: value}"),
        ("license", "42"),
        ("allowed-tools", "[Read, Write]"),
        ("compatibility", "null"),
        ("metadata", "null"),
        ("allowed-tools", "null"),
        ("license", "null"),
    ],
)
def test_six_field_portable_shapes_are_checked_as_shared_conformance(
    tmp_path: Path, platform: str | None, field: str, value: str
) -> None:
    target = _skill(tmp_path, f"{field}: {value}")

    status, findings = _check(target, platform)

    assert status == 1
    assert any(
        issue["code"] == "FM005"
        and issue["severity"] == "error"
        and issue["platform"] == "agentskills"
        and issue["field"].startswith(field)
        for issue in findings
    )


@pytest.mark.parametrize("platform", [None, "codex", "cursor"])
def test_valid_portable_optional_metadata_passes(tmp_path: Path, platform: str | None) -> None:
    target = _skill(
        tmp_path, "license: Apache-2.0\ncompatibility: Python 3.12\nmetadata: {version: '1'}\nallowed-tools: Read Write"
    )

    status, findings = _check(target, platform)

    assert status == 0
    assert not any(issue["severity"] == "error" for issue in findings)


def test_claude_keeps_its_accepted_optional_metadata_shapes(tmp_path: Path) -> None:
    target = _skill(tmp_path, "metadata: {version: 1, nested: [one, two]}\nallowed-tools: [Read, Write]")

    status, findings = _check(target, "claude-code")

    assert status == 0
    assert not any(issue["code"] in {"CC001", "FM005", "FM007"} for issue in findings)


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
def test_absent_optional_fields_remain_accepted(tmp_path: Path, platform: str | None) -> None:
    target = _skill(tmp_path, "")

    status, findings = _check(target, platform)

    assert status == 0
    assert not any(issue["severity"] == "error" for issue in findings)


@pytest.mark.parametrize("field", ["compatibility", "metadata", "allowed-tools", "license"])
def test_claude_optional_null_behavior_is_unchanged(tmp_path: Path, field: str) -> None:
    target = _skill(tmp_path, f"{field}: null")

    status, findings = _check(target, "claude-code")

    assert status == 0
    assert not any(issue["code"] in {"CC001", "FM005"} for issue in findings)


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
@pytest.mark.parametrize(
    ("relative", "extra", "code"),
    [("agents/demo.md", "tools: [{name: Read}]", "FM007"), ("commands/demo.md", "context: invalid", "CC001")],
)
def test_agent_and_command_metadata_findings_belong_to_claude(
    tmp_path: Path, platform: str | None, relative: str, extra: str, code: str
) -> None:
    target = tmp_path / relative
    target.parent.mkdir()
    target.write_text(
        "---\nname: demo\ndescription: Use when checking non-skill metadata contracts.\n" + extra + "\n---\nBody\n"
    )

    status, findings = _check(target, platform)

    owned = [issue for issue in findings if issue["code"] == code]
    if platform in {None, "claude-code"}:
        assert len(owned) == 1
        assert owned[0]["platform"] == "claude-code"
        assert owned[0]["severity"] == "warning"
    else:
        assert status == 0
        assert owned == []


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
@pytest.mark.parametrize(
    ("relative", "code", "severity"),
    [
        ("agents/demo.md", "FM002", "error"),
        ("commands/demo.md", "CC001", "warning"),
        ("custom/deploy.md", "CC001", "warning"),
    ],
)
def test_agent_and_command_yaml_errors_keep_their_declared_owner(
    tmp_path: Path, platform: str | None, relative: str, code: str, severity: str
) -> None:
    target = tmp_path / relative
    target.parent.mkdir()
    target.write_text("---\ndescription: [broken\n---\nBody\n")
    if relative.startswith("custom/"):
        manifest = tmp_path / ".claude-plugin/plugin.json"
        manifest.parent.mkdir()
        manifest.write_text(json.dumps({"name": "demo", "commands": {"deploy": {"source": "./custom/deploy.md"}}}))

    status, findings = _check(target, platform)

    syntax = [issue for issue in findings if issue["code"] == code]
    if platform in {None, "claude-code"}:
        assert len(syntax) == 1
        assert syntax[0]["platform"] == "claude-code"
        assert syntax[0]["severity"] == severity
    else:
        assert status == 0
        assert syntax == []
