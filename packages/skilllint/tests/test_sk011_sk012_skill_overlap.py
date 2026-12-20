"""Tests for SK011 (negative-exclusion guidance) and SK012 (sibling positive-trigger overlap)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skilllint.plugin_validator import app
from skilllint.rules.sk_series import (
    _SIBLING_OVERLAP_THRESHOLD,
    SkillDescriptionProfile,
    check_sk011,
    check_sk012,
    positive_trigger_jaccard,
    strip_negative_clauses,
)


def _write_skill(
    skill_dir: Path, *, name: str, description: str, disable_model_invocation: bool | str | None = None
) -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    extra = ""
    if isinstance(disable_model_invocation, bool):
        extra = f"disable-model-invocation: {'true' if disable_model_invocation else 'false'}\n"
    elif isinstance(disable_model_invocation, str):
        extra = f'disable-model-invocation: "{disable_model_invocation}"\n'
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        f"---\nname: {name}\ndescription: {json.dumps(description)}\n{extra}---\n\n# {name}\n\nUse this skill for testing.\n",
        encoding="utf-8",
    )
    return skill_md


class TestCheckSk011AndSk012Unit:
    """Direct rule tests for SK011, SK012, negative stripping, and opt-out guards."""

    def test_single_skill_collection_emits_zero_issues(self, tmp_path: Path) -> None:
        skill_md = tmp_path / "SKILL.md"
        fm = {"name": "solo", "description": "Use when formatting SQL queries."}
        assert check_sk011(fm, skill_md, sibling_count=1) == []
        assert check_sk012([SkillDescriptionProfile("solo", skill_md, fm["description"])]) == {}

    def test_disable_model_invocation_true_is_skipped_while_quoted_string_is_not(self, tmp_path: Path) -> None:
        skill_a = tmp_path / "a" / "SKILL.md"
        skill_b = tmp_path / "b" / "SKILL.md"

        assert (
            check_sk011(
                {"name": "a", "description": "Use when deploying containers.", "disable-model-invocation": True},
                skill_a,
                sibling_count=2,
            )
            == []
        )

        # String "false" is not boolean True and must not mask SK011.
        issues = check_sk011(
            {"name": "b", "description": "Use when deploying containers.", "disable-model-invocation": "false"},
            skill_b,
            sibling_count=2,
        )
        assert [issue.code for issue in issues] == ["SK011"]

        res_sk012 = check_sk012([
            SkillDescriptionProfile(
                "a", skill_a, "Use when deploying Kubernetes manifests.", disable_model_invocation=True
            ),
            SkillDescriptionProfile(
                "b", skill_b, "Use when deploying Kubernetes manifests.", disable_model_invocation=False
            ),
        ])
        assert res_sk012 == {}

    def test_negative_exclusion_clauses_prevent_sk011_and_are_stripped_from_sk012(self, tmp_path: Path) -> None:
        shared_neg = "Do not use as the primary trigger for full PR, commit, branch, patch, or repository scans."
        desc_a = f"Use when scanning authentication code for token leaks. {shared_neg}"
        desc_b = f"Use when validating database migrations for schema drift. {shared_neg}"

        assert check_sk011({"name": "auth-scan", "description": desc_a}, tmp_path / "a.md", sibling_count=2) == []
        assert "primary trigger" not in strip_negative_clauses(desc_a).lower()
        assert positive_trigger_jaccard(desc_a, desc_b) < _SIBLING_OVERLAP_THRESHOLD

        # Inline exclusion preceded by positive trigger preserves the positive prefix
        assert (
            positive_trigger_jaccard(
                "Use when deploying Kubernetes manifests, but do not use for database migrations.",
                "Use when deploying Kubernetes manifests.",
            )
            >= 0.80
        )

        profiles = [
            SkillDescriptionProfile("auth-scan", tmp_path / "a.md", desc_a),
            SkillDescriptionProfile("db-check", tmp_path / "b.md", desc_b),
        ]
        assert check_sk012(profiles) == {}

    def test_high_positive_overlap_triggers_sk012_unless_mutually_disambiguated(self, tmp_path: Path) -> None:
        p_a = tmp_path / "editorial-guide" / "SKILL.md"
        p_b = tmp_path / "word-list" / "SKILL.md"

        desc_a = "Edit a paragraph using the current editorial procedure."
        desc_b = "Edit a paragraph using the current editorial glossary."
        assert positive_trigger_jaccard(desc_a, desc_b) >= _SIBLING_OVERLAP_THRESHOLD

        colliding = check_sk012([
            SkillDescriptionProfile("editorial-guide", p_a, desc_a),
            SkillDescriptionProfile("word-list", p_b, desc_b),
        ])
        assert [issue.code for issue in colliding[p_a]] == ["SK012"]
        assert [issue.code for issue in colliding[p_b]] == ["SK012"]
        assert "word-list" in colliding[p_a][0].message
        assert "editorial-guide" in colliding[p_b][0].message

        disambig_a = f"{desc_a} Use word-list instead for terminology lookups."
        disambig_b = f"{desc_b} Use editorial-guide instead for style rewrites."
        assert (
            check_sk012([
                SkillDescriptionProfile("editorial-guide", p_a, disambig_a),
                SkillDescriptionProfile("word-list", p_b, disambig_b),
            ])
            == {}
        )


class TestSk011AndSk012CliIntegration:
    """CLI, preset, policy, suppression, and dual-manifest collection tests."""

    def test_default_off_recommended_on_for_plugin_and_manifestless_skills(self, tmp_path: Path) -> None:
        skills_dir = tmp_path / "skills"
        _write_skill(
            skills_dir / "editorial-guide",
            name="editorial-guide",
            description="Edit a paragraph using the current editorial procedure.",
        )
        _write_skill(
            skills_dir / "word-list",
            name="word-list",
            description="Edit a paragraph using the current editorial glossary.",
        )
        _write_skill(
            skills_dir / "manual-only",
            name="manual-only",
            description="Edit a paragraph using the current editorial glossary.",
            disable_model_invocation=True,
        )

        # Default preset emits 0 SK011 and 0 SK012 even under --verbose.
        default_res = CliRunner().invoke(app, ["check", "--verbose", "--output-format", "json-lines", str(skills_dir)])
        assert default_res.exit_code == 0, default_res.output
        assert "SK011" not in default_res.stdout
        assert "SK012" not in default_res.stdout

        # --preset recommended --verbose emits SK011 and SK012 on the two active skills only.
        rec_res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--verbose", "--output-format", "json-lines", str(skills_dir)]
        )
        assert rec_res.exit_code == 0, rec_res.output
        items = [json.loads(line) for line in rec_res.stdout.splitlines() if line.startswith("{")]
        sk011_paths = sorted(Path(item["path"]).parent.name for item in items if item.get("code") == "SK011")
        sk012_paths = sorted(Path(item["path"]).parent.name for item in items if item.get("code") == "SK012")
        assert sk011_paths == ["editorial-guide", "word-list"]
        assert sk012_paths == ["editorial-guide", "word-list"]

    def test_dual_manifest_plugin_deduplicates_and_honors_enable_severity_and_ignore(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "dual"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "dual"}')
        (plugin_dir / ".codex-plugin").mkdir()
        (plugin_dir / ".codex-plugin" / "plugin.json").write_text('{"name": "dual"}')

        _write_skill(
            plugin_dir / "skills" / "alpha",
            name="alpha",
            description="Use when generating release changelogs from commit history.",
        )
        _write_skill(
            plugin_dir / "skills" / "beta",
            name="beta",
            description="Use when generating release changelogs from commit logs.",
        )
        # Enable only SK011/SK012, promote SK011 to warning, ignore SK012 on beta.
        (plugin_dir / ".claude-plugin" / "validator.json").write_text(
            json.dumps({
                "enable": ["SK011", "SK012"],
                "severity": {"SK011": "warning"},
                "ignore": {"skills/beta/SKILL.md": ["SK012"]},
            })
        )

        res = CliRunner().invoke(app, ["check", "--verbose", "--output-format", "json-lines", str(plugin_dir)])
        assert res.exit_code == 0, res.output
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        sk011_items = [item for item in items if item.get("code") == "SK011"]
        sk012_items = [item for item in items if item.get("code") == "SK012"]
        assert sorted(
            (Path(item["path"]).parent.name, item["severity"], item.get("platform")) for item in sk011_items
        ) == [("alpha", "warning", "agentskills"), ("beta", "warning", "agentskills")]
        assert [(Path(item["path"]).parent.name, item.get("platform")) for item in sk012_items] == [
            ("alpha", "agentskills")
        ]

    def test_relative_cwd_paths_group_under_plugin_or_skills_collection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        plugin_dir = tmp_path / "plug"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "plug"}')
        _write_skill(
            plugin_dir / "skills" / "alpha",
            name="alpha",
            description="Edit a paragraph using the current editorial procedure.",
        )
        _write_skill(
            plugin_dir / "skills" / "nested" / "beta",
            name="beta",
            description="Edit a paragraph using the current editorial glossary.",
        )

        monkeypatch.chdir(plugin_dir / "skills")
        res = CliRunner().invoke(
            app,
            [
                "check",
                "--preset",
                "recommended",
                "--verbose",
                "--output-format",
                "json-lines",
                "alpha/SKILL.md",
                "nested/beta/SKILL.md",
            ],
        )
        assert res.exit_code == 0, res.output
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        assert sorted(item["code"] for item in items if item.get("code") in {"SK011", "SK012"}) == [
            "SK011",
            "SK011",
            "SK012",
            "SK012",
        ]

    def test_unparseable_or_blank_description_sibling_does_not_inflate_active_count(self, tmp_path: Path) -> None:
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir / "valid", name="valid", description="Use when formatting JSON schemas.")
        broken = skills_dir / "broken"
        broken.mkdir(parents=True)
        (broken / "SKILL.md").write_text("---\nname: [unclosed\ndescription: oops\n---\n", encoding="utf-8")
        _write_skill(skills_dir / "empty-desc", name="empty-desc", description="   ")

        res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--verbose", "--output-format", "json-lines", str(skills_dir)]
        )
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        assert not any(item.get("code") in {"SK011", "SK012"} for item in items)

    def test_two_skills_with_one_disable_model_invocation_does_not_trigger(self, tmp_path: Path) -> None:
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir / "active-only", name="active-only", description="Use when auditing build scripts.")
        _write_skill(
            skills_dir / "manual",
            name="manual",
            description="Use when auditing build scripts.",
            disable_model_invocation=True,
        )
        res = CliRunner().invoke(
            app, ["check", "--preset", "recommended", "--verbose", "--output-format", "json-lines", str(skills_dir)]
        )
        assert res.exit_code == 0, res.output
        assert "SK011" not in res.stdout
        assert "SK012" not in res.stdout

    def test_rules_and_rule_commands_surface_sk011_and_sk012_opt_in_status(self) -> None:
        rules_res = CliRunner().invoke(app, ["rules", "--category", "skill"])
        assert rules_res.exit_code == 0
        assert "SK011" in rules_res.stdout
        assert "SK012" in rules_res.stdout

        for code in ("SK011", "SK012"):
            rule_res = CliRunner().invoke(app, ["rule", code])
            assert rule_res.exit_code == 0
            assert "opt-in (--preset recommended)" in rule_res.stdout

    def test_default_preset_short_circuits_before_collecting_skill_collections(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import skilllint.validators.cross_skill as cross_skill

        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir / "alpha", name="alpha", description="Use when formatting SQL queries.")
        _write_skill(skills_dir / "beta", name="beta", description="Use when formatting SQL queries.")

        def _unexpected_collect(_results: object) -> tuple[dict[str, list[object]], set[Path]]:
            raise AssertionError("_collect_skill_profiles must not run under preset='default'")

        monkeypatch.setattr(cross_skill, "_collect_skill_profiles", _unexpected_collect)
        res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(skills_dir)])
        assert res.exit_code == 0, res.output

    def test_single_skill_local_opt_in_still_sees_non_opted_in_sibling(self, tmp_path: Path) -> None:
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir / "alpha", name="alpha", description="Use when formatting SQL queries.")
        _write_skill(skills_dir / "beta", name="beta", description="Use when formatting SQL queries.")
        (skills_dir / "alpha" / ".skilllint.json").write_text(json.dumps({"enable": ["SK011", "SK012"]}))

        res = CliRunner().invoke(app, ["check", "--verbose", "--output-format", "json-lines", str(skills_dir)])
        assert res.exit_code == 0, res.output
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        assert sorted(
            (Path(item["path"]).parent.name, item["code"]) for item in items if item.get("code") in {"SK011", "SK012"}
        ) == [("alpha", "SK011"), ("alpha", "SK012")]

    def test_import_skilllint_rules_remains_lightweight(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, skilllint.rules; assert 'marko' not in sys.modules; assert 'git' not in sys.modules",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
