"""Command-map sources are files; top-level command declarations allow directories."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from typer.testing import CliRunner


@pytest.mark.parametrize("target_kind", ["root", "manifest"])
@pytest.mark.parametrize("mapped", [True, False])
def test_command_directory_is_rejected_only_as_a_map_source(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str, mapped: bool
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    command_dir = tmp_path / "custom"
    command_dir.mkdir()
    (command_dir / "review.md").write_text("Review changes.\n")
    manifest.write_text(
        json.dumps({"name": "demo", "commands": {"review": {"source": "./custom"}} if mapped else "./custom"})
    )
    target = manifest if target_kind == "manifest" else tmp_path

    result = cli_runner.invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(target)]
    )

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    shape_errors = [issue for issue in findings if issue["code"] == "PL002"]
    if mapped:
        assert result.exit_code == 1, result.output
        assert [(issue["field"], issue["platform"]) for issue in shape_errors] == [
            ("commands.review.source", "claude-code")
        ]
    else:
        assert result.exit_code == 0, result.output
        assert not shape_errors


def test_markdown_command_map_source_passes(tmp_path: Path, cli_runner: CliRunner) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    (tmp_path / "review.md").write_text("Review changes.\n")
    manifest.write_text(json.dumps({"name": "demo", "commands": {"review": {"source": "./review.md"}}}))

    result = cli_runner.invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(manifest)]
    )

    assert result.exit_code == 0, result.output
    assert not [line for line in result.stdout.splitlines() if json.loads(line)["code"] == "PL002"]
