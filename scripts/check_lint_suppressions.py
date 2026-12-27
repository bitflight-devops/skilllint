"""Reject new Ruff suppressions and expansions of suppressions present in the base commit."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tokenize
import tomllib
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import PurePosixPath
from typing import Literal

_PYTHON_SUFFIXES = {".py", ".pyi", ".pyw"}
_PYTHON_MAGICS = {
    "%%capture",
    "%%debug",
    "%%ipytest",
    "%%prun",
    "%%pypy",
    "%%python",
    "%%python3",
    "%%time",
    "%%timeit",
}
_CONFIG_NAMES = {"pyproject.toml", "ruff.toml", ".ruff.toml"}
_NOQA = re.compile(r"#\s*(?P<file>(?:ruff|flake8)\s*:\s*)?(?i:noqa)(?=$|[\s:#])(?P<rest>[^#]*)")
_NOQA_CODE = re.compile(r"[A-Z]+[0-9]+")
_NOQA_DELIMITERS = re.compile(r"^[\s,]+")
_RUFF = re.compile(r"#\s*ruff\s*:\s*(?P<action>file-ignore|disable|ignore)\s*\[(?P<codes>[^#\]]+)\]")
_RUFF_SELECTOR = re.compile(r"[a-zA-Z][a-zA-Z0-9_:-]*")
_RULE_PREFIX = re.compile(r"[A-Z]+[0-9]*")
_BLANKET = "*"

Scope = Literal["line", "file", "block"]


@dataclass(frozen=True)
class Suppression:
    """A directive and the Python source rows where it applies."""

    line: int
    scope: Scope
    rows: frozenset[int]
    selectors: frozenset[str]


@dataclass(frozen=True)
class PythonSource:
    """Source rows without trailing comments and their suppression directives."""

    lines: list[str]
    suppressions: list[Suppression]


def _command(*args: str) -> bytes:
    return subprocess.run(args, check=True, stdout=subprocess.PIPE).stdout


def _git(*args: str) -> bytes:
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git is required to inspect the base and head commits")
    return _command(git, *args)


def _revision(ref: str) -> str:
    return _git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()


def _changed_files(base: str, head: str) -> list[tuple[PurePosixPath | None, PurePosixPath]]:
    fields = iter(
        _git("diff", "--name-status", "-z", "--find-renames", "--diff-filter=ACMRT", base, head, "--").split(b"\0")
    )
    files = []
    for status in fields:
        if not status:
            break
        first_path = PurePosixPath(os.fsdecode(next(fields)))
        if status.startswith(b"R"):
            files.append((first_path, PurePosixPath(os.fsdecode(next(fields)))))
        elif status.startswith(b"C"):
            files.append((None, PurePosixPath(os.fsdecode(next(fields)))))
        else:
            files.append((None if status == b"A" else first_path, first_path))
    return files


def _blob(revision: str, path: PurePosixPath) -> bytes:
    return _git("cat-file", "blob", f"{revision}:{path}")


def _rule_names() -> dict[str, str]:
    ruff = shutil.which("ruff")
    if ruff is None:
        raise FileNotFoundError("Ruff is required to resolve equivalent rule names and codes")
    rules: object = json.loads(_command(ruff, "rule", "--all", "--output-format", "json"))
    if not isinstance(rules, list):
        raise TypeError("Ruff's rule catalog must be a list")
    names: dict[str, str] = {}
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(name := rule.get("name"), str):
            raise TypeError("Ruff's rule catalog must specify each rule name")
        if isinstance(code := rule.get("code"), str):
            names[name] = code
    return names


def _noqa_selectors(rest: str) -> frozenset[str]:
    suffix = rest.lstrip()
    if not suffix.startswith(":"):
        return frozenset({_BLANKET})
    suffix = _NOQA_DELIMITERS.sub("", suffix[1:])
    codes = []
    adjacent_code = False
    while suffix:
        match = _NOQA_CODE.match(suffix)
        if not match:
            return frozenset() if adjacent_code else frozenset(codes)
        codes.append(match[0])
        suffix = suffix[match.end() :]
        delimiter = suffix[:1]
        adjacent_code = bool(delimiter and "A" <= delimiter <= "Z")
        if delimiter and delimiter != "," and not delimiter.isspace() and not adjacent_code:
            return frozenset()
        suffix = _NOQA_DELIMITERS.sub("", suffix)
    return frozenset(codes)


def _code_rows(tokens: list[tokenize.TokenInfo]) -> tuple[list[int], dict[int, frozenset[int]]]:
    rows: set[int] = set()
    statements: dict[int, frozenset[int]] = {}
    statement: set[int] = set()
    trivia = {tokenize.COMMENT, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
    for token in tokens:
        if token.type == tokenize.NEWLINE:
            span = frozenset(statement)
            statements.update(dict.fromkeys(statement, span))
            statement.clear()
        elif token.type not in trivia:
            token_rows = range(token.start[0], token.end[0] + 1)
            statement.update(token_rows)
            rows.update(token_rows)
    return sorted(rows), statements


def _ruff_scope(action: str) -> Scope:
    if action == "file-ignore":
        return "file"
    return "block" if action == "disable" else "line"


def _comment_suppressions(
    comment: tokenize.TokenInfo, code_rows: list[int], statements: dict[int, frozenset[int]], names: dict[str, str]
) -> list[Suppression]:
    line, column = comment.start
    suppressions = []
    legacy_scopes: set[Scope] = set()
    for match in _NOQA.finditer(comment.string):
        legacy_scope: Scope = "file" if match["file"] else "line"
        if legacy_scope == "file" and comment.line[:column].strip():
            continue
        if legacy_scope not in legacy_scopes:
            legacy_scopes.add(legacy_scope)
            suppressions.append(Suppression(line, legacy_scope, frozenset({line}), _noqa_selectors(match["rest"])))
    for match in _RUFF.finditer(comment.string):
        scope = _ruff_scope(match["action"])
        if scope == "file" and column + match.start():
            continue
        codes = [code.strip() for code in match["codes"].strip().removesuffix(",").split(",")]
        if not all(_RUFF_SELECTOR.fullmatch(code) for code in codes):
            continue
        selectors = frozenset(names.get(code, code) for code in codes)
        rows = frozenset({line})
        if scope == "line" and not comment.line[: column + match.start()].strip():
            next_code = bisect_right(code_rows, line)
            if next_code < len(code_rows):
                row = code_rows[next_code]
                statement = statements[row]
                rows = frozenset({row}) if min(statement) < line else statement
        suppressions.append(Suppression(line, scope, rows, selectors))
    return suppressions


def _python_source(raw: bytes, names: dict[str, str]) -> PythonSource:
    encoding, _ = tokenize.detect_encoding(BytesIO(raw).readline)
    with TextIOWrapper(BytesIO(raw), encoding=encoding) as source:
        text = source.read()
    lines = text.split("\n")
    tokens = list(tokenize.generate_tokens(StringIO(text).readline))
    code_rows, statements = _code_rows(tokens)
    suppressions = []
    for token in tokens:
        if token.type == tokenize.COMMENT:
            line, column = token.start
            lines[line - 1] = lines[line - 1][:column].rstrip()
            suppressions.extend(_comment_suppressions(token, code_rows, statements, names))
    return PythonSource(lines, suppressions)


def _notebook_source(raw: bytes) -> bytes:
    if not raw:
        return b""
    notebook = _table(json.loads(raw))
    metadata = _table(notebook.get("metadata"))
    language_info = _table(metadata.get("language_info"))
    language = language_info.get("name", _table(metadata.get("kernelspec")).get("language", "python"))
    if language != "python":
        return b""
    cells = notebook.get("cells")
    if not isinstance(cells, list):
        raise TypeError("Jupyter notebooks must contain a list of cells")
    sources = []
    for raw_cell in cells:
        cell = _table(raw_cell)
        vscode = _table(_table(cell.get("metadata")).get("vscode"))
        if cell.get("cell_type") != "code" or vscode.get("languageId", "python") != "python":
            continue
        source = cell.get("source")
        if isinstance(source, list) and all(isinstance(line, str) for line in source):
            source = "".join(source)
        if not isinstance(source, str):
            raise TypeError("Jupyter code cells must contain source text")
        if any(
            token[0] not in _PYTHON_MAGICS
            for line in source.splitlines()
            if (token := line.split(maxsplit=1)) and token[0].startswith("%%")
        ):
            continue
        sources.append(source + "\n")
    return "".join(sources).encode()


def _row_alignment(base: list[str], head: list[str]) -> dict[int, int]:
    return {
        head_start + offset + 1: base_start + offset + 1
        for base_start, head_start, size in SequenceMatcher(None, base, head, autojunk=False).get_matching_blocks()
        for offset in range(size)
    }


def _new_selectors(selectors: frozenset[str], baseline: frozenset[str]) -> frozenset[str]:
    return frozenset() if _BLANKET in baseline else selectors - baseline


def _source_violations(base: PythonSource, head: PythonSource) -> list[tuple[int, str]]:
    if not head.suppressions:
        return []
    alignment = _row_alignment(base.lines, head.lines)
    prior = [item for item in base.suppressions if item.scope != "block"]
    violations = []
    for item in head.suppressions:
        base_rows = {alignment.get(row) for row in item.rows}
        allowed = frozenset(
            selector
            for previous in prior
            if previous.scope == item.scope and (item.scope == "file" or base_rows <= previous.rows)
            for selector in previous.selectors
        )
        if added := _new_selectors(item.selectors, allowed):
            detail = "all rules" if _BLANKET in added else ", ".join(sorted(added))
            violations.append((item.line, f"new or widened Ruff suppression ({detail})"))
    return violations


def _table(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _selectors(value: object) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(selector, str) for selector in value):
        raise ValueError("Ruff ignore settings must contain a list of rule selectors")
    return frozenset(value)


def _config_suppressions(raw: bytes, path: PurePosixPath) -> dict[str, frozenset[str]]:
    config = tomllib.loads(raw.decode())
    if path.name == "pyproject.toml":
        config = _table(_table(config.get("tool")).get("ruff"))
    settings = config | _table(config.get("lint"))
    suppressions = {}
    for key in ("ignore", "extend-ignore"):
        if key in settings:
            suppressions[key] = _selectors(settings[key])
    for key in ("per-file-ignores", "extend-per-file-ignores"):
        for pattern, value in _table(settings.get(key)).items():
            suppressions[f"{key}.{pattern}"] = _selectors(value)
    return suppressions


def _config_violations(base: dict[str, frozenset[str]], head: dict[str, frozenset[str]]) -> list[tuple[int, str]]:
    violations = []
    for location, selectors in head.items():
        old = base.get(location, frozenset())
        added = sorted(
            selector
            for selector in selectors - old
            if "ALL" not in old
            and not any(_RULE_PREFIX.fullmatch(prefix) and selector.startswith(prefix) for prefix in old)
        )
        if added:
            violations.append((1, f"new or widened Ruff suppression in {location} ({', '.join(added)})"))
    return violations


def _violations(base: str, head: str) -> Iterator[tuple[PurePosixPath, int, str]]:
    names: dict[str, str] | None = None
    for old_path, path in _changed_files(base, head):
        if path.suffix in _PYTHON_SUFFIXES or path.suffix == ".ipynb":
            if names is None:
                names = _rule_names()
            old = _blob(base, old_path) if old_path and old_path.suffix in _PYTHON_SUFFIXES | {".ipynb"} else b""
            new = _blob(head, path)
            if old_path and old_path.suffix == ".ipynb":
                old = _notebook_source(old)
            if path.suffix == ".ipynb":
                new = _notebook_source(new)
            findings = _source_violations(_python_source(old, names), _python_source(new, names))
        elif path.name in _CONFIG_NAMES:
            old = (
                _config_suppressions(_blob(base, old_path), old_path)
                if old_path and old_path.name in _CONFIG_NAMES and old_path.parent == path.parent
                else {}
            )
            findings = _config_violations(old, _config_suppressions(_blob(head, path), path))
        else:
            continue
        for line, message in findings:
            yield path, line, message


def main() -> int:
    """Run the suppression gate against two committed revisions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Base commit whose existing suppressions are permitted")
    parser.add_argument("head", nargs="?", default="HEAD", help="Commit to check, default HEAD")
    args = parser.parse_args()
    try:
        violations = list(_violations(_revision(args.base), _revision(args.head)))
    except (OSError, SyntaxError, TypeError, ValueError, subprocess.CalledProcessError, tokenize.TokenError) as exc:
        print(f"Could not check lint suppressions: {exc}", file=sys.stderr)
        return 2
    for path, line, message in violations:
        print(f"{path}:{line}: {message}", file=sys.stderr)
    if violations:
        print("Read the rule with `uv run ruff rule <rule>` and correct the underlying violation.", file=sys.stderr)
    return int(bool(violations))


if __name__ == "__main__":
    sys.exit(main())
