"""Rule-set constants for the skilllint rules package."""

from __future__ import annotations

# Registered series, including CC skill metadata and CB executable-content
# checks derived from the Claude Code skills/permissions references.
# CM001 is scoped out — reserved, no validator logic (P038 architect spec §9).
# Sources: P038 architect spec section 8; issue #132.
EXPECTED_SERIES: frozenset[str] = frozenset({
    "AG",
    "AS",
    "CC",
    "CB",
    "FM",
    "PA",
    "SK",
    "LK",
    "PD",
    "PL",
    "HK",
    "NR",
    "SL",
    "TC",
    "PR",
    "CU",
    "CX",
})

# Derived from EXPECTED_SERIES so the count never drifts from the canonical set.
MIN_REGISTERED_SERIES: int = len(EXPECTED_SERIES)
