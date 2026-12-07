"""Manifest command bodies and grants retain their authored JSON ownership."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_manifest import load_plugin_json
from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from typer.testing import CliRunner


def _manifest(root: Path, commands: dict[str, object]) -> Path:
    path = root / ".claude-plugin" / "plugin.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"name": "review-tools", "commands": commands}, indent=2) + "\n", encoding="utf-8")
    load_plugin_json.cache_clear()
    return path


def _check(cli_runner: CliRunner, path: Path, platform: str | None, *, fix: bool = False) -> tuple[int, list[dict]]:
    args = ["check", "--output-format", "json-lines", str(path)]
    if platform:
        args.extend(["--platform", platform])
    if fix:
        args.append("--fix")
    result = cli_runner.invoke(app, args)
    assert result.exit_code in {0, 1}, result.output
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest"])
@pytest.mark.parametrize(
    ("name", "entry", "code", "field", "exit_code"),
    [
        ("bad<name", {"content": "Review changes."}, "CC002", "commands.bad<name", 1),
        ("review", {"content": "!`echo bad\x01value`"}, "CB001", "commands.review.content", 1),
        (
            "review",
            {"content": "Review changes.", "allowedTools": ["WebSearch(example.com)"]},
            "CB002",
            "commands.review.allowedTools",
            0,
        ),
    ],
)
def test_manifest_command_diagnostics_have_claude_and_json_ownership(
    tmp_path: Path,
    cli_runner: CliRunner,
    platform: str | None,
    target: str,
    name: str,
    entry: dict[str, object],
    code: str,
    field: str,
    exit_code: int,
) -> None:
    manifest = _manifest(tmp_path, {name: entry})

    actual_exit, findings = _check(cli_runner, tmp_path if target == "root" else manifest, platform)

    issues = [issue for issue in findings if issue["code"] == code]
    assert actual_exit == exit_code
    assert len(issues) == 1, findings
    assert issues[0]["field"] == field
    assert issues[0]["platform"] == "claude-code"
    # Decoded inline-body offsets are not offsets into the authored JSON.
    assert issues[0]["source_location"] == {"path": str(manifest)}
    assert "line" not in issues[0]


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
def test_inline_command_checks_never_execute_content_or_rewrite_json(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    sentinel = tmp_path / "never-execute"
    manifest = _manifest(
        tmp_path,
        {
            "bad<name": {
                "content": f"!`touch {sentinel}; echo bad\x01value`",
                "allowedTools": ["Write(src/**)"],
                "description": "Retain this description.",
                "argumentHint": "[path]",
                "model": "inherit",
            }
        },
    )
    original = manifest.read_bytes()

    exit_code, findings = _check(cli_runner, tmp_path, platform, fix=platform is None)

    assert manifest.read_bytes() == original
    assert not sentinel.exists()
    if platform in {"codex", "cursor"}:
        assert exit_code == 0
        assert findings == []
    else:
        assert exit_code == 1
        assert sorted(issue["code"] for issue in findings) == ["CB001", "CB002", "CC002"]
        assert all(issue["platform"] == "claude-code" for issue in findings)


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest"])
def test_map_tools_are_checked_independently_of_file_frontmatter(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target: str
) -> None:
    source = tmp_path / "cmd.md"
    source.write_text("---\nallowed-tools: Read\n---\nReview changes.\n", encoding="utf-8")
    manifest = _manifest(tmp_path, {"review": {"source": "./cmd.md", "allowedTools": ["WebSearch(example.com)"]}})
    original_source = source.read_bytes()

    exit_code, findings = _check(cli_runner, tmp_path if target == "root" else manifest, platform)

    assert exit_code == 0
    issues = [issue for issue in findings if issue["code"] == "CB002"]
    assert len(issues) == 1, findings
    assert issues[0]["field"] == "commands.review.allowedTools"
    assert issues[0]["source_location"] == {"path": str(manifest)}
    assert issues[0]["platform"] == "claude-code"
    assert source.read_bytes() == original_source


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_inline_body_does_not_invent_file_frontmatter_semantics(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    manifest = _manifest(
        tmp_path,
        {
            "review": {
                "content": "---\nallowed-tools: WebSearch(example.com)\nshell: powershell\n---\n!`echo literal\ufeffvalue`",
                "allowedTools": ["Read(src/**)", "Edit(src/**)", "mcp__example__*"],
            },
            "about": {"content": "A plain text \x01 character outside an injected command is not CB001."},
        },
    )

    exit_code, findings = _check(cli_runner, manifest, platform)

    assert exit_code == 0
    assert not any(issue["code"] in {"CB001", "CB002", "CC001", "CC004"} for issue in findings)


@pytest.mark.parametrize("entry", [{"content": 42}, {"content": "Review.", "source": "./cmd.md"}, {}])
def test_invalid_map_payloads_keep_manifest_shape_diagnostics(
    tmp_path: Path, cli_runner: CliRunner, entry: dict[str, object]
) -> None:
    manifest = _manifest(tmp_path, {"review": entry})

    exit_code, findings = _check(cli_runner, manifest, "claude-code")

    assert exit_code == 1
    assert any(issue["code"] == "PL002" for issue in findings)
    assert not any(issue["code"] in {"CB001", "CB002", "CC002"} for issue in findings)


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_multiple_inline_commands_retain_distinct_authored_fields(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    manifest = _manifest(tmp_path, {"one": {"content": "!`echo bad\x01`"}, "two": {"content": "!`echo bad\x01`"}})

    exit_code, findings = _check(cli_runner, tmp_path, platform)

    assert exit_code == 1
    issues = [issue for issue in findings if issue["code"] == "CB001"]
    assert {issue["field"] for issue in issues} == {"commands.one.content", "commands.two.content"}
    assert len(issues) == 2
    assert all(issue["source_location"] == {"path": str(manifest)} for issue in issues)


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("invalid", ["description", "sibling"])
def test_valid_inline_command_is_checked_beside_unrelated_manifest_shape_errors(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, invalid: str
) -> None:
    manifest = _manifest(tmp_path, {"review": {"content": "!`echo bad\x01`"}})
    document = json.loads(manifest.read_text(encoding="utf-8"))
    if invalid == "description":
        document["description"] = 42
    else:
        document["commands"]["invalid"] = {"content": 42}
    manifest.write_text(json.dumps(document), encoding="utf-8")
    load_plugin_json.cache_clear()

    exit_code, findings = _check(cli_runner, manifest, platform)

    assert exit_code == 1
    assert any(issue["code"] == "PL002" for issue in findings)
    issues = [issue for issue in findings if issue["code"] == "CB001"]
    assert len(issues) == 1, findings
    assert issues[0]["field"] == "commands.review.content"
    assert issues[0]["source_location"] == {"path": str(manifest)}


def test_invalid_tool_list_does_not_mask_valid_inline_body_or_name(tmp_path: Path, cli_runner: CliRunner) -> None:
    manifest = _manifest(tmp_path, {"bad<name": {"content": "!`echo bad\x01`", "allowedTools": 42}})

    exit_code, findings = _check(cli_runner, manifest, "claude-code")

    assert exit_code == 1
    assert sorted(issue["code"] for issue in findings) == ["CB001", "CC002", "PL002"]
    assert {issue["field"] for issue in findings} == {
        "commands.bad<name",
        "commands.bad<name.content",
        "commands.bad<name.allowedTools",
    }


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest"])
@pytest.mark.parametrize("prefix", [".claude-plugin/plugin.json", "unrelated.json"])
def test_manifest_command_suppression_uses_actual_json_source(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target: str, prefix: str
) -> None:
    manifest = _manifest(
        tmp_path, {"review": {"content": "!`echo bad\x01`", "allowedTools": ["WebSearch(example.com)"]}}
    )
    (manifest.parent / "validator.json").write_text(json.dumps({"ignore": {prefix: ["CB001"]}}), encoding="utf-8")

    exit_code, findings = _check(cli_runner, tmp_path if target == "root" else manifest, platform)

    if prefix == ".claude-plugin/plugin.json":
        assert exit_code == 0
        assert not any(issue["code"] == "CB001" for issue in findings)
    else:
        assert exit_code == 1
        assert len([issue for issue in findings if issue["code"] == "CB001"]) == 1
    assert len([issue for issue in findings if issue["code"] == "CB002"]) == 1


def test_fix_preserves_valid_inline_and_file_commands_with_optional_map_metadata(
    tmp_path: Path, cli_runner: CliRunner
) -> None:
    source = tmp_path / "cmd.md"
    source.write_text(
        "---\nname: Ignored Alias\neffort: high\nallowed-tools: [Read, Edit]\n"
        "description: |\n  Review changes carefully.\n---\nReview changes.\n"
    )
    optional = {
        "description": "Review the authored command.",
        "argumentHint": "[file]",
        "model": "inherit",
        "allowedTools": ["Read", "Edit(src/**)"],
        "customField": {"retained": True},
    }
    manifest = _manifest(
        tmp_path, {"inline": {"content": "Review changes.", **optional}, "file": {"source": "./cmd.md", **optional}}
    )
    originals = manifest.read_bytes(), source.read_bytes()

    exit_code, findings = _check(cli_runner, tmp_path, None, fix=True)

    assert exit_code == 0
    assert (manifest.read_bytes(), source.read_bytes()) == originals
    assert not any(issue["code"] in {"CC001", "CB001", "CB002"} for issue in findings)


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest"])
def test_repeated_inline_characters_retain_distinct_logical_body_positions(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target: str
) -> None:
    manifest = _manifest(tmp_path, {"review": {"content": "!`echo a\x01b\x01`"}})

    exit_code, findings = _check(cli_runner, tmp_path if target == "root" else manifest, platform)

    assert exit_code == 1
    issues = [issue for issue in findings if issue["code"] == "CB001"]
    assert len(issues) == 2, findings
    assert len({issue["message"] for issue in issues}) == 2
    assert all("inline body line 1, column" in issue["message"] for issue in issues)
    assert all(issue["source_location"] == {"path": str(manifest)} for issue in issues)


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target", ["root", "manifest"])
@pytest.mark.parametrize("tools", [["Write(src/**)", "Write(src/**)"], ["Write(src/**), Write(src/**)"]])
def test_repeated_manifest_grants_report_one_actionable_pattern(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target: str, tools: list[str]
) -> None:
    manifest = _manifest(tmp_path, {"review": {"content": "Review changes.", "allowedTools": tools}})

    exit_code, findings = _check(cli_runner, tmp_path if target == "root" else manifest, platform)

    assert exit_code == 0
    issues = [issue for issue in findings if issue["code"] == "CB002"]
    assert len(issues) == 1, findings
    assert issues[0]["field"] == "commands.review.allowedTools"
    assert issues[0]["source_location"] == {"path": str(manifest)}


@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_distinct_bad_grants_and_commands_keep_separate_findings(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None
) -> None:
    manifest = _manifest(
        tmp_path,
        {
            "one": {"content": "Review.", "allowedTools": ["Write(src/**)", "WebSearch(example.com)"]},
            "two": {"content": "Review.", "allowedTools": ["Write(src/**)"]},
        },
    )

    exit_code, findings = _check(cli_runner, manifest, platform)

    assert exit_code == 0
    issues = [issue for issue in findings if issue["code"] == "CB002"]
    assert len(issues) == 3, findings
    assert len([issue for issue in issues if issue["field"] == "commands.one.allowedTools"]) == 2
    assert len([issue for issue in issues if issue["field"] == "commands.two.allowedTools"]) == 1
