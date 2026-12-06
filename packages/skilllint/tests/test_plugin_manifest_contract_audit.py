"""Public regressions for the documented Claude plugin manifest contract."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_validator import app
from skilllint.validators.plugins import PluginStructureValidator

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import JsonValue
    from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def without_external_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """These checks must work independently of an installed Claude executable."""
    monkeypatch.setattr(PluginStructureValidator, "_get_claude_path", lambda _self: None)


def _manifest(tmp_path: Path, manifest: dict[str, JsonValue]) -> Path:
    plugin = tmp_path / "audit-plugin"
    folder = plugin / ".claude-plugin"
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text(json.dumps(manifest))
    return plugin


def _findings(cli_runner: CliRunner, path: Path) -> tuple[int, list[dict[str, JsonValue]]]:
    result = cli_runner.invoke(app, ["check", "--no-color", "--output-format", "json-lines", str(path)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize(
    "name", [123, "", "bad name", "bad:name", "bad@name", "bad/name", "bad\\name", "bad\u202ename"]
)
def test_invalid_manifest_names_fail_without_claude(cli_runner: CliRunner, tmp_path: Path, name: JsonValue) -> None:
    path = _manifest(tmp_path, {"name": name})
    status, findings = _findings(cli_runner, path)
    assert status == 1
    assert any(item["code"] == "PL003" and item["severity"] == "error" for item in findings)


@pytest.mark.parametrize("name", ["claude-tools", "ANTHROPIC_tools", "cc-plugin-review", "tools-official-claude"])
def test_reserved_identity_names_are_reported(cli_runner: CliRunner, tmp_path: Path, name: str) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": name}))
    assert status == 1
    assert any(item["code"] == "PL003" and "reserved" in str(item["message"]) for item in findings)


def test_ambiguous_identity_is_a_warning_without_failing(cli_runner: CliRunner, tmp_path: Path) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": "tools-for-claude"}))
    assert status == 0
    assert any(item["code"] == "PL003" and item["severity"] == "warning" for item in findings)


def test_nonvendor_official_name_is_allowed(cli_runner: CliRunner, tmp_path: Path) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": "official-official"}))
    assert status == 0
    assert not [item for item in findings if item["code"] == "PL003"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("description", 12),
        ("author", "team"),
        ("author", {}),
        ("metadata", []),
        ("defaultEnabled", "true"),
        ("keywords", [12]),
        ("skills", 1),
        ("hooks", [True]),
        ("commands", True),
        ("types", []),
    ],
)
def test_manifest_field_shapes_fail_independently(
    cli_runner: CliRunner, tmp_path: Path, field: str, value: JsonValue
) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": "audit", field: value}))
    assert status == 1
    assert any(item["code"] == "PL002" for item in findings)


@pytest.mark.parametrize(
    "entry", [{}, {"source": "./a.md", "content": "both"}, {"content": 1}, {"content": "body", "allowedTools": "Read"}]
)
def test_command_map_entry_contract(cli_runner: CliRunner, tmp_path: Path, entry: JsonValue) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": "audit", "commands": {"review": entry}}))
    assert status == 1
    assert any(item["code"] == "PL002" for item in findings)


@pytest.mark.parametrize("field", ["hooks", "mcpServers", "lspServers", "outputStyles", "workflows", "types"])
def test_missing_additional_component_paths_fail(cli_runner: CliRunner, tmp_path: Path, field: str) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": "audit", field: "./missing.json"}))
    assert status == 1
    assert any(item["code"] == "PL005" for item in findings)


@pytest.mark.parametrize("path", ["hooks/config.json", "./../outside.json"])
def test_additional_component_path_prefix_and_containment(cli_runner: CliRunner, tmp_path: Path, path: str) -> None:
    status, findings = _findings(cli_runner, _manifest(tmp_path, {"name": "audit", "hooks": path}))
    assert status == 1
    assert any(item["code"] == "PL004" for item in findings)


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_looping_component_path_reports_a_finding_without_crashing(
    cli_runner: CliRunner, tmp_path: Path, platform: str | None
) -> None:
    path = _manifest(tmp_path, {"name": "audit", "hooks": "./loop.json"})
    try:
        (path / "loop.json").symlink_to("loop.json")
    except OSError:
        pytest.skip("Symlinks are unavailable on this host")
    args = ["check", "--output-format", "json-lines", str(path)]
    if platform is not None:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(item["code"] == "PL005" and item["field"] == "hooks" for item in findings)
    assert "Traceback" not in result.output


def test_valid_manifest_paths_and_inline_shapes(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _manifest(
        tmp_path,
        {
            "name": "audit",
            "hooks": "./hooks/config.json",
            "mcpServers": "https://example.com/server.mcpb",
            "metadata": {"anything": True},
            "commands": {"review": {"content": "Review the code", "allowedTools": ["Read"]}},
            "author": {"name": "Team"},
            "defaultEnabled": False,
        },
    )
    (path / "hooks").mkdir()
    (path / "hooks/config.json").write_text('{"hooks": {}}')
    status, findings = _findings(cli_runner, path)
    assert status == 0
    assert not [item for item in findings if item["severity"] == "error"]


def test_nested_plugin_agent_restricted_fields_are_checked(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _manifest(tmp_path, {"name": "audit"})
    agent = path / "agents/review/security.md"
    agent.parent.mkdir(parents=True)
    agent.write_text(
        "---\nname: security\ndescription: Reviews repository security.\npermissionMode: bypassPermissions\n---\n\nReview security.\n"
    )
    status, findings = _findings(cli_runner, path)
    assert status == 1
    assert any(item["code"] == "PA001" for item in findings)
