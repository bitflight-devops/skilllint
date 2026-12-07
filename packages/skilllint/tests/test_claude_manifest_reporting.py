"""Plugin roots and their command sources retain distinct validation ownership."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.plugin_validator import app
from skilllint.validators.plugins import PluginStructureValidator


@pytest.fixture(autouse=True)
def without_external_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """The local manifest and capability contracts do not require Claude CLI."""
    monkeypatch.setattr(PluginStructureValidator, "_get_claude_path", lambda _self: None)


def _check(path: Path, options: list[str]) -> tuple[int, list[dict]]:
    result = CliRunner().invoke(app, ["check", *options, "--output-format", "json-lines", str(path)])
    assert result.exit_code in {0, 1}, result.output
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines()]


def _plugin(root: Path, *, invalid_manifest: bool = False) -> Path:
    manifest = root / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    data: dict[str, object] = {"name": "demo", "commands": {"review": {"source": "./SKILL.md"}}}
    if invalid_manifest:
        data["description"] = 42
    manifest.write_text(json.dumps(data), encoding="utf-8")
    source = root / "SKILL.md"
    source.write_text("---\neffort: impossible\n---\nReview changes.\n", encoding="utf-8")
    return source


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_plugin_root_reports_its_command_source_once(tmp_path: Path, options: list[str]) -> None:
    source = _plugin(tmp_path)

    status, findings = _check(tmp_path, options)
    source_status, source_findings = _check(source, options)
    metadata = [finding for finding in findings if finding["code"] == "CC001"]
    source_metadata = [finding for finding in source_findings if finding["code"] == "CC001"]

    assert status == source_status == 0
    assert len(metadata) == len(source_metadata) == 1
    assert metadata[0]["path"] == str(source)
    assert metadata[0]["platform"] == "claude-code"
    assert metadata[0]["source_location"] == {
        "path": str(source),
        "start": {"line": 2, "column": 1},
        "end": {"line": 2, "column": 7},
    }


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_plugin_root_manifest_is_checked_alongside_root_command_source(tmp_path: Path, options: list[str]) -> None:
    source = _plugin(tmp_path, invalid_manifest=True)

    status, findings = _check(tmp_path, options)

    assert status == 1
    manifest_errors = [finding for finding in findings if finding["code"] == "PL002"]
    assert len(manifest_errors) == 1
    assert manifest_errors[0]["path"] == str(tmp_path)
    assert manifest_errors[0]["platform"] == "claude-code"
    assert any(finding["code"] == "CC001" and finding["path"] == str(source) for finding in findings)


def test_standalone_skill_folder_still_reports_its_file(tmp_path: Path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\neffort: impossible\n---\nReview changes.\n", encoding="utf-8")

    status, findings = _check(tmp_path, ["--platform", "claude-code"])

    assert status == 0
    assert len(findings) == 1
    assert findings[0]["code"] == "CC001"
    assert findings[0]["path"] == str(skill)
    assert findings[0]["source_location"]["path"] == str(skill)


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_plugin_root_skill_fallback_is_checked_beside_manifest(tmp_path: Path, options: list[str]) -> None:
    source = _plugin(tmp_path, invalid_manifest=True)
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text('{"name":"demo","description":42}', encoding="utf-8")

    status, findings = _check(tmp_path, options)

    assert status == 1
    assert len([finding for finding in findings if finding["code"] == "PL002"]) == 1
    metadata = [finding for finding in findings if finding["code"] == "CC001"]
    assert len(metadata) == 1
    assert metadata[0]["path"] == str(source)
    assert metadata[0]["platform"] == "claude-code"


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_root_skill_is_not_a_fallback_when_default_skills_exist(tmp_path: Path, options: list[str]) -> None:
    _plugin(tmp_path)
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text('{"name":"demo"}', encoding="utf-8")
    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Review changes.\n---\nReview changes.\n", encoding="utf-8")

    status, findings = _check(tmp_path, options)

    assert status == 0
    assert not any(finding["code"] == "CC001" for finding in findings)
