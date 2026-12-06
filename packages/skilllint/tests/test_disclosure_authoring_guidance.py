"""Public evidence for sourced authoring recommendations, never loading errors."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from skilllint.plugin_validator import app

if TYPE_CHECKING:
    from pathlib import Path


def _scan(path: Path) -> list[dict[str, object]]:
    result = CliRunner().invoke(
        app, ["check", "--platform", "claude-code", "--verbose", "--output-format", "json-lines", str(path)]
    )
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]


def _skill(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "skills" / "example" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: example\ndescription: Use when testing authoring recommendations.\n---\n" + body)
    return path


def test_long_skill_gets_advice_without_failing_compatibility(tmp_path: Path) -> None:
    path = _skill(tmp_path, "line\n" * 501)
    findings = _scan(path)
    advice = [item for item in findings if item["code"] == "PD004"]
    assert len(advice) == 1
    assert advice[0]["severity"] == "info"
    path.write_text("---\nname: example\ndescription: Use when testing authoring recommendations.\n---\nshort\n")
    assert not any(item["code"] == "PD004" for item in _scan(path))


def test_long_reference_recommends_contents_and_accepts_contents_heading(tmp_path: Path) -> None:
    path = _skill(tmp_path, "See [details](references/details.md).\n")
    reference = path.parent / "references" / "details.md"
    reference.parent.mkdir()
    reference.write_text("detail\n" * 101)
    findings = _scan(path)
    advice = [item for item in findings if item["code"] == "PD005"]
    assert len(advice) == 1
    assert advice[0]["severity"] == "info"
    assert str(reference) in json.dumps(advice[0])
    reference.write_text("## Contents\n- Details\n" + "detail\n" * 101)
    assert not any(item["code"] == "PD005" for item in _scan(path))
    reference.write_text("Contents\n--------\n- Details\n" + "detail\n" * 101)
    assert not any(item["code"] == "PD005" for item in _scan(path))


def test_nested_reference_advice_clears_when_main_links_target(tmp_path: Path) -> None:
    path = _skill(tmp_path, "See [first](first.md).\n")
    (path.parent / "first.md").write_text("Read [second](second.md).\n")
    (path.parent / "second.md").write_text("Details.\n")
    advice = [item for item in _scan(path) if item["code"] == "PD006"]
    assert len(advice) == 1
    assert "second.md" in str(advice[0]["message"])
    with path.open("a") as stream:
        stream.write("See [second](second.md) directly.\n")
    assert not any(item["code"] == "PD006" for item in _scan(path))


def test_reference_advice_ignores_examples_and_outside_skill_targets(tmp_path: Path) -> None:
    path = _skill(tmp_path, "```md\n[example](first.md)\n```\n[external](../../outside.md)\n")
    (path.parent / "first.md").write_text("[second](second.md)\n" + "detail\n" * 101)
    (path.parent / "second.md").write_text("Details.\n")
    (tmp_path / "outside.md").write_text("outside\n" * 101)
    assert not any(item["code"] in {"PD005", "PD006"} for item in _scan(path))


def test_nested_reference_symlink_loop_does_not_crash_the_scan(tmp_path: Path) -> None:
    path = _skill(tmp_path, "See [first](first.md).\n")
    (path.parent / "first.md").write_text("See [loop](loop.md).\n")
    try:
        (path.parent / "loop.md").symlink_to("loop.md")
    except OSError:
        pytest.skip("Symlinks are unavailable on this test host")
    assert not any(item["code"] == "PD006" for item in _scan(path))
