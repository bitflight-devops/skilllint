"""Public CLI coverage for nested legacy command discovery and references."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from typer.testing import CliRunner


@pytest.mark.parametrize("root_kind", ["bare", "provider", "plugin"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("filter_type", [None, "commands"])
def test_nested_command_is_included_in_directory_scans(
    tmp_path: Path, cli_runner: CliRunner, root_kind: str, platform: str | None, filter_type: str | None
) -> None:
    """Nested names documented by Claude remain visible with command filters."""
    root = tmp_path / (".claude" if root_kind == "provider" else root_kind)
    command = root / "commands" / "db" / "migrate.md"
    command.parent.mkdir(parents=True)
    command.write_text("---\ndescription: Use when migrating the database.\n---\nMigrate the database.\n")
    if root_kind == "plugin":
        manifest = root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir()
        manifest.write_text('{"name": "test-plugin"}')
    args = ["check", str(root), "--json", "--show-progress"]
    if platform is not None:
        args.extend(["--platform", platform])
    if filter_type is not None:
        args.extend(["--filter-type", filter_type])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert str(command) in {file["path"] for file in report["files"]}


@pytest.mark.parametrize("target_exists", [True, False])
def test_nested_command_reference_keeps_its_full_name(
    tmp_path: Path, cli_runner: CliRunner, target_exists: bool
) -> None:
    """A nested command resolves by colon-separated subdirectories, or reports its full name."""
    plugins = tmp_path / "plugins"
    target = plugins / "target" / "commands" / "db" / "migrate.md"
    target.parent.mkdir(parents=True)
    if target_exists:
        target.write_text("---\ndescription: Use when migrating a database.\n---\nMigrate it.\n")
    source = plugins / "caller" / "commands" / "review.md"
    source.parent.mkdir(parents=True)
    source.write_text("---\ndescription: Use when reviewing migrations.\n---\nRun /target:db:migrate.\n")

    result = cli_runner.invoke(app, ["check", str(source), "--platform", "claude-code", "--json"])

    report = json.loads(result.stdout)
    issues = [issue for file in report["files"] for validator in file["validators"] for issue in validator["issues"]]
    missing = [issue for issue in issues if issue["code"] == "NR001"]
    if target_exists:
        assert result.exit_code == 0, result.output
        assert missing == []
    else:
        assert result.exit_code == 1, result.output
        assert len(missing) == 1
        assert "/target:db:migrate" in missing[0]["message"]
        assert "commands/db/migrate.md" in missing[0]["suggestion"]


@pytest.mark.parametrize("root_kind", ["bare", "provider", "plugin"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("filter_type", [None, "commands"])
def test_nested_command_discovery_skips_skill_support_files(
    tmp_path: Path, cli_runner: CliRunner, root_kind: str, platform: str | None, filter_type: str | None
) -> None:
    """A commands directory inside a skill is supporting material, not another command source."""
    root = tmp_path / (".claude" if root_kind == "provider" else root_kind)
    command = root / "commands" / "db" / "migrate.md"
    command.parent.mkdir(parents=True)
    command.write_text("---\ndescription: Use when migrating the database.\n---\nMigrate it.\n")
    skill = root / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: demo\ndescription: Use when running demo work.\n---\nRun the demo.\n")
    support = skill.parent / "commands" / "db" / "guide.md"
    support.parent.mkdir(parents=True)
    support.write_text("Supporting documentation only.\n")
    if root_kind == "plugin":
        manifest = root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir()
        manifest.write_text('{"name": "test-plugin"}')
    args = ["check", str(root), "--json", "--show-progress"]
    if platform is not None:
        args.extend(["--platform", platform])
    if filter_type is not None:
        args.extend(["--filter-type", filter_type])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    scanned = {file["path"] for file in report["files"]}
    assert str(command) in scanned
    assert str(support) not in scanned
    if filter_type == "commands":
        assert scanned == {str(command)}


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_command_filter_respects_manifest_replacement(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    """A manifest-selected command source replaces the conventional commands directory."""
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text('{"name": "test-plugin", "commands": "./extras/active.md"}')
    active = tmp_path / "extras" / "active.md"
    active.parent.mkdir()
    active.write_text("---\ndescription: Use when running active work.\n---\nRun it.\n")
    ignored = tmp_path / "commands" / "db" / "ignored.md"
    ignored.parent.mkdir(parents=True)
    ignored.write_text("This file is not loaded.\n")
    args = ["check", str(tmp_path), "--filter-type", "commands", "--json", "--show-progress"]
    if platform is not None:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert {file["path"] for file in report["files"]} == {str(active)}


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("filter_type", [None, "commands"])
def test_command_named_skill_file_does_not_hide_nested_commands(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, filter_type: str | None
) -> None:
    """Command namespace ownership survives skill-like filenames and supporting-directory labels."""
    command = tmp_path / ".claude" / "commands" / "skills" / "demo" / "SKILL.md"
    nested = command.parent / "commands" / "db" / "review.md"
    for path in (command, nested):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("!`echo bad\x01value`\n")
    args = ["check", str(tmp_path), "--json", "--show-progress"]
    if platform is not None:
        args.extend(["--platform", platform])
    if filter_type is not None:
        args.extend(["--filter-type", filter_type])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    assert {file["path"] for file in report["files"]} == {str(command), str(nested)}
    for file in report["files"]:
        issues = [issue for validator in file["validators"] for issue in validator["issues"]]
        assert [issue["code"] for issue in issues] == ["CB001"]
        assert issues[0]["platform"] == "claude-code"


@pytest.mark.parametrize("root_kind", ["provider", "plugin"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("filter_type", [None, "commands"])
def test_direct_command_directory_with_skill_filename_keeps_siblings(
    tmp_path: Path, cli_runner: CliRunner, root_kind: str, platform: str | None, filter_type: str | None
) -> None:
    """Plugin capabilities prune support; local command directories keep each file."""
    root = tmp_path / (".claude" if root_kind == "provider" else root_kind)
    directory = root / "commands" / "db"
    skill_named = directory / "SKILL.md"
    broken = directory / "broken.md"
    nested = directory / "nested" / "broken.md"
    for path in (skill_named, broken, nested):
        path.parent.mkdir(parents=True, exist_ok=True)
    skill_named.write_text("Review the database.\n")
    for path in (broken, nested):
        path.write_text("!`echo bad\x01value`\n")
    if root_kind == "plugin":
        manifest = root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir()
        manifest.write_text('{"name": "test-plugin"}')
    args = ["check", str(directory), "--json", "--show-progress"]
    if platform is not None:
        args.extend(["--platform", platform])
    if filter_type is not None:
        args.extend(["--filter-type", filter_type])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == (0 if root_kind == "plugin" and platform == "claude-code" else 1), result.output
    report = json.loads(result.stdout)
    assert {file["path"] for file in report["files"]} == (
        {str(skill_named)} if root_kind == "plugin" else {str(skill_named), str(broken), str(nested)}
    )
    issues = [issue for file in report["files"] for validator in file["validators"] for issue in validator["issues"]]
    expected = (
        ([] if platform == "claude-code" else [("AS001", "agentskills"), ("FM003", "agentskills")])
        if root_kind == "plugin"
        else [("CB001", "claude-code"), ("CB001", "claude-code")]
    )
    assert sorted((issue["code"], issue["platform"]) for issue in issues) == expected


@pytest.mark.parametrize(
    ("root_kind", "registered"), [("bare", False), ("provider", False), ("plugin", False), ("plugin", True)]
)
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_direct_true_skill_directory_keeps_supporting_siblings_unscanned(
    tmp_path: Path, cli_runner: CliRunner, root_kind: str, registered: bool, platform: str | None
) -> None:
    """An actual skill, including a registered commands folder skill, remains one target."""
    root = tmp_path / (".claude" if root_kind == "provider" else root_kind)
    directory = root / ("commands" if registered else "skills") / "demo"
    directory.mkdir(parents=True)
    skill = directory / "SKILL.md"
    skill.write_text("---\nname: demo\ndescription: Use when reviewing the database.\n---\nReview it.\n")
    (directory / "broken.md").write_text("!`echo bad\x01value`\n")
    if root_kind == "plugin":
        manifest = root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir()
        data: dict[str, object] = {"name": "test-plugin"}
        if registered:
            data["commands"] = ["./commands/demo"]
        manifest.write_text(json.dumps(data))
    args = ["check", str(directory), "--json", "--show-progress"]
    if platform is not None:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert {file["path"] for file in report["files"]} == {str(skill)}
