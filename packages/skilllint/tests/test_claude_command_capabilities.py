"""Plugin command-directory capabilities retain their native loading context."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_manifest import load_plugin_json
from skilllint.plugin_validator import PluginStructureValidator, app

if TYPE_CHECKING:
    from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def no_external_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the public CLI checks deterministic and independent of a live harness."""
    monkeypatch.setattr(PluginStructureValidator, "_get_claude_path", lambda _self: None)
    load_plugin_json.cache_clear()


def _write(root: Path, relative: str, content: str) -> Path:
    source = root / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(content)
    return source


def _plugin(root: Path, commands: object = None, *, skills: object = None) -> Path:
    data: dict[str, object] = {"name": "demo"}
    if commands is not None:
        data["commands"] = commands
    if skills is not None:
        data["skills"] = skills
    return _write(root, ".claude-plugin/plugin.json", json.dumps(data))


def _check(cli_runner: CliRunner, target: Path, platform: str | None, *options: str) -> list[dict]:
    args = ["check", str(target), "--output-format", "json-lines", *options]
    if platform is not None:
        args.extend(["--platform", platform])
    result = cli_runner.invoke(app, args)
    assert result.exit_code in {0, 1}, result.output
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("registration", ["scalar", "list", "default"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "filter", "collection"])
def test_command_collection_loads_capabilities_and_prunes_support(
    tmp_path: Path, cli_runner: CliRunner, registration: str, platform: str | None, target_kind: str
) -> None:
    """Recursive plugin collections choose SKILL.md and stop below each capability folder."""
    directory = "commands" if registration == "default" else "custom"
    declaration = None if registration == "default" else f"./{directory}"
    _plugin(tmp_path, [declaration] if registration == "list" else declaration)
    body = "---\ndescription: Review changes.\n---\n!`echo bad\x01value`\n"
    capabilities = {
        _write(tmp_path, f"{directory}/review/SKILL.md", body),
        _write(tmp_path, f"{directory}/group/deeper/SKILL.md", body),
        _write(tmp_path, f"{directory}/nested/flat.md", body),
    }
    for folder in ("review", "group/deeper"):
        _write(tmp_path, f"{directory}/{folder}/guide.md", body)
        _write(tmp_path, f"{directory}/{folder}/commands/helper.md", body)
    target = tmp_path / directory if target_kind == "collection" else tmp_path
    options = ("--filter-type", "commands") if target_kind == "filter" else ()

    findings = _check(cli_runner, target, platform, *options)

    commands = [item for item in findings if item["code"] == "CB001"]
    assert len(commands) == len(capabilities), findings
    assert {item["source_location"]["path"] for item in commands} == {str(path) for path in capabilities}
    assert all(item["platform"] == "claude-code" and item["severity"] == "error" for item in commands)


@pytest.mark.parametrize("declaration", ["./custom", ["./custom"]])
@pytest.mark.parametrize("filtered", [False, True])
def test_collection_with_own_skill_stops_at_its_root(
    tmp_path: Path, cli_runner: CliRunner, declaration: object, filtered: bool
) -> None:
    """A root capability takes priority over sibling Markdown and deeper capabilities."""
    _plugin(tmp_path, declaration)
    body = "!`echo bad\x01value`\n"
    source = _write(tmp_path, "custom/SKILL.md", body)
    _write(tmp_path, "custom/guide.md", body)
    _write(tmp_path, "custom/nested/SKILL.md", body)
    options = ("--filter-type", "commands") if filtered else ()

    findings = _check(cli_runner, tmp_path, "claude-code", *options)

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_directory_capability_uses_raw_initial_identity(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target_kind: str
) -> None:
    """A valid alias cannot rescue a refused command-directory name by skill sanitation."""
    _plugin(tmp_path, "./custom")
    source = _write(tmp_path, "custom/bad<folder/SKILL.md", "---\nname: accepted\n---\nReview changes.\n")

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, platform)

    names = [item for item in findings if item["code"] == "CC002"]
    assert [(item["field"], item["severity"], item["platform"]) for item in names] == [
        ("(file)", "error", "claude-code")
    ], findings
    assert names[0]["source_location"]["path"] == str(source)


