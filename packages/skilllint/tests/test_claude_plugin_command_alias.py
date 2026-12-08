"""Plugin command aliases differ from local legacy command name metadata."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from skilllint.plugin_manifest import load_plugin_json
from skilllint.plugin_validator import PluginStructureValidator, app

if TYPE_CHECKING:
    from typer.testing import CliRunner, Result


@pytest.fixture(autouse=True)
def no_external_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the deterministic linter without an optional external validator."""
    monkeypatch.setattr(PluginStructureValidator, "_get_claude_path", lambda _self: None)
    load_plugin_json.cache_clear()


def _command(root: Path, registration: str, name: object = "alias") -> Path:
    manifest = root / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    relative = "commands/review.md" if registration == "default" else "custom/review.md"
    fields: dict[str, object] = {"name": "demo"}
    if registration == "directory":
        fields["commands"] = "./custom"
    elif registration == "file":
        fields["commands"] = f"./{relative}"
    elif registration == "map":
        fields["commands"] = {"review": {"source": f"./{relative}"}}
    manifest.write_text(json.dumps(fields))
    source = root / relative
    source.parent.mkdir(parents=True)
    source.write_text(
        f"---\nname: {json.dumps(name, ensure_ascii=False)}\ndescription: Review changes.\npaths: 42\n---\nReview.\n"
    )
    return source


def _check(cli_runner: CliRunner, target: Path, platform: str | None, *, filtered: bool = False) -> Result:
    args = ["check", "--output-format", "json-lines", str(target)]
    if platform:
        args.extend(["--platform", platform])
    if filtered:
        args.extend(["--filter-type", "commands"])
    return cli_runner.invoke(app, args)


