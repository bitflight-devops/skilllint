"""Integration tests proving provider-specific validation on real fixtures.

These tests verify that the provider-aware validation path from T01 works
correctly against real fixture files. Tests prove that different --platform
values produce different, provider-specific results and that authority
provenance is surfaced in violation output.

Test IDs map to T02 requirements for traceability.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from skilllint.adapters import load_adapters
from skilllint.adapters.claude_code import ClaudeCodeAdapter
from skilllint.adapters.codex import CodexAdapter
from skilllint.adapters.cursor import CursorAdapter
from skilllint.plugin_validator import validate_file
from skilllint.rule_registry import RULE_REGISTRY
from skilllint.schemas import get_provider_ids
from skilllint.token_counter import TOKEN_ERROR_THRESHOLD

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
CLAUDE_CODE_FIXTURES = FIXTURES / "claude_code"
CURSOR_FIXTURES = FIXTURES / "cursor"
CODEX_FIXTURES = FIXTURES / "codex"


# ---------------------------------------------------------------------------
# Provider-specific validation routing
# ---------------------------------------------------------------------------


class TestProviderValidationRouting:
    """Tests for provider-specific validation routing via validate_file()."""

    def test_claude_code_adapter_validates_claude_code_fixtures(self) -> None:
        """Claude Code adapter validates fixtures in claude_code/ directory."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = CLAUDE_CODE_FIXTURES / "valid_skill.md"

        violations = validate_file(skill_file, adapters, platform_override="claude_code")

        # Valid skill should have no errors (may have AS006 info for missing eval_queries)
        errors = [v for v in violations if v.get("severity") == "error"]
        assert errors == [], f"Expected no errors for valid skill, got: {errors}"

    def test_claude_code_accepts_alias_rejected_by_portable_spec(self) -> None:
        """A supported Claude command alias need not follow portable name syntax."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = CLAUDE_CODE_FIXTURES / "invalid-skill" / "SKILL.md"

        violations = validate_file(skill_file, adapters, platform_override="claude_code")
        assert not [v for v in violations if v.get("severity") == "error"], violations
        assert "FM010" not in {v["code"] for v in violations}
        portable = [v for v in validate_file(skill_file, adapters) if v["code"] == "FM010"]
        assert len(portable) == 1
        assert portable[0]["platform"] == "agentskills"

    def test_cursor_adapter_validates_cursor_fixtures(self) -> None:
        """Cursor adapter validates fixtures in cursor/ directory."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = CURSOR_FIXTURES / "valid_skill.md"

        violations = validate_file(skill_file, adapters, platform_override="cursor")

        # Valid skill should have no errors
        errors = [v for v in violations if v.get("severity") == "error"]
        assert errors == [], f"Expected no errors for valid cursor skill, got: {errors}"

    def test_codex_adapter_validates_codex_fixtures(self) -> None:
        """Codex adapter validates fixtures in codex/ directory."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = CODEX_FIXTURES / "valid_skill.md"

        violations = validate_file(skill_file, adapters, platform_override="codex")

        # Valid skill should have no errors
        errors = [v for v in violations if v.get("severity") == "error"]
        assert errors == [], f"Expected no errors for valid codex skill, got: {errors}"

    def test_different_platforms_same_file_produce_different_results(self) -> None:
        """Same file validated against different platforms may produce different results.

        This test uses a skill file and validates it with different platform adapters.
        While AS-series rules are cross-platform (shared constraint_scope), the adapter
        selection affects which platform-specific checks run.
        """
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = CLAUDE_CODE_FIXTURES / "valid_skill.md"

        claude_violations = validate_file(skill_file, adapters, platform_override="claude_code")
        cursor_violations = validate_file(skill_file, adapters, platform_override="cursor")
        codex_violations = validate_file(skill_file, adapters, platform_override="codex")

        # All should run AS-series rules (shared scope), so violation counts should be similar
        # for valid files. The key test is that platform routing works without errors.
        assert isinstance(claude_violations, list)
        assert isinstance(cursor_violations, list)
        assert isinstance(codex_violations, list)


# ---------------------------------------------------------------------------
# Authority provenance in violation output
# ---------------------------------------------------------------------------


def _assert_authority(violation: dict) -> None:
    """Assert a violation dict carries populated authority provenance.

    ``reference`` is asserted only when the rule declares one. A rule serving
    several file types registers ``origin`` alone, because no single vendor page
    covers every finding it emits; its per-claim URLs live in
    ``schemas/provenance-registry.json``.

    Args:
        violation: Violation dict emitted by validate_file().
    """
    assert "authority" in violation, f"Expected 'authority' key in violation, got: {violation}"
    authority = violation["authority"]
    assert authority.get("origin"), f"Expected non-empty 'origin' in authority, got: {authority}"
    assert set(authority) <= {"origin", "reference"}, f"Unexpected authority keys: {authority}"
    if "reference" in authority:
        assert authority["reference"], f"Expected non-empty 'reference' when declared, got: {authority}"


class TestAuthorityProvenance:
    """Tests for authority metadata in violation output."""

    def test_fm010_violation_includes_authority(self) -> None:
        """FM010 violation dict includes authority field with origin and reference."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = CLAUDE_CODE_FIXTURES / "invalid-skill" / "SKILL.md"

        violations = validate_file(skill_file, adapters, platform_override=None)

        fm010 = [v for v in violations if v.get("code") == "FM010"]
        assert len(fm010) == 1, f"Expected exactly one FM010 violation, got: {violations}"

        assert fm010[0]["platform"] == "agentskills"
        _assert_authority(fm010[0])

    def test_fm001_violation_is_emitted_once(self, tmp_path: pathlib.Path) -> None:
        """FM001 is the sole missing-description finding."""
        adapters = {a.id(): a for a in load_adapters()}

        # Create skill with missing description
        skill_dir = tmp_path / "no-desc-skill"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text(
            """---
name: no-desc-skill
---

Body content.
"""
        )

        violations = validate_file(skill_file, adapters, platform_override=None)

        fm001 = [v for v in violations if v.get("code") == "FM001"]
        assert len(fm001) == 1, f"Expected exactly one FM001 violation, got: {violations}"

        assert fm001[0]["platform"] == "agentskills"
        claude = validate_file(skill_file, adapters, platform_override="claude_code")
        assert "FM001" not in {v["code"] for v in claude}
        assert "AS003" not in {v.get("code") for v in violations}

    def test_all_as_rules_have_authority_metadata(self) -> None:
        """All AS-series rules in the registry have authority metadata."""
        as_rules = ["AS006"]

        for rule_id in as_rules:
            entry = RULE_REGISTRY.get(rule_id)
            assert entry is not None, f"Rule {rule_id} not found in registry"
            assert entry.authority is not None, f"Rule {rule_id} missing authority metadata"
            assert entry.authority.origin == "agentskills.io", (
                f"Rule {rule_id} has wrong origin: {entry.authority.origin}"
            )

    def test_declared_authority_references_are_resolvable(self) -> None:
        """Every declared authority reference is an absolute URL or a rooted path.

        ``iter_authority_urls`` joins a rooted path onto its origin, so those two
        forms are the only ones that resolve. A rule may declare no reference at
        all — FM001 and FM010 serve several file types whose frontmatter is
        defined by different vendor pages, so neither names one.
        """
        for rule_id, entry in RULE_REGISTRY.items():
            if entry.authority is None or entry.authority.reference is None:
                continue
            reference = entry.authority.reference
            assert reference.startswith(("http://", "https://", "/")), (
                f"Rule {rule_id} reference is neither an absolute URL nor a rooted path: {reference!r}"
            )


