"""Dependency-light validation contracts shared across skilllint subsystems.

The legacy ``skilllint.plugin_validator`` module re-exports these names for
compatibility while callers migrate to this owner module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol, TypeAlias, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from skilllint.source_location import SourceLocation

YamlValue: TypeAlias = dict[str, "YamlValue"] | list["YamlValue"] | str | int | float | bool | None


class ValidationIssue(BaseModel):
    """A single validation issue."""

    model_config = ConfigDict(frozen=True)

    field: str
    severity: Literal["error", "warning", "info"]
    message: str
    code: Annotated[str, Field(pattern=r"^[A-Z]{2}\d{3}$")]
    line: int | None = None
    suggestion: str | None = None
    docs_url: str | None = None
    # Validation scope, not the authority or provenance of the rule. Routers
    # supply canonical CLI platform names; shared checks use "agentskills".
    platform: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # Adapter provenance survives the compatibility dict boundary without
    # changing legacy issue envelopes or importing the rule registry here.
    authority: SkipJsonSchema[dict[str, str] | None] = Field(default=None, exclude=True)
    # Source locations remain excluded from legacy issue dumps. Reporters
    # consume this metadata explicitly rather than changing their source schema.
    source_location: SkipJsonSchema[SourceLocation | None] = Field(default=None, exclude=True)

    def format(self) -> str:
        """Format issue for display.

        Returns:
            Formatted string with severity icon, code, field, message, and optional docs URL.
        """
        severity_icon = {"error": ":cross_mark:", "warning": ":warning:", "info": ":information:"}[self.severity]
        location = f":{self.line}" if self.line else ""
        suggestion_line = f"\n    → {self.suggestion}" if self.suggestion else ""
        docs = f"\n    → {self.docs_url}" if self.docs_url else ""
        scope = f" [{self.platform}]" if self.platform else ""
        return f"  {severity_icon} [{self.code}]{scope} {self.field}{location}: {self.message}{suggestion_line}{docs}"


class ValidationResult(BaseModel):
    """Result from a validation check."""

    model_config = ConfigDict(frozen=True)

    passed: bool
    errors: list[ValidationIssue]
    warnings: list[ValidationIssue]
    info: list[ValidationIssue]


FileResults: TypeAlias = dict[Path, list[tuple[str, ValidationResult]]]


@dataclass(frozen=True)
class AppliedFix:
    """Record of one fix a validator applied to a file under --fix."""

    path: Path
    validator: str
    codes: tuple[str, ...]
    description: str


@dataclass(frozen=True, slots=True)
class SourceEntry:
    """Regular non-symlinked source file inside a plugin directory."""

    path: Path
    rel_path: str
    size_bytes: int


class Validator(Protocol):
    """Structural contract implemented by validators."""

    def validate(self, path: Path) -> ValidationResult:
        """Run validation on path."""
        ...

    def can_fix(self) -> bool:
        """Return whether this validator supports auto-fixing."""
        ...

    def fix(self, path: Path) -> list[str]:
        """Apply supported fixes and return human-readable descriptions."""
        ...


@runtime_checkable
class RelocatingFixer(Protocol):
    """Fixer that can move the path it was given.

    A fixer that renames or moves its input implements this next to
    :class:`Validator`, so the caller can follow the path instead of using the
    one it started with.
    """

    def relocated_path(self) -> Path | None:
        """Return where the most recent ``fix`` call left the path, or None when it did not move."""
        ...


__all__ = [
    "AppliedFix",
    "FileResults",
    "RelocatingFixer",
    "SourceEntry",
    "ValidationIssue",
    "ValidationResult",
    "Validator",
    "YamlValue",
]
