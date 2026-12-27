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
        (
            "# ruff: disable[unused-import]\nimport os\n# ruff: enable[unused-import]\nimport sys\n",
            "# ruff: disable[unused-import]\nimport os\nimport sys\n# ruff: enable[unused-import]\n",
            1,
        ),
        (
            (
                "def check():\n    # ruff: disable[unused-import]\n    import os\n    # ruff: enable[unused-import]\n"
                "    import sys\n"
            ),
            "def check():\n    # ruff: disable[unused-import]\n    import os\n    import sys\n",
            2,
        ),
        ("from os import path  # noqa: F401\n", "from os import (  # noqa: F401\n    path,\n    name,\n)\n", 1),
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
        "moved-block-end",
        "removed-nested-block-end",
        "wrapped-import-adds-a-name",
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


@pytest.mark.parametrize("directive", ["# noqa: F401", "# ruff: ignore[unused-import]", "# noqa"])
def test_rejects_new_import_under_existing_opening_line_suppression(repository: Path, directive: str) -> None:
    source = repository / "example.py"
    source.write_text(f"from os import (  {directive}\n    path,\n)\n", encoding="utf-8")
    base = _commit(repository, "Baseline import")
    source.write_text(f"from os import (  {directive}\n    path,\n    name,\n)\n", encoding="utf-8")
    _commit(repository, "Add an import under the existing suppression")

    result = _check(repository, base)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "example.py:1: new or widened Ruff suppression (F401)" in result.stderr


@pytest.mark.parametrize("prefix", ["", "f"])
def test_rejects_wider_multiline_string_suppression(repository: Path, prefix: str) -> None:
    source = repository / "example.py"
    before = f'value = {prefix}"""Summary\nShort text\n"""  # noqa: E501\n'
    source.write_text(before, encoding="utf-8")
    base = _commit(repository, "Baseline string")
    long_line = "The new text in this string is long. " * 6 + "End."
    source.write_text(before.replace("Short text\n", f"Short text\n{long_line}\n"), encoding="utf-8")
    _commit(repository, "Add a line under the closing delimiter suppression")

    result = _check(repository, base)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "example.py:4: new or widened Ruff suppression (E501)" in result.stderr


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("import os  # noqa: F401\n", "# Existing comment moved down a line\nimport os  # noqa: F401\n"),
        ("import os  # noqa: F401, E501\n", "import os  # noqa: F401\n"),
        ("import os  # noqa: F401\n", "import os  # ruff: ignore[unused-import]\n"),
        ("import os  # noqa: F401\n", "import os\n"),
        ("value = 'plain'\n", "value = '# noqa: F401 or # ruff: ignore[unused-import]'\n"),
        ("# ruff: noqa: F401\nimport os\n", "# Header\n# ruff: noqa: F401\nimport os\nimport sys\n"),
        (
            "# ruff: disable[unused-import]\nimport os\n# ruff: enable[unused-import]\nvalue = 1\n",
            "# ruff: disable[unused-import]\nimport os\n# ruff: enable[unused-import]\nvalue = 2\n",
        ),
        (
            "def check():\n    # ruff: disable[unused-import]\n    import os\n\nvalue = 1\n",
            "def check():\n    # ruff: disable[unused-import]\n    import os\n\nvalue = 2\n",
        ),
        ("# ruff: noqa: F401\nimport os\nimport sys\n", "import os  # noqa: F401\nimport sys\n"),
        ("from os import path  # noqa: F401\n", "from os import (path)  # noqa: F401\n"),
        ("import sys\nimport os  # noqa: F401\n", "import os  # noqa: F401\nimport sys\n"),
        ("from os import path, name  # noqa: F401\n", "from os import (  # noqa: F401\n    path,\n    name,\n)\n"),
        ("from os import (  # noqa: F401\n    path,\n    name,\n)\n", "from os import path, name  # noqa: F401\n"),
    ],
    ids=[
        "line-shift",
        "narrowing",
        "equivalent-spelling",
        "removal",
        "python-string",
        "legacy-file-directive",
        "unchanged-block",
        "unchanged-block-to-dedent",
        "file-to-line-narrowing",
        "parenthesized-import",
        "reordered-import",
        "wrapped-import",
        "collapsed-import",
    ],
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
        (
            '[tool.ruff.lint]\nselect = ["E", "EM"]\nignore = ["E"]\n',
            '[tool.ruff.lint]\nselect = ["E", "EM"]\nignore = ["E", "EM101"]\n',
        ),
        (
            '[tool.ruff.lint]\nselect = ["F401"]\nignore = ["F"]\n',
            '[tool.ruff.lint]\nselect = ["F401"]\nignore = ["F", "F401"]\n',
        ),
        (
            '[tool.ruff.lint.per-file-ignores]\n"tests/*.py" = ["F401"]\n',
            '[tool.ruff.lint.per-file-ignores]\n"src/example.py" = ["F401"]\n',
        ),
    ],
    ids=[
        "additional-global-rule",
        "wider-path-pattern",
        "activated-top-level-ignore",
        "different-rule-family",
        "more-specific-ignore",
        "different-directory",
    ],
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


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('[lint]\nignore = ["F"]\n', '[lint]\nignore = ["F401"]\n'),
        ('[lint]\nignore = ["ALL"]\n', '[lint]\nignore = ["F401"]\n'),
        ('[lint]\nextend-ignore = ["F401"]\n', '[lint]\nignore = ["F401"]\n'),
        ('[lint]\nignore = ["F401"]\n', '[lint]\nignore = ["unused-import"]\n'),
        (
            '[lint.per-file-ignores]\n"example.py" = ["F401"]\n',
            '[lint.extend-per-file-ignores]\n"example.py" = ["F401"]\n',
        ),
        ('[lint.per-file-ignores]\n"*.py" = ["F401"]\n', '[lint.per-file-ignores]\n"example.py" = ["F401"]\n'),
        (
            '[lint.per-file-ignores]\n"tests/*.py" = ["F401"]\n',
            '[lint.per-file-ignores]\n"tests/example.py" = ["F401"]\n',
        ),
        ('[lint]\nignore = ["F401"]\n', '[lint.per-file-ignores]\n"example.py" = ["F401"]\n'),
    ],
    ids=[
        "prefix",
        "all-rules",
        "global-alias",
        "rule-name",
        "per-file-alias",
        "narrower-pattern",
        "narrower-directory-pattern",
        "global-to-per-file",
    ],
)
def test_accepts_equivalent_or_narrower_ruff_configuration(repository: Path, before: str, after: str) -> None:
    config = repository / ".ruff.toml"
    config.write_text(before, encoding="utf-8")
    base = _commit(repository, "Baseline")
    config.write_text(after, encoding="utf-8")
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


