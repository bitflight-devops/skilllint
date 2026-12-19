"""Scan expansion and validation-loop orchestration.

Extracted from ``plugin_validator`` so the CLI entrypoint can delegate
path discovery, filtering, ignore-pattern handling, and the main
validation loop to a dedicated module without changing user-facing behavior.
"""

from __future__ import annotations

import fnmatch
import functools
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field as dataclass_field, replace
from pathlib import Path, PurePath
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, Any, Literal, NoReturn

import typer
from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

from .adapters import (
    ALL_RULE_SERIES,
    PlatformAdapter,
    PlatformPluginDiscovery,
    PluginLayout,
    load_adapters,
    matches_file,
)
from .boundary.component_references import (
    CommandReference,
    ComponentKind,
    ComponentReference,
    command_references_from_raw,
    component_references_from_raw,
)
from .claude_command_context import plugin_command_context, plugin_command_subtree_paths, registered_plugin_skill
from .command_identity import command_map_name_identity
from .file_types import FileType, ScanContext
from .frontmatter_yaml import parse_skill_md
from .models import SourceEntry, ValidationResult
from .plugin_manifest import _load_plugin_json
from .policy import (
    PresetName,
    ValidationPolicy,
    _is_suppressed,
    _resolve_ignore_config,
    _resolve_policy,
    is_rule_enabled,
    merge_cli_preset,
)
from .reporting import CIReporter, ConsoleReporter, FileResults, Reporter

if TYPE_CHECKING:
    from rich.console import Console

    from .models import AppliedFix, ValidationIssue

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FILTER_TYPE_MAP: dict[str, str] = {
    "skills": "**/skills/*/SKILL.md",
    "agents": "**/agents/*.md",
    "commands": "**/commands/**/*.md",
}

# Default patterns for auto-discovering validatable files in bare directories
DEFAULT_SCAN_PATTERNS: tuple[str, ...] = (
    "**/skills/*/SKILL.md",
    "**/agents/*.md",
    "**/commands/**/*.md",
    "**/.claude-plugin/plugin.json",
    "**/.claude-plugin/marketplace.json",
    # A Codex plugin manifest is its own target (not its root) so only the
    # PLUGIN validators that recognise .codex-plugin run on it (LK004).
    "**/.codex-plugin/plugin.json",
    "**/hooks/hooks.json",
    "**/CLAUDE.md",
)


KNOWN_PROVIDER_DIRS: frozenset[str] = frozenset({".claude", ".cursor", ".gemini", ".codex"})

# Directory names skilllint never scans into during discovery. `.git` and
# `node_modules` are the client-implementation guide's explicit recommendation
# (agentskills.io/client-implementation/adding-skills-support); `.venv` is the
# same class of irrelevant/vendored tree and is not reliably covered by the
# separate gitignore-based filter in run_validation_loop (that filter only
# applies when a git repo is present at all).
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset({".git", "node_modules", ".venv"})

PLUGIN_FILTER_TYPE_MAP: dict[str, str] = {
    "skills": "skills/*/SKILL.md",
    "agents": "agents/**/*.md",
    "commands": "commands/**/*.md",
}


# ---------------------------------------------------------------------------
# Plugin root anchors
# ---------------------------------------------------------------------------


def _find_anchor_dir(path: Path, marker_relpath: str) -> Path | None:
    """Walk upward from path looking for a marker relative to a root.

    Args:
        path: File or directory from which to start the ancestry walk.
        marker_relpath: Marker path relative to a candidate root.

    Returns:
        The nearest directory containing the marker, or None.
    """
    search_path = path.parent if path.is_file() else path
    for parent in [search_path, *search_path.parents]:
        if (parent / marker_relpath).exists():
            return parent
    return None


@functools.cache
def _cached_declared_plugin_layouts() -> tuple[tuple[str, tuple[PluginLayout, ...]], ...]:
    """Cache registered adapter plugin layouts across hot per-path scans."""
    return tuple((adapter.id(), _adapter_plugin_layouts(adapter)) for adapter in load_adapters())


def clear_declared_plugin_layouts_cache() -> None:
    """Clear the cached adapter plugin layout registry (used by test isolation)."""
    _cached_declared_plugin_layouts.cache_clear()


def _declared_plugin_layouts(
    adapters: Sequence[PlatformAdapter] | None = None,
) -> tuple[tuple[str, tuple[PluginLayout, ...]], ...]:
    """Return declared plugin layouts per adapter, caching only the default registry lookup."""
    if adapters is None:
        return _cached_declared_plugin_layouts()
    return tuple((adapter.id(), _adapter_plugin_layouts(adapter)) for adapter in adapters)


def _layout_manifest_paths(
    adapters: Sequence[PlatformAdapter] | None = None,
    *,
    platforms: frozenset[str] | None = None,
    overlay_only: bool = False,
    validation_target: Literal["root", "manifest"] | None = None,
) -> tuple[str, ...]:
    """Collect declared plugin manifest relative paths across adapters."""
    entries = _declared_plugin_layouts(adapters)
    paths: list[str] = []
    for adapter_id, layouts in entries:
        normalized_platform = adapter_id.replace("_", "-")
        if platforms is not None and normalized_platform not in platforms:
            continue
        for layout in layouts:
            if overlay_only and PurePath(layout.manifest_path).parts == ("plugin.json",):
                continue
            if validation_target is not None and layout.validation_target != validation_target:
                continue
            if layout.manifest_path not in paths:
                paths.append(layout.manifest_path)
    return tuple(paths)


def is_plugin_layout_root(
    directory: Path,
    adapters: Sequence[PlatformAdapter] | None = None,
    *,
    validation_target: Literal["root", "manifest"] | None = None,
) -> bool:
    """Return whether *directory* itself holds any declared plugin or marketplace manifest."""
    if not directory.is_dir():
        return False
    if validation_target != "manifest" and (directory / ".claude-plugin" / "marketplace.json").is_file():
        return True
    dir_name = Path(os.path.normpath(directory.absolute())).name
    is_overlay_metadata_dir = dir_name.startswith(".") and dir_name.endswith("-plugin")
    for manifest_path in _layout_manifest_paths(adapters, validation_target=validation_target):
        if PurePath(manifest_path).parts == ("plugin.json",) and is_overlay_metadata_dir:
            continue
        if (directory / manifest_path).is_file():
            return True
    return False


def find_plugin_root_for_layouts(path: Path, manifest_paths: Sequence[str]) -> Path | None:
    """Return the deepest ancestor directory holding any manifest in *manifest_paths*."""
    roots = [root for marker in manifest_paths if (root := _find_anchor_dir(path, marker)) is not None]
    return max(roots, key=lambda root: len(root.parts)) if roots else None


def find_plugin_dir(path: Path, adapters: Sequence[PlatformAdapter] | None = None) -> Path | None:
    """Return the nearest Claude plugin root containing plugin.json."""
    layouts = _layout_manifest_paths(adapters, platforms=frozenset({"claude-code"}))
    return find_plugin_root_for_layouts(path, layouts or (".claude-plugin/plugin.json",))


def find_link_scope_plugin_dir(path: Path, adapters: Sequence[PlatformAdapter] | None = None) -> Path | None:
    """Return the nearest copied-plugin root above *path* for LK004, or None."""
    layouts = _layout_manifest_paths(adapters, platforms=frozenset({"claude-code", "codex"}), overlay_only=True)
    return find_plugin_root_for_layouts(path, layouts)


def find_marketplace_dir(path: Path) -> Path | None:
    """Return the nearest marketplace root containing marketplace.json."""
    return _find_anchor_dir(path, ".claude-plugin/marketplace.json")


def resolve_plugin_root(path: Path) -> Path:
    """Return the plugin root directory for a plugin directory or manifest path."""
    if path.is_dir():
        return path
    if is_plugin_layout_root(path.parent):
        return path.parent
    if is_plugin_layout_root(path.parent.parent):
        return path.parent.parent
    return path.parent


def has_plugin_manifest(directory: Path) -> bool:
    """Return whether *directory* itself holds a declared plugin manifest (not marketplace-only)."""
    if not directory.is_dir():
        return False
    dir_name = Path(os.path.normpath(directory.absolute())).name
    is_overlay_metadata_dir = dir_name.startswith(".") and dir_name.endswith("-plugin")
    for manifest_path in _layout_manifest_paths():
        if PurePath(manifest_path).parts == ("plugin.json",) and is_overlay_metadata_dir:
            continue
        if (directory / manifest_path).is_file():
            return True
    return False


def _has_symlink_component(plugin_abs: Path, rel_path: Path) -> bool:
    """Return True if any directory segment between *plugin_abs* and *rel_path* is a symlink."""
    current = plugin_abs
    for part in rel_path.parts[:-1]:
        current /= part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                return True
        except OSError:
            return True
    return False


def _iter_git_plugin_candidates(plugin_root: Path, plugin_abs: Path) -> list[Path] | None:
    try:
        repo = Repo(plugin_abs, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError):
        return None
    repo_root = Path(repo.working_tree_dir).resolve() if repo.working_tree_dir is not None else None
    plugin_real = plugin_root.resolve()
    if repo_root is None or not plugin_real.is_relative_to(repo_root):
        return None
    rel_prefix = plugin_real.relative_to(repo_root).as_posix()
    ls_args = ["-z", "--cached", "--others", "--exclude-standard"]
    if rel_prefix != ".":
        ls_args.extend(["--", f":(literal){rel_prefix}"])
    try:
        raw = repo.git.ls_files(*ls_args, stdout_as_string=False, strip_newline_in_stdout=False)
        if not isinstance(raw, bytes):
            return None
        return [
            plugin_abs / (repo_root / os.fsdecode(item)).relative_to(plugin_real) for item in raw.split(b"\0") if item
        ]
    except (GitCommandError, ValueError):
        return None


def _iter_plugin_candidate_paths(plugin_root: Path) -> list[Path]:
    """Return candidate paths under *plugin_root* via git index/worktree or pruned os.walk."""
    plugin_abs = Path(os.path.normpath(plugin_root.absolute()))
    git_candidates = _iter_git_plugin_candidates(plugin_root, plugin_abs)
    if git_candidates is not None:
        return git_candidates

    candidates: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(plugin_root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]
        base = Path(dirpath)
        candidates.extend(base / name for name in filenames)
    return candidates


