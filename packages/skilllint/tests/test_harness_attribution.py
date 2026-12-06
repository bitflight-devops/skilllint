"""Public CLI coverage for comparative harness checks and diagnostic scope."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from git import Repo
from typer.testing import CliRunner

from skilllint import plugin_validator
from skilllint.models import ValidationResult
from skilllint.plugin_validator import app


@pytest.mark.parametrize(
    ("filename", "content", "code", "platform"),
    [("AGENTS.md", "", "CX001", "codex"), ("rule.mdc", "---\ntype: unsupported\n---\nBody\n", "CU002", "cursor")],
)
def test_unfiltered_cli_checks_native_harness_contracts(
    tmp_path: Path, filename: str, content: str, code: str, platform: str
) -> None:
    target = tmp_path / filename
    target.write_text(content)

    result = CliRunner().invoke(app, ["check", str(target), "--output-format", "json-lines"])

    assert result.exit_code == 1, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(finding["code"] == code and finding["platform"] == platform for finding in findings)


@pytest.mark.parametrize(
    "options",
    [
        ["--json"],
        ["--output-format", "json-lines"],
        ["--output-format", "concise"],
        ["--output-format", "full", "--no-color"],
        ["--output-format", "github"],
        ["--output-format", "gitlab"],
        ["--output-format", "junit"],
        ["--no-color"],
    ],
)
def test_every_reporter_identifies_the_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Repo.init(tmp_path)
    (tmp_path / "AGENTS.md").write_text("")

    result = CliRunner().invoke(app, ["check", "AGENTS.md", *options])

    assert result.exit_code == 1, result.output
    assert "CX001" in result.stdout
    assert "codex" in result.stdout


def test_unfiltered_skill_keeps_shared_findings_once_and_compares_claude(tmp_path: Path) -> None:
    # A directly supplied skill is comparable even before installation under
    # any harness's discovery directory.
    target = tmp_path / "uninstalled" / "SKILL.md"
    target.parent.mkdir()
    target.write_text("---\nname: anthropic-skills\ndescription: Use when checking harness scope.\n---\nBody\n")

    result = CliRunner().invoke(app, ["check", str(target), "--verbose", "--output-format", "json-lines"])

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(item["platform"] == "claude-code" and item["code"].startswith("CC") for item in findings)
    assert sum(item["code"] == "FM010" and item["platform"] == "agentskills" for item in findings) == 1
    assert all(item.get("platform") for item in findings)


def test_explicit_claude_does_not_report_portable_alias_restrictions(tmp_path: Path) -> None:
    target = tmp_path / "different-folder" / "SKILL.md"
    target.parent.mkdir()
    target.write_text("---\nname: accepted-alias\n---\nBody\n")

    result = CliRunner().invoke(
        app, ["check", str(target), "--platform", "claude-code", "--output-format", "json-lines"]
    )

    assert result.exit_code == 0, result.output
    assert "FM010" not in result.stdout
    assert "AS001" not in result.stdout


def test_native_findings_using_shared_codes_retain_each_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SkillAdapter:
        def __init__(self, name: str, pattern: str = "SKILL.md") -> None:
            self.name = name
            self.pattern = pattern

        def id(self) -> str:
            return self.name

        def path_patterns(self) -> list[str]:
            return [self.pattern]

        def applicable_rules(self) -> set[str]:
            return {"FM"}

        def constraint_scopes(self) -> set[str]:
            return {"shared"}

        def validate(self, path: Path) -> list[dict]:
            return [{"code": "FM005", "severity": "warning", "message": "native shared-code finding"}]

    monkeypatch.setattr(
        plugin_validator,
        "ADAPTERS",
        {
            "alpha": SkillAdapter("alpha"),
            "beta": SkillAdapter("beta", ".example/skills/**/*.md"),
            "json-only": SkillAdapter("json-only", "skills/*.json"),
        },
    )
    target = tmp_path / "SKILL.md"
    target.write_text("---\nname: sample\ndescription: Use when checking extensions.\n---\nBody\n")

    result = CliRunner().invoke(app, ["check", str(target), "--output-format", "json-lines"])

    assert result.exit_code == 1, result.output  # portable name mismatch still applies
    native = [json.loads(line) for line in result.stdout.splitlines() if "native shared-code" in line]
    assert {item["platform"] for item in native} == {"alpha", "beta"}
    assert len(native) == 2

    (tmp_path / ".skilllint.json").write_text(json.dumps({"ignore": {"": ["FM005"]}}))
    suppressed = CliRunner().invoke(app, ["check", str(target), "--output-format", "json-lines"])
    assert "native shared-code" not in suppressed.stdout


def test_unfiltered_nested_skill_reports_claude_discovery_once(tmp_path: Path) -> None:
    target = tmp_path / ".claude/skills/category/demo/SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("---\nname: demo\ndescription: Use when testing discovery scope.\n---\nBody\n")

    result = CliRunner().invoke(app, ["check", str(target), "--output-format", "json-lines"])

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    discovery = [issue for issue in findings if issue["code"] == "AS009"]
    assert len(discovery) == 1
    assert discovery[0]["platform"] == "claude-code"


@pytest.mark.parametrize("platform", [None, "claude-code", "codex", "cursor"])
def test_claude_agent_schema_findings_do_not_leak_into_foreign_harnesses(tmp_path: Path, platform: str | None) -> None:
    agent = tmp_path / "agents/demo.md"
    agent.parent.mkdir()
    agent.write_text(
        "---\nname: demo\ndescription: Use when testing agent metadata scope.\npermissionMode: alien\n---\nBody\n"
    )
    args = ["check", str(agent), "--output-format", "json-lines"]
    if platform is not None:
        args.extend(["--platform", platform])

    result = CliRunner().invoke(app, args)

    findings = [json.loads(line) for line in result.stdout.splitlines()]
    model_findings = [issue for issue in findings if issue["code"] == "FM006"]
    if platform in {None, "claude-code"}:
        assert len(model_findings) == 1
        assert model_findings[0]["platform"] == "claude-code"
    else:
        assert model_findings == []


@pytest.mark.parametrize("explicit", [False, True])
def test_native_authority_survives_explicit_and_unfiltered_library_routes(tmp_path: Path, explicit: bool) -> None:
    class AuthorityAdapter:
        def id(self) -> str:
            return "example"

        def path_patterns(self) -> list[str]:
            return ["SKILL.md"]

        def applicable_rules(self) -> set[str]:
            return {"HR"}

        def constraint_scopes(self) -> set[str]:
            return {"shared"}

        def validate(self, path: Path) -> list[dict]:
            return [
                {
                    "code": "HR001",
                    "severity": "warning",
                    "message": "Harness rule",
                    "authority": {"origin": "example.org", "reference": "https://example.org/skills"},
                }
            ]

    target = tmp_path / "SKILL.md"
    target.write_text("---\nname: sample\ndescription: Use when testing native authority.\n---\nBody\n")

    findings = plugin_validator.validate_file(
        target, {"example": AuthorityAdapter()}, platform_override="example" if explicit else None
    )

    native = next(issue for issue in findings if issue["code"] == "HR001")
    assert native["authority"] == {"origin": "example.org", "reference": "https://example.org/skills"}
    assert native["platform"] == "example"


def test_unfiltered_failed_validator_without_findings_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailedEmptyValidator:
        def validate(self, path: Path) -> ValidationResult:
            return ValidationResult(passed=False, errors=[], warnings=[], info=[])

        def can_fix(self) -> bool:
            return False

        def fix(self, path: Path) -> list[str]:
            raise NotImplementedError

    monkeypatch.setattr(
        plugin_validator, "_get_validators_for_path", lambda path, *, platform=None: [FailedEmptyValidator()]
    )
    target = tmp_path / "SKILL.md"
    target.write_text("Body\n")

    result = CliRunner().invoke(app, ["check", str(target), "--output-format", "json-lines"])

    assert result.exit_code == 1
    assert result.stdout == ""


@pytest.mark.parametrize("supplied_scope", [None, "example", "claude-code", "agentskills"])
@pytest.mark.parametrize("explicit", [False, True])
def test_native_finding_scope_identifies_its_producing_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, supplied_scope: str | None, explicit: bool
) -> None:
    class ExampleAdapter:
        def id(self) -> str:
            return "example"

        def path_patterns(self) -> list[str]:
            return ["**/*.example"]

        def applicable_rules(self) -> set[str]:
            return {"EX"}

        def constraint_scopes(self) -> set[str]:
            return {"shared"}

        def validate(self, path: Path) -> list[dict]:
            finding = {"code": "EX001", "severity": "error", "message": "Harness rejects this content"}
            if supplied_scope is not None:
                finding["platform"] = supplied_scope
            return [finding]

    monkeypatch.setitem(plugin_validator.ADAPTERS, "example", ExampleAdapter())
    monkeypatch.setitem(plugin_validator.PLATFORM_CLI_IDS, "example", "example")
    (tmp_path / "invalid.example").write_text("Invalid content\n")
    args = ["check", str(tmp_path), "--output-format", "json-lines"]
    if explicit:
        args.extend(["--platform", "example"])

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 1, result.output
    findings = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(findings) == 1
    assert findings[0]["code"] == "EX001"
    assert findings[0]["platform"] == "example"
