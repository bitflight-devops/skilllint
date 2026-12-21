"""Unit tests for skilllint.rule_docs parsing, validation, and rendering."""

from __future__ import annotations

from typing import Literal

from skilllint.fixture_loader import FIXTURES_ROOT, FixtureCase
from skilllint.rule_docs import (
    OPENAI_CODEX_SECURITY_COMPAT_URL,
    OPENAI_CODEX_SECURITY_REPO_URL,
    parse_rule_doc,
    render_rule_doc,
    validate_rule_doc,
)
from skilllint.rule_registry import ClientLoadBehavior, RuleAuthority, RuleCategory, RuleEntry


def _make_entry(
    docstring: str,
    *,
    rule_id: str = "SK099",
    category: RuleCategory = "skill",
    severity: Literal["error", "warning", "info"] = "warning",
    authority: RuleAuthority | None = None,
    client_load_behavior: ClientLoadBehavior | None = None,
    fixable: bool = False,
    default_enabled: bool = True,
) -> RuleEntry:
    return RuleEntry(
        id=rule_id,
        severity=severity,
        category=category,
        platforms=["agentskills"],
        docstring=docstring,
        authority=authority,
        client_load_behavior=client_load_behavior,
        fixable=fixable,
        default_enabled=default_enabled,
    )


def _valid_docstring(rule_id: str = "SK099", *, extra: str = "") -> str:
    return f"""## {rule_id} — Example rule title

    ## What it does
    Checks a concrete property of a skill file.

    ## Why is this bad?
    Violating this rule causes unreliable skill routing across harnesses.

    ## Example
    ```yaml
    name: bad
    ```

    Use instead:

    ```yaml
    name: good
    ```
    {extra}
    """


def test_parse_rule_doc_ignores_headings_inside_fenced_code_blocks() -> None:
    doc = """## SK099 — Sample title

    ## What it does
    Checks markdown structure.

    ## Why is this bad?
    Broken headings confuse readers.

    ## Example
    ```markdown
    ## Not a section
    Body line
    ```

    Use instead:

    ```markdown
    ## Still not a section
    Clean body
    ```
    """
    parsed = parse_rule_doc(doc)
    assert parsed.code == "SK099"
    assert parsed.title == "Sample title"
    assert parsed.section_order == ("What it does", "Why is this bad?", "Example")
    assert "## Not a section" in parsed.sections["Example"]


def test_validate_rule_doc_accepts_valid_rule() -> None:
    entry = _make_entry(_valid_docstring())
    assert validate_rule_doc(entry) == []


def test_validate_rule_doc_rejects_missing_sections_and_order() -> None:
    missing_why = _make_entry("""## SK099 — Sample title

    ## What it does
    Checks something.

    ## Example
    ```yaml
    a: 1
    ```

    Use instead:

    ```yaml
    a: 2
    ```
    """)
    assert {v.check for v in validate_rule_doc(missing_why)} == {"missing-section"}

    wrong_order = _make_entry("""## SK099 — Sample title

    ## Why is this bad?
    Bad outcome.

    ## What it does
    Checks something.

    ## Example
    ```yaml
    a: 1
    ```

    Use instead:

    ```yaml
    a: 2
    ```
    """)
    assert "section-order" in {v.check for v in validate_rule_doc(wrong_order)}


def test_validate_rule_doc_requires_use_instead_pair() -> None:
    single_fence = _make_entry("""## SK099 — Sample title

    ## What it does
    Checks something.

    ## Why is this bad?
    Bad outcome.

    ## Example
    ```yaml
    bad: true
    ```
    """)
    assert {v.check for v in validate_rule_doc(single_fence)} == {"example-pair"}

    missing_use_instead = _make_entry("""## SK099 — Sample title

    ## What it does
    Checks something.

    ## Why is this bad?
    Bad outcome.

    ## Example
    ```yaml
    bad: true
    ```

    ```yaml
    good: true
    ```
    """)
    assert {v.check for v in validate_rule_doc(missing_use_instead)} == {"example-use-instead"}


def test_validate_rule_doc_rejects_leaked_python_sections_rst_and_markers() -> None:
    dirty = _make_entry(
        _valid_docstring(
            extra="""
    ## References
    - See ``agentskills.io`` specification.

    Returns:
        Always an empty list.

    <!-- examples: SK099 -->
    """
        )
    )
    checks = {v.check for v in validate_rule_doc(dirty)}
    assert {"legacy-marker", "stub-boilerplate", "leaked-python-section", "rst-backticks"} <= checks

    ctrl = _make_entry(_valid_docstring(extra="\x07"))
    assert {v.check for v in validate_rule_doc(ctrl)} == {"control-characters"}