def enumerate_plugin_source_files(plugin_root: Path) -> list[SourceEntry]:
    """Enumerate regular non-symlinked source files in *plugin_root* with worktree byte sizes.

    Uses ``git`` tracked + untracked-non-ignored files when inside a Git
    repository, or ``os.walk(followlinks=False)`` otherwise, applying
    ``EXCLUDED_DIR_NAMES`` and ``.pluginvalidatorignore`` uniformly on both
    branches and skipping symlinks (files and intermediate directories) via
    ``lstat()``.
    """
    if not plugin_root.is_dir():
        return []
    plugin_abs = Path(os.path.normpath(plugin_root.absolute()))
    ignore_patterns = _load_ignore_patterns()
    entries: list[SourceEntry] = []
    seen_rel: set[str] = set()

    for candidate in _iter_plugin_candidate_paths(plugin_root):
        candidate_abs = Path(os.path.normpath(candidate.absolute()))
        if not candidate_abs.is_relative_to(plugin_abs):
            continue
        rel_obj = candidate_abs.relative_to(plugin_abs)
        rel_path = rel_obj.as_posix()
        if not rel_path or rel_path == "." or rel_path in seen_rel:
            continue
        if any(part in EXCLUDED_DIR_NAMES for part in PurePath(rel_path).parts[:-1]):
            continue
        if _has_symlink_component(plugin_abs, rel_obj):
            continue
        if ignore_patterns and _is_ignored(candidate, ignore_patterns):
            continue
        try:
            st = candidate.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        seen_rel.add(rel_path)
        entries.append(SourceEntry(path=candidate, rel_path=rel_path, size_bytes=st.st_size))

    return sorted(entries, key=lambda entry: entry.rel_path)


# ---------------------------------------------------------------------------
# Plugin manifest
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PluginManifest:
    """Parsed paths from plugin.json, if declared."""

    plugin_root: Path
    agents: list[str] | None = None
    commands: tuple[CommandReference, ...] | None = None
    skills: list[str] | None = None

    @property
    def is_manifest_driven(self) -> bool:
        """True if plugin.json declares any explicit paths."""
        return any(v is not None for v in (self.agents, self.commands, self.skills))


def _parse_plugin_manifest(plugin_root: Path) -> PluginManifest:
    """Read plugin.json and extract declared paths.

    If plugin.json has no path declarations, all fields are None
    (convention-driven mode). Returns all-None manifest on error.

    Args:
        plugin_root: Directory containing .claude-plugin/plugin.json.

    Returns:
        PluginManifest with parsed paths or None fields.
    """
    raw = _load_plugin_json(plugin_root)
    if raw is None:
        return PluginManifest(plugin_root=plugin_root)

    def _extract(key: ComponentKind) -> list[str] | None:
        references = component_references_from_raw(raw.get(key), key)
        return None if references is None else [reference.path for reference in references]

    return PluginManifest(
        plugin_root=plugin_root,
        agents=_extract("agents"),
        commands=command_references_from_raw(raw.get("commands")),
        skills=_extract("skills"),
    )


def _discover_manifest_skill_paths(root: Path, paths: list[str]) -> set[Path]:
    discovered: dict[Path, Path] = {}
    for rel in paths:
        reference = ComponentReference(rel)
        for target in reference.resolve(root, "skills").paths:
            # Explicit targets remain eligible; collection discovery keeps the
            # same excluded-directory policy as conventional glob expansion.
            if (
                target != reference.resolve_target(root)
                and target.is_file()
                and target.parent.name in EXCLUDED_DIR_NAMES
            ):
                continue
            discovered.setdefault(_ignore_path(target), target)
    return set(discovered.values())


def _discover_plugin_paths(manifest: PluginManifest) -> list[Path]:
    """Discover validatable files in a plugin directory.

    Two modes based on manifest.is_manifest_driven:
    - Manifest-driven: Resolve exactly the declared paths. No globbing.
    - Convention-driven: Glob at plugin root only (no ** recursion).

    Never recurses into skills/*/agents/ or skills/*/commands/.

    In manifest-driven mode, existing declared paths are added. Missing entries
    remain the responsibility of root-level registration validation.
    Convention-driven mode uses glob matching so only existing files appear.

    Args:
        manifest: Parsed plugin manifest with plugin_root and path lists.

    Returns:
        Sorted list of unique paths.
    """
    discovered: set[Path] = set()
    root = manifest.plugin_root

    if manifest.skills is not None:
        discovered.update(_discover_manifest_skill_paths(root, manifest.skills))
    discovered.update(path.parent for path in _glob_excluding(root, "skills/*/SKILL.md"))

    if manifest.agents is None:
        discovered.update(_glob_excluding(root, "agents/**/*.md"))
    else:
        for rel in manifest.agents:
            discovered.update(ComponentReference(rel).resolve(root, "agents").paths)
    commands = manifest.commands
    if commands is None:
        commands = (CommandReference(ComponentReference("./commands")),)
    discovered.update(
        target.path
        for reference in commands
        for target in reference.resolve(root).targets
        if not _is_within_excluded_dir(target.path.relative_to(root))
    )

    discovered.add(root)
    # A root SKILL.md is a fallback only; it is not another active skill
    # when the plugin has its normal skills directory or a skills key.
    if manifest.skills is None and not (root / "skills").is_dir() and (root / "SKILL.md").is_file():
        discovered.add(root / "SKILL.md")

    if (root / "hooks" / "hooks.json").exists():
        discovered.add(root / "hooks" / "hooks.json")
    if (root / "CLAUDE.md").exists():
        discovered.add(root / "CLAUDE.md")

    return sorted(discovered)


def _plugin_subtree_paths(directory: Path, command_paths: Sequence[Path]) -> list[Path]:
    """Keep independent plugin component roles in a selected command subtree."""
    selected = set(command_paths)
    root = find_plugin_dir(directory)
    if root is not None:
        base = Path(os.path.normpath(directory.absolute()))
        for target in _discover_plugin_paths(_parse_plugin_manifest(root)):
            identity = Path(os.path.normpath(target.absolute()))
            if identity.is_relative_to(base):
                selected.add(directory / identity.relative_to(base))
    if _is_skill_folder(directory) and directory / "SKILL.md" not in selected:
        selected.add(directory)
    return sorted(selected)


# ---------------------------------------------------------------------------
# Scan context detection
# ---------------------------------------------------------------------------


def detect_scan_context(directory: Path) -> ScanContext:
    """Identify the scan context of a directory.

    Decision order:
    1. If directory contains .claude-plugin/plugin.json -> PLUGIN
    2. If directory name matches a known provider prefix (.claude, .cursor,
       .gemini, etc.) -> PROVIDER
    3. Otherwise -> BARE

    Plugin check takes precedence over provider check: a .claude/ directory
    that also contains .claude-plugin/plugin.json is classified as PLUGIN.

    Args:
        directory: The target directory to classify.

    Returns:
        ScanContext enum value.
    """
    if (directory / ".claude-plugin" / "plugin.json").exists():
        return ScanContext.PLUGIN
    if directory.name in KNOWN_PROVIDER_DIRS:
        return ScanContext.PROVIDER
    return ScanContext.BARE


def _is_skill_folder(path: Path) -> bool:
    """Return whether *path* is a standalone folder-backed skill target."""
    skill = path / "SKILL.md"
    return path.is_dir() and skill.is_file() and FileType.detect_file_type(skill) == FileType.SKILL


def _is_within_excluded_dir(relative_path: Path) -> bool:
    """Return whether any component of *relative_path* is a directory skilllint skips.

    ``relative_path`` must already be relative to the directory being walked —
    checking components of an absolute/raw path would also match ancestor
    segments belonging to the scan root itself (e.g. a target explicitly
    named ``node_modules/my-plugin``), which is not what EXCLUDED_DIR_NAMES
    is for: it exists to avoid walking *into* a vendored tree during
    discovery, not to second-guess an explicitly named target.
    """
    return any(part in EXCLUDED_DIR_NAMES for part in relative_path.parts)


def _glob_excluding(directory: Path, pattern: str) -> list[Path]:
    """Glob *pattern* under *directory*, dropping matches under excluded dirs.

    Only path components discovered beneath *directory* are checked against
    EXCLUDED_DIR_NAMES, so an excluded name in the scan root's own ancestry
    does not suppress results.

    Returns:
        Matching paths, excluding any under a directory named in EXCLUDED_DIR_NAMES.
    """
    return [p for p in directory.glob(pattern) if not _is_within_excluded_dir(p.relative_to(directory))]


def _discover_provider_paths(directory: Path) -> list[Path]:
    """Discover validatable files in a provider directory.

    Uses the provider's known locations:
        {directory}/agents/**/*.md
        {directory}/skills/*/SKILL.md

    No other files in the provider tree are discovered as agents or skills.

    Args:
        directory: The provider directory (e.g., .claude/).

    Returns:
        Sorted list of unique paths.
    """
    discovered: set[Path] = set(_glob_excluding(directory, "agents/**/*.md"))
    discovered.update(_glob_excluding(directory, "commands/**/*.md"))
    discovered.update(path.parent for path in _glob_excluding(directory, "skills/*/SKILL.md"))
    return sorted(discovered)


def _discover_bare_paths(directory: Path) -> list[Path]:
    """Discover paths in a bare directory outside plugin/provider subtrees.

    Returns:
        Sorted validatable paths discovered outside nested plugin/provider roots.
    """
    discovered: set[Path] = set()
    plugin_roots: set[Path] = set()
    for plugin_json in _glob_excluding(directory, "**/.claude-plugin/plugin.json"):
        plugin_root = plugin_json.parent.parent
        plugin_roots.add(plugin_root)
        discovered.update(_discover_plugin_paths(_parse_plugin_manifest(plugin_root)))

    provider_roots: set[Path] = set()
    for provider_name in KNOWN_PROVIDER_DIRS:
        for provider_dir in _glob_excluding(directory, f"**/{provider_name}"):
            if not provider_dir.is_dir() or any(provider_dir.is_relative_to(root) for root in plugin_roots):
                continue
            provider_roots.add(provider_dir)
            discovered.update(_discover_provider_paths(provider_dir))

    covered_roots = plugin_roots | provider_roots
    skill_roots: set[Path] = set()
    for pattern in DEFAULT_SCAN_PATTERNS:
        for match in _glob_excluding(directory, pattern):
            if ".claude-plugin/" in pattern:
                # Both plugin.json and marketplace.json anchor a root two
                # levels up from the match (skilllint#118).
                candidate = match.parent.parent
            elif pattern.endswith("skills/*/SKILL.md") and FileType.detect_file_type(match) == FileType.SKILL:
                candidate = match.parent
                skill_roots.add(candidate)
            else:
                candidate = match
            # Commands beneath a skill belong to its supporting files, rather
            # than being separate installed command sources.
            if not any(candidate.is_relative_to(root) for root in covered_roots) and not any(
                parent in skill_roots for parent in candidate.parents
            ):
                discovered.add(candidate)
    return sorted(discovered)


# ---------------------------------------------------------------------------
# Path discovery and filtering
# ---------------------------------------------------------------------------


def _adapter_plugin_layouts(adapter: PlatformAdapter) -> tuple[PluginLayout, ...]:
    """Return optional plugin layouts without extending PlatformAdapter."""
    if isinstance(adapter, PlatformPluginDiscovery):
        return adapter.plugin_layouts()
    return ()


