"""Identity of command names authored once in a plugin manifest map."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from skilllint.models import ValidationIssue


def command_map_name_identity(issue: ValidationIssue) -> tuple[Path, str, str] | None:
    """Identify a Claude map-key finding without collapsing ordinary source spans.

    One JSON map key defines one invocation name. Lexical plugin locations
    remain distinct; normalizing relative/parent spellings does not resolve
    symlinks into a different installed plugin location.
    """
    location = issue.source_location
    if (
        issue.code != "CC002"
        or issue.platform != "claude-code"
        or not issue.field.startswith("commands.")
        or location is None
        or location.path.name != "plugin.json"
    ):
        return None
    return Path(os.path.normpath(location.path.absolute())), issue.field, issue.platform
