"""Adapt Claude skill preprocessing checks to the validator protocol."""

from __future__ import annotations

from pathlib import Path

from skilllint.boundary.claude_skill_body_ingest import ingest_claude_body_metadata
from skilllint.models import ValidationResult
from skilllint.rules.claude_body_series import check_cb001, check_cb002


class ClaudeSkillBodyValidator:
    """Check Claude-specific source patterns without executing skill content."""

    def validate(self, path: Path) -> ValidationResult:
        """Return diagnostics for literal injection and permission-rule defects."""
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # The file/frontmatter owner reports FM002 for this same input.
            return ValidationResult(passed=True, errors=[], warnings=[], info=[])
        metadata = ingest_claude_body_metadata(content)
        issues = check_cb001(content, path, body_start=metadata.body_start, shell=metadata.shell)
        issues.extend(check_cb002(metadata.allowed_tools, metadata.disallowed_tools))
        errors = [issue for issue in issues if issue.severity == "error"]
        warnings = [issue for issue in issues if issue.severity == "warning"]
        return ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=[])

    def can_fix(self) -> bool:
        """Return False; permissions and embedded commands require author intent."""
        return False

    def fix(self, path: Path) -> list[str]:
        """Reject automatic changes to permissions or embedded commands."""
        raise NotImplementedError("Claude skill body checks cannot be auto-fixed")
