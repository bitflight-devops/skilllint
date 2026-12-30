"""CodSpeed benchmarks for the skilllint lint and fix hot paths.

The end-to-end benchmarks run ``skilllint check`` in-process through Typer's
``CliRunner`` against plugins built from the benchmark fixtures in
``tests/fixtures/``. The scan benchmarks use a subset of each fixture so that a
CPU simulation run stays short; ``scripts/bench_io.py`` keeps timing the full
fixtures as subprocesses.

The remaining benchmarks isolate per-file work that every scan repeats:
frontmatter parsing and body token counting.

``-o addopts=`` drops the repository's coverage and xdist defaults, which
would otherwise be measured too. Run locally::

    uv run pytest scripts/bench_codspeed.py -o addopts= --codspeed

Run under CodSpeed CPU simulation::

    codspeed run --mode simulation -- uv run pytest scripts/bench_codspeed.py -o addopts= --codspeed
"""

from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from skilllint.frontmatter_utils import loads_frontmatter
from skilllint.plugin_validator import app
from skilllint.token_counter import count_skill_tokens

if TYPE_CHECKING:
    from pytest_codspeed import BenchmarkFixture

_FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
_CLEAN_ZIP = _FIXTURES / "benchmark-plugin-1000-skills.zip"
_VIOLATIONS_ZIP = _FIXTURES / "benchmark-plugin-violations.zip"

# Fixture members are numbered ``clean-skill-<n>`` / ``violations-<n>``.
_MEMBER_NUMBER = re.compile(r"-(\d+)(?:/|\.md$)")

# skilllint exits 0 (clean) or 1 (lint errors found); anything else is a failure.
_EXPECTED_EXIT_CODES = {0, 1}


def _extract_subset(archive: Path, destination: Path, count: int) -> Path:
    """Extract ``plugin.json`` and the first *count* numbered components of *archive*.

    Returns:
        The plugin root directory.
    """
    with zipfile.ZipFile(archive) as zf:
        members = [
            name
            for name in zf.namelist()
            if (match := _MEMBER_NUMBER.search(name)) is None or int(match.group(1)) <= count
        ]
        zf.extractall(destination, members=members)
    return destination


def _run_check(plugin: Path, *extra_args: str) -> None:
    result = CliRunner().invoke(app, ["check", "--no-color", *extra_args, str(plugin)])
    if result.exit_code not in _EXPECTED_EXIT_CODES:
        raise RuntimeError(f"skilllint check exited {result.exit_code}:\n{result.output}")


@pytest.fixture(scope="module")
def clean_plugin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Plugin with the first 20 skills of the clean fixture."""
    return _extract_subset(_CLEAN_ZIP, tmp_path_factory.mktemp("clean") / "plugin", 20)


@pytest.fixture(scope="module")
def violations_plugin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Plugin with the first 12 skills and agents of the violations fixture."""
    return _extract_subset(_VIOLATIONS_ZIP, tmp_path_factory.mktemp("violations") / "plugin", 12)


def test_check_clean_plugin(benchmark: BenchmarkFixture, clean_plugin: Path) -> None:
    """``skilllint check --check`` on a plugin of 20 skills with no findings."""
    benchmark(_run_check, clean_plugin, "--check")


def test_check_violations_plugin(benchmark: BenchmarkFixture, violations_plugin: Path) -> None:
    """``skilllint check --check`` on a plugin of 12 skills and agents with frontmatter findings."""
    benchmark(_run_check, violations_plugin, "--check")


def test_fix_violations_plugin(benchmark: BenchmarkFixture, violations_plugin: Path, tmp_path: Path) -> None:
    """``skilllint check --fix`` on a fresh copy of the violations plugin.

    ``--fix`` rewrites files in place, so each round starts from an unfixed copy.
    """
    workdir = tmp_path / "plugin"

    def setup() -> tuple[tuple[Path, str], dict[str, object]]:
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.copytree(violations_plugin, workdir)
        return (workdir, "--fix"), {}

    benchmark.pedantic(_run_check, setup=setup)


@pytest.fixture(scope="module")
def clean_skill_text() -> str:
    """Text of one SKILL.md from the clean fixture."""
    with zipfile.ZipFile(_CLEAN_ZIP) as zf:
        return zf.read("skills/clean-skill-1/SKILL.md").decode()


def test_loads_frontmatter(benchmark: BenchmarkFixture, clean_skill_text: str) -> None:
    """Parse the YAML frontmatter of a SKILL.md."""
    post = benchmark(loads_frontmatter, clean_skill_text)
    if not post.metadata:
        raise RuntimeError("loads_frontmatter returned no metadata for a valid SKILL.md")


def test_count_skill_tokens(benchmark: BenchmarkFixture, clean_skill_text: str) -> None:
    """Count frontmatter and body tokens of a SKILL.md with tiktoken."""
    counts = benchmark(count_skill_tokens, clean_skill_text)
    if counts.body <= 0:
        raise RuntimeError("count_skill_tokens counted no body tokens for a non-empty SKILL.md")
