"""Regression probes for the documented local Claude skill runtime profile."""

from __future__ import annotations

from pathlib import Path

import pytest

from skilllint.models import ValidationIssue
from skilllint.validators.content import DescriptionValidator
from skilllint.validators.frontmatter import FrontmatterValidator, NameFormatValidator


def _skill(tmp_path: Path, fields: str, *, folder: str = "example", body: str = "Follow these instructions.") -> Path:
    path = tmp_path / ".claude" / "skills" / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{fields}\n---\n\n{body}\n", encoding="utf-8")
    return path


def _issues(path: Path) -> list[ValidationIssue]:
    result = FrontmatterValidator(platform="claude-code").validate(path)
    return [*result.errors, *result.warnings, *result.info]


@pytest.mark.parametrize("fields", ["", "description: Review changes", "name: different-command", "name: Review Code"])
def test_claude_optional_metadata_and_name_aliases_are_not_packaging_errors(tmp_path: Path, fields: str) -> None:
    path = _skill(tmp_path, fields)
    assert _issues(path) == []


def test_claude_description_acceptance_and_default_listing_truncation_are_separate(tmp_path: Path) -> None:
    path = _skill(tmp_path, "description: " + "x" * 1200)
    assert _issues(path) == []
    assert DescriptionValidator(platform="claude-code").validate(path).warnings == []
    path = _skill(tmp_path, "description: " + "x" * 1000 + "\nwhen_to_use: " + "y" * 537)
    issues = _issues(path)
    assert [(issue.code, issue.severity) for issue in issues] == [("CC005", "warning")]
    assert "skillListingMaxDescChars" in issues[0].message


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("effort", "bananas"),
        ("shell", "fish"),
        ("background", "bananas"),
        ("paths", "42"),
        ("arguments", "42"),
        ("metadata", "banana"),
        ("allowed-tools", "42"),
        ("disallowed-tools", "42"),
        ("compatibility", "x" * 501),
    ],
)
def test_claude_malformed_ignored_fields_are_diagnosed(tmp_path: Path, field: str, value: str) -> None:
    path = _skill(tmp_path, f"{field}: {value}")
    issues = _issues(path)
    assert any(issue.code == "CC001" and issue.field == field for issue in issues)
    assert all(issue.severity != "error" for issue in issues)


@pytest.mark.parametrize("value", ["yes", "NO", "on", "OFF", "1", "0", "true", "false"])
def test_claude_documented_boolean_spellings_are_accepted(tmp_path: Path, value: str) -> None:
    path = _skill(tmp_path, f"disable-model-invocation: {value}\nuser-invocable: {value}")
    assert _issues(path) == []


def test_claude_accepted_alias_and_yaml_tool_lists_are_never_portable_autofixed(tmp_path: Path) -> None:
    path = _skill(
        tmp_path,
        "name: My Alias\nallowed-tools: [Read, Grep]\ndisallowed-tools: [Write]\nmetadata:\n  catalog: personal",
    )
    original = path.read_bytes()
    assert _issues(path) == []
    assert FrontmatterValidator(platform="claude-code").fix(path) == []
    assert NameFormatValidator(platform="claude-code").fix(path) == []
    assert path.read_bytes() == original
    assert any(issue.code == "FM010" for issue in FrontmatterValidator().validate(path).errors)


@pytest.mark.parametrize("folder", ["synced", "Synced", "anthropic-skills", "anthropic-skills:pdf"])
def test_local_reserved_names_are_loading_errors(tmp_path: Path, folder: str) -> None:
    issues = _issues(_skill(tmp_path, "", folder=folder))
    assert any(issue.code == "CC002" and issue.severity == "error" for issue in issues)


@pytest.mark.parametrize(
    "name", ["review\u200b", "review\ue000", "review\u0378", "review  code", "review<code>", "a" * 257]
)
def test_refused_frontmatter_names_warn_about_fallback(tmp_path: Path, name: str) -> None:
    path = _skill(tmp_path, f'name: "{name}"')
    issues = _issues(path)
    assert [(issue.code, issue.severity) for issue in issues] == [("CC002", "warning")]
    assert "fallback" in issues[0].message


