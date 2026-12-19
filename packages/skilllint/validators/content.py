"""Read-only content quality and token validators.

These validators parse or measure individual content files and package existing
rule findings into ``ValidationResult``. They do not mutate files, scan plugin
trees, invoke external processes, or own CLI orchestration.
"""

from __future__ import annotations

import operator
from pathlib import Path

from ruamel.yaml import YAMLError

from skilllint.file_types import FileType
from skilllint.frontmatter_core import extract_frontmatter
from skilllint.frontmatter_delimiters import markdown_body
from skilllint.frontmatter_yaml import _safe_load_yaml
from skilllint.models import ValidationIssue, ValidationResult, YamlValue
from skilllint.plugin_manifest import load_plugin_json
from skilllint.policy import DEFAULT_THRESHOLDS, ValidationPolicy, is_rule_enabled
from skilllint.rule_registry import rule_reference
from skilllint.rules.sk_series import check_sk004, check_sk005, check_sk010
from skilllint.rules.tc_series import check_tc001
from skilllint.scan_runtime import _glob_excluding, _layout_manifest_paths, is_plugin_layout_root
from skilllint.token_counter import TOKEN_ERROR_THRESHOLD, TOKEN_WARNING_THRESHOLD, count_tokens


def _coerce_validation_issues(issues: list[ValidationIssue]) -> list[ValidationIssue]:
    """Normalize issue instances to the canonical shared model class.

    Returns:
        Equivalent issues re-instantiated as ``ValidationIssue``.
    """
    return [
        issue
        if type(issue) is ValidationIssue
        else ValidationIssue.model_validate({
            **issue.model_dump(),
            "authority": issue.authority,
            "source_location": issue.source_location,
        })
        for issue in issues
    ]


class DescriptionValidator:
    """Validate description-field quality for capability frontmatter."""

    def __init__(self, file_type: FileType = FileType.SKILL, platform: str | None = None) -> None:
        """Initialize with the capability file type.

        Args:
            file_type: File type used to scope SK004/SK005 checks.
        """
        self.file_type = file_type
        self.platform = platform

    def validate(self, path: Path) -> ValidationResult:
        """Validate description quality.

        Args:
            path: Path to a frontmatter-bearing file.

        Returns:
            Result containing description-quality warnings or read errors.
        """
        errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        info: list[ValidationIssue] = []

        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(
                ValidationIssue(
                    field="(file)",
                    severity="error",
                    message=f"Could not read file: {exc}",
                    code="FM002",
                    docs_url=rule_reference("FM002"),
                )
            )
            return ValidationResult(passed=False, errors=errors, warnings=warnings, info=info)

        frontmatter_text, _start_line, _end_line = extract_frontmatter(content)
        if frontmatter_text is None:
            return ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)

        try:
            data = _safe_load_yaml(frontmatter_text)
        except YAMLError:
            return ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)

        if not isinstance(data, dict):
            return ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)

        description = data.get("description")
        if description is None or not isinstance(description, str):
            return ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)

        self._check_description_quality(data, description, warnings)
        return ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=info)

    def _check_description_quality(
        self, data: dict[str, YamlValue], description: str, warnings: list[ValidationIssue]
    ) -> None:
        """Append SK004/SK005 warnings for the description.

        Args:
            data: Parsed frontmatter mapping.
            description: Frontmatter description value.
            warnings: Mutable warning sink.
        """
        if self.platform in {"claude-code", "claude_code"} and self.file_type == FileType.SKILL:
            # CC005 owns Claude's combined listing/default cap. Portable SK004
            # and SK005 retain their separate standard/style profile.
            return
        frontmatter: dict[str, object] = {
            "description": description,
            "disable-model-invocation": data.get("disable-model-invocation"),
        }
        sentinel = Path()
        file_type_str = self.file_type.value
        warnings.extend(_coerce_validation_issues(check_sk004(frontmatter, sentinel, file_type_str)))
        warnings.extend(_coerce_validation_issues(check_sk005(frontmatter, sentinel, file_type_str)))

    def can_fix(self) -> bool:
        """Return False; description quality requires author judgement."""
        return False

    def fix(self, path: Path) -> list[str]:
        """Reject automatic description repair.

        Raises:
            NotImplementedError: Always; description writing is manual.
        """
        raise NotImplementedError(
            "Description validation cannot be auto-fixed. Writing quality descriptions requires human judgment."
        )


