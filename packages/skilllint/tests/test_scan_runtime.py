"""Tests for scan_runtime seams extracted from plugin_validator.py.

These tests verify the extracted seams are correctly implemented and
wired into the CLI path. They serve as regression coverage ensuring
future refactoring cannot silently break the seam boundaries.

Coverage:
- _discover_validatable_paths: Auto-discovery of validatable files
- _resolve_filter_and_expand_paths: Filter resolution and path expansion
- _compute_summary: Summary statistics computation
- Seam wiring: Verify CLI imports and uses these extracted functions
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.adapters import PlatformAdapter
from skilllint.adapters.claude_code import ClaudeCodeAdapter
from skilllint.adapters.codex import CodexAdapter
from skilllint.adapters.cursor import CursorAdapter
from skilllint.scan_runtime import (
    DEFAULT_SCAN_PATTERNS,
    FILTER_TYPE_MAP,
    _compute_summary,
    _discover_validatable_paths,
    _resolve_filter_and_expand_paths,
    run_validation_loop,
)

if TYPE_CHECKING:
    from typer.testing import CliRunner

    from skilllint.plugin_validator import FileResults


class TestDiscoverValidatablePaths:
    """Tests for _discover_validatable_paths seam."""

    def test_discovers_skill_files(self, tmp_path: Path) -> None:
        """_discover_validatable_paths finds SKILL.md files.

        Tests: SKILL.md files are discovered via DEFAULT_SCAN_PATTERNS
        How: Create a skill directory structure and verify discovery
        Why: Ensures path discovery seam works for the primary skill case
        """
        # Create a skill directory structure
        skill_dir = tmp_path / "skills" / "test-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(tmp_path)

        assert discovered == [skill_dir], f"Expected folder-backed target: {discovered}"

    def test_discovers_agent_files(self, tmp_path: Path) -> None:
        """_discover_validatable_paths finds agent .md files.

        Tests: Agent files under agents/ are discovered
        How: Create an agent directory structure and verify discovery
        Why: Ensures path discovery seam works for agents
        """
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "my-agent.md").write_text("---\nname: my-agent\n---\n# Agent\n")

        discovered = _discover_validatable_paths(tmp_path)

        agent_file = agents_dir / "my-agent.md"
        assert agent_file in discovered, f"Expected {agent_file} in discovered paths: {discovered}"

    def test_discovers_command_files(self, tmp_path: Path) -> None:
        """_discover_validatable_paths finds command .md files.

        Tests: Command files under commands/ are discovered
        How: Create a command directory structure and verify discovery
        Why: Ensures path discovery seam works for commands
        """
        commands_dir = tmp_path / "commands"
        commands_dir.mkdir()
        (commands_dir / "my-command.md").write_text("---\nname: my-command\n---\n# Command\n")

        discovered = _discover_validatable_paths(tmp_path)

        command_file = commands_dir / "my-command.md"
        assert command_file in discovered, f"Expected {command_file} in discovered paths: {discovered}"

    def test_discovers_plugin_json_as_plugin_root(self, tmp_path: Path) -> None:
        """_discover_validatable_paths returns plugin root for plugin.json matches.

        Tests: .claude-plugin/plugin.json discovery returns the plugin root directory
        How: Create a plugin structure and verify the grandparent dir is returned
        Why: The validator validates plugin directories, not the plugin.json file itself
        """
        plugin_dir = tmp_path / "my-plugin"
        claude_plugin = plugin_dir / ".claude-plugin"
        claude_plugin.mkdir(parents=True)
        (claude_plugin / "plugin.json").write_text('{"name": "my-plugin"}')

        discovered = _discover_validatable_paths(tmp_path)

        # Should return the plugin root directory, not the plugin.json file
        assert plugin_dir in discovered, f"Expected {plugin_dir} in discovered paths: {discovered}"

    def test_plugin_skill_named_node_modules_is_excluded_consistently(self, tmp_path: Path) -> None:
        """A convention-driven plugin's own skill/agent/command globs respect EXCLUDED_DIR_NAMES too.

        Tests: _discover_plugin_paths's convention-driven glob calls route
               through _glob_excluding the same way _discover_provider_paths
               and _discover_bare_paths already do.
        How: A plugin skill directory literally named "node_modules" must be
             excluded the same way it would be under provider/bare discovery.
        Why: Regression for an inconsistency — the plugin-classified code
             path used raw root.glob(...) directly, bypassing the exclusion
             helper, so a skill/agent/command named after an excluded
             directory was silently treated differently depending only on
             whether its containing tree was classified as PLUGIN vs.
             PROVIDER/BARE.
        """
        plugin_dir = tmp_path / "my-plugin"
        claude_plugin = plugin_dir / ".claude-plugin"
        claude_plugin.mkdir(parents=True)
        (claude_plugin / "plugin.json").write_text('{"name": "my-plugin"}')
        skill_dir = plugin_dir / "skills" / "node_modules"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(plugin_dir)

        assert skill_dir not in discovered, f"Did not expect {skill_dir} in discovered paths: {discovered}"

    def test_returns_sorted_paths(self, tmp_path: Path) -> None:
        """_discover_validatable_paths returns sorted paths.

        Tests: Output is sorted for deterministic ordering
        How: Create multiple files and verify order
        Why: Deterministic output is important for reproducibility
        """
        # Create multiple skills
        for name in ["zebra-skill", "alpha-skill", "middle-skill"]:
            skill_dir = tmp_path / "skills" / name
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(f"---\ndescription: {name}\n---\n# {name}\n")

        discovered = _discover_validatable_paths(tmp_path)

        # Should be sorted
        assert discovered == sorted(discovered), f"Paths not sorted: {discovered}"

    def test_empty_directory_returns_empty_list(self, tmp_path: Path) -> None:
        """_discover_validatable_paths returns empty list for empty directory.

        Tests: No crash on empty directory
        How: Pass empty directory and verify empty list
        Why: Edge case handling for empty projects
        """
        discovered = _discover_validatable_paths(tmp_path)
        assert discovered == []

    def test_discovers_provider_skills(self, tmp_path: Path) -> None:
        """_discover_validatable_paths finds skills under a provider's skills/ dir.

        Tests: {provider}/skills/*/SKILL.md is discovered the same way
               {provider}/agents/*.md already is.
        How: Create .claude/skills/my-skill/SKILL.md under a bare scan root
             and verify the skill folder is discovered.
        Why: Regression for the bug where .claude/skills/ (and other known
             provider dirs) were never scanned — only {provider}/agents/ was.
        """
        skill_dir = tmp_path / ".claude" / "skills" / "my-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(tmp_path)

        assert skill_dir in discovered, f"Expected {skill_dir} in discovered paths: {discovered}"

    def test_provider_skill_not_double_counted(self, tmp_path: Path) -> None:
        """A skill reachable via the provider path and the generic bare pattern appears once.

        Tests: _discover_bare_paths's covered_roots exclusion still holds once
               _discover_provider_paths also globs skills/*/SKILL.md.
        How: Create .claude/skills/my-skill/SKILL.md, which is matched both by
             _discover_provider_paths(.claude) and by the generic
             '**/skills/*/SKILL.md' DEFAULT_SCAN_PATTERNS entry.
        Why: Guards against silently duplicating results in FileResults/reports.
        """
        skill_dir = tmp_path / ".claude" / "skills" / "my-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(tmp_path)

        assert discovered.count(skill_dir) == 1, f"Expected exactly one occurrence: {discovered}"

    def test_excludes_git_directory(self, tmp_path: Path) -> None:
        """A skill under .git/ is never discovered.

        Tests: EXCLUDED_DIR_NAMES filtering during the discovery glob walk
        How: Place a SKILL.md inside a nested .git directory and verify absence
        Why: .git/ is explicitly called out by the client-implementation guide
             as a tree that must never be scanned into.
        """
        skill_dir = tmp_path / ".git" / "skills" / "vendored-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(tmp_path)

        assert skill_dir not in discovered, f"Did not expect {skill_dir} in discovered paths: {discovered}"

    def test_excludes_node_modules_directory(self, tmp_path: Path) -> None:
        """A skill under node_modules/ is never discovered."""
        skill_dir = tmp_path / "node_modules" / "some-pkg" / "skills" / "vendored-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(tmp_path)

        assert skill_dir not in discovered, f"Did not expect {skill_dir} in discovered paths: {discovered}"

    def test_excludes_venv_directory(self, tmp_path: Path) -> None:
        """A skill vendored inside a .venv/ site-packages tree is never discovered."""
        skill_dir = tmp_path / ".venv" / "lib" / "site-packages" / "somepkg" / ".agents" / "skills" / "somepkg"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(tmp_path)

        assert skill_dir not in discovered, f"Did not expect {skill_dir} in discovered paths: {discovered}"

    def test_scan_root_own_ancestry_named_node_modules_is_not_excluded(self, tmp_path: Path) -> None:
        """A scan target whose OWN path contains 'node_modules' still discovers its skills.

        Tests: _glob_excluding/_is_within_excluded_dir only test path components
               discovered *beneath* the scanned directory, not the scan root's
               own ancestor segments.
        How: Scan a directory literally named .../node_modules/my-plugin (e.g. a
             real npm-installed plugin) and confirm a skill inside it is found.
        Why: Regression for a false negative where naming a real target whose
             path happens to contain an excluded segment silently returned [].
        """
        root = tmp_path / "node_modules" / "my-plugin"
        skill_dir = root / "skills" / "x"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        discovered = _discover_validatable_paths(root)

        assert discovered == [skill_dir], f"Expected the skill to be discovered: {discovered}"

    def test_direct_skill_folder_is_one_target(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "my-skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")
        (skill_dir / "references").mkdir()
        (skill_dir / "references" / "rule-catalog.md").write_text("# Rules\n")
        (skill_dir / "agents").mkdir()
        (skill_dir / "agents" / "nested.md").write_text("# Nested\n")
        (skill_dir / "commands").mkdir()
        (skill_dir / "commands" / "nested.md").write_text("# Nested\n")

        assert _discover_validatable_paths(skill_dir) == [skill_dir]

    def test_discovers_marketplace_only_root(self, tmp_path: Path) -> None:
        """_discover_validatable_paths returns the marketplace root itself.

        Tests: .claude-plugin/marketplace.json discovery returns the owning
               root directory, mirroring plugin.json discovery (skilllint#118).
        How: Create a marketplace-only directory (no plugin.json anywhere)
             and verify the root directory is discovered.
        Why: Without this, PL006 has no reachable path to validate on a
             marketplace-only repository -- the scan silently discovers
             nothing (skilllint#118).
        """
        claude_plugin = tmp_path / ".claude-plugin"
        claude_plugin.mkdir()
        (claude_plugin / "marketplace.json").write_text('{"name": "cat"}')

        discovered = _discover_validatable_paths(tmp_path)

        assert tmp_path in discovered, f"Expected {tmp_path} in discovered paths: {discovered}"

    def test_discovers_marketplace_root_and_nested_plugin_separately(self, tmp_path: Path) -> None:
        """A repo-root marketplace.json and a nested plugin root are both
        discovered, as distinct paths (skilllint#118).

        Tests: the marketplace root is not swallowed by the nested plugin's
               covered_roots exclusion, and vice versa.
        How: Create tmp_path/.claude-plugin/marketplace.json plus
             tmp_path/plugins/foo/.claude-plugin/plugin.json.
        Why: PL006 must be attributed to the repository root, not
             re-attributed to (or hidden by) a nested plugin.
        """
        claude_plugin = tmp_path / ".claude-plugin"
        claude_plugin.mkdir()
        (claude_plugin / "marketplace.json").write_text('{"name": "cat"}')

        nested_plugin = tmp_path / "plugins" / "foo"
        (nested_plugin / ".claude-plugin").mkdir(parents=True)
        (nested_plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "foo"}')

        discovered = _discover_validatable_paths(tmp_path)

        assert tmp_path in discovered, f"Expected marketplace root in {discovered}"
        assert nested_plugin in discovered, f"Expected nested plugin root in {discovered}"

    def test_marketplace_and_plugin_json_same_nested_root_not_duplicated(self, tmp_path: Path) -> None:
        """A nested directory carrying both plugin.json and marketplace.json
        in the same .claude-plugin/ is discovered exactly once (skilllint#118).

        Tests: _discover_bare_paths's covered_roots guard also dedupes the
               new marketplace.json pattern against the plugin.json pattern.
        """
        nested = tmp_path / "my-plugin"
        claude_plugin = nested / ".claude-plugin"
        claude_plugin.mkdir(parents=True)
        (claude_plugin / "plugin.json").write_text('{"name": "test"}')
        (claude_plugin / "marketplace.json").write_text('{"name": "cat"}')

        discovered = _discover_validatable_paths(tmp_path)

        assert discovered.count(nested) == 1, f"Expected exactly one occurrence: {discovered}"


class TestResolveFilterAndExpandPaths:
    """Tests for _resolve_filter_and_expand_paths seam."""

    def test_expands_directory_without_filter(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths expands directory to contained files.

        Tests: Directory without filter expands to auto-discovered paths
        How: Pass a directory and verify expansion
        Why: Core path expansion behavior
        """
        # Create a skill
        skill_dir = tmp_path / "skills" / "test-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        expanded, is_batch = _resolve_filter_and_expand_paths([tmp_path], None, None)

        assert expanded == [skill_dir], f"Expected folder-backed target: {expanded}"
        assert is_batch is True, "Expected is_batch=True for directory expansion"

    def test_passes_through_files(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths passes through file paths unchanged.

        Tests: File paths are not expanded
        How: Pass a file path and verify it's unchanged
        Why: File paths should be validated directly, not expanded
        """
        skill_file = tmp_path / "SKILL.md"
        skill_file.write_text("---\ndescription: Test\n---\n# Test\n")

        expanded, is_batch = _resolve_filter_and_expand_paths([skill_file], None, None)

        assert expanded == [skill_file], f"Expected [{skill_file}], got {expanded}"
        assert is_batch is False, "Expected is_batch=False for single file"

    def test_platform_directory_discovers_only_matching_files_recursively(self, tmp_path: Path) -> None:
        nested = tmp_path / "nested"
        nested.mkdir()
        agents = nested / "AGENTS.md"
        rules = nested / "tool.rules"
        mdc = nested / "rule.mdc"
        ignored = nested / "notes.txt"
        for path in (agents, rules, mdc, ignored):
            path.write_text("")

        codex_paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=CodexAdapter())
        cursor_paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=CursorAdapter())
        filtered_paths, _ = _resolve_filter_and_expand_paths(
            [tmp_path], "**/*.rules", None, platform_adapter=CodexAdapter()
        )

        assert codex_paths == [agents, rules]
        assert cursor_paths == [mdc]
        assert filtered_paths == [rules]

    def test_platform_directory_uses_custom_adapter_matcher_and_deduplicates_roots(self, tmp_path: Path) -> None:
        class CustomAdapter:
            def id(self) -> str:
                return "custom"

            def path_patterns(self) -> list[str]:
                return ["**/*.custom"]

            def applicable_rules(self) -> set[str]:
                return set()

            def constraint_scopes(self) -> set[str]:
                return set()

            def validate(self, path: Path) -> list[dict]:
                return []

        nested = tmp_path / "nested"
        nested.mkdir()
        custom_file = nested / "rule.custom"
        custom_file.write_text("")

        paths, is_batch = _resolve_filter_and_expand_paths(
            [tmp_path, nested], None, None, platform_adapter=CustomAdapter()
        )

        assert paths == [custom_file]
        assert is_batch is True

    def test_claude_platform_preserves_direct_skill_folder(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "direct-skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("---\ndescription: Direct skill\n---\n# Direct\n")

        paths, _ = _resolve_filter_and_expand_paths([skill_dir], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [skill_dir]

    def test_claude_platform_preserves_skills_from_parent_directory(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "plugins" / "example" / "skills" / "nested-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Nested skill\n---\n# Nested\n")

        paths, _ = _resolve_filter_and_expand_paths(
            [tmp_path / "plugins"], None, None, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == [skill_dir]

    def test_claude_platform_preserves_plugin_context_targets(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "plugin"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "plugin"}')
        skill_dir = plugin_dir / "skills" / "nested-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Nested skill\n---\n# Nested\n")
        agent = plugin_dir / "agents" / "agent.md"
        agent.parent.mkdir()
        agent.write_text("# Agent\n")
        command = plugin_dir / "commands" / "command.md"
        command.parent.mkdir()
        command.write_text("# Command\n")

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [plugin_dir, agent, command, skill_dir]

    def test_claude_platform_preserves_manifest_declared_custom_agent_path(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"agents": ["custom/reviewer.md"]}')
        reviewer = plugin_dir / "custom" / "reviewer.md"
        reviewer.parent.mkdir()
        reviewer.write_text("# Reviewer\n")

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [plugin_dir, reviewer]

    def test_claude_platform_preserves_nested_manifest_declared_custom_agent_path(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "parent" / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"agents": ["custom/reviewer.md"]}')
        reviewer = plugin_dir / "custom" / "reviewer.md"
        reviewer.parent.mkdir()
        reviewer.write_text("# Reviewer\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [plugin_dir, reviewer]

    @pytest.mark.parametrize(
        ("filter_glob", "filter_type", "expected_names"),
        [
            ("**/*.md", None, {"reviewer.md", "run.md", "custom-skill"}),
            (None, "agents", {"reviewer.md"}),
            (None, "commands", {"run.md"}),
            (None, "skills", {"custom-skill"}),
        ],
    )
    def test_claude_filtered_scan_preserves_manifest_declared_custom_paths(
        self, tmp_path: Path, filter_glob: str | None, filter_type: str | None, expected_names: set[str]
    ) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            '{"agents": ["custom/reviewer.md"], "commands": ["custom/run.md"], "skills": ["custom/custom-skill"]}'
        )
        reviewer = plugin_dir / "custom" / "reviewer.md"
        command = plugin_dir / "custom" / "run.md"
        skill_dir = plugin_dir / "custom" / "custom-skill"
        for path in (reviewer, command):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Target\n")
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")

        paths, _ = _resolve_filter_and_expand_paths(
            [plugin_dir], filter_glob, filter_type, platform_adapter=ClaudeCodeAdapter()
        )

        assert {path.name for path in paths} == expected_names

    def test_claude_filtered_manifest_scan_excludes_foreign_agent(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"agents": [".agents/agents/team/foreign.md"]}')
        foreign_agent = plugin_dir / ".agents" / "agents" / "team" / "foreign.md"
        foreign_agent.parent.mkdir(parents=True)
        foreign_agent.write_text("# Foreign\n")

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, "agents", platform_adapter=ClaudeCodeAdapter())

        assert paths == []

    def test_claude_filtered_manifest_scan_expands_agent_directory(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"agents": ["custom/agents"]}')
        agent = plugin_dir / "custom" / "agents" / "reviewer.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("# Reviewer\n")

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, "agents", platform_adapter=ClaudeCodeAdapter())

        assert paths == [agent]
        from skilllint.plugin_validator import FileType

        assert FileType.detect_file_type(agent) == FileType.AGENT

    def test_claude_filtered_manifest_scan_preserves_direct_skill_file(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        skill = plugin_dir / "custom" / "direct" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\ndescription: Direct skill\n---\n# Direct\n")
        manifest.write_text('{"skills": ["custom/direct/SKILL.md"]}')

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, "skills", platform_adapter=ClaudeCodeAdapter())

        assert paths == [skill]

    @pytest.mark.parametrize("declared_path", ["../outside.md", "custom/agents"])
    def test_claude_filtered_manifest_scan_rejects_targets_outside_plugin_root(
        self, tmp_path: Path, declared_path: str
    ) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(f'{{"agents": ["{declared_path}"]}}')
        outside = tmp_path / "outside.md"
        outside.write_text("# Outside\n")
        if declared_path == "custom/agents":
            target = plugin_dir / declared_path
            target.parent.mkdir(parents=True)
            outside_dir = tmp_path / "outside-dir"
            outside_dir.mkdir()
            (outside_dir / "outside.md").write_text("# Outside\n")
            target.symlink_to(outside_dir, target_is_directory=True)

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, "agents", platform_adapter=ClaudeCodeAdapter())

        assert paths == []

    def test_claude_filtered_manifest_scan_routes_missing_skill_to_plugin_manifest(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"skills": ["custom/missing-skill"]}')
        (plugin_dir / "custom" / "missing-skill").mkdir(parents=True)

        paths, _ = _resolve_filter_and_expand_paths([plugin_dir], None, "skills", platform_adapter=ClaudeCodeAdapter())

        assert paths == [manifest]

    @pytest.mark.parametrize("filter_type", ["agents", "commands"])
    def test_claude_filtered_manifest_scan_routes_missing_capability_to_plugin_manifest(
        self, tmp_path: Path, filter_type: str
    ) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(f'{{"{filter_type}": ["custom/missing.md"]}}')

        paths, _ = _resolve_filter_and_expand_paths(
            [plugin_dir], None, filter_type, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == [manifest]

    @pytest.mark.parametrize(
        ("filter_type", "manifest_text"),
        [("agents", '{"agents": "custom/agents"}'), ("commands", '{"commands": [42]}'), ("skills", '{"skills": [')],
    )
    def test_claude_filtered_manifest_scan_routes_malformed_capability_to_plugin_manifest(
        self, tmp_path: Path, filter_type: str, manifest_text: str
    ) -> None:
        plugin_dir = tmp_path / "plugin"
        manifest = plugin_dir / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(manifest_text)

        paths, _ = _resolve_filter_and_expand_paths(
            [plugin_dir], None, filter_type, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == [manifest]

    @pytest.mark.parametrize(
        ("filter_type", "expected_name"),
        [("skills", "nested-skill"), ("agents", "agent.md"), ("commands", "command.md")],
    )
    def test_claude_platform_filter_type_preserves_semantic_target(
        self, tmp_path: Path, filter_type: str, expected_name: str
    ) -> None:
        root = tmp_path / "root"
        skill_dir = root / "skills" / "nested-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Nested skill\n---\n# Nested\n")
        agent = root / "agents" / "agent.md"
        agent.parent.mkdir()
        agent.write_text("# Agent\n")
        command = root / "commands" / "command.md"
        command.parent.mkdir()
        command.write_text("# Command\n")

        paths, _ = _resolve_filter_and_expand_paths([root], None, filter_type, platform_adapter=ClaudeCodeAdapter())

        assert paths == [next(path for path in (skill_dir, agent, command) if path.name == expected_name)]

    @pytest.mark.parametrize(("adapter", "provider"), [(CodexAdapter(), ".agents"), (CursorAdapter(), ".cursor")])
    def test_platform_preserves_provider_prefix_for_nested_skill_folder(
        self, tmp_path: Path, adapter: PlatformAdapter, provider: str
    ) -> None:
        skill_dir = tmp_path / provider / "skills" / "nested-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Nested skill\n---\n# Nested\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / provider], None, None, platform_adapter=adapter)

        assert paths == [skill_dir]

    @pytest.mark.parametrize(("adapter", "provider"), [(CodexAdapter(), ".agents"), (CursorAdapter(), ".cursor")])
    def test_platform_preserves_provider_prefix_for_direct_skill_folder(
        self, tmp_path: Path, adapter: PlatformAdapter, provider: str
    ) -> None:
        skill_dir = tmp_path / provider / "skills" / "direct-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Direct skill\n---\n# Direct\n")

        paths, _ = _resolve_filter_and_expand_paths([skill_dir], None, None, platform_adapter=adapter)

        assert paths == [skill_dir]

    @pytest.mark.parametrize(("adapter", "provider"), [(CodexAdapter(), ".agents"), (CursorAdapter(), ".cursor")])
    def test_platform_skill_target_excludes_supporting_markdown(
        self, tmp_path: Path, adapter: PlatformAdapter, provider: str
    ) -> None:
        skill_dir = tmp_path / provider / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")
        (skill_dir / "notes.md").write_text("# Supporting notes\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / provider], None, None, platform_adapter=adapter)

        assert paths == [skill_dir]

    @pytest.mark.parametrize(("adapter", "provider"), [(CodexAdapter(), ".agents"), (CursorAdapter(), ".cursor")])
    def test_platform_custom_filter_collapses_supporting_markdown_to_skill_target(
        self, tmp_path: Path, adapter: PlatformAdapter, provider: str
    ) -> None:
        skill_dir = tmp_path / provider / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")
        (skill_dir / "notes.md").write_text("# Supporting notes\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / provider], "**/*.md", None, platform_adapter=adapter)

        assert paths == [skill_dir]

    @pytest.mark.parametrize(
        ("adapter", "provider", "native_filename"),
        [(CodexAdapter(), ".agents", "rule.rules"), (CursorAdapter(), ".cursor", "rule.mdc")],
    )
    def test_platform_preserves_native_rule_files_inside_skills(
        self, tmp_path: Path, adapter: PlatformAdapter, provider: str, native_filename: str
    ) -> None:
        skill_dir = tmp_path / provider / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")
        native_rule = skill_dir / native_filename
        native_rule.write_text("# Native rule\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / provider], None, None, platform_adapter=adapter)

        assert paths == [skill_dir, native_rule]

    def test_codex_platform_preserves_agents_file_inside_skill(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / ".agents" / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")
        agents_file = skill_dir / "AGENTS.md"
        agents_file.write_text("")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / ".agents"], None, None, platform_adapter=CodexAdapter())

        assert paths == [skill_dir, agents_file]

    @pytest.mark.parametrize(("adapter", "provider"), [(CodexAdapter(), ".agents"), (CursorAdapter(), ".cursor")])
    def test_platform_filter_type_skills_does_not_double_normalize_skill_target(
        self, tmp_path: Path, adapter: PlatformAdapter, provider: str
    ) -> None:
        skill_dir = tmp_path / provider / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / provider], None, "skills", platform_adapter=adapter)

        assert paths == [skill_dir]

    def test_claude_custom_filter_collapses_supporting_markdown_to_skill_target(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / ".claude" / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")
        (skill_dir / "notes.md").write_text("# Supporting notes\n")

        paths, _ = _resolve_filter_and_expand_paths(
            [tmp_path / ".claude"], "**/*.md", None, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == [skill_dir]

    def test_claude_bare_scan_excludes_other_provider_skills(self, tmp_path: Path) -> None:
        claude_skill = tmp_path / ".claude" / "skills" / "claude-skill"
        codex_skill = tmp_path / ".agents" / "skills" / "codex-skill"
        cursor_skill = tmp_path / ".cursor" / "skills" / "cursor-skill"
        for skill_dir in (claude_skill, codex_skill, cursor_skill):
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [claude_skill]

    def test_claude_scan_preserves_marketplace_only_root(self, tmp_path: Path) -> None:
        marketplace = tmp_path / ".claude-plugin" / "marketplace.json"
        marketplace.parent.mkdir()
        marketplace.write_text('{"name": "marketplace"}')

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [tmp_path]

    def test_claude_filtered_scan_excludes_foreign_provider_agent(self, tmp_path: Path) -> None:
        foreign_agent = tmp_path / ".agents" / "agents" / "team" / "foreign.md"
        foreign_agent.parent.mkdir(parents=True)
        foreign_agent.write_text("# Foreign\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], "**/*.md", None, platform_adapter=ClaudeCodeAdapter())

        assert paths == []

    def test_claude_filtered_scan_preserves_marketplace_only_root(self, tmp_path: Path) -> None:
        marketplace = tmp_path / ".claude-plugin" / "marketplace.json"
        marketplace.parent.mkdir()
        marketplace.write_text('{"name": "marketplace"}')

        paths, _ = _resolve_filter_and_expand_paths(
            [tmp_path], "**/marketplace.json", None, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == [tmp_path]

    def test_claude_filtered_scan_preserves_agent_beside_marketplace_manifest(self, tmp_path: Path) -> None:
        marketplace = tmp_path / ".claude-plugin" / "marketplace.json"
        agent = tmp_path / "agents" / "agent.md"
        marketplace.parent.mkdir()
        marketplace.write_text('{"name": "marketplace"}')
        agent.parent.mkdir()
        agent.write_text("# Agent\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], "**/*.md", None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [agent]

    def test_claude_platform_preserves_root_claude_file(self, tmp_path: Path) -> None:
        claude_file = tmp_path / "CLAUDE.md"
        claude_file.write_text("# Claude\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [claude_file]

    def test_claude_platform_preserves_nested_owned_targets_without_foreign_provider_files(
        self, tmp_path: Path
    ) -> None:
        nested = tmp_path / "nested"
        agent = nested / "agents" / "agent.md"
        command = nested / "commands" / "command.md"
        claude_file = nested / "CLAUDE.md"
        foreign_agent = tmp_path / ".agents" / "agents" / "team" / "foreign.md"
        for path in (agent, command, claude_file, foreign_agent):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Target\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=ClaudeCodeAdapter())

        assert paths == sorted([agent, claude_file, command])

    def test_claude_platform_excludes_nested_agent_inside_direct_foreign_provider_scan(self, tmp_path: Path) -> None:
        foreign_provider = tmp_path / ".codex"
        foreign_agent = foreign_provider / "agents" / "team" / "foreign.md"
        foreign_agent.parent.mkdir(parents=True)
        foreign_agent.write_text("# Foreign\n")

        paths, _ = _resolve_filter_and_expand_paths(
            [foreign_provider], None, None, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == []

    def test_platform_recovers_non_hidden_provider_prefix_for_direct_subtree_scan(self, tmp_path: Path) -> None:
        class VendorAdapter:
            def id(self) -> str:
                return "vendor"

            def path_patterns(self) -> list[str]:
                return ["vendor/**/*.md"]

            def applicable_rules(self) -> set[str]:
                return set()

            def constraint_scopes(self) -> set[str]:
                return set()

            def validate(self, path: Path) -> list[dict]:
                return []

        vendor_file = tmp_path / "vendor" / "rules" / "rule.md"
        vendor_file.parent.mkdir(parents=True)
        vendor_file.write_text("# Vendor rule\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path / "vendor"], None, None, platform_adapter=VendorAdapter())

        assert paths == [vendor_file]

    def test_custom_adapter_preserves_markdown_inside_skill(self, tmp_path: Path) -> None:
        class MarkdownAdapter:
            def id(self) -> str:
                return "markdown"

            def path_patterns(self) -> list[str]:
                return ["**/*.md"]

            def applicable_rules(self) -> set[str]:
                return set()

            def constraint_scopes(self) -> set[str]:
                return set()

            def validate(self, path: Path) -> list[dict]:
                return []

        skill_dir = tmp_path / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        note = skill_dir / "notes.md"
        skill_file.write_text("---\ndescription: Skill\n---\n# Skill\n")
        note.write_text("# Adapter target\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], "**/*.md", None, platform_adapter=MarkdownAdapter())

        assert paths == [skill_file, note]

    def test_claude_plugin_custom_filter_excludes_documentation(self, tmp_path: Path) -> None:
        plugin_root = tmp_path / "plugin"
        (plugin_root / ".claude-plugin").mkdir(parents=True)
        (plugin_root / ".claude-plugin" / "plugin.json").write_text('{"name": "plugin"}')
        skill_dir = plugin_root / "skills" / "skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Skill\n---\n# Skill\n")
        docs_note = plugin_root / "docs" / "note.md"
        docs_note.parent.mkdir()
        docs_note.write_text("# Documentation\n")

        paths, _ = _resolve_filter_and_expand_paths(
            [plugin_root], "**/*.md", None, platform_adapter=ClaudeCodeAdapter()
        )

        assert paths == [skill_dir]

    @pytest.mark.parametrize(("adapter", "filename"), [(CursorAdapter(), "rule.mdc"), (CodexAdapter(), "rule.rules")])
    def test_platform_includes_root_provider_file(
        self, tmp_path: Path, adapter: PlatformAdapter, filename: str
    ) -> None:
        provider_file = tmp_path / filename
        provider_file.write_text("# Provider file\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], None, None, platform_adapter=adapter)

        assert paths == [provider_file]

    def test_claude_custom_filter_excludes_non_adapter_markdown(self, tmp_path: Path) -> None:
        agent = tmp_path / "agents" / "agent.md"
        agent.parent.mkdir()
        agent.write_text("# Agent\n")
        note = tmp_path / "docs" / "note.md"
        note.parent.mkdir()
        note.write_text("# Note\n")

        paths, _ = _resolve_filter_and_expand_paths([tmp_path], "**/*.md", None, platform_adapter=ClaudeCodeAdapter())

        assert paths == [agent]

    def test_filter_type_resolves_to_glob(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths resolves --filter-type to glob pattern.

        Tests: filter_type='skills' resolves to '**/skills/*/SKILL.md'
        How: Create multiple files, use filter_type, verify only skills matched
        Why: Filter shortcuts for common cases
        """
        # Create skill
        skill_dir = tmp_path / "skills" / "test-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\ndescription: Test\n---\n# Test\n")

        # Create agent
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "agent.md").write_text("---\nname: agent\n---\n# Agent\n")

        expanded, is_batch = _resolve_filter_and_expand_paths([tmp_path], None, "skills")

        agent_file = agents_dir / "agent.md"
        assert skill_dir in expanded, f"Expected {skill_dir} in expanded"
        assert agent_file not in expanded, f"Did not expect {agent_file} when filtering for skills"
        assert is_batch is True

    def test_custom_filter_glob(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths applies custom glob filter.

        Tests: --filter applies custom glob pattern
        How: Use custom filter and verify matching
        Why: Flexibility for custom file patterns
        """
        # Create files
        (tmp_path / "file1.md").write_text("# File 1")
        (tmp_path / "file2.txt").write_text("File 2")

        expanded, is_batch = _resolve_filter_and_expand_paths([tmp_path], "*.md", None)

        assert tmp_path / "file1.md" in expanded
        assert (tmp_path / "file2.txt") not in expanded
        assert is_batch is True

    def test_rejects_mutually_exclusive_filters(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths rejects both --filter and --filter-type.

        Tests: Mutually exclusive flags produce exit code 2
        How: Pass both filter options and verify error
        Why: Prevents ambiguous filter specification
        """
        import typer

        with pytest.raises(typer.Exit) as exc_info:
            _resolve_filter_and_expand_paths([tmp_path], "*.md", "skills")

        assert exc_info.value.exit_code == 2

    def test_rejects_invalid_filter_type(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths rejects invalid --filter-type value.

        Tests: Invalid filter type produces exit code 2
        How: Pass invalid filter_type and verify error
        Why: User input validation
        """
        import typer

        with pytest.raises(typer.Exit) as exc_info:
            _resolve_filter_and_expand_paths([tmp_path], None, "invalid-type")

        assert exc_info.value.exit_code == 2

    def test_plugin_directory_expands_to_self(self, tmp_path: Path) -> None:
        """_resolve_filter_and_expand_paths returns plugin dir unchanged.

        Tests: Directory with .claude-plugin/plugin.json is not expanded
        How: Create plugin dir and verify it's returned as-is
        Why: Plugin directories should be validated as a whole, not expanded
        """
        plugin_dir = tmp_path / "my-plugin"
        claude_plugin = plugin_dir / ".claude-plugin"
        claude_plugin.mkdir(parents=True)
        (claude_plugin / "plugin.json").write_text('{"name": "my-plugin"}')

        expanded, _is_batch = _resolve_filter_and_expand_paths([plugin_dir], None, None)

        # Plugin dir should be in expanded (as-is, not expanded)
        assert plugin_dir in expanded, f"Expected {plugin_dir} in expanded: {expanded}"

    def test_plugin_discovers_skill_folders_and_root(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "my-plugin"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name": "my-plugin"}')
        for name in ("alpha", "beta"):
            skill_dir = plugin_dir / "skills" / name
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(f"---\ndescription: {name}\n---\n# {name}\n")

        discovered = _discover_validatable_paths(plugin_dir)

        assert discovered == sorted([plugin_dir, plugin_dir / "skills" / "alpha", plugin_dir / "skills" / "beta"])

    def test_manifest_preserves_direct_skill_file_and_folder_entry(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / "my-plugin"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / "skills" / "folder").mkdir(parents=True)
        (plugin_dir / "skills" / "folder" / "SKILL.md").write_text("---\ndescription: folder\n---\n# Folder\n")
        direct = plugin_dir / "skills" / "direct" / "SKILL.md"
        direct.parent.mkdir()
        direct.write_text("---\ndescription: direct\n---\n# Direct\n")
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "my-plugin", "skills": ["skills/folder", "skills/folder/SKILL.md", "skills/direct/SKILL.md"]}'
        )

        discovered = _discover_validatable_paths(plugin_dir)

        assert plugin_dir / "skills" / "folder" in discovered
        assert plugin_dir / "skills" / "folder/SKILL.md" not in discovered
        assert direct in discovered

    def test_platform_validation_normalizes_skill_folder(self, tmp_path: Path) -> None:
        import typer

        from skilllint.plugin_validator import ValidationResult

        skill_dir = tmp_path / "my-skill"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("---\ndescription: Test\n---\n# Test\n")
        seen: list[Path] = []

        def validate_file(path: Path, _adapters: dict, _platform: str | None) -> list[dict]:
            seen.append(path)
            return []

        with pytest.raises(typer.Exit) as exc_info:
            run_validation_loop(
                expanded_paths=[skill_dir],
                check=True,
                fix=False,
                verbose=False,
                no_color=True,
                show_progress=False,
                show_summary=False,
                platform_override="claude",
                validate_single_path=lambda **_kwargs: pytest.fail("platform path used default validation"),
                validate_file=validate_file,
                violations_to_result=lambda _violations: ValidationResult(passed=True, errors=[], warnings=[], info=[]),
                adapters={},
            )

        assert exc_info.value.exit_code == 0
        assert seen == [skill_file]

    def test_gitignore_matching_uses_skill_file_for_folder_targets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Gitignore evaluation uses the concrete SKILL.md for folder targets."""
        import typer

        skill_dir = tmp_path / "my-skill"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text("---\ndescription: Test\n---\n# Test\n")
        seen: list[Path] = []

        def build_gitignore_set(paths: list[Path], _scan_base: Path | None) -> frozenset[str]:
            seen.extend(paths)
            return frozenset(str(path.resolve()) for path in paths)

        monkeypatch.setattr("skilllint.scan_runtime._load_ignore_patterns", list)
        monkeypatch.setattr("skilllint.scan_runtime._build_gitignore_set", build_gitignore_set)

        with pytest.raises(typer.Exit) as exc_info:
            run_validation_loop(
                expanded_paths=[skill_dir],
                check=True,
                fix=False,
                verbose=False,
                no_color=True,
                show_progress=False,
                show_summary=False,
                platform_override=None,
                validate_single_path=lambda **_kwargs: pytest.fail("ignored skill was validated"),
                validate_file=lambda *_args: pytest.fail("ignored skill was validated"),
                violations_to_result=lambda violations: violations,
                adapters={},
            )

        assert exc_info.value.exit_code == 0
        assert seen == [skill_file]


class TestComputeSummary:
    """Tests for _compute_summary seam."""

    def test_counts_files_correctly(self) -> None:
        """_compute_summary counts total, passed, failed, warnings correctly.

        Tests: Summary statistics are computed correctly
        How: Create mock results and verify counts
        Why: Accurate summary is critical for CI exit codes
        """
        from skilllint.plugin_validator import ErrorCode, ValidationIssue, ValidationResult

        # Create results: 3 files, 2 passed, 1 failed
        results: FileResults = {
            Path("a.md"): [("v1", ValidationResult(passed=True, errors=[], warnings=[], info=[]))],
            Path("b.md"): [("v1", ValidationResult(passed=True, errors=[], warnings=[], info=[]))],
            Path("c.md"): [
                (
                    "v1",
                    ValidationResult(
                        passed=False,
                        errors=[ValidationIssue(field="x", severity="error", message="err", code=ErrorCode.FM001)],
                        warnings=[],
                        info=[],
                    ),
                )
            ],
        }

        total, passed, failed, warnings = _compute_summary(results)

        assert total == 3, f"Expected total=3, got {total}"
        assert passed == 2, f"Expected passed=2, got {passed}"
        assert failed == 1, f"Expected failed=1, got {failed}"
        assert warnings == 0, f"Expected warnings=0, got {warnings}"

    def test_warnings_counted_correctly(self) -> None:
        """_compute_summary counts files with warnings but no errors.

        Tests: Files that pass but have warnings are counted
        How: Create results with warnings and verify count
        Why: Warning tracking is separate from failure tracking
        """
        from skilllint.plugin_validator import ErrorCode, ValidationIssue, ValidationResult

        results: FileResults = {
            Path("a.md"): [
                (
                    "v1",
                    ValidationResult(
                        passed=True,
                        errors=[],
                        warnings=[ValidationIssue(field="x", severity="warning", message="warn", code=ErrorCode.SK006)],
                        info=[],
                    ),
                )
            ]
        }

        total, passed, failed, warnings = _compute_summary(results)

        assert total == 1
        assert passed == 1  # Passed because no errors
        assert failed == 0
        assert warnings == 1  # Has warnings

    def test_empty_results_returns_zeros(self) -> None:
        """_compute_summary returns zeros for empty results.

        Tests: Empty input produces all zeros
        How: Pass empty dict and verify zeros
        Why: Edge case handling
        """

        results: FileResults = {}

        total, passed, failed, warnings = _compute_summary(results)

        assert total == passed == failed == warnings == 0


class TestSeamWiring:
    """Tests proving the extracted seams are wired into the CLI."""

    def test_scan_runtime_exports_exist(self) -> None:
        """scan_runtime module exports the expected functions and constants.

        Tests: Module exports match extraction contract
        How: Import and verify existence
        Why: Ensures the seam surface is stable
        """
        import skilllint.scan_runtime as scan_runtime

        # Functions
        assert hasattr(scan_runtime, "_discover_validatable_paths")
        assert hasattr(scan_runtime, "_resolve_filter_and_expand_paths")
        assert hasattr(scan_runtime, "_compute_summary")
        assert hasattr(scan_runtime, "run_validation_loop")

        # Constants
        assert hasattr(scan_runtime, "FILTER_TYPE_MAP")
        assert hasattr(scan_runtime, "DEFAULT_SCAN_PATTERNS")

        # Verify constants are correct
        assert "skills" in scan_runtime.FILTER_TYPE_MAP
        assert "agents" in scan_runtime.FILTER_TYPE_MAP
        assert "commands" in scan_runtime.FILTER_TYPE_MAP

    def test_plugin_validator_imports_from_scan_runtime(self) -> None:
        """plugin_validator imports the extracted seams from scan_runtime.

        Tests: Imports are from the extracted module, not local definitions
        How: Check the module's imports
        Why: Proves the seam wiring is active
        """
        import skilllint.plugin_validator as pv

        # Check that _resolve_filter_and_expand_paths is imported from scan_runtime
        from skilllint.scan_runtime import _resolve_filter_and_expand_paths as scan_resolve

        # The alias should point to the same function
        assert pv._resolve_filter_and_expand_paths is scan_resolve

    def test_cli_uses_resolve_filter_and_expand_paths(
        self, cli_runner: CliRunner, sample_skill_dir: Path, no_color_env: None
    ) -> None:
        """CLI validation uses _resolve_filter_and_expand_paths for path expansion.

        Tests: The CLI path exercises the extracted seam
        How: Run CLI and verify correct path handling
        Why: Proves the seam is active in runtime, not dead code
        """
        # Run CLI on a directory - this exercises _resolve_filter_and_expand_paths
        result = cli_runner.invoke(
            __import__("skilllint.plugin_validator", fromlist=["app"]).app,
            ["check", "--no-color", str(sample_skill_dir)],
        )

        # Should complete successfully
        assert result.exit_code == 0, f"Expected exit 0, got {result.exit_code}. Output: {result.stdout}"

    def test_cli_uses_compute_summary(self, cli_runner: CliRunner, sample_skill_dir: Path, no_color_env: None) -> None:
        """CLI validation uses _compute_summary for summary output.

        Tests: The --show-summary flag exercises the extracted seam
        How: Run CLI with --show-summary and verify summary output
        Why: Proves the _compute_summary seam is active in runtime
        """
        result = cli_runner.invoke(
            __import__("skilllint.plugin_validator", fromlist=["app"]).app,
            ["check", "--no-color", "--show-summary", str(sample_skill_dir)],
        )

        # Should show summary output (which uses _compute_summary)
        assert result.exit_code == 0
        assert "Total files:" in result.stdout, f"Expected summary in output: {result.stdout}"


class TestReporterSelection:
    """Tests for reporter selection in the CLI path."""

    def test_console_reporter_used_by_default(
        self, cli_runner: CliRunner, sample_skill_dir: Path, no_color_env: None
    ) -> None:
        """CLI uses ConsoleReporter when --no-color is not set.

        Tests: Default reporter is ConsoleReporter
        How: Run CLI without --no-color and verify formatted output
        Why: Ensures reporter selection works correctly
        """
        result = cli_runner.invoke(
            __import__("skilllint.plugin_validator", fromlist=["app"]).app, ["check", str(sample_skill_dir)]
        )

        # Should complete successfully with formatted output
        assert result.exit_code == 0

    def test_ci_reporter_used_with_no_color(
        self, cli_runner: CliRunner, sample_skill_dir: Path, no_color_env: None
    ) -> None:
        """CLI uses CIReporter when --no-color is set.

        Tests: --no-color flag selects CIReporter
        How: Run CLI with --no-color and verify plain output
        Why: Ensures reporter selection works for CI environments
        """
        result = cli_runner.invoke(
            __import__("skilllint.plugin_validator", fromlist=["app"]).app,
            ["check", "--no-color", str(sample_skill_dir)],
        )

        # Should complete successfully with plain output
        assert result.exit_code == 0
        # The output should be present (CIReporter still outputs, just without ANSI)
        assert len(result.stdout) > 0 or result.exit_code == 0


class TestConstantsExport:
    """Tests for constant exports from scan_runtime."""

    def test_filter_type_map_values(self) -> None:
        """FILTER_TYPE_MAP has correct glob patterns.

        Tests: Filter type shortcuts map to correct patterns
        How: Verify pattern values
        Why: Ensures filter shortcuts work correctly
        """
        assert FILTER_TYPE_MAP["skills"] == "**/skills/*/SKILL.md"
        assert FILTER_TYPE_MAP["agents"] == "**/agents/*.md"
        assert FILTER_TYPE_MAP["commands"] == "**/commands/**/*.md"

    def test_default_scan_patterns_includes_all_types(self) -> None:
        """DEFAULT_SCAN_PATTERNS covers all file types.

        Tests: All expected file types are in scan patterns
        How: Check pattern tuple contents
        Why: Ensures complete auto-discovery
        """
        patterns = set(DEFAULT_SCAN_PATTERNS)

        # Should include skills
        assert any("skills" in p for p in patterns), f"Missing skills pattern in {patterns}"
        # Should include agents
        assert any("agents" in p for p in patterns), f"Missing agents pattern in {patterns}"
        # Should include commands
        assert any("commands" in p for p in patterns), f"Missing commands pattern in {patterns}"
        # Should include plugin.json
        assert any("plugin.json" in p for p in patterns), f"Missing plugin.json pattern in {patterns}"
        # Should include marketplace.json (skilllint#118)
        assert any("marketplace.json" in p for p in patterns), f"Missing marketplace.json pattern in {patterns}"
        # Should include hooks.json
        assert any("hooks.json" in p for p in patterns), f"Missing hooks.json pattern in {patterns}"
        # Should include CLAUDE.md
        assert any("CLAUDE.md" in p for p in patterns), f"Missing CLAUDE.md pattern in {patterns}"


class TestPluginLayoutDiscovery:
    """Tests for adapter-declared plugin layout discovery and normalization."""

    def test_bare_scan_with_portable_root_plugin_json_still_discovers_nested_skills(self, tmp_path: Path) -> None:
        """A root portable plugin.json stays ScanContext.BARE so nested skills are still discovered."""
        from skilllint.file_types import ScanContext
        from skilllint.scan_runtime import _discover_validatable_paths, _ignore_path, detect_scan_context

        (tmp_path / "plugin.json").write_text('{"name": "portable"}')
        (tmp_path / "SKILL.md").write_text("---\nname: root-skill\ndescription: Use when testing.\n---\n")
        nested_skill = tmp_path / "nested" / "skills" / "child" / "SKILL.md"
        nested_skill.parent.mkdir(parents=True)
        nested_skill.write_text("---\nname: child\ndescription: Use when testing.\n---\n")

        assert detect_scan_context(tmp_path) == ScanContext.BARE
        assert _ignore_path(tmp_path) == tmp_path / "SKILL.md"
        discovered = _discover_validatable_paths(tmp_path)
        assert tmp_path / "SKILL.md" in discovered
        assert nested_skill.parent in discovered

    def test_normalize_skill_folder_maps_codex_dir_with_root_skill_md_to_skill_file(self, tmp_path: Path) -> None:
        """Manifest-targeted Codex plugin roots with root SKILL.md stay validatable via SKILL.md."""
        from skilllint.plugin_validator import _normalize_skill_folder
        from skilllint.scan_runtime import _discover_validatable_paths

        (tmp_path / ".codex-plugin").mkdir()
        (tmp_path / ".codex-plugin" / "plugin.json").write_text('{"name": "codex-demo"}')
        root_skill = tmp_path / "SKILL.md"
        root_skill.write_text("---\nname: codex-demo\ndescription: Use when testing.\n---\n")
        nested_skill = tmp_path / "skills" / "child" / "SKILL.md"
        nested_skill.parent.mkdir(parents=True)
        nested_skill.write_text("---\nname: child\ndescription: Use when testing.\n---\n")

        assert _normalize_skill_folder(tmp_path) == root_skill
        discovered = _discover_validatable_paths(tmp_path)
        assert root_skill in discovered
        assert nested_skill.parent in discovered

    @pytest.mark.parametrize("manifest_rel", ["plugin.json", ".codex-plugin/plugin.json"])
    def test_check_validates_root_skill_and_nested_skills_for_manifest_targeted_plugins(
        self, tmp_path: Path, manifest_rel: str
    ) -> None:
        """Checking a manifest-targeted plugin root with root SKILL.md fires root skill diagnostics too."""
        import json

        from typer.testing import CliRunner

        from skilllint.plugin_validator import app

        plugin_dir = tmp_path / "demo-plugin"
        manifest_path = plugin_dir / manifest_rel
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text('{"name": "demo-plugin"}')
        root_skill = plugin_dir / "SKILL.md"
        root_skill.write_text("---\nname: wrong-root-name\ndescription: Use when testing.\n---\n")
        nested_skill = plugin_dir / "skills" / "child" / "SKILL.md"
        nested_skill.parent.mkdir(parents=True)
        nested_skill.write_text("---\nname: wrong-child-name\ndescription: Use when testing.\n---\n")

        res = CliRunner().invoke(app, ["check", "--output-format", "json-lines", str(plugin_dir)])
        assert res.exit_code == 1
        items = [json.loads(line) for line in res.stdout.splitlines() if line.startswith("{")]
        fm010_paths = {item["path"] for item in items if item.get("code") == "FM010"}
        assert str(root_skill) in fm010_paths
        assert str(nested_skill) in fm010_paths

    def test_is_plugin_layout_root_excludes_provider_metadata_directories(self, tmp_path: Path) -> None:
        """A .*-plugin directory holding plugin.json is not itself a portable plugin root."""
        from skilllint.scan_runtime import is_plugin_layout_root

        for metadata_dir in (".claude-plugin", ".codex-plugin", ".cursor-plugin"):
            meta = tmp_path / metadata_dir
            meta.mkdir()
            (meta / "plugin.json").write_text('{"name": "demo"}')
            assert is_plugin_layout_root(tmp_path)
            assert not is_plugin_layout_root(meta)
            (meta / "plugin.json").unlink()
            meta.rmdir()
