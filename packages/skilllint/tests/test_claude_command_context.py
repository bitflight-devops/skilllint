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
@pytest.mark.parametrize("root_kind", ["bare", "provider", "plugin", "mapped"])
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
    assert sorted(issue["code"] for issue in findings) == ["CB001", "CC004", "CC004"], findings
    assert all(issue["platform"] == "claude-code" for issue in findings)


def test_agent_subfolder_named_commands_remains_an_agent(tmp_path: Path, cli_runner: CliRunner) -> None:
    agent = tmp_path / ".claude" / "agents" / "commands" / "review.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("Review changes.\n")

    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(agent)])

    assert result.exit_code == 1
    assert [json.loads(line)["code"] for line in result.stdout.splitlines()] == ["FM003"]


@pytest.mark.parametrize("directory", ["skills/review", "commands/review", "custom/review"])
def test_command_registration_of_skill_folder_retains_skill_metadata(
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
    assert any(issue["code"] == "CC001" and issue["field"] == "paths" for issue in findings)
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