def test_plugin_namespaced_names_and_sanitized_folders_preserve_source_semantics(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name":"example"}')
    path = plugin / "skills" / "review<code>" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: example:Review Code\n---\nReview changes.\n")
    issues = _issues(path)
    assert [(issue.code, issue.severity) for issue in issues] == [("CC002", "warning")]
    assert "hyphens" in issues[0].message


def test_ignored_spelling_and_nested_configuration_have_actionable_diagnostics(tmp_path: Path) -> None:
    path = _skill(tmp_path, "disable_model_invocation: true\nmetadata:\n  paths: src/**")
    issues = _issues(path)
    assert {issue.code for issue in issues} == {"CC004", "CC007"}
    assert any("disable-model-invocation" in issue.message for issue in issues)


def test_agent_and_background_only_have_effect_in_fork_context(tmp_path: Path) -> None:
    path = _skill(tmp_path, "agent: Explore\nbackground: false")
    assert {issue.field for issue in _issues(path) if issue.code == "CC003"} == {"agent", "background"}
    path = _skill(tmp_path, "context: fork\nagent: Explore\nbackground: false\neffort: xhigh\nmodel: claude-opus-5-5")
    assert _issues(path) == []


@pytest.mark.parametrize(
    "pattern", ["photos [2024/**", "{a,b,c,d,e,f,g,h,i,j,k}/{a,b,c,d,e,f,g,h,i,j,k}/{a,b,c,d,e,f,g,h,i,j,k}/**"]
)
def test_path_patterns_that_cannot_apply_are_diagnosed(tmp_path: Path, pattern: str) -> None:
    path = _skill(tmp_path, f'paths: "{pattern}"')
    assert any(issue.code == "CC006" for issue in _issues(path))


def test_path_patterns_support_documented_braces_lists_and_escaped_brackets(tmp_path: Path) -> None:
    path = _skill(tmp_path, "paths:\n  - 'src/**/*.{ts,tsx}'\n  - 'photos \\[2024/**'\n  - '[abc]/*.md'")
    assert _issues(path) == []
    path = _skill(tmp_path, "paths: 'src/**/*.{ts,tsx}, tests/**'")
    assert _issues(path) == []


def test_path_expansion_budget_is_shared_and_counts_expanded_bytes(tmp_path: Path) -> None:
    thousand = "{a,b,c,d,e,f,g,h,i,j}/{a,b,c,d,e,f,g,h,i,j}/{a,b,c,d,e,f,g,h,i,j}/**"
    path = _skill(tmp_path, f'paths: ["{thousand}", "{{a,b}}/**"]')
    assert any(issue.code == "CC006" and "budget" in issue.message for issue in _issues(path))
    path = _skill(tmp_path, 'paths: "' + "a" * 5000 + thousand + '"')
    assert any(issue.code == "CC006" and "budget" in issue.message for issue in _issues(path))


def test_missing_frontmatter_loads_body_and_malformed_yaml_warns_lost_metadata(tmp_path: Path) -> None:
    path = _skill(tmp_path, "")
    path.write_text("Follow these instructions.\n")
    assert _issues(path) == []
    path.write_text("---\ndescription: [\n---\nFollow these instructions.\n")
    issues = _issues(path)
    assert [(issue.code, issue.severity) for issue in issues] == [("CC001", "warning")]
    assert "no fields" in issues[0].message


def test_public_claude_cli_uses_runtime_profile(tmp_path: Path, cli_runner) -> None:
    from skilllint.plugin_validator import app

    path = _skill(tmp_path, "name: My Alias\nallowed-tools: [Read, Grep]\ndescription: " + "x" * 1200)
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 0, result.stdout
    assert "FM010" not in result.stdout
    assert "FM007" not in result.stdout
    assert "FM005" not in result.stdout


def test_public_claude_cli_emits_new_field_and_loading_diagnostics(tmp_path: Path, cli_runner) -> None:
    import json

    from skilllint.plugin_validator import app

    path = _skill(tmp_path, "shell: fish\neffort: bananas", folder="synced")
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 1
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert {finding["code"] for finding in findings} >= {"CC001", "CC002"}
    assert {finding["platform"] for finding in findings} == {"claude-code"}


@pytest.mark.parametrize("fields", ["1: true", "true: ignored", "? [a, b]\n: ignored", r'paths: "\uD800"'])
def test_public_cli_handles_invalid_mapping_keys_and_unicode_without_crashing(
    tmp_path: Path, cli_runner, fields: str
) -> None:
    import json

    from skilllint.plugin_validator import app

    path = _skill(tmp_path, fields)
    result = cli_runner.invoke(app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(path)])
    assert result.exit_code == 0, result.stdout
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(finding["code"] == "CC001" for finding in findings)
    assert "Traceback" not in result.stdout


