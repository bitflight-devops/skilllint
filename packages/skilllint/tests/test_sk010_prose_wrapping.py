"""Tests for SK010 (mid-sentence hard-wrapped Markdown prose) and --preset recommended."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given, settings, strategies as st
from typer.testing import CliRunner

from skilllint.file_types import FileType
from skilllint.plugin_validator import MarkdownProseValidator, ValidationPolicy, app
from skilllint.reporting_full import _verified_lines
from skilllint.rules.sk_series import _SK010_MIN_LINE_LENGTH, check_sk010


def _wrapped_paragraph() -> str:
    return (
        "This documentation paragraph intentionally crosses the wrap width without punctuation\n"
        "and continues cleanly on the following line of the same paragraph.\n"
    )


class TestCheckSk010Direct:
    """Direct interface tests for check_sk010."""

    def test_detects_mid_sentence_wrap_with_exact_source_location(self, tmp_path: Path) -> None:
        skill = tmp_path / "SKILL.md"
        content = "---\nname: demo\ndescription: Use when testing wrapped prose.\n---\n\n" + _wrapped_paragraph()
        skill.write_text(content, encoding="utf-8")

        issues = check_sk010(content, skill)

        assert len(issues) == 1
        issue = issues[0]
        assert issue.code == "SK010"
        assert issue.severity == "warning"
        assert issue.source_location is not None
        assert issue.source_location.path == skill
        assert issue.source_location.start is not None
        assert issue.source_location.start.line == 6
        assert issue.source_location.start.column == 1
        lines = _verified_lines(issue.source_location, {})
        assert lines is not None
        assert lines[5].startswith("This documentation paragraph intentionally crosses")

    def test_preserves_form_feed_line_numbers_and_crlf_digest_for_reporting(self, tmp_path: Path) -> None:
        skill = tmp_path / "SKILL.md"
        raw_bytes = (
            b"---\r\nname: demo\r\ndescription: Use when testing.\r\n---\r\n\r\n"
            b"Intro paragraph with form feed\x0cseparator.\r\n\r\n"
            b"Second paragraph with emoji \xf0\x9f\x8e\x89 wraps cleanly without punctuation\r\n"
            b"onto the continuation line in this document.\r\n"
        )
        skill.write_bytes(raw_bytes)
        content = skill.read_text(encoding="utf-8")

        issues = check_sk010(content, skill)

        assert len(issues) == 1
        loc = issues[0].source_location
        assert loc is not None
        assert loc.start is not None
        # Form feed stays single-char non-LF so line 8 matches Path.read_text().split("\n").
        assert loc.start.line == 8
        verified = _verified_lines(loc, {})
        assert verified is not None
        assert verified[loc.start.line - 1].startswith("Second paragraph with emoji")

    def test_unclosed_frontmatter_returns_no_issues(self, tmp_path: Path) -> None:
        skill = tmp_path / "SKILL.md"
        content = "---\nname: demo\n" + _wrapped_paragraph()

        assert check_sk010(content, skill) == []

    @pytest.mark.parametrize(
        "body",
        [
            # Fenced code block (``` and ~~~)
            "```markdown\n" + _wrapped_paragraph() + "```\n",
            "~~~\n" + _wrapped_paragraph() + "~~~\n",
            # Indented code block
            "    This indented code block line is definitely longer than forty five characters\n    continuation\n",
            # GFM table
            "| Column One Header Longer Than Forty Five Chars | Column Two |\n| --- | --- |\n",
            # ATX and Setext headings
            "# This heading line is deliberately longer than forty five characters\nNext sentence.\n",
            "This setext heading line is deliberately longer than forty five chars\n=====\n",
            # Blockquote and list item
            "> This blockquote line is deliberately longer than forty five characters\n> continues here.\n",
            "- This bullet item line is deliberately longer than forty five characters\n  continues here.\n",
            # List item follower
            "Read the setup instructions carefully before running the migration script\n- step one\n",
            # Explicit Markdown hard breaks (two trailing spaces or trailing backslash)
            "This line intentionally uses a two space hard break at the end  \nand continues cleanly.\n",
            "This line intentionally uses a backslash hard break at the end\\\nand continues cleanly.\n",
            # Trailing URL
            "See the specification at https://example.com/some/very/long/documentation/path\nand continue.\n",
            # Short lines below _SK010_MIN_LINE_LENGTH
            "Short first line without period\nand short second line.\n",
            # Sentence punctuation or comma before line break
            "This sentence ends cleanly with a period before the next line.\nAnother sentence follows.\n",
            "This clause ends cleanly with a comma before the next line,\nand continues cleanly.\n",
            # Numbered unfenced code follower
            "references = </Factory/prototypes/SharedAssetBundleExample>\n22        ) {\n",
            # HTML comment
            "<!-- This HTML comment spans more than forty five characters\ncontinues here -->\n",
        ],
    )
    def test_non_prose_and_exempt_constructs_are_ignored(self, tmp_path: Path, body: str) -> None:
        skill = tmp_path / "SKILL.md"
        content = "---\nname: demo\ndescription: Use when testing.\n---\n\n" + body
        assert len("Short first line without period") < _SK010_MIN_LINE_LENGTH
        assert check_sk010(content, skill) == []


class TestCheckSk010Properties:
    """Property-based invariants for check_sk010."""

    @settings(max_examples=40)
    @given(body=st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=0, max_size=300))
    def test_arbitrary_text_never_crashes_and_produces_verified_locations(self, body: str) -> None:
        content = body.replace("\r\n", "\n").replace("\r", "\n")
        with TemporaryDirectory() as directory:
            skill = Path(directory) / "prop.md"
            skill.write_bytes(content.encode("utf-8"))

            issues = check_sk010(content, skill)
            cache: dict[tuple[Path, str], list[str] | None] = {}
            for issue in issues:
                assert issue.code == "SK010"
                assert issue.source_location is not None
                assert _verified_lines(issue.source_location, cache) is not None

    @settings(max_examples=25)
    @given(
        first=st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", min_size=50, max_size=90),
        second=st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", min_size=10, max_size=60),
    )
    def test_fenced_code_never_emits_sk010(self, first: str, second: str) -> None:
        skill = Path("fenced.md")
        content = f"---\nname: demo\ndescription: Use when testing.\n---\n\n```\n{first}\n{second}\n```\n"
        assert check_sk010(content, skill) == []


class TestMarkdownProseValidatorAndPresetCli:
    """Integration tests for MarkdownProseValidator, --preset, and ignore scoping."""

    def test_default_scan_emits_zero_sk010_and_recommended_enables_it(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "skills" / "demo"
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing wrapped markdown prose.\n---\n\n" + _wrapped_paragraph(),
            encoding="utf-8",
        )
        (refs_dir / "guide.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        default_res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])
        assert default_res.exit_code == 0, default_res.output
        assert "SK010" not in default_res.stdout

        rec_res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(tmp_path)]
        )
        assert rec_res.exit_code == 0, rec_res.output
        items = [json.loads(line) for line in rec_res.stdout.splitlines() if line.startswith("{")]
        sk010_items = [item for item in items if item.get("code") == "SK010"]
        assert len(sk010_items) == 2

    def test_plugin_root_references_and_root_skill_do_not_duplicate(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "demo"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (plugin_dir / "references").mkdir()
        (plugin_dir / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")
        (plugin_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing root skill plugins.\n---\n\n# Demo\n", encoding="utf-8"
        )

        rec_res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(plugin_dir)]
        )
        assert rec_res.exit_code == 0, rec_res.output
        items = [json.loads(line) for line in rec_res.stdout.splitlines() if line.startswith("{")]
        sk010_items = [item for item in items if item.get("code") == "SK010"]
        assert len(sk010_items) == 1

    def test_dual_manifest_plugin_deduplicates_unfiltered_and_runs_codex_explicit(self, tmp_path: Path) -> None:
        (tmp_path / ".claude-plugin").mkdir()
        (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / ".codex-plugin").mkdir()
        (tmp_path / ".codex-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / "references").mkdir()
        (tmp_path / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        unfiltered = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(tmp_path)]
        )
        items = [json.loads(line) for line in unfiltered.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in items if item.get("code") == "SK010") == 1

        codex_only = CliRunner().invoke(
            app,
            ["check", "--platform", "codex", "--preset", "recommended", "--output-format", "json-lines", str(tmp_path)],
        )
        codex_items = [json.loads(line) for line in codex_only.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in codex_items if item.get("code") == "SK010") == 1

    def test_portable_and_codex_manifest_pair_deduplicates_and_checks_root_references_with_skills_dir(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / ".codex-plugin").mkdir()
        (tmp_path / ".codex-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing non-fallback root skill.\n---\n\n# Demo\n", encoding="utf-8"
        )
        (tmp_path / "skills" / "child").mkdir(parents=True)
        (tmp_path / "skills" / "child" / "SKILL.md").write_text(
            "---\nname: child\ndescription: Use when testing child skills.\n---\n\n# Child\n", encoding="utf-8"
        )
        (tmp_path / "references").mkdir()
        (tmp_path / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        codex_res = CliRunner().invoke(
            app,
            ["check", "--platform", "codex", "--preset", "recommended", "--output-format", "json-lines", str(tmp_path)],
        )
        codex_items = [json.loads(line) for line in codex_res.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in codex_items if item.get("code") == "SK010") == 1

    def test_portable_and_cursor_manifest_pair_still_checks_root_references(self, tmp_path: Path) -> None:
        (tmp_path / ".cursor-plugin").mkdir()
        (tmp_path / ".cursor-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / "references").mkdir()
        (tmp_path / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(tmp_path)]
        )
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in items if item.get("code") == "SK010") == 1

    def test_claude_plugin_with_skills_dir_and_root_skill_still_checks_plugin_references(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "demo"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (plugin_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing shadowed root skill.\n---\n\n# Demo\n", encoding="utf-8"
        )
        (plugin_dir / "skills" / "child").mkdir(parents=True)
        (plugin_dir / "skills" / "child" / "SKILL.md").write_text(
            "---\nname: child\ndescription: Use when testing child skills.\n---\n\n# Child\n", encoding="utf-8"
        )
        (plugin_dir / "references").mkdir()
        (plugin_dir / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        rec_res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(plugin_dir)]
        )
        assert rec_res.exit_code == 0, rec_res.output
        items = [json.loads(line) for line in rec_res.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in items if item.get("code") == "SK010") == 1

    def test_codex_plugin_with_root_skill_and_references_emits_sk010_once(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "codex-demo"
        (plugin_dir / ".codex-plugin").mkdir(parents=True)
        (plugin_dir / ".codex-plugin" / "plugin.json").write_text('{"name": "codex-demo"}')
        (plugin_dir / "SKILL.md").write_text(
            "---\nname: codex-demo\ndescription: Use when testing codex root skill plugins.\n---\n\n# Demo\n",
            encoding="utf-8",
        )
        (plugin_dir / "references").mkdir()
        (plugin_dir / "references" / "guide.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        unfiltered = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(plugin_dir)]
        )
        assert unfiltered.exit_code == 0, unfiltered.output
        items = [json.loads(line) for line in unfiltered.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in items if item.get("code") == "SK010") == 1

        codex_only = CliRunner().invoke(
            app,
            [
                "check",
                "--platform",
                "codex",
                "--preset",
                "recommended",
                "--output-format",
                "json-lines",
                str(plugin_dir),
            ],
        )
        assert codex_only.exit_code == 0, codex_only.output
        codex_items = [json.loads(line) for line in codex_only.stdout.splitlines() if line.startswith("{")]
        assert sum(1 for item in codex_items if item.get("code") == "SK010") == 1

    def test_per_reference_skilllint_ignore_suppresses_only_matching_reference(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "skills" / "demo"
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(parents=True)
        (tmp_path / ".skilllint.json").write_text(json.dumps({"preset": "recommended"}))
        (refs_dir / ".skilllint.json").write_text(json.dumps({"ignore": {"suppressed.md": ["SK010"]}}))
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing per-reference ignore.\n---\n\n# Demo\n", encoding="utf-8"
        )
        (refs_dir / "suppressed.md").write_text(_wrapped_paragraph(), encoding="utf-8")
        (refs_dir / "kept.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        sk010_items = [item for item in items if item.get("code") == "SK010"]
        assert len(sk010_items) == 1
        assert sk010_items[0]["field"] == "references/kept.md"
        assert sk010_items[0]["source_location"]["path"].endswith("kept.md")

    def test_validator_direct_policy_enables_sk010(self, tmp_path: Path) -> None:
        ref = tmp_path / "references" / "note.md"
        ref.parent.mkdir()
        ref.write_text(_wrapped_paragraph(), encoding="utf-8")

        validator = MarkdownProseValidator(file_type=FileType.REFERENCE)
        assert validator.validate(ref).warnings == []
        enabled = ValidationPolicy({}, {}, {}, preset="default", enable=frozenset({"SK010"}))
        assert [issue.code for issue in validator.validate(ref, enabled).warnings] == ["SK010"]

    def test_rules_and_rule_commands_surface_opt_in_status(self) -> None:
        rules_res = CliRunner().invoke(app, ["rules", "--category", "skill"])
        assert rules_res.exit_code == 0
        assert "SK010" in rules_res.stdout
        assert "opt-in: recommended" in rules_res.stdout

        rule_res = CliRunner().invoke(app, ["rule", "SK010"])
        assert rule_res.exit_code == 0
        assert "opt-in (--preset recommended)" in rule_res.stdout

    def test_pluginvalidatorignore_excludes_reference_file_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        skill_dir = tmp_path / "skills" / "demo"
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing ignore exclusion.\n---\n\n# Demo\n", encoding="utf-8"
        )
        (refs_dir / "ignored.md").write_text(_wrapped_paragraph(), encoding="utf-8")
        (refs_dir / "kept.md").write_text(_wrapped_paragraph(), encoding="utf-8")
        (tmp_path / ".pluginvalidatorignore").write_text("**/ignored.md\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(skill_dir / "SKILL.md")]
        )
        assert res.exit_code == 0, res.output
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        sk010_fields = [item["field"] for item in items if item.get("code") == "SK010"]
        assert sk010_fields == ["references/kept.md"]

    def test_per_reference_policy_preset_and_enable_with_cli_override(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "skills" / "demo"
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing per-reference policy.\n---\n\n" + _wrapped_paragraph(),
            encoding="utf-8",
        )
        (refs_dir / "ref.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        # Parent default, child enables SK010 -> only reference fires.
        (skill_dir / ".skilllint.json").write_text(json.dumps({"preset": "default"}))
        (refs_dir / ".skilllint.json").write_text(json.dumps({"enable": ["SK010"]}))
        res1 = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(skill_dir / "SKILL.md")])
        items1 = [json.loads(line) for line in res1.stdout.splitlines() if line.startswith("{")]
        assert [item["field"] for item in items1 if item.get("code") == "SK010"] == ["references/ref.md"]

        # Parent recommended, child resets to default -> only SKILL.md fires unless CLI passes --preset recommended.
        (skill_dir / ".skilllint.json").write_text(json.dumps({"preset": "recommended"}))
        (refs_dir / ".skilllint.json").write_text(json.dumps({"preset": "default"}))
        res2 = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(skill_dir / "SKILL.md")])
        items2 = [json.loads(line) for line in res2.stdout.splitlines() if line.startswith("{")]
        assert [item["field"] for item in items2 if item.get("code") == "SK010"] == ["SKILL.md"]

        res3 = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(skill_dir / "SKILL.md")]
        )
        items3 = [json.loads(line) for line in res3.stdout.splitlines() if line.startswith("{")]
        assert [item["field"] for item in items3 if item.get("code") == "SK010"] == ["SKILL.md", "references/ref.md"]

    def test_explicit_single_file_manifests_still_check_plugin_references(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "demo"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        claude_manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        claude_manifest.write_text('{"name": "demo"}')
        (plugin_dir / ".codex-plugin").mkdir()
        (plugin_dir / ".codex-plugin" / "plugin.json").write_text('{"name": "demo"}')
        portable_manifest = plugin_dir / "plugin.json"
        portable_manifest.write_text('{"name": "demo"}')
        (plugin_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing explicit manifests.\n---\n\n# Demo\n", encoding="utf-8"
        )
        (plugin_dir / "references").mkdir()
        (plugin_dir / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        for manifest in (claude_manifest, portable_manifest):
            res = CliRunner().invoke(
                app, ["check", "--preset", "recommended", "--output-format", "json-lines", str(manifest)]
            )
            items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
            assert [item["field"] for item in items if item.get("code") == "SK010"] == ["references/arch.md"]

    def test_include_gitignore_scans_gitignored_reference_end_to_end(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "skill"
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: skill\ndescription: test\n---\n# Skill\n")
        wrapped_ref = refs_dir / "wrapped.md"
        wrapped_ref.write_text(
            "This is a long prose paragraph that wraps mid-sentence across multiple lines\nand should trigger SK010.\n"
        )

        # Init git repo with gitignored references/
        import subprocess

        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        (tmp_path / ".gitignore").write_text("references/\n")

        # Without --include-gitignore, SK010 is not emitted on gitignored ref
        from typer.testing import CliRunner

        from skilllint.plugin_validator import app

        res_default = CliRunner().invoke(app, ["check", "--preset", "recommended", str(skill_dir / "SKILL.md")])
        assert "SK010" not in res_default.output

        # With --include-gitignore, SK010 is emitted
        res_include = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--include-gitignore", str(skill_dir / "SKILL.md")]
        )
        assert "SK010" in res_include.output

    def test_reference_local_severity_survives_parent_policy_collection(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "skill"
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: skill\ndescription: test\n---\n# Skill\n")
        (skill_dir / ".skilllint.json").write_text('{"preset": "recommended", "severity": {"SK010": "warning"}}')
        (refs_dir / ".skilllint.json").write_text('{"severity": {"SK010": "info"}}')
        (refs_dir / "wrapped.md").write_text(
            "This is a long prose paragraph that wraps mid-sentence across multiple lines\nand should trigger SK010.\n"
        )

        import json

        from typer.testing import CliRunner

        from skilllint.plugin_validator import app

        res = CliRunner().invoke(
            app, ["check", "--output-format", "json-lines", "--verbose", str(skill_dir / "SKILL.md")]
        )
        assert res.exit_code == 0
        items = [json.loads(line) for line in res.output.splitlines() if line.strip()]
        sk010_items = [item for item in items if item.get("code") == "SK010"]
        assert sk010_items
        # Must be remapped to 'info' per references/.skilllint.json, not clobbered by parent 'warning'
        assert all(item["severity"] == "info" for item in sk010_items)

    def test_leading_thematic_break_without_closing_frontmatter_is_checked_for_sk010(self, tmp_path: Path) -> None:
        # A reference file starting with '---' thematic break and no closing '---'
        # must still be checked for SK010 prose wrapping.
        from skilllint.rules.sk_series import check_sk010

        content = "---\n\nThis is a long prose paragraph that wraps mid-sentence across multiple lines\nand should definitely trigger SK010.\n"
        target = tmp_path / "reference.md"
        target.write_text(content)
        issues = check_sk010(content, target)
        assert any(i.code == "SK010" for i in issues)

    def test_symlinked_reference_directory_is_excluded_from_git_check_ignore(self, tmp_path: Path) -> None:
        from skilllint.validators.content import MarkdownProseValidator

        skill_dir = tmp_path / "skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("---\nname: skill\ndescription: test\n---\n# Skill\n")
        external_refs = tmp_path / "external_refs"
        external_refs.mkdir()
        (external_refs / "guide.md").write_text("Long line.\n")
        (skill_dir / "references").symlink_to(external_refs, target_is_directory=True)

        # Must not raise GitCommandError or crash on external symlinked refs dir
        res = MarkdownProseValidator().validate(skill_dir / "SKILL.md")
        assert res.passed

    def test_sk010_remapped_to_info_coalesces_across_root_skill_and_plugin(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "demo"
        (plugin_dir / ".codex-plugin").mkdir(parents=True)
        (plugin_dir / ".codex-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (plugin_dir / ".skilllint.json").write_text(
            json.dumps({"preset": "recommended", "severity": {"SK010": "info"}})
        )
        (plugin_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Use when testing info severity coalescing.\n---\n\n# Demo\n",
            encoding="utf-8",
        )
        (plugin_dir / "references").mkdir()
        (plugin_dir / "references" / "arch.md").write_text(_wrapped_paragraph(), encoding="utf-8")

        res = CliRunner().invoke(app, ["check", "--verbose", "--output-format", "json-lines", str(plugin_dir)])
        assert res.exit_code == 0, res.output
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        assert [(item["severity"], item["field"]) for item in items if item.get("code") == "SK010"] == [
            ("info", "references/arch.md")
        ]