def test_validate_rule_doc_enforces_authority_client_behavior_and_openai_links() -> None:
    auth_entry = _make_entry(
        _valid_docstring(),
        authority=RuleAuthority(origin="agentskills.io", reference="/specification#naming"),
        client_load_behavior="skip-skill",
    )
    checks = {v.check for v in validate_rule_doc(auth_entry)}
    assert {"missing-client-behaviour", "missing-references"} <= checks

    wrong_url = _make_entry(
        _valid_docstring(
            extra="""
    ## Client behaviour
    Skips the skill when invalid.

    ## References
    - https://example.com/other
    """
        ),
        authority=RuleAuthority(origin="agentskills.io", reference="/specification#naming"),
        client_load_behavior="skip-skill",
    )
    assert {v.check for v in validate_rule_doc(wrong_url)} == {"missing-authority-url"}

    sk010_missing = _make_entry(_valid_docstring("SK010"), rule_id="SK010", default_enabled=False)
    assert {v.check for v in validate_rule_doc(sk010_missing)} == {"missing-openai-reference"}

    sk010_valid = _make_entry(
        _valid_docstring(
            "SK010",
            extra=f"""
    ## References
    - [Codex Security]({OPENAI_CODEX_SECURITY_COMPAT_URL})
    """,
        ),
        rule_id="SK010",
        default_enabled=False,
    )
    assert validate_rule_doc(sk010_valid) == []

    sk011_wrong = _make_entry(
        _valid_docstring(
            "SK011",
            extra=f"""
    ## References
    - [Codex Security]({OPENAI_CODEX_SECURITY_COMPAT_URL})
    """,
        ),
        rule_id="SK011",
        default_enabled=False,
    )
    assert {v.check for v in validate_rule_doc(sk011_wrong)} == {"missing-openai-reference"}

    sk011_valid = _make_entry(
        _valid_docstring(
            "SK011",
            extra=f"""
    ## References
    - [Codex Security]({OPENAI_CODEX_SECURITY_REPO_URL})
    """,
        ),
        rule_id="SK011",
        default_enabled=False,
    )
    assert validate_rule_doc(sk011_valid) == []


def test_validate_rule_doc_allows_token_count_why_it_matters_and_single_example() -> None:
    tc001 = _make_entry(
        """## TC001 — Skill token budget breakdown

        ## What it does
        Reports estimated token counts for frontmatter and body sections.

        ## Why it matters
        Large skills consume context budget across every matching turn.

        ## Example
        ```text
        Total: 1,240 tokens (body: 1,120, frontmatter: 120)
        ```
        """,
        rule_id="TC001",
        category="token-count",
        severity="info",
    )
    assert validate_rule_doc(tc001) == []


def test_render_rule_doc_synthesizes_banner_options_and_fixtures() -> None:
    entry = _make_entry(
        _valid_docstring(
            "SK010",
            extra=f"""
    ## References
    - [Codex Security]({OPENAI_CODEX_SECURITY_COMPAT_URL})
    """,
        ),
        rule_id="SK010",
        fixable=True,
        default_enabled=False,
    )
    rendered_no_fixtures = render_rule_doc(entry, fixtures=[])
    assert "## SK010 — Example rule title" in rendered_no_fixtures
    assert "Lint opinion (no upstream specification)." in rendered_no_fixtures
    assert "Opt-in rule: enable with `--preset recommended`" in rendered_no_fixtures
    assert "Fix is always available (`skilllint check --fix`)." in rendered_no_fixtures
    assert "## Options" in rendered_no_fixtures
    assert '`severity.SK010` (`"warning"` or `"info"`)' in rendered_no_fixtures
    assert "No fixture examples available yet." not in rendered_no_fixtures

    fake_case = FixtureCase(
        rule_id="SK010",
        kind="failing",
        name="wrapped-prose",
        path=FIXTURES_ROOT / "agentskills" / "failing-examples" / "SK010" / "wrapped-prose",
        expected_count=1,
        tier=1,
    )
    rendered_with_fixtures = render_rule_doc(entry, fixtures=[fake_case])
    assert "## Fixture examples" in rendered_with_fixtures
    assert "fixtures/providers/agentskills/failing-examples/SK010/wrapped-prose/" in rendered_with_fixtures


def test_render_rule_doc_preserves_synthetic_nonstandard_docstring() -> None:
    synthetic = _make_entry("|ID|Value|\n|---|---|\n|1|alpha|")
    rendered = render_rule_doc(synthetic, fixtures=[])
    assert rendered == "|ID|Value|\n|---|---|\n|1|alpha|"
