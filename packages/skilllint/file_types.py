"""Capability and scan-context classification contracts.

This module classifies paths without depending on validators, CLI wiring, or
scan orchestration. The legacy ``plugin_validator`` and ``scan_runtime``
modules re-export selected names for compatibility during #283.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from skilllint.boundary.component_references import component_references_from_raw
from skilllint.claude_command_context import plugin_command_context
from skilllint.frontmatter_core import FRONTMATTER_EXEMPT_FILENAMES
from skilllint.plugin_manifest import load_plugin_json


class ScanContext(StrEnum):
    """Structural context of a scan target directory."""

    PLUGIN = "plugin"
    PROVIDER = "provider"
    BARE = "bare"


class FileType(StrEnum):
    """Type of capability file."""

    SKILL = "skill"
    AGENT = "agent"
    COMMAND = "command"
    PLUGIN = "plugin"
    HOOK_CONFIG = "hook_config"
    HOOK_SCRIPT = "hook_script"
    CLAUDE_MD = "claude_md"
    REFERENCE = "reference"
    MARKDOWN = "markdown"
    UNKNOWN = "unknown"

    @staticmethod
    def _is_plugin_scoped_unknown(path: Path, plugin_root: Path) -> bool:
        """Return whether a plugin-scoped path is skill-internal."""
        relative_parts = path.relative_to(plugin_root).parts
        if "agents" in relative_parts and relative_parts[0] != "agents":
            return True
        return bool("commands" in relative_parts and relative_parts[0] != "commands")

    @staticmethod
    def _capability_file_type(path: Path) -> FileType | None:
        """Return a manifest-declared or conventional Claude command type."""
        if path.suffix.lower() != ".md" or path.is_dir():
            return None
        for plugin_root in (path, *path.parents):
            if not (plugin_root / ".claude-plugin" / "plugin.json").is_file():
                continue
            manifest = load_plugin_json(plugin_root)
            if manifest is None:
                continue
            if FileType._registered_skill_file(path, plugin_root, manifest.get("skills")):
                return FileType.SKILL
            agent_references = (
                component_references_from_raw(manifest.get("agents"), "agents") if path.suffix == ".md" else None
            )
            for reference in agent_references or ():
                target = reference.resolve_target(plugin_root)
                resolved = FileType._referenced_file_type(path, target, FileType.AGENT, named_command=False)
                if resolved is not None:
                    return resolved
            context = plugin_command_context(path)
            if context is not None:
                if path.name == "SKILL.md" and any(target.role == "directory-skill" for target in context.targets):
                    return FileType.SKILL
                return FileType.COMMAND
            break
        return FileType.COMMAND if FileType._is_conventional_command(path) else None

    @staticmethod
    def _registered_skill_file(path: Path, plugin_root: Path, declarations: object) -> bool:
        """Honor additive skill registrations regardless of directory labels."""
        if path.name != "SKILL.md":
            return False
        return any(
            target in {path, path.parent}
            for reference in component_references_from_raw(declarations, "skills") or ()
            for target in reference.resolve(plugin_root, "skills").paths
        )

    @staticmethod
    def _referenced_file_type(
        path: Path, target: Path | None, file_type: FileType, *, named_command: bool
    ) -> FileType | None:
        """Keep folder-backed skills distinct from explicitly mapped command files."""
        if target is None:
            return None
        if path.name == "SKILL.md" and not named_command:
            return FileType.SKILL if target.is_dir() and path.parent == target else None
        if path == target or (target.is_dir() and path.parent == target):
            return file_type
        return None

    @staticmethod
    def _is_conventional_command(path: Path) -> bool:
        """Use the installed command root before nested labels or basenames."""
        if path.suffix != ".md":
            return False
        return FileType.is_command_directory(path.parent)

    @staticmethod
    def is_command_directory(directory: Path) -> bool:
        """Return whether an established Claude root owns this command directory."""
        for root in (directory, *directory.parents):
            if root.name == ".claude" or (root / ".claude-plugin/plugin.json").is_file():
                parts = directory.relative_to(root).parts
                return bool(parts) and parts[0] == "commands"
        # Absolute ancestry cannot establish a bare collection's scan root.
        # Preserve its legacy basename/agent precedence instead of promoting
        # skills or agents because an unrelated ancestor is named commands.
        return False

    @staticmethod
    def detect_file_type(
        path: Path, scan_context: ScanContext | None = None, plugin_root: Path | None = None
    ) -> FileType:
        """Detect file type from path structure and optional scan context.

        Args:
            path: Path to classify.
            scan_context: Optional structural scan context.
            plugin_root: Optional plugin root for context-aware classification.

        Returns:
            Classified FileType.
        """
        if (
            scan_context == ScanContext.PLUGIN
            and plugin_root is not None
            and FileType._is_plugin_scoped_unknown(path, plugin_root)
        ):
            return FileType.UNKNOWN

        if (manifest_type := FileType._capability_file_type(path)) is not None:
            result = manifest_type
        elif path.name == "SKILL.md":
            result = FileType.SKILL
        elif (
            path.name in {"plugin.json", "marketplace.json"}
            or (path / ".claude-plugin/plugin.json").exists()
            or (path / ".claude-plugin/marketplace.json").exists()
        ):
            result = FileType.PLUGIN
        elif "agents" in path.parts:
            result = FileType.AGENT
        elif "commands" in path.parts:
            result = FileType.COMMAND
        elif path.name == "hooks.json":
            result = FileType.HOOK_CONFIG
        elif "hooks" in path.parts:
            result = FileType.HOOK_SCRIPT
        elif path.name == "CLAUDE.md":
            result = FileType.CLAUDE_MD
        elif "references" in path.parts and path.suffix == ".md":
            result = FileType.REFERENCE
        elif path.suffix == ".md":
            result = FileType.MARKDOWN
        else:
            result = FileType.UNKNOWN
        return result


class FrontmatterRequirement(StrEnum):
    """Whether a capability path requires YAML frontmatter."""

    REQUIRED = "required"
    OPTIONAL = "optional"
    EXEMPT = "exempt"


NAME_BEARING_FILE_TYPES: frozenset[FileType] = frozenset({FileType.SKILL, FileType.AGENT, FileType.COMMAND})
"""File types whose frontmatter may carry a ``name`` field."""


def frontmatter_requirement(path: Path) -> FrontmatterRequirement:
    """Return the frontmatter requirement for a capability path."""
    if FileType.detect_file_type(path) == FileType.COMMAND:
        # Commands always need native validation, including filename and body
        # checks. Their validator accepts absent YAML metadata; documentation
        # basenames do not exempt an installed command from that validation.
        return FrontmatterRequirement.REQUIRED
    if path.name in FRONTMATTER_EXEMPT_FILENAMES:
        return FrontmatterRequirement.EXEMPT
    if path.name == "SKILL.md":
        return FrontmatterRequirement.REQUIRED

    parent_name = path.parent.name
    if FileType.detect_file_type(path) in {FileType.AGENT, FileType.COMMAND} or parent_name in {"agents", "commands"}:
        return FrontmatterRequirement.REQUIRED

    parts = set(path.parts)
    if "agents" in parts or "commands" in parts:
        return FrontmatterRequirement.OPTIONAL
    return FrontmatterRequirement.REQUIRED


def file_has_frontmatter(path: Path) -> bool:
    """Return whether a file begins with a YAML frontmatter delimiter."""
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return content.startswith("---")


__all__ = [
    "NAME_BEARING_FILE_TYPES",
    "FileType",
    "FrontmatterRequirement",
    "ScanContext",
    "file_has_frontmatter",
    "frontmatter_requirement",
]