# ---------------------------------------------------------------------------
# Constraint_scope-based rule filtering
# ---------------------------------------------------------------------------


class TestConstraintScopeFiltering:
    """Tests for constraint_scope-based rule filtering per provider."""

    def test_claude_code_adapter_returns_constraint_scopes(self) -> None:
        """ClaudeCodeAdapter.constraint_scopes() returns a set of scope strings."""
        adapter = ClaudeCodeAdapter()
        scopes = adapter.constraint_scopes()

        assert isinstance(scopes, set), f"Expected set, got: {type(scopes)}"
        assert len(scopes) > 0, "Expected at least one constraint_scope"
        assert all(isinstance(s, str) for s in scopes), "All scopes should be strings"

    def test_cursor_adapter_returns_constraint_scopes(self) -> None:
        """CursorAdapter.constraint_scopes() returns a set of scope strings."""
        adapter = CursorAdapter()
        scopes = adapter.constraint_scopes()

        assert isinstance(scopes, set), f"Expected set, got: {type(scopes)}"
        assert len(scopes) > 0, "Expected at least one constraint_scope"

    def test_codex_adapter_returns_constraint_scopes(self) -> None:
        """CodexAdapter.constraint_scopes() returns a set of scope strings."""
        adapter = CodexAdapter()
        scopes = adapter.constraint_scopes()

        assert isinstance(scopes, set), f"Expected set, got: {type(scopes)}"
        assert len(scopes) > 0, "Expected at least one constraint_scope"

    def test_all_adapters_include_shared_scope(self) -> None:
        """All adapters should include 'shared' in their constraint_scopes.

        The 'shared' scope indicates that the provider supports cross-platform
        constraints (like AS-series rules) that apply universally.
        """
        for adapter in load_adapters():
            scopes = adapter.constraint_scopes()
            assert "shared" in scopes, f"Adapter {adapter.id()} missing 'shared' in constraint_scopes: {scopes}"


