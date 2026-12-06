"""Dependency-free delimiter boundaries shared by metadata and body readers."""

from __future__ import annotations

import re
from typing import NamedTuple

_CLOSING_DELIMITER = re.compile(r"\n---[ \t]*(?:\r?\n|$)")


class FrontmatterBoundary(NamedTuple):
    """Absolute offsets before the closing marker and after its line."""

    metadata_end: int
    body_start: int


def frontmatter_boundary(content: str) -> FrontmatterBoundary | None:
    """Locate a column-one closing marker, including one at end of file.

    Preserve the shared extractor's legacy opening-prefix tolerance. Harness
    readers that require an exact first-line opener check it before calling.

    Returns:
        Original-text offsets, or None for absent or unclosed frontmatter.
    """
    if not content.startswith("---"):
        return None
    closing = _CLOSING_DELIMITER.search(content, len("---"))
    if closing is None:
        return None
    return FrontmatterBoundary(closing.start(), closing.end())


def markdown_body(content: str) -> str:
    """Return the original body, or all content when no closed header exists."""
    boundary = frontmatter_boundary(content)
    return content[boundary.body_start :] if boundary is not None else content
