"""Public frontmatter boundaries preserve YAML scalars and end-of-file headers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.plugin_validator import app
from skilllint.token_counter import TOKEN_ERROR_THRESHOLD


def test_indented_marker_inside_scalar_does_not_hide_later_metadata(tmp_path: Path) -> None:
    target = tmp_path / "demo/SKILL.md"
    target.parent.mkdir()
    target.write_text("---\ndescription: |\n  ---\nname: anthropic-skills\n---\nBody\n")

    result = CliRunner().invoke(
        app, ["check", str(target), "--platform", "claude-code", "--output-format", "json-lines"]
    )

    assert result.exit_code == 1, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    reserved = next(issue for issue in findings if issue["code"] == "CC002")
    assert reserved["platform"] == "claude-code"
    assert reserved["source_location"]["start"]["line"] == 4


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
def test_eof_closing_marker_keeps_present_portable_metadata(tmp_path: Path, platform: str | None) -> None:
    target = tmp_path / "demo/SKILL.md"
    target.parent.mkdir()
    target.write_text("---\nname: demo\ndescription: Use when testing metadata at EOF.\n---")
    args = ["check", str(target), "--output-format", "json-lines"]
    if platform is not None:
        args.extend(["--platform", platform])

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0, result.output
    assert "AS001" not in result.stdout
    assert "FM003" not in result.stdout


def test_fix_repairs_colon_at_eof_without_rewriting_accepted_claude_fields(tmp_path: Path) -> None:
    target = tmp_path / "demo/SKILL.md"
    target.parent.mkdir()
    source = "---\nname: Alias\ndescription: Use when: repairing EOF\nallowed-tools: [Read, Write]\n---"
    target.write_text(source)

    result = CliRunner().invoke(app, ["check", str(target), "--fix", "--json"])

    assert result.exit_code == 1, result.output  # Remaining portable name/list constraints are read-only.
    response = json.loads(result.stdout)
    assert any("FM009" in fix["codes"] for fix in response["fixes"])
    fixed = target.read_text()
    assert fixed != source
    assert "description: Use when:" not in fixed
    assert "name: Alias\n" in fixed
    assert "allowed-tools: [Read, Write]\n" in fixed
    assert fixed.endswith("\n---")

    repeated = CliRunner().invoke(app, ["check", str(target), "--fix", "--json"])
    assert json.loads(repeated.stdout)["fixes"] == []
    assert target.read_text() == fixed


@pytest.mark.parametrize("ending", ["", "\n"])
@pytest.mark.parametrize("tokens_only", [False, True])
def test_metadata_only_skill_has_no_body_tokens(tmp_path: Path, ending: str, tokens_only: bool) -> None:
    target = tmp_path / "demo/SKILL.md"
    target.parent.mkdir()
    description = "word " * (TOKEN_ERROR_THRESHOLD + 1)
    target.write_text(f"---\nname: demo\ndescription: {description}\n---" + ending)
    options = ["--tokens-only"] if tokens_only else ["--platform", "claude-code", "--output-format", "json-lines"]

    result = CliRunner().invoke(app, ["check", str(target), *options])

    assert result.exit_code == 0, result.output
    if tokens_only:
        assert result.stdout.strip() == "0"
    else:
        findings = [json.loads(line) for line in result.stdout.splitlines()]
        assert not any(issue["code"] in {"SK006", "SK007"} for issue in findings)
