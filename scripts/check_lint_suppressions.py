"""Reject new Ruff suppressions and expansions of suppressions present in the base commit."""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
import tokenize
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import IntEnum, auto
from fnmatch import fnmatchcase
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import PurePosixPath
from textwrap import dedent
from typing import Literal

from skilllint.boundary.ruff_suppression_ingest import (
    RuffRule,
    RuffSettings,
    parse_notebook_source,
    parse_ruff_catalog,
    parse_ruff_config,
)

_SOURCE_SUFFIXES = {".py", ".pyi", ".pyw", ".ipynb"}
_CONFIG_NAMES = {"pyproject.toml", "ruff.toml", ".ruff.toml"}
_NOQA = re.compile(r"#\s*(?P<file>(?:ruff|flake8)\s*:\s*)?(?i:noqa)(?=$|[\s:#])(?P<rest>[^#]*)")
_NOQA_CODE = re.compile(r"[A-Z]+[0-9]+")
_NOQA_DELIMITERS = re.compile(r"^[\s,]+")
_RUFF = re.compile(r"#\s*ruff\s*:\s*(?P<action>file-ignore|disable|enable|ignore)\s*\[(?P<codes>[^#\]]+)\]")
_RUFF_SELECTOR = re.compile(r"[a-zA-Z][a-zA-Z0-9_:-]*")
_RULE_CODE = re.compile(r"([A-Z]+)([0-9]*)")
_NOTEBOOK_SHELL = re.compile(r"^[ \t]*(?:[A-Za-z_]\w*[ \t]*=[ \t]*)?(?=!)")
_BLANKET = "*"

_Scope = Literal["line", "file", "block"]
_PendingBlocks = dict[tuple[str, tuple[str, ...]], deque[int]]
_RowKey = str | tuple[str, str]
_RuleRanges = dict[int, dict[str, frozenset[int]]]


@dataclass(frozen=True)
class _Suppression:
    line: int
    scope: _Scope
    rows: frozenset[int]
    selectors: frozenset[str]


@dataclass(frozen=True)
class _PythonSource:
    lines: list[str]
    single_statement_rows: frozenset[int]
    suppressions: list[_Suppression]
    imports: dict[tuple[str, str], frozenset[int]]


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


def _rule_catalog() -> list[RuffRule]:
    ruff = shutil.which("ruff")
    if ruff is None:
        raise FileNotFoundError("Ruff is required to resolve equivalent rule names and codes")
    return parse_ruff_catalog(_command(ruff, "rule", "--all", "--output-format", "json"))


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


def _ruff_codes(match: re.Match[str]) -> tuple[str, ...]:
    codes = tuple(code.strip() for code in match["codes"].strip().removesuffix(",").split(","))
    return codes if all(_RUFF_SELECTOR.fullmatch(code) for code in codes) else ()


def _multiline_strings(tokens: list[tokenize.TokenInfo]) -> Iterator[tuple[int, int]]:
    fstrings: list[int] = []
    for token in tokens:
        start, end = token.start[0], token.end[0]
        kind = tokenize.tok_name[token.type]
        if kind == "FSTRING_START":
            fstrings.append(start)
        elif kind == "FSTRING_END":
            start = fstrings.pop()
            if end > start:
                yield start, end
        elif token.type == tokenize.STRING and end > start:
            yield start, end


def _rule_ranges(tokens: list[tokenize.TokenInfo], statements: dict[int, frozenset[int]]) -> _RuleRanges:
    ranges: _RuleRanges = {}
    for token in tokens:
        if token.type == tokenize.NAME and token.string == "import" and (span := statements.get(token.start[0])):
            ranges.setdefault(min(span), {})["F401"] = span
    for start, end in _multiline_strings(tokens):
        rules = ranges.setdefault(end, {})
        rules["E501"] = rules.get("E501", frozenset()).union(range(start, end + 1))
    return ranges


def _unique_imports(lines: list[str], ranges: _RuleRanges) -> dict[tuple[str, str], frozenset[int]]:
    matches: dict[tuple[str, str], list[frozenset[int]]] = {}
    for start, rules in ranges.items():
        if not (rows := rules.get("F401")):
            continue
        statement = dedent("\n".join(lines[start - 1 : max(rows)]))
        try:
            syntax = ast.parse(statement)
        except SyntaxError:
            continue
        if len(syntax.body) == 1 and isinstance(syntax.body[0], (ast.Import, ast.ImportFrom)):
            first = lines[start - 1]
            indent = first[: len(first) - len(first.lstrip())]
            matches.setdefault((indent, ast.dump(syntax)), []).append(rows)
    return {key: candidates[0] for key, candidates in matches.items() if len(candidates) == 1}


