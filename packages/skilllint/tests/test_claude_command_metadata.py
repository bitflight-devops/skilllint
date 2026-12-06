"""Claude command files use optional skill metadata, except name and paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.models import ValidationIssue
from skilllint.plugin_validator import app
from skilllint.validators.frontmatter import FrontmatterValidator, NameFormatValidator


def _command(tmp_path: Path, content: str) -> Path:
    path = tmp_path / ".claude" / "commands" / "Review Changes.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _issues(path: Path) -> list[ValidationIssue]:
    result = FrontmatterValidator().validate(path)
    return [*result.errors, *result.warnings, *result.info]


@pytest.mark.parametrize(
    "content",
    [
        "Review the changes.\n",
        "---\n---\nReview the changes.\n",
        (
            "---\nallowed-tools: [Read, Grep]\ndisallowed-tools: [Write]\n"
            "arguments: [target]\neffort: xhigh\nuser-invocable: 'yes'\n---\nReview $target.\n"
        ),
    ],
)
def test_commands_accept_optional_metadata_and_documented_tool_lists(tmp_path: Path, content: str) -> None:
    path = _command(tmp_path, content)
    assert _issues(path) == []


@pytest.mark.parametrize("field", ["name", "paths"])
def test_command_skill_only_fields_are_ignored_with_actionable_advisory(tmp_path: Path, field: str) -> None:
    path = _command(tmp_path, f"---\n{field}: {{arbitrary: [42]}}\n---\nReview changes.\n")
    issues = _issues(path)
    assert [(issue.code, issue.field, issue.severity) for issue in issues] == [("CC004", field, "warning")]
    assert issues[0].platform == "claude-code"
    assert "ignores" in issues[0].message
    assert NameFormatValidator().validate(path).passed
    assert NameFormatValidator().validate(path).errors == []


@pytest.mark.parametrize("fields", ["effort: impossible", "arguments: 42", "metadata: banana", "shell: fish"])
def test_command_invalid_optional_metadata_warns_in_claude_scope(tmp_path: Path, fields: str) -> None:
    path = _command(tmp_path, f"---\n{fields}\n---\nReview changes.\n")
    issues = _issues(path)
    assert [(issue.code, issue.severity) for issue in issues] == [("CC001", "warning")]
    assert issues[0].platform == "claude-code"


@pytest.mark.parametrize("content", ["---\ndescription: [\n---\nReview changes.\n", "---\neffort: high\n"])
def test_command_broken_yaml_warns_without_claiming_body_cannot_load(tmp_path: Path, content: str) -> None:
    issues = _issues(_command(tmp_path, content))
    assert [(issue.code, issue.severity) for issue in issues] == [("CC001", "warning")]
    assert issues[0].platform == "claude-code"


def test_command_inactive_fork_fields_and_listing_cap_use_native_checks(tmp_path: Path) -> None:
    path = _command(tmp_path, "---\nagent: Explore\nbackground: false\nwhen_to_use: " + "x" * 1537 + "\n---\nReview.\n")
    assert {(issue.code, issue.field) for issue in _issues(path)} == {
        ("CC003", "agent"),
        ("CC003", "background"),
        ("CC005", "description"),
    }


def test_command_fix_preserves_accepted_and_ignored_authored_metadata(tmp_path: Path) -> None:
    content = (
        "---\nname: My Ignored Alias\npaths: ['src/[']\n"
        "description: |\n  Review changes\n  when asked.\n"
        "allowed-tools: [Read, Grep]\ndisallowed-tools: [Write]\n"
        "metadata: {catalog: 42}\n---\n\nReview the changes.\n"
    )
    path = _command(tmp_path, content)
    assert FrontmatterValidator().fix(path) == []
    assert NameFormatValidator().fix(path) == []
    assert path.read_text(encoding="utf-8") == content


def test_command_fix_repairs_colon_syntax_without_rewriting_other_fields(tmp_path: Path) -> None:
    path = _command(
        tmp_path,
        "---\nname: My Ignored Alias\nallowed-tools: [Read, Grep]\n"
        "description: Note: review changes\n---\n\nReview the changes.\n",
    )
    validator = FrontmatterValidator()
    assert validator.fix(path) == ["Quoted description value containing unquoted colon"]
    fixed = path.read_text(encoding="utf-8")
    assert 'description: "Note: review changes"' in fixed
    assert "name: My Ignored Alias\nallowed-tools: [Read, Grep]\n" in fixed
    assert fixed.endswith("---\n\nReview the changes.\n")
    assert validator.fix(path) == []
    assert path.read_text(encoding="utf-8") == fixed


@pytest.mark.parametrize("options", [[], ["--platform", "claude-code"]])
def test_public_command_metadata_preserves_lists_and_reports_ignored_fields(tmp_path: Path, options: list[str]) -> None:
    source = "---\nname: My Ignored Alias\npaths: ['src/[']\nallowed-tools: [Read, Grep]\n---\nReview changes.\n"
    path = _command(tmp_path, source)
    # Explicit harness checks are read-only; unfiltered checks support fixing.
    fix_options = [] if options else ["--fix"]
    result = CliRunner().invoke(app, ["check", *options, *fix_options, "--output-format", "json-lines", str(path)])

    assert result.exit_code == 0, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert {(issue["code"], issue["field"], issue["platform"]) for issue in findings} == {
        ("CC004", "name", "claude-code"),
        ("CC004", "paths", "claude-code"),
    }
    assert path.read_text(encoding="utf-8") == source
