"""SK-series skill quality rules (SK004-SK008, SK010-SK012).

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
    | SK011 | Missing negative-exclusion clause (opt-in: recommended)   | info      |
    | SK012 | Sibling positive-trigger overlap (opt-in: recommended)    | info      |
    +-------+-----------------------------------------------------------+-----------+
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from typing import TYPE_CHECKING

from skilllint.frontmatter_delimiters import frontmatter_boundary
from skilllint.models import ValidationIssue
from skilllint.rule_registry import rule_reference, skilllint_rule
from skilllint.source_location import SourceLocation, source_digest

if TYPE_CHECKING:
    from collections.abc import Sequence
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

    ## What it does
    Checks that `description` in `SKILL.md` and agent frontmatter is at least 20
    characters long and does not exceed 1024 characters. Skips skills with
    `disable-model-invocation: true`.

    ## Why is this bad?
    Descriptions shorter than 20 characters give models too little signal to
    decide when to load the skill or agent, while descriptions over 1024
    characters waste catalog context budget and may be truncated.

    ## Example
    ```yaml
    ---
    name: my-skill
    description: Helps with code.
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: my-skill
    description: Use when reviewing Python pull requests for typing, error handling, and test coverage.
    ---
    ```

    ## References
    - [AgentSkills Specification](https://agentskills.io/specification) (1,024-character upper bound; 20-character lower bound is a lint opinion)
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

    ## What it does
    Checks that a `SKILL.md` `description` includes at least one explicit
    activation phrase (`use when`, `use this`, `use on`, `used when`,
    `used by`, `when`, `trigger`, `activate`, `load this`, `load when`, or
    `invoke`). Skips skills with `disable-model-invocation: true`.

    ## Why is this bad?
    Descriptions that only summarize capabilities without stating when to
    activate them make model-driven skill routing unreliable, causing the
    skill to be missed or invoked on unrelated prompts.

    ## Example
    ```yaml
    ---
    name: cli-patterns
    description: Provides patterns for Python CLI argument parsing and output formatting.
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: cli-patterns
    description: Use when building Python CLI tools. Provides patterns for argument parsing and output formatting.
    ---
    ```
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
    registration_only=True,
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk006(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    r"""## SK006 — Skill body exceeds token warning threshold

    ## What it does
    Warns when a `SKILL.md` body exceeds the configured token warning threshold
    (default: 4,400 tokens).

    ## Why is this bad?
    Oversized skill bodies consume context window budget on every activation
    and slow down model responses. Moving detailed examples or reference tables
    into `references/` keeps the primary skill prompt lean.

    ## Example
    Generate a `SKILL.md` whose body exceeds 4,400 tokens:

    ```python
    body = "Detailed reference documentation and workflow steps. " * 700  # > 4,400 tokens
    skill_md = "---\nname: big-skill\ndescription: Use when working with big-skill workflows.\n---\n\n" + body
    ```

    Use instead:

    ```markdown
    ---
    name: big-skill
    description: Use when working with big-skill workflows.
    ---

    Follow the core workflow below, and read `references/api.md` for full endpoint tables.
    ```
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
    registration_only=True,
    # No authority: opinion-catalog.json records this constraint as a lint
    # opinion with no upstream source, so violations must not carry a vendor origin.
)
def check_sk007(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    r"""## SK007 — Skill body exceeds token error threshold

    ## What it does
    Errors when a `SKILL.md` body exceeds the configured hard token error
    threshold (default: 8,800 tokens).

    ## Why is this bad?
    Loading a multi-thousand-token skill body into active context risks
    exhausting the context window and crowds out conversation history and tool
    results.

    ## Example
    Generate a `SKILL.md` whose body exceeds 8,800 tokens:

    ```python
    body = "Multi-domain workflow instructions and embedded examples. " * 1400  # > 8,800 tokens
    skill_md = (
        "---\nname: monolith-skill\ndescription: Use when handling any backend, frontend, or database task.\n---\n\n"
        + body
    )
    ```

    Use instead:

    ```markdown
    ---
    name: backend-skill
    description: Use when handling backend API tasks.
    ---

    Focused instructions for backend APIs; delegate frontend and database work to sibling skills.
    ```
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
    authority={"origin": "agentskills.io", "reference": "/specification#name-field"},
    registration_only=True,
)
def check_sk008(frontmatter: dict[str, object], path: Path, file_type: str) -> list[ValidationIssue]:
    """## SK008 — Skill directory name violates naming convention

    ## What it does
    Checks that the parent directory of `skills/<name>/SKILL.md` uses lowercase
    letters, digits, and single hyphens only, with no leading, trailing, or
    consecutive hyphens, no underscores, and at most 64 characters.

    ## Why is this bad?
    Agent Skills loaders require the skill directory name to match the
    frontmatter `name` identifier convention; uppercase letters, underscores,
    or oversized names cause discovery and cross-platform loading failures.

    ## Example
    ```text
    skills/My_Skill/SKILL.md
    ```

    Use instead:

    ```text
    skills/my-skill/SKILL.md
    ```

    ## References
    - [AgentSkills Specification: Name field](https://agentskills.io/specification#name-field)
    - [Claude Code Skills documentation](https://docs.anthropic.com/en/docs/claude-code/skills)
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

    ## What it does
    Flags top-level Markdown prose paragraphs that wrap mid-sentence at a
    fixed column width (lines of at least 45 characters ending in an
    alphanumeric character and continuing on the next line). Preserves
    two-space hard breaks, trailing URLs, fenced/indented code, GFM tables,
    headings, blockquotes, lists, and HTML blocks.

    ## Why is this bad?
    Hard-wrapped prose breaks Markdown line-break rendering in skill viewers
    that treat newlines as breaks, and produces noisy multi-line diffs when
    a single word is edited.

    ## Example
    ```markdown
    This skill helps you configure deployment pipelines across
    multiple environments without manual intervention.
    ```

    Use instead:

    ```markdown
    This skill helps you configure deployment pipelines across multiple environments without manual intervention.
    ```

    ## References
    - Inspired by [OpenAI Codex Security plugin compatibility check](https://github.com/openai/codex-security/blob/main/.github/scripts/check_plugin_source_compatibility.mts) (opt-in lint opinion; no upstream Agent Skills spec mandate).
    """
    # Normalize only CRLF/CR -> LF to match Path.read_text(encoding="utf-8") and
    # reporting_full._verified_lines (which splits strictly on "\n" and verifies
    # source_digest). Preserve "\f" as a single character so marko's internal
    # "\f" -> "\n" substitution keeps character offsets 1:1 with normalized text.
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    digest = source_digest(normalized)

    boundary = frontmatter_boundary(normalized)
    if normalized.startswith("---") and boundary is None:
        lines = normalized.splitlines()
        is_frontmatter_attempt = any(":" in line and not line.strip().startswith("#") for line in lines[1:5]) or any(
            line.strip() == "---" for line in lines[1:]
        )
        if is_frontmatter_attempt:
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


# ---------------------------------------------------------------------------
# SK011 / SK012 — Multi-skill negative-exclusion and sibling overlap
# ---------------------------------------------------------------------------

# Negative-exclusion clause indicators used by SK011/SK012.
# Source: Lint opinion (opinion-catalog.json) — no upstream spec mandates
# negative-trigger boundaries in skill descriptions.
_NEGATIVE_EXCLUSION_PATTERNS = re.compile(
    r"(?:"
    r"\bdo\s+not\s+(?:use|trigger|invoke|run|call|apply|perform)\b"
    r"|\bdon'?t\s+(?:use|trigger|invoke|run|call|apply|perform)\b"
    r"|\bnever\s+(?:use|trigger|invoke)\b"
    r"|\bavoid\s+(?:using|triggering|invoking|when)\b"
    r"|\bnot\s+(?:intended\s+)?for\b"
    r"|\bnot\s+meant\s+for\b"
    r"|,\s*not\s+[a-z]"
    r"|\binstead\s+of\b"
    r"|\buse\s+[a-z0-9-]+\s+instead\b"
    r"|\buse\s+their\s+own\s+workflows?\b"
    r")",
    re.IGNORECASE,
)

# Boilerplate stopwords stripped when computing positive-trigger Jaccard (SK012).
# Source: Lint opinion (opinion-catalog.json).
_DESCRIPTION_STOPWORDS: frozenset[str] = frozenset({
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "do",
    "does",
    "dont",
    "for",
    "from",
    "if",
    "in",
    "into",
    "is",
    "it",
    "not",
    "of",
    "on",
    "only",
    "or",
    "skill",
    "skills",
    "that",
    "the",
    "this",
    "to",
    "use",
    "used",
    "using",
    "when",
    "with",
    "you",
    "your",
})

# Positive-trigger unigram Jaccard threshold after stripping negative clauses.
# Source: Lint opinion (opinion-catalog.json) — 0.50 separates intentional
# trigger collisions from disambiguated siblings in multi-skill bundles.
_SIBLING_OVERLAP_THRESHOLD: float = 0.50
# Minimum number of active model-invoked skills in a collection before
# cross-skill disambiguation checks (SK011/SK012) apply.
_MIN_COLLECTION_SKILLS = 2

_CLAUSE_SPLIT_RE = re.compile(r"(?:(?<=[.;!])\s+|\s*\n\s*)")
_TAIL_NEGATIVE_RE = re.compile(r"(?:,|;)\s*not\s+[^.;!\n]*", re.IGNORECASE)
_UNIGRAM_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class SkillDescriptionProfile:
    """Normalized skill metadata for cross-skill overlap checks (SK011/SK012)."""

    name: str
    path: Path
    description: str
    disable_model_invocation: bool = False


def strip_negative_clauses(description: str) -> str:
    """Return *description* with negative-exclusion clauses and tails removed."""
    kept: list[str] = []
    for clause in _CLAUSE_SPLIT_RE.split(description.strip()):
        cleaned = _TAIL_NEGATIVE_RE.sub("", clause).strip()
        if not cleaned:
            continue
        match = _NEGATIVE_EXCLUSION_PATTERNS.search(cleaned)
        if match is None:
            kept.append(cleaned)
        else:
            # If the exclusion is preceded by positive text, keep the positive prefix.
            prefix = cleaned[: match.start()].rstrip(" ,;:-").strip()
            # Strip trailing conjunctions like ", but", ", and", "; however"
            prefix = re.sub(r"(?i)\b(?:but|and|however|yet)\s*$", "", prefix).rstrip(" ,;:-").strip()
            if prefix:
                kept.append(prefix)
    return " ".join(kept)


def positive_trigger_unigrams(description: str) -> frozenset[str]:
    """Return stopword-filtered lowercase unigrams from positive trigger clauses."""
    positive_text = strip_negative_clauses(description).lower()
    return frozenset(
        token
        for token in _UNIGRAM_TOKEN_RE.findall(positive_text)
        if token not in _DESCRIPTION_STOPWORDS and len(token) > 1
    )


def positive_trigger_jaccard(desc_a: str, desc_b: str) -> float:
    """Compute Jaccard similarity over positive-trigger unigrams of two descriptions."""
    tokens_a = positive_trigger_unigrams(desc_a)
    tokens_b = positive_trigger_unigrams(desc_b)
    union = tokens_a | tokens_b
    return len(tokens_a & tokens_b) / len(union) if union else 0.0


def _mentions_sibling(description: str, sibling_name: str) -> bool:
    """Return True when *description* explicitly names *sibling_name*."""
    if not sibling_name:
        return False
    pattern = rf"(?<![a-z0-9-]){re.escape(sibling_name)}(?![a-z0-9-])"
    return re.search(pattern, description, re.IGNORECASE) is not None


@skilllint_rule(
    "SK011",
    severity="info",
    category="skill",
    platforms=["agentskills"],
    fixable=False,
    default_enabled=False,
    # No authority: opinion-catalog.json records this heuristic as a lint
    # opinion with no upstream spec, so violations carry no vendor origin.
)
def check_sk011(frontmatter: dict[str, object], path: Path, *, sibling_count: int = 2) -> list[ValidationIssue]:
    """## SK011 — Multi-skill description lacks negative-exclusion guidance

    ## What it does
    Checks that each active model-invoked skill in a multi-skill plugin or
    `skills/` collection includes a negative-exclusion clause (such as
    `"Do not use for ..."` or `"Use <sibling> instead"`) in its `description`.

    ## Why is this bad?
    Without explicit negative boundaries, models struggle to disambiguate
    adjacent skills in the same plugin, leading to routing collisions and
    wrong-skill activations.

    ## Example
    ```yaml
    ---
    name: deploy-staging
    description: Use when deploying services to the staging environment.
    ---
    ```

    Use instead:

    ```yaml
    ---
    name: deploy-staging
    description: Use when deploying services to the staging environment. Do not use for production releases (use deploy-production instead).
    ---
    ```

    ## References
    - Inspired by [OpenAI Codex Security](https://github.com/openai/codex-security) multi-skill plugin conventions (opt-in lint opinion; no upstream Agent Skills spec mandate).
    """
    if sibling_count < _MIN_COLLECTION_SKILLS:
        return []
    if frontmatter.get("disable-model-invocation") is True:
        return []
    desc_val = frontmatter.get("description")
    if not isinstance(desc_val, str) or not desc_val.strip():
        return []
    if _NEGATIVE_EXCLUSION_PATTERNS.search(desc_val) is not None:
        return []
    return [
        ValidationIssue(
            field="description",
            severity="info",
            message=(
                "Skill in a multi-skill collection lacks a negative-exclusion clause (e.g., 'Do not use for ...')"
            ),
            code="SK011",
            source_location=SourceLocation(path=path),
            docs_url=rule_reference("SK011"),
            suggestion=(
                "Add explicit negative boundaries ('Do not use for ...' / 'Use <sibling> instead') "
                "to prevent routing collisions across sibling skills"
            ),
        )
    ]


@skilllint_rule(
    "SK012",
    severity="info",
    category="skill",
    platforms=["agentskills"],
    fixable=False,
    default_enabled=False,
    # No authority: opinion-catalog.json records this heuristic as a lint
    # opinion with no upstream spec, so violations carry no vendor origin.
)
def check_sk012(
    profiles: Sequence[SkillDescriptionProfile], *, threshold: float = _SIBLING_OVERLAP_THRESHOLD
) -> dict[Path, list[ValidationIssue]]:
    """## SK012 — Sibling skills share high positive-trigger overlap

    ## What it does
    Compares active model-invoked skills in a plugin or `skills/` collection
    pairwise and flags pairs whose positive-trigger descriptions reach at
    least `0.50` unigram Jaccard similarity (after stripping negative-exclusion
    clauses) without mutually naming each other.

    ## Why is this bad?
    High positive-trigger overlap between sibling skills causes ambiguous
    model routing even when generic negative exclusions are present, unless
    each skill explicitly differentiates its scope and names its sibling.

    ## Example
    ```yaml
    # skills/deploy-a/SKILL.md
    description: Use when deploying Kubernetes services and Helm charts to clusters. Do not use for databases.
    # skills/deploy-b/SKILL.md
    description: Use when deploying Kubernetes services and Helm charts to namespaces. Do not use for databases.
    ```

    Use instead:

    ```yaml
    # skills/deploy-a/SKILL.md
    description: Use when provisioning Kubernetes clusters. Do not use for namespace rollouts (use deploy-b instead).
    # skills/deploy-b/SKILL.md
    description: Use when rolling out Helm charts to existing namespaces. Do not use for cluster provisioning (use deploy-a instead).
    ```

    ## References
    - Inspired by [OpenAI Codex Security](https://github.com/openai/codex-security) multi-skill plugin conventions (opt-in lint opinion; no upstream Agent Skills spec mandate).
    """
    active = [profile for profile in profiles if not profile.disable_model_invocation and profile.description.strip()]
    if len(active) < _MIN_COLLECTION_SKILLS:
        return {}

    tokens_by_path = {profile.path: positive_trigger_unigrams(profile.description) for profile in active}
    issues_by_path: dict[Path, list[ValidationIssue]] = {}

    for prof_a, prof_b in combinations(active, 2):
        tokens_a = tokens_by_path[prof_a.path]
        tokens_b = tokens_by_path[prof_b.path]
        union = tokens_a | tokens_b
        if not union:
            continue
        score = len(tokens_a & tokens_b) / len(union)
        if score < threshold:
            continue
        if _mentions_sibling(prof_a.description, prof_b.name) and _mentions_sibling(prof_b.description, prof_a.name):
            continue

        for target, sibling in ((prof_a, prof_b), (prof_b, prof_a)):
            issues_by_path.setdefault(target.path, []).append(
                ValidationIssue(
                    field="description",
                    severity="info",
                    message=(
                        f"Skill '{target.name}' shares high positive-trigger overlap with sibling "
                        f"'{sibling.name}' (Jaccard {score:.2f} >= {threshold:.2f}) without mutual disambiguation"
                    ),
                    code="SK012",
                    source_location=SourceLocation(path=target.path),
                    docs_url=rule_reference("SK012"),
                    suggestion=(
                        f"Differentiate positive trigger keywords from '{sibling.name}' and cross-reference "
                        f"both skills explicitly to clarify routing boundaries"
                    ),
                )
            )
    return issues_by_path


__all__ = [
    "SkillDescriptionProfile",
    "check_sk004",
    "check_sk005",
    "check_sk006",
    "check_sk007",
    "check_sk008",
    "check_sk010",
    "check_sk011",
    "check_sk012",
    "positive_trigger_jaccard",
    "positive_trigger_unigrams",
    "strip_negative_clauses",
]
