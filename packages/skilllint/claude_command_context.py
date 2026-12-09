"""Actual Claude plugin command ownership shared by discovery and validation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from skilllint.boundary.component_references import (
    CommandReference,
    CommandTarget,
    ComponentReference,
    command_references_from_raw,
    component_references_from_raw,
)
from skilllint.plugin_manifest import load_plugin_json


@dataclass(frozen=True)
class PluginCommandContext:
    """Installed registration identities independent of physical metadata role."""

    plugin: Path
    plugin_name: str | None
    targets: tuple[CommandTarget, ...]


def _plugin_root(path: Path) -> Path | None:
    return next((parent for parent in (path, *path.parents) if (parent / ".claude-plugin/plugin.json").is_file()), None)


def _command_references(plugin: Path) -> tuple[CommandReference, ...]:
    manifest = load_plugin_json(plugin)
    references = command_references_from_raw(manifest.get("commands") if manifest is not None else None)
    return references if references is not None else (CommandReference(ComponentReference("./commands")),)


def plugin_command_context(path: Path) -> PluginCommandContext | None:
    """Resolve a source's actual registrations without scanning every sibling."""
    path = Path(os.path.normpath(path.absolute()))
    plugin = _plugin_root(path.parent)
    if plugin is None or (manifest := load_plugin_json(plugin)) is None:
        return None
    references = command_references_from_raw(manifest.get("commands"))
    if references is None:
        # Exact conventional membership rejects local .claude/commands outside
        # the collection without excluding a real .claude-labelled descendant.
        references = (CommandReference(ComponentReference("./commands")),)
    targets = tuple(target for reference in references if (target := reference.match(plugin, path)) is not None)
    if not targets:
        return None
    plugin_name = manifest.get("name")
    return PluginCommandContext(plugin, plugin_name if isinstance(plugin_name, str) else None, targets)


def registered_plugin_skill(path: Path, plugin: Path) -> bool:
    """Keep active additive skill metadata independent of command roles."""
    if path.name != "SKILL.md" or (manifest := load_plugin_json(plugin)) is None:
        return False
    if path.parent.parent == plugin / "skills":
        return True
    if (
        path == plugin / "SKILL.md"
        and component_references_from_raw(manifest.get("skills"), "skills") is None
        and not (plugin / "skills").is_dir()
    ):
        return True
    return any(
        target in {path, path.parent}
        for reference in component_references_from_raw(manifest.get("skills"), "skills") or ()
        for target in reference.resolve(plugin, "skills").paths
    )


def plugin_command_directory_skill(path: Path) -> PluginCommandContext | None:
    """Identify the hybrid native profile while preserving explicit skill priority."""
    context = plugin_command_context(path)
    if context is None or registered_plugin_skill(Path(os.path.normpath(path.absolute())), context.plugin):
        return None
    return context if any(target.role == "directory-skill" for target in context.targets) else None


def plugin_command_subtree_paths(directory: Path) -> tuple[Path, ...] | None:
    """Expand a directly selected registered collection or descendant subtree.

    None means no command registration owns this entrypoint. An empty tuple
    preserves a registered but pruned/empty subtree without bare rediscovery.
    """
    supplied = directory
    directory = Path(os.path.normpath(directory.absolute()))
    plugin = _plugin_root(directory)
    if plugin is None:
        return None
    paths: set[Path] = set()
    owned = False
    for reference in _command_references(plugin):
        target = reference.source.resolve_target(plugin)
        if target is None:
            continue
        if target.is_file() and target.is_relative_to(directory):
            resolved = reference.resolve(plugin)
            if resolved.valid:
                owned = True
                paths.update(candidate.path for candidate in resolved.targets)
            continue
        if reference.map_name is not None or not target.is_dir():
            continue
        if not (directory == target or directory.is_relative_to(target) or target.is_relative_to(directory)):
            continue
        owned = True
        for candidate in reference.resolve(plugin).targets:
            if candidate.path.is_relative_to(directory):
                paths.add(candidate.path)
    return tuple(sorted(supplied / path.relative_to(directory) for path in paths)) if owned else None
