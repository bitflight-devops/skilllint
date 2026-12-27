"""Keep the archived scan and fix workload tied to real CLI behavior."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from scripts.generate_violations_fixture import (
    DEFAULT_COUNT,
    VIOLATION_CYCLE,
    ViolationType,
    fixture_path,
    generate_zip,
)

from skilllint.reporting_json_lines import JsonLinesFinding

FIXTURE = Path(__file__).parent / "fixtures" / "benchmark-plugin-violations.zip"


def _contents(path: Path) -> dict[str, bytes]:
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _check(directory: Path, *options: str) -> list[tuple[str, str]]:
    result = subprocess.run(
        [sys.executable, "-m", "skilllint", "check", ".", "--output-format", "json-lines", *options],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout[:2000]
    findings = [JsonLinesFinding.model_validate_json(line) for line in result.stdout.splitlines()]
    return sorted((finding.path, finding.code) for finding in findings)


def test_violations_fixture_matches_generator(tmp_path: Path) -> None:
    generated = tmp_path / "violations.zip"
    generate_zip(generated, DEFAULT_COUNT)

    assert _contents(FIXTURE) == _contents(generated)


@pytest.mark.slow
def test_benchmark_violations_are_detected_and_fixed(tmp_path: Path) -> None:
    expected: list[tuple[str, str]] = []
    files: list[str] = []
    for index in range(1, DEFAULT_COUNT + 1):
        rule = VIOLATION_CYCLE[(index - 1) % len(VIOLATION_CYCLE)]
        path = fixture_path(index, rule)
        files.append(path)
        expected.append((path, rule.value))
        if rule is ViolationType.FM009:
            # Claude also reports the malformed YAML that FM009 can repair.
            expected.append((path, "CC001"))

    with ZipFile(FIXTURE) as archive:
        archive.extractall(tmp_path)

    assert _check(tmp_path) == sorted(expected)
    originals = _contents(FIXTURE)
    assert _check(tmp_path, "--fix") == []
    unchanged = [name for name in files if (tmp_path / name).read_bytes() == originals[name]]
    assert not unchanged
    assert _check(tmp_path) == []
