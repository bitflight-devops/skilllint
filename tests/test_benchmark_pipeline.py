from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pytest_mock import MockerFixture
from scripts import bench_io

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_io_benchmark_records_lint_runs_past_the_old_cutoff(
    tmp_path: Path, mocker: MockerFixture, exit_code: int
) -> None:
    duration = 31.0  # The previous per-sample timeout was 30 seconds.

    def complete(
        command: list[str], *, timeout: float | None = None, **options: object
    ) -> subprocess.CompletedProcess[str]:
        if timeout is not None and timeout < duration:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, exit_code, "", "")

    mocker.patch.object(bench_io.shutil, "which", return_value="skilllint")
    mocker.patch.object(bench_io.subprocess, "run", side_effect=complete)
    mocker.patch.object(bench_io, "time").perf_counter.side_effect = [0.0, duration]

    assert bench_io.run_benchmark(tmp_path, runs=1)["scan_mean_ms"] == 31_000


def test_io_benchmark_rejects_usage_errors(tmp_path: Path, mocker: MockerFixture) -> None:
    mocker.patch.object(bench_io.shutil, "which", return_value="skilllint")
    mocker.patch.object(bench_io.subprocess, "run", return_value=subprocess.CompletedProcess([], 2, "", "usage error"))

    with pytest.raises(subprocess.CalledProcessError) as raised:
        bench_io.run_benchmark(tmp_path, runs=1)

    assert raised.value.returncode == 2


def test_fix_benchmark_starts_every_run_with_the_original_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = tmp_path / "SKILL.md"
    fixture.write_text("original", encoding="utf-8")
    starts: list[str] = []

    def fix(directory: Path, skilllint_exe: str, *, fix: bool) -> float:
        assert fix
        skill = directory / fixture.name
        starts.append(skill.read_text(encoding="utf-8"))
        skill.write_text("fixed", encoding="utf-8")
        return 0.1

    monkeypatch.setattr(bench_io.shutil, "which", lambda _: "skilllint")
    monkeypatch.setattr(bench_io, "_run_once", fix)

    result = bench_io.run_benchmark(tmp_path, runs=2, mode="fix")

    assert result["runs"] == 2
    assert starts == ["original", "original"]
    assert fixture.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("artifact_format", ["raw", "github-action-benchmark"])
def test_benchmark_ratio_consumes_producer_output(tmp_path: Path, artifact_format: str) -> None:
    compare = tmp_path / "compare.json"
    base = tmp_path / "base.json"
    for path, duration in ((compare, 1500.0), (base, 1000.0)):
        metrics: dict[str, float | int | str] = {
            "mode": "scan",
            "scan_min_ms": duration,
            "scan_mean_ms": duration,
            "scan_max_ms": duration,
            "file_count": 200,
        }
        payload = (
            bench_io.build_gh_benchmark_array(metrics) if artifact_format == "github-action-benchmark" else metrics
        )
        path.write_text(json.dumps(payload), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "bench_ratio.py"), "--compare", str(compare), "--base", str(base)],
        capture_output=True,
        text=True,
        check=True,
    )

    assert "compare=1.50s" in result.stdout
    assert "base=1.00s" in result.stdout
    assert "ratio=1.500x (50.0% slower)" in result.stdout


def test_benchmark_comment_keeps_one_sided_metrics_and_reports_unreadable_input(tmp_path: Path) -> None:
    compare = tmp_path / "compare.json"
    base = tmp_path / "base.json"
    unreadable = tmp_path / "unreadable.json"
    output = tmp_path / "benchmark.md"
    compare.write_text(json.dumps([{"name": "compare_only", "value": 3, "unit": "ms"}]), encoding="utf-8")
    base.write_text(json.dumps([{"name": "base_only", "value": 2, "unit": "ms"}]), encoding="utf-8")
    unreadable.write_bytes(b"\xff")

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "bench_comment.py"),
            "--scenario",
            f"scan:{compare}:{base}",
            "--scenario",
            f"partial:{unreadable}:{base}",
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    scan, partial = output.read_text(encoding="utf-8").split("### partial")
    assert "| `base_only` | 2.0 ms | — | — |" in scan
    assert "| `compare_only` | — | 3.0 ms | — |" in scan
    assert "| `base_only` | 2.0 ms | — | — |" in partial
    assert "could not read partial compare file" in result.stderr
