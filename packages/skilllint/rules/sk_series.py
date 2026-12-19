"""SK-series skill quality rules (SK004-SK008, SK010).

Functions receive the parsed frontmatter dict, the file path, and
additional keyword arguments as needed.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | SK004 | Description too short or exceeds recommended length       | warning   |
    | SK005 | Description missing trigger phrases                       | warning   |
    | SK006 | Skill body exceeds token warning threshold                | warning   |
    | SK007 | Skill body exceeds token error threshold (must split)     | error     |
    | SK008 | Skill directory name violates naming convention           | error     |
    | SK010 | Prose is hard-wrapped mid-sentence (opt-in: recommended)  | warning   |
    +-------+-----------------------------------------------------------+-----------+
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

from skilllint.frontmatter_delimiters import frontmatter_boundary
from skilllint.models import ValidationIssue
from skilllint.rule_registry import rule_reference, skilllint_rule
from skilllint.source_location import SourceLocation, source_digest

if TYPE_CHECKING:
    from pathlib import Path

    from marko import Markdown
    from marko.block import Paragraph

# ---------------------------------------------------------------------------
# Spec sources
# ---------------------------------------------------------------------------

_SKILLS_SPEC_URL = "https://docs.anthropic.com/en/docs/claude-code/skills"
# Name pattern: lowercase alphanumeric with hyphens, no leading/trailing/consecutive hyphens.
# Source: skills.md — "Lowercase letters, numbers, and hyphens only (max 64 characters)"
_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# Directory naming pattern: same constraints as skill name.
# Source: agentskills.io skill directory convention.
_DIR_CONVENTION_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


# ---------------------------------------------------------------------------
# SK004 — Description too short or exceeds recommended length
# ---------------------------------------------------------------------------

# Minimum length for description field.
# Source: Lint opinion — no upstream spec mandates a 20-char minimum.
# (Distinct from _spec_constants.MIN_DESCRIPTION_LENGTH = 1, which is
# the agentskills.io absolute minimum used by FM-series existence checks.)
_MIN_DESCRIPTION_LENGTH = 20


@skilllint_rule(
    "SK004",
    severity="warning",
    category="skill",
    platforms=["agentskills"],
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk004(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    """## SK004 — Description too short or exceeds recommended length

    For SKILL and AGENT files, the `description` must be at least
    20 characters long. Descriptions shorter than this provide insufficient
    context for Claude Code to determine when to load the skill. Descriptions
    longer than the recommended 1024 characters may be truncated or reduce
    context efficiency.

    **Source:** Lint opinion (no upstream spec).

    **Source:** `frontmatter_core.RECOMMENDED_DESCRIPTION_LENGTH` = 1024.

    **Fix:** Write a concise, informative description between 20 and 1024
    characters. Front-load the most important information. Run
    `/plugin-creator:write-frontmatter-description` to generate an optimized
    description with proper length and trigger phrases.

    Returns:
        List of warning issues for length violations; empty when the
        description is absent, not a string, or within the allowed range.

    <!-- examples: SK004 -->
    """
    from skilllint.frontmatter_core import RECOMMENDED_DESCRIPTION_LENGTH  # noqa: PLC0415

    if file_type not in {"skill", "agent"}:
        return []

    if file_type == "skill" and frontmatter.get("disable-model-invocation") is True:
        # Model-driven activation is opted out (client-implementation guide:
        # a `disable-model-invocation: true` skill is hidden from the catalog
        # and never model-selected), so description-quality lint opinions
        # aimed at activation matching no longer apply. `disable-model-invocation`
        # is a SkillFrontmatter-only field (frontmatter_core.py has no such
        # field on AgentFrontmatter), so this only applies to file_type=="skill".
        # `is True` (not truthy) so a malformed non-bool value (e.g. a quoted
        # YAML string "false") never masks a real SK004 warning.
        return []

    desc_val = frontmatter.get("description")
    if not isinstance(desc_val, str):
        return []

    issues: list[ValidationIssue] = []
    desc_len = len(desc_val)

    if desc_len < _MIN_DESCRIPTION_LENGTH:
        issues.append(
            ValidationIssue(
                field="description",
                severity="warning",
                message=f"Description too short (minimum {_MIN_DESCRIPTION_LENGTH} characters, got {desc_len})",
                code="SK004",
                docs_url=rule_reference("SK004"),
                suggestion="Run /plugin-creator:write-frontmatter-description to generate an optimized description",
            )
        )
    elif desc_len > RECOMMENDED_DESCRIPTION_LENGTH:
        issues.append(
            ValidationIssue(
                field="description",
                severity="warning",
                message=f"Exceeds recommended length of {RECOMMENDED_DESCRIPTION_LENGTH} characters (got {desc_len})",
                code="SK004",
                docs_url=rule_reference("SK004"),
                suggestion=f"Front-load critical information in first {RECOMMENDED_DESCRIPTION_LENGTH} characters. Run /plugin-creator:write-frontmatter-description to generate an optimized description",
            )
        )

    return issues


# ---------------------------------------------------------------------------
# SK005 — Description missing trigger phrases
# ---------------------------------------------------------------------------

# Trigger phrases for skill auto-loading.
# Source: Lint opinion — no vendor spec lists required trigger phrases.
# Quality heuristic for skill discoverability.
_REQUIRED_TRIGGER_PHRASES = [
    "use when",
    "use this",
    "use on",
    "used when",
    "used by",
    "when ",
    "trigger",
    "activate",
    "load this",
    "load when",
    "invoke",
]


@skilllint_rule(
    "SK005",
    severity="warning",
    category="skill",
    platforms=["agentskills"],
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk005(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    """## SK005 — Description missing trigger phrases

    Skill descriptions should include a trigger phrase that tells Claude Code
    when to load the skill. Without trigger phrases, the skill may not be
    activated at the right moment in a conversation.

    Required trigger phrases (at least one must appear):
    `use when`, `use this`, `use on`, `used when`, `used by`, `when`,
    `trigger`, `activate`, `load this`, `load when`, `invoke`.

    **Source:** Lint opinion (no upstream spec).

    **Fix:** Add a trigger phrase to the description:

    ```yaml
    description: "Use when building Python CLI tools. Provides patterns for
      argument parsing, output formatting, and error handling."
    ```

    Run `/plugin-creator:write-frontmatter-description` to generate a
    compliant description automatically.

    Returns:
        List containing one warning when no trigger phrase is found in a
        SKILL file's description; empty otherwise.

    <!-- examples: SK005 -->
    """
    if file_type != "skill":
        return []

    if frontmatter.get("disable-model-invocation") is True:
        # Model-driven activation is opted out; trigger-phrase quality in
        # the description is irrelevant for a skill that is never
        # model-selected. `is True` (not truthy) so a malformed non-bool
        # value (e.g. a quoted YAML string "false") never masks a real
        # SK005 warning.
        return []

    desc_val = frontmatter.get("description")
    if not isinstance(desc_val, str):
        return []

    desc_lower = desc_val.lower()
    if any(phrase in desc_lower for phrase in _REQUIRED_TRIGGER_PHRASES):
        return []

    return [
        ValidationIssue(
            field="description",
            severity="warning",
            message="Description missing trigger phrases",
            code="SK005",
            docs_url=rule_reference("SK005"),
            suggestion=f"Required trigger phrases: {', '.join(_REQUIRED_TRIGGER_PHRASES)}. Run /plugin-creator:write-frontmatter-description to generate a compliant description",
        )
    ]


# ---------------------------------------------------------------------------
# SK006 — Token count exceeds warning threshold
# ---------------------------------------------------------------------------


@skilllint_rule(
    "SK006",
    severity="warning",
    category="skill",
    platforms=["agentskills"],
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk006(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    """## SK006 — Skill body exceeds token warning threshold

    The skill body is larger than Anthropic's official skills. Skills with
    very large bodies increase context consumption and may slow response
    times. Consider splitting the skill or moving content to `references/`.

    **Source:** `token_counter.TOKEN_WARNING_THRESHOLD` — sourced from
    `skilllint.token_counter` module.

    **Fix:** Review whether the content can be moved to `references/` or
    whether the skill covers multiple domains that could be separated into
    distinct skills.

    Returns:
        Always an empty list. SK006 is emitted by `ComplexityValidator` in
        `validators/content.py` after computing the body token count; this
        function exists for rule metadata registration only.

    <!-- examples: SK006 -->
    """
    return []


# ---------------------------------------------------------------------------
# SK007 — Token count exceeds error threshold (must split)
# ---------------------------------------------------------------------------


@skilllint_rule(
    "SK007",
    severity="error",
    category="skill",
    platforms=["agentskills"],
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk007(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    """## SK007 — Skill body exceeds token error threshold

    The skill body has grown so large that it exceeds the hard token limit.
    At this size, loading the skill risks hitting context-window limits and
    the skill must be split into multiple smaller skills.

    **Source:** `token_counter.TOKEN_ERROR_THRESHOLD` — sourced from
    `skilllint.token_counter` module.

    **Fix:** Run `/plugin-creator:refactor-skill` to split the skill into
    multiple smaller, focused skills.

    Returns:
        Always an empty list. SK007 is emitted by `ComplexityValidator` in
        `validators/content.py` after computing the body token count; this
        function exists for rule metadata registration only.

    <!-- examples: SK007 -->
    """
    return []


# ---------------------------------------------------------------------------
# SK008 — Skill directory name violates naming convention
# ---------------------------------------------------------------------------


@skilllint_rule(
    "SK008",
    severity="error",
    category="skill",
    platforms=["agentskills"],
    authority={"origin": "anthropic.com", "reference": _SKILLS_SPEC_URL},
)
def check_sk008(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    """## SK008 — Skill directory name violates naming convention

    The directory containing `SKILL.md` must follow the same naming
    convention as the `name` field: lowercase letters, digits, and hyphens
    only; no leading, trailing, or consecutive hyphens; no underscores;
    maximum 64 characters.

    **Source:** https://agentskills.io/specification.md — the spec applies
    the same 64-character limit to both the frontmatter ``name`` field and
    the skill directory name (``_spec_constants.MAX_NAME_LENGTH = 64``).

    **Fix:** Rename the skill directory to follow the convention:

    ```bash
    # Before
    skills/My_Skill/SKILL.md

    # After
    skills/my-skill/SKILL.md
    ```

    Returns:
        Always an empty list. SK008 is emitted by
        `validators/frontmatter.py::_check_skill_directory_name` after inspecting
        the filesystem path; this
        function exists for rule metadata registration only.

    <!-- examples: SK008 -->
    """
    return []


# ---------------------------------------------------------------------------
# SK010 — Prose is hard-wrapped mid-sentence (opt-in; preset: recommended)
# ---------------------------------------------------------------------------

# Empirical minimum line length for SK010 prose wrapping checks: lines shorter
# than 45 characters across 2,599 real-world plugin markdown files were mostly
# emoji checklists, admonition fences, and arrow transition labels rather than
# hard-wrapped paragraphs.
_SK010_MIN_LINE_LENGTH: int = 45
# Structural line prefixes that mark non-prose Markdown constructs.
_PROSE_BLOCK_PREFIX_PATTERN: str = r"^(?:[#>|]|<!--|::|```|~~~)"
# Wrapped prose lines end in ASCII alphanumeric characters (excluding sentence
# punctuation and list/code punctuation) and continue with prose/code/paren text.
_SK010_LINE_END_PATTERN: str = r"[A-Za-z0-9]$"
_SK010_FOLLOWING_START_PATTERN: str = r"^[A-Za-z0-9`(]"

_PROSE_BLOCK_PREFIX_RE = re.compile(_PROSE_BLOCK_PREFIX_PATTERN)
_SK010_LINE_END_RE = re.compile(_SK010_LINE_END_PATTERN)
_SK010_FOLLOWING_START_RE = re.compile(_SK010_FOLLOWING_START_PATTERN)
_SK010_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_SK010_NUMBERED_CODE_RE = re.compile(r"^\s*\d+\s+")
_SK010_TRAILING_URL_RE = re.compile(r"https?://\S+$")


@lru_cache(maxsize=1)
def _marko_gfm_parser() -> tuple[Markdown, type[Paragraph]]:
    """Lazily construct the GFM parser so importing rules pays no marko cost."""
    import marko  # noqa: PLC0415
    from marko.block import Paragraph as MarkoParagraph  # noqa: PLC0415

    return marko.Markdown(extensions=["gfm"]), MarkoParagraph


def _is_sk010_wrapped_pair(curr: str, nxt: str) -> bool:
    """Return True when consecutive lines inside a Paragraph form a mid-sentence wrap."""
    if curr.endswith(("  ", "\\")) or len(curr.rstrip()) < _SK010_MIN_LINE_LENGTH:
        return False
    stripped_curr = curr.strip()
    nxt_stripped = nxt.lstrip()
    if (
        _SK010_TRAILING_URL_RE.search(stripped_curr)
        or not _SK010_LINE_END_RE.search(stripped_curr)
        or not _SK010_FOLLOWING_START_RE.search(nxt_stripped)
    ):
        return False
    if (
        curr.startswith(("    ", "\t"))
        or nxt.startswith(("    ", "\t"))
        or _PROSE_BLOCK_PREFIX_RE.match(stripped_curr)
        or _PROSE_BLOCK_PREFIX_RE.match(nxt_stripped)
    ):
        return False
    return not (_SK010_LIST_ITEM_RE.match(nxt) or _SK010_NUMBERED_CODE_RE.match(nxt))


def _sk010_paragraph_issues(
    child: Paragraph, normalized: str, path: Path, issue_field: str, digest: str
) -> list[ValidationIssue]:
    span = getattr(child, "source_span", None)
    if span is None:
        return []
    para_start, para_end = span
    raw_lines = normalized[para_start:para_end].split("\n")
    if raw_lines and not raw_lines[-1]:
        raw_lines.pop()
    if len(raw_lines) <= 1:
        return []

    issues: list[ValidationIssue] = []
    line_offset = para_start
    for idx in range(len(raw_lines) - 1):
        curr = raw_lines[idx]
        nxt = raw_lines[idx + 1]
        if _is_sk010_wrapped_pair(curr, nxt):
            issues.append(
                ValidationIssue(
                    field=issue_field,
                    severity="warning",
                    message="Prose is hard-wrapped mid-sentence; use a natural Markdown line",
                    code="SK010",
                    docs_url=rule_reference("SK010"),
                    suggestion="Join mid-sentence line wraps onto one Markdown line",
                    source_location=SourceLocation.from_offsets(
                        path, normalized, line_offset, line_offset + len(curr.rstrip()), digest=digest
                    ),
                )
            )
        line_offset += len(curr) + 1
    return issues


@skilllint_rule(
    "SK010",
    severity="warning",
    category="skill",
    platforms=["agentskills"],
    fixable=False,
    default_enabled=False,
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk010(content: str, path: Path, *, field: str | None = None) -> list[ValidationIssue]:
    """## SK010 — Prose is hard-wrapped mid-sentence

    Top-level Markdown prose paragraphs should flow naturally on one line
    instead of breaking mid-sentence at a fixed column width. Hard-wrapped
    prose splits sentences across lines, producing noisy diffs and uneven
    rendering across skill viewers.

    **Default:** Off (`default_enabled=False`). Enable with `--preset recommended`
    or set `"preset": "recommended"` / `"enable": ["SK010"]` in `.skilllint.json`.

    **Source:** Lint opinion (no upstream spec).

    **Fix:** Join mid-sentence wrapped lines onto a single natural Markdown line.
    Explicit two-space hard breaks (`  `), trailing URLs, fenced/indented code,
    GFM tables, headings, blockquotes, lists, and HTML blocks are preserved.

    Returns:
        List of warning issues with ``SourceLocation`` coordinates for each
        mid-sentence wrapped line in top-level prose paragraphs.

    <!-- examples: SK010 -->
    """
    # Normalize only CRLF/CR -> LF to match Path.read_text(encoding="utf-8") and
    # reporting_full._verified_lines (which splits strictly on "\n" and verifies
    # source_digest). Preserve "\f" as a single character so marko's internal
    # "\f" -> "\n" substitution keeps character offsets 1:1 with normalized text.
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    digest = source_digest(normalized)

    boundary = frontmatter_boundary(normalized)
    if normalized.startswith("---") and boundary is None:
        return []
    masked = (
        re.sub(r"[^\n]", " ", normalized[: boundary.body_start]) + normalized[boundary.body_start :]
        if boundary is not None
        else normalized
    )

    parser, paragraph_cls = _marko_gfm_parser()
    doc = parser.parse(masked)
    issue_field = field if field is not None else path.name
    issues: list[ValidationIssue] = []
    for child in doc.children:
        if isinstance(child, paragraph_cls):
            issues.extend(_sk010_paragraph_issues(child, normalized, path, issue_field, digest))
    return issues


__all__ = ["check_sk004", "check_sk005", "check_sk006", "check_sk007", "check_sk008", "check_sk010"]
