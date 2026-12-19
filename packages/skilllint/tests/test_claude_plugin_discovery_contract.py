"""CLI regressions for documented Claude skill/plugin discovery contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.plugin_manifest import load_plugin_json
from skilllint.plugin_validator import PluginStructureValidator, app


@pytest.fixture(autouse=True)
def no_external_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise skilllint's own deterministic validation independently of Claude."""
    monkeypatch.setattr(PluginStructureValidator, "_get_claude_path", lambda self: None)
    load_plugin_json.cache_clear()


def _write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _manifest(root: Path, fields: dict[str, object] | None = None) -> None:
    _write(root, ".claude-plugin/plugin.json", json.dumps({"name": "demo", **(fields or {})}))


def _check(path: Path) -> str:
    result = CliRunner().invoke(
        app, ["check", "--platform", "claude-code", "--output-format", "json-lines", "--no-color", str(path)]
    )
    assert result.exit_code in {0, 1}, result.output
    return result.output


@pytest.mark.parametrize("relative", ["commands/deploy.md", "commands/ops/deploy.md"])
def test_provider_scan_reports_command_yaml_errors(tmp_path: Path, relative: str) -> None:
    provider = tmp_path / ".claude"
    _write(provider, relative, "---\ndescription: [broken\n---\nDeploy.\n")

    output = _check(provider)

    assert '"code":"CC001"' in output
    assert '"severity":"warning"' in output
    assert relative in output


def test_plugin_scan_reports_nested_agent_yaml_errors(tmp_path: Path) -> None:
    _manifest(tmp_path)
    _write(tmp_path, "agents/review/security.md", "---\ndescription: [broken\n---\nReview.\n")

    output = _check(tmp_path)

    assert '"code":"FM002"' in output
    assert "agents/review/security.md" in output


def test_command_source_map_is_scanned_instead_of_default_directory(tmp_path: Path) -> None:
    _manifest(tmp_path, {"commands": {"deploy": {"source": "./custom/deploy.md"}}})
    _write(tmp_path, "custom/deploy.md", "---\ndescription: [broken\n---\nDeploy.\n")
    _write(tmp_path, "commands/ignored.md", "---\ndescription: [broken\n---\nIgnored.\n")

    output = _check(tmp_path)

    assert '"code":"CC001"' in output
    assert "custom/deploy.md" in output
    assert not any('"code":"CC001"' in line and "commands/ignored.md" in line for line in output.splitlines())


def test_inline_commands_map_does_not_scan_default_commands(tmp_path: Path) -> None:
    _manifest(tmp_path, {"commands": {"about": {"content": "Show the plugin version."}}})
    _write(tmp_path, "commands/ignored.md", "---\ndescription: [broken\n---\nIgnored.\n")

    assert '"code":"CC001"' not in _check(tmp_path)