def test_accepts_notebook_shell_escape_and_checks_other_rows(repository: Path) -> None:
    notebook = repository / "example.ipynb"

    def write_notebook(*source: str) -> None:
        code = {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": source}
        document = {"cells": [code], "metadata": {}, "nbformat": 4, "nbformat_minor": 4}
        notebook.write_text(json.dumps(document), encoding="utf-8")

    write_notebook("print(1)\n", "import os  # noqa: F401\n", "import sys\n")
    base = _commit(repository, "Baseline notebook")
    write_notebook("!echo \\(\n", "import os  # noqa: F401\n", "import sys\n")
    with_shell = _commit(repository, "Add IPython shell escape")

    allowed = _check(repository, base)
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr

    write_notebook("!echo \\(\n", "import os  # noqa: F401\n", "import sys  # noqa: F401\n")
    _commit(repository, "Suppress a second unused import")

    blocked = _check(repository, with_shell)
    assert blocked.returncode == 1, blocked.stdout + blocked.stderr
    assert "example.ipynb:3: new or widened Ruff suppression (F401)" in blocked.stderr


@pytest.mark.parametrize(
    ("path", "before", "after", "field"),
    [
        ("example.ipynb", '{"cells": [], "metadata": {}}', '{"cells": [42], "metadata": {}}', "cells.0"),
        (
            "example.ipynb",
            '{"cells": [], "metadata": {}}',
            '{"cells": [], "metadata": {"language_info": []}}',
            "metadata.language_info",
        ),
        ("ruff.toml", "[lint]\nignore = []\n", "[lint]\nper-file-ignores = 42\n", "per-file-ignores"),
    ],
    ids=["notebook-cell", "notebook-metadata", "ruff-per-file-table"],
)
def test_reports_invalid_external_input(repository: Path, path: str, before: str, after: str, field: str) -> None:
    config = repository / path
    config.write_text(before, encoding="utf-8")
    base = _commit(repository, "Baseline")
    config.write_text(after, encoding="utf-8")
    _commit(repository, "Malformed input")

    result = _check(repository, base)

    assert result.returncode == 2, result.stdout + result.stderr
    assert path in result.stderr
    assert field in result.stderr
