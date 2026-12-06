"""Rule truth classification tests.

Tests that verify the severity assignments for FM/AS rule families
are correct based on the Rule Truth Classification (S04 — M002).

Justified errors (genuine schema violations):
  FM003 — frontmatter required
  FM005 — field type mismatch

Downgraded to warning (runtime-accepted patterns):
  FM004 — multiline YAML accepted by runtime
  FM007 — Claude agent/command tools as a YAML array is a style warning

"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

from skilllint.plugin_validator import FM003, FM004, FM005, FM007, ErrorCode, FrontmatterValidator, ValidationIssue


def _find_issue_by_code(result, code: str | ErrorCode) -> ValidationIssue | None:
    """Find first issue with given code from validation result."""
    code_str = str(code)
    for issue in result.errors + result.warnings + result.info:
        if str(issue.code) == code_str:
            return issue
    return None


class TestRuleTruthClassification:
    """Test severity assignments for rule truth classification."""

    # -------------------------------------------------------------------------
    # FM004: Multiline YAML syntax — should be WARNING
    # -------------------------------------------------------------------------

    def test_fm004_multiline_yaml_is_warning(self, tmp_path: Path) -> None:
        """FM004 (multiline YAML) should have severity 'warning'.

        Rationale: Claude Code runtime accepts multiline YAML syntax.
        This is a style preference, not a schema requirement.
        """
        skill_md = tmp_path / "SKILL.md"
        skill_md.write_text(
            dedent("""\
            ---
            description: >-
              This is a multiline description
              that uses the fold indicator
            ---

            # Content
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(skill_md)

        fm004 = _find_issue_by_code(result, FM004)
        assert fm004 is not None, "Expected FM004 violation for multiline YAML"
        assert fm004.severity == "warning", f"FM004 should be warning (runtime-accepted pattern), got {fm004.severity}"

    # -------------------------------------------------------------------------
    # FM007: Tools field as YAML array — should be WARNING
    # -------------------------------------------------------------------------

    def test_fm007_tools_yaml_array_is_warning(self, tmp_path: Path) -> None:
        """FM007 (tools as YAML array) should have severity 'warning'.

        Rationale: Claude Code runtime accepts YAML arrays for tools field.
        This is a format preference, not a hard requirement.
        """
        command = tmp_path / "commands/demo.md"
        command.parent.mkdir()
        command.write_text(
            dedent("""\
            ---
            description: Test command with YAML array tools
            allowed-tools:
              - Read
              - Write
              - Bash
            ---

            # Content
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(command)

        fm007 = _find_issue_by_code(result, FM007)
        assert fm007 is not None, "Expected FM007 violation for YAML array tools"
        assert fm007.severity == "warning", f"FM007 should be warning (runtime-accepted pattern), got {fm007.severity}"

    # -------------------------------------------------------------------------
    # FM003: Missing frontmatter — should be ERROR (justified)
    # -------------------------------------------------------------------------

    def test_fm003_missing_frontmatter_is_error(self, tmp_path: Path) -> None:
        """FM003 (no frontmatter) should have severity 'error'.

        Rationale: Agents/skills/commands genuinely require frontmatter
        to function. This is a schema requirement.
        """
        skill_md = tmp_path / "SKILL.md"
        skill_md.write_text(
            dedent("""\
            # Content without frontmatter

            This file has no YAML frontmatter.
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(skill_md)

        fm003 = _find_issue_by_code(result, FM003)
        assert fm003 is not None, "Expected FM003 violation for missing frontmatter"
        assert fm003.severity == "error", f"FM003 should be error (frontmatter required), got {fm003.severity}"

    # -------------------------------------------------------------------------
    # FM005: Field type mismatch — should be ERROR (justified)
    # -------------------------------------------------------------------------

    def test_fm005_type_mismatch_is_error(self, tmp_path: Path) -> None:
        """FM005 (type mismatch) should have severity 'error'.

        Rationale: Type mismatches are genuine schema violations.
        A boolean field with a string value is invalid.
        """
        skill_md = tmp_path / "SKILL.md"
        # `description` is typed `str` on SkillFrontmatter; a mapping value makes
        # Pydantic raise string_type, which _pydantic_error_to_validation_issue
        # maps to FM005.
        skill_md.write_text(
            dedent("""\
            ---
            name: fm005-skill
            description:
              nested: value
            ---

            # Content
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(skill_md)

        fm005 = _find_issue_by_code(result, FM005)
        assert fm005 is not None, f"Expected FM005 for a type mismatch, got: {result.errors}"
        assert fm005.severity == "error", f"FM005 should be error (schema violation), got {fm005.severity}"
        assert result.passed is False


class TestRuleTruthDoesNotRegress:
    """Test that severity changes don't break validation flow."""

    def test_multiline_yaml_with_valid_content_passes_validation(self, tmp_path: Path) -> None:
        """Files with FM004 warnings should still pass validation.

        The severity downgrade means FM004 is a warning, not a failure.
        """
        skill_md = tmp_path / "SKILL.md"
        skill_md.write_text(
            dedent("""\
            ---
            description: >-
              A valid multiline description
            ---

            # Valid Content

            This skill has valid frontmatter with multiline syntax.
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(skill_md)

        # Should pass because FM004 is now a warning
        assert result.passed is True, "Validation should pass when only FM004 warning is present"

    def test_yaml_array_tools_with_valid_content_passes_validation(self, tmp_path: Path) -> None:
        """Files with FM007 warnings should still pass validation.

        The severity downgrade means FM007 is a warning, not a failure.
        """
        command = tmp_path / "commands/demo.md"
        command.parent.mkdir()
        command.write_text(
            dedent("""\
            ---
            description: A valid command with array tools
            allowed-tools:
              - Read
              - Write
            ---

            # Valid Content
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(command)

        fm007 = _find_issue_by_code(result, FM007)
        assert fm007 is not None
        assert fm007.platform == "claude-code"
        # The runtime-accepted command form remains non-blocking.
        assert result.passed is True, "Validation should pass when only FM007 warning is present"


class TestSeverityRoutingIntegration:
    """Integration tests for severity routing with fixture files."""

    def test_valid_skill_fixture_produces_no_errors(self) -> None:
        """The valid_skill.md fixture should produce no errors.

        This validates that a well-formed skill file passes validation.
        """
        fixture_path = Path(__file__).parent / "fixtures" / "claude_code" / "valid_skill.md"
        assert fixture_path.exists(), f"Fixture not found: {fixture_path}"

        validator = FrontmatterValidator()
        result = validator.validate(fixture_path)

        assert result.passed is True, f"valid_skill.md should pass validation, got errors: {result.errors}"
        assert len(result.errors) == 0, f"valid_skill.md should have no errors, got: {[e.code for e in result.errors]}"

    def test_fm004_fm007_patterns_route_to_warnings_not_errors(self, tmp_path: Path) -> None:
        """FM004 and FM007 patterns should produce warnings, not errors.

        This is the core integration test for the severity downgrade:
        - FM004 (multiline YAML) → warning
        - FM007 (tools as YAML array) → warning

        The file should pass validation because warnings don't block.
        """
        # FM007 is a Claude command style check, distinct from the portable
        # allowed-tools string constraint on SKILL.md.
        command = tmp_path / "commands/integration-test.md"
        command.parent.mkdir()
        command.write_text(
            dedent("""\
            ---
            name: integration-test-skill
            description: >-
              This skill uses multiline YAML syntax
              which was previously an error but is now a warning
            allowed-tools:
              - Read
              - Write
              - Bash
            ---

            # Integration Test Skill

            This skill has both FM004 and FM007 patterns.
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(command)

        # Should pass because FM004/FM007 are warnings
        assert result.passed is True, "Validation should pass when only FM004/FM007 warnings are present"

        # FM004 should be in warnings, not errors
        fm004_in_warnings = any(str(w.code) == "FM004" for w in result.warnings)
        fm004_in_errors = any(str(e.code) == "FM004" for e in result.errors)
        assert fm004_in_warnings is True, "FM004 should be in warnings list"
        assert fm004_in_errors is False, "FM004 should NOT be in errors list"

        # FM007 should be in warnings, not errors
        fm007_in_warnings = any(str(w.code) == "FM007" for w in result.warnings)
        fm007_in_errors = any(str(e.code) == "FM007" for e in result.errors)
        assert fm007_in_warnings is True, "FM007 should be in warnings list"
        assert fm007_in_errors is False, "FM007 should NOT be in errors list"

    def test_fm003_missing_frontmatter_remains_error(self, tmp_path: Path) -> None:
        """FM003 (missing frontmatter) should remain an error.

        This verifies that justified hard failures are NOT downgraded.
        """
        skill_md = tmp_path / "SKILL.md"
        skill_md.write_text(
            dedent("""\
            # No Frontmatter Here

            This file has no YAML frontmatter at all.
        """)
        )

        validator = FrontmatterValidator()
        result = validator.validate(skill_md)

        # Should fail because FM003 is a genuine error
        assert result.passed is False, "Validation should fail when FM003 error is present"

        # FM003 should be in errors, not warnings
        fm003_in_errors = any(str(e.code) == "FM003" for e in result.errors)
        assert fm003_in_errors is True, "FM003 should be in errors list"
