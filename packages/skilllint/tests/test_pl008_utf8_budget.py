"""Tests for non-UTF-8 Markdown FM002 consolidation and opt-in PL008 byte budgets."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from git import Repo
from typer.testing import CliRunner

from skilllint.limits import MAX_DEPENDENCY_LOCK_BYTES, MAX_SOURCE_FILE_BYTES
from skilllint.models import SourceEntry
from skilllint.plugin_source_tree import enumerate_plugin_source_files
from skilllint.plugin_validator import (
    ComplexityValidator,
    DescriptionValidator,
    MarkdownTokenCounter,
    NameFormatValidator,
    NamespaceReferenceValidator,
    PluginSourceBudgetValidator,
    ValidationPolicy,
    app,
)
from skilllint.rules.pl_series import check_pl008, check_plugin_markdown_utf8


class TestNonUtf8CrashFixAndFm002Dedup:
    """Ensure invalid UTF-8 never crashes validators and emits one FM002 per broken .md file."""

    @pytest.mark.parametrize(
        "validator_cls",
        [
            ComplexityValidator,
            DescriptionValidator,
            MarkdownTokenCounter,
            NameFormatValidator,
            NamespaceReferenceValidator,
        ],
    )
    def test_individual_validators_handle_invalid_utf8_without_crashing(
        self, tmp_path: Path, validator_cls: type
    ) -> None:
        skill = tmp_path / "SKILL.md"
        skill.write_bytes(b"---\nname: demo\n---\n\xff\xfeinvalid")

        result = validator_cls().validate(skill)
        assert result.passed is False
        assert [issue.code for issue in result.errors] == ["FM002"]

    def test_token_counter_helper_returns_none_on_invalid_utf8(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.md"
        bad.write_bytes(b"\xff\xfe")
        assert MarkdownTokenCounter().count_file_tokens(bad) is None

    def test_cli_reports_single_fm002_for_broken_skill_and_uncovered_plugin_markdown(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "broken-plugin"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "broken-plugin"}')
        (plugin_dir / "skills" / "bad").mkdir(parents=True)
        bad_skill = plugin_dir / "skills" / "bad" / "SKILL.md"
        bad_skill.write_bytes(b"---\nname: bad\n---\n\xff")
        bad_readme = plugin_dir / "README.md"
        bad_readme.write_bytes(b"# Broken \xff\n")
        bad_template = plugin_dir / "templates" / "prompt.md"
        bad_template.parent.mkdir()
        bad_template.write_bytes(b"\x80\x81")

        bad_agent = plugin_dir / "agents" / "bad.md"
        bad_agent.parent.mkdir()
        bad_agent.write_bytes(b"---\nname: bad-agent\n---\n\xff")
        bad_claude_md = plugin_dir / "CLAUDE.md"
        bad_claude_md.write_bytes(b"# Broken CLAUDE \xff\n")

        # Default preset must catch unreadable/non-UTF-8 Markdown with zero duplicates,
        # anchoring direct targets (SKILL.md, agents/*.md, CLAUDE.md) to their own file entries.
        res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(plugin_dir)])
        assert res.exit_code == 1
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        fm002_items = [item for item in items if item.get("code") == "FM002"]
        fm002_sources = [item["source_location"]["path"] for item in fm002_items]
        assert sorted(fm002_sources) == sorted([
            str(bad_agent),
            str(bad_claude_md),
            str(bad_readme),
            str(bad_skill),
            str(bad_template),
        ])
        by_src = {item["source_location"]["path"]: item["path"] for item in fm002_items}
        assert by_src[str(bad_agent)] == str(bad_agent)
        assert by_src[str(bad_claude_md)] == str(bad_claude_md)
        assert by_src[str(bad_skill)] == str(bad_skill)

    def test_multiple_invalid_yaml_agents_retain_all_fm002_errors(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "multi-agent-yaml"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "multi-agent-yaml"}')
        (plugin_dir / "agents").mkdir()
        (plugin_dir / "agents" / "a.md").write_text("---\nname: [unclosed\n---\nBody\n")
        (plugin_dir / "agents" / "b.md").write_text("---\nname: [unclosed2\n---\nBody\n")

        res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(plugin_dir)])
        assert res.exit_code == 1
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        pa_fm002_msgs = [
            item["message"]
            for item in items
            if item.get("code") == "FM002" and item.get("validator") == "PluginAgentFrontmatterValidator"
        ]
        assert len(pa_fm002_msgs) == 2
        assert any("agents/a.md" in msg for msg in pa_fm002_msgs)
        assert any("agents/b.md" in msg for msg in pa_fm002_msgs)


class TestCheckPl008Boundaries:
    """Direct interface tests for check_pl008 and check_plugin_markdown_utf8."""

    def test_source_and_lockfile_exact_boundaries_and_binary_files(self, tmp_path: Path) -> None:
        at_source_limit = SourceEntry(tmp_path / "a.md", "a.md", MAX_SOURCE_FILE_BYTES)
        over_source_limit = SourceEntry(tmp_path / "b.png", "b.png", MAX_SOURCE_FILE_BYTES + 1)
        at_lock_limit = SourceEntry(tmp_path / "uv.lock", "uv.lock", MAX_DEPENDENCY_LOCK_BYTES)
        over_lock_limit = SourceEntry(
            tmp_path / "package-lock.json", "package-lock.json", MAX_DEPENDENCY_LOCK_BYTES + 1
        )

        issues = check_pl008([at_source_limit, over_source_limit, at_lock_limit, over_lock_limit])
        assert [(issue.code, issue.severity, issue.field) for issue in issues] == [
            ("PL008", "info", "b.png"),
            ("PL008", "info", "package-lock.json"),
        ]

    def test_utf8_check_skips_binary_files_and_flags_invalid_markdown(self, tmp_path: Path) -> None:
        img = tmp_path / "logo.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe")
        bad_md = tmp_path / "notes.md"
        bad_md.write_bytes(b"hello \xff")

        issues = check_plugin_markdown_utf8([
            SourceEntry(img, "logo.png", img.stat().st_size),
            SourceEntry(bad_md, "notes.md", bad_md.stat().st_size),
        ])
        assert [(issue.code, issue.field) for issue in issues] == [("FM002", "notes.md")]


class TestEnumeratePluginSourceFiles:
    """Deep enumeration tests across Git and non-Git plugin trees."""

    def test_git_repo_enumeration_respects_gitignore_excluded_dirs_and_symlinks(self, tmp_path: Path) -> None:
        repo = Repo.init(tmp_path)
        plugin_dir = tmp_path / "plugins" / "demo"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / ".gitignore").write_text("*.ignored\n")
        (plugin_dir / "ignored.ignored").write_bytes(b"x" * 10)
        (plugin_dir / "node_modules" / "pkg").mkdir(parents=True)
        (plugin_dir / "node_modules" / "pkg" / "index.js").write_text("module.exports = {};\n")
        (plugin_dir / "README.md").write_text("# Demo\n")
        (plugin_dir / "link.md").symlink_to(plugin_dir / "README.md")

        repo.index.add([
            str((plugin_dir / ".claude-plugin" / "plugin.json").relative_to(tmp_path)),
            str((tmp_path / ".gitignore").relative_to(tmp_path)),
            str((plugin_dir / "README.md").relative_to(tmp_path)),
        ])
        (plugin_dir / "untracked.py").write_text("print('ok')\n")

        rels = [entry.rel_path for entry in enumerate_plugin_source_files(plugin_dir)]
        assert rels == [".claude-plugin/plugin.json", "README.md", "untracked.py"]

    def test_git_repo_skips_symlinked_dir_and_handles_glob_special_plugin_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = Repo.init(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("outside\n")

        plugin_dir = tmp_path / "plugins" / "demo[1]"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        docs_dir = plugin_dir / "docs"
        docs_dir.mkdir()
        (docs_dir / "secret.md").write_text("inside\n")
        (plugin_dir / "README.md").write_text("# Demo\n")
        repo.index.add([
            str((plugin_dir / ".claude-plugin" / "plugin.json").relative_to(tmp_path)),
            str((docs_dir / "secret.md").relative_to(tmp_path)),
            str((plugin_dir / "README.md").relative_to(tmp_path)),
        ])
        # Replace tracked docs/ directory with a symlink pointing outside plugin_dir.
        (docs_dir / "secret.md").unlink()
        docs_dir.rmdir()
        docs_dir.symlink_to(outside, target_is_directory=True)

        # CWD-anchored ignore pattern "README.md" must not suppress nested plugin README.md.
        (tmp_path / ".pluginvalidatorignore").write_text("README.md\n")
        monkeypatch.chdir(tmp_path)

        rels = [entry.rel_path for entry in enumerate_plugin_source_files(plugin_dir)]
        assert rels == [".claude-plugin/plugin.json", "README.md"]

    def test_non_git_enumeration_excludes_venv_and_symlinks(self, tmp_path: Path) -> None:
        (tmp_path / ".venv" / "lib").mkdir(parents=True)
        (tmp_path / ".venv" / "lib" / "mod.py").write_text("x = 1\n")
        (tmp_path / "guide.md").write_text("hi\n")
        (tmp_path / "symlink.md").symlink_to(tmp_path / "guide.md")

        rels = [entry.rel_path for entry in enumerate_plugin_source_files(tmp_path)]
        assert rels == ["guide.md"]


class TestPluginSourceBudgetCliAndPolicy:
    """CLI, platform routing, preset opt-in, threshold, severity, and ignore tests."""

    def test_pl008_is_off_by_default_and_supports_recommended_threshold_promotion_and_ignore(
        self, tmp_path: Path
    ) -> None:
        plugin_dir = tmp_path / "codex-demo"
        (plugin_dir / ".codex-plugin").mkdir(parents=True)
        (plugin_dir / ".codex-plugin" / "plugin.json").write_text('{"name": "codex-demo"}')
        (plugin_dir / "assets").mkdir()
        oversized = plugin_dir / "assets" / "blob.bin"
        oversized.write_bytes(b"a" * (MAX_SOURCE_FILE_BYTES + 1))

        # Default scan emits 0 PL008 findings even under --verbose.
        default_res = CliRunner().invoke(app, ["check", "--verbose", "--output-format", "json-lines", str(plugin_dir)])
        assert default_res.exit_code == 0, default_res.output
        assert "PL008" not in default_res.stdout

        # --preset recommended + --platform codex --verbose emits PL008 info.
        rec_res = CliRunner().invoke(
            app,
            [
                "check",
                "--platform",
                "codex",
                "--preset",
                "recommended",
                "--verbose",
                "--output-format",
                "json-lines",
                str(plugin_dir),
            ],
        )
        assert rec_res.exit_code == 0, rec_res.output
        rec_items = [json.loads(line) for line in rec_res.stdout.splitlines() if line.startswith("{")]
        assert [(item["code"], item["severity"], item["field"]) for item in rec_items] == [
            ("PL008", "info", "assets/blob.bin")
        ]

        # .skilllint.json can explicitly enable PL008, set custom threshold, and promote to error.
        (plugin_dir / ".skilllint.json").write_text(
            json.dumps({"enable": ["PL008"], "thresholds": {"PL008": 100}, "severity": {"PL008": "error"}})
        )
        promoted_res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(plugin_dir)])
        assert promoted_res.exit_code == 1
        promoted_items = [json.loads(line) for line in promoted_res.stdout.splitlines() if line.startswith("{")]
        assert any(item.get("code") == "PL008" and item.get("severity") == "error" for item in promoted_items)

        # Child .skilllint.json ignore suppresses PL008 for that file via source_location.path.
        (plugin_dir / "assets" / ".skilllint.json").write_text(json.dumps({"ignore": {"blob.bin": ["PL008"]}}))
        suppressed_res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(plugin_dir)])
        assert suppressed_res.exit_code == 0, suppressed_res.output
        assert "PL008" not in suppressed_res.stdout

    def test_validator_direct_accepts_custom_policy(self, tmp_path: Path) -> None:
        (tmp_path / ".claude-plugin").mkdir()
        (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / "big.txt").write_bytes(b"x" * 200)

        validator = PluginSourceBudgetValidator()
        assert validator.validate(tmp_path).info == []
        policy = ValidationPolicy({"PL008": 100}, {}, {}, enable=frozenset({"PL008"}))
        assert [issue.code for issue in validator.validate(tmp_path, policy).info] == ["PL008"]

    def test_nested_subdir_policy_overrides_parent_pl008_threshold(self, tmp_path: Path) -> None:
        (tmp_path / ".claude-plugin").mkdir()
        (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        (tmp_path / ".skilllint.json").write_text('{"preset": "recommended", "thresholds": {"PL008": 50}}')
        assets = tmp_path / "assets"
        assets.mkdir()
        (assets / ".skilllint.json").write_text('{"thresholds": {"PL008": 500}}')
        (assets / "medium.bin").write_bytes(b"x" * 200)

        from typer.testing import CliRunner

        from skilllint.plugin_validator import app

        res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(tmp_path)])
        assert res.exit_code == 0
        assert "PL008" not in res.output

    def test_marketplace_only_catalog_root_does_not_scan_repo_or_duplicate_nested_plugins(self, tmp_path: Path) -> None:
        (tmp_path / ".claude-plugin").mkdir()
        (tmp_path / ".claude-plugin" / "marketplace.json").write_text(
            json.dumps({"name": "catalog", "owner": {"name": "org"}, "plugins": []})
        )
        (tmp_path / "unrelated_repo_dump.bin").write_bytes(b"x" * (MAX_SOURCE_FILE_BYTES + 1))

        nested = tmp_path / "plugins" / "child"
        (nested / ".claude-plugin").mkdir(parents=True)
        (nested / ".claude-plugin" / "plugin.json").write_text('{"name": "child"}')
        (nested / "big.bin").write_bytes(b"y" * (MAX_SOURCE_FILE_BYTES + 1))

        res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--verbose", "--output-format", "json-lines", str(tmp_path)]
        )
        assert res.exit_code == 0, res.output
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        pl008_items = [item for item in items if item.get("code") == "PL008"]
        assert [(item["path"], item["field"]) for item in pl008_items] == [(str(nested), "big.bin")]

    def test_import_skilllint_rules_does_not_import_git_or_scan_runtime(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, skilllint.rules; assert 'git' not in sys.modules; assert 'skilllint.scan_runtime' not in sys.modules",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr

    def test_explicit_single_file_manifests_retain_pl008_and_full_scan_coalesces(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "dual"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        claude_manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        claude_manifest.write_text('{"name": "dual"}')
        (plugin_dir / ".codex-plugin").mkdir()
        (plugin_dir / ".codex-plugin" / "plugin.json").write_text('{"name": "dual"}')
        portable_manifest = plugin_dir / "plugin.json"
        portable_manifest.write_text('{"name": "dual"}')
        (plugin_dir / "assets").mkdir()
        (plugin_dir / "assets" / "blob.bin").write_bytes(b"a" * (MAX_SOURCE_FILE_BYTES + 1))

        for manifest in (claude_manifest, portable_manifest):
            res = CliRunner().invoke(
                app, ["check", "--preset", "recommended", "--verbose", "--output-format", "json-lines", str(manifest)]
            )
            assert res.exit_code == 0, res.output
            items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
            assert [(item["code"], item["field"]) for item in items if item.get("code") == "PL008"] == [
                ("PL008", "assets/blob.bin")
            ]

        full_res = CliRunner().invoke(
            app,
            [
                "check",
                "--platform",
                "codex",
                "--preset",
                "recommended",
                "--verbose",
                "--output-format",
                "json-lines",
                str(plugin_dir),
            ],
        )
        assert full_res.exit_code == 0, full_res.output
        full_items = [json.loads(line) for line in full_res.stdout.splitlines() if line.startswith("{")]
        assert [item["field"] for item in full_items if item.get("code") == "PL008"] == ["assets/blob.bin"]

    def test_enumerate_honors_gitignore_when_plugin_root_has_symlinked_ancestor(self, tmp_path: Path) -> None:
        real_root = tmp_path / "real"
        repo_dir = real_root / "repo"
        plugin_dir = repo_dir / "plugins" / "demo"
        plugin_dir.mkdir(parents=True)
        repo = Repo.init(repo_dir)
        (repo_dir / ".gitignore").write_text("*.bin\n", encoding="utf-8")
        (plugin_dir / "kept.md").write_text("# Demo\n", encoding="utf-8")
        (plugin_dir / "ignored.bin").write_bytes(b"x" * (MAX_SOURCE_FILE_BYTES + 1))
        repo.index.add([".gitignore", "plugins/demo/kept.md"])
        repo.index.commit("init")

        link_parent = tmp_path / "alias"
        link_parent.symlink_to(real_root)
        aliased_plugin = link_parent / "repo" / "plugins" / "demo"
        rels = [entry.rel_path for entry in enumerate_plugin_source_files(aliased_plugin)]
        assert "kept.md" in rels
        assert "ignored.bin" not in rels

    def test_claude_platform_skill_dir_retains_fm002_on_broken_skill_md(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "demo"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}')
        bad_skill = plugin_dir / "skills" / "bad"
        bad_skill.mkdir(parents=True)
        (bad_skill / "SKILL.md").write_bytes(b"---\nname: bad\n---\n\xff\xfeinvalid")

        res = CliRunner().invoke(
            app, ["check", "--platform", "claude-code", "--output-format", "json-lines", str(plugin_dir)]
        )
        assert res.exit_code == 1
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        fm002_items = [item for item in items if item.get("code") == "FM002"]
        assert len(fm002_items) == 1
        assert fm002_items[0]["path"] == str(bad_skill / "SKILL.md")