def test_claude_fix_retains_safe_yaml_syntax_repair(tmp_path: Path, cli_runner) -> None:
    import json

    from skilllint.plugin_validator import app

    path = _skill(tmp_path, "name: Alias\ndescription: Use when: testing syntax\nallowed-tools: [Read, Grep]")
    result = cli_runner.invoke(app, ["check", "--fix", "--json", str(path)])
    # Unfiltered still reports the separate AgentSkills name constraint, but
    # that must not authorize renaming a valid Claude alias.
    assert result.exit_code == 1, result.stdout
    response = json.loads(result.stdout)
    assert any("FM009" in fix["codes"] for fix in response["fixes"])
    content = path.read_text()
    assert "name: Alias" in content
    assert "allowed-tools: [Read, Grep]" in content
    assert 'description: "Use when: testing syntax"' in content
    assert not _issues(path)


@pytest.mark.parametrize("metadata", ["  updated: 2026-12-06", "  1: enabled", "  nested:\n    2: 2026-12-06"])
def test_claude_metadata_validates_only_its_free_form_yaml_map_shape(tmp_path: Path, metadata: str) -> None:
    path = _skill(tmp_path, "metadata:\n" + metadata)
    assert _issues(path) == []


def test_fix_removes_refused_local_folder_character_but_preserves_valid_alias(tmp_path: Path) -> None:
    path = _skill(tmp_path, "name: My Accepted Alias\nallowed-tools: [Read, Grep]", folder="Bad\u200b--Name")
    original = path.read_bytes()
    fixer = NameFormatValidator(platform="claude-code")
    assert any(issue.code == "CC002" and issue.field == "directory" for issue in _issues(path))
    assert fixer.fix(path) == ["Renamed directory to 'Bad--Name'"]
    relocated = fixer.relocated_path()
    assert relocated == path.parent.with_name("Bad--Name") / "SKILL.md"
    assert relocated.read_bytes() == original
    assert not path.exists()


def test_claude_folder_fix_stays_read_only_for_unknown_sources_plugins_and_collisions(tmp_path: Path) -> None:
    path = _skill(tmp_path, "name: accepted", folder="bad\u200b-name")
    path.parent.with_name("bad-name").mkdir()
    assert NameFormatValidator(platform="claude-code").fix(path) == []
    assert path.is_file()
    unknown = tmp_path / "unknown\u200b-folder" / "SKILL.md"
    unknown.parent.mkdir()
    unknown.write_text("---\nname: accepted\n---\nBody.\n")
    assert NameFormatValidator(platform="claude-code").fix(unknown) == []
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin/plugin.json").write_text('{"name":"example"}')
    assert NameFormatValidator(platform="claude-code").fix(path) == []


def test_public_fix_repairs_known_local_folder_without_rewriting_accepted_alias(tmp_path: Path, cli_runner) -> None:
    import json

    from skilllint.plugin_validator import app

    path = _skill(tmp_path, "name: My Accepted Alias\nallowed-tools: [Read, Grep]", folder="bad\u200b-name")
    original = path.read_bytes()
    result = cli_runner.invoke(app, ["check", "--fix", "--json", str(path)])
    # A portable name error remains, correctly separate from the repaired
    # Claude loading defect; it must not authorize rewriting the valid alias.
    assert result.exit_code == 1
    response = json.loads(result.stdout)
    relocated = path.parent.with_name("bad-name") / "SKILL.md"
    assert relocated.read_bytes() == original
    assert not path.exists()
    assert any("CC002" in fix["codes"] and fix["path"] == str(relocated) for fix in response["fixes"])