def _plugin_layout_matches(directory: Path, adapter: PlatformAdapter) -> list[tuple[Path, Path, PluginLayout]]:
    """Return (root, manifest, layout) triples owned by one adapter."""
    matches: list[tuple[Path, Path, PluginLayout]] = []
    for layout in _adapter_plugin_layouts(adapter):
        marker_parts = PurePath(layout.manifest_path).parts
        if not marker_parts:
            continue
        for manifest in _glob_excluding(directory, f"**/{layout.manifest_path}"):
            if not manifest.is_file():
                continue
            # Root plugin.json is the Agent Plugins portable manifest. A
            # provider overlay such as .claude-plugin/plugin.json or
            # .cursor-plugin/plugin.json is not another portable plugin rooted
            # inside that hidden metadata directory.
            if (
                marker_parts == ("plugin.json",)
                and manifest.parent.name.startswith(".")
                and manifest.parent.name.endswith("-plugin")
            ):
                continue
            root = manifest
            for _part in marker_parts:
                root = root.parent
            matches.append((root, manifest, layout))
    return matches


def _plugin_root_owners(directory: Path, adapters: Sequence[PlatformAdapter]) -> dict[Path, frozenset[str]]:
    """Map discovered plugin roots to every adapter that declares that layout.

    Returns:
        Plugin roots mapped to the adapter IDs that claim each root.
    """
    mutable: dict[Path, set[str]] = {}
    for adapter in adapters:
        for root, _manifest, _layout in _plugin_layout_matches(directory, adapter):
            mutable.setdefault(root, set()).add(adapter.id())
    return {root: frozenset(owners) for root, owners in mutable.items()}


def _nearest_plugin_root(candidate: Path, owners: dict[Path, frozenset[str]]) -> Path | None:
    """Return the deepest declared plugin root containing candidate."""
    roots = [root for root in owners if candidate == root or candidate.is_relative_to(root)]
    return max(roots, key=lambda root: len(root.parts)) if roots else None


def _platform_owns_candidate(candidate: Path, adapter: PlatformAdapter, owners: dict[Path, frozenset[str]]) -> bool:
    """Reject files inside a plugin root owned only by another platform.

    Returns:
        True when the candidate is unowned or owned by the selected adapter.
    """
    root = _nearest_plugin_root(candidate, owners)
    return root is None or adapter.id() in owners[root]


def _platform_plugin_targets(directory: Path, adapter: PlatformAdapter) -> set[Path]:
    """Return adapter-declared plugin validation targets under directory."""
    targets: set[Path] = set()
    for root, manifest, layout in _plugin_layout_matches(directory, adapter):
        if layout.validation_target == "root":
            targets.add(root)
        elif layout.validation_target == "manifest":
            targets.add(manifest)
    return targets


def _discover_validatable_paths(directory: Path) -> list[Path]:
    """Auto-discover validatable files using context-appropriate rules.

    Detects the scan context of the directory and dispatches to the
    appropriate discovery function:
    - PLUGIN: parse manifest and discover plugin-scoped paths
    - PROVIDER: discover agents/**/*.md only
    - BARE: handle nested plugins and providers, then apply DEFAULT_SCAN_PATTERNS
             for paths not covered by any plugin/provider subtree

    Args:
        directory: The directory to scan.

    Returns:
        Sorted list of unique paths suitable for validation.
    """
    context = detect_scan_context(directory)

    if context == ScanContext.PLUGIN:
        manifest = _parse_plugin_manifest(directory)
        return _discover_plugin_paths(manifest)

    if context == ScanContext.PROVIDER:
        return _discover_provider_paths(directory)

    if (commands := plugin_command_subtree_paths(directory)) is not None:
        return [
            path
            for path in _plugin_subtree_paths(directory, commands)
            if not _is_within_excluded_dir(path.relative_to(directory))
        ]

    if _is_skill_folder(directory):
        return (
            sorted({directory / "SKILL.md", *_discover_bare_paths(directory)})
            if is_plugin_layout_root(directory)
            else [directory]
        )

    if FileType.is_command_directory(directory):
        return sorted(
            path
            for path in _glob_excluding(directory, "**/*.md")
            if FileType.detect_file_type(path) == FileType.COMMAND
        )

    return _discover_bare_paths(directory)


def _platform_matching_paths(
    paths: list[Path],
    directory: Path,
    adapter: PlatformAdapter | None,
    platform_adapters: Sequence[PlatformAdapter] | None = None,
) -> list[Path]:
    if adapter is None:
        return paths

    adapter_universe = tuple(platform_adapters) if platform_adapters is not None else (adapter,)
    plugin_owners = _plugin_root_owners(directory, adapter_universe)
    semantic_targets = sorted(_discover_validatable_paths(directory), key=lambda path: len(path.parts), reverse=True)
    matched = [
        path
        for path in paths
        if path.is_file()
        and _platform_owns_candidate(path, adapter, plugin_owners)
        and not (adapter.id() == "claude_code" and _is_foreign_provider_target(path, directory))
        and (
            _matches_platform_path(adapter, path, directory)
            or (
                adapter.id() == "claude_code"
                and any(
                    (target.is_file() or _is_skill_folder(target) or _is_claude_marketplace_root(target))
                    and (path == target or path.is_relative_to(target))
                    for target in semantic_targets
                )
            )
        )
    ]
    return sorted({_semantic_platform_target(path, semantic_targets, adapter) for path in matched})


def _matches_platform_path(adapter: PlatformAdapter, candidate: Path, directory: Path) -> bool:
    relative_candidate = candidate.relative_to(directory)
    if _matches_platform_relative_path(adapter, relative_candidate):
        return True
    return any(
        _matches_platform_relative_path(adapter, candidate.relative_to(ancestor.parent))
        for ancestor in (directory, *directory.parents)
    )


def _matches_platform_relative_path(adapter: PlatformAdapter, candidate: Path) -> bool:
    if matches_file(adapter, candidate):
        return True
    return any(
        pattern.startswith("**/") and candidate.match(pattern.removeprefix("**/"))
        for pattern in adapter.path_patterns()
    )


def _plugin_manifest_target(candidate: Path, adapter: PlatformAdapter) -> Path | None:
    """Normalize an adapter-declared manifest to its validation target.

    Returns:
        The declared root/manifest target, or None when candidate is not one.
    """
    for layout in _adapter_plugin_layouts(adapter):
        marker_parts = PurePath(layout.manifest_path).parts
        if not marker_parts or tuple(candidate.parts[-len(marker_parts) :]) != marker_parts:
            continue
        root = candidate
        for _part in marker_parts:
            root = root.parent
        if layout.validation_target == "root":
            return root
        if layout.validation_target == "manifest":
            return candidate
    return None


def _semantic_platform_target(candidate: Path, semantic_targets: list[Path], adapter: PlatformAdapter) -> Path:
    if (plugin_target := _plugin_manifest_target(candidate, adapter)) is not None:
        return plugin_target
    if adapter.id() not in {"claude_code", "codex", "cursor"}:
        return candidate
    if adapter.id() == "codex" and candidate.name == "AGENTS.md":
        return candidate
    if adapter.id() == "claude_code":
        marketplace_root = next(
            (
                semantic_target
                for semantic_target in semantic_targets
                if _is_claude_marketplace_root(semantic_target)
                and candidate == semantic_target / ".claude-plugin" / "marketplace.json"
            ),
            None,
        )
        if marketplace_root is not None:
            return marketplace_root
    if candidate.suffix != ".md":
        return candidate
    return next(
        (
            semantic_target
            for semantic_target in semantic_targets
            if candidate == semantic_target or candidate.is_relative_to(semantic_target)
            if not (semantic_target / ".claude-plugin" / "plugin.json").is_file()
        ),
        candidate,
    )


def _is_manifest_declared_target(target: Path, directory: Path) -> bool:
    for plugin_root in target.parents:
        if plugin_root != directory and not plugin_root.is_relative_to(directory):
            break
        if not (plugin_root / ".claude-plugin" / "plugin.json").is_file():
            continue
        manifest = _parse_plugin_manifest(plugin_root)
        return manifest.is_manifest_driven and target in _discover_plugin_paths(manifest)
    return False


def _manifest_filter_type_is_malformed(raw_manifest: dict | None, filter_type: str) -> bool:
    if raw_manifest is None:
        return True
    if filter_type not in raw_manifest:
        return False
    declared_paths = raw_manifest[filter_type]
    if filter_type == "commands" and isinstance(declared_paths, dict):
        return False
    return not isinstance(declared_paths, (str, list)) or (
        isinstance(declared_paths, list) and any(not isinstance(path, str) for path in declared_paths)
    )


def _manifest_filter_type_paths(
    directory: Path, filter_type: str | None, adapter: PlatformAdapter | None
) -> list[Path]:
    if adapter is None or adapter.id() != "claude_code":
        return []
    if detect_scan_context(directory) != ScanContext.PLUGIN:
        return _command_subtree_skill_filter(directory, filter_type)
    manifest = _parse_plugin_manifest(directory)
    manifest_path = directory / ".claude-plugin" / "plugin.json"
    raw_manifest = _load_plugin_json(directory)
    kind: ComponentKind
    match filter_type:
        case "agents":
            kind = "agents"
            declared_paths = manifest.agents
        case "commands":
            kind = "commands"
            declared_paths = [reference.source.path for reference in manifest.commands or ()]
        case "skills":
            kind = "skills"
            declared_paths = manifest.skills
        case _:
            return []
    if _manifest_filter_type_is_malformed(raw_manifest, filter_type):
        return [manifest_path]
    if kind == "commands":
        commands = manifest.commands
        if commands is None:
            commands = (
                (CommandReference(ComponentReference("./commands")),) if (directory / "commands").is_dir() else ()
            )
        return _manifest_command_filter_paths(
            directory, commands, command_map=isinstance((raw_manifest or {}).get("commands"), dict)
        )
    return _manifest_component_filter_paths(directory, kind, declared_paths or [])


def _manifest_command_filter_paths(
    directory: Path, references: tuple[CommandReference, ...], *, command_map: bool
) -> list[Path]:
    """Resolve command filters with their file-only map provenance intact."""
    manifest_path = directory / ".claude-plugin" / "plugin.json"
    # Command maps can contain inline entries with no source path. Retain the
    # manifest target so filtering does not hide invalid map-entry contracts.
    targets: list[Path] = [manifest_path] if command_map else []
    for reference in references:
        resolved_commands = reference.resolve(directory)
        if resolved_commands.valid:
            targets.extend(
                target.path
                for target in resolved_commands.targets
                if not _is_foreign_provider_target(target.path, directory)
                and not _is_within_excluded_dir(target.path.relative_to(directory))
            )
        elif reference.source.resolve_target(directory) is not None:
            targets.append(manifest_path)
    return targets


