"""Check the release event and OIDC requirements for publishing to PyPI."""

from __future__ import annotations

import re
from pathlib import Path

from ruamel.yaml import YAML

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
TRUSTED_WORKFLOW = "publish.yml"
UV_PUBLISH = re.compile(r"^[ \t]*(?:exec[ \t]+)?uv[ \t]+publish(?:[ \t]|$)", re.MULTILINE)


def _runs_on_published_release(events: object) -> bool:
    if isinstance(events, str):
        return events == "release"
    if isinstance(events, list):
        return "release" in events
    if not isinstance(events, dict) or "release" not in events:
        return False
    release = events["release"]
    return release is None or (isinstance(release, dict) and "published" in release.get("types", ["published"]))


def test_one_release_publisher_can_request_an_oidc_token() -> None:
    yaml = YAML(typ="safe")
    publishers: list[tuple[Path, str, object]] = []
    for path in sorted(WORKFLOWS.iterdir()):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        workflow = yaml.load(path.read_text(encoding="utf-8"))
        if not _runs_on_published_release(workflow.get("on")):
            continue
        for job_id, job in workflow["jobs"].items():
            if any(UV_PUBLISH.search(step.get("run", "")) for step in job.get("steps", [])):
                permissions = job.get("permissions", workflow.get("permissions"))
                publishers.append((path, job_id, permissions))

    jobs = [f"{path.name}:{job_id}" for path, job_id, _ in publishers]
    assert len(publishers) == 1, f"expected one publisher for release:published, found {jobs}"
    path, job_id, permissions = publishers[0]
    assert path.name == TRUSTED_WORKFLOW, (
        f"PyPI's trusted publisher is registered for {TRUSTED_WORKFLOW}, found {path.name}"
    )
    assert permissions == "write-all" or (isinstance(permissions, dict) and permissions.get("id-token") == "write"), (
        f"{path.name}:{job_id} needs id-token: write for PyPI trusted publishing"
    )
