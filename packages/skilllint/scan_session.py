"""ScanSession: unified policy, ignore, gitignore, and diagnostic application.

Deep module encapsulating per-run caching and policy enforcement across
all discovery, validator, and reporting seams.
"""

from __future__ import annotations

import os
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
from .scan_runtime import _build_gitignore_set, _is_ignored, _load_ignore_patterns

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
    _gitignore_sets: dict[str, frozenset[str]] = field(default_factory=dict)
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

    def is_suppressed(self, path: Path, code: str) -> bool:
        """Return True when rule *code* is suppressed by ignore config for *path*."""
        config, root = self.ignore_config_for(path)
        return root is not None and _is_suppressed(config, path, root, code)

    def _get_ignore_patterns(self) -> list[str]:
        if not self._ignore_patterns_loaded:
            self._ignore_patterns = _load_ignore_patterns()
            self._ignore_patterns_loaded = True
        return self._ignore_patterns

    def is_gitignored(self, path: Path, base_dir: Path) -> bool:
        """Check if *path* is excluded by gitignore under *base_dir*."""
        if self.include_gitignore:
            return False
        base_key = os.path.normpath(base_dir.resolve().as_posix())
        if base_key not in self._gitignore_sets:
            try:
                self._gitignore_sets[base_key] = _build_gitignore_set([path], base_dir)
            except (OSError, RuntimeError):
                return False
        return str(path.resolve()) in self._gitignore_sets[base_key]

    def is_file_ignored(self, path: Path, base_dir: Path | None = None) -> bool:
        """Return True if *path* is gitignored or matches .pluginvalidatorignore."""
        patterns = self._get_ignore_patterns()
        if patterns and _is_ignored(path, patterns):
            return True
        return bool(base_dir is not None and self.is_gitignored(path, base_dir))

    def remap_issue_severity(self, issue: ValidationIssue, target_path: Path) -> ValidationIssue:
        """Remap *issue* severity using the policy governing *target_path*."""
        policy = self.policy_for(target_path)
        configured = policy.severity.get(str(issue.code))
        target_sev = _SEVERITY_LITERALS.get(configured or "")
        if target_sev is not None and target_sev != issue.severity:
            return issue.model_copy(update={"severity": target_sev})
        return issue

    def apply_policy(
        self, result: ValidationResult, target_path: Path, *, apply_ignore: bool = True
    ) -> ValidationResult:
        """Remap severity and apply ignore-suppression for *target_path*."""
        policy = self.policy_for(target_path)
        issues = [*result.errors, *result.warnings, *result.info]
        if policy.severity:
            issues = [self.remap_issue_severity(i, target_path) for i in issues]

        if apply_ignore:
            config, root = self.ignore_config_for(target_path)
            if root is not None:
                issues = [i for i in issues if not _is_suppressed(config, target_path, root, str(i.code))]

        errors = [i for i in issues if i.severity == "error"]
        warnings = [i for i in issues if i.severity == "warning"]
        info = [i for i in issues if i.severity == "info"]
        return ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=info)


__all__ = ["ScanSession"]