def _manifest_component_filter_paths(directory: Path, kind: ComponentKind, declared_paths: list[str]) -> list[Path]:
    """Resolve skill/agent filters using their existing component semantics."""
    manifest_path = directory / ".claude-plugin" / "plugin.json"
    targets: list[Path] = []
    directory_root = directory.resolve()
    for declared_path in declared_paths:
        target = directory / declared_path
        if not target.resolve().is_relative_to(directory_root):
            continue
        if _is_foreign_provider_target(target, directory):
            continue
        resolved = ComponentReference(declared_path).resolve(directory, kind)
        if resolved.valid:
            paths = (
                sorted(_discover_manifest_skill_paths(directory, [declared_path]))
                if kind == "skills"
                else resolved.paths
            )
            targets.extend(paths)
        else:
            targets.append(manifest_path)
    return targets


def _command_subtree_skill_filter(directory: Path, filter_type: str | None) -> list[Path]:
    """Retain ordinary skill registrations beneath a command collection filter."""
    if filter_type != "skills" or plugin_command_subtree_paths(directory) is None:
        return []
    root = find_plugin_dir(directory)
    if root is None:
        return []
    plugin = Path(os.path.normpath(root.absolute()))
    targets: list[Path] = []
    for target in _plugin_subtree_paths(directory, ()):
        if _is_foreign_provider_target(target, directory) or _is_within_excluded_dir(target.relative_to(directory)):
            continue
        source = target / "SKILL.md" if target.is_dir() else target
        if registered_plugin_skill(Path(os.path.normpath(source.absolute())), plugin):
            targets.append(target)
    return targets


def _is_claude_marketplace_root(target: Path) -> bool:
    return (target / ".claude-plugin" / "marketplace.json").is_file()


def _is_foreign_provider_target(target: Path, directory: Path) -> bool:
    foreign_provider_roots = (KNOWN_PROVIDER_DIRS | {".agents"}) - {".claude"}
    return any(
        ancestor.name in foreign_provider_roots
        for ancestor in (target, *target.parents)
        if ancestor == directory or ancestor.is_relative_to(directory)
    )


def _matches_semantic_target(adapter: PlatformAdapter, target: Path, directory: Path) -> bool:
    if _is_foreign_provider_target(target, directory):
        return False
    if adapter.id() == "claude_code" and plugin_command_context(target) is not None:
        return True
    if (target / ".claude-plugin" / "plugin.json").is_file() or _is_claude_marketplace_root(target):
        return True
    if _is_manifest_declared_target(target, directory):
        return True
    if target.is_dir():
        return _is_skill_folder(target)
    relative_target = target.relative_to(directory)
    return _matches_platform_path(adapter, target, directory) or (
        target.suffix == ".md"
        and (
            target.name in {"CLAUDE.md", "SKILL.md"}
            or any(part in {"agents", "commands"} for part in relative_target.parts)
        )
    )


def _discover_platform_paths(
    directory: Path, adapter: PlatformAdapter, platform_adapters: Sequence[PlatformAdapter] | None = None
) -> list[Path]:
    adapter_universe = tuple(platform_adapters) if platform_adapters is not None else (adapter,)
    plugin_owners = _plugin_root_owners(directory, adapter_universe)

    if adapter.id() == "claude_code":
        return [
            target
            for target in _discover_validatable_paths(directory)
            if _platform_owns_candidate(target, adapter, plugin_owners)
            and _matches_semantic_target(adapter, target, directory)
        ]

    semantic_targets = sorted(_discover_validatable_paths(directory), key=lambda path: len(path.parts), reverse=True)
    discovered = _platform_plugin_targets(directory, adapter)
    for candidate in _glob_excluding(directory, "**/*"):
        if (
            not candidate.is_file()
            or not _platform_owns_candidate(candidate, adapter, plugin_owners)
            or not _matches_platform_path(adapter, candidate, directory)
        ):
            continue
        discovered.add(_semantic_platform_target(candidate, semantic_targets, adapter))
    return sorted(discovered)


def _validate_filter_options(filter_glob: str | None, filter_type: str | None) -> None:
    if filter_glob is not None and filter_type is not None:
        typer.echo("Error: --filter and --filter-type are mutually exclusive", err=True)
        raise typer.Exit(2) from None

    if filter_type is not None and filter_type not in FILTER_TYPE_MAP:
        valid = ", ".join(FILTER_TYPE_MAP)
        typer.echo(f"Error: --filter-type must be one of: {valid}", err=True)
        raise typer.Exit(2) from None


def _discover_unfiltered_paths(directory: Path, adapters: Sequence[PlatformAdapter] | None) -> list[Path]:
    """Combine ordinary targets and installed adapters' native file formats."""
    discovered = _discover_validatable_paths(directory)
    for adapter in adapters or ():
        discovered.extend(_discover_platform_paths(directory, adapter, adapters))
    return list(dict.fromkeys(discovered))


def _resolve_filter_glob(path: Path, filter_glob: str | None, filter_type: str | None) -> str | None:
    """Resolve type shortcuts with the scan target's existing structural context."""
    if filter_type is None:
        return filter_glob
    if path.is_dir() and filter_type == "commands" and FileType.is_command_directory(path):
        return "**/*.md"
    # Plugin dirs use root-only globs to avoid skill-internal agent/command files.
    if path.is_dir() and detect_scan_context(path) == ScanContext.PLUGIN:
        return PLUGIN_FILTER_TYPE_MAP.get(filter_type, FILTER_TYPE_MAP[filter_type])
    return FILTER_TYPE_MAP[filter_type]


def _resolve_filter_and_expand_paths(
    paths: list[Path],
    filter_glob: str | None,
    filter_type: str | None,
    *,
    platform_adapter: PlatformAdapter | None = None,
    platform_adapters: Sequence[PlatformAdapter] | None = None,
) -> tuple[list[Path], bool]:
    """Resolve filter options and expand directory paths.

    Validates mutual exclusion of --filter and --filter-type, resolves
    filter_type to glob pattern, and expands directories.

    Returns:
        Tuple of (expanded_paths, is_batch).

    Raises:
        typer.Exit: On invalid filter options.
    """
    _validate_filter_options(filter_glob, filter_type)

    manifest_adapters = (platform_adapter,) if platform_adapter is not None else tuple(platform_adapters or ())
    expanded_paths: list[Path] = []
    is_batch = False
    for path in paths:
        if (
            filter_type == "commands"
            and path.is_dir()
            and detect_scan_context(path) != ScanContext.PLUGIN
            and (command_paths := plugin_command_subtree_paths(path)) is not None
        ):
            matched = [target for target in command_paths if not _is_within_excluded_dir(target.relative_to(path))]
            expanded_paths.extend(_platform_matching_paths(matched, path, platform_adapter, platform_adapters))
            is_batch = True
            continue
        resolved_glob = _resolve_filter_glob(path, filter_glob, filter_type)
        if resolved_glob is not None and path.is_dir():
            matched = _glob_excluding(path, resolved_glob)
            if filter_type == "commands":
                # Filter the same active sources as an ordinary scan: a skill's
                # supporting files and manifest-replaced defaults are not commands.
                active_targets = set(_discover_validatable_paths(path))
                matched = [candidate for candidate in matched if candidate in active_targets]
            matched = _platform_matching_paths(matched, path, platform_adapter, platform_adapters)
            if filter_type == "skills" and platform_adapter is None:
                matched = [match.parent for match in matched]
            matched.extend(
                target
                for adapter in manifest_adapters
                for target in _manifest_filter_type_paths(path, filter_type, adapter)
            )
            expanded_paths.extend(dict.fromkeys(matched))
            is_batch = True
        elif resolved_glob is None and path.is_dir():
            if platform_adapter is None:
                # Unfiltered scans include native formats declared by every
                # installed adapter, preserving each adapter's plugin owners.
                expanded_paths.extend(_discover_unfiltered_paths(path, platform_adapters))
            else:
                expanded_paths.extend(_discover_platform_paths(path, platform_adapter, platform_adapters))
            is_batch = True
        else:
            expanded_paths.append(path)
    if platform_adapter is None:
        return expanded_paths, is_batch
    return list(dict.fromkeys(expanded_paths)), is_batch


# ---------------------------------------------------------------------------
# Ignore patterns
# ---------------------------------------------------------------------------


def _build_gitignore_set(paths: Sequence[Path], scan_base: Path | None) -> frozenset[str]:
    """Return the set of absolute path strings that git considers ignored.

    Uses Git's NUL-delimited path output once for all candidates. The line-based
    Repo.ignored() parser cannot preserve Git's quoting of Unicode filenames.
    Returns an empty frozenset when no git repo is found or paths is empty.

    Args:
        paths: Paths to test against git's ignore rules.
        scan_base: Directory used to locate the governing git repo. Evaluating
            from the scan base is important when scanning an external directory:
            files inside git worktrees nested under the scan root would otherwise
            resolve to their own repo, bypassing the parent repo's .gitignore rules.

    Returns:
        Frozenset of resolved absolute path strings that git would ignore.
    """
    if not paths or scan_base is None:
        return frozenset()
    anchor = scan_base
    try:
        repo = Repo(anchor, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError):
        return frozenset()
    try:
        with TemporaryFile() as candidates:
            candidates.write(b"\0".join(os.fsencode(path.resolve()) for path in paths) + b"\0")
            candidates.seek(0)
            ignored = repo.git.check_ignore(
                "--stdin", "-z", istream=candidates, stdout_as_string=False, strip_newline_in_stdout=False
            )
    except GitCommandError as error:
        if error.status == 1:
            return frozenset()
        raise
    if not isinstance(ignored, bytes):
        raise TypeError("git check-ignore did not return byte output")
    return frozenset(str(Path(os.fsdecode(path)).resolve()) for path in ignored.split(b"\0") if path)


def _load_ignore_patterns() -> list[str]:
    """Load glob patterns from .pluginvalidatorignore file.

    Searches for the ignore file in the following order:
    1. Current working directory (.pluginvalidatorignore)
    2. .claude/.pluginvalidatorignore

    Each line is a gitignore-style glob pattern. Lines starting with '#' are
    comments, blank lines are ignored.

    Returns:
        List of glob patterns to match against file paths.
    """
    candidates = [Path.cwd() / ".pluginvalidatorignore", Path.cwd() / ".claude" / ".pluginvalidatorignore"]
    for candidate in candidates:
        if candidate.is_file():
            lines = candidate.read_text(encoding="utf-8").splitlines()
            return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    return []


def _is_ignored(path: Path, patterns: list[str]) -> bool:
    """Check whether a path matches any ignore pattern.

    Patterns follow gitignore-style glob semantics:
    - ``**/templates/*.md`` matches any ``templates`` directory at any depth
    - ``plugins/foo/bar.md`` matches that exact relative path

    The path is tested as a POSIX string (forward slashes) so patterns work
    consistently across platforms.

    Args:
        path: File path to check (absolute or relative).
        patterns: Glob patterns loaded from .pluginvalidatorignore.

    Returns:
        True if the path matches any pattern and should be skipped.
    """
    path_str = path.as_posix()
    resolved_path = path.resolve()
    cwd = Path.cwd().resolve()
    for pattern in patterns:
        if fnmatch.fnmatch(path_str, pattern):
            return True
        # Also match against just the relative-to-cwd representation
        try:
            rel = resolved_path.relative_to(cwd).as_posix()
        except ValueError:
            rel = path_str
        if fnmatch.fnmatch(rel, pattern):
            return True
    return False


