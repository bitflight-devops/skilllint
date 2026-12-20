"""Collection-level cross-skill evaluation (SK011 / SK012).

Owns cross-skill collection grouping, policy gating, and issue generation.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..adapters import ALL_RULE_SERIES, PlatformAdapter
from ..frontmatter_yaml import parse_skill_md
from ..models import ValidationIssue, ValidationResult
from ..plugin_layouts import _layout_manifest_paths, find_plugin_root_for_layouts
from ..rules.sk_series import _MIN_COLLECTION_SKILLS, SkillDescriptionProfile, check_sk011, check_sk012
from ..scan_runtime import FileResults, _ignore_path
from ..scan_session import ScanSession


def _skill_collection_key(skill_md_path: Path) -> str:
    abs_skill = Path(os.path.normpath(skill_md_path.absolute()))
    plugin_root = find_plugin_root_for_layouts(abs_skill, _layout_manifest_paths())
    if plugin_root is not None:
        return os.path.normpath(plugin_root.absolute())
    return os.path.normpath(abs_skill.parent.parent.absolute())


def _finalize_cross_skill_issue(issue: ValidationIssue, target_path: Path, session: ScanSession) -> ValidationIssue:
    issue_with_platform = issue if issue.platform is not None else issue.model_copy(update={"platform": "agentskills"})
    return session.remap_issue_severity(issue_with_platform, target_path)


def _collect_skill_profiles(
    results: FileResults,
) -> tuple[dict[str, list[tuple[Path, SkillDescriptionProfile, dict[str, object]]]], set[Path]]:
    collections: dict[str, list[tuple[Path, SkillDescriptionProfile, dict[str, object]]]] = {}
    seen_skill_files: set[str] = set()
    all_skill_paths: set[Path] = set()

    for result_key in results:
        skill_md_path = _ignore_path(result_key)
        if skill_md_path.name != "SKILL.md" or not skill_md_path.is_file() or skill_md_path.is_symlink():
            continue
        all_skill_paths.add(skill_md_path)
        norm_skill = os.path.normpath(skill_md_path.absolute())
        if norm_skill in seen_skill_files:
            continue
        seen_skill_files.add(norm_skill)
        frontmatter, _body, yaml_err, _colon_fields = parse_skill_md(skill_md_path)
        if yaml_err is not None or not frontmatter:
            continue
        name = str(frontmatter.get("name") or skill_md_path.parent.name)
        desc_val = frontmatter.get("description")
        description = desc_val if isinstance(desc_val, str) else ""
        disable_inv = frontmatter.get("disable-model-invocation") is True

        profile = SkillDescriptionProfile(
            name=name, path=skill_md_path, description=description, disable_model_invocation=disable_inv
        )
        collections.setdefault(_skill_collection_key(skill_md_path), []).append((result_key, profile, frontmatter))

    return collections, all_skill_paths


def evaluate_cross_skill_checks(
    results: FileResults,
    *,
    session: ScanSession,
    platform_override: str | None = None,
    adapters: dict[str, PlatformAdapter] | None = None,
) -> None:
    """Evaluate collection-level SK011/SK012 once per multi-skill plugin or skills/ group."""
    if platform_override is not None and adapters is not None:
        adapter = adapters.get(platform_override)
        if adapter is not None:
            series = adapter.applicable_rules()
            if "SK" not in series and ALL_RULE_SERIES not in series:
                return

    skill_paths = [
        p for rk in results if (p := _ignore_path(rk)).name == "SKILL.md" and p.is_file() and not p.is_symlink()
    ]
    if not any(session.is_enabled("SK011", p) or session.is_enabled("SK012", p) for p in skill_paths):
        return

    collections, _ = _collect_skill_profiles(results)

    for items in collections.values():
        active = [(k, p, fm) for k, p, fm in items if not p.disable_model_invocation and bool(p.description.strip())]
        if len(active) < _MIN_COLLECTION_SKILLS:
            continue

        active_profiles = [p for _, p, _ in active]
        # Only compute pairwise SK012 if at least one skill in this collection enables SK012
        sk012_needed = any(session.is_enabled("SK012", p.path) for p in active_profiles)
        sk012_by_path: dict[Path, list[ValidationIssue]] = check_sk012(active_profiles) if sk012_needed else {}

        for result_key, profile, frontmatter in active:
            candidates: list[ValidationIssue] = []
            if session.is_enabled("SK011", profile.path) and not session.is_suppressed(profile.path, "SK011"):
                candidates.extend(check_sk011(frontmatter, profile.path, sibling_count=len(active)))
            if session.is_enabled("SK012", profile.path) and not session.is_suppressed(profile.path, "SK012"):
                candidates.extend(sk012_by_path.get(profile.path, ()))

            if not candidates:
                continue

            remapped = [_finalize_cross_skill_issue(issue, profile.path, session) for issue in candidates]
            errors = [issue for issue in remapped if issue.severity == "error"]
            warnings = [issue for issue in remapped if issue.severity == "warning"]
            info = [issue for issue in remapped if issue.severity == "info"]
            results[result_key].append((
                "CrossSkillValidator",
                ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=info),
            ))


__all__ = ["evaluate_cross_skill_checks"]
