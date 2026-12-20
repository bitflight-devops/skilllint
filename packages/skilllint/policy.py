"""Validation policy, configuration discovery, and suppression contracts.

This module owns the lint policy boundary: loading/discovering config,
threshold and severity overrides, suppression matching, and policy caching.
The legacy ``skilllint.plugin_validator`` module re-exports these names for
compatibility while #283 decomposes the central validator.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeAlias

import msgspec.json

from skilllint.command_identity import command_map_name_identity
from skilllint.limits import MAX_DEPENDENCY_LOCK_BYTES, MAX_SOURCE_FILE_BYTES
from skilllint.models import ValidationIssue, ValidationResult
from skilllint.token_counter import TOKEN_ERROR_THRESHOLD, TOKEN_WARNING_THRESHOLD

# Type alias: maps relative path prefix → set of suppressed error codes.
IgnoreConfig: TypeAlias = dict[str, list[str]]
PresetName: TypeAlias = Literal["default", "recommended"]
_VALID_PRESETS: frozenset[str] = frozenset({"default", "recommended"})
# Opinionated rules that remain off under preset="default" and activate under
# preset="recommended" or explicit "enable": [...] opt-in.
_OPT_IN_POLICY_RULES: frozenset[str] = frozenset({"PL008", "SK010", "SK011", "SK012"})


@dataclass(frozen=True, slots=True)
class ValidationPolicy:
    """Per-config lint policy; invalid entries are deliberately ignored."""

    thresholds: dict[str, int]
    severity: dict[str, str]
    ignore: IgnoreConfig
    preset: PresetName = "default"
    enable: frozenset[str] = frozenset()
    cli_preset: PresetName | None = None
    explicit_preset: PresetName | None = None


DEFAULT_THRESHOLDS: dict[str, int] = {
    "PL008": MAX_SOURCE_FILE_BYTES,
    "SK006": TOKEN_WARNING_THRESHOLD,
    "SK007": TOKEN_ERROR_THRESHOLD,
}
# Threshold keys must map to an implemented budget or warning/error band.
_THRESHOLD_POLICY_RULES = frozenset({"PL008", "SK006", "SK007"})
# Severity may be reconfigured for the token-band rules (SK006/SK007), for
# PL006's marketplace.json root-key check (see issue #145), and for opt-in
# style rules such as SK010/PL008. AS005 shared this band and was listed here
# until it was retired into SK006/SK007.
_SEVERITY_POLICY_RULES = frozenset({"PL006", "PL008", "SK006", "SK007", "SK010", "SK011", "SK012"})
_VALID_SEVERITIES = frozenset({"warning", "info"})
# Opt-in budget rules may be promoted to "error" by strict CI policies.
_PROMOTABLE_TO_ERROR_RULES = frozenset({"PL008"})

_SKILLLINT_CONFIG_FILENAME = ".skilllint.json"


def _load_ignore_dict(config_path: Path) -> IgnoreConfig:
    """Load an IgnoreConfig dict from a JSON file's 'ignore' key.

    Returns empty dict if the file does not exist, cannot be read, or
    does not contain a valid 'ignore' object.

    Args:
        config_path: Path to the JSON config file to read.

    Returns:
        Mapping of relative path prefixes to lists of suppressed error codes.
    """
    if not config_path.is_file():
        return {}
    try:
        raw = msgspec.json.decode(config_path.read_bytes())
    except (OSError, msgspec.DecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    ignore = raw.get("ignore", {})
    if not isinstance(ignore, dict):
        return {}
    return {str(k): [str(c) for c in v] for k, v in ignore.items() if isinstance(v, list)}


def _parse_thresholds(raw: object, config_path: Path, diagnostics: list[str]) -> dict[str, int]:
    """Parse the ``thresholds`` block, appending a diagnostic per rejected entry.

    Args:
        raw: The raw ``thresholds`` value from the decoded config.
        config_path: Config path, used only in diagnostic messages.
        diagnostics: Mutable list that rejected-entry messages are appended to.

    Returns:
        Thresholds with defaults substituted for missing or invalid entries.
    """
    thresholds = dict(DEFAULT_THRESHOLDS)
    if isinstance(raw, dict):
        for raw_code, value in raw.items():
            code = str(raw_code)
            if code not in _THRESHOLD_POLICY_RULES:
                diagnostics.append(f"{config_path}: thresholds.{code} is not a configurable threshold; ignored")
            elif not (isinstance(value, int) and not isinstance(value, bool) and value > 0):
                diagnostics.append(
                    f"{config_path}: thresholds.{code}={value!r} is not a positive integer; using default"
                )
            else:
                thresholds[code] = value
    else:
        diagnostics.append(f"{config_path}: thresholds is not an object; using defaults")
    # Warning must stay below error, or the warning band is unreachable
    # (test_limits.py asserts warning < error as the built-in invariant).
    if thresholds["SK006"] >= thresholds["SK007"]:
        diagnostics.append(
            f"{config_path}: thresholds SK006 ({thresholds['SK006']}) must be below SK007 "
            f"({thresholds['SK007']}); resetting both to defaults"
        )
        thresholds["SK006"] = DEFAULT_THRESHOLDS["SK006"]
        thresholds["SK007"] = DEFAULT_THRESHOLDS["SK007"]
    return thresholds


def _parse_severity(raw: object, config_path: Path, diagnostics: list[str]) -> dict[str, str]:
    """Parse the ``severity`` block, appending a diagnostic per rejected entry.

    Args:
        raw: The raw ``severity`` value from the decoded config.
        config_path: Config path, used only in diagnostic messages.
        diagnostics: Mutable list that rejected-entry messages are appended to.

    Returns:
        Mapping of rule code to a valid configured severity; invalid entries
        are dropped rather than raising.
    """
    severity: dict[str, str] = {}
    if isinstance(raw, dict):
        for raw_code, value in raw.items():
            code = str(raw_code)
            allowed_severities = (
                _VALID_SEVERITIES | {"error"} if code in _PROMOTABLE_TO_ERROR_RULES else _VALID_SEVERITIES
            )
            if code not in _SEVERITY_POLICY_RULES:
                diagnostics.append(f"{config_path}: severity.{code} is not a configurable rule; ignored")
            elif not (isinstance(value, str) and value in allowed_severities):
                diagnostics.append(
                    f"{config_path}: severity.{code}={value!r} must be one of {sorted(allowed_severities)}; ignored"
                )
            else:
                severity[code] = value
    else:
        diagnostics.append(f"{config_path}: severity is not an object; using defaults")
    return severity


def _parse_preset(raw: object, config_path: Path, diagnostics: list[str]) -> PresetName:
    """Parse optional ``preset`` ('default' or 'recommended') from config."""
    if raw == "default":
        return "default"
    if raw == "recommended":
        return "recommended"
    diagnostics.append(f"{config_path}: preset={raw!r} must be one of {sorted(_VALID_PRESETS)}; using 'default'")
    return "default"


def _parse_enable(raw: object, config_path: Path, diagnostics: list[str]) -> frozenset[str]:
    """Parse optional ``enable`` list of opt-in rule codes from config."""
    if not isinstance(raw, list):
        diagnostics.append(f"{config_path}: enable is not a list; ignored")
        return frozenset()
    enabled: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            diagnostics.append(f"{config_path}: enable entry {item!r} is not a rule code string; ignored")
            continue
        code = item.strip().upper()
        if code not in _OPT_IN_POLICY_RULES:
            diagnostics.append(f"{config_path}: enable.{code} is not an opt-in rule; ignored")
            continue
        enabled.add(code)
    return frozenset(enabled)


def merge_cli_preset(policy: ValidationPolicy, cli_preset: PresetName | None) -> ValidationPolicy:
    """Return *policy* with an explicit CLI ``--preset`` overriding config preset."""
    if cli_preset is None:
        return policy
    return ValidationPolicy(
        thresholds=policy.thresholds,
        severity=policy.severity,
        ignore=policy.ignore,
        preset=cli_preset,
        enable=policy.enable,
        cli_preset=cli_preset,
        explicit_preset=policy.explicit_preset,
    )


def is_rule_enabled(code: str, policy: ValidationPolicy | None) -> bool:
    """Return whether rule *code* is active under *policy*."""
    from skilllint.rule_registry import get_rule  # noqa: PLC0415

    normalized = code.upper()
    entry = get_rule(normalized)
    is_opt_in = normalized in _OPT_IN_POLICY_RULES or (entry is not None and not entry.default_enabled)
    if not is_opt_in:
        return True
    if policy is None:
        return False
    return policy.preset == "recommended" or normalized in policy.enable


def _load_policy(config_path: Path) -> tuple[ValidationPolicy, list[str]]:
    """Load thresholds, severity, preset, and enable from the existing JSON config.

    Invalid entries fall back to defaults but are reported: a linter config is
    producer input, and silently swallowing a typo hides a real error
    (docs/TYPING_POLICY.md — producer errors must not be silently coerced).

    Returns:
        The policy (defaults for invalid or missing entries) and a list of
        human-readable diagnostics describing every rejected entry.
    """
    defaults = dict(DEFAULT_THRESHOLDS)
    if not config_path.is_file():
        return ValidationPolicy(defaults, {}, {}), []
    try:
        raw = msgspec.json.decode(config_path.read_bytes())
    except (OSError, msgspec.DecodeError) as exc:
        return ValidationPolicy(defaults, {}, {}), [
            f"{config_path}: unreadable or malformed JSON ({exc}); using defaults"
        ]
    if not isinstance(raw, dict):
        return ValidationPolicy(defaults, {}, {}), [f"{config_path}: top-level config is not an object; using defaults"]
    diagnostics: list[str] = []
    thresholds = _parse_thresholds(raw.get("thresholds", {}), config_path, diagnostics)
    severity = _parse_severity(raw.get("severity", {}), config_path, diagnostics)
    has_preset = "preset" in raw
    raw_preset = raw.get("preset", "default")
    preset = _parse_preset(raw_preset, config_path, diagnostics)
    enable = _parse_enable(raw.get("enable", []), config_path, diagnostics)
    return ValidationPolicy(
        thresholds,
        severity,
        _load_ignore_dict(config_path),
        preset=preset,
        enable=enable,
        explicit_preset=preset if has_preset and isinstance(raw_preset, str) and raw_preset in _VALID_PRESETS else None,
    ), diagnostics


def _load_ignore_config(plugin_root: Path) -> IgnoreConfig:
    """Load per-plugin validator ignore config from .claude-plugin/validator.json.

    Args:
        plugin_root: Directory containing .claude-plugin/plugin.json.

    Returns:
        Mapping of relative path prefixes to lists of suppressed error codes.
        Returns empty dict if config file does not exist or cannot be parsed.
    """
    return _load_ignore_dict(plugin_root / ".claude-plugin" / "validator.json")


def _load_skilllint_config(config_file: Path) -> IgnoreConfig:
    """Load ignore config from a .skilllint.json file.

    Args:
        config_file: Path to .skilllint.json.

    Returns:
        Mapping of relative path prefixes to lists of suppressed error codes.
        Returns empty dict if the file does not exist or cannot be parsed.
    """
    return _load_ignore_dict(config_file)


def _resolve_ignore_config(
    path: Path, cache: dict[str, tuple[IgnoreConfig, Path | None]]
) -> tuple[IgnoreConfig, Path | None]:
    """Resolve the ignore config for *path*, walking up the directory tree.

    Checks the cache first (keyed by resolved directory path string). If not
    cached, walks up from ``path`` itself when *path* is already a directory
    (e.g. a plugin root passed directly by ``FileType.PLUGIN`` validation) or
    from ``path.parent`` when *path* is a file, looking for:

    - ``.claude-plugin/plugin.json`` → loads from ``.claude-plugin/validator.json``
      via :func:`_load_ignore_config`.
    - ``.skilllint.json`` → loads the ``ignore`` dict from that file.

    The first match wins. All directories in the walked chain up to the found
    root are populated in *cache* so sibling files in the same tree do not
    re-walk.

    Args:
        path: Absolute path to the file being validated.
        cache: Mutable per-run cache mapping resolved directory path strings to
            ``(ignore_config, config_root)`` tuples.

    Returns:
        Tuple of (ignore_config, config_root). ``config_root`` is the directory
        that contained the config file, used as the base for relative-path
        prefix matching. Both values are empty / ``None`` when nothing is found.
    """
    start_dir = (path if path.is_dir() else path.parent).resolve()
    cache_key = str(start_dir)
    if cache_key in cache:
        return cache[cache_key]

    walked: list[Path] = []
    current = start_dir
    result_config: IgnoreConfig = {}
    result_root: Path | None = None

    while True:
        walked.append(current)
        if (current / ".claude-plugin" / "plugin.json").exists():
            result_config = _load_ignore_config(current)
            result_root = current
            break
        skilllint_cfg = current / _SKILLLINT_CONFIG_FILENAME
        if skilllint_cfg.exists():
            result_config = _load_skilllint_config(skilllint_cfg)
            result_root = current
            break
        parent = current.parent
        if parent == current:
            # Filesystem root reached
            break
        current = parent

    # Populate cache for every directory in the walked chain so sibling files
    # in the same tree skip the upward walk entirely.
    result: tuple[IgnoreConfig, Path | None] = (result_config, result_root)
    for walked_dir in walked:
        dir_key = str(walked_dir)
        if dir_key not in cache:
            cache[dir_key] = result

    return result


def _resolve_policy(
    path: Path, cache: dict[str, tuple[ValidationPolicy, Path | None]]
) -> tuple[ValidationPolicy, Path | None]:
    """Resolve first-match policy using the existing discovery and cache.

    Diagnostics for invalid config are emitted once per config file: they fire
    only on a cache miss (the first file that resolves a given config), so a
    1000-file scan warns once, not once per file. Walks up from ``path``
    itself when *path* is already a directory (a plugin root passed directly
    by ``FileType.PLUGIN`` validation), or from ``path.parent`` when *path*
    is a file -- see ``_resolve_ignore_config`` for the identical rationale.

    Returns:
        The policy and its config root, or defaults and ``None``.
    """
    start_dir = (path if path.is_dir() else path.parent).resolve()
    key = str(start_dir)
    if key in cache:
        return cache[key]
    walked: list[Path] = []
    current = start_dir
    policy = ValidationPolicy(dict(DEFAULT_THRESHOLDS), {}, {})
    root: Path | None = None
    diagnostics: list[str] = []
    while True:
        ancestor_key = str(current)
        # A sibling file already cached this ancestor: reuse it instead of
        # re-walking and re-emitting diagnostics once per sibling skill.
        if ancestor_key in cache:
            policy, root = cache[ancestor_key]
            break
        walked.append(current)
        plugin_cfg = current / ".claude-plugin" / "plugin.json"
        skilllint_cfg = current / _SKILLLINT_CONFIG_FILENAME
        if plugin_cfg.exists():
            policy, diagnostics = _load_policy(current / ".claude-plugin" / "validator.json")
            root = current
            break
        if skilllint_cfg.exists():
            policy, diagnostics = _load_policy(skilllint_cfg)
            root = current
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    for message in diagnostics:
        print(f"Warning: {message}", file=sys.stderr)
    result = (policy, root)
    for directory in walked:
        cache.setdefault(str(directory), result)
    return result


def _is_suppressed(
    ignore_config: IgnoreConfig, file_path: Path, config_root: Path, code: str, *, follow_file_symlinks: bool = True
) -> bool:
    """Check whether an issue code is suppressed for a given file path.

    Matching is by prefix: a key of "skills/python3-development" suppresses the
    code for any file whose path relative to the config root starts with that prefix.

    Args:
        ignore_config: Loaded ignore config mapping prefixes to suppressed codes.
        file_path: Absolute path to the file being validated.
        config_root: Directory containing the resolved config file (plugin root
            or .skilllint.json parent). Used to compute the relative path.
        code: Error code string (e.g. "SK006") to check.
        follow_file_symlinks: Resolve the final file link, unless the finding
            belongs to an installed manifest name rather than its shared target.

    Returns:
        True if this code is suppressed for file_path, False otherwise.
    """
    if not ignore_config:
        return False
    try:
        source = file_path.resolve() if follow_file_symlinks else file_path.parent.resolve() / file_path.name
        rel = source.relative_to(config_root.resolve())
    except ValueError:
        return False
    rel_str = rel.as_posix()
    for prefix, codes in ignore_config.items():
        if not prefix:
            # Empty prefix means suppress globally for all files under this root.
            if code in codes:
                return True
        elif (rel_str == prefix or rel_str.startswith(prefix.rstrip("/") + "/")) and code in codes:
            return True
    return False


def _filter_result_by_ignore(
    result: ValidationResult, file_path: Path, config_root: Path | None, ignore_config: IgnoreConfig
) -> ValidationResult:
    """Return a new ValidationResult with suppressed issues removed.

    Suppressed issues are dropped entirely (not downgraded to info).
    The passed flag is recomputed from the remaining errors.
    A canonical command-map name uses the manifest's config and source path;
    issues with a ``source_location`` pointing to a different path resolve
    against that source path's config; other findings use ``file_path``.

    Args:
        result: Original validation result.
        file_path: Path to the file that was validated.
        config_root: Directory containing the checked path's config, if any.
        ignore_config: Loaded ignore config.

    Returns:
        Filtered ValidationResult (same object if nothing was suppressed).
    """
    normalized_file = os.path.normpath(file_path.absolute())

    def has_distinct_source(issue: ValidationIssue) -> bool:
        return (
            issue.source_location is not None
            and os.path.normpath(issue.source_location.path.absolute()) != normalized_file
        )

    issues = (*result.errors, *result.warnings, *result.info)
    if not ignore_config and not any(
        command_map_name_identity(issue) is not None or has_distinct_source(issue) for issue in issues
    ):
        return result

    source_cache: dict[str, tuple[IgnoreConfig, Path | None]] = {}

    def keep(issue: ValidationIssue) -> bool:
        identity = command_map_name_identity(issue)
        if identity is not None:
            source, _field, _platform = identity
            source_ignore, source_root = _resolve_ignore_config(source, source_cache)
            return source_root is None or not _is_suppressed(
                source_ignore, source, source_root, str(issue.code), follow_file_symlinks=False
            )
        if has_distinct_source(issue) and issue.source_location is not None:
            source_ignore, source_root = _resolve_ignore_config(issue.source_location.path, source_cache)
            return source_root is None or not _is_suppressed(
                source_ignore, issue.source_location.path, source_root, str(issue.code)
            )
        return config_root is None or not _is_suppressed(ignore_config, file_path, config_root, str(issue.code))

    errors = [i for i in result.errors if keep(i)]
    warnings = [i for i in result.warnings if keep(i)]
    info = [i for i in result.info if keep(i)]

    if errors is result.errors and warnings is result.warnings and info is result.info:
        return result

    return ValidationResult(passed=len(errors) == 0, errors=errors, warnings=warnings, info=info)


def policy_options_for_rule(code: str) -> tuple[str, ...]:
    """Return rule-specific policy option bullets derived from policy tables."""
    normalized = code.upper()
    options: list[str] = []
    if normalized in _OPT_IN_POLICY_RULES:
        options.extend(('`preset` (`"recommended"`)', f'`enable` (`["{normalized}"]`)'))
    if normalized in _THRESHOLD_POLICY_RULES:
        default_val = DEFAULT_THRESHOLDS[normalized]
        if normalized == "PL008":
            options.append(
                f"`thresholds.PL008` (default: `{default_val:,}` bytes; "
                f"`{MAX_DEPENDENCY_LOCK_BYTES:,}` bytes for dependency lockfiles)"
            )
        else:
            options.append(f"`thresholds.{normalized}` (default: `{default_val:,}` tokens)")
    if normalized in _SEVERITY_POLICY_RULES:
        if normalized in _PROMOTABLE_TO_ERROR_RULES:
            options.append(f'`severity.{normalized}` (`"error"`, `"warning"`, or `"info"`)')
        else:
            options.append(f'`severity.{normalized}` (`"warning"` or `"info"`)')
    return tuple(options)