# ---------------------------------------------------------------------------
# Summary computation
# ---------------------------------------------------------------------------


def _compute_summary(all_results: FileResults) -> tuple[int, int, int, int]:
    """Compute validation summary statistics from file results.

    Returns:
        Tuple of (total_files, passed, failed, warnings).
    """
    total_files = len(all_results)
    passed = 0
    failed = 0
    warnings = 0
    for vr_list in all_results.values():
        all_passed = all(r.passed for _, r in vr_list)
        if all_passed:
            passed += 1
            if any(r.warnings for _, r in vr_list):
                warnings += 1
        else:
            failed += 1
    return total_files, passed, failed, warnings


def _compute_scan_base(paths: list[Path]) -> Path | None:
    """Return the common ancestor directory of *paths* for gitignore evaluation.

    Gitignore rules must be evaluated from the perspective of the repo that
    owns the scan root, not from inside each individual file's own repo.  This
    matters when the scan root contains git worktrees: a file inside a worktree
    would otherwise resolve to the worktree's repo and miss the parent repo's
    ``.gitignore`` entries (e.g. ``.claude/worktrees/``).

    Args:
        paths: Expanded list of paths to be scanned.

    Returns:
        The common ancestor path, or None when *paths* is empty.
    """
    if not paths:
        return None
    if len(paths) == 1:
        return paths[0]

    return Path(os.path.commonpath(paths))


# ---------------------------------------------------------------------------
# Validation loop
# ---------------------------------------------------------------------------

# Callback type aliases for dependency injection from plugin_validator.
# This avoids circular imports: plugin_validator imports scan_runtime,
# and passes its own functions as callbacks when calling run_validation_loop.
ValidateSinglePathFn = Callable[..., "FileResults"]
ValidateFileFn = Callable[[Path, dict[str, PlatformAdapter], str | None], list[dict]]
ViolationsToResultFn = Callable[[list[dict]], Any]


def _ignore_path(path: Path) -> Path:
    """Return the concrete skill file for ignore matching when applicable."""
    skill_file = path / "SKILL.md"
    return (
        skill_file
        if path.is_dir() and skill_file.is_file() and not is_plugin_layout_root(path, validation_target="root")
        else path
    )


def _normalize_parent_alias(path: Path) -> Path:
    """Resolve parent traversals before a fixer moves them, retaining the remaining spelling.

    Returns:
        The equivalent path after resolving through the last parent traversal.
    """
    parts = path.parts
    if os.pardir not in parts:
        return path
    prefix_length = len(parts) - parts[::-1].index(os.pardir)
    normalized = Path(*parts[:prefix_length]).resolve().joinpath(*parts[prefix_length:])
    return normalized if path.is_absolute() else Path(os.path.relpath(normalized))


def _path_identity(path: Path, *, follow_file_symlinks: bool = False) -> Path:
    """Return a canonical spelling, following file targets only when requested."""
    canonical = (
        path.resolve()
        if follow_file_symlinks and path.is_symlink() and path.is_file()
        else path.parent.resolve() / path.name
    )
    return canonical if path.is_absolute() else Path(os.path.relpath(canonical))


def _queued_identities(paths: list[Path], scan_base: Path | None) -> dict[Path, Path]:
    """Snapshot path identities before a rename can leave a directory alias dangling.

    Returns:
        Immutable identities for queued inputs and the scan base; file aliases track their targets.
    """
    identities: dict[Path, Path] = {}
    for path in [*paths, *([scan_base] if scan_base is not None else [])]:
        target = _ignore_path(path)
        identity = _path_identity(target, follow_file_symlinks=True)
        identities[path] = identity if str(target) == str(path) else identity.parent
    return identities


def _select_reporter(*, no_color: bool, record_console: Console | None) -> Reporter:
    """Choose the reporter implementation for this run.

    Args:
        no_color: Disable color output (selects the plain-text CI reporter).
        record_console: When provided, takes precedence so recorded output
            (e.g. SVG/HTML export) always uses Rich formatting.

    Returns:
        A ConsoleReporter (recording or colored) or a CIReporter.
    """
    if record_console is not None:
        return ConsoleReporter(console=record_console)
    if no_color:
        return CIReporter()
    return ConsoleReporter(no_color=no_color)


@dataclass(frozen=True)
class CheckRun:
    """What one scan produced, before anything is reported.

    Attributes:
        results: Validator results per file, in scan order.
        fixes: Fixes ``--fix`` applied, in the order they were recorded.
    """

    results: FileResults
    fixes: list[AppliedFix]


def collect_validation_results(
    *,
    expanded_paths: list[Path],
    check: bool,
    fix: bool,
    verbose: bool,
    platform_override: str | None,
    validate_single_path: ValidateSinglePathFn,
    validate_file: ValidateFileFn,
    violations_to_result: ViolationsToResultFn,
    adapters: dict[str, PlatformAdapter],
    include_gitignore: bool = False,
    preset: PresetName | None = None,
    policy_cache: dict[str, tuple[ValidationPolicy, Path | None]] | None = None,
) -> CheckRun:
    """Validate every path that is not ignored and gather the results.

    Dependencies from ``plugin_validator`` are injected as callbacks to
    avoid circular imports at module level.

    Args:
        expanded_paths: Resolved file paths to validate.
        check: Validate only, don't auto-fix.
        fix: Auto-fix issues where possible.
        verbose: Show detailed output.
        platform_override: Restrict to this adapter ID.
        validate_single_path: Callback to validate a single path.
        validate_file: Callback to validate a file with platform adapters.
        violations_to_result: Callback to convert violations to ValidationResult.
        adapters: Platform adapter registry dict.
        include_gitignore: When False (default), paths excluded by git's ignore
            rules are skipped. When True, gitignored paths are included.

    Returns:
        The results and the fixes applied.
    """
    ignore_patterns = _load_ignore_patterns()
    # Keep each input's decision: ignored and unignored spellings can normalize to the same path.
    initially_ignored = {
        index
        for index, path in enumerate(expanded_paths)
        if ignore_patterns and _is_ignored(_ignore_path(path), ignore_patterns)
    }

    expanded_paths = [_normalize_parent_alias(path) for path in expanded_paths] if fix else expanded_paths
    scan_base = _compute_scan_base(expanded_paths)
    queued_identities = _queued_identities(expanded_paths, scan_base) if fix else {}

    ignored_set: frozenset[str] = (
        _build_gitignore_set([_ignore_path(path) for path in expanded_paths], scan_base)
        if not include_gitignore
        else frozenset()
    )

    def _should_skip(p: Path) -> bool:
        if ignore_patterns and _is_ignored(p, ignore_patterns):
            return True
        return str(p.resolve()) in ignored_set

    # A move can remove a queued directory's original SKILL.md probe or change a symlink target.
    initially_ignored.update(index for index, path in enumerate(expanded_paths) if _should_skip(_ignore_path(path)))
    all_results: FileResults = {}
    all_fixes: list[AppliedFix] = []
    collected_sources = _CollectedSources()
    # Folders --fix renamed during this run (old -> new). Paths queued under an old folder follow it.
    moved_folders: dict[Path, Path] = {}
    folder_identities: dict[Path, Path] = {}
    for index in range(len(expanded_paths)):
        path = _follow_moved_folders(
            expanded_paths[index], moved_folders, queued_identities.get(expanded_paths[index]), folder_identities
        )
        # The gitignore set was built from the paths as discovered, before any folder moved;
        # a rebased path is asked again because its new spelling may match other ignore rules.
        if index in initially_ignored or _should_skip(_ignore_path(path)):
            continue
        if (
            not include_gitignore
            and path != expanded_paths[index]
            and scan_base is not None
            # The scan base may itself lie under a renamed folder; git needs a directory that exists.
            and _build_gitignore_set(
                [_ignore_path(path)],
                _follow_moved_folders(scan_base, moved_folders, queued_identities.get(scan_base), folder_identities),
            )
        ):
            continue
        if platform_override is not None:
            violations = validate_file(_ignore_path(path), adapters, platform_override)
            all_results[path] = [("platform", violations_to_result(violations))]
        else:
            was_dir = path.is_dir()
            path_run = _validate_path_with_fix_record(validate_single_path, path, check=check, fix=fix, verbose=verbose)
            all_fixes.extend(path_run.fixes)
            if fix:
                collected_sources.add_fixes(all_fixes, len(all_fixes) - len(path_run.fixes))
                for file_path in path_run.results:
                    if (move := _folder_move(path, file_path, was_dir=was_dir)) is not None:
                        _record_folder_move(
                            moved_folders,
                            all_results,
                            all_fixes,
                            collected_sources.identities,
                            move,
                            folder_identities=folder_identities,
                            located_results=collected_sources.results,
                            collected_sources=collected_sources,
                        )
                _clear_changed_source_spans(
                    all_results,
                    path_run.fixes,
                    collected_sources.identities,
                    located_results=collected_sources.results,
                    collected_sources=collected_sources,
                )
                collected_sources.add(all_results, path_run.results)
            for file_path, validator_results in path_run.results.items():
                if file_path in all_results:
                    all_results[file_path].extend(validator_results)
                else:
                    all_results[file_path] = list(validator_results)

    _evaluate_cross_skill_checks(
        all_results, platform_override=platform_override, adapters=adapters, preset=preset, policy_cache=policy_cache
    )
    _coalesce_command_map_names(all_results)
    _coalesce_sk010_issues(all_results)
    _coalesce_file_read_errors(all_results)
    _coalesce_pl008_issues(all_results)
    return CheckRun(results=all_results, fixes=all_fixes)


@dataclass(frozen=True, slots=True)
class _ParsedSkillCollectionItem:
    result_key: Path
    skill_md_path: Path
    frontmatter: dict[str, object]
    name: str
    description: str
    disable_model_invocation: bool


def _skill_collection_key(skill_md_path: Path) -> str:
    abs_skill = Path(os.path.normpath(skill_md_path.absolute()))
    plugin_root = find_plugin_root_for_layouts(abs_skill, _layout_manifest_paths())
    if plugin_root is not None:
        return os.path.normpath(plugin_root.absolute())
    return os.path.normpath(abs_skill.parent.parent.absolute())


def _finalize_cross_skill_issue(issue: ValidationIssue, configured: dict[str, str]) -> ValidationIssue:
    updates: dict[str, str] = {}
    if issue.platform is None:
        updates["platform"] = "agentskills"
    override = configured.get(str(issue.code))
    if override in {"warning", "info"} and override != issue.severity:
        updates["severity"] = override
    return issue.model_copy(update=updates) if updates else issue


