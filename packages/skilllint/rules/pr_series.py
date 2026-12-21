"""PR-series plugin registration rules (PR001, PR002, and PR005).

``PluginRegistrationValidator`` in ``validators/plugins.py`` packages these
results into a ``ValidationResult``.

Detection needs the plugin manifest and the filesystem, not frontmatter, so
each function takes the input it actually reads.

The validator is wired into plugin-root validation.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from skilllint.boundary.component_references import (
    CommandReference,
    ComponentKind,
    ComponentReference,
    command_references_from_raw,
    component_references_from_raw,
)
from skilllint.frontmatter_core import FRONTMATTER_EXEMPT_FILENAMES
from skilllint.rule_registry import _make_issue, skilllint_rule

if TYPE_CHECKING:
    from skilllint.models import ValidationIssue, YamlValue

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------


def _contained_lexical_relative(path: Path, plugin_dir: Path) -> Path | None:
    if not path.resolve().is_relative_to(plugin_dir.resolve()):
        return None
    return Path(os.path.normpath(str(path.relative_to(plugin_dir))))


def find_actual_capabilities(plugin_dir: Path) -> tuple[set[Path], set[Path], set[Path]]:
    """Find all actual capability files in a plugin directory.

    Args:
        plugin_dir: Path to the plugin directory.

    Returns:
        Tuple of (actual_skills, actual_agents, actual_commands) as sets of
        paths relative to plugin_dir.
    """
    actual_skills: set[Path] = set()
    actual_agents: set[Path] = set()
    actual_commands: set[Path] = set()

    skills_dir = plugin_dir / "skills"
    if skills_dir.is_dir():
        actual_skills = {
            relative
            for d in skills_dir.glob("*/")
            if d.is_dir() and (d / "SKILL.md").exists()
            if (relative := _contained_lexical_relative(d, plugin_dir)) is not None
        }

    agents_dir = plugin_dir / "agents"
    if agents_dir.is_dir():
        actual_agents = {
            relative
            for f in agents_dir.rglob("*.md")
            if f.is_file() and f.name not in FRONTMATTER_EXEMPT_FILENAMES
            if (relative := _contained_lexical_relative(f, plugin_dir)) is not None
        }

    commands_dir = plugin_dir / "commands"
    if commands_dir.is_dir():
        actual_commands = {
            relative
            for target in CommandReference(ComponentReference("./commands")).resolve(plugin_dir).targets
            for f in (target.path,)
            if f.is_file() and f.name not in FRONTMATTER_EXEMPT_FILENAMES
            if (relative := _contained_lexical_relative(f, plugin_dir)) is not None
        }

    return actual_skills, actual_agents, actual_commands


def _component_paths(manifest: dict[str, YamlValue], plugin_dir: Path, field: ComponentKind) -> list[Path]:
    """Parse registered capability paths from a plugin.json field.

    Args:
        manifest: Loaded plugin.json content.
        plugin_dir: Plugin directory path.
        field: Field name (skills, agents, commands).

    Returns:
        Set of registered paths relative to plugin_dir.
    """
    return [reference.relative_path for reference in component_references_from_raw(manifest.get(field), field) or ()]


def _registered_component_files(manifest: dict[str, YamlValue], plugin_dir: Path, field: ComponentKind) -> set[Path]:
    registered: set[Path] = set()
    if field == "commands":
        return {
            relative
            for reference in command_references_from_raw(manifest.get("commands")) or ()
            for target in reference.resolve(plugin_dir).targets
            if target.path.name not in FRONTMATTER_EXEMPT_FILENAMES
            if (relative := _contained_lexical_relative(target.path, plugin_dir)) is not None
        }
    for reference in component_references_from_raw(manifest.get(field), field) or ():
        registered.update(
            relative
            for file in reference.resolve(plugin_dir, field).paths
            if file.name not in FRONTMATTER_EXEMPT_FILENAMES
            if (relative := _contained_lexical_relative(file, plugin_dir)) is not None
        )
    return registered


# ---------------------------------------------------------------------------
# PR001 — Capability exists but not explicitly registered in plugin.json
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PR001",
    severity="warning",
    category="plugin-registration",
    platforms=["claude-code"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/plugins-reference.md#how-each-key-combines-with-its-default-location",
    },
)
def check_pr001(manifest: dict[str, YamlValue], plugin_dir: Path) -> list[ValidationIssue]:
    """## PR001 — Capability exists but not explicitly registered

    ## What it does
    Checks for agent or command files on disk inside a plugin directory when
    `agents` or `commands` is explicitly declared in `plugin.json` without
    listing those files (for example, `agents/` contains `reviewer.md` while
    `"agents": []`).

    ## Why is this bad?
    Declaring `agents` or `commands` in `plugin.json` overrides default
    directory auto-discovery, so omitted files on disk are ignored when the
    plugin is loaded.

    ## Example
    ```json
    {
      "name": "my-plugin",
      "agents": []
    }
    ```

    Use instead:

    ```json
    {
      "name": "my-plugin",
      "agents": ["./agents/reviewer.md"]
    }
    ```

    ## References
    - [Claude Code Plugins Reference: How each key combines with its default location](https://code.claude.com/docs/en/plugins-reference.md#how-each-key-combines-with-its-default-location)
    """
    _actual_skills, actual_agents, actual_commands = find_actual_capabilities(plugin_dir)
    registered_agents = _registered_component_files(manifest, plugin_dir, "agents")
    registered_commands = _registered_component_files(manifest, plugin_dir, "commands")

    issues: list[ValidationIssue] = []

    # ``agents``/``commands`` replace default discovery once declared
    # (path-behavior-rules): an unregistered file under the default
    # directory is then a genuine gap.  When the field is absent, the
    # default directory is still auto-discovered wholesale, so PR001 is
    # suppressed for it.
    issues.extend(
        _make_issue(
            field="plugin.json",
            severity="warning",
            message=f"Agent '{orphan}' exists but is not registered",
            code="PR001",
            suggestion=f"Add './{orphan}' to the agents array in plugin.json",
        )
        for orphan in sorted(actual_agents - registered_agents)
        if "agents" in manifest
    )

    issues.extend(
        _make_issue(
            field="plugin.json",
            severity="warning",
            message=f"Command '{orphan}' exists but is not registered",
            code="PR001",
            suggestion=f"Add './{orphan}' to the commands array in plugin.json",
        )
        for orphan in sorted(actual_commands - registered_commands)
        if "commands" in manifest
    )

    return issues


# ---------------------------------------------------------------------------
# PR002 — Registered capability path does not exist
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PR002",
    severity="error",
    category="plugin-registration",
    platforms=["claude-code"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/plugins/manifest-reference.md#containment-and-existence",
    },
)
def check_pr002(manifest: dict[str, YamlValue], plugin_dir: Path) -> list[ValidationIssue]:
    """## PR002 — Registered capability path does not exist

    ## What it does
    Checks that every skill, agent, or command path listed in `plugin.json`
    resolves to an existing file or directory inside the plugin.

    ## Why is this bad?
    A missing registered path causes plugin loading or capability invocation to
    fail at runtime.

    ## Example
    ```json
    {
      "name": "my-plugin",
      "skills": ["./skills/missing-skill"]
    }
    ```

    Use instead:

    ```json
    {
      "name": "my-plugin",
      "skills": ["./skills/existing-skill"]
    }
    ```

    ## References
    - [Claude Code Plugin Manifest Reference: Containment and existence](https://code.claude.com/docs/en/plugins/manifest-reference.md#containment-and-existence)
    """
    issues: list[ValidationIssue] = []

    issues.extend(
        _make_issue(
            field="plugin.json",
            severity="error",
            message=f"Registered skill '{ref}' does not exist",
            code="PR002",
            suggestion=f"Remove from plugin.json or create {ref}/SKILL.md",
        )
        for ref in _component_paths(manifest, plugin_dir, "skills")
        if not ComponentReference(str(ref)).resolve(plugin_dir, "skills").valid
    )

    issues.extend(
        _make_issue(
            field="plugin.json",
            severity="error",
            message=f"Registered agent '{ref}' does not exist",
            code="PR002",
            suggestion=f"Remove from plugin.json or create {ref}",
        )
        for ref in _component_paths(manifest, plugin_dir, "agents")
        if not ComponentReference(str(ref)).resolve(plugin_dir, "agents").valid
    )

    issues.extend(
        _make_issue(
            field="plugin.json",
            severity="error",
            message=f"Registered command '{ref}' does not exist",
            code="PR002",
            suggestion=f"Remove from plugin.json or create {ref}",
        )
        for reference in command_references_from_raw(manifest.get("commands")) or ()
        for ref in (reference.source.relative_path,)
        if not reference.resolve(plugin_dir).valid
    )

    return issues


# ---------------------------------------------------------------------------
# PR005 — Registered command path is a skill directory (contains SKILL.md)
# ---------------------------------------------------------------------------


@skilllint_rule(
    "PR005",
    severity="info",
    category="plugin-registration",
    platforms=["claude-code"],
    authority={
        "origin": "code.claude.com",
        "reference": "https://code.claude.com/docs/en/plugins/manifest-reference.md#commands",
    },
)
def check_pr005(manifest: dict[str, YamlValue], plugin_dir: Path) -> list[ValidationIssue]:
    """## PR005 — Registered command path is a skill directory

    ## What it does
    Checks whether a path registered under `commands` in `plugin.json` points
    to a directory containing `SKILL.md`.

    ## Why is this bad?
    Skill directories belong under `skills` in `plugin.json`; registering them
    under `commands` misclassifies the capability.

    ## Example
    ```json
    {
      "name": "my-plugin",
      "commands": ["./skills/my-skill"]
    }
    ```

    Use instead:

    ```json
    {
      "name": "my-plugin",
      "skills": ["./skills/my-skill"]
    }
    ```

    ## References
    - [Claude Code Plugins Manifest Reference: Commands](https://code.claude.com/docs/en/plugins/manifest-reference.md#commands)
    """
    return [
        _make_issue(
            field="plugin.json",
            severity="info",
            message=(
                f"Registered command '{ref}' is a skill directory (contains SKILL.md). "
                f"Consider listing it under 'skills' instead of 'commands' to enable the skill "
                f"base-directory prefix and CLAUDE_SKILL_DIR substitution."
            ),
            code="PR005",
            suggestion=f"Move '{ref}' from the 'commands' array to the 'skills' array in plugin.json",
        )
        for reference in command_references_from_raw(manifest.get("commands")) or ()
        if reference.map_name is None
        for ref in (reference.source.relative_path,)
        if (plugin_dir / ref).is_dir() and (plugin_dir / ref / "SKILL.md").exists()
    ]


__all__ = ["check_pr001", "check_pr002", "check_pr005", "find_actual_capabilities"]
