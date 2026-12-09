"""Normalize plugin component declarations and resolve their filesystem targets."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import JsonValue, TypeAdapter, ValidationError

ComponentKind = Literal["skills", "agents", "commands"]
_COMPONENT_FIELD = TypeAdapter(str | list[JsonValue])
_COMMAND_MAP = TypeAdapter(dict[str, JsonValue])
_COMMAND_TOOLS = TypeAdapter(list[str])


@dataclass(frozen=True)
class ManifestCommand:
    """A map entry's inline body and explicit preapproved tools.

    File frontmatter remains with its file validator: the published command
    map contract does not define precedence between overlapping declarations.
    """

    name: str
    content: str | None
    allowed_tools: tuple[str, ...]


def manifest_commands_from_raw(value: object) -> tuple[ManifestCommand, ...]:
    """Ingest map-owned command inputs without coercing invalid field shapes.

    Manifest shape diagnostics belong to the manifest validator. A malformed
    tool list does not hide a valid source/content selection or inline body.
    """
    try:
        commands = _COMMAND_MAP.validate_python(value, strict=True)
    except ValidationError:
        return ()
    entries: list[ManifestCommand] = []
    for name, entry in commands.items():
        if not isinstance(entry, dict) or ("source" in entry) == ("content" in entry):
            continue
        payload = entry.get("content") if "content" in entry else entry.get("source")
        if not isinstance(payload, str):
            continue
        try:
            tools = _COMMAND_TOOLS.validate_python(entry.get("allowedTools", []), strict=True)
        except ValidationError:
            tools = []
        entries.append(ManifestCommand(name, payload if "content" in entry else None, tuple(tools)))
    return tuple(entries)


@dataclass(frozen=True)
class ResolvedComponent:
    """Validity and scan targets for one declaration, including empty directories."""

    valid: bool
    paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class ComponentReference:
    """An authored path, preserved separately from its resolved scan targets."""

    path: str

    @property
    def relative_path(self) -> Path:
        """The lexical path used in registration diagnostics."""
        return Path(self.path.removeprefix("./"))

    def resolve_target(self, plugin_dir: Path) -> Path | None:
        """Resolve parent traversals without losing subsequent lexical aliases.

        Returns:
            A contained target path, or None for an out-of-plugin reference.
        """
        target = plugin_dir / self.relative_path
        root = plugin_dir.resolve()
        if not target.resolve().is_relative_to(root):
            return None
        parts = self.relative_path.parts
        if ".." in parts:
            prefix_length = len(parts) - parts[::-1].index("..")
            prefix = (plugin_dir / Path(*parts[:prefix_length])).resolve()
            if prefix.is_relative_to(root):
                target = plugin_dir / prefix.relative_to(root) / Path(*parts[prefix_length:])
        return target

    def resolve(self, plugin_dir: Path, kind: ComponentKind) -> ResolvedComponent:
        """Resolve only valid capability targets contained inside the plugin.

        Returns:
            Target validity and lexical scan paths for this component kind.
        """
        if kind == "commands":
            resolved = CommandReference(self).resolve(plugin_dir)
            return ResolvedComponent(resolved.valid, tuple(target.path for target in resolved.targets))
        target = self.resolve_target(plugin_dir)
        if target is None:
            return ResolvedComponent(False)
        root = plugin_dir.resolve()
        if target.is_file():
            valid = target.name == "SKILL.md" if kind == "skills" else target.suffix == ".md"
            return ResolvedComponent(valid, (target,) if valid else ())
        if kind == "skills":
            if target.is_dir():
                direct = target / "SKILL.md"
                if direct.is_file() and direct.resolve().is_relative_to(root):
                    children = (target,)
                else:
                    children = tuple(
                        child
                        for child in sorted(target.glob("*/SKILL.md"))
                        if child.is_file() and child.resolve().is_relative_to(root)
                    )
                return ResolvedComponent(bool(children), children)
        elif target.is_dir():
            children = tuple(
                child
                for child in sorted(target.glob("*.md"))
                if child.is_file() and child.resolve().is_relative_to(root)
            )
            return ResolvedComponent(True, children)
        return ResolvedComponent(False)


@dataclass(frozen=True)
class CommandTarget:
    """One active command source and its identity before frontmatter aliases."""

    path: Path
    initial_name: str
    role: Literal["file", "directory-skill"] = "file"


@dataclass(frozen=True)
class ResolvedCommands:
    """Validity and active sources for a command declaration."""

    valid: bool
    targets: tuple[CommandTarget, ...] = ()


def _command_cache_directory(name: str) -> bool:
    # Claude2.1.337 jin -> bit/EM -> jk/Rf normalizes cache directory labels.
    # These exact ranges and trailing characters come from that predicate.
    normalized = "".join(
        char
        for char in name
        if not (
            "\u200c" <= char <= "\u200f"
            or "\u202a" <= char <= "\u202e"
            or "\u206a" <= char <= "\u206f"
            or char == "\ufeff"
        )
    )
    return normalized.upper().lower().rstrip(". ") == ".mcpb-cache"


def _select_command_skill(candidates: list[Path]) -> Path | None:
    # Canonical spelling is stable for portable comparisons. Multiple case
    # spellings have runtime locale-dependent precedence outside this review.
    candidates.sort(key=lambda path: (path.name != "SKILL.md", path.name))
    return next((path for path in candidates if not path.is_symlink() and path.is_file()), None)


def command_directory_skill(directory: Path) -> Path | None:
    """Find a capability marker using an automatically invalidated directory key.

    Repeated per-source classification must not relist every sibling. Entry
    creation, removal, replacement and root-link retargeting change this key;
    content and file metadata remain uncached. lru_cache uses its library size.
    """
    try:
        observed = directory.stat()
    except OSError:
        return None
    return _cached_command_skill(
        directory, (observed.st_dev, observed.st_ino, observed.st_mtime_ns, observed.st_ctime_ns)
    )


@lru_cache
def _cached_command_skill(directory: Path, _signature: tuple[int, int, int, int]) -> Path | None:
    try:
        candidates = [path for path in directory.iterdir() if path.name.casefold() == "skill.md"]
    except OSError:
        return None
    return _select_command_skill(candidates)


def _command_target(path: Path, directory: Path) -> CommandTarget:
    relative = path.relative_to(directory)
    if path.name.casefold() == "skill.md":
        parts = relative.parent.parts or (directory.name,)
        return CommandTarget(path, ":".join(parts), "directory-skill")
    # Vli strips a literal lowercase .md suffix even though directory
    # collection accepts .MD as well; preserve that initial identity.
    relative = relative.with_suffix("") if relative.suffix == ".md" else relative
    return CommandTarget(path, ":".join(relative.parts))


def _command_directory_targets(directory: Path, plugin: Path) -> tuple[CommandTarget, ...]:
    """Walk a plugin collection, pruning supporting files at capability folders.

    The pinned Claude loader contract is recorded in the versioned command
    directory review. Its implementation traversal budgets are not lint rules.
    """
    root = plugin.resolve()
    pending = [directory]
    targets: list[CommandTarget] = []
    while pending:
        current = pending.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        skill = _select_command_skill([child for child in entries if child.name.casefold() == "skill.md"])
        if skill is not None:
            if skill.resolve().is_relative_to(root):
                targets.append(_command_target(skill, directory))
            continue
        for child in entries:
            if child.is_symlink() or not child.resolve().is_relative_to(root):
                continue
            if child.is_dir():
                if not _command_cache_directory(child.name):
                    pending.append(child)
            elif child.is_file() and child.suffix.lower() == ".md":
                targets.append(_command_target(child, directory))
    return tuple(sorted(targets, key=lambda target: target.path))


@dataclass(frozen=True)
class CommandReference:
    """Preserve map-source file shape separately from collection declarations."""

    source: ComponentReference
    map_name: str | None = None

    def resolve(self, plugin: Path) -> ResolvedCommands:
        """Resolve active file or collection targets without promoting map directories."""
        target = self.source.resolve_target(plugin)
        if target is None:
            return ResolvedCommands(False)
        if target.is_file() and target.suffix == ".md":
            name = self.map_name if self.map_name is not None else target.stem
            return ResolvedCommands(True, (CommandTarget(target, name),))
        if self.map_name is None and target.is_dir():
            return ResolvedCommands(True, _command_directory_targets(target, plugin))
        return ResolvedCommands(False)

    def match(self, plugin: Path, path: Path) -> CommandTarget | None:
        """Match one source without expanding the entire command collection again."""
        target = self.source.resolve_target(plugin)
        if (
            target is None
            or not path.is_file()
            or path.suffix.lower() != ".md"
            or not path.resolve().is_relative_to(plugin.resolve())
        ):
            return None
        if target == path:
            return (
                CommandTarget(path, self.map_name if self.map_name is not None else path.stem)
                if path.suffix == ".md"
                else None
            )
        if self.map_name is not None or not target.is_dir() or not path.is_relative_to(target) or path.is_symlink():
            return None
        parents = [
            target / Path(*path.parent.relative_to(target).parts[:index])
            for index in range(len(path.parent.relative_to(target).parts) + 1)
        ]
        for parent in parents:
            if parent != target and (parent.is_symlink() or _command_cache_directory(parent.name)):
                return None
            skill = command_directory_skill(parent)
            if skill is not None:
                return _command_target(path, target) if skill == path else None
        return _command_target(path, target)


def command_references_from_raw(value: object) -> tuple[CommandReference, ...] | None:
    """Ingest commands once while retaining map-key names and file-only sources."""
    if isinstance(value, dict):
        named = command_source_references_from_raw(value)
        return tuple(CommandReference(reference, name) for name, reference in named) if named is not None else None
    references = component_references_from_raw(value, "commands")
    return tuple(CommandReference(reference) for reference in references) if references is not None else None


def command_source_references_from_raw(value: object) -> tuple[tuple[str, ComponentReference], ...] | None:
    """Validate a command map while retaining each source's effective name.

    Returns:
        Named source references, an empty tuple for an inline-only map, or
        None when the value is not a valid command map. Manifest shape errors
        remain the manifest validator's responsibility.
    """
    try:
        commands = _COMMAND_MAP.validate_python(value, strict=True)
    except ValidationError:
        return None
    references: list[tuple[str, ComponentReference]] = []
    for name, entry in commands.items():
        if not isinstance(entry, dict) or "content" in entry:
            continue
        source = entry.get("source")
        if isinstance(source, str) and "\x00" not in source:
            references.append((name, ComponentReference(source)))
    return tuple(references)


def component_references_from_raw(
    value: object, kind: ComponentKind | None = None
) -> tuple[ComponentReference, ...] | None:
    """Normalize a scalar/list declaration without coercing invalid items to paths.

    Missing or malformed fields return None. Malformed list members remain the
    manifest validator's responsibility; valid string members can still be scanned.

    Returns:
        Authored path references, or None when no declaration can be ingested.
    """
    # The commands object-map form replaces default command discovery even
    # when it contains only inline content. An empty tuple preserves that
    # authored declaration, whereas None means absent/unrecognized.
    if kind == "commands" and isinstance(value, dict):
        named = command_source_references_from_raw(value)
        return tuple(reference for _name, reference in named) if named is not None else None
    try:
        parsed = _COMPONENT_FIELD.validate_python(value, strict=True)
    except ValidationError:
        return None
    items = [parsed] if isinstance(parsed, str) else parsed
    return tuple(ComponentReference(item) for item in items if isinstance(item, str) and "\x00" not in item)