def _collect_skill_collections(results: FileResults) -> dict[str, list[_ParsedSkillCollectionItem]]:
    collections: dict[str, list[_ParsedSkillCollectionItem]] = {}
    seen_skill_files: set[str] = set()
    for result_key in results:
        skill_md_path = _ignore_path(result_key)
        if skill_md_path.name != "SKILL.md" or not skill_md_path.is_file() or skill_md_path.is_symlink():
            continue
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
        collections.setdefault(_skill_collection_key(skill_md_path), []).append(
            _ParsedSkillCollectionItem(
                result_key=result_key,
                skill_md_path=skill_md_path,
                frontmatter=frontmatter,
                name=name,
                description=description,
                disable_model_invocation=frontmatter.get("disable-model-invocation") is True,
            )
        )
    return collections


def _apply_collection_cross_skill_results(
    results: FileResults,
    active: list[_ParsedSkillCollectionItem],
    *,
    preset: PresetName | None,
    policy_cache: dict[str, tuple[ValidationPolicy, Path | None]],
    ignore_cache: dict[str, tuple[dict[str, list[str]], Path | None]],
) -> None:
    from .rules.sk_series import SkillDescriptionProfile, check_sk011, check_sk012  # noqa: PLC0415

    profiles = [
        SkillDescriptionProfile(
            name=item.name, path=item.skill_md_path, description=item.description, disable_model_invocation=False
        )
        for item in active
    ]
    sk012_by_path = check_sk012(profiles)
    for item in active:
        target_policy, _ = _resolve_policy(item.skill_md_path, policy_cache)
        effective_policy = merge_cli_preset(target_policy, preset)
        ignore_config, config_root = _resolve_ignore_config(item.skill_md_path, ignore_cache)
        candidates: list[ValidationIssue] = []
        if is_rule_enabled("SK011", effective_policy) and not (
            config_root is not None and _is_suppressed(ignore_config, item.skill_md_path, config_root, "SK011")
        ):
            candidates.extend(check_sk011(item.frontmatter, item.skill_md_path, sibling_count=len(active)))
        if is_rule_enabled("SK012", effective_policy) and not (
            config_root is not None and _is_suppressed(ignore_config, item.skill_md_path, config_root, "SK012")
        ):
            candidates.extend(sk012_by_path.get(item.skill_md_path, ()))
        if not candidates:
            continue
        remapped = [_finalize_cross_skill_issue(issue, effective_policy.severity) for issue in candidates]
        errors = [issue for issue in remapped if issue.severity == "error"]
        warnings = [issue for issue in remapped if issue.severity == "warning"]
        info = [issue for issue in remapped if issue.severity == "info"]
        results[item.result_key].append((
            "cross_skill",
            ValidationResult(passed=not errors, errors=errors, warnings=warnings, info=info),
        ))


def _any_cross_skill_rule_enabled(
    results: FileResults, *, preset: PresetName | None, policy_cache: dict[str, tuple[ValidationPolicy, Path | None]]
) -> bool:
    for result_key in results:
        skill_md_path = _ignore_path(result_key)
        if skill_md_path.name != "SKILL.md" or not skill_md_path.is_file() or skill_md_path.is_symlink():
            continue
        target_policy, _ = _resolve_policy(skill_md_path, policy_cache)
        effective_policy = merge_cli_preset(target_policy, preset)
        if is_rule_enabled("SK011", effective_policy) or is_rule_enabled("SK012", effective_policy):
            return True
    return False


def _evaluate_cross_skill_checks(
    results: FileResults,
    *,
    platform_override: str | None,
    adapters: dict[str, PlatformAdapter],
    preset: PresetName | None,
    policy_cache: dict[str, tuple[ValidationPolicy, Path | None]] | None,
) -> None:
    """Evaluate collection-level SK011/SK012 once per multi-skill plugin or skills/ group."""
    if platform_override is not None:
        adapter = adapters.get(platform_override)
        if adapter is not None:
            series = adapter.applicable_rules()
            if "SK" not in series and ALL_RULE_SERIES not in series:
                return

    active_policy_cache: dict[str, tuple[ValidationPolicy, Path | None]] = (
        policy_cache if policy_cache is not None else {}
    )
    if not _any_cross_skill_rule_enabled(results, preset=preset, policy_cache=active_policy_cache):
        return

    from .rules.sk_series import _MIN_COLLECTION_SKILLS  # noqa: PLC0415

    collections = _collect_skill_collections(results)
    ignore_cache: dict[str, tuple[dict[str, list[str]], Path | None]] = {}

    for items in collections.values():
        active = [item for item in items if not item.disable_model_invocation and bool(item.description.strip())]
        if len(active) < _MIN_COLLECTION_SKILLS:
            continue
        _apply_collection_cross_skill_results(
            results, active, preset=preset, policy_cache=active_policy_cache, ignore_cache=ignore_cache
        )


def _pl008_identity(issue: ValidationIssue, fallback_path: Path) -> str | None:
    if str(issue.code) != "PL008":
        return None
    if issue.source_location is not None:
        return os.path.normpath(issue.source_location.path.absolute())
    return f"{os.path.normpath(fallback_path.absolute())}::{issue.field}"


def _filter_pl008_bucket(
    bucket: list[ValidationIssue], file_path: Path, seen: set[str]
) -> tuple[list[ValidationIssue], bool]:
    filtered: list[ValidationIssue] = []
    changed = False
    for issue in bucket:
        ident = _pl008_identity(issue, file_path)
        if ident is not None:
            if ident in seen:
                changed = True
                continue
            seen.add(ident)
        filtered.append(issue)
    return filtered, changed


def _coalesce_pl008_issues(results: FileResults) -> None:
    """Keep one PL008 finding per source file across overlapping plugin targets."""
    seen: set[str] = set()
    for file_path, groups in results.items():
        for index, (name, result) in enumerate(groups):
            errors, err_changed = _filter_pl008_bucket(result.errors, file_path, seen)
            warnings, warn_changed = _filter_pl008_bucket(result.warnings, file_path, seen)
            info, info_changed = _filter_pl008_bucket(result.info, file_path, seen)
            if err_changed or warn_changed or info_changed:
                groups[index] = (
                    name,
                    result.model_copy(
                        update={"passed": not errors, "errors": errors, "warnings": warnings, "info": info}
                    ),
                )


def _sk010_identity(issue: ValidationIssue) -> tuple[str, int | None, int | None] | None:
    if str(issue.code) != "SK010" or issue.source_location is None:
        return None
    src_path = os.path.normpath(issue.source_location.path.absolute())
    start = issue.source_location.start
    return (src_path, start.line if start is not None else None, start.column if start is not None else None)


def _claimed_sk010_identities(results: FileResults) -> set[tuple[str, int | None, int | None]]:
    claimed: set[tuple[str, int | None, int | None]] = set()
    for file_path, groups in results.items():
        if _ignore_path(file_path).suffix.lower() != ".md":
            continue
        for _name, result in groups:
            for issue in (*result.errors, *result.warnings, *result.info):
                if (ident := _sk010_identity(issue)) is not None:
                    claimed.add(ident)
    return claimed


def _keep_sk010_issue(
    issue: ValidationIssue,
    *,
    is_markdown_entry: bool,
    claimed: set[tuple[str, int | None, int | None]],
    seen: set[tuple[str, int | None, int | None]],
) -> bool:
    if (ident := _sk010_identity(issue)) is None:
        return True
    if ident in claimed and not is_markdown_entry:
        return False
    if ident in seen:
        return False
    seen.add(ident)
    return True


def _filter_sk010_bucket(
    bucket: list[ValidationIssue],
    *,
    is_markdown_entry: bool,
    claimed: set[tuple[str, int | None, int | None]],
    seen: set[tuple[str, int | None, int | None]],
) -> tuple[list[ValidationIssue], bool]:
    filtered = [
        issue
        for issue in bucket
        if _keep_sk010_issue(issue, is_markdown_entry=is_markdown_entry, claimed=claimed, seen=seen)
    ]
    return filtered, len(filtered) != len(bucket)


def _coalesce_sk010_issues(results: FileResults) -> None:
    """Keep one SK010 finding per source span across overlapping skill/plugin targets."""
    claimed = _claimed_sk010_identities(results)
    seen: set[tuple[str, int | None, int | None]] = set()
    for file_path, groups in results.items():
        is_markdown_entry = _ignore_path(file_path).suffix.lower() == ".md"
        for index, (name, result) in enumerate(groups):
            errors, err_changed = _filter_sk010_bucket(
                result.errors, is_markdown_entry=is_markdown_entry, claimed=claimed, seen=seen
            )
            warnings, warn_changed = _filter_sk010_bucket(
                result.warnings, is_markdown_entry=is_markdown_entry, claimed=claimed, seen=seen
            )
            info, info_changed = _filter_sk010_bucket(
                result.info, is_markdown_entry=is_markdown_entry, claimed=claimed, seen=seen
            )
            if err_changed or warn_changed or info_changed:
                groups[index] = (
                    name,
                    result.model_copy(
                        update={"passed": not errors, "errors": errors, "warnings": warnings, "info": info}
                    ),
                )


def _direct_fm002_claims(results: FileResults) -> set[str]:
    direct_claimed: set[str] = set()
    for file_path, groups in results.items():
        file_key = os.path.normpath(_ignore_path(file_path).absolute())
        for _name, result in groups:
            for issue in result.errors:
                if str(issue.code) == "FM002" and issue.source_location is not None:
                    src_key = os.path.normpath(issue.source_location.path.absolute())
                    if src_key == file_key:
                        direct_claimed.add(src_key)
    return direct_claimed


def _keep_fm002_issue(issue: ValidationIssue, file_key: str, direct_claimed: set[str], seen_paths: set[str]) -> bool:
    if str(issue.code) != "FM002" or issue.source_location is None:
        return True
    src_key = os.path.normpath(issue.source_location.path.absolute())
    if src_key in direct_claimed and src_key != file_key:
        return False
    if src_key in seen_paths:
        return False
    seen_paths.add(src_key)
    return True


def _coalesce_file_read_errors(results: FileResults) -> None:
    """Keep a single FM002 read/decode error per broken file, preferring direct file targets."""
    direct_claimed = _direct_fm002_claims(results)
    seen_paths: set[str] = set()
    for file_path, groups in results.items():
        file_key = os.path.normpath(_ignore_path(file_path).absolute())
        for index, (name, result) in enumerate(groups):
            errors = [
                issue for issue in result.errors if _keep_fm002_issue(issue, file_key, direct_claimed, seen_paths)
            ]
            if len(errors) == len(result.errors):
                continue
            groups[index] = (name, result.model_copy(update={"passed": not errors, "errors": errors}))


