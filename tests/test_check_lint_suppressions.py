"""Exercise the suppression policy CLI on real Git revisions."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

CHECKER = Path(__file__).resolve().parents[1] / "scripts" / "check_lint_suppressions.py"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet", "-b", "main")
    _git(tmp_path, "config", "user.name", "Suppression policy test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    return tmp_path


def _commit(repo: Path, subject: str) -> str:
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--allow-empty", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


def _check(repo: Path, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(CHECKER), base], cwd=repo, check=False, capture_output=True, text=True)


@pytest.mark.parametrize(
    ("before", "after", "line"),
    [
        ("import os\n", "import os  # noqa: F401\n", 1),
        ("import os\n", "import os  # ruff: ignore[unused-import]\n", 1),
        ("import os\n", "import os  # reason # NOQA: F401\n", 1),
        ("import os  # noqa: F401\n", "import os  # noqa: F401, E501\n", 1),
        ("import os  # noqa: F401\n", "import os  # ruff: ignore[unused-import, line-too-long]\n", 1),
        ("import os  # noqa: F401\n", "import os  # noqa\n", 1),
        ("import os  # noqa: F401\n", "# ruff: file-ignore[unused-import]\nimport os\n", 1),
        ("import os\n", "# ruff: ignore[unused-import]\nimport os\n", 1),
        ("import os  # noqa: F401\nimport sys\n", "import os\nimport sys  # noqa: F401\n", 2),
        ("# ruff: noqa: F401\nimport os\n", "# ruff: noqa\nimport os\n", 1),
        ("import os  # ruff: noqa: F401\n", "# ruff: noqa: F401\nimport os\n", 1),
        ("import os  # ruff: file-ignore[unused-import]\n", "# ruff: file-ignore[unused-import]\nimport os\n", 1),
        ("import os  # ruff: ignore[ALL]\n", "import os  # noqa\n", 1),
        ("import os  # noqa: F401_something\n", "import os  # noqa: F401\n", 1),
        ("import os  # noqa: F401, E55X\n", "import os  # noqa: F401\n", 1),
        (
            "from os import (\n    path,  # noqa: F401\n    name,\n)\n",
            "# ruff: ignore[unused-import]\nfrom os import (\n    path,\n    name,\n)\n",
            1,
        ),
    ],
    ids=[
        "new-noqa",
        "new-ruff-ignore",
        "embedded-uppercase-noqa",
        "widened-noqa",
        "widened-rule-names",
        "blanket-noqa",
        "expanded-to-entire-file",
        "standalone-ruff-ignore",
        "moved-to-different-import",
        "widened-file-directive",
        "activated-ruff-noqa",
        "activated-file-ignore",
        "activated-blanket",
        "activated-malformed-code",
        "activated-malformed-list",
        "widened-to-multiline-statement",
    ],
)
def test_rejects_new_or_widened_directive(repository: Path, before: str, after: str, line: int) -> None:
    source = repository / "example.py"
    source.write_text(before, encoding="utf-8")
    base = _commit(repository, "Baseline")
    source.write_text(after, encoding="utf-8")
    _commit(repository, "Add or widen suppression")

    result = _check(repository, base)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"example.py:{line}" in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("import os  # noqa: F401\n", "# Existing comment moved down a line\nimport os  # noqa: F401\n"),
        ("import os  # noqa: F401, E501\n", "import os  # noqa: F401\n"),
        ("import os  # noqa: F401\n", "import os  # ruff: ignore[unused-import]\n"),
        ("import os  # noqa: F401\n", "import os\n"),
        ("value = 'plain'\n", "value = '# noqa: F401 or # ruff: ignore[unused-import]'\n"),
        ("# ruff: noqa: F401\nimport os\n", "# Header\n# ruff: noqa: F401\nimport os\nimport sys\n"),
    ],
    ids=["line-shift", "narrowing", "equivalent-spelling", "removal", "python-string", "legacy-file-directive"],
)
def test_accepts_existing_or_narrowed_suppression(repository: Path, before: str, after: str) -> None:
    source = repository / "example.py"
    source.write_text(before, encoding="utf-8")
    base = _commit(repository, "Baseline")
    source.write_text(after, encoding="utf-8")
    _commit(repository, "Keep or remove legacy suppression")

    result = _check(repository, base)

    assert result.returncode == 0, result.stdout + result.stderr


def test_accepts_rename_but_rejects_copy_with_same_suppression(repository: Path) -> None:
    source = repository / "source.py"
    suppressed = "import os  # noqa: F401\n"
    source.write_text(suppressed, encoding="utf-8")
    base = _commit(repository, "Baseline")
    source.rename(repository / "renamed.py")
    renamed = _commit(repository, "Rename the file")

    allowed = _check(repository, base)
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr

    (repository / "copied.pyi").write_text(suppressed, encoding="utf-8")
    _commit(repository, "Duplicate the suppression in a new file")

    blocked = _check(repository, renamed)
    assert blocked.returncode == 1, blocked.stdout + blocked.stderr
    assert "copied.pyi:1" in blocked.stdout + blocked.stderr


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('[tool.ruff.lint]\nignore = ["F401"]\n', '[tool.ruff.lint]\nignore = ["F401", "E501"]\n'),
        (
            '[tool.ruff.lint.per-file-ignores]\n"old.py" = ["F401"]\n',
            '[tool.ruff.lint.per-file-ignores]\n"*.py" = ["F401"]\n',
        ),
        ('[tool.ruff]\nignore = ["F401"]\n[tool.ruff.lint]\nignore = []\n', '[tool.ruff]\nignore = ["F401"]\n'),
    ],
    ids=["additional-global-rule", "wider-path-pattern", "activated-top-level-ignore"],
)
def test_rejects_widened_ruff_configuration(repository: Path, before: str, after: str) -> None:
    config = repository / "pyproject.toml"
    config.write_text(before, encoding="utf-8")
    base = _commit(repository, "Baseline")
    config.write_text(after, encoding="utf-8")
    _commit(repository, "Widen configuration suppression")

    result = _check(repository, base)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "pyproject.toml" in result.stdout + result.stderr


@pytest.mark.parametrize("original_selector", ["F", "ALL"])
def test_accepts_narrowing_ruff_configuration(repository: Path, original_selector: str) -> None:
    config = repository / ".ruff.toml"
    config.write_text(f'[lint]\nignore = ["{original_selector}"]\n', encoding="utf-8")
    base = _commit(repository, "Baseline")
    config.write_text('[lint]\nignore = ["F401"]\n', encoding="utf-8")
    _commit(repository, "Narrow configuration suppression")

    result = _check(repository, base)

    assert result.returncode == 0, result.stdout + result.stderr


def test_checks_python_notebook_code_but_allows_markdown_examples(repository: Path) -> None:
    notebook = repository / "example.ipynb"
    markdown = {"cell_type": "markdown", "metadata": {}, "source": ["An import example.\n"]}
    code = {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": ["import os\n"]}

    def write_notebook() -> None:
        document = {"cells": [markdown, code], "metadata": {}, "nbformat": 4, "nbformat_minor": 4}
        notebook.write_text(json.dumps(document), encoding="utf-8")

    write_notebook()
    baseline = _commit(repository, "Notebook baseline")
    markdown["source"] = ["`import os  # ruff: ignore[unused-import]`\n"]
    write_notebook()
    examples = _commit(repository, "Change a Markdown example")

    allowed = _check(repository, baseline)
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr

    code["source"] = ["import os  # noqa: F401\n"]
    write_notebook()
    _commit(repository, "Suppress an unused import in a code cell")

    blocked = _check(repository, examples)
    assert blocked.returncode == 1, blocked.stdout + blocked.stderr
    assert "example.ipynb" in blocked.stdout + blocked.stderr