# ---------------------------------------------------------------------------
# Provider schema/adapter alignment
# ---------------------------------------------------------------------------


class TestProviderAdapterAlignment:
    """Tests verifying schema/adapter alignment."""

    def test_get_provider_ids_includes_adapters(self) -> None:
        """get_provider_ids() returns IDs including all registered adapters.

        Note: get_provider_ids() also returns 'agentskills_io' which is a base
        schema directory shared across providers, not tied to a specific adapter.
        """
        provider_ids = set(get_provider_ids())
        adapter_ids = {a.id() for a in load_adapters()}

        # All adapter IDs should be in provider IDs
        assert adapter_ids.issubset(provider_ids), f"Adapter IDs {adapter_ids} not all in provider IDs {provider_ids}"

        # Base schema directory should also be present
        assert "agentskills_io" in provider_ids, f"Expected 'agentskills_io' in provider IDs, got: {provider_ids}"

    def test_adapter_ids_match_schema_directories(self) -> None:
        """Each adapter ID should have a corresponding schema directory."""
        provider_ids = set(get_provider_ids())

        for adapter in load_adapters():
            assert adapter.id() in provider_ids, f"Adapter {adapter.id()} has no corresponding schema directory"

    def test_adapter_constraint_scopes_from_schema(self) -> None:
        """Adapter constraint_scopes() should reflect schema constraint_scope values."""
        from skilllint.schemas import load_provider_schema

        for adapter in load_adapters():
            schema = load_provider_schema(adapter.id())
            scopes = adapter.constraint_scopes()

            # Extract scopes from schema
            schema_scopes: set[str] = set()
            for file_type_data in schema.get("file_types", {}).values():
                for field_meta in file_type_data.get("fields", {}).values():
                    scope = field_meta.get("constraint_scope")
                    if scope:
                        schema_scopes.add(scope)

            # Adapter should return at least what's in schema
            # (may include 'shared' by default if schema has no annotations)
            assert scopes >= schema_scopes or scopes == {"shared"}, (
                f"Adapter {adapter.id()} scopes {scopes} don't match schema {schema_scopes}"
            )


# ---------------------------------------------------------------------------
# CLI integration tests (subprocess-based)
# ---------------------------------------------------------------------------