def _coalesce_command_map_names(results: FileResults) -> None:
    """Keep one observation per authored map key after routing and all fixes.

    Manifest and source entrypoints check the same key. This identity is
    limited to those names; ordinary source findings retain their multiplicity.
    """
    seen: set[tuple[Path, str, str]] = set()
    for groups in results.values():
        for index, (name, result) in enumerate(groups):

            def keep(issue: ValidationIssue) -> bool:
                identity = command_map_name_identity(issue)
                if identity is None:
                    return True
                if identity in seen:
                    return False
                seen.add(identity)
                return True

            errors = [issue for issue in result.errors if keep(issue)]
            warnings = [issue for issue in result.warnings if keep(issue)]
            info = [issue for issue in result.info if keep(issue)]
            if (len(errors), len(warnings), len(info)) == (len(result.errors), len(result.warnings), len(result.info)):
                continue
            groups[index] = (
                name,
                result.model_copy(
                    update={
                        "passed": not errors if len(errors) != len(result.errors) else result.passed,
                        "errors": errors,
                        "warnings": warnings,
                        "info": info,
                    }
                ),
            )


def _validate_path_with_fix_record(
    validate_single_path: ValidateSinglePathFn, path: Path, *, check: bool, fix: bool, verbose: bool
) -> CheckRun:
    """Collect one path's results and the mutations from that validation only.

    Returns:
        The new results and fixes, separate from previously collected findings.
    """
    fixes: list[AppliedFix] = []
    results = validate_single_path(path, check=check, fix=fix, verbose=verbose, fixes_out=fixes)
    return CheckRun(results=results, fixes=fixes)


def _result_source_identities(results: FileResults) -> dict[Path, Path]:
    """Snapshot grouped and aggregated source paths before a later rename.

    Returns:
        Saved identities, including sources spelled through symlinks.
    """
    sources = {
        issue.source_location.path
        for validator_results in results.values()
        for _name, result in validator_results
        for issue in (*result.errors, *result.warnings, *result.info)
        if issue.source_location is not None
    }
    return {path: _path_identity(path, follow_file_symlinks=True) for path in (*results, *sources)}


# Result-list offsets preserve repeated validator names and merged result owners.
_LocatedResults = dict[Path, dict[int, frozenset[Path]]]


def _route_prefixes(path: Path) -> set[str]:
    """Return raw and normalized ancestor spellings without resolving the filesystem."""
    prefixes: set[str] = set()
    for spelling in (str(path), os.path.normpath(path)):
        route = os.path.normcase(spelling)
        while route not in prefixes:
            prefixes.add(route)
            parent = os.path.dirname(route)  # noqa: PTH120 -- Keep platform-normalized string keys, including raw .. routes.
            if parent == route:
                break
            route = parent
    return prefixes


@dataclass
class _CollectedSources:
    """Track source identities and the result groups that contain them."""

    identities: dict[Path, Path] = dataclass_field(default_factory=dict)
    results: _LocatedResults = dataclass_field(default_factory=dict)
    prefixes: dict[str, set[Path]] = dataclass_field(default_factory=dict)
    routes: dict[Path, set[str]] = dataclass_field(default_factory=dict)
    owners: dict[Path, set[Path]] = dataclass_field(default_factory=dict)
    owner_sources: dict[Path, set[Path]] = dataclass_field(default_factory=dict)
    fix_indices: dict[Path, set[int]] = dataclass_field(default_factory=dict)
    # Store the original key as well as its rank: equal Windows inputs can have different spelling.
    owner_order: dict[Path, tuple[int, Path]] = dataclass_field(default_factory=dict)
    next_order: int = 0

    def _index_route(self, path: Path) -> None:
        identity = self.identities.get(path, path)
        absolute = os.path.abspath(identity)  # noqa: PTH100 -- Saved identities must never resolve through a changed symlink.
        prefixes = _route_prefixes(path) | _route_prefixes(identity) | _route_prefixes(Path(absolute))
        previous = self.routes.get(path, set())
        for prefix in previous - prefixes:
            self.prefixes[prefix].remove(path)
            if not self.prefixes[prefix]:
                del self.prefixes[prefix]
        for prefix in prefixes - previous:
            self.prefixes.setdefault(prefix, set()).add(path)
        self.routes[path] = prefixes

    def _discard_route(self, path: Path) -> None:
        if path in self.owners or path in self.fix_indices:
            return
        for prefix in self.routes.pop(path, set()):
            self.prefixes[prefix].remove(path)
            if not self.prefixes[prefix]:
                del self.prefixes[prefix]

    def affected_paths(self, *roots: Path) -> set[Path]:
        """Select candidate routes; existing rebase helpers decide exact matches.

        Returns:
            Paths below any supplied spelled or canonical root.
        """
        return {
            path
            for root in roots
            for spelling in (str(root), os.path.normpath(root))
            for path in self.prefixes.get(os.path.normcase(spelling), ())
        }

    def affected_owners(self, paths: set[Path]) -> list[Path]:
        """Keep the original dictionary processing order for affected owners.

        Returns:
            Candidate result owners in their insertion order.
        """
        owners = {owner for path in paths for owner in self.owners.get(path, ())}
        return sorted(owners, key=self.owner_order.__getitem__)

    def refresh_owner(self, owner: Path) -> None:
        """Refresh reverse dependencies after source relocation or an owner collision."""
        if (existing := self.owner_order.get(owner)) is not None:
            owner = existing[1]
        previous = self.owner_sources.pop(owner, set())
        for source in previous:
            self.owners[source].remove(owner)
            if not self.owners[source]:
                del self.owners[source]
        sources = {owner}
        for group_sources in self.results.get(owner, {}).values():
            sources.update(group_sources)
        self.owner_sources[owner] = sources
        for source in sources:
            self.owners.setdefault(source, set()).add(owner)
            self._index_route(source)
        for source in previous - sources:
            self._discard_route(source)
        if owner not in self.owner_order:
            self.owner_order[owner] = self.next_order, owner
            self.next_order += 1

    def move_owner(self, old: Path, new: Path) -> None:
        """Drop the previous owner before refreshing the merged destination."""
        for source in self.owner_sources.pop(old, set()):
            self.owners[source].remove(old)
            if not self.owners[source]:
                del self.owners[source]
            self._discard_route(source)
        self.owner_order.pop(old, None)
        self.refresh_owner(new)

    def add_fixes(self, fixes: list[AppliedFix], start: int) -> None:
        """Register new fix records before this validation's folder moves."""
        for index in range(start, len(fixes)):
            path = fixes[index].path
            self.fix_indices.setdefault(path, set()).add(index)
            self._index_route(path)

    def move_fix(self, index: int, old: Path, new: Path) -> None:
        """Keep fix positions stable while their path dependencies change."""
        self.fix_indices[old].remove(index)
        if not self.fix_indices[old]:
            del self.fix_indices[old]
        self.fix_indices.setdefault(new, set()).add(index)
        self._index_route(new)
        self._discard_route(old)

    def add(self, collected: FileResults, fresh: FileResults) -> None:
        """Index freshly validated groups before they are appended to prior results."""
        self.identities.update(_result_source_identities(fresh))
        for path, groups in fresh.items():
            indices = _located_result_sources(groups)
            if indices:
                offset = len(collected.get(path, []))
                self.results.setdefault(path, {}).update({
                    offset + index: sources for index, sources in indices.items()
                })
            self.refresh_owner(path)


def _result_sources(result: ValidationResult) -> frozenset[Path]:
    """Return authored source routes, including file-only and aggregate findings."""
    return frozenset(
        issue.source_location.path
        for issue in (*result.errors, *result.warnings, *result.info)
        if issue.source_location is not None
    )


def _located_result_sources(validator_results: list[tuple[str, ValidationResult]]) -> dict[int, frozenset[Path]]:
    """Return source-bearing result groups by their position in the owner's list."""
    return {
        index: sources
        for index, (_name, result) in enumerate(validator_results)
        if (sources := _result_sources(result))
    }


def _clear_changed_source_spans(
    results: FileResults,
    fixes: list[AppliedFix],
    identities: dict[Path, Path],
    *,
    located_results: _LocatedResults | None = None,
    collected_sources: _CollectedSources | None = None,
) -> None:
    """Drop obsolete coordinates in earlier findings for newly modified files.

    Fresh revalidation results have not been added to ``results`` yet. Clearing
    only their earlier counterparts avoids another scan or claiming an old
    span in rewritten source. File identity and legacy diagnostics are retained.
    """
    if not fixes:
        return
    changed = {_path_identity(fix.path, follow_file_symlinks=True).absolute() for fix in fixes}
    # A directory-level fix can repair a descendant symlink without naming it
    # in AppliedFix. Compare saved routes before fresh findings replace them.
    retargeted: set[Path] = set()
    if any(fix.path.is_dir() or fix.path.is_symlink() for fix in fixes):
        retargeted = {
            path
            for path, identity in identities.items()
            if _path_identity(path, follow_file_symlinks=True).absolute() != identity.absolute()
        }

    def clear(issue: ValidationIssue) -> ValidationIssue:
        location = issue.source_location
        if (
            location is None
            or location.start is None
            or (
                identities.get(location.path, location.path).absolute() not in changed
                and location.path not in retargeted
            )
        ):
            return issue
        return issue.model_copy(
            update={"source_location": location.model_copy(update={"start": None, "end": None, "content_digest": None})}
        )

    if located_results is None:
        located_results = {path: _located_result_sources(values) for path, values in results.items()}
    owners = (
        collected_sources.affected_owners(collected_sources.affected_paths(*changed) | retargeted)
        if collected_sources is not None
        else located_results
    )
    for path in owners:
        indices = located_results.get(path, {})
        for index, sources in indices.items():
            if not any(
                source in retargeted or identities.get(source, source).absolute() in changed for source in sources
            ):
                continue
            name, result = results[path][index]
            results[path][index] = (name, _map_changed_issues(result, clear))


def _map_changed_issues(
    result: ValidationResult, transform: Callable[[ValidationIssue], ValidationIssue]
) -> ValidationResult:
    """Copy only changed severity lists, keeping unrelated results cheap to visit.

    A fix or rename can affect aggregated findings under any result key. Most
    results are unaffected, so do not copy every model for every changed file.

    Returns:
        The original result when no issue changed, otherwise an updated copy.
    """
    if not (result.errors or result.warnings or result.info):
        return result
    updates = {}
    for severity in ("errors", "warnings", "info"):
        issues = getattr(result, severity)
        if not issues:
            continue
        updated = [transform(issue) for issue in issues]
        if any(old is not new for old, new in zip(issues, updated, strict=True)):
            updates[severity] = updated
    return result.model_copy(update=updates) if updates else result


def _folder_move(queued: Path, result: Path, *, was_dir: bool) -> tuple[Path, Path] | None:
    """Return ``(old, new)`` when validating *queued* renamed its skill folder, else None.

    *queued* is the folder or a file directly in it (*was_dir* says which, as checked before
    validation). The folder moved when the result's folder sits beside it under another spelling.
    Spellings are compared as strings because Windows paths compare equal across a case-only rename.

    Returns:
        The old and new folder, or None when the folder kept its name.
    """
    folder = queued if was_dir else queued.parent
    moved_to = result.parent
    if str(result) == str(queued) or str(moved_to) == str(folder) or str(moved_to.parent) != str(folder.parent):
        return None
    return folder, moved_to


