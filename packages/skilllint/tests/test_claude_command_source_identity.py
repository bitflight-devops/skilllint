"""Mapped command names retain their authored manifest identity across entrypoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_manifest import load_plugin_json
from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from typer.testing import CliRunner


def _plugin(root: Path, commands: dict[str, object]) -> tuple[Path, Path]:
    manifest = root / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"name": "review-tools", "commands": commands}, indent=2) + "\n")
    source = root / "commands" / "review.md"
    source.parent.mkdir()
    source.write_text("Review changes.\n")
    load_plugin_json.cache_clear()
    return manifest, source


def _check(
    cli_runner: CliRunner,
    root: Path,
    manifest: Path,
    source: Path,
    target_kind: str,
    platform: str | None,
    *,
    fix: bool = False,
) -> tuple[int, list[dict]]:
    target = {"manifest": manifest, "source": source}.get(target_kind, root)
    args = ["check", str(target), "--output-format", "json-lines"]
    if target_kind == "commands-filter":
        args.extend(["--filter-type", "commands"])
    if platform:
        args.extend(["--platform", platform])
    if fix:
        args.append("--fix")
    result = cli_runner.invoke(app, args)
    assert result.exit_code in {0, 1}, result.output
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "manifest", "source", "commands-filter"])
def test_source_map_name_has_one_manifest_owned_finding(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str, platform: str | None
) -> None:
    manifest, source = _plugin(tmp_path, {"bad<review": {"source": "./commands/review.md"}})

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, target_kind, platform)

    assert exit_code == 1
    issues = [issue for issue in findings if issue["code"] == "CC002"]
    assert len(issues) == 1, findings
    assert issues[0]["field"] == "commands.bad<review"
    assert issues[0]["platform"] == "claude-code"
    assert issues[0]["severity"] == "error"
    assert issues[0]["source_location"] == {"path": str(manifest)}
    assert "line" not in issues[0]


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "manifest", "source", "commands-filter"])
def test_multiple_map_keys_for_one_source_retain_distinct_names(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str, platform: str | None
) -> None:
    manifest, source = _plugin(
        tmp_path,
        {
            "bad<one": {"source": "./commands/review.md"},
            "bad<two": {"source": "./commands/review.md"},
            "accepted": {"source": "./commands/review.md"},
        },
    )

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, target_kind, platform)

    assert exit_code == 1
    issues = [issue for issue in findings if issue["code"] == "CC002"]
    assert len(issues) == 2, findings
    assert {issue["field"] for issue in issues} == {"commands.bad<one", "commands.bad<two"}
    assert all(issue["source_location"] == {"path": str(manifest)} for issue in issues)


@pytest.mark.parametrize("target_kind", ["root", "manifest", "source", "commands-filter"])
def test_fix_retains_one_map_name_finding_and_author_bytes(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str
) -> None:
    manifest, source = _plugin(tmp_path, {"bad<review": {"source": "./commands/review.md"}})
    original_manifest, original_source = manifest.read_bytes(), source.read_bytes()

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, target_kind, None, fix=True)

    assert exit_code == 1
    issues = [issue for issue in findings if issue["code"] == "CC002"]
    assert [(issue["field"], issue["source_location"]) for issue in issues] == [
        ("commands.bad<review", {"path": str(manifest)})
    ]
    assert (manifest.read_bytes(), source.read_bytes()) == (original_manifest, original_source)


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "manifest"])
@pytest.mark.parametrize("source_path", ["./missing.md", "./commands"])
def test_valid_map_key_is_checked_even_when_its_source_is_invalid(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target_kind: str, source_path: str
) -> None:
    manifest, source = _plugin(tmp_path, {"bad<review": {"source": source_path}})

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, target_kind, platform)

    assert exit_code == 1
    assert any(issue["code"] in {"PR002", "PL002"} for issue in findings)
    issues = [issue for issue in findings if issue["code"] == "CC002"]
    assert [(issue["field"], issue["source_location"]) for issue in issues] == [
        ("commands.bad<review", {"path": str(manifest)})
    ]


@pytest.mark.parametrize("entry", [{"source": 42}, {"source": "./commands/review.md", "content": "Review."}, {}])
def test_invalid_payload_selection_keeps_shape_owner(
    tmp_path: Path, cli_runner: CliRunner, entry: dict[str, object]
) -> None:
    manifest, source = _plugin(tmp_path, {"bad<review": entry})

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, "manifest", "claude-code")

    assert exit_code == 1
    assert any(issue["code"] == "PL002" for issue in findings)
    assert not any(issue["code"] == "CC002" for issue in findings)


@pytest.mark.parametrize("platform", ["codex", "cursor"])
@pytest.mark.parametrize("target_kind", ["root", "manifest"])
def test_map_name_findings_remain_claude_specific(
    tmp_path: Path, cli_runner: CliRunner, platform: str, target_kind: str
) -> None:
    manifest, source = _plugin(tmp_path, {"bad<review": {"source": "./commands/review.md"}})

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, target_kind, platform)

    assert exit_code == 0
    assert findings == []


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_filename_command_without_map_keeps_markdown_identity(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    command = tmp_path / ".claude" / "commands" / "bad<review.md"
    command.parent.mkdir(parents=True)
    command.write_text("Review changes.\n")

    exit_code, findings = _check(cli_runner, tmp_path, command, command, "source", platform)

    assert exit_code == 1
    issues = [issue for issue in findings if issue["code"] == "CC002"]
    assert [(issue["field"], issue["source_location"]) for issue in issues] == [("(file)", {"path": str(command)})]


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"], ["--fix"]])
def test_overlapping_entrypoints_report_one_authored_map_key(
    tmp_path: Path, cli_runner: CliRunner, options: list[str]
) -> None:
    manifest, source = _plugin(tmp_path, {"bad<review": {"source": "./commands/review.md"}})

    result = cli_runner.invoke(
        app, ["check", str(tmp_path), str(manifest), str(source), "--output-format", "json-lines", *options]
    )

    assert result.exit_code == 1, result.output
    issues = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    assert [(issue["field"], issue["source_location"]) for issue in issues] == [
        ("commands.bad<review", {"path": str(manifest)})
    ]


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_relative_parent_spellings_share_the_actual_manifest_identity(
    tmp_path: Path, cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch, platform: str | None
) -> None:
    root = tmp_path / "plugin"
    manifest, _source = _plugin(root, {"bad<review": {"source": "./commands/review.md"}})
    monkeypatch.chdir(tmp_path)
    args = [
        "check",
        "plugin",
        "plugin/commands/..",
        "plugin/.claude-plugin/plugin.json",
        "plugin/commands/../commands/review.md",
        "--output-format",
        "json-lines",
    ]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 1, result.output
    issues = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    assert [(issue["field"], issue["source_location"]) for issue in issues] == [
        ("commands.bad<review", {"path": str(manifest.relative_to(tmp_path))})
    ]


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_identical_keys_in_separate_plugins_remain_separate_findings(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    manifests = [
        _plugin(tmp_path / name, {"bad<review": {"source": "./commands/review.md"}})[0] for name in ("one", "two")
    ]
    args = ["check", *(str(manifest.parent.parent) for manifest in manifests), "--output-format", "json-lines"]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 1, result.output
    issues = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    assert len(issues) == 2, issues
    assert {issue["source_location"]["path"] for issue in issues} == {str(manifest) for manifest in manifests}


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_symlink_plugin_alias_preserves_its_installed_lexical_identity(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    root = tmp_path / "original"
    manifest, _source = _plugin(root, {"bad<review": {"source": "./commands/review.md"}})
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    args = ["check", str(root), str(alias), "--output-format", "json-lines"]
    if platform:
        args.extend(["--platform", platform])

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 1, result.output
    issues = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["code"] == "CC002"]
    assert len(issues) == 2, issues
    assert {issue["source_location"]["path"] for issue in issues} == {
        str(manifest),
        str(alias / ".claude-plugin" / "plugin.json"),
    }


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("kind", ["skill", "agent"])
@pytest.mark.parametrize("target_kind", ["root", "manifest", "source", "commands-filter"])
def test_source_with_another_registered_role_still_checks_its_command_map_name(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, kind: str, target_kind: str
) -> None:
    relative = "skills/review/SKILL.md" if kind == "skill" else "agents/review.md"
    manifest, _unused_source = _plugin(tmp_path, {"bad<review": {"source": f"./{relative}"}})
    source = tmp_path / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "---\nname: review\ndescription: Review changes.\n"
        + ("paths: 42\n" if kind == "skill" else "")
        + "---\nReview changes.\n"
    )
    data = json.loads(manifest.read_text())
    data["skills" if kind == "skill" else "agents"] = "./skills/review" if kind == "skill" else "./agents/review.md"
    manifest.write_text(json.dumps(data))
    load_plugin_json.cache_clear()

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, target_kind, platform)

    assert exit_code == 1, findings
    issues = [issue for issue in findings if issue["code"] == "CC002"]
    assert [(issue["field"], issue["source_location"]) for issue in issues] == [
        ("commands.bad<review", {"path": str(manifest)})
    ]
    if kind == "skill" and target_kind == "source":
        assert any(issue["code"] == "CC001" and issue["field"] == "paths" for issue in findings)
        assert not any(issue["code"] == "CC004" and issue["field"] == "paths" for issue in findings)


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_map_name_is_checked_when_agent_frontmatter_is_missing(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    manifest, _unused_source = _plugin(tmp_path, {"bad<review": {"source": "./agents/review.md"}})
    source = tmp_path / "agents" / "review.md"
    source.parent.mkdir()
    source.write_text("Review changes.\n")
    data = json.loads(manifest.read_text())
    data["agents"] = "./agents/review.md"
    manifest.write_text(json.dumps(data))
    load_plugin_json.cache_clear()

    exit_code, findings = _check(cli_runner, tmp_path, manifest, source, "source", platform)

    assert exit_code == 1
    assert any(issue["code"] == "FM003" for issue in findings)
    assert [(issue["field"], issue["source_location"]) for issue in findings if issue["code"] == "CC002"] == [
        ("commands.bad<review", {"path": str(manifest)})
    ]


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("kind", ["skill", "agent"])
def test_direct_source_only_checks_its_own_command_registrations(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, kind: str
) -> None:
    relative = "skills/review/SKILL.md" if kind == "skill" else "agents/review.md"
    manifest, other_source = _plugin(
        tmp_path,
        {
            "matching<review": {"source": f"./{relative}"},
            "other<review": {"source": "./commands/review.md"},
            "inline": {"content": "!`echo bad\x01value`"},
        },
    )
    source = tmp_path / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("---\nname: review\ndescription: Review changes.\n---\nReview changes.\n")
    data = json.loads(manifest.read_text())
    data["skills" if kind == "skill" else "agents"] = "./skills/review" if kind == "skill" else "./agents/review.md"
    manifest.write_text(json.dumps(data))
    load_plugin_json.cache_clear()

    source_exit, source_findings = _check(cli_runner, tmp_path, manifest, source, "source", platform)
    root_exit, root_findings = _check(cli_runner, tmp_path, manifest, other_source, "root", platform)

    assert source_exit == root_exit == 1
    assert [issue["field"] for issue in source_findings if issue["code"] == "CC002"] == ["commands.matching<review"]
    assert not any(issue["code"] == "CB001" for issue in source_findings)
    assert {issue["field"] for issue in root_findings if issue["code"] == "CC002"} == {
        "commands.matching<review",
        "commands.other<review",
    }
    assert any(issue["code"] == "CB001" for issue in root_findings)