def _scoped_suppressions(
    line: int, scope: _Scope, rows: frozenset[int], selectors: frozenset[str], ranges: _RuleRanges
) -> Iterator[_Suppression]:
    if scope == "line":
        for rule, span in ranges.get(line, {}).items():
            if rule in selectors or _BLANKET in selectors:
                yield _Suppression(line, "line", span, frozenset({rule}))
                selectors -= {rule}
    if selectors:
        yield _Suppression(line, scope, rows, selectors)


def _comment_suppressions(
    comment: tokenize.TokenInfo,
    code_rows: list[int],
    statements: dict[int, frozenset[int]],
    names: dict[str, str],
    ranges: _RuleRanges,
) -> list[_Suppression]:
    line, column = comment.start
    suppressions = []
    legacy_scopes: set[_Scope] = set()
    for match in _NOQA.finditer(comment.string):
        legacy_scope: _Scope = "file" if match["file"] else "line"
        if legacy_scope == "file" and comment.line[:column].strip():
            continue
        if legacy_scope not in legacy_scopes:
            legacy_scopes.add(legacy_scope)
            selectors = _noqa_selectors(match["rest"])
            suppressions.extend(_scoped_suppressions(line, legacy_scope, frozenset({line}), selectors, ranges))
    for match in _RUFF.finditer(comment.string):
        if match["action"] in {"disable", "enable"}:
            continue
        scope: _Scope = "file" if match["action"] == "file-ignore" else "line"
        if scope == "file" and column + match.start():
            continue
        if not (codes := _ruff_codes(match)):
            continue
        selectors = frozenset(names.get(code, code) for code in codes)
        rows = frozenset({line})
        if scope == "line" and not comment.line[: column + match.start()].strip():
            next_code = bisect_right(code_rows, line)
            if next_code < len(code_rows):
                row = code_rows[next_code]
                statement = statements[row]
                rows = frozenset({row}) if min(statement) < line else statement
        suppressions.extend(_scoped_suppressions(line, scope, rows, selectors, ranges))
    return suppressions


def _block_suppression(
    start: int, end: int, codes: tuple[str, ...], code_rows: list[int], names: dict[str, str]
) -> _Suppression:
    rows = frozenset(code_rows[bisect_right(code_rows, start) : bisect_left(code_rows, end)])
    return _Suppression(start, "block", rows or frozenset({start}), frozenset(names.get(code, code) for code in codes))


def _close_blocks(
    pending: _PendingBlocks, indent: str, end: int, code_rows: list[int], names: dict[str, str]
) -> Iterator[_Suppression]:
    for key in tuple(pending):
        prefix, codes = key
        if len(prefix) >= len(indent):
            for start in pending.pop(key):
                yield _block_suppression(start, end, codes, code_rows, names)


def _block_suppressions(
    tokens: list[tokenize.TokenInfo], code_rows: list[int], names: dict[str, str]
) -> Iterator[_Suppression]:
    transitions = {tokenize.INDENT, tokenize.DEDENT}
    significant = [index for index, token in enumerate(tokens) if token.type not in {tokenize.COMMENT, tokenize.NL}]
    indents = [""]
    pending: _PendingBlocks = {}
    for index, token in enumerate(tokens):
        line, column = token.start
        if token.type == tokenize.INDENT:
            indents.append(token.string)
        elif token.type in {tokenize.DEDENT, tokenize.ENDMARKER}:
            yield from _close_blocks(pending, indents.pop(), line, code_rows, names)
        elif token.type == tokenize.COMMENT:
            if not (match := _RUFF.match(token.string)) or match["action"] not in {"disable", "enable"}:
                continue
            indent = token.line[:column]
            if indent.strip() or not (codes := _ruff_codes(match)):
                continue
            following = tokens[significant[bisect_right(significant, index)]].type
            if indent != indents[-1] and following not in transitions:
                continue
            key = (indent, codes)
            if match["action"] == "disable":
                pending.setdefault(key, deque()).append(line)
            elif starts := pending.get(key):
                yield _block_suppression(starts.popleft(), line, codes, code_rows, names)


def _python_source(raw: bytes, names: dict[str, str]) -> _PythonSource:
    encoding, _ = tokenize.detect_encoding(BytesIO(raw).readline)
    with TextIOWrapper(BytesIO(raw), encoding=encoding) as source:
        text = source.read()
    lines = text.split("\n")
    tokens = list(tokenize.generate_tokens(StringIO(text).readline))
    code_rows, statements = _code_rows(tokens)
    ranges = _rule_ranges(tokens, statements)
    suppressions = []
    for token in tokens:
        if token.type == tokenize.COMMENT:
            line, column = token.start
            lines[line - 1] = lines[line - 1][:column].rstrip()
            suppressions.extend(_comment_suppressions(token, code_rows, statements, names, ranges))
    suppressions.extend(_block_suppressions(tokens, code_rows, names))
    single_statement_rows = frozenset(row for row, statement in statements.items() if len(statement) == 1)
    return _PythonSource(lines, single_statement_rows, suppressions, _unique_imports(lines, ranges))


