"""Claude command-map checks for inputs authored in plugin.json.

Manifest-reference documents inline content as the command body and
allowedTools as preapproved tools. Reuse the common command/injection/permission
rules without manufacturing a Markdown file or assuming map/file precedence.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from skilllint.boundary.component_references import manifest_commands_from_raw
from skilllint.boundary.plugin_manifest_ingest import PluginManifestDefect, ingest_plugin_manifest
from skilllint.rules.cc_skill_series import check_claude_command_invocation_name
from skilllint.rules.claude_body_series import check_cb001, check_cb002
from skilllint.source_location import SourceLocation

if TYPE_CHECKING:
    from pathlib import Path

    from skilllint.models import ValidationIssue


def _with_inline_body_position(issue: ValidationIssue) -> ValidationIssue:
    """Keep decoded-body context in prose rather than claiming JSON coordinates."""
    location = issue.source_location
    if location is None or location.start is None:
        return issue
    position = location.start
    return issue.model_copy(
        update={"message": f"{issue.message} (inline body line {position.line}, column {position.column})"}
    )


def check_claude_manifest_commands(path: Path) -> list[ValidationIssue]:
    """Check map-owned inputs while retaining actual JSON source identity.

    Decoded body offsets do not describe the authored JSON, so these findings
    identify the manifest and field without fabricating line coordinates.
    Source-backed names remain with the existing command-file checker.
    """
    manifest = ingest_plugin_manifest(path)
    if isinstance(manifest, PluginManifestDefect):
        return []
    issues: list[ValidationIssue] = []
    for entry in manifest_commands_from_raw(manifest.get("commands")):
        field = f"commands.{entry.name}"
        observations: list[tuple[str, ValidationIssue]] = []
        if entry.content is not None:
            observations.extend((field, issue) for issue in check_claude_command_invocation_name(entry.name))
            observations.extend(
                (f"{field}.content", _with_inline_body_position(issue)) for issue in check_cb001(entry.content, path)
            )
        # Repeating the same bad grant within an entry needs one repair.
        permission_issues = {issue.message: issue for issue in check_cb002(entry.allowed_tools, ())}
        observations.extend((f"{field}.allowedTools", issue) for issue in permission_issues.values())
        issues.extend(
            issue.model_copy(update={"field": owner, "source_location": SourceLocation(path=path), "line": None})
            for owner, issue in observations
        )
    return issues
