"""ScanSession: unified policy, ignore, gitignore, and diagnostic application.

Deep module encapsulating per-run caching and policy enforcement across
all discovery, validator, and reporting seams.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .models import ValidationIssue, ValidationResult
from .policy import (
    IgnoreConfig,
    PresetName,
    ValidationPolicy,
    _is_suppressed,
    _resolve_ignore_config,
    _resolve_policy,
    is_rule_enabled,
    merge_cli_preset,
)

_SEVERITY_LITERALS: dict[str, Literal["error", "warning", "info"]] = {
    "error": "error",
    "warning": "warning",
    "info": "info",
}


@dataclass(slots=True)
class ScanSession:
    """Encapsulates per-run CLI configuration, cached policies, and ignore rules."""

    cli_preset: PresetName | None = None
    include_gitignore: bool = False
    policy_cache: dict[str, tuple[ValidationPolicy, Path | None]] = field(default_factory=dict)
    ignore_cache: dict[str, tuple[IgnoreConfig, Path | None]] = field(default_factory=dict)
    _gitignored_paths: set[str] = field(default_factory=set)
    _gitchecked_paths: set[str] = field(default_factory=set)
    _ignore_patterns: list[str] = field(default_factory=list)
    _ignore_patterns_loaded: bool = False

    def policy_for(self, path: Path) -> ValidationPolicy:
        """Resolve effective policy for *path*, applying CLI preset overrides."""
        target_policy, _ = _resolve_policy(path, self.policy_cache)
        return merge_cli_preset(target_policy, self.cli_preset)

    def is_enabled(self, code: str, path: Path) -> bool:
        """Return True when rule *code* is enabled by the policy governing *path*."""
        return is_rule_enabled(code, self.policy_for(path))

    def ignore_config_for(self, path: Path) -> tuple[IgnoreConfig, Path | None]:
        """Resolve ignore dictionary and config root for *path*."""
        return _resolve_ignore_config(path, self.ignore_cache)

    def is_suppressed(self, path: Path, code: str, *, follow_file_symlinks: bool = True) -> bool:
        """Return True when rule *code* is suppressed by ignore config for *path*."""
        config, root = self.ignore_config_for(path)
        return root is not None and _is_suppressed(config, path, root, code, follow_file_symlinks=follow_file_symlinks)

    def _get_ignore_patterns(self) -> list[str]:
        if not self._ignore_patterns_loaded:
            from .scan_runtime import _load_ignore_patterns  # noqa: PLC0415

            self._ignore_patterns = _load_ignore_patterns()
            self._ignore_patterns_loaded = True
        return self._ignore_patterns

    def filter_ignored_paths(self, candidates: list[Path] | tuple[Path, ...], base_dir: Path) -> list[Path]:
        """Filter out candidates matching .pluginvalidatorignore or gitignore."""
        from .scan_runtime import _build_gitignore_set, _is_ignored  # noqa: PLC0415

        patterns = self._get_ignore_patterns()
        non_pv_ignored = [p for p in candidates if not (patterns and _is_ignored(p, patterns))]
        if not non_pv_ignored or self.include_gitignore:
            return non_pv_ignored

        unqueried = [p for p in non_pv_ignored if str(p.resolve()) not in self._gitchecked_paths]
        if unqueried:
            try:
                gitignored = _build_gitignore_set(unqueried, base_dir)
                self._gitignored_paths.update(gitignored)
                self._gitchecked_paths.update(str(p.resolve()) for p in unqueried)
            except (OSError, RuntimeError):
                pass

        return [p for p in non_pv_ignored if str(p.resolve()) not in self._gitignored_paths]

    def remap_issue_severity(self, issue: ValidationIssue, default_target_path: Path) -> ValidationIssue:
        """Remap *issue* severity using the policy governing its source location or *default_target_path*."""
        path = (
            issue.source_location.path
            if issue.source_location is not None and issue.source_location.path is not None
            else default_target_path
        )
        policy = self.policy_for(path)
        configured = policy.severity.get(str(issue.code))
        target_sev = _SEVERITY_LITERALS.get(configured or "")
        if target_sev is not None and target_sev != issue.severity:
            return issue.model_copy(update={"severity": target_sev})
        return issue

    def apply_policy(
        self, result: ValidationResult, default_target_path: Path, *, apply_ignore: bool = True
    ) -> ValidationResult:
        """Remap severity and apply ignore-suppression per issue location."""
        from .command_identity import command_map_name_identity  # noqa: PLC0415

        issues: list[ValidationIssue] = []
        for issue in (*result.errors, *result.warnings, *result.info):
            identity = command_map_name_identity(issue)
            if identity is not None:
                source, _field, _platform = identity
                if apply_ignore and self.is_suppressed(source, str(issue.code), follow_file_symlinks=False):
                    continue
                effective_path = source
            else:
                effective_path = (
                    issue.source_location.path
                    if issue.source_location is not None and issue.source_location.path is not None
                    else default_target_path
                )
                if apply_ignore and self.is_suppressed(effective_path, str(issue.code)):
                    continue
            issues.append(self.remap_issue_severity(issue, effective_path))

        errors = [i for i in issues if i.severity == "error"]
        warnings = [i for i in issues if i.severity == "warning"]
        info = [i for i in issues if i.severity == "info"]
        passed = result.passed if len(errors) == len(result.errors) else not errors
        return ValidationResult(passed=passed, errors=errors, warnings=warnings, info=info)


__all__ = ["ScanSession"]