@pytest.mark.parametrize("registration", ["default", "directory", "file", "map"])
@pytest.mark.parametrize("target", ["root", "source", "filter"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_plugin_command_accepts_authored_name(
    tmp_path: Path, cli_runner: CliRunner, registration: str, target: str, platform: str | None
) -> None:
    source = _command(tmp_path, registration)

    result = _check(cli_runner, source if target == "source" else tmp_path, platform, filtered=target == "filter")

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 0, result.output
    assert not [item for item in findings if item["field"] == "name"], result.output
    assert len([item for item in findings if item["code"] == "CC004" and item["field"] == "paths"]) == 1


@pytest.mark.parametrize("alias", ["bad<alias", "x" * 257])
@pytest.mark.parametrize("registration", ["default", "map"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_refused_plugin_alias_is_a_source_warning(
    tmp_path: Path, cli_runner: CliRunner, alias: str, registration: str, platform: str | None
) -> None:
    source = _command(tmp_path, registration, alias)

    result = _check(cli_runner, tmp_path, platform)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert len(names) == 1, result.output
    assert names[0]["code"] == "CC002"
    assert names[0]["severity"] == "warning"
    assert names[0]["platform"] == "claude-code"
    assert names[0]["source_location"]["path"] == str(source)
    assert names[0]["source_location"]["start"]["line"] == 2


@pytest.mark.parametrize("kind", ["filename", "map"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_valid_plugin_alias_does_not_replace_refused_registered_identity(
    tmp_path: Path, cli_runner: CliRunner, kind: str, platform: str | None
) -> None:
    source = _command(tmp_path, "map" if kind == "map" else "default")
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    if kind == "map":
        manifest.write_text(json.dumps({"name": "demo", "commands": {"bad<key": {"source": "./custom/review.md"}}}))
    else:
        source = source.rename(source.with_name("bad<file.md"))

    result = _check(cli_runner, tmp_path, platform)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["code"] == "CC002"]
    assert result.exit_code == 1, result.output
    assert len(names) == 1, result.output
    assert names[0]["severity"] == "error"
    assert names[0]["field"] == ("commands.bad<key" if kind == "map" else "(file)")
    assert names[0]["source_location"]["path"] == str(manifest if kind == "map" else source)
    assert not [item for item in findings if item["code"] == "CC004" and item["field"] == "name"]


@pytest.mark.parametrize("kind", ["provider", "bare"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_local_and_bare_command_names_remain_ignored(
    tmp_path: Path, cli_runner: CliRunner, kind: str, platform: str | None
) -> None:
    source = tmp_path / (".claude" if kind == "provider" else "bare") / "commands" / "review.md"
    source.parent.mkdir(parents=True)
    source.write_text('---\nname: "bad<alias"\n---\nReview.\n')

    result = _check(cli_runner, source, platform)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert len(names) == 1, result.output
    assert names[0]["code"] == "CC004"
    assert names[0]["platform"] == "claude-code"
    assert not [item for item in findings if item["code"] == "CC002"]


@pytest.mark.parametrize("name", [42, ["alias"], {"custom": "alias"}, None, ""])
def test_plugin_alias_adds_no_new_yaml_shape_constraint(tmp_path: Path, cli_runner: CliRunner, name: object) -> None:
    source = _command(tmp_path, "map", name)

    result = _check(cli_runner, source, "claude-code")

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 0, result.output
    assert not [item for item in findings if item["field"] == "name"], result.output


@pytest.mark.parametrize("prefix", ["custom/review.md", ".claude-plugin/plugin.json"])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_plugin_alias_suppression_uses_source_while_map_name_uses_manifest(
    tmp_path: Path, cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch, prefix: str, platform: str | None
) -> None:
    source = _command(tmp_path, "map", "bad<alias")
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({"name": "demo", "commands": {"bad<key": {"source": "./custom/review.md"}}}))
    (manifest.parent / "validator.json").write_text(json.dumps({"ignore": {prefix: ["CC002"]}}))
    monkeypatch.chdir(tmp_path)

    result = _check(cli_runner, tmp_path, platform)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["code"] == "CC002"]
    assert len(names) == 1, result.output
    if prefix == "custom/review.md":
        assert result.exit_code == 1, result.output
        assert names[0]["field"] == "commands.bad<key"
        assert names[0]["source_location"]["path"] == ".claude-plugin/plugin.json"
    else:
        assert result.exit_code == 0, result.output
        assert names[0]["field"] == "name"
        assert names[0]["source_location"]["path"] == str(source.relative_to(tmp_path))


@pytest.mark.parametrize("registration", ["default", "map"])
@pytest.mark.parametrize("alias", ["Mixed Case Alias", "bad<alias"])
def test_fix_preserves_plugin_alias_bytes(tmp_path: Path, cli_runner: CliRunner, registration: str, alias: str) -> None:
    source = _command(tmp_path, registration, alias)
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    before = source.read_bytes(), manifest.read_bytes()

    result = cli_runner.invoke(app, ["check", "--fix", "--output-format", "json-lines", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert (source.read_bytes(), manifest.read_bytes()) == before
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["field"] == "name"]
    assert [item["code"] for item in names] == (["CC002"] if alias == "bad<alias" else [])


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("platform", [None, "claude-code"])
def test_nested_local_commands_need_explicit_plugin_registration_to_use_aliases(
    tmp_path: Path, cli_runner: CliRunner, registered: bool, platform: str | None
) -> None:
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir()
    fields: dict[str, object] = {"name": "demo"}
    if registered:
        fields["commands"] = "./.claude/commands/review.md"
    manifest.write_text(json.dumps(fields))
    source = tmp_path / ".claude" / "commands" / "review.md"
    source.parent.mkdir(parents=True)
    source.write_text('---\nname: "bad<alias"\n---\nReview.\n')

    result = _check(cli_runner, source, platform)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert len(names) == 1, result.output
    assert names[0]["code"] == ("CC002" if registered else "CC004")


@pytest.mark.parametrize("relative", ["commands/inactive.md", "support/commands/helper.md"])
def test_outer_plugin_marker_does_not_promote_unregistered_commands(
    tmp_path: Path, cli_runner: CliRunner, relative: str
) -> None:
    _command(tmp_path, "map")
    source = tmp_path / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('---\nname: "bad<alias"\n---\nReview.\n')

    result = _check(cli_runner, source, "claude-code")

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert len(names) == 1, result.output
    assert names[0]["code"] == "CC004"


@pytest.mark.parametrize(
    ("key", "alias", "refused"),
    [
        ("review", "x" * 251, False),
        ("review", "x" * 252, True),
        ("review", "demo:" + "x" * 251, False),
        ("group:review", "x" * 245, False),
        ("group:review", "x" * 246, True),
        ("group:review", "demo:group:" + "x" * 245, False),
        ("review", "\U00010400" * 125, False),
        ("review", "\U00010400" * 126, True),
        ("review", "\U00010400" * 129, True),
    ],
)
def test_plugin_alias_checks_its_authored_namespace_without_doubling_prefix(
    tmp_path: Path, cli_runner: CliRunner, key: str, alias: str, refused: bool
) -> None:
    _command(tmp_path, "map", alias)
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({"name": "demo", "commands": {key: {"source": "./custom/review.md"}}}))

    result = _check(cli_runner, tmp_path, "claude-code")

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert [item["code"] for item in names] == (["CC002"] if refused else [])


def test_mixed_plugin_namespaces_do_not_claim_an_ambiguous_alias_is_unavailable(
    tmp_path: Path, cli_runner: CliRunner
) -> None:
    _command(tmp_path, "map", "x" * 251)
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text(
        json.dumps({
            "name": "demo",
            "commands": {"review": {"source": "./custom/review.md"}, "group:review": {"source": "./custom/review.md"}},
        })
    )

    result = _check(cli_runner, tmp_path, "claude-code")

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert names == []


def test_non_markdown_map_source_does_not_establish_plugin_alias_ownership(
    tmp_path: Path, cli_runner: CliRunner
) -> None:
    source = _command(tmp_path, "default", "bad<alias")
    source = source.rename(source.with_suffix(".txt"))
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({"name": "demo", "commands": {"review": {"source": "./commands/review.txt"}}}))

    result = _check(cli_runner, source, "claude-code")

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert len(names) == 1, result.output
    assert names[0]["code"] == "CC004"


@pytest.mark.parametrize("alias", ["\U00010400" * 125, "\U00010400" * 126, "\ud801"])
def test_plugin_alias_unicode_escapes_match_literal_code_unit_validation(
    tmp_path: Path, cli_runner: CliRunner, alias: str
) -> None:
    source = _command(tmp_path, "map")
    # YAML double-quoted Unicode escapes can express a valid astral pair or an
    # unpaired surrogate; JavaScript strings preserve their UTF-16 units.
    source.write_text(f"---\nname: {json.dumps(alias)}\n---\nReview.\n")

    result = _check(cli_runner, source, "claude-code")

    names = [json.loads(line) for line in result.stdout.splitlines() if json.loads(line)["field"] == "name"]
    assert result.exit_code == 0, result.output
    assert [item["code"] for item in names] == ([] if alias == "\U00010400" * 125 else ["CC002"])


@pytest.mark.parametrize("registration", ["map", "default"])
@pytest.mark.parametrize("target", ["root", "source"])
def test_refused_initial_namespace_does_not_become_a_valid_alias_field_error(
    tmp_path: Path, cli_runner: CliRunner, registration: str, target: str
) -> None:
    source = _command(tmp_path, registration, "accepted")
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    if registration == "map":
        manifest.write_text(
            json.dumps({"name": "demo", "commands": {"bad<group:review": {"source": "./custom/review.md"}}})
        )
    else:
        nested = source.parent / "bad<group" / source.name
        nested.parent.mkdir()
        source = source.rename(nested)

    result = _check(cli_runner, source if target == "source" else tmp_path, "claude-code")

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    names = [item for item in findings if item["code"] == "CC002"]
    assert result.exit_code == 1, result.output
    assert len(names) == 1, result.output
    assert names[0]["severity"] == "error"
    assert names[0]["field"] == ("commands.bad<group:review" if registration == "map" else "(file)")
    assert not [item for item in findings if item["field"] == "name"]


@pytest.mark.parametrize("size", [251, 252])
def test_alias_namespace_checks_use_the_remaining_valid_map_identity(
    tmp_path: Path, cli_runner: CliRunner, size: int
) -> None:
    _command(tmp_path, "map", "x" * size)
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text(
        json.dumps({
            "name": "demo",
            "commands": {
                "bad<group:review": {"source": "./custom/review.md"},
                "review": {"source": "./custom/review.md"},
            },
        })
    )

    result = _check(cli_runner, tmp_path, "claude-code")

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 1, result.output
    assert len([item for item in findings if item["field"] == "commands.bad<group:review"]) == 1
    aliases = [item for item in findings if item["field"] == "name"]
    assert [item["code"] for item in aliases] == (["CC002"] if size == 252 else [])


@pytest.mark.parametrize("escaped", [False, True])
def test_already_prefixed_unicode_alias_does_not_repeat_its_authored_namespace(
    tmp_path: Path, cli_runner: CliRunner, escaped: bool
) -> None:
    source = _command(tmp_path, "map")
    manifest = tmp_path / ".claude-plugin" / "plugin.json"
    manifest.write_text(
        json.dumps({"name": "demo", "commands": {"\U00010400:review": {"source": "./custom/review.md"}}})
    )
    # demo: + an astral letter + ':' is eight UTF-16 units, leaving248 at the bound.
    alias = "demo:\U00010400:" + "x" * 248
    source.write_text(f"---\nname: {json.dumps(alias, ensure_ascii=escaped)}\n---\nReview.\n")

    result = _check(cli_runner, source, "claude-code")

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert result.exit_code == 0, result.output
    assert not [item for item in findings if item["field"] == "name"], result.output