def _row_key(line: str, *, complete_statement: bool) -> _RowKey:
    if complete_statement:
        statement = line.lstrip()
        try:
            syntax = ast.parse(statement)
        except SyntaxError:
            return line
        return line[: len(line) - len(statement)], ast.dump(syntax)
    return line


def _unique_rows(source: _PythonSource) -> dict[_RowKey, int]:
    keys = [
        _row_key(line, complete_statement=row in source.single_statement_rows)
        for row, line in enumerate(source.lines, 1)
    ]
    counts = Counter(keys)
    return {key: row for row, key in enumerate(keys, 1) if counts[key] == 1}


def _row_alignment(base: _PythonSource, head: _PythonSource) -> dict[int, int]:
    alignment = {
        head_start + offset + 1: base_start + offset + 1
        for base_start, head_start, size in SequenceMatcher(
            None, base.lines, head.lines, autojunk=False
        ).get_matching_blocks()
        for offset in range(size)
    }
    used_base_rows = set(alignment.values())
    unique_base_rows = _unique_rows(base)
    alignment.update(
        (head_row, base_row)
        for key, head_row in _unique_rows(head).items()
        if head_row not in alignment and (base_row := unique_base_rows.get(key)) and base_row not in used_base_rows
    )
    return alignment


def _covered(selector: str, scope: _Scope, rows: set[int | None], prior: list[_Suppression]) -> bool:
    coverage: set[int] = set()
    for previous in prior:
        if selector not in previous.selectors and _BLANKET not in previous.selectors:
            continue
        if previous.scope == "file":
            return True
        if scope != "file" and (scope == "line" or previous.scope == "block"):
            coverage.update(previous.rows)
    return rows <= coverage


def _source_violations(base: _PythonSource, head: _PythonSource) -> list[tuple[int, str]]:
    if not head.suppressions:
        return []
    alignment = _row_alignment(base, head)
    reformatted_imports = {head.imports[key]: base.imports[key] for key in head.imports.keys() & base.imports.keys()}
    violations = []
    for item in head.suppressions:
        base_rows = {alignment.get(row) for row in item.rows}
        old_import = reformatted_imports.get(item.rows) if item.scope == "line" else None
        added = {
            selector
            for selector in item.selectors
            if not _covered(
                selector,
                item.scope,
                set(old_import) if selector == "F401" and old_import is not None else base_rows,
                base.suppressions,
            )
        }
        if added:
            detail = "all rules" if _BLANKET in added else ", ".join(sorted(added))
            violations.append((item.line, f"new or widened Ruff suppression ({detail})"))
    return violations


class _SelectorKind(IntEnum):
    ALL = auto()
    CATEGORY = auto()
    PREFIX = auto()
    RULE = auto()


@dataclass(frozen=True)
class _ConfigSuppressions:
    global_rules: frozenset[str]
    per_file: dict[str, frozenset[str]]


def _selector_priority(selector: str, rule: RuffRule) -> tuple[_SelectorKind, int] | None:
    if selector == "ALL":
        return _SelectorKind.ALL, 0
    if selector in {rule.name, rule.code}:
        return _SelectorKind.RULE, 0
    if selector == rule.category:
        return _SelectorKind.CATEGORY, 0
    if rule.code is not None and (prefix := _RULE_CODE.fullmatch(selector)):
        code = _RULE_CODE.fullmatch(rule.code)
        if code and prefix[1] == code[1] and code[2].startswith(prefix[2]):
            return _SelectorKind.PREFIX, len(prefix[2])
    return None


def _selector_priorities(selectors: list[str], catalog: list[RuffRule]) -> dict[str, tuple[_SelectorKind, int]]:
    priorities: dict[str, tuple[_SelectorKind, int]] = {}
    for selector in selectors:
        matches = {
            rule.code or rule.name: priority
            for rule in catalog
            if (priority := _selector_priority(selector, rule)) is not None
        }
        for key, priority in (matches or {selector: (_SelectorKind.RULE, 0)}).items():
            priorities[key] = max(priority, priorities.get(key, priority))
    return priorities


def _config_suppressions(settings: RuffSettings, catalog: list[RuffRule]) -> _ConfigSuppressions:
    enabled = _selector_priorities([*(settings.select or []), *settings.extend_select], catalog)
    ignored = _selector_priorities(settings.ignore + settings.extend_ignore, catalog)
    global_rules = frozenset(rule for rule, priority in ignored.items() if enabled.get(rule, priority) <= priority)
    per_file = {
        pattern: frozenset(
            _selector_priorities(
                settings.per_file_ignores.get(pattern, []) + settings.extend_per_file_ignores.get(pattern, []), catalog
            )
        )
        for pattern in settings.per_file_ignores.keys() | settings.extend_per_file_ignores.keys()
    }
    return _ConfigSuppressions(global_rules, per_file)


