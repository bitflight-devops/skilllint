"""Read-only content quality and token validators.

These validators parse or measure individual content files and package existing
rule findings into ``ValidationResult``. They do not mutate files, scan plugin
trees, invoke external processes, or own CLI orchestration.
"""

from __future__ import annotations

import operator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from skilllint.scan_session import ScanSession

from ruamel.yaml import YAMLError

from skilllint.file_types import FileType
from skilllint.frontmatter_core import extract_frontmatter
from skilllint.frontmatter_delimiters import markdown_body
from skilllint.frontmatter_yaml import _safe_load_yaml
from skilllint.models import ValidationIssue, ValidationResult, YamlValue
from skilllint.plugin_layouts import resolve_plugin_root
from skilllint.policy import DEFAULT_THRESHOLDS, ValidationPolicy, _resolve_policy, is_rule_enabled, merge_cli_preset
from skilllint.rule_registry import rule_reference
from skilllint.rules.sk_series import check_sk004, check_sk005, check_sk010
from skilllint.rules.tc_series import check_tc001
from skilllint.scan_runtime import _build_gitignore_set, _glob_excluding, _is_ignored, _load_ignore_patterns
from skilllint.source_location import SourceLocation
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
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(
                ValidationIssue(
                    field="(file)",
                    severity="error",
                    message=f"Could not read file: {exc}",
                    code="FM002",
                    docs_url=rule_reference("FM002"),
                    source_location=SourceLocation(path=path),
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
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(
                ValidationIssue(
                    field="(file)",
                    severity="error",
                    message=f"Could not read file: {exc}",
                    code="FM002",
                    docs_url=rule_reference("FM002"),
                    source_location=SourceLocation(path=path),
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
        except (OSError, UnicodeDecodeError) as exc:
            error = ValidationIssue(
                field="(file)",
                severity="error",
                message=f"Could not read file: {exc}",
                code="FM002",
                docs_url=rule_reference("FM002"),
                source_location=SourceLocation(path=path),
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
        except (OSError, UnicodeDecodeError):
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
        """Initialize prose validator scoped by file type."""
        del platform
        self.file_type = file_type

    @staticmethod
    def _plugin_root_for(path: Path) -> Path:
        return resolve_plugin_root(path)

    @staticmethod
    def _has_nested_policy_config(refs_dir: Path) -> bool:
        return (refs_dir / ".skilllint.json").is_file() or any(refs_dir.rglob(".skilllint.json"))

    def _collect_enabled_targets(
        self,
        path: Path,
        policy: ValidationPolicy | None,
        policy_cache: dict[str, tuple[ValidationPolicy, Path | None]],
        *,
        include_gitignore: bool = False,
        session: ScanSession | None = None,
    ) -> list[tuple[Path, str]]:
        detected = self.file_type if self.file_type is not None else FileType.detect_file_type(path)
        primary_enabled = is_rule_enabled("SK010", policy)

        if detected == FileType.REFERENCE or (
            detected not in {FileType.SKILL, FileType.PLUGIN}
            and path.name != "SKILL.md"
            and path.is_file()
            and path.suffix.lower() == ".md"
        ):
            if primary_enabled and path.is_file() and not path.is_symlink():
                return [(path, path.name)]
            return []

        targets: list[tuple[Path, str]] = []
        base_dir: Path | None = None
        if detected == FileType.SKILL or path.name == "SKILL.md":
            if primary_enabled and path.is_file() and not path.is_symlink():
                targets.append((path, path.name))
            base_dir = path.parent
        elif detected == FileType.PLUGIN:
            base_dir = self._plugin_root_for(path)

        if (
            base_dir is not None
            and (refs_dir := base_dir / "references").is_dir()
            and not refs_dir.is_symlink()
            and (primary_enabled or self._has_nested_policy_config(refs_dir))
        ):
            candidates = [
                ref_path
                for ref_path in _glob_excluding(refs_dir, "**/*.md")
                if not ref_path.is_symlink() and ref_path.is_file()
            ]
            enabled_candidates: list[tuple[Path, ValidationPolicy | None]] = []
            for ref_path in candidates:
                ref_policy = self._policy_for_target(ref_path, path, policy, policy_cache)
                if is_rule_enabled("SK010", ref_policy):
                    enabled_candidates.append((ref_path, ref_policy))

            if enabled_candidates:
                candidate_paths = [p for p, _ in enabled_candidates]
                if session is not None:
                    kept_paths = set(session.filter_ignored_paths(candidate_paths, base_dir))
                else:
                    ignore_patterns = _load_ignore_patterns()
                    gitignored = set() if include_gitignore else _build_gitignore_set(candidate_paths, base_dir)
                    kept_paths = {
                        p
                        for p in candidate_paths
                        if str(p.resolve()) not in gitignored
                        and not (ignore_patterns and _is_ignored(p, ignore_patterns))
                    }
                ref_targets = [
                    (ref_path, ref_path.relative_to(base_dir).as_posix())
                    for ref_path, _ in enabled_candidates
                    if ref_path in kept_paths
                ]
                targets.extend(sorted(ref_targets, key=operator.itemgetter(1)))
        return targets

    @staticmethod
    def _policy_for_target(
        target_path: Path,
        primary_path: Path,
        primary_policy: ValidationPolicy | None,
        cache: dict[str, tuple[ValidationPolicy, Path | None]],
    ) -> ValidationPolicy | None:
        if target_path == primary_path:
            return primary_policy
        ref_policy, ref_root = _resolve_policy(target_path, cache)
        if ref_root is None:
            return primary_policy
        if primary_policy is not None and ref_policy.explicit_preset is None and not ref_policy.enable:
            return ValidationPolicy(
                thresholds=ref_policy.thresholds,
                severity=ref_policy.severity,
                ignore=ref_policy.ignore,
                preset=primary_policy.preset,
                enable=primary_policy.enable,
                cli_preset=primary_policy.cli_preset,
                explicit_preset=primary_policy.explicit_preset,
            )
        cli_preset = primary_policy.cli_preset if primary_policy is not None else None
        return merge_cli_preset(ref_policy, cli_preset)

    def validate(
        self,
        path: Path,
        policy: ValidationPolicy | None = None,
        *,
        policy_cache: dict[str, tuple[ValidationPolicy, Path | None]] | None = None,
        include_gitignore: bool = False,
        session: ScanSession | None = None,
    ) -> ValidationResult:
        """Validate SKILL.md, references/*.md, or plugin-root references/*.md for SK010."""
        errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        info: list[ValidationIssue] = []
        shared_cache = (
            session.policy_cache if session is not None else (policy_cache if policy_cache is not None else {})
        )
        effective_inc_git = session.include_gitignore if session is not None else include_gitignore
        effective_policy = session.policy_for(path) if session is not None else policy
        for target_path, field_name in self._collect_enabled_targets(
            path, effective_policy, shared_cache, include_gitignore=effective_inc_git, session=session
        ):
            target_policy = self._policy_for_target(target_path, path, policy, shared_cache)
            try:
                content = target_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            issues = check_sk010(content, target_path, field=field_name)
            if target_policy is not None and target_policy.severity:
                configured_sev = target_policy.severity.get("SK010")
                if configured_sev in {"error", "warning", "info"}:
                    issues = [i.model_copy(update={"severity": configured_sev}) for i in issues]
            for i in issues:
                if i.severity == "error":
                    errors.append(i)
                elif i.severity == "info":
                    info.append(i)
                else:
                    warnings.append(i)
        return ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=info)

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
