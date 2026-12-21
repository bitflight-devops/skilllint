"""Parsing, validation, and Ruff-style rendering for skilllint rule documentation.

This module owns the Ruff-style Markdown documentation contract for
``@skilllint_rule`` docstrings:

1. ``parse_rule_doc(docstring)`` parses line-1 ``## <CODE> — <Title>`` and ``##``
   sections while ignoring headings inside fenced code blocks.
2. ``validate_rule_doc(entry)`` enforces the structural, provenance, and
   hygiene contract for every registered rule.
3. ``render_rule_doc(entry, fixtures=...)`` produces canonical Ruff-style
   Markdown for ``skilllint rule <CODE>`` and ``skilllint rule <CODE> --json``.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from skilllint.fixture_loader import FIXTURES_ROOT, FixtureCase, discover_fixtures
from skilllint.policy import policy_options_for_rule
from skilllint.rule_registry import RuleEntry, resolve_authority_url

if TYPE_CHECKING:
    from collections.abc import Sequence

OPENAI_CODEX_SECURITY_COMPAT_URL = (
    "https://github.com/openai/codex-security/blob/main/.github/scripts/check_plugin_source_compatibility.mts"
)
OPENAI_CODEX_SECURITY_REPO_URL = "https://github.com/openai/codex-security"
OPENAI_SCRIPT_INSPIRED_RULES: frozenset[str] = frozenset({"SK010", "PL008"})
OPENAI_CORPUS_INSPIRED_RULES: frozenset[str] = frozenset({"SK011", "SK012"})
OPENAI_INSPIRED_RULES: frozenset[str] = OPENAI_SCRIPT_INSPIRED_RULES | OPENAI_CORPUS_INSPIRED_RULES

_EXAMPLES_MARKER_RE = re.compile(r"<!--\s*examples:\s*(\w+)\s*-->", re.IGNORECASE)
_FENCE_LINE_RE = re.compile(r"^\s*(```+|~~~+)")
_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_TITLE_HEADING_RE = re.compile(r"^##\s+([A-Z]{2}\d{3})\s+—\s+(.+?)\s*$")
_LEAKED_PYTHON_SECTION_RE = re.compile(r"^\s*(?:Args|Arguments|Parameters|Returns|Raises|Yields|Attributes)\s*:\s*$")
_RST_BACKTICKS_RE = re.compile(r"``[^`\n]+``")
_STUB_BOILERPLATE = "Always an empty list."
_USE_INSTEAD_RE = re.compile(r"^\s*Use instead:\s*$", re.MULTILINE)
_MIN_PAIR_EXAMPLE_BLOCKS = 2
_ASCII_PRINTABLE_MIN = 32

_REQUIRED_SECTIONS_DEFAULT: tuple[str, ...] = ("What it does", "Why is this bad?", "Example")
_REQUIRED_SECTIONS_TOKEN_COUNT: tuple[str, ...] = ("What it does", "Why it matters", "Example")
_OPTIONAL_SECTION_ORDER: tuple[str, ...] = ("Fix", "Options", "Client behaviour", "References")


@dataclass(frozen=True, slots=True)
class RuleDocViolation:
    """Single rule documentation contract violation."""

    rule_id: str
    check: str
    message: str


@dataclass(frozen=True, slots=True)
class ParsedRuleDoc:
    """Structured representation of a Ruff-style rule docstring."""

    code: str
    title: str
    heading: str
    sections: dict[str, str]
    section_order: tuple[str, ...]


def _strip_example_markers(text: str) -> str:
    """Remove trailing or inline ``<!-- examples: ... -->`` markers cleanly."""
    cleaned = _EXAMPLES_MARKER_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _update_fence_state(line: str, fence_char: str | None, fence_len: int) -> tuple[str | None, int, bool]:
    """Advance fenced-block state for *line*; return ``(char, len, toggled)``."""
    fence_match = _FENCE_LINE_RE.match(line)
    if not fence_match:
        return fence_char, fence_len, False
    marker = fence_match.group(1)
    if fence_char is None:
        return marker[0], len(marker), True
    if marker[0] == fence_char and len(marker) >= fence_len and line.strip() == marker:
        return None, 0, True
    return fence_char, fence_len, False


def _iter_non_fenced_lines(text: str) -> list[str]:
    """Return lines outside fenced code blocks (`` ``` `` or `` ~~~ ``)."""
    lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        fence_char, fence_len, toggled = _update_fence_state(line, fence_char, fence_len)
        if not toggled and fence_char is None:
            lines.append(line)
    return lines


def _extract_fenced_blocks(section_body: str) -> list[tuple[int, int]]:
    """Return ``(start_line_idx, end_line_idx)`` pairs for fenced code blocks."""
    blocks: list[tuple[int, int]] = []
    fence_char: str | None = None
    fence_len = 0
    start_idx = -1
    for idx, line in enumerate(section_body.splitlines()):
        prev_char = fence_char
        fence_char, fence_len, toggled = _update_fence_state(line, fence_char, fence_len)
        if toggled and prev_char is None:
            start_idx = idx
        elif toggled and fence_char is None:
            blocks.append((start_idx, idx))
            start_idx = -1
    return blocks


def parse_rule_doc(docstring: str) -> ParsedRuleDoc:
    """Parse *docstring* into title metadata and ordered ``##`` sections.

    ``##`` headings inside fenced code blocks are preserved as part of their
    containing section body rather than treated as top-level section breaks.
    """
    normalized = _strip_example_markers(inspect.cleandoc(docstring or ""))
    lines = normalized.splitlines()
    heading = lines[0].strip() if lines else ""

    title_match = _TITLE_HEADING_RE.match(heading)
    code = title_match.group(1) if title_match else ""
    title = title_match.group(2).strip() if title_match else ""

    sections: dict[str, str] = {}
    section_order: list[str] = []
    current_section: str | None = None
    current_lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    for line in lines[1:] if title_match else lines:
        fence_char, fence_len, _ = _update_fence_state(line, fence_char, fence_len)
        heading_match = _HEADING_RE.match(line) if fence_char is None else None
        if heading_match:
            if current_section is not None:
                sections[current_section] = "\n".join(current_lines).strip()
            sec_name = heading_match.group(1).strip()
            if sec_name not in sections:
                section_order.append(sec_name)
                sections[sec_name] = ""
            current_section = sec_name
            current_lines = []
        elif current_section is not None:
            current_lines.append(line)

    if current_section is not None:
        sections[current_section] = "\n".join(current_lines).strip()

    return ParsedRuleDoc(code=code, title=title, heading=heading, sections=sections, section_order=tuple(section_order))


def _check_hygiene(rule_id: str, raw_doc: str, non_fenced_lines: list[str]) -> list[RuleDocViolation]:
    """Check forbidden markers, leaked Python docstring blocks, and RST syntax."""
    violations: list[RuleDocViolation] = []
    if _EXAMPLES_MARKER_RE.search(raw_doc):
        violations.append(
            RuleDocViolation(
                rule_id,
                "legacy-marker",
                "Remove legacy '<!-- examples: ... -->' marker; fixture examples are auto-rendered",
            )
        )
    if _STUB_BOILERPLATE in raw_doc:
        violations.append(
            RuleDocViolation(
                rule_id,
                "stub-boilerplate",
                "Remove internal 'Always an empty list.' boilerplate from user-facing rule docstring",
            )
        )
    if any(ord(ch) < _ASCII_PRINTABLE_MIN and ch not in "\n\t" for ch in raw_doc):
        violations.append(
            RuleDocViolation(
                rule_id,
                "control-characters",
                'Rule docstring must not contain raw ASCII control bytes (use a raw docstring r"""...""")',
            )
        )
    for line in non_fenced_lines:
        if _LEAKED_PYTHON_SECTION_RE.match(line):
            violations.append(
                RuleDocViolation(
                    rule_id,
                    "leaked-python-section",
                    f"Leaked Python docstring section header outside code fence: {line.strip()!r}",
                )
            )
            break
    if any(_RST_BACKTICKS_RE.search(line) for line in non_fenced_lines):
        violations.append(
            RuleDocViolation(
                rule_id,
                "rst-backticks",
                "Use single Markdown backticks (`...`) instead of RST double backticks (``...``)",
            )
        )
    return violations


def _check_structure(
    entry: RuleEntry, parsed: ParsedRuleDoc, non_fenced_lines: list[str], *, is_telemetry: bool
) -> list[RuleDocViolation]:
    """Check title heading, required/optional sections, and canonical ordering."""
    violations: list[RuleDocViolation] = []
    if parsed.code != entry.id or not parsed.title:
        violations.append(
            RuleDocViolation(
                entry.id, "title-heading", f"Line 1 must match '## {entry.id} — <Title>' (found {parsed.heading!r})"
            )
        )
    elif parsed.title.endswith("."):
        violations.append(
            RuleDocViolation(
                entry.id, "title-period", f"Line 1 title must not end with a trailing period: {parsed.title!r}"
            )
        )

    required = _REQUIRED_SECTIONS_TOKEN_COUNT if is_telemetry else _REQUIRED_SECTIONS_DEFAULT
    allowed_order = (*required, *_OPTIONAL_SECTION_ORDER)

    seen_headings = [m.group(1).strip() for line in non_fenced_lines[1:] if (m := _HEADING_RE.match(line))]
    if len(seen_headings) != len(set(seen_headings)):
        violations.append(
            RuleDocViolation(entry.id, "duplicate-heading", "Duplicate '##' section headings are not allowed")
        )

    for req in required:
        if req not in parsed.sections:
            violations.append(RuleDocViolation(entry.id, "missing-section", f"Missing required section '## {req}'"))
        elif not parsed.sections[req].strip():
            violations.append(RuleDocViolation(entry.id, "empty-section", f"Section '## {req}' must not be empty"))

    unknown = [sec for sec in parsed.section_order if sec not in allowed_order]
    if unknown:
        violations.append(
            RuleDocViolation(
                entry.id,
                "unknown-section",
                f"Unrecognized section(s) {unknown}; allowed sections are {list(allowed_order)}",
            )
        )

    recognized = [sec for sec in parsed.section_order if sec in allowed_order]
    expected_subset = [sec for sec in allowed_order if sec in recognized]
    if recognized != expected_subset:
        violations.append(
            RuleDocViolation(
                entry.id,
                "section-order",
                f"Sections out of canonical order: got {recognized}, expected {expected_subset}",
            )
        )

    violations.extend(
        RuleDocViolation(entry.id, "empty-section", f"Section '## {opt}' must not be empty")
        for opt in _OPTIONAL_SECTION_ORDER
        if opt in parsed.sections and not parsed.sections[opt].strip()
    )
    return violations


def _check_examples_and_provenance(
    entry: RuleEntry, parsed: ParsedRuleDoc, *, is_telemetry: bool
) -> list[RuleDocViolation]:
    """Check fenced ``## Example`` snippets, client behaviour, and reference links."""
    violations: list[RuleDocViolation] = []
    example_body = parsed.sections.get("Example", "")
    if example_body:
        blocks = _extract_fenced_blocks(example_body)
        if not blocks:
            violations.append(
                RuleDocViolation(entry.id, "example-fences", "'## Example' must contain a fenced code block")
            )
        elif not is_telemetry:
            if len(blocks) < _MIN_PAIR_EXAMPLE_BLOCKS:
                violations.append(
                    RuleDocViolation(
                        entry.id,
                        "example-pair",
                        "'## Example' must show both a failing fenced block and a passing block after 'Use instead:'",
                    )
                )
            elif not _USE_INSTEAD_RE.search(example_body):
                violations.append(
                    RuleDocViolation(
                        entry.id,
                        "example-use-instead",
                        "'## Example' must separate the failing and passing snippets with a 'Use instead:' line",
                    )
                )

    if entry.client_load_behavior is not None and not parsed.sections.get("Client behaviour", "").strip():
        violations.append(
            RuleDocViolation(
                entry.id,
                "missing-client-behaviour",
                "Rule defines client_load_behavior and must document '## Client behaviour'",
            )
        )

    refs_body = parsed.sections.get("References", "")
    if entry.authority is not None:
        if not refs_body.strip():
            violations.append(
                RuleDocViolation(
                    entry.id,
                    "missing-references",
                    "Rule defines authority metadata and must include a '## References' section",
                )
            )
        else:
            resolved_url = resolve_authority_url(entry.authority, rule_id=entry.id)
            if resolved_url is not None and resolved_url not in refs_body:
                violations.append(
                    RuleDocViolation(
                        entry.id,
                        "missing-authority-url",
                        f"'## References' must cite resolved authority URL {resolved_url}",
                    )
                )

    if entry.id in OPENAI_SCRIPT_INSPIRED_RULES and (
        not refs_body.strip() or OPENAI_CODEX_SECURITY_COMPAT_URL not in refs_body
    ):
        violations.append(
            RuleDocViolation(
                entry.id,
                "missing-openai-reference",
                f"Rule {entry.id} must cite {OPENAI_CODEX_SECURITY_COMPAT_URL} in '## References'",
            )
        )
    elif entry.id in OPENAI_CORPUS_INSPIRED_RULES and (
        not refs_body.strip()
        or OPENAI_CODEX_SECURITY_REPO_URL not in refs_body
        or OPENAI_CODEX_SECURITY_COMPAT_URL in refs_body
    ):
        violations.append(
            RuleDocViolation(
                entry.id,
                "missing-openai-reference",
                f"Rule {entry.id} must cite {OPENAI_CODEX_SECURITY_REPO_URL} (not {OPENAI_CODEX_SECURITY_COMPAT_URL}) in '## References'",
            )
        )
    return violations


def validate_rule_doc(entry: RuleEntry) -> list[RuleDocViolation]:
    """Validate *entry.docstring* against the canonical Ruff-style rule contract."""
    raw_doc = inspect.cleandoc(entry.docstring or "")
    if not raw_doc.strip():
        return [RuleDocViolation(entry.id, "non-empty", "Rule docstring must not be empty")]

    non_fenced_lines = _iter_non_fenced_lines(raw_doc)
    parsed = parse_rule_doc(raw_doc)
    is_telemetry = entry.category == "token-count"

    return [
        *_check_hygiene(entry.id, raw_doc, non_fenced_lines),
        *_check_structure(entry, parsed, non_fenced_lines, is_telemetry=is_telemetry),
        *_check_examples_and_provenance(entry, parsed, is_telemetry=is_telemetry),
    ]


def _format_fixture_examples_section(rule_id: str, fixtures: Sequence[FixtureCase]) -> str:
    """Format disk fixture examples in Markdown, or return ``""`` when none exist."""
    if not fixtures:
        return ""
    tests_dir = FIXTURES_ROOT.parent.parent
    failing = [case for case in fixtures if case.kind == "failing"]
    passing = [case for case in fixtures if case.kind == "passing"]

    lines: list[str] = ["## Fixture examples"]
    if failing:
        lines.append(f"**Failing examples** (should trigger {rule_id}):")
        lines.extend(f"- `{case.path.relative_to(tests_dir).as_posix()}/`" for case in failing)
    if passing:
        if failing:
            lines.append("")
        lines.append(f"**Passing examples** (should not trigger {rule_id}):")
        lines.extend(f"- `{case.path.relative_to(tests_dir).as_posix()}/`" for case in passing)
    return "\n".join(lines)


def _build_banner_lines(entry: RuleEntry) -> list[str]:
    """Build Ruff-style metadata banner lines shown immediately below the title."""
    banner: list[str] = []
    if entry.authority is not None:
        banner.append(f"Derived from **{entry.authority.origin}**.")
    elif entry.category == "token-count":
        banner.append("Telemetry / informational check.")
    else:
        banner.append("Lint opinion (no upstream specification).")

    if not entry.default_enabled:
        banner.append(
            f'Opt-in rule: enable with `--preset recommended` or `"enable": ["{entry.id}"]` in `.skilllint.json`.'
        )

    if entry.fixable:
        banner.append("Fix is always available (`skilllint check --fix`).")
    return banner


def _render_options_block(option_bullets: tuple[str, ...], authored_body: str | None) -> str:
    """Render ``## Options`` combining policy-derived bullets and optional notes."""
    lines: list[str] = ["## Options"]
    lines.extend(f"- {bullet}" for bullet in option_bullets)
    if authored_body:
        if option_bullets:
            lines.append("")
        lines.append(authored_body)
    return "\n".join(lines)


def render_rule_doc(entry: RuleEntry, *, fixtures: Sequence[FixtureCase] | None = None) -> str:
    """Render *entry* into canonical Ruff-style Markdown for CLI and JSON output.

    Non-standard synthetic docstrings (for example in unit tests that mock
    ``entry.docstring`` with arbitrary Markdown tables) are preserved intact.
    """
    resolved_fixtures = list(discover_fixtures(entry.id) if fixtures is None else fixtures)
    fixture_section = _format_fixture_examples_section(entry.id, resolved_fixtures)
    cleaned_raw = _strip_example_markers(inspect.cleandoc(entry.docstring or ""))

    parsed = parse_rule_doc(cleaned_raw)
    if parsed.code != entry.id or not parsed.title or not parsed.section_order:
        if fixture_section and cleaned_raw:
            return f"{cleaned_raw}\n\n{fixture_section}"
        return cleaned_raw or fixture_section

    blocks: list[str] = [f"## {entry.id} — {parsed.title}"]
    banner = _build_banner_lines(entry)
    if banner:
        blocks.append("\n".join(banner))

    option_bullets = policy_options_for_rule(entry.id)
    options_rendered = False

    for sec_name in parsed.section_order:
        body = parsed.sections.get(sec_name, "").strip()
        if sec_name == "Options":
            options_rendered = True
            if option_bullets or body:
                blocks.append(_render_options_block(option_bullets, body or None))
            continue

        if sec_name in {"Client behaviour", "References"} and not options_rendered and option_bullets:
            blocks.append(_render_options_block(option_bullets, None))
            options_rendered = True

        if body:
            blocks.append(f"## {sec_name}\n{body}")

    if not options_rendered and option_bullets:
        blocks.append(_render_options_block(option_bullets, None))

    if fixture_section:
        blocks.append(fixture_section)

    return "\n\n".join(blocks)


__all__ = [
    "OPENAI_CODEX_SECURITY_COMPAT_URL",
    "OPENAI_INSPIRED_RULES",
    "ParsedRuleDoc",
    "RuleDocViolation",
    "parse_rule_doc",
    "render_rule_doc",
    "validate_rule_doc",
]
