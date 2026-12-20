"""Declared plugin-layout registry and Claude-manifest target resolution.

Owns adapter-declared plugin layout discovery so ``scan_runtime``,
``validators/plugins``, and ``rules/`` share one canonical boundary without
importing CLI or git-runtime machinery.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import Literal

from .adapters import PlatformAdapter, PlatformPluginDiscovery, PluginLayout, load_adapters


def _adapter_plugin_layouts(adapter: PlatformAdapter) -> tuple[PluginLayout, ...]:
    if isinstance(adapter, PlatformPluginDiscovery):
        return adapter.plugin_layouts()
    return ()


def _find_anchor_dir(path: Path, marker_relpath: str) -> Path | None:
    """Walk up from *path* until *marker_relpath* exists under an ancestor."""
    search_path = path if path.is_dir() else path.parent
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


def _is_bare_plugin_manifest(manifest_path: str) -> bool:
    return PurePath(manifest_path).parts == ("plugin.json",)


_MIN_OVERLAY_PARTS = 2


def _is_overlay_metadata_dir(dir_name: str, manifest_paths: Sequence[str]) -> bool:
    if dir_name.startswith(".") and dir_name.endswith("-plugin"):
        return True
    return any(
        len(PurePath(m).parts) >= _MIN_OVERLAY_PARTS and PurePath(m).parts[-2] == dir_name for m in manifest_paths
    )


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
            if overlay_only and _is_bare_plugin_manifest(layout.manifest_path):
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
    all_manifest_paths = _layout_manifest_paths(adapters)
    manifest_paths = (
        all_manifest_paths
        if validation_target is None
        else _layout_manifest_paths(adapters, validation_target=validation_target)
    )
    is_overlay_dir = _is_overlay_metadata_dir(dir_name, all_manifest_paths)
    for manifest_path in manifest_paths:
        if _is_bare_plugin_manifest(manifest_path) and is_overlay_dir:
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
    manifest_paths = _layout_manifest_paths()
    is_overlay_dir = _is_overlay_metadata_dir(dir_name, manifest_paths)
    for manifest_path in manifest_paths:
        if _is_bare_plugin_manifest(manifest_path) and is_overlay_dir:
            continue
        if (directory / manifest_path).is_file():
            return True
    return False


def resolve_claude_manifest_targets(
    path: Path, adapters: Sequence[PlatformAdapter] | None = None
) -> tuple[Path | None, Path | None]:
    """Return ``(plugin_dir, plugin_json_path)`` without letting non-Claude manifests leak up-tree."""
    if not path.is_dir() and path.name in {"plugin.json", "marketplace.json"}:
        normalized = Path(os.path.normpath(path.absolute()))
        if normalized.parent.name == ".claude-plugin":
            if not normalized.is_file():
                return None, None
            plugin_dir = normalized.parent.parent
            plugin_json_path = (
                normalized if normalized.name == "plugin.json" else plugin_dir / ".claude-plugin" / "plugin.json"
            )
            return plugin_dir, plugin_json_path
        manifest_paths = _layout_manifest_paths(adapters)
        if normalized.name == "plugin.json" and not _is_overlay_metadata_dir(normalized.parent.name, manifest_paths):
            return None, normalized
        return None, None
    plugin_dir = find_plugin_dir(path, adapters) or find_marketplace_dir(path)
    plugin_json_path = plugin_dir / ".claude-plugin" / "plugin.json" if plugin_dir is not None else None
    return plugin_dir, plugin_json_path


__all__ = [
    "_adapter_plugin_layouts",
    "_find_anchor_dir",
    "_is_bare_plugin_manifest",
    "_is_overlay_metadata_dir",
    "_layout_manifest_paths",
    "clear_declared_plugin_layouts_cache",
    "find_link_scope_plugin_dir",
    "find_marketplace_dir",
    "find_plugin_dir",
    "find_plugin_root_for_layouts",
    "has_plugin_manifest",
    "is_plugin_layout_root",
    "resolve_claude_manifest_targets",
    "resolve_plugin_root",
]
