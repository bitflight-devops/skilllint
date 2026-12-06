"""Claude commands take their effective names from files or manifest map keys."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.plugin_manifest import load_plugin_json
from skilllint.plugin_validator import app


def _write(root: Path, relative: str, content: str = "Review changes.\n") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _manifest(root: Path, commands: dict[str, object] | None = None) -> None:
    data: dict[str, object] = {"name": "demo"}
    if commands is not None:
        data["commands"] = commands
    _write(root, ".claude-plugin/plugin.json", json.dumps(data))
    load_plugin_json.cache_clear()


def _check(path: Path, options: list[str]) -> tuple[int, list[dict]]:
    result = CliRunner().invoke(app, ["check", *options, "--output-format", "json-lines", str(path)])
    assert result.exit_code in {0, 1}, result.output
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
@pytest.mark.parametrize(
    "relative",
    [
        "bad<name.md",
        "ops/review\u200b.md",
        "bad<folder/review.md",
        "ops/ review/review.md",
        "anthropic-skills.md",
        "ops/anthropic-skills/review.md",
        "anthropic-skills/commands/review.md",
        "anthropic-skills:review.md",
    ],
)
def test_refused_or_reserved_local_command_names_are_loading_errors(
    tmp_path: Path, options: list[str], relative: str
) -> None:
    path = _write(tmp_path, f".claude/commands/{relative}")

    exit_code, findings = _check(path, options)

    assert exit_code == 1
    assert any(
        issue["code"] == "CC002" and issue["severity"] == "error" and issue["platform"] == "claude-code"
        for issue in findings
    ), findings


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
@pytest.mark.parametrize("relative", ["commands/bad<name.md", "commands/bad<folder/review.md"])
def test_plugin_command_names_are_refused_instead_of_skill_folder_sanitization(
    tmp_path: Path, options: list[str], relative: str
) -> None:
    _manifest(tmp_path)
    path = _write(tmp_path, relative)

    exit_code, findings = _check(path, options)

    assert exit_code == 1
    assert any(issue["code"] == "CC002" and issue["severity"] == "error" for issue in findings), findings


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
@pytest.mark.parametrize("relative", ["synced.md", "Review Code.md", "ops/review_changes.md"])
def test_accepted_command_names_do_not_inherit_skill_packaging_constraints(
    tmp_path: Path, options: list[str], relative: str
) -> None:
    path = _write(tmp_path, f".claude/commands/{relative}", "---\nname: Bad<Ignored Alias\n---\nReview changes.\n")

    exit_code, findings = _check(path, options)

    assert exit_code == 0
    assert not any(issue["code"] in {"CC002", "FM010"} for issue in findings), findings


@pytest.mark.parametrize("name_length", [256, 257])
def test_nested_command_names_use_the_sourced_runtime_length_limit(tmp_path: Path, name_length: int) -> None:
    # errors.md limits a command name to 256 characters; nesting makes that
    # boundary representable without exceeding the filesystem's filename limit.
    relative = "a" * 128 + "/" + "b" * (name_length - 129) + ".md"
    path = _write(tmp_path, f".claude/commands/{relative}")

    exit_code, findings = _check(path, ["--platform", "claude-code"])

    assert exit_code == (1 if name_length > 256 else 0)
    assert any(issue["code"] == "CC002" for issue in findings) == (name_length > 256)


def test_command_filename_errors_do_not_trigger_automatic_renames(tmp_path: Path) -> None:
    path = _write(tmp_path, ".claude/commands/bad<name.md")
    content = path.read_bytes()

    exit_code, findings = _check(path, ["--fix"])

    assert exit_code == 1
    assert any(issue["code"] == "CC002" for issue in findings)
    assert path.read_bytes() == content
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_manifest_map_key_replaces_source_filename_for_command_naming(tmp_path: Path, options: list[str]) -> None:
    _manifest(tmp_path, {"safe-review": {"source": "./custom/bad<filename.md"}})
    path = _write(tmp_path, "custom/bad<filename.md")

    exit_code, findings = _check(path, options)

    assert exit_code == 0
    assert not any(issue["code"] == "CC002" for issue in findings), findings


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_manifest_map_key_is_checked_instead_of_safe_source_filename(tmp_path: Path, options: list[str]) -> None:
    _manifest(tmp_path, {"bad<review": {"source": "./custom/review.md"}})
    path = _write(tmp_path, "custom/review.md")

    exit_code, findings = _check(path, options)

    assert exit_code == 1
    assert any(issue["code"] == "CC002" and issue["severity"] == "error" for issue in findings), findings


def test_multiple_manifest_names_for_one_source_each_keep_their_own_load_result(tmp_path: Path) -> None:
    _manifest(
        tmp_path, {"safe-review": {"source": "./custom/review.md"}, "bad<review": {"source": "./custom/review.md"}}
    )
    path = _write(tmp_path, "custom/review.md")

    exit_code, findings = _check(path, ["--platform", "claude-code"])

    assert exit_code == 1
    refused = [issue for issue in findings if issue["code"] == "CC002"]
    assert len(refused) == 1
    assert "bad<review" in refused[0]["message"]


@pytest.mark.parametrize("platform", ["codex", "cursor"])
def test_command_name_diagnostics_do_not_leak_to_other_harnesses(tmp_path: Path, platform: str) -> None:
    path = _write(tmp_path, ".claude/commands/bad<name.md")

    _exit_code, findings = _check(path, ["--platform", platform])

    assert not any(issue["code"] == "CC002" for issue in findings), findings


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
@pytest.mark.parametrize(
    "relative",
    [
        "commands/bad<ancestor/repo/review.md",
        "commands/bad<ancestor/repo/commands/review.md",
        "commands/" + "a" * 128 + "/" + "b" * 128 + "/repo/review.md",
        "commands/" + "a" * 128 + "/" + "b" * 128 + "/repo/commands/review.md",
    ],
)
def test_bare_command_paths_do_not_infer_a_namespace_from_arbitrary_ancestors(
    tmp_path: Path, options: list[str], relative: str
) -> None:
    path = _write(tmp_path, relative)

    exit_code, findings = _check(path, options)

    assert exit_code == 0
    assert not any(issue["code"] == "CC002" for issue in findings), findings


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_bare_command_basename_remains_checkable_without_a_namespace_root(tmp_path: Path, options: list[str]) -> None:
    path = _write(tmp_path, "commands/repo/commands/bad<name.md")

    exit_code, findings = _check(path, options)

    assert exit_code == 1
    assert any(issue["code"] == "CC002" and issue["severity"] == "error" for issue in findings), findings


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
@pytest.mark.parametrize("plugin", [False, True])
def test_anchored_command_roots_preserve_nested_refused_folders(
    tmp_path: Path, options: list[str], *, plugin: bool
) -> None:
    if plugin:
        _manifest(tmp_path)
    prefix = "commands" if plugin else ".claude/commands"
    path = _write(tmp_path, f"{prefix}/bad<folder/commands/review.md")

    exit_code, findings = _check(path, options)

    assert exit_code == 1
    assert any(issue["code"] == "CC002" and issue["severity"] == "error" for issue in findings), findings