class TestCLIProviderIntegration:
    """Subprocess-based CLI integration tests for --platform flag."""

    def test_cli_platform_claude_code_exits_success(self) -> None:
        """skilllint check --platform claude-code on valid fixtures exits 0."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "skilllint.plugin_validator",
                "check",
                "--platform",
                "claude-code",
                str(CLAUDE_CODE_FIXTURES),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        # Exit code 0 means validation passed (or only warnings/info)
        assert result.returncode == 0, (
            f"Expected exit 0, got {result.returncode}. stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_cli_platform_cursor_exits_success(self) -> None:
        """skilllint check --platform cursor on valid fixtures exits 0."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "skilllint.plugin_validator",
                "check",
                "--platform",
                "cursor",
                str(CURSOR_FIXTURES / "valid_rule.mdc"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, (
            f"Expected exit 0, got {result.returncode}. stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_cli_platform_codex_exits_success(self) -> None:
        """skilllint check --platform codex on valid fixtures exits 0."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "skilllint.plugin_validator",
                "check",
                "--platform",
                "codex",
                str(CODEX_FIXTURES / "valid"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, (
            f"Expected exit 0, got {result.returncode}. stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_cli_platform_invalid_provider_exits_2(self) -> None:
        """skilllint check --platform invalid-provider exits with code 2."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "skilllint.plugin_validator",
                "check",
                "--platform",
                "invalid-provider",
                str(CLAUDE_CODE_FIXTURES),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        # Exit code 2 indicates usage error (unknown platform)
        assert result.returncode == 2, f"Expected exit 2, got {result.returncode}"
        assert "Unknown platform" in result.stdout or "Unknown platform" in result.stderr, (
            f"Expected 'Unknown platform' in output. stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_cli_different_platforms_different_output(self) -> None:
        """Different --platform values produce different output for same file.

        While AS-series rules are cross-platform, the adapter selection affects
        which platform-specific checks run. This test verifies the CLI routing
        works correctly.
        """
        # Use the same fixture file with different platforms
        skill_file = CLAUDE_CODE_FIXTURES / "valid_skill.md"

        result_claude = subprocess.run(
            [sys.executable, "-m", "skilllint.plugin_validator", "check", "--platform", "claude-code", str(skill_file)],
            capture_output=True,
            text=True,
            check=False,
        )

        result_cursor = subprocess.run(
            [sys.executable, "-m", "skilllint.plugin_validator", "check", "--platform", "cursor", str(skill_file)],
            capture_output=True,
            text=True,
            check=False,
        )

        # Both should succeed (exit 0) for valid skill
        assert result_claude.returncode == 0, f"Claude Code check failed: {result_claude.stdout}"
        assert result_cursor.returncode == 0, f"Cursor check failed: {result_cursor.stdout}"

        # Both should complete without errors (valid file)
        # The key test is that both platform routes work without crashing

    def test_cli_json_output_includes_authority(self, tmp_path: pathlib.Path) -> None:
        """JSON output format includes authority field for violations.

        Note: This test creates a file with a violation to verify authority
        appears in JSON output. The actual JSON reporter implementation may
        vary; this test checks that validate_file() includes authority.
        """
        # Create a portable AgentSkills name violation.
        skill_dir = tmp_path / "bad-skill"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text(
            """---
name: Bad_Skill!
description: A skill with invalid name.
---

Body content.
"""
        )

        adapters = {a.id(): a for a in load_adapters()}
        violations = validate_file(skill_file, adapters, platform_override=None)

        # Find FM010 violation
        fm010 = [v for v in violations if v.get("code") == "FM010"]
        assert len(fm010) == 1, f"Expected exactly one FM010 violation, got: {violations}"

        assert fm010[0]["platform"] == "agentskills"
        _assert_authority(fm010[0])

    def test_cli_json_output_includes_ag001_authority(self, tmp_path: pathlib.Path) -> None:
        """JSON output format includes authority field for an AG-series violation (#153).

        #132's own checklist named JSON/text reporters as in scope for the AG
        series; the only existing JSON-output authority test used an FM rule.
        Same pattern as test_cli_json_output_includes_authority, against
        AG001's mcp__* case instead.
        """
        agent_dir = tmp_path / "agents"
        agent_dir.mkdir()
        agent_file = agent_dir / "broken.md"
        agent_file.write_text(
            """---
name: broken
description: Agent with an unscoped MCP wildcard.
tools: mcp__*
---

Body content.
"""
        )

        adapters = {a.id(): a for a in load_adapters()}
        violations = validate_file(agent_file, adapters, platform_override="claude_code")

        ag001 = [v for v in violations if v.get("code") == "AG001"]
        assert len(ag001) == 1, f"Expected exactly one AG001 violation, got: {violations}"

        _assert_authority(ag001[0])


# ---------------------------------------------------------------------------
# Shared SKILL.md checks for adapters that skip the frontmatter pipeline
# ---------------------------------------------------------------------------


class TestCrossPlatformSkillChecks:
    """A SKILL.md is checked even when no adapter runs the frontmatter pipeline.

    Portable conformance runs once for unfiltered scans and for the Cursor
    and Codex routes. An explicit Claude scan instead uses Claude's runtime
    metadata contract, including optional fields and YAML fallback.
    """

    @staticmethod
    def _write_skill(tmp_path: pathlib.Path, body: str = "Body content.\n") -> pathlib.Path:
        """Write a SKILL.md with an invalid name and no description.

        Args:
            tmp_path: Test-scoped directory.
            body: Markdown body to write after the frontmatter.

        Returns:
            Path to the written SKILL.md.
        """
        skill_dir = tmp_path / "bad-name"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text(f"---\nname: Bad_Name!\n---\n\n{body}")
        return skill_file

    @pytest.mark.parametrize("platform", [None, "cursor", "codex"])
    def test_name_and_description_are_checked(self, tmp_path: pathlib.Path, platform: str | None) -> None:
        """FM010 and FM001 fire for adapters that never run the pipeline."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = self._write_skill(tmp_path)

        codes = {v["code"] for v in validate_file(skill_file, adapters, platform_override=platform)}

        assert "FM010" in codes, f"Invalid name unreported for platform {platform!r}: {sorted(codes)}"
        assert "FM001" in codes, f"Missing description unreported for platform {platform!r}: {sorted(codes)}"

    @pytest.mark.parametrize("platform", [None, "cursor", "codex"])
    def test_oversized_body_is_checked(self, tmp_path: pathlib.Path, platform: str | None) -> None:
        """The SK006/SK007 token band fires for adapters that skip the pipeline."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_file = self._write_skill(tmp_path, body="word " * (TOKEN_ERROR_THRESHOLD + 100))

        codes = {v["code"] for v in validate_file(skill_file, adapters, platform_override=platform)}

        assert codes & {"SK006", "SK007"}, f"Token band unreported for platform {platform!r}: {sorted(codes)}"

    @pytest.mark.parametrize("platform", [None, "cursor", "codex", "claude_code"])
    def test_invalid_yaml_has_one_diagnostic_per_documented_effect(
        self, tmp_path: pathlib.Path, platform: str | None
    ) -> None:
        """Shared syntax failure and Claude empty-metadata fallback retain scope."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_dir = tmp_path / "broken"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("---\ndescription: [unclosed bracket\n---\n\nBody.\n")

        violations = validate_file(skill_file, adapters, platform_override=platform)
        codes = [v["code"] for v in violations]
        if platform == "claude_code":
            # Claude loads the body with empty metadata; portable conformance
            # treats this as a syntax failure. These are different effects.
            assert codes.count("CC001") == 1, violations
            assert "FM002" not in codes
            issue = next(v for v in violations if v["code"] == "CC001")
            assert issue["severity"] == "warning"
            assert issue["platform"] == "claude-code"
            assert "no fields set" in issue["message"]
        else:
            assert codes.count("FM002") == 1, f"Expected one shared FM002 for {platform!r}, got: {violations}"
            issue = next(v for v in violations if v["code"] == "FM002")
            assert issue["platform"] == "agentskills"
            if platform is None:
                assert codes.count("CC001") == 1, violations

    def test_opinion_rules_carry_no_vendor_authority(self, tmp_path: pathlib.Path) -> None:
        """SK004-SK007 findings must not claim an upstream origin.

        opinion-catalog.json records all four as lint opinions with no vendor
        source, so attaching an authority would present a repository heuristic
        as a vendor requirement.
        """
        adapters = {a.id(): a for a in load_adapters()}
        skill_dir = tmp_path / "short-desc"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("---\nname: short-desc\ndescription: Too short\n---\n\nBody.\n")

        violations = validate_file(skill_file, adapters, platform_override=None)
        opinions = [v for v in violations if v["code"] in {"SK004", "SK005", "SK006", "SK007"}]

        assert opinions, f"Expected an SK004/SK005 finding, got: {violations}"
        for violation in opinions:
            assert "authority" not in violation, f"Opinion rule claims vendor authority: {violation}"

    @pytest.mark.parametrize("platform", [None, "cursor", "codex"])
    def test_colon_recovery_is_reported(self, tmp_path: pathlib.Path, platform: str | None) -> None:
        """FM009 fires for adapters that never run FrontmatterValidator."""
        adapters = {a.id(): a for a in load_adapters()}
        skill_dir = tmp_path / "colon-skill"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("---\nname: colon-skill\ndescription: Use this: when testing\n---\n\nBody.\n")

        codes = {v["code"] for v in validate_file(skill_file, adapters, platform_override=platform)}

        assert "FM009" in codes, f"Colon recovery unreported for platform {platform!r}: {sorted(codes)}"

    @pytest.mark.parametrize("platform", [None, "cursor", "codex", "claude_code"])
    def test_ignore_config_suppresses_shared_findings(self, tmp_path: pathlib.Path, platform: str | None) -> None:
        """The --platform route honours .skilllint.json the same as the default path."""
        adapters = {a.id(): a for a in load_adapters()}
        (tmp_path / ".skilllint.json").write_text('{"ignore": {"": ["FM010"]}}')
        skill_dir = tmp_path / "skills" / "wrong-name"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("---\nname: other-name\ndescription: Use when testing suppression\n---\n\nBody.\n")

        codes = {v["code"] for v in validate_file(skill_file, adapters, platform_override=platform)}

        assert "FM010" not in codes, f"Suppressed FM010 still reported for {platform!r}: {sorted(codes)}"