def _record_folder_move(
    moved_folders: dict[Path, Path],
    results: FileResults,
    fixes: list[AppliedFix],
    identities: dict[Path, Path],
    move: tuple[Path, Path],
    *,
    folder_identities: dict[Path, Path],
    located_results: _LocatedResults | None = None,
    collected_sources: _CollectedSources | None = None,
) -> None:
    """Track a rename under its supplied and canonical-parent spellings."""
    old, new = move
    # Resolve only the parent: the folder itself may be a renamed symlink.
    canonical_old = _path_identity(old)
    moved_folders[old] = new
    folder_identities[old] = canonical_old
    _rebase_collected(
        results,
        fixes,
        identities,
        old,
        new,
        canonical_old=canonical_old,
        located_results=located_results,
        collected_sources=collected_sources,
    )


def _rebased(path: Path, old: Path, new: Path) -> Path | None:
    """Return *path* moved from under *old* to under *new*, or None when it is not under *old*.

    Compares platform-normalized spellings without constructing paths for unrelated inputs.
    Matching paths retain the destination spelling and the original descendant components.
    """
    text, prefix = os.path.normcase(str(path)), os.path.normcase(str(old))
    if text == prefix:
        return new
    if text.startswith(prefix + os.sep):
        return new.joinpath(*path.parts[len(old.parts) :])
    return None


def _rebase_collected(
    results: FileResults,
    fixes: list[AppliedFix],
    identities: dict[Path, Path],
    old: Path,
    new: Path,
    *,
    canonical_old: Path,
    located_results: _LocatedResults | None = None,
    collected_sources: _CollectedSources | None = None,
) -> None:
    """Move results and fixes already collected under *old* to *new*, in place.

    Paths listed before the skill that renamed their folder were recorded under the old spelling.
    """
    if located_results is None:
        located_results = {path: _located_result_sources(values) for path, values in results.items()}
    canonical_absolute = os.path.abspath(canonical_old)  # noqa: PTH100 -- Do not resolve after the folder has moved.
    candidates = (
        collected_sources.affected_paths(old, canonical_old, Path(canonical_absolute))
        if collected_sources is not None
        else set()
    )
    keys = collected_sources.affected_owners(candidates) if collected_sources is not None else list(results)
    fix_indices = (
        sorted({index for path in candidates for index in collected_sources.fix_indices.get(path, ())})
        if collected_sources is not None
        else range(len(fixes))
    )
    for key in keys:
        moved, identity = _rebase_path_identity(key, identities.get(key, key), old, new, canonical_old)
        identities[moved] = identity
        validator_results = results[key]
        indices = located_results.get(key, {})
        for index, sources in indices.items():
            if not any(
                str(_rebase_source_path(source, identities, old, new, canonical_old)[0]) != str(source)
                for source in sources
            ):
                continue
            name, result = validator_results[index]
            relocated = _rebase_result_locations(result, identities, old, new, canonical_old=canonical_old)
            validator_results[index] = (name, relocated)
            indices[index] = _result_sources(relocated)
        if str(moved) != str(key):
            # Pop first: differently cased Windows paths compare as the same key.
            results.pop(key)
            located_results.pop(key, None)
            destination = results.setdefault(moved, [])
            if indices:
                located_results.setdefault(moved, {}).update({
                    len(destination) + index: sources for index, sources in indices.items()
                })
            destination.extend(validator_results)
            if collected_sources is not None:
                collected_sources.move_owner(key, moved)
        elif collected_sources is not None:
            collected_sources.refresh_owner(key)
    for index in fix_indices:
        fix = fixes[index]
        moved, identity = _rebase_path_identity(fix.path, identities.get(fix.path, fix.path), old, new, canonical_old)
        identities[moved] = identity
        if str(moved) != str(fix.path):
            fixes[index] = replace(fix, path=moved)
        if collected_sources is not None:
            collected_sources.move_fix(index, fix.path, moved)


def _rebase_result_locations(
    result: ValidationResult, identities: dict[Path, Path], old: Path, new: Path, *, canonical_old: Path
) -> ValidationResult:
    """Keep observed source identities aligned with an authorized folder move.

    Returns:
        Result with relocated source paths; fields and coordinates are unchanged.
    """

    def relocate(issue: ValidationIssue) -> ValidationIssue:
        location = issue.source_location
        if location is None:
            return issue
        # A plugin scan and a later explicit --fix input can use different
        # absolute/relative spellings. Compare saved identities on the same
        # absolute basis, retaining the spelled source route when it matches.
        moved, identity = _rebase_source_path(location.path, identities, old, new, canonical_old)
        if str(moved) == str(location.path):
            return issue
        # Do not change the existing result-key identity convention merely
        # because source comparison temporarily used absolute coordinates.
        identities[moved] = identity if moved.is_absolute() else Path(os.path.relpath(identity))
        return issue.model_copy(update={"source_location": location.model_copy(update={"path": moved})})

    return _map_changed_issues(result, relocate)


def _rebase_source_path(
    path: Path, identities: dict[Path, Path], old: Path, new: Path, canonical_old: Path
) -> tuple[Path, Path]:
    """Return a source move using the same absolute identity basis for filtering and relocation."""
    moved, identity = _rebase_path_identity(
        path, identities.get(path, path).absolute(), old, new, canonical_old.absolute()
    )
    if not path.is_absolute() and moved.is_absolute():
        moved = Path(os.path.relpath(moved))
    return moved, identity


def _rebase_path_identity(path: Path, identity: Path, old: Path, new: Path, canonical_old: Path) -> tuple[Path, Path]:
    """Advance a spelled path and its saved identity through one folder move.

    Returns:
        The current path and identity, retaining a working spelled route when possible.
    """
    # Skip unrelated candidates before constructing paths. A path under *old* starts with its
    # spelling or its identity's, unless a ``..`` segment (pathlib drops ``.``) spells it otherwise.
    text, old_text = os.path.normcase(str(path)), os.path.normcase(str(old))
    if not (
        text.startswith(old_text)
        or os.path.normcase(str(identity)).startswith(os.path.normcase(str(canonical_old)))
        or ".." in text
        or ".." in old_text
    ):
        return path, identity
    moved = _rebased(path, old, new) or _rebased(Path(os.path.normpath(path)), Path(os.path.normpath(old)), new)
    moved_identity = _rebased(identity, canonical_old, canonical_old.with_name(new.name))
    return moved or moved_identity or path, moved_identity or identity


def _follow_moved_folders(
    path: Path,
    moved_folders: dict[Path, Path],
    identity: Path | None = None,
    folder_identities: dict[Path, Path] | None = None,
) -> Path:
    """Return where *path* is now, given the folders renamed earlier in the run.

    Moves are applied in the order they happened, so a rename inside an already renamed folder
    (recorded against the folder's new name) is followed too. A spelling with ``..`` segments is
    matched in its normalized form, because ``Path`` keeps ``..`` and the old folder no longer
    exists to resolve against; a path no rename touches keeps its spelling.

    Returns:
        *path* rebased onto every renamed folder it lay under, otherwise *path*.
    """
    identity = path if identity is None else identity
    for old, new in moved_folders.items():
        canonical_old = old if folder_identities is None else folder_identities[old]
        path, identity = _rebase_path_identity(path, identity, old, new, canonical_old)
    return path


def report_results(
    run: CheckRun,
    *,
    verbose: bool,
    no_color: bool,
    show_progress: bool,
    show_summary: bool,
    record_console: Console | None = None,
    reporter: Reporter | None = None,
) -> int:
    """Render a scan with the selected reporter, as ``check`` prints it.

    Args:
        run: The scan to report.
        verbose: Show detailed output.
        no_color: Disable color output.
        show_progress: Show per-file status.
        show_summary: Show summary panel.
        record_console: When provided, pass this Rich Console to ConsoleReporter
            so its output is captured for export (e.g. SVG/HTML recording).
        reporter: Explicit human reporter, otherwise preserve legacy selection.

    Returns:
        The number of files that failed.
    """
    reporter = reporter or _select_reporter(no_color=no_color, record_console=record_console)
    reporter.report(run.results, verbose=verbose, show_progress=show_progress)
    if run.fixes:
        # Printed before summarize(): ConsoleReporter.summarize() mutates
        # self.console.width to fit its summary panel, so anything printed
        # afterwards on the same console would inherit that narrowed width.
        reporter.report_fixes(run.fixes)

    total_files, passed, failed, warnings = _compute_summary(run.results)
    if show_summary:
        reporter.summarize(total_files, passed, failed, warnings)
    return failed


def run_validation_loop(
    *,
    expanded_paths: list[Path],
    check: bool,
    fix: bool,
    verbose: bool,
    no_color: bool,
    show_progress: bool,
    show_summary: bool,
    platform_override: str | None,
    validate_single_path: ValidateSinglePathFn,
    validate_file: ValidateFileFn,
    violations_to_result: ViolationsToResultFn,
    adapters: dict[str, PlatformAdapter],
    record_console: Console | None = None,
    include_gitignore: bool = False,
    preset: PresetName | None = None,
    policy_cache: dict[str, tuple[ValidationPolicy, Path | None]] | None = None,
) -> NoReturn:
    """Execute the validation loop, report results, and exit.

    Dependencies from ``plugin_validator`` are injected as callbacks to
    avoid circular imports at module level.

    Args:
        expanded_paths: Resolved file paths to validate.
        check: Validate only, don't auto-fix.
        fix: Auto-fix issues where possible.
        verbose: Show detailed output.
        no_color: Disable color output.
        show_progress: Show per-file status.
        show_summary: Show summary panel.
        platform_override: Restrict to this adapter ID.
        validate_single_path: Callback to validate a single path.
        validate_file: Callback to validate a file with platform adapters.
        violations_to_result: Callback to convert violations to ValidationResult.
        adapters: Platform adapter registry dict.
        record_console: When provided, pass this Rich Console to ConsoleReporter
            so its output is captured for export (e.g. SVG/HTML recording).
        include_gitignore: When False (default), paths excluded by git's ignore
            rules are skipped. When True, gitignored paths are included.

    Raises:
        typer.Exit: Always exits with appropriate code.
    """
    run = collect_validation_results(
        expanded_paths=expanded_paths,
        check=check,
        fix=fix,
        verbose=verbose,
        platform_override=platform_override,
        validate_single_path=validate_single_path,
        validate_file=validate_file,
        violations_to_result=violations_to_result,
        adapters=adapters,
        include_gitignore=include_gitignore,
        preset=preset,
        policy_cache=policy_cache,
    )
    failed = report_results(
        run,
        verbose=verbose,
        no_color=no_color,
        show_progress=show_progress,
        show_summary=show_summary,
        record_console=record_console,
    )

    if failed > 0:
        raise typer.Exit(1) from None
    raise typer.Exit(0) from None
