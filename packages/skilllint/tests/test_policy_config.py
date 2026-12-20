"""Focused coverage for Issue #5's bounded JSON policy contract.

Threshold literals in these tests are chosen to exercise specific branches, not
to model real skills:
  - ``0`` and negative values exercise the positive-integer guard.
  - Distinct positive values (e.g. 12, 34, 99) exercise first-match precedence
    and cache stability; the exact numbers are arbitrary and unrelated to the
    real DEFAULT_THRESHOLDS (SK006=4400, SK007=8800).
  - ``1`` exercises unknown-rule filtering.
  - Reversed/equal pairs (9000 vs default SK007=8800) exercise the ordering guard.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from skilllint import plugin_validator
from skilllint.policy import DEFAULT_THRESHOLDS, ValidationPolicy, _load_policy, _resolve_policy


def test_plugin_validator_reexports_policy_contract() -> None:
    assert plugin_validator.ValidationPolicy is ValidationPolicy
    assert plugin_validator.DEFAULT_THRESHOLDS is DEFAULT_THRESHOLDS
    assert plugin_validator._load_policy is _load_policy
    assert plugin_validator._resolve_policy is _resolve_policy


def test_policy_defaults_and_invalid_values_report_and_default(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"thresholds": {"SK006": 0, "SK007": "bad"}, "severity": {"SK007": "error"}}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.thresholds == DEFAULT_THRESHOLDS
    assert policy.severity == {}
    # Every rejected entry is surfaced, not silently swallowed.
    assert len(diagnostics) == 3  # SK006=0, SK007="bad", severity SK007="error"


def test_policy_first_match_and_cache(tmp_path: Path) -> None:
    (tmp_path / ".skilllint.json").write_text(json.dumps({"thresholds": {"SK006": 12}}))
    child = tmp_path / "skills" / "demo"
    child.mkdir(parents=True)
    skill = child / "SKILL.md"
    skill.write_text("body")
    cache: dict[str, tuple[ValidationPolicy, Path | None]] = {}
    first, root = _resolve_policy(skill, cache)
    (tmp_path / ".skilllint.json").write_text(json.dumps({"thresholds": {"SK006": 99}}))
    second, second_root = _resolve_policy(skill, cache)
    assert first.thresholds["SK006"] == second.thresholds["SK006"] == 12
    assert root == second_root == tmp_path


def test_policy_plugin_precedes_project_without_merge(tmp_path: Path) -> None:
    # Project sets SK006=12; plugin sets a full valid pair. Precedence (no merge)
    # is proven by the project's SK006=12 NOT leaking into the plugin-resolved
    # policy — SK006 must be the plugin's value, not the project's.
    (tmp_path / ".skilllint.json").write_text(json.dumps({"thresholds": {"SK006": 12}}))
    root = tmp_path / "plugin"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text("{}")
    (root / ".claude-plugin" / "validator.json").write_text(json.dumps({"thresholds": {"SK006": 34, "SK007": 56}}))
    skill = root / "SKILL.md"
    skill.write_text("body")
    policy, config_root = _resolve_policy(skill, {})
    assert policy.thresholds["SK006"] == 34  # plugin value, not project's 12 (no merge)
    assert policy.thresholds["SK007"] == 56
    assert config_root == root


def test_policy_ignore_retains_existing_shape(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"ignore": {"skills/demo": ["SK006"], "bad": "skip"}}))
    policy, _diagnostics = _load_policy(cfg)
    assert policy.ignore == {"skills/demo": ["SK006"]}


def test_unknown_policy_rules_are_ignored(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"thresholds": {"NOPE": 1}, "severity": {"NOPE": "info"}}))
    policy, diagnostics = _load_policy(cfg)
    assert "NOPE" not in policy.thresholds
    assert "NOPE" not in policy.severity
    assert len(diagnostics) == 2


def test_malformed_policy_reports_and_defaults(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text("not json")
    policy, diagnostics = _load_policy(cfg)
    assert policy.thresholds == DEFAULT_THRESHOLDS
    assert policy.ignore == {}
    assert len(diagnostics) == 1


def test_as005_is_not_a_configurable_threshold(tmp_path: Path) -> None:
    # AS005 shared the SK006/SK007 token band and never had threshold plumbing
    # of its own (PR #97 review finding #1); it has since been retired into
    # SK006/SK007, so the key is rejected either way.
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"thresholds": {"AS005": 1000}}))
    policy, diagnostics = _load_policy(cfg)
    assert "AS005" not in policy.thresholds
    assert policy.thresholds == DEFAULT_THRESHOLDS
    assert len(diagnostics) == 1


def test_retired_rule_severity_is_rejected(tmp_path: Path) -> None:
    # AS005 was retired into SK006/SK007. A config that still names it must be
    # reported, not silently accepted as a severity override for a rule that no
    # longer emits anything.
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"severity": {"AS005": "info"}}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.severity == {}
    assert any("severity.AS005" in d for d in diagnostics)


def test_token_band_severity_is_configurable(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"severity": {"SK006": "info"}}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.severity == {"SK006": "info"}
    assert diagnostics == []


def test_pl006_severity_is_configurable(tmp_path: Path) -> None:
    # PL006's unrecognized-root-key finding is a warning by default (issue
    # #145/#152); a config override must still be honored, same as SK006/SK007.
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"severity": {"PL006": "info"}}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.severity == {"PL006": "info"}
    assert diagnostics == []


def test_resolve_policy_finds_plugin_config_from_plugin_root_directory(tmp_path: Path) -> None:
    # `_get_validators_for_path` passes the plugin ROOT DIRECTORY itself (not
    # a file within it) to `_resolve_policy` for FileType.PLUGIN. Regression
    # guard: `start_dir` must search from that directory, not its parent, or
    # PL006's (and any other plugin-root-scoped rule's) own
    # `.claude-plugin/validator.json` is silently skipped.
    root = tmp_path / "plugin"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text("{}")
    (root / ".claude-plugin" / "validator.json").write_text(json.dumps({"severity": {"PL006": "info"}}))
    policy, config_root = _resolve_policy(root, {})
    assert policy.severity == {"PL006": "info"}
    assert config_root == root


def test_inverted_thresholds_reset_to_defaults(tmp_path: Path) -> None:
    # SK006 >= SK007 makes the warning band unreachable; reset both (finding #2).
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"thresholds": {"SK006": 9000}}))  # >= default SK007 (8800)
    policy, diagnostics = _load_policy(cfg)
    assert policy.thresholds == DEFAULT_THRESHOLDS
    assert any("must be below SK007" in d for d in diagnostics)


def test_equal_thresholds_reset_to_defaults(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"thresholds": {"SK006": 5000, "SK007": 5000}}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.thresholds == DEFAULT_THRESHOLDS
    assert any("must be below SK007" in d for d in diagnostics)


def test_composite_severity_value_does_not_crash(tmp_path: Path) -> None:
    # A list/dict severity value must be rejected, not raise TypeError on the
    # set membership check (finding #3 — trust-boundary crash).
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"severity": {"SK006": [], "SK007": {"nested": 1}}}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.severity == {}
    assert len(diagnostics) == 2


def test_policy_cache_reuses_ancestor_across_siblings(tmp_path: Path) -> None:
    # Codex re-review #1: a sibling skill must reuse an already-cached ancestor
    # instead of re-walking, re-reading config, and re-emitting diagnostics.
    # Config is deliberately invalid so diagnostics are observable.
    import contextlib
    import io

    (tmp_path / ".skilllint.json").write_text(json.dumps({"thresholds": {"AS005": 1000}}))
    a = tmp_path / "skills" / "a" / "SKILL.md"
    b = tmp_path / "skills" / "b" / "SKILL.md"
    b.parent.mkdir(parents=True, exist_ok=False)
    a.parent.mkdir(parents=True, exist_ok=True)
    a.write_text("body")
    b.write_text("body")
    cache: dict[str, tuple[ValidationPolicy, Path | None]] = {}
    _resolve_policy(a, cache)
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        _resolve_policy(b, cache)  # second sibling — must NOT re-emit
    # The only cached ancestor (the shared "skills" dir + config root) is reused,
    # so no config re-read and no second diagnostic emission on stderr.
    assert "AS005 is not a configurable threshold" not in buf.getvalue()


def test_non_object_thresholds_section_is_reported(tmp_path: Path) -> None:
    # Codex re-review #1 (4a33171): a mistyped section like "thresholds": []
    # must produce a diagnostic, not silently default.
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"thresholds": []}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.thresholds == DEFAULT_THRESHOLDS
    assert any("thresholds is not an object" in d for d in diagnostics)


def test_non_object_severity_section_is_reported(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"severity": "info"}))
    policy, diagnostics = _load_policy(cfg)
    assert policy.severity == {}
    assert any("severity is not an object" in d for d in diagnostics)


def test_platform_path_reuses_policy_cache_across_files(tmp_path: Path) -> None:
    # Codex re-review #2 (4a33171): --platform scans must reuse the per-run
    # cache so a 1000-file scan doesn't re-read config / re-emit per file.
    import contextlib
    import io

    from skilllint.plugin_validator import validate_file

    (tmp_path / ".skilllint.json").write_text(json.dumps({"thresholds": {"AS005": 1000}}))
    a = tmp_path / "skills" / "a" / "SKILL.md"
    b = tmp_path / "skills" / "b" / "SKILL.md"
    a.parent.mkdir(parents=True)
    b.parent.mkdir(parents=True, exist_ok=True)
    for f in (a, b):
        f.write_text("---\nname: x\ndescription: y\n---\nbody")
    cache: dict[str, tuple[ValidationPolicy, Path | None]] = {}
    validate_file(a, {}, policy_cache=cache)
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        validate_file(b, {}, policy_cache=cache)
    assert "AS005 is not a configurable threshold" not in buf.getvalue()


def test_nested_claude_platform_path_reuses_policy_cache(tmp_path: Path) -> None:
    # Codex re-review #3 (268a8d9): validate_file() shared the per-run cache with
    # its own _resolve_policy() but not with the nested Claude pipeline, so
    # run_platform_checks() -> validate_single_path() re-read the config and
    # re-emitted its diagnostics for every scanned file.
    import contextlib
    import io

    from skilllint.plugin_validator import ADAPTERS, validate_file

    (tmp_path / ".skilllint.json").write_text(json.dumps({"thresholds": {"AS005": 1000}}))
    first = tmp_path / "skills" / "a" / "SKILL.md"
    second = tmp_path / "skills" / "b" / "SKILL.md"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    for skill in (first, second):
        skill.write_text(f"---\nname: {skill.parent.name}\ndescription: demo skill\n---\nbody")

    cache: dict[str, tuple[ValidationPolicy, Path | None]] = {}
    marker = "AS005 is not a configurable threshold"

    first_buf = io.StringIO()
    with contextlib.redirect_stderr(first_buf):
        validate_file(first, ADAPTERS, "claude_code", policy_cache=cache)
    # Outer resolve and the nested Claude pipeline must share one cache entry,
    # so the config is read — and reported — exactly once for the whole run.
    assert first_buf.getvalue().count(marker) == 1

    second_buf = io.StringIO()
    with contextlib.redirect_stderr(second_buf):
        validate_file(second, ADAPTERS, "claude_code", policy_cache=cache)
    assert marker not in second_buf.getvalue()


def test_filter_result_by_ignore_resolves_source_location_path(tmp_path: Path) -> None:
    from skilllint.models import ValidationIssue, ValidationResult
    from skilllint.policy import _filter_result_by_ignore
    from skilllint.source_location import SourceLocation

    entry_skill = tmp_path / "SKILL.md"
    entry_skill.write_text("---\nname: demo\ndescription: Use when testing.\n---\n")
    ref_dir = tmp_path / "references"
    ref_dir.mkdir()
    suppressed_ref = ref_dir / "suppressed.md"
    kept_ref = ref_dir / "kept.md"
    suppressed_ref.write_text("suppressed\n")
    kept_ref.write_text("kept\n")
    (ref_dir / ".skilllint.json").write_text(json.dumps({"ignore": {"suppressed.md": ["LK004"]}}))

    result = ValidationResult(
        passed=True,
        errors=[],
        warnings=[],
        info=[
            ValidationIssue(
                field="references/suppressed.md",
                severity="info",
                message="suppressed",
                code="LK004",
                source_location=SourceLocation(path=suppressed_ref),
            ),
            ValidationIssue(
                field="references/kept.md",
                severity="info",
                message="kept",
                code="LK004",
                source_location=SourceLocation(path=kept_ref),
            ),
        ],
    )

    # Outer entry path has empty ignore_config; child .skilllint.json must still apply.
    filtered = _filter_result_by_ignore(result, entry_skill, None, {})

    assert [issue.source_location.path for issue in filtered.info if issue.source_location] == [kept_ref]


def test_policy_preset_and_enable_opt_in_parsing_and_merge(tmp_path: Path) -> None:
    from skilllint.policy import is_rule_enabled, merge_cli_preset

    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"preset": "recommended", "enable": ["sk010"], "severity": {"SK010": "info"}}))
    policy, diagnostics = _load_policy(cfg)

    assert diagnostics == []
    assert policy.preset == "recommended"
    assert policy.enable == frozenset({"SK010"})
    assert policy.severity == {"SK010": "info"}
    assert is_rule_enabled("SK010", policy) is True
    assert is_rule_enabled("SK010", merge_cli_preset(policy, "default")) is True  # explicit enable stays active


def test_invalid_child_preset_does_not_mark_explicit_preset(tmp_path: Path) -> None:
    from skilllint.policy import is_rule_enabled, merge_cli_preset

    cfg = tmp_path / ".skilllint.json"
    cfg.write_text('{"preset": "nonexistent-preset"}')
    policy, diagnostics = _load_policy(cfg)
    assert policy.preset == "default"
    assert policy.explicit_preset is None
    assert diagnostics

    for bad_payload in ('{"preset": ["recommended"]}', '{"preset": {}}'):
        cfg.write_text(bad_payload)
        bad_policy, bad_diagnostics = _load_policy(cfg)
        assert bad_policy.preset == "default"
        assert bad_policy.explicit_preset is None
        assert bad_diagnostics

    default_only = ValidationPolicy(DEFAULT_THRESHOLDS, {}, {}, preset="default")
    assert is_rule_enabled("SK010", default_only) is False
    assert is_rule_enabled("SK010", merge_cli_preset(default_only, "recommended")) is True


def test_policy_invalid_preset_and_enable_emit_diagnostics(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(json.dumps({"preset": "strict", "enable": ["SK999", 42]}))
    policy, diagnostics = _load_policy(cfg)

    assert policy.preset == "default"
    assert policy.enable == frozenset()
    assert len(diagnostics) == 3

    null_cfg = tmp_path / ".null.skilllint.json"
    null_cfg.write_text(json.dumps({"preset": None, "enable": None}))
    null_policy, null_diagnostics = _load_policy(null_cfg)

    assert null_policy.preset == "default"
    assert null_policy.enable == frozenset()
    assert len(null_diagnostics) == 2


def test_is_rule_enabled_fails_closed_without_registry_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    from skilllint import rule_registry
    from skilllint.policy import is_rule_enabled

    monkeypatch.setattr(rule_registry, "get_rule", lambda _code: None)
    assert is_rule_enabled("SK010", None) is False
    assert is_rule_enabled("SK010", ValidationPolicy(DEFAULT_THRESHOLDS, {}, {}, preset="default")) is False
    assert is_rule_enabled("SK010", ValidationPolicy(DEFAULT_THRESHOLDS, {}, {}, preset="recommended")) is True
    assert is_rule_enabled("PL008", None) is False


def test_pl008_threshold_error_severity_and_sk006_reset_preservation(tmp_path: Path) -> None:
    cfg = tmp_path / ".skilllint.json"
    cfg.write_text(
        json.dumps({
            "enable": ["PL008"],
            "thresholds": {"PL008": 50_000, "SK006": 9000, "SK007": 8800},
            "severity": {"PL008": "error"},
        })
    )
    policy, diagnostics = _load_policy(cfg)

    assert policy.enable == frozenset({"PL008"})
    assert policy.thresholds["PL008"] == 50_000
    assert policy.thresholds["SK006"] == DEFAULT_THRESHOLDS["SK006"]
    assert policy.thresholds["SK007"] == DEFAULT_THRESHOLDS["SK007"]
    assert policy.severity == {"PL008": "error"}
    assert len(diagnostics) == 1
    assert "SK006" in diagnostics[0]
