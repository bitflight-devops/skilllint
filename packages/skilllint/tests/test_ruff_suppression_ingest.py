from __future__ import annotations

import pytest
from pydantic import ValidationError

from skilllint.boundary.ruff_suppression_ingest import parse_ruff_catalog


def test_ruff_catalog_rejects_an_invalid_code_and_accepts_a_symbolic_only_rule() -> None:
    with pytest.raises(ValidationError, match=r"0\.code"):
        parse_ruff_catalog(b'[{"name":"unused-import","code":42}]')

    catalog = parse_ruff_catalog(
        b'[{"name":"unused-import","code":"F401"},{"name":"pytest-fixture-autouse","code":null}]'
    )
    assert [(rule.name, rule.code) for rule in catalog] == [("unused-import", "F401"), ("pytest-fixture-autouse", None)]
