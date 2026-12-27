from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "uvu"


@pytest.mark.parametrize("add_status", [0, 3])
def test_add_runs_when_dependency_was_not_previously_declared(tmp_path: Path, add_status: int) -> None:
    uv = tmp_path / "uv"
    uv.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*"\nif [ "$1" = remove ]; then exit 1; fi\nexit "$ADD_STATUS"\n', encoding="utf-8"
    )
    uv.chmod(0o755)
    result = subprocess.run(
        ["sh", str(SCRIPT), "--group", "dev", "new-package"],
        cwd=tmp_path,
        env={**os.environ, "PATH": os.pathsep.join((str(tmp_path), os.environ["PATH"])), "ADD_STATUS": str(add_status)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.stdout.splitlines() == ["remove --group dev new-package", "add --group dev new-package"]
    assert result.returncode == add_status
