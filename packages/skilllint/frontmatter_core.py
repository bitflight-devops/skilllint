"""Shared frontmatter validation core — Pydantic models, extraction, normalization.

This module is a plain library module (not a PEP 723 standalone script).
It is importable by sibling PEP 723 scripts via sys.path insertion:

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from frontmatter_core import SkillFrontmatter, ...

Design constraints (SOLID, DRY):
  - Single Responsibility: validation schema only — no CLI, no YAML I/O, no plugin.json logic.
  - Open/Closed: add a new file type by adding a new Pydantic model and one entry in
    get_frontmatter_model(). No existing code changes.
  - Liskov Substitution: all frontmatter models are Pydantic BaseModel subclasses;
    callers that receive `type[BaseModel]` from get_frontmatter_model() can call
    .model_validate() and .model_dump() uniformly.
  - Interface Segregation: lean exports — models, helpers, constants only.
  - Dependency Inversion: both validate_frontmatter.py and plugin_validator.py depend on
    this module, not on each other.

Public API:
  Constants:
    FRONTMATTER_EXEMPT_FILENAMES -- well-known markdown files that do not carry capability frontmatter
    RECOMMENDED_DESCRIPTION_LENGTH -- warn when description exceeds this many characters

  Pydantic models:
    SkillFrontmatter    -- validates SKILL.md frontmatter
    CommandFrontmatter  -- validates commands/*.md frontmatter
    AgentFrontmatter    -- validates agents/*.md frontmatter

  Functions:
    extract_frontmatter    -- parse the YAML frontmatter block out of file content
    get_frontmatter_model  -- map a file-type string to a Pydantic model class
    fix_skill_name_field   -- add/correct the 'name' field to match directory name
    normalize_agent_skills_value -- expose Claude Code's runtime skills list
    normalize_tools_value  -- parse a tools-declaring field value into a list of names

Dependencies (provided by callers' PEP 723 environments):
  pydantic>=2.0.0
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FieldSerializationInfo,
    JsonValue,
    SkipValidation,
    StrictStr,
    field_serializer,
    field_validator,
)

from skilllint.limits import DESCRIPTION_MAX_LENGTH

if TYPE_CHECKING:
    from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# agentskills.io/specification.md: description Required=Yes, max 1024 chars, non-empty.
# Both names alias skilllint.limits.DESCRIPTION_MAX_LENGTH rather than repeating
# the literal: independent copies drift, and the provenance registry locates the
# claim at the canonical constant.
MAX_DESCRIPTION_LENGTH: int = DESCRIPTION_MAX_LENGTH
"""Maximum allowed length for a skill description (agentskills.io spec)."""

RECOMMENDED_DESCRIPTION_LENGTH: int = DESCRIPTION_MAX_LENGTH
"""Warn when a description exceeds this many characters."""

# Well-known markdown files are documentation/instruction surfaces rather than
# capability definitions and therefore do not require capability frontmatter.
FRONTMATTER_EXEMPT_FILENAMES: frozenset[str] = frozenset({
    "AGENT.md",
    "AGENTS.md",
    "GEMINI.md",
    "CLAUDE.md",
    "README.md",
})
"""Case-sensitive filenames exempt from capability frontmatter requirements."""

_SKILL_DIR_NAME_PATTERN: re.Pattern[str] = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
"""Pattern for valid skill directory names (and 'name' field values).

