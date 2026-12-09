"""Command ownership takes precedence over nested labels and document basenames."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from typer.testing import CliRunner


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("root_kind", ["provider", "plugin", "mapped"])
@pytest.mark.parametrize("relative", ["README.md", "CLAUDE.md", "AGENTS.md", "SKILL.md", "agents/review.md"])
def test_command_context_preserves_metadata_and_body_checks(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, root_kind: str, relative: str
) -> None:
    root = tmp_path / (".claude" if root_kind == "provider" else root_kind)
    command = root / ("custom" if root_kind == "mapped" else "commands") / relative
    command.parent.mkdir(parents=True)
    command.write_text("---\nname: anthropic-skills\npaths: 42\n---\n!`echo bad\x01value`\n")
    if root_kind in {"plugin", "mapped"}:
        manifest = root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir()
        data: dict[str, object] = {"name": "demo"}
        if root_kind == "mapped":
            data["commands"] = {"review": {"source": f"./custom/{relative}"}}
        manifest.write_text(json.dumps(data))
    args = ["check", "--output-format", "json-lines", str(command)]
    if platform is not None:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 1, result.output
    expected = [("CB001", "shell-command", "error", "claude-code")]
    hybrid = root_kind == "plugin" and relative == "SKILL.md"
    if not hybrid:
        expected.append(("CC004", "paths", "warning", "claude-code"))
    elif platform is None:
        expected.extend([("FM001", "description", "error", "agentskills"), ("FM010", "name", "error", "agentskills")])
    if root_kind == "provider":
        expected.append(("CC004", "name", "warning", "claude-code"))
    assert sorted(
        (issue["code"], issue["field"], issue["severity"], issue["platform"]) for issue in findings
    ) == sorted(expected), findings
    assert all(issue["source_location"]["path"] == str(command) for issue in findings)


def test_agent_subfolder_named_commands_remains_an_agent(tmp_path: Path, cli_runner: CliRunner) -> None:
    agent = tmp_path / ".claude" / "agents" / "commands" / "review.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("Review changes.\n")

    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(agent)])

    assert result.exit_code == 1
    assert [json.loads(line)["code"] for line in result.stdout.splitlines()] == ["FM003"]


@pytest.mark.parametrize("directory", ["skills/review", "commands/review", "custom/review"])
def test_command_directory_profile_preserves_independent_conventional_skill_metadata(
    tmp_path: Path, cli_runner: CliRunner, directory: str
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"name": "demo", "commands": [f"./{directory}"]}))
    skill = tmp_path / directory / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\npaths: 42\n---\nReview changes.\n")

    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(skill)])

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 0, result.output
    assert [(issue["code"], issue["field"]) for issue in findings] == (
        [("CC001", "paths")] if directory == "skills/review" else []
    )
    assert not any(issue["code"] == "CC004" for issue in findings)


@pytest.mark.parametrize("kind", ["agents", "commands"])
@pytest.mark.parametrize("target", ["root", "manifest"])
def test_component_directory_declaration_does_not_reclassify_plugin_metadata(
    tmp_path: Path, cli_runner: CliRunner, kind: str, target: str
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(
        json.dumps({"name": "demo", "version": 42, kind: "." if target == "root" else "./.claude-plugin"})
    )

    result = cli_runner.invoke(
        app,
        [
            "check",
            "--platform",
            "claude-code",
            "--output-format",
            "json-lines",
            str(tmp_path if target == "root" else manifest),
        ],
    )

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 1
    assert any(issue["code"] == "PL002" for issue in findings), findings
    assert not any(issue["code"] == "FM002" for issue in findings), findings


@pytest.mark.parametrize("registration", ["./commands/review", ["./commands/review"], "./commands", ["./commands"]])
@pytest.mark.parametrize("target_kind", ["file", "folder", "plugin", "skills-filter"])
def test_explicit_skill_registration_overrides_command_directory_convention(
    tmp_path: Path, cli_runner: CliRunner, registration: str | list[str], target_kind: str
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"name": "demo", "skills": registration, "commands": {}}))
    skill = tmp_path / "commands" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: Review Alias\npaths: 42\n---\nReview changes.\n")
    target = skill if target_kind == "file" else skill.parent if target_kind == "folder" else tmp_path
    args = ["check", "--platform", "claude-code", "--output-format", "json-lines", str(target)]
    if target_kind == "skills-filter":
        args.extend(["--filter-type", "skills"])

    result = cli_runner.invoke(app, args)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 0, result.output
    assert any(issue["code"] == "CC001" and issue["field"] == "paths" for issue in findings), findings
    assert not any(issue["code"] == "CC004" for issue in findings), findings


@pytest.mark.parametrize("ancestor", ["ordinary", "commands"])
@pytest.mark.parametrize("kind", ["skill", "agent"])
def test_unrelated_ancestor_does_not_override_skill_or_agent_ownership(
    tmp_path: Path, cli_runner: CliRunner, ancestor: str, kind: str
) -> None:
    root = tmp_path / ancestor / "repo"
    if kind == "skill":
        target = root / "skills" / "demo" / "SKILL.md"
        content = "---\nname: demo\npaths: 42\n---\nReview changes.\n"
        expected = [("CC001", "paths", "warning")]
    else:
        target = root / "agents" / "review.md"
        content = "Review changes.\n"
        expected = [("FM003", "(file)", "error")]
    target.parent.mkdir(parents=True)
    target.write_text(content)

    result = cli_runner.invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(target)]
    )

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert [(issue["code"], issue["field"], issue["severity"]) for issue in findings] == expected, findings
    assert result.exit_code == (0 if kind == "skill" else 1), result.output


def test_bare_skill_directory_keeps_supporting_commands_as_files(tmp_path: Path, cli_runner: CliRunner) -> None:
    skill = tmp_path / "skills" / "demo" / "SKILL.md"
    support = skill.parent / "commands" / "guide.md"
    support.parent.mkdir(parents=True)
    skill.write_text("---\npaths: 42\n---\nReview changes.\n")
    support.write_text("!`echo bad\x01value`\n")

    result = cli_runner.invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(skill.parent)]
    )

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 0, result.output
    assert [(issue["code"], issue["field"]) for issue in findings] == [("CC001", "paths")], findings