class ComplexityValidator:
    """Validate skill body complexity using token thresholds."""

    def validate(self, path: Path, policy: ValidationPolicy | None = None) -> ValidationResult:
        """Validate SKILL.md body complexity.

        Args:
            path: Path to SKILL.md.
            policy: Optional resolved policy for token thresholds.

        Returns:
            Result containing SK006/SK007 findings or read errors.
        """
        errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        info: list[ValidationIssue] = []

        if path.name != "SKILL.md":
            return ValidationResult(passed=True, errors=errors, warnings=warnings, info=info)

        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(
                ValidationIssue(
                    field="(file)",
                    severity="error",
                    message=f"Could not read file: {exc}",
                    code="FM002",
                    docs_url=rule_reference("FM002"),
                )
            )
            return ValidationResult(passed=False, errors=errors, warnings=warnings, info=info)

        body_tokens = count_tokens(markdown_body(content))
        thresholds = policy.thresholds if policy is not None else DEFAULT_THRESHOLDS
        warning_threshold = thresholds.get("SK006", TOKEN_WARNING_THRESHOLD)
        error_threshold = thresholds.get("SK007", TOKEN_ERROR_THRESHOLD)
        if body_tokens > error_threshold:
            errors.append(
                ValidationIssue(
                    field="complexity",
                    severity="error",
                    message=f"Skill body exceeds token limit ({body_tokens} tokens > {error_threshold} threshold)",
                    code="SK007",
                    docs_url=rule_reference("SK007"),
                    suggestion="Run /plugin-creator:refactor-skill to split into multiple smaller skills",
                )
            )
        elif body_tokens > warning_threshold:
            warnings.append(
                ValidationIssue(
                    field="complexity",
                    severity="warning",
                    message=f"Skill body is large ({body_tokens} tokens > {warning_threshold} threshold)",
                    code="SK006",
                    docs_url=rule_reference("SK006"),
                    suggestion="This skill is larger than Anthropic's official skills. Review whether content can be moved to references/ or if the skill covers multiple domains that could be separated",
                )
            )

        return ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=info)

    def can_fix(self) -> bool:
        """Return False; reducing complexity requires restructuring content."""
        return False

    def fix(self, path: Path) -> list[str]:
        """Reject automatic complexity repair.

        Raises:
            NotImplementedError: Always; restructuring is manual.
        """
        raise NotImplementedError(
            "Complexity validation cannot be auto-fixed. "
            "Reducing complexity requires content restructuring and splitting skills."
        )


class MarkdownTokenCounter:
    """Count tokens for general markdown files without quality thresholds."""

    def validate(self, path: Path) -> ValidationResult:
        """Count tokens and report TC001.

        Args:
            path: Markdown path to measure.

        Returns:
            Passing TC001 result or a read error.
        """
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            error = ValidationIssue(
                field="(file)",
                severity="error",
                message=f"Could not read file: {exc}",
                code="FM002",
                docs_url=rule_reference("FM002"),
            )
            return ValidationResult(passed=False, errors=[error], warnings=[], info=[])
        return ValidationResult(passed=True, errors=[], warnings=[], info=check_tc001(content))

    def count_file_tokens(self, path: Path, *, body_only: bool = False) -> int | None:
        """Count tokens in a file for programmatic use.

        Args:
            path: Path to markdown file.
            body_only: Strip frontmatter before counting when True.

        Returns:
            Token count, or None when the file cannot be read.
        """
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return None

        if body_only:
            return count_tokens(markdown_body(content))
        return count_tokens(content)

    def can_fix(self) -> bool:
        """Return False; token counting is read-only."""
        return False

    def fix(self, path: Path) -> list[str]:
        """Reject token-count auto-fixing.

        Raises:
            NotImplementedError: Always; token counting is read-only.
        """
        raise NotImplementedError("Token counting is read-only, no fixes to apply.")