@pytest.mark.parametrize("directory", ["commands", "custom"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_capability_alias_checks_its_command_namespace(
    tmp_path: Path, cli_runner: CliRunner, directory: str, platform: str | None, target_kind: str
) -> None:
    """A valid raw alias can exceed the bound after its actual group namespace is added."""
    _plugin(tmp_path, "./custom" if directory == "custom" else None)
    # demo:group: is11 units, so246 ASCII alias characters compose to257.
    source = _write(tmp_path, f"{directory}/group/review/SKILL.md", f"---\nname: {'x' * 246}\n---\nReview.\n")

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, platform)

    names = [item for item in findings if item["code"] == "CC002"]
    assert [(item["field"], item["severity"]) for item in names] == [("name", "warning")], findings
    assert names[0]["platform"] == "claude-code"
    assert names[0]["source_location"]["path"] == str(source)
    assert names[0]["source_location"]["start"]["line"] == 2


@pytest.mark.parametrize("paths", ["42", '"[unclosed"'])
@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_hybrid_profile_keeps_shared_checks_without_claiming_paths_activation(
    tmp_path: Path, cli_runner: CliRunner, paths: str, target_kind: str
) -> None:
    """Hybrid loading proves shared metadata and shell checks; paths activation stays unspecified."""
    _plugin(tmp_path, "./custom")
    source = _write(
        tmp_path,
        "custom/review/SKILL.md",
        f"---\nname: review\neffort: impossible\npaths: {paths}\n---\n!`echo bad\x01value`\n",
    )

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    native = [item for item in findings if item["code"].startswith(("CC", "CB"))]
    assert sorted((item["code"], item["field"]) for item in native) == [
        ("CB001", "shell-command"),
        ("CC001", "effort"),
    ], findings
    assert all(item["platform"] == "claude-code" and item["source_location"]["path"] == str(source) for item in native)


@pytest.mark.parametrize("target_kind", ["root", "source", "commands-filter", "skills-filter"])
def test_explicit_skill_role_keeps_its_native_metadata_profile(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str
) -> None:
    """A separate skills registration retains ordinary skill metadata on a shared source."""
    _plugin(tmp_path, "./custom", skills="./custom/review")
    source = _write(tmp_path, "custom/review/SKILL.md", "---\nname: review\npaths: 42\n---\nReview.\n")
    target = source if target_kind == "source" else tmp_path
    options = ("--filter-type", target_kind.removesuffix("-filter")) if target_kind.endswith("-filter") else ()

    findings = _check(cli_runner, target, "claude-code", *options)

    paths = [item for item in findings if item["field"] == "paths"]
    assert [(item["code"], item["severity"], item["platform"]) for item in paths] == [
        ("CC001", "warning", "claude-code")
    ], findings
    assert paths[0]["source_location"]["path"] == str(source)


@pytest.mark.parametrize("source_kind", ["file", "directory"])
@pytest.mark.parametrize("filtered", [False, True])
def test_command_maps_keep_file_only_source_boundaries(
    tmp_path: Path, cli_runner: CliRunner, source_kind: str, filtered: bool
) -> None:
    """A source map selects its one Markdown file and cannot become a directory collection."""
    source = _write(tmp_path, "custom/review/SKILL.md", "!`echo bad\x01value`\n")
    _write(tmp_path, "custom/review/guide.md", "!`echo bad\x01value`\n")
    relative = "./custom/review/SKILL.md" if source_kind == "file" else "./custom/review"
    _plugin(tmp_path, {"review": {"source": relative}})
    options = ("--filter-type", "commands") if filtered else ()

    findings = _check(cli_runner, tmp_path, "claude-code", *options)

    commands = [item for item in findings if item["code"] == "CB001"]
    if source_kind == "file":
        assert [item["source_location"]["path"] for item in commands] == [str(source)], findings
    else:
        assert commands == [], findings
        assert any(item["code"] == "PL002" and item["field"] == "commands.review.source" for item in findings)


@pytest.mark.parametrize("commands", [[], {}])
def test_empty_command_declaration_replaces_conventional_capabilities(
    tmp_path: Path, cli_runner: CliRunner, commands: object
) -> None:
    """New directory support does not reactivate a replaced default collection."""
    _plugin(tmp_path, commands)
    _write(tmp_path, "commands/review/SKILL.md", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, tmp_path, "claude-code", "--filter-type", "commands")

    assert not [item for item in findings if item["code"] == "CB001"], findings


@pytest.mark.parametrize("platform", ["codex", "cursor"])
@pytest.mark.parametrize("target_kind", ["root", "source", "commands-filter"])
def test_command_directory_findings_keep_claude_harness_scope(
    tmp_path: Path, cli_runner: CliRunner, platform: str, target_kind: str
) -> None:
    """Selecting a foreign harness does not emit Claude command-directory rules."""
    _plugin(tmp_path, "./custom")
    source = _write(tmp_path, "custom/review/SKILL.md", "---\neffort: impossible\n---\n!`echo bad\x01value`\n")
    target = source if target_kind == "source" else tmp_path
    options = ("--filter-type", "commands") if target_kind == "commands-filter" else ()

    findings = _check(cli_runner, target, platform, *options)

    assert not [item for item in findings if item["platform"] == "claude-code"], findings


def test_unfiltered_capability_keeps_portable_skill_comparison(tmp_path: Path, cli_runner: CliRunner) -> None:
    """The same authored name is accepted natively and diagnosed under AgentSkills packaging."""
    _plugin(tmp_path, "./custom")
    source = _write(
        tmp_path, "custom/review/SKILL.md", "---\nname: Mixed Case Alias\ndescription: Review.\n---\nReview.\n"
    )

    findings = _check(cli_runner, tmp_path, None)

    names = [item for item in findings if item["field"] == "name"]
    assert any(item["code"] == "FM010" and item["platform"] == "agentskills" for item in names), findings
    assert not [item for item in names if item["platform"] == "claude-code"], findings
    assert all(item["source_location"]["path"] == str(source) for item in names)


@pytest.mark.parametrize("root_name", ["custom", ".mcpb-cache"])
@pytest.mark.parametrize("cache_name", [".mcpb-cache", ".MCPB-CACHE", ".mcpb-cache.", ".mcpb-\u200ccache"])
def test_plugin_walker_prunes_child_mcpb_cache_but_accepts_explicit_root(
    tmp_path: Path, cli_runner: CliRunner, root_name: str, cache_name: str
) -> None:
    """The published walker exclusion applies to children of the registered collection."""
    _plugin(tmp_path, f"./{root_name}")
    source = _write(tmp_path, f"{root_name}/review/SKILL.md", "!`echo bad\x01value`\n")
    _write(tmp_path, f"{root_name}/{cache_name}/hidden/SKILL.md", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, tmp_path, "claude-code", "--filter-type", "commands")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings


@pytest.mark.parametrize("basename", ["skill.md", "Skill.MD"])
@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_directory_skill_marker_is_case_insensitive(
    tmp_path: Path, cli_runner: CliRunner, basename: str, target_kind: str
) -> None:
    """Directory loading recognizes the runtime's skill marker without promoting its support file."""
    _plugin(tmp_path, "./custom")
    source = _write(tmp_path, f"custom/review/{basename}", "!`echo bad\x01value`\n")
    _write(tmp_path, "custom/review/guide.md", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings


@pytest.mark.parametrize("registration", ["file", "map"])
def test_explicit_skill_named_file_does_not_become_a_directory_registration(
    tmp_path: Path, cli_runner: CliRunner, registration: str
) -> None:
    """Explicit Markdown sources stay singular even when their basename is SKILL.md."""
    relative = "./custom/review/SKILL.md"
    _plugin(tmp_path, {"review": {"source": relative}} if registration == "map" else relative)
    source = _write(tmp_path, relative.removeprefix("./"), "---\nname: Alias\n---\n!`echo bad\x01value`\n")
    _write(tmp_path, "custom/review/guide.md", "!`echo bad\x01value`\n")
    _write(tmp_path, "custom/review/nested/other.md", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, tmp_path, "claude-code", "--filter-type", "commands")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings
    assert not [item for item in findings if item["code"] == "CC004" and item["field"] == "name"], findings


@pytest.mark.parametrize("filtered", [False, True])
def test_local_legacy_command_tree_keeps_its_own_loading_behavior(
    tmp_path: Path, cli_runner: CliRunner, filtered: bool
) -> None:
    """Plugin capability pruning does not change the separate local legacy-command loader."""
    body = "---\nname: alias\n---\n!`echo bad\x01value`\n"
    sources = {
        _write(tmp_path, ".claude/commands/review/SKILL.md", body),
        _write(tmp_path, ".claude/commands/review/guide.md", body),
        _write(tmp_path, ".claude/commands/review/nested/helper.md", body),
    }
    options = ("--filter-type", "commands") if filtered else ()

    findings = _check(cli_runner, tmp_path, "claude-code", *options)

    commands = [item for item in findings if item["code"] == "CB001"]
    assert {item["source_location"]["path"] for item in commands} == {str(path) for path in sources}, findings
    names = [item for item in findings if item["field"] == "name"]
    assert len(names) == len(sources), findings
    assert all(item["code"] == "CC004" for item in names)


@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_capability_source_policy_uses_the_active_fixture_cwd(
    tmp_path: Path, cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch, target_kind: str
) -> None:
    """Ignoring one source's shell check preserves its metadata and the other source's shell finding."""
    _plugin(tmp_path, "./custom")
    body = "---\neffort: impossible\n---\n!`echo bad\x01value`\n"
    source = _write(tmp_path, "custom/review/SKILL.md", body)
    other = _write(tmp_path, "custom/other/SKILL.md", body)
    _write(tmp_path, ".claude-plugin/validator.json", json.dumps({"ignore": {"custom/review/SKILL.md": ["CB001"]}}))
    monkeypatch.chdir(tmp_path)

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == (
        [str(other.relative_to(tmp_path))] if target_kind == "root" else []
    ), findings
    efforts = [item for item in findings if item["code"] == "CC001" and item["field"] == "effort"]
    assert len(efforts) == (2 if target_kind == "root" else 1), findings


@pytest.mark.parametrize("contained", [False, True])
def test_command_collection_respects_plugin_containment(tmp_path: Path, cli_runner: CliRunner, contained: bool) -> None:
    """Contained parent traversals work while an escaping collection never supplies candidates."""
    root = tmp_path / "plugin"
    _plugin(root, "./custom/../custom" if contained else "../outside")
    source = _write(root, "custom/review/SKILL.md", "!`echo bad\x01value`\n")
    _write(tmp_path, "outside/review/SKILL.md", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, root, "claude-code")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == ([str(source)] if contained else []), findings
    if not contained:
        assert any(item["code"] in {"PL004", "PR002"} for item in findings), findings


@pytest.mark.parametrize("alias", ["Mixed Case Alias", "bad<alias"])
def test_fix_preserves_authored_capability_name_and_source_bytes(
    tmp_path: Path, cli_runner: CliRunner, alias: str
) -> None:
    """Read-only portable comparison and native alias warnings never rewrite plugin capabilities."""
    manifest = _plugin(tmp_path, "./custom")
    source = _write(
        tmp_path, "custom/review/SKILL.md", f"---\nname: {alias}\ndescription: Review changes.\n---\nReview.\n"
    )
    before = (manifest.read_bytes(), source.read_bytes())

    findings = _check(cli_runner, source, None, "--fix")

    assert (manifest.read_bytes(), source.read_bytes()) == before
    names = [item for item in findings if item["platform"] == "claude-code" and item["field"] == "name"]
    assert [(item["code"], item["severity"]) for item in names] == (
        [("CC002", "warning")] if alias == "bad<alias" else []
    ), findings


@pytest.mark.parametrize("pruned_by", ["capability", "mcpb-cache"])
def test_direct_pruned_source_does_not_inherit_command_directory_ownership(
    tmp_path: Path, cli_runner: CliRunner, pruned_by: str
) -> None:
    """Explicit input may lint a standalone skill without claiming its pruned registration loads it."""
    _plugin(tmp_path, "./custom")
    if pruned_by == "capability":
        _write(tmp_path, "custom/SKILL.md", "Review the collection.\n")
        relative = "custom/nested/bad<folder/SKILL.md"
    else:
        relative = "custom/.mcpb-cache/bad<folder/SKILL.md"
    source = _write(tmp_path, relative, "---\nname: review\npaths: 42\n---\nReview.\n")

    findings = _check(cli_runner, source, "claude-code")

    assert not [item for item in findings if item["code"] == "CC002" and item["severity"] == "error"], findings
    assert [(item["code"], item["field"]) for item in findings if item["field"] == "paths"] == [("CC001", "paths")], (
        findings
    )


@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_directory_walker_accepts_uppercase_markdown_suffix(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str
) -> None:
    """Case-insensitive directory traversal keeps native validation for an ordinary .MD file."""
    _plugin(tmp_path, "./custom")
    source = _write(tmp_path, "custom/nested/Review.MD", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings


@pytest.mark.parametrize("registration", ["file", "map"])
def test_explicit_file_branch_does_not_promote_uppercase_markdown_suffix(
    tmp_path: Path, cli_runner: CliRunner, registration: str
) -> None:
    """Explicit file registration has a different suffix test from directory traversal."""
    relative = "./custom/Review.MD"
    _plugin(tmp_path, {"review": {"source": relative}} if registration == "map" else relative)
    _write(tmp_path, relative.removeprefix("./"), "!`echo bad\x01value`\n")

    findings = _check(cli_runner, tmp_path, "claude-code", "--filter-type", "commands")

    assert not [item for item in findings if item["code"] == "CB001"], findings


@pytest.mark.parametrize("folder", ["review", "bad<folder"])
@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_conventional_skill_role_survives_additional_command_collection(
    tmp_path: Path, cli_runner: CliRunner, folder: str, target_kind: str
) -> None:
    """Default skills are additive and retain metadata plus independent raw command identity checks."""
    _plugin(tmp_path, "./skills")
    source = _write(tmp_path, f"skills/{folder}/SKILL.md", "---\nname: review\npaths: 42\n---\nReview.\n")

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    paths = [item for item in findings if item["field"] == "paths"]
    assert [(item["code"], item["severity"]) for item in paths] == [("CC001", "warning")], findings
    raw = [item for item in findings if item["code"] == "CC002" and item["severity"] == "error"]
    assert [(item["field"], item["source_location"]["path"]) for item in raw] == (
        [("(file)", str(source))] if folder == "bad<folder" else []
    ), findings


@pytest.mark.parametrize("as_list", [False, True])
@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_explicit_skill_named_file_keeps_flat_command_metadata(
    tmp_path: Path, cli_runner: CliRunner, as_list: bool, target_kind: str
) -> None:
    """Scalar/list file registration selects file mode even for a SKILL.md basename."""
    relative = "./custom/SKILL.md"
    _plugin(tmp_path, [relative] if as_list else relative)
    source = _write(tmp_path, "custom/SKILL.md", "---\nname: Alias\npaths: 42\n---\nReview.\n")

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    paths = [item for item in findings if item["field"] == "paths"]
    assert [(item["code"], item["severity"]) for item in paths] == [("CC004", "warning")], findings
    assert paths[0]["source_location"]["path"] == str(source)
    assert not [item for item in findings if item["field"] == "name"], findings


@pytest.mark.parametrize("platform", [None, "claude-code"])
@pytest.mark.parametrize("target_kind", ["root", "collection", "subtree", "capability"])
def test_custom_command_filter_keeps_direct_collection_and_subtree_candidates(
    tmp_path: Path, cli_runner: CliRunner, platform: str | None, target_kind: str
) -> None:
    """Filtering a registered collection by command type does not depend on a commands path label."""
    _plugin(tmp_path, "./custom")
    body = "!`echo bad\x01value`\n"
    first = _write(tmp_path, "custom/review/SKILL.md", body)
    deeper = _write(tmp_path, "custom/group/deeper/SKILL.md", body)
    flat = _write(tmp_path, "custom/nested/flat.md", body)
    _write(tmp_path, "custom/group/deeper/guide.md", body)
    _write(tmp_path, "custom/review/commands/helper.md", body)
    target = {
        "root": tmp_path,
        "collection": tmp_path / "custom",
        "subtree": tmp_path / "custom/group",
        "capability": first.parent,
    }[target_kind]

    findings = _check(cli_runner, target, platform, "--filter-type", "commands")

    commands = [item for item in findings if item["code"] == "CB001"]
    expected = (
        {deeper} if target_kind == "subtree" else {first} if target_kind == "capability" else {first, deeper, flat}
    )
    assert len(commands) == len(expected), findings
    assert {item["source_location"]["path"] for item in commands} == {str(path) for path in expected}
    assert all(item["platform"] == "claude-code" for item in commands)


@pytest.mark.parametrize("target_kind", ["root", "source", "folder"])
def test_independent_skill_registration_survives_command_parent_pruning(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str
) -> None:
    """Pruning a command capability's descendants does not remove another registered skill role."""
    _plugin(tmp_path, "./custom", skills="./custom/review")
    _write(tmp_path, "custom/SKILL.md", "Review the collection.\n")
    source = _write(tmp_path, "custom/review/SKILL.md", "---\nname: review\npaths: 42\n---\nReview.\n")
    target = {"root": tmp_path, "source": source, "folder": source.parent}[target_kind]

    findings = _check(cli_runner, target, "claude-code")

    paths = [item for item in findings if item["field"] == "paths"]
    assert [(item["code"], item["severity"], item["platform"]) for item in paths] == [
        ("CC001", "warning", "claude-code")
    ], findings
    assert paths[0]["source_location"]["path"] == str(source)


@pytest.mark.parametrize("registration", ["file", "map"])
def test_parent_folder_keeps_explicit_skill_named_command_file(
    tmp_path: Path, cli_runner: CliRunner, registration: str
) -> None:
    """Scanning a file registration's parent selects that command without loading support siblings."""
    relative = "./custom/SKILL.md"
    _plugin(tmp_path, {"review": {"source": relative}} if registration == "map" else relative)
    source = _write(tmp_path, "custom/SKILL.md", "---\nname: Alias\npaths: 42\n---\n!`echo bad\x01value`\n")
    _write(tmp_path, "custom/guide.md", "!`echo bad\x01value`\n")

    findings = _check(cli_runner, source.parent, "claude-code")

    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings
    paths = [item for item in findings if item["field"] == "paths"]
    assert [(item["code"], item["severity"]) for item in paths] == [("CC004", "warning")], findings
    assert not [item for item in findings if item["field"] == "name"], findings


def test_repeated_cli_scans_follow_created_renamed_replaced_and_removed_skill_markers(
    tmp_path: Path, cli_runner: CliRunner
) -> None:
    """Filesystem edits in one process update capability selection and native source spans."""
    _plugin(tmp_path, "./custom")
    body = "!`echo bad\x01value`\n"
    flat = _write(tmp_path, "custom/review/flat.md", body)
    control = _write(tmp_path, "custom/control.md", body)

    def scan(expected: set[Path]) -> list[dict]:
        findings = _check(cli_runner, tmp_path, "claude-code", "--filter-type", "commands")
        commands = [item for item in findings if item["code"] == "CB001"]
        assert len(commands) == len(expected), findings
        assert {item["source_location"]["path"] for item in commands} == {str(path) for path in expected}
        return commands

    scan({flat, control})
    skill = _write(tmp_path, "custom/review/SKILL.md", body)
    scan({skill, control})
    saved = skill.rename(skill.with_name("saved.txt"))
    scan({flat, control})
    saved.rename(skill)
    scan({skill, control})
    replacement = _write(tmp_path, "custom/review/replacement.txt", "\n\n" + body)
    replacement.replace(skill)
    commands = scan({skill, control})
    assert (
        next(item for item in commands if item["source_location"]["path"] == str(skill))["source_location"]["start"][
            "line"
        ]
        == 3
    )
    skill.unlink()
    scan({flat, control})


@pytest.mark.parametrize(
    ("skill_directory", "filter_type"),
    [
        ("custom/skills/review", None),
        ("custom/skills/review", "commands"),
        ("custom/skills/review", "skills"),
        ("custom/review", None),
        ("custom/review", "skills"),
    ],
)
def test_collection_scan_combines_independent_skill_role_with_pruned_commands(
    tmp_path: Path, cli_runner: CliRunner, skill_directory: str, filter_type: str | None
) -> None:
    """A generic collection scan preserves registered skills that its command role prunes."""
    _plugin(tmp_path, "./custom", skills=f"./{skill_directory}")
    body = "!`echo bad\x01value`\n"
    command = _write(tmp_path, "custom/SKILL.md", body)
    skill = _write(tmp_path, f"{skill_directory}/SKILL.md", "---\npaths: 42\n---\n" + body)
    options = ("--filter-type", filter_type) if filter_type is not None else ()

    findings = _check(cli_runner, tmp_path / "custom", "claude-code", *options)

    expected = {command} if filter_type == "commands" else {skill} if filter_type == "skills" else {command, skill}
    commands = [item for item in findings if item["code"] == "CB001"]
    assert len(commands) == len(expected), findings
    assert {item["source_location"]["path"] for item in commands} == {str(path) for path in expected}
    paths = [item for item in findings if item["field"] == "paths"]
    assert [(item["code"], item["severity"]) for item in paths] == (
        [] if filter_type == "commands" else [("CC001", "warning")]
    ), findings


@pytest.mark.parametrize("target_kind", ["root", "source"])
def test_nested_claude_label_inside_actual_plugin_collection_keeps_plugin_context(
    tmp_path: Path, cli_runner: CliRunner, target_kind: str
) -> None:
    """A nested .claude label does not override positive default-collection ownership."""
    _plugin(tmp_path)
    source = _write(
        tmp_path,
        "commands/nested/.claude/commands/review/SKILL.md",
        "---\nname: Alias\npaths: 42\neffort: impossible\n---\n!`echo bad\x01value`\n",
    )

    findings = _check(cli_runner, source if target_kind == "source" else tmp_path, "claude-code")

    native = [item for item in findings if item["code"].startswith(("CC", "CB"))]
    assert sorted((item["code"], item["field"]) for item in native) == [
        ("CB001", "shell-command"),
        ("CC001", "effort"),
    ], findings
    assert all(item["source_location"]["path"] == str(source) for item in native)


@pytest.mark.parametrize("filtered", [False, True])
def test_relative_parent_spelling_keeps_custom_collection_sources(
    tmp_path: Path, cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch, filtered: bool
) -> None:
    """Lexically equivalent collection inputs retain their source identities without a discovery crash."""
    _plugin(tmp_path, "./custom")
    source = _write(tmp_path, "custom/review/SKILL.md", "!`echo bad\x01value`\n")
    monkeypatch.chdir(tmp_path)
    options = ("--filter-type", "commands") if filtered else ()

    control = _check(cli_runner, Path("custom"), "claude-code", *options)
    findings = _check(cli_runner, Path("custom/../custom"), "claude-code", *options)

    control_commands = [item for item in control if item["code"] == "CB001"]
    commands = [item for item in findings if item["code"] == "CB001"]
    assert len(control_commands) == len(commands) == 1, (control, findings)
    location = commands[0]["source_location"]
    assert Path(location["path"]).resolve() == source.resolve()
    assert {key: value for key, value in location.items() if key != "path"} == {
        key: value for key, value in control_commands[0]["source_location"].items() if key != "path"
    }


@pytest.mark.parametrize("basename", ["SKILL.MD", "Review.MD"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_default_command_filter_keeps_uppercase_markdown_candidates(
    tmp_path: Path, cli_runner: CliRunner, basename: str, platform: str | None
) -> None:
    """Default command filters preserve the same case-insensitive walker candidates as a root scan."""
    _plugin(tmp_path)
    source = _write(tmp_path, f"commands/review/{basename}", "!`echo bad\x01value`\n")

    control = _check(cli_runner, tmp_path, platform)
    findings = _check(cli_runner, tmp_path, platform, "--filter-type", "commands")

    control_commands = [item for item in control if item["code"] == "CB001"]
    commands = [item for item in findings if item["code"] == "CB001"]
    assert [item["source_location"]["path"] for item in control_commands] == [str(source)], control
    assert [item["source_location"]["path"] for item in commands] == [str(source)], findings
    assert all(item["platform"] == "claude-code" for item in control_commands + commands)