def _covers_file_pattern(before: str, after: str) -> bool:
    if before == after:
        return True
    if before.startswith("!") or any(char in before for char in "[]{}\\") or any(char in after for char in "*?[]{}!\\"):
        return False
    if "/" not in before:
        return fnmatchcase(PurePosixPath(after).name, before)
    old_parts, new_parts = before.split("/"), after.split("/")
    return len(old_parts) == len(new_parts) and all(
        fnmatchcase(component, glob) for glob, component in zip(old_parts, new_parts, strict=True)
    )


def _config_violations(base: _ConfigSuppressions, head: _ConfigSuppressions) -> list[tuple[int, str]]:
    violations = []
    if added := head.global_rules - base.global_rules:
        violations.append((1, f"new or widened Ruff suppression in ignore ({', '.join(sorted(added))})"))
    for pattern, selectors in sorted(head.per_file.items()):
        allowed = base.global_rules.union(
            *(rules for previous, rules in base.per_file.items() if _covers_file_pattern(previous, pattern))
        )
        if added := selectors - allowed:
            violations.append((
                1,
                f"new or widened Ruff suppression in per-file-ignores.{pattern} ({', '.join(sorted(added))})",
            ))
    return violations


def _notebook_python(source: bytes) -> bytes:
    lines = source.decode().splitlines(keepends=True)
    escapes = {row: match.end() for row, line in enumerate(lines, 1) if (match := _NOTEBOOK_SHELL.match(line))}
    if not escapes:
        return source
    masked = "".join(
        line[:offset] + "# " + line[offset:] if (offset := escapes.get(row)) is not None else line
        for row, line in enumerate(lines, 1)
    )
    string_rows = {
        row
        for start, end in _multiline_strings(list(tokenize.generate_tokens(StringIO(masked).readline)))
        for row in range(start, end + 1)
    }
    for row in escapes.keys() - string_rows:
        line, offset = lines[row - 1], escapes[row]
        lines[row - 1] = line[:offset] + repr(line[offset:].rstrip("\r\n")) + "\n"
    return "".join(lines).encode()


def _source_blob(revision: str, path: PurePosixPath, names: dict[str, str]) -> _PythonSource:
    raw = _blob(revision, path)
    try:
        if path.suffix == ".ipynb":
            raw = _notebook_python(parse_notebook_source(raw))
        return _python_source(raw, names)
    except (SyntaxError, ValueError, tokenize.TokenError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _config_blob(revision: str, path: PurePosixPath, catalog: list[RuffRule]) -> _ConfigSuppressions:
    raw = _blob(revision, path)
    try:
        settings = parse_ruff_config(raw, pyproject=path.name == "pyproject.toml")
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return _config_suppressions(settings, catalog)


def _violations(base: str, head: str) -> Iterator[tuple[PurePosixPath, int, str]]:
    catalog: list[RuffRule] | None = None
    names: dict[str, str] = {}
    for old_path, path in _changed_files(base, head):
        if path.suffix not in _SOURCE_SUFFIXES and path.name not in _CONFIG_NAMES:
            continue
        if catalog is None:
            catalog = _rule_catalog()
            names = {rule.name: rule.code for rule in catalog if rule.code is not None}
        if path.suffix in _SOURCE_SUFFIXES:
            old_source = (
                _source_blob(base, old_path, names)
                if old_path and old_path.suffix in _SOURCE_SUFFIXES
                else _python_source(b"", names)
            )
            findings = _source_violations(old_source, _source_blob(head, path, names))
        else:
            old_config = (
                _config_blob(base, old_path, catalog)
                if old_path and old_path.name in _CONFIG_NAMES and old_path.parent == path.parent
                else _ConfigSuppressions(frozenset(), {})
            )
            findings = _config_violations(old_config, _config_blob(head, path, catalog))
        for line, message in findings:
            yield path, line, message


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Base commit whose existing suppressions are permitted")
    parser.add_argument("head", nargs="?", default="HEAD", help="Commit to check, default HEAD")
    args = parser.parse_args()
    try:
        violations = list(_violations(_revision(args.base), _revision(args.head)))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Could not check lint suppressions: {exc}", file=sys.stderr)
        return 2
    for path, line, message in violations:
        print(f"{path}:{line}: {message}", file=sys.stderr)
    if violations:
        print("Read the rule with `uv run ruff rule <rule>` and correct the underlying violation.", file=sys.stderr)
    return int(bool(violations))


if __name__ == "__main__":
    sys.exit(_main())