@pytest.mark.parametrize("platform_options", [[], ["--platform", "claude-code"]])
def test_filtered_command_source_map_reports_custom_source_yaml_error(
    tmp_path: Path, platform_options: list[str]
) -> None:
    _manifest(tmp_path, {"commands": {"deploy": {"source": "./custom/deploy.md"}}})
    _write(tmp_path, "custom/deploy.md", "---\ndescription: [broken\n---\nDeploy.\n")

    result = CliRunner().invoke(
        app, ["check", *platform_options, "--filter-type", "commands", "--output-format", "json-lines", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert '"code":"CC001"' in result.output
    assert '"severity":"warning"' in result.output
    assert "custom/deploy.md" in result.output


@pytest.mark.parametrize("platform_options", [[], ["--platform", "claude-code"]])
def test_filtered_command_map_still_validates_inline_entry_contract(
    tmp_path: Path, platform_options: list[str]
) -> None:
    _manifest(tmp_path, {"commands": {"deploy": {"content": "Deploy.", "source": "./custom/deploy.md"}}})

    result = CliRunner().invoke(
        app, ["check", *platform_options, "--filter-type", "commands", "--output-format", "json-lines", str(tmp_path)]
    )

    assert result.exit_code == 1, result.output
    assert '"code":"PL002"' in result.output


def test_unfiltered_command_filter_does_not_read_foreign_plugin_manifest_as_claude(tmp_path: Path) -> None:
    _write(
        tmp_path,
        ".codex-plugin/plugin.json",
        json.dumps({"name": "demo", "commands": {"deploy": {"source": "./custom/deploy.md"}}}),
    )
    _write(tmp_path, "custom/deploy.md", "---\ndescription: [broken\n---\nDeploy.\n")

    result = CliRunner().invoke(
        app, ["check", "--filter-type", "commands", "--output-format", "json-lines", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert "custom/deploy.md" not in result.output


def test_unfiltered_skill_filter_preserves_manifest_skill_folder_target(tmp_path: Path) -> None:
    _manifest(tmp_path, {"skills": "./custom/demo"})
    _write(tmp_path, "custom/demo/SKILL.md", "---\ndescription: [broken\n---\nReview.\n")

    result = CliRunner().invoke(
        app, ["check", "--filter-type", "skills", "--output-format", "json-lines", str(tmp_path)]
    )

    assert result.exit_code == 1, result.output
    assert "custom/demo/SKILL.md" in result.output
    assert '"code":"FM002"' in result.output


@pytest.mark.parametrize(
    ("field", "reference", "file"),
    [("skills", "./skills/demo/SKILL.md", "skills/demo/SKILL.md"), ("agents", "./agents", "agents/reviewer.md")],
)
def test_plugin_component_paths_enforce_field_specific_shapes(
    tmp_path: Path, field: str, reference: str, file: str
) -> None:
    _manifest(tmp_path, {field: reference})
    _write(tmp_path, file, "---\nname: demo\ndescription: Use when reviewing a change.\n---\nReview.\n")

    output = _check(tmp_path)

    assert '"code":"PL002"' in output


def test_plugin_root_skill_fallback_is_ignored_when_default_skills_exist(tmp_path: Path) -> None:
    _manifest(tmp_path)
    _write(tmp_path, "SKILL.md", "---\ndescription: [broken\n---\nIgnored root skill.\n")
    _write(
        tmp_path, "skills/demo/SKILL.md", "---\nname: demo\ndescription: Use when reviewing a change.\n---\nReview.\n"
    )

    assert '"code":"FM002"' not in _check(tmp_path)


def test_plugin_root_skill_fallback_is_linted_with_plugin_metadata(tmp_path: Path) -> None:
    _manifest(tmp_path)
    _write(tmp_path, "SKILL.md", "---\ndescription: [broken\n---\nRoot skill.\n")

    assert '"code":"CC001"' in _check(tmp_path)


@pytest.mark.parametrize(
    ("filename", "content", "code", "platform"),
    [
        ("AGENTS.md", "", "CX001", "codex"),
        ("rules/review.mdc", "---\ntype: unsupported\n---\nBody\n", "CU002", "cursor"),
        ("rules/review.rules", 'prefix_rule(unsupported=["git"])\n', "CX002", "codex"),
    ],
)
def test_unfiltered_directory_scan_includes_native_adapter_files(
    tmp_path: Path, filename: str, content: str, code: str, platform: str
) -> None:
    _write(tmp_path, filename, content)

    result = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(item["code"] == code and item["platform"] == platform for item in findings), result.output


def test_unfiltered_directory_discovers_third_party_native_pattern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from skilllint import plugin_validator

    class ExampleAdapter:
        def id(self) -> str:
            return "example"

        def path_patterns(self) -> list[str]:
            return ["**/*.example"]

        def applicable_rules(self) -> set[str]:
            return {"EX"}

        def constraint_scopes(self) -> set[str]:
            return {"shared"}

        def validate(self, path: Path) -> list[dict[str, str]]:
            return [{"code": "EX001", "severity": "error", "message": "Example harness rejects this content"}]

    monkeypatch.setitem(plugin_validator.ADAPTERS, "example", ExampleAdapter())
    _write(tmp_path, "nested/config.example", "invalid\n")

    result = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(item["code"] == "EX001" and item["platform"] == "example" for item in findings), result.output


def test_unfiltered_native_discovery_preserves_foreign_plugin_ownership(tmp_path: Path) -> None:
    plugin = tmp_path / "claude-plugin"
    _manifest(plugin)
    _write(plugin, "rules/review.mdc", "---\ntype: unsupported\n---\nBody\n")
    _write(tmp_path, "rules/selected.mdc", "---\ntype: unsupported\n---\nBody\n")

    result = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(item["code"] == "CU002" and "selected.mdc" in item["path"] for item in findings), result.output
    assert not any(item["code"] == "CU002" and "review.mdc" in item["path"] for item in findings), result.output


def test_unfiltered_codex_plugin_scan_emits_no_claude_pl005(tmp_path: Path) -> None:
    _write(tmp_path, ".codex-plugin/plugin.json", json.dumps({"name": "codex-demo", "mcpServers": "./.mcp.json"}))
    _write(
        tmp_path,
        "skills/demo/SKILL.md",
        "---\nname: demo\ndescription: Use when testing codex plugin scans.\n---\n# Demo\n",
    )

    result = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])

    assert result.exit_code == 0, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    assert not any(str(item.get("code", "")).startswith("PL") for item in findings), findings