class MarkdownProseValidator:
    """Validate Markdown prose paragraphs for mid-sentence hard wraps (SK010)."""

    def __init__(self, file_type: FileType | None = None, platform: str | None = None) -> None:
        """Initialize prose validator scoped by file type and optional platform."""
        self.file_type = file_type
        self.platform = platform.replace("_", "-") if platform is not None else None

    @staticmethod
    def _plugin_root_for(path: Path) -> Path:
        if path.is_dir():
            return path
        if is_plugin_layout_root(path.parent):
            return path.parent
        if is_plugin_layout_root(path.parent.parent):
            return path.parent.parent
        return path.parent

    @staticmethod
    def _reference_targets(base_dir: Path) -> list[tuple[Path, str]]:
        refs_dir = base_dir / "references"
        if not refs_dir.is_dir():
            return []
        targets: list[tuple[Path, str]] = []
        for ref_path in _glob_excluding(refs_dir, "**/*.md"):
            if ref_path.is_symlink() or not ref_path.is_file():
                continue
            targets.append((ref_path, ref_path.relative_to(base_dir).as_posix()))
        return sorted(targets, key=operator.itemgetter(1))

    def _collect_targets(self, path: Path) -> list[tuple[Path, str]]:
        detected = self.file_type if self.file_type is not None else FileType.detect_file_type(path)
        if detected == FileType.SKILL or path.name == "SKILL.md":
            targets: list[tuple[Path, str]] = []
            if path.is_file() and not path.is_symlink():
                targets.append((path, path.name))
            targets.extend(self._reference_targets(path.parent))
            return targets
        if detected == FileType.REFERENCE or (path.is_file() and path.suffix.lower() == ".md"):
            return [(path, path.name)] if path.is_file() and not path.is_symlink() else []
        if detected == FileType.PLUGIN:
            plugin_root = self._plugin_root_for(path)
            if not self._is_canonical_plugin_target(path, plugin_root):
                return []
            # Skip plugin-root references when root SKILL.md is also validated as
            # a skill target (which already checks plugin_root/references).
            if self._root_skill_validated_separately(plugin_root):
                return []
            return self._reference_targets(plugin_root)
        return []

    def _is_canonical_plugin_target(self, path: Path, plugin_root: Path) -> bool:
        if not path.is_file():
            return True
        # Query adapter-declared overlay manifests instead of hardcoding provider folders.
        platforms = frozenset({"claude-code", "codex"}) if self.platform is None else frozenset({self.platform})
        for manifest_rel in _layout_manifest_paths(platforms=platforms, overlay_only=True):
            candidate = plugin_root / manifest_rel
            if candidate.is_file():
                return path == candidate
        return True

    def _root_skill_validated_separately(self, plugin_root: Path) -> bool:
        if not (plugin_root / "SKILL.md").is_file():
            return False
        if self.platform is not None and self.platform != "claude-code":
            return False
        if (plugin_root / ".claude-plugin" / "plugin.json").is_file():
            if (plugin_root / "skills").is_dir():
                return False
            manifest = load_plugin_json(plugin_root)
            return manifest is None or manifest.get("skills") is None
        return self.platform is None

    def validate(self, path: Path, policy: ValidationPolicy | None = None) -> ValidationResult:
        """Validate SKILL.md, references/*.md, or plugin-root references/*.md for SK010."""
        if not is_rule_enabled("SK010", policy):
            return ValidationResult(passed=True, errors=[], warnings=[], info=[])

        warnings: list[ValidationIssue] = []
        for target_path, field_name in self._collect_targets(path):
            try:
                content = target_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            warnings.extend(check_sk010(content, target_path, field=field_name))
        return ValidationResult(passed=True, errors=[], warnings=warnings, info=[])

    def can_fix(self) -> bool:
        """Return False; joining wrapped prose requires author judgement."""
        return False

    def fix(self, path: Path) -> list[str]:
        """Reject automatic prose rewrapping.

        Raises:
            NotImplementedError: Always; prose editing is manual.
        """
        raise NotImplementedError("SK010 cannot be auto-fixed. Rewrapping prose requires author judgment.")


__all__ = ["ComplexityValidator", "DescriptionValidator", "MarkdownProseValidator", "MarkdownTokenCounter"]