Rules (per agentskills.io/specification and init_skill.py):
- Lowercase letters, digits, and hyphens only (a-z, 0-9, -)
- May start with a digit or letter
- Must not start or end with a hyphen
- Must not contain consecutive hyphens (--)
"""

# ECMAScript 2026 WhiteSpace + LineTerminator code points used by
# String.prototype.trim(). Python's str.strip() differs at U+001C-U+001F,
# U+0085, and U+FEFF, so spelling out the JS set preserves loader parity.
# Source: https://tc39.es/ecma262/#sec-string.prototype.trim
_ECMASCRIPT_TRIM_CHARS = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


# ---------------------------------------------------------------------------
# Pydantic frontmatter models
# ---------------------------------------------------------------------------


class SkillFrontmatter(BaseModel):
    """Pydantic model for SKILL.md frontmatter validation.

    Source: .claude/skills/claude-skills-overview-2026/SKILL.md lines 52-67
    """

    model_config = ConfigDict(extra="allow")

    name: str | None = Field(None, max_length=64, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    # agentskills.io/specification.md: description Required=Yes, max 1024 chars, non-empty
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_LENGTH)
    argument_hint: str | None = Field(None, alias="argument-hint")
    allowed_tools: str | None = Field(None, alias="allowed-tools")
    model: str | None = None
    # No `skills` field: the agentskills.io specification defines exactly six
    # SKILL.md properties (name, description, license, compatibility,
    # metadata, allowed-tools) and `skills` is not among them -- it is
    # documented only as subagent frontmatter (sub-agents.md). FM008 was
    # deleted in #105 for asserting a `skills` shape on SKILL.md for the same
    # reason. `model_config.extra = "allow"` still captures an authored
    # `skills:` key untouched, with no CSV coercion of a YAML list -- the
    # same silent-mutation concern #147 fixed on the agent side (#151).
    context: Literal["fork"] | None = None
    agent: str | None = None
    user_invocable: bool | None = Field(None, alias="user-invocable")
    disable_model_invocation: bool | None = Field(None, alias="disable-model-invocation")
    hooks: dict[str, Any] | None = None

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def normalize_comma_separated(cls, v: object) -> str | None:
        """Convert YAML arrays to comma-separated strings.

        Returns:
            Normalized comma-separated string or None.
        """
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return v if isinstance(v, str) else None

    @field_validator("description", mode="before")
    @classmethod
    def normalize_single_line(cls, v: object) -> object:
        """Collapse multiline descriptions to single line.

        Returns:
            Normalized single-line string, or the original value unchanged
            (Pydantic enforces the required str constraint after this runs).
        """
        if isinstance(v, str) and "\n" in v:
            return " ".join(v.split())
        return v


class ClaudeSkillFrontmatter(BaseModel):
    """Claude Code's local skill metadata, distinct from AgentSkills packaging.

    Source: https://code.claude.com/docs/en/skills.md#frontmatter-reference
    All fields are optional. Unknown keys are ignored by Claude Code; the
    profile's rules can suggest an exact supported spelling without forbidding
    arbitrary extra data or applying the stricter upload/packaging schema.
    """

    model_config = ConfigDict(extra="allow")

    name: StrictStr | None = None
    description: StrictStr | None = None
    when_to_use: StrictStr | None = None
    argument_hint: StrictStr | None = Field(None, alias="argument-hint")
    arguments: StrictStr | list[StrictStr] | None = None
    disable_model_invocation: bool | None = Field(None, alias="disable-model-invocation")
    user_invocable: bool | None = Field(None, alias="user-invocable")
    allowed_tools: StrictStr | list[StrictStr] | None = Field(None, alias="allowed-tools")
    disallowed_tools: StrictStr | list[StrictStr] | None = Field(None, alias="disallowed-tools")
    model: StrictStr | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    context: Literal["fork"] | None = None
    agent: StrictStr | None = None
    background: bool | None = None
    hooks: dict[str, JsonValue] | None = None
    paths: StrictStr | list[StrictStr] | None = None
    shell: Literal["bash", "powershell"] | None = None
    # Free-form YAML data: only the outer mapping shape is a Claude contract.
    metadata: dict[object, object] | None = None
    license: StrictStr | None = None
    compatibility: StrictStr | None = Field(None, max_length=500)


class CommandFrontmatter(BaseModel):
    """Pydantic model for commands/*.md frontmatter validation."""

    model_config = ConfigDict(extra="allow")

    description: str
    argument_hint: str | None = Field(None, alias="argument-hint")
    allowed_tools: str | None = Field(None, alias="allowed-tools")
    model: str | None = None
    context: Literal["fork"] | None = None
    agent: str | None = None
    hooks: dict[str, Any] | None = None

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def normalize_comma_separated(cls, v: object) -> str | None:
        """Convert YAML arrays to comma-separated strings.

        Returns:
            Normalized comma-separated string or None.
        """
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return v if isinstance(v, str) else None

    @field_validator("description", mode="before")
    @classmethod
    def normalize_single_line(cls, v: object) -> str | None:
        """Collapse multiline descriptions to single line.

        Returns:
            Normalized single-line string or None.
        """
        if isinstance(v, str) and "\n" in v:
            return " ".join(v.split())
        return v if isinstance(v, str) else None


class AgentFrontmatter(BaseModel):
    """Pydantic model for agents/*.md frontmatter validation.

    Sources:
    - https://code.claude.com/docs/en/sub-agents
    - https://www.npmjs.com/package/@anthropic-ai/claude-code/v/2.1.251

    Field names use snake_case with camelCase aliases to match the official
    Claude Code agent schema (disallowedTools, permissionMode, maxTurns,
    mcpServers).  populate_by_name=True allows both Python attribute access
    via snake_case and YAML deserialization via camelCase aliases.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    name: str = Field(max_length=64, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    description: str
    tools: str | None = None
    disallowed_tools: str | None = Field(None, alias="disallowedTools")
    model: Literal["sonnet", "opus", "haiku", "inherit"] | None = None
    permission_mode: Literal["default", "acceptEdits", "dontAsk", "bypassPermissions", "plan"] | None = Field(
        None, alias="permissionMode"
    )
    max_turns: int | None = Field(None, alias="maxTurns")
    # Claude Code's filesystem-agent loader accepts the raw YAML value here,
    # then normalizes strings and the string members of lists at consumption
    # time. Keep that authored value untouched so model_dump() and --fix retain
    # scalar-vs-sequence shape; normalized_skills exposes the loader's view.
    #
    # JsonValue (not a hand-rolled recursive alias) because Pydantic cannot
    # build a schema for an implicit recursive TypeAlias used as a model
    # field under `from __future__ import annotations` -- it raises
    # RecursionError at class-definition time. pydantic.JsonValue is
    # Pydantic's own fast-pathed equivalent; rules/hk_series.py uses the same
    # type for hook-config annotations, though only as a TYPE_CHECKING-only
    # function-signature annotation, not a live Pydantic model field.
    #
    # SkipValidation because a YAML author can write a scalar ruamel.yaml
    # resolves to a type JsonValue rejects (e.g. an unquoted date), and
    # normalize_agent_skills_value already classifies any non-str/non-list
    # value as unsupported (AG003 warns) -- JsonValue's runtime validation
    # would instead hard-fail with an uninformative FM005 before AG003 ever
    # runs. The field_serializer bypasses a Pydantic serializer warning that
    # SkipValidation's schema/runtime-value mismatch would otherwise emit for
    # exactly that case; dump behavior (the value passed through unchanged)
    # is identical without it.
    skills: SkipValidation[JsonValue] = None
    mcp_servers: list[Any] | dict[str, Any] | None = Field(None, alias="mcpServers")
    hooks: dict[str, Any] | None = None
    memory: Literal["user", "project", "local"] | None = None
    background: bool | None = None
    isolation: Literal["worktree"] | None = None
    color: str | None = None

    @field_serializer("skills")
    def _serialize_skills(self, value: JsonValue, _info: FieldSerializationInfo) -> object:
        """Pass ``skills`` through unchanged; see the field's SkipValidation comment.

        Returns:
            The unchanged input value, typed ``object`` rather than
            ``JsonValue``: a ``JsonValue``-typed return makes Pydantic
            re-validate the returned value against the same tagged union
            that ``SkipValidation`` was declared to bypass on input,
            re-emitting the serializer warning ``SkipValidation`` exists to
            avoid. Nothing else reads this method's static return type.
        """
        return value

    @property
    def normalized_skills(self) -> list[str]:
        """Claude Code loader-normalized view of the authored ``skills`` value."""
        return normalize_agent_skills_value(self.skills)

    @field_validator("tools", "disallowed_tools", mode="before")
    @classmethod
    def normalize_comma_separated(cls, v: object) -> str | None:
        """Convert YAML arrays to comma-separated strings.

        Returns:
            Normalized comma-separated string or None.
        """
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return v if isinstance(v, str) else None

    @field_validator("description", mode="before")
    @classmethod
    def normalize_single_line(cls, v: object) -> str | None:
        """Collapse multiline descriptions to single line.

        Returns:
            Normalized single-line string or None.
        """
        if isinstance(v, str) and "\n" in v:
            return " ".join(v.split())
        return v if isinstance(v, str) else None


# ---------------------------------------------------------------------------
# Registry (Open/Closed extension point)
# ---------------------------------------------------------------------------

#: Maps file-type string values to their Pydantic model class.
#: To add a new file type: append one entry here and create its model class above.
#: No other code changes required.
_MODEL_REGISTRY: dict[str, type[SkillFrontmatter | CommandFrontmatter | AgentFrontmatter]] = {
    "skill": SkillFrontmatter,
    "command": CommandFrontmatter,
    "agent": AgentFrontmatter,
}


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------


def extract_frontmatter(content: str) -> tuple[str | None, int, int]:
    """Extract the YAML frontmatter block from markdown file content.

    Args:
        content: Full file content, potentially starting with '---'.

    Returns:
        Tuple of (frontmatter_text, start_line, end_line).
        Returns (None, 0, 0) if no valid frontmatter block is found.
    """
    if not content.startswith("---"):
        return None, 0, 0

    end_match = re.search(r"\n---\s*\n", content[3:])
    if not end_match:
        return None, 0, 0

    frontmatter_text = content[4 : end_match.start() + 3]
    start_line = 1
    end_line = frontmatter_text.count("\n") + 2

    return frontmatter_text, start_line, end_line


def get_frontmatter_model(
    file_type_value: str,
) -> type[SkillFrontmatter | CommandFrontmatter | AgentFrontmatter] | None:
    """Return the Pydantic model class for a given file-type string.

    Args:
        file_type_value: String value of the file type, e.g. 'skill', 'command', 'agent'.
            Accepts StrEnum values directly since StrEnum.__str__ returns the value.

    Returns:
        Pydantic model class, or None if the type has no registered model.

    Example:
        model_class = get_frontmatter_model(file_type.value)
        if model_class:
            validated = model_class.model_validate(data)
    """
    return _MODEL_REGISTRY.get(str(file_type_value))


def fix_skill_name_field(normalized_dict: dict[str, Any], file_path: Path, fixes: list[str]) -> dict[str, Any]:
    """Add or correct the 'name' field to match the skill's parent directory name.

    The 'name' field must equal the directory name containing SKILL.md.
    - If absent: derived from the directory name and prepended.
    - If present but wrong: corrected in-place.
    - If the directory name does not match the required pattern: no change.

    Args:
        normalized_dict: Current frontmatter key/value pairs.
        file_path: Path to the SKILL.md file.
        fixes: Mutable list of fix descriptions; this function appends to it.

    Returns:
        Updated normalized_dict (may be a new dict if 'name' was inserted).
    """
    dir_name = file_path.parent.name
    if not _SKILL_DIR_NAME_PATTERN.match(dir_name):
        return normalized_dict

    current_name = normalized_dict.get("name")
    if current_name is None:
        fixes.append(f"Added 'name' field '{dir_name}' derived from directory name")
        return {"name": dir_name, **normalized_dict}

    if current_name != dir_name:
        fixes.append(f"Corrected 'name' field from '{current_name}' to '{dir_name}' to match directory name")
        normalized_dict["name"] = dir_name

    return normalized_dict


def _split_agent_skills(values: list[str]) -> list[str]:
    """Apply Claude Code's comma/space splitter to pre-filtered strings.

    The runtime protects separators between an opening and closing
    parenthesis with a single boolean flag (rather than nesting depth). Only a
    literal ASCII space and comma split entries; trimming happens whenever a
    token is emitted.

    Returns:
        Split and trimmed tokens in authored order, including duplicates.
    """
    normalized: list[str] = []
    for value in values:
        if not value:
            continue
        token = ""
        inside_parentheses = False
        for character in value:
            if character == "(":
                inside_parentheses = True
            elif character == ")":
                inside_parentheses = False

            if character not in {",", " "} or inside_parentheses:
                token += character
                continue

            stripped = token.strip(_ECMASCRIPT_TRIM_CHARS)
            if stripped:
                normalized.append(stripped)
            if character == "," or stripped:
                token = ""
        stripped = token.strip(_ECMASCRIPT_TRIM_CHARS)
        if stripped:
            normalized.append(stripped)
    return normalized


def normalize_agent_skills_value(value: object) -> list[str]:
    """Normalize an agent ``skills`` value using Claude Code 2.1.251 semantics.

    Runtime source:
    https://www.npmjs.com/package/@anthropic-ai/claude-code/v/2.1.251

    Scalar strings are treated as one input entry. Lists retain only string
    members before splitting. Unsupported scalars and mappings normalize to an
    empty list. Tokens are split only on commas and literal spaces outside
    parentheses, then trimmed with empty tokens discarded. Order and
    duplicates are retained. If any normalized token is exactly ``*``, the
    runtime collapses the complete result to ``["*"]``.

    Args:
        value: Raw authored YAML value from an agent's ``skills`` field.

    Returns:
        The list Claude Code exposes to the filesystem agent at runtime.
    """
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, list):
        values = [item for item in value if isinstance(item, str)]
    else:
        return []

    normalized = _split_agent_skills(values)
    return ["*"] if "*" in normalized else normalized


def normalize_tools_value(value: object) -> list[str]:
    """Normalize a tools-declaring frontmatter value into a list of tool names.

    Handles the YAML list form and the inline string form. The inline form is
    split on **both** whitespace and commas: the AgentSkills specification
    describes `allowed-tools` as space-separated (agentskills.io/specification.md,
    fetched 2026-08-22) while sub-agents.md's own `tools` examples use commas
    (`tools: Read, Glob, Grep`), and nothing establishes that either separator
    is an error for the other field. Parsing liberally is what lets a rule
    *see* the entries regardless of which separator the author used; whether a
    given separator is worth reporting is a separate, rule-specific question
    this function does not answer.

    Args:
        value: The raw frontmatter value for a tools-declaring field
            (`tools`, `disallowedTools`, or `allowed-tools`).

    Returns:
        List of tool name strings. Empty list when the value is absent,
        blank, or an unrecognized shape (e.g. a dict).
    """
    if isinstance(value, list):
        return [str(t) for t in value if t is not None]
    if isinstance(value, str):
        return [t for t in value.replace(",", " ").split() if t]
    return []
