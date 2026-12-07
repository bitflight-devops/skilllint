"""Name suppression follows the authored manifest key or actual command filename."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from typer.testing import CliRunner


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest", "source", "filter"])
@pytest.mark.parametrize("prefix", ["", ".claude-plugin/plugin.json", "commands/review.md", "unrelated"])
def test_mapped_command_name_uses_manifest_scoped_suppression(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target: str, prefix: str
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"name": "demo", "commands": {"bad<name": {"source": "./commands/review.md"}}}))
    source = tmp_path / "commands" / "review.md"
    source.parent.mkdir()
    source.write_text("Review changes.\n")
    (manifest.parent / "validator.json").write_text(json.dumps({"ignore": {prefix: ["CC002"]}}))
    path = manifest if target == "manifest" else source if target == "source" else tmp_path
    args = ["check", "--output-format", "json-lines", str(path)]
    if platform:
        args.extend(["--platform", platform])
    if target == "filter":
        args.extend(["--filter-type", "commands"])

    result = cli_runner.invoke(app, args)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [issue for issue in findings if issue["code"] == "CC002"]
    if prefix in {"", ".claude-plugin/plugin.json"}:
        assert result.exit_code == 0, result.output
        assert names == []
    else:
        assert result.exit_code == 1, result.output
        assert len(names) == 1, findings
        assert names[0]["field"] == "commands.bad<name"
        assert names[0]["source_location"] == {"path": str(manifest)}


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("prefix", ["", "commands/bad<file.md", ".claude-plugin/plugin.json", "unrelated"])
def test_filename_name_suppression_still_uses_the_markdown_file(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, prefix: str
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text('{"name":"demo"}')
    source = tmp_path / "commands" / "bad<file.md"
    source.parent.mkdir()
    source.write_text("Review changes.\n")
    (manifest.parent / "validator.json").write_text(json.dumps({"ignore": {prefix: ["CC002"]}}))
    args = ["check", "--output-format", "json-lines", str(tmp_path)]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    if prefix in {"", "commands/bad<file.md"}:
        assert result.exit_code == 0, result.output
        assert names == []
    else:
        assert result.exit_code == 1, result.output
        assert len(names) == 1
        assert names[0]["field"] == "(file)"
        assert names[0]["source_location"] == {"path": str(source)}


def test_manifest_local_config_suppresses_map_name_from_a_direct_source_scan(
    tmp_path: Path, cli_runner: CliRunner
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"name": "demo", "commands": {"bad<name": {"source": "./review.md"}}}))
    source = tmp_path / "review.md"
    source.write_text("Review changes.\n")
    (manifest.parent / ".skilllint.json").write_text(json.dumps({"ignore": {"": ["CC002"]}}))

    result = cli_runner.invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(source)]
    )

    assert result.exit_code == 0, result.output
    assert not [line for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]


def test_ordinary_repeated_permission_findings_are_not_coalesced(tmp_path: Path, cli_runner: CliRunner) -> None:
    command = tmp_path / ".claude" / "commands" / "review.md"
    command.parent.mkdir(parents=True)
    command.write_text("---\nallowed-tools: ['Write(src/**)', 'Write(src/**)']\n---\nReview changes.\n")

    result = cli_runner.invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(command)]
    )

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    grants = [issue for issue in findings if issue["code"] == "CB002"]
    assert result.exit_code == 0, result.output
    assert len(grants) == 2
    assert all(issue["field"] == "allowed-tools" for issue in grants)


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_ordinary_source_spans_remain_distinct(tmp_path: Path, cli_runner: CliRunner, platform: str | None) -> None:
    command = tmp_path / ".claude" / "commands" / "review.md"
    command.parent.mkdir(parents=True)
    command.write_text("!`echo bad\x01value\x01`\n")
    args = ["check", "--output-format", "json-lines", str(command)]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    literals = [issue for issue in findings if issue["code"] == "CB001"]
    assert result.exit_code == 1, result.output
    assert len(literals) == 2
    assert all(issue["source_location"]["path"] == str(command) for issue in literals)
    assert len({issue["source_location"]["start"]["column"] for issue in literals}) == 2


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest", "source"])
@pytest.mark.parametrize("prefix", ["", ".claude-plugin/plugin.json", "shared.json"])
def test_symlinked_manifest_name_uses_its_installed_policy_path(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target: str, prefix: str
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    shared = tmp_path / "shared.json"
    shared.write_text(json.dumps({"name": "demo", "commands": {"bad<name": {"source": "./review.md"}}}))
    manifest.symlink_to(shared)
    source = tmp_path / "review.md"
    source.write_text("Review changes.\n")
    (manifest.parent / "validator.json").write_text(json.dumps({"ignore": {prefix: ["CC002"]}}))
    path = manifest if target == "manifest" else source if target == "source" else tmp_path
    args = ["check", "--output-format", "json-lines", str(path)]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    if prefix == "shared.json":
        assert result.exit_code == 1, result.output
        assert len(names) == 1
        assert names[0]["source_location"] == {"path": str(manifest)}
    else:
        assert result.exit_code == 0, result.output
        assert names == []


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_shared_manifest_does_not_erase_each_plugin_policy(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    manifests = []
    for name in ("original", "alias"):
        root = tmp_path / name
        manifest = root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        (root / "review.md").write_text("Review changes.\n")
        manifests.append(manifest)
    original, alias = manifests
    original.write_text(json.dumps({"name": "demo", "commands": {"bad<name": {"source": "./review.md"}}}))
    alias.symlink_to(original)
    (alias.parent / "validator.json").write_text(json.dumps({"ignore": {"": ["CC002"]}}))
    args = ["check", *(str(manifest.parent.parent) for manifest in manifests), "--output-format", "json-lines"]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    assert result.exit_code == 1, result.output
    assert len(names) == 1
    assert names[0]["source_location"] == {"path": str(original)}
