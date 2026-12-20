"""TC-series token count rules (TC001).

TC001 detection lives here.  ``MarkdownTokenCounter`` in ``validators/content.py``
is a thin wrapper: it reads the file (reporting FM002 when the read fails, which
is an FM-series concern rather than a TC one) and hands the content to
``check_tc001``.

TC001 measures content, not frontmatter fields, so ``check_tc001`` takes the
file content.

General token-counting infrastructure — ``count_tokens``, the threshold
constants, and ``count_file_tokens`` — stays in ``skilllint.token_counter`` and
on ``validators/content.py::MarkdownTokenCounter``; other callers depend on it and none of it is
TC001-specific.

Rule IDs and default severities:
    +-------+-----------------------------------------------------------+-----------+
    | ID    | Summary                                                   | Severity  |
    +-------+-----------------------------------------------------------+-----------+
    | TC001 | Token count info (total, frontmatter, body)               | info      |
    +-------+-----------------------------------------------------------+-----------+
"""

from __future__ import annotations

from typing import Literal

from skilllint.frontmatter_delimiters import markdown_body
from skilllint.models import ValidationIssue
from skilllint.rule_registry import skilllint_rule
from skilllint.token_counter import count_tokens


def _make_issue(
    *, field: str, severity: Literal["error", "warning", "info"], message: str, code: str
) -> ValidationIssue:
    """Construct a ValidationIssue for a TC rule.

    TC issues carry no ``docs_url``: TC001 reports a measurement rather than a
    violation, so there is nothing for a reader to look up.

    Args:
        field: Issue field label.
        severity: Issue severity.
        message: Human-readable description.
        code: Rule code (e.g. "TC001").

    Returns:
        A frozen ValidationIssue instance.
    """
    return ValidationIssue(field=field, severity=severity, message=message, code=code)


# ---------------------------------------------------------------------------
# TC001 — Token count info (total, frontmatter, body)
# ---------------------------------------------------------------------------


@skilllint_rule(
    "TC001",
    severity="info",
    category="token-count",
    platforms=["agentskills"],
    # No authority: TC001 is a measurement/telemetry rule, not a pass/fail
    # check. It reports raw tiktoken (cl100k_base) counts with no threshold
    # comparison and always emits severity="info" — cl100k_base is an OpenAI
    # tokenizer choice, unrelated to any Claude Code or agentskills.io spec,
    # so there is no vendor claim here for "authority" to anchor.
)
def check_tc001(content: str) -> list[ValidationIssue]:
    """## TC001 — Token count info

    ## What it does
    Reports the total token count of a markdown file, broken down into
    frontmatter tokens and body tokens using `tiktoken` (`cl100k_base`).

    ## Why it matters
    Tracking frontmatter and body token counts helps authors keep skill and
    agent files within context budgets before hitting warning or error
    thresholds.

    ## Example
    ```text
    Total: 420 tokens (frontmatter: 45, body: 375)
    ```
    """
    # Body starts after the closing ---; an absent or unterminated frontmatter
    # block means the whole file counts as body.
    body = markdown_body(content)

    total_tokens = count_tokens(content)
    body_tokens = count_tokens(body)
    frontmatter_tokens = total_tokens - body_tokens

    return [
        _make_issue(
            field="token-count",
            severity="info",
            message=f"Total: {total_tokens} tokens (frontmatter: {frontmatter_tokens}, body: {body_tokens})",
            code="TC001",
        )
    ]


__all__ = ["check_tc001"]
