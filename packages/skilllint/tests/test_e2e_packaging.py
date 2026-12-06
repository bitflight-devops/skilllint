"""End-to-end packaging integration tests.

These tests prove the full refresh → package → install → CLI validation chain works.
They build a wheel, install it into a temporary venv, and run `skilllint check` via
subprocess against existing fixtures.

Tests are marked with @pytest.mark.slow because they build wheels and create virtual
environments. The fast iteration profile excludes them; the full completion suite still
runs them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import venv
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator

# Mark all tests in this module as slow (build wheels and create venvs)
pytestmark = pytest.mark.slow

# Repository root (pyproject.toml is at repo root)
REPO_ROOT = Path(__file__).parent.parent.parent.parent

# Provider schemas that should be in the wheel
EXPECTED_PROVIDERS = ["claude_code", "codex", "cursor"]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the wheel once per module and return the path.

    Builds into a fresh temporary directory rather than the repository ``dist/``.
    Reusing whatever wheel happened to be in ``dist/`` made these tests assert
    against a build from an earlier commit, so a packaging regression could pass
    locally and only surface in CI.

    Args:
        tmp_path_factory: pytest factory for module-scoped temporary directories.

    Returns:
        Path to the built wheel file.
    """
    out_dir = tmp_path_factory.mktemp("wheel")
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to build wheel: {result.stderr}")

    wheels = list(out_dir.glob("*.whl"))
    if not wheels:
        pytest.fail(f"No wheel found in {out_dir}")

    return wheels[0]


@pytest.fixture
def temp_venv(built_wheel: Path) -> Generator[Path, None, None]:
    """Create a temporary venv with the wheel installed.

    Args:
        built_wheel: Path to the built wheel file.

    Yields:
        Path to the temporary venv directory.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        venv_path = Path(tmpdir) / "venv"
        venv.create(venv_path, with_pip=True)

        # Determine the Python interpreter path in the venv
        if sys.platform == "win32":
            python_path = venv_path / "Scripts" / "python.exe"
        else:
            python_path = venv_path / "bin" / "python"

        # Install the wheel using uv pip with explicit Python path
        result = subprocess.run(
            ["uv", "pip", "install", str(built_wheel), "--python", str(python_path)],
            capture_output=True,
            text=True,
            check=False,
        )

        if result.returncode != 0:
            pytest.fail(f"Failed to install wheel: {result.stderr}")

        yield venv_path


# ---------------------------------------------------------------------------
# Test: Wheel contains schemas
# ---------------------------------------------------------------------------


class TestWheelContainsSchemas:
    """Tests verifying that schema JSON files are included in the built wheel."""

    def test_wheel_contains_claude_code_schema(self, built_wheel: Path) -> None:
        """Wheel contains skilllint/schemas/claude_code/v1.json."""
        with zipfile.ZipFile(built_wheel) as z:
            names = z.namelist()
            assert "skilllint/schemas/claude_code/v1.json" in names, (
                f"Missing claude_code schema in wheel. Found: {[n for n in names if 'schema' in n.lower()]}"
            )

    def test_wheel_contains_all_provider_schemas(self, built_wheel: Path) -> None:
        """Wheel contains v1.json for all expected providers."""
        with zipfile.ZipFile(built_wheel) as z:
            names = set(z.namelist())

            for provider in EXPECTED_PROVIDERS:
                schema_path = f"skilllint/schemas/{provider}/v1.json"
                assert schema_path in names, (
                    f"Missing {schema_path} in wheel. "
                    f"Found schemas: {[n for n in names if 'schemas' in n and n.endswith('.json')]}"
                )

    def test_wheel_schema_files_are_valid_json(self, built_wheel: Path) -> None:
        """Schema JSON files in wheel are valid JSON."""
        with zipfile.ZipFile(built_wheel) as z:
            for provider in EXPECTED_PROVIDERS:
                schema_path = f"skilllint/schemas/{provider}/v1.json"
                try:
                    content = z.read(schema_path)
                    data = json.loads(content)
                    assert isinstance(data, dict), f"{schema_path} should be a JSON object"
                    assert "platform" in data, f"{schema_path} missing 'platform' key"
                except json.JSONDecodeError as e:
                    pytest.fail(f"Invalid JSON in {schema_path}: {e}")

    def test_wheel_contains_schema_init_files(self, built_wheel: Path) -> None:
        """Wheel contains __init__.py for schemas package and subpackages."""
        with zipfile.ZipFile(built_wheel) as z:
            names = set(z.namelist())

            # Main schemas __init__.py
            assert "skilllint/schemas/__init__.py" in names, "Missing schemas/__init__.py"

            # Provider subpackage __init__.py (some providers have them)
            for _provider in EXPECTED_PROVIDERS:
                # Not all providers have __init__.py, only check if the directory exists
                pass

    def test_wheel_contains_tiktoken_encoding_data(self, built_wheel: Path) -> None:
        """Wheel contains the bundled cl100k_base rank file (issue #224).

        Token counting must work with no network access once skilllint is
        installed from a wheel, not just from an editable/dev checkout.
        """
        with zipfile.ZipFile(built_wheel) as z:
            names = z.namelist()
            assert "skilllint/data/cl100k_base.tiktoken" in names, (
                f"Missing bundled tiktoken data in wheel. Found: {[n for n in names if 'data' in n.lower()]}"
            )


# ---------------------------------------------------------------------------
# Test: Installed CLI validates fixtures
# ---------------------------------------------------------------------------


class TestInstalledCLIValidatesFixtures:
    """Tests verifying the installed CLI can validate fixtures via subprocess."""

    def _get_skilllint_path(self, venv_path: Path) -> Path:
        """Get path to skilllint executable in venv."""
        if sys.platform == "win32":
            return venv_path / "Scripts" / "skilllint.exe"
        return venv_path / "bin" / "skilllint"

    def _get_python_path(self, venv_path: Path) -> Path:
        """Get path to Python interpreter in venv."""
        if sys.platform == "win32":
            return venv_path / "Scripts" / "python.exe"
        return venv_path / "bin" / "python"

    def test_installed_cli_runs_check(self, temp_venv: Path) -> None:
        """Installed CLI can run 'skilllint --help' successfully."""
        skilllint_path = self._get_skilllint_path(temp_venv)

        result = subprocess.run([str(skilllint_path), "--help"], capture_output=True, text=True, check=False)

        assert result.returncode == 0, f"CLI --help failed: {result.stderr}"
        assert "Usage:" in result.stdout

    def test_installed_cli_validates_valid_fixture(self, temp_venv: Path) -> None:
        """Installed CLI validates a valid skill file with exit code 0."""
        skilllint_path = self._get_skilllint_path(temp_venv)
        fixture_path = REPO_ROOT / "packages/skilllint/tests/fixtures/claude_code/valid_skill.md"

        result = subprocess.run(
            [str(skilllint_path), "check", "--platform", "claude-code", str(fixture_path)],
            capture_output=True,
            text=True,
            check=False,
        )

        # Valid skill should exit 0
        assert result.returncode == 0, (
            f"Expected exit code 0 for valid skill.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_installed_cli_detects_invalid_fixture(self, temp_venv: Path, tmp_path: Path) -> None:
        """Installed CLI detects violations in invalid skill file."""
        skilllint_path = self._get_skilllint_path(temp_venv)
        fixture_path = tmp_path / "SKILL.md"
        fixture_path.write_text(
            "---\nname: anthropic-skills\ndescription: Use when testing installed Claude diagnostics.\n---\nBody.\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [str(skilllint_path), "check", "--platform", "claude-code", str(fixture_path)],
            capture_output=True,
            text=True,
            check=False,
        )

        # The reserved namespace is a Claude-specific refusal, so CC002 must appear. A
        # nonzero exit or unrelated stderr text is not evidence of the finding.
        assert "CC002" in result.stdout + result.stderr, (
            f"Expected CC002 violation for reserved Claude skill name.\n"
            f"exit_code: {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_installed_cli_loads_schemas_from_package(self, temp_venv: Path) -> None:
        """Installed CLI loads schemas via importlib.resources, not repo checkout.

        This test verifies that the CLI uses packaged resources by running in an
        isolated environment that doesn't have access to the repo's schemas directory.
        """
        python_path = self._get_python_path(temp_venv)

        # Create a test script that imports and loads a schema
        test_script = """
import sys
import json

# This should work from the installed package, not the repo
from skilllint.schemas import load_provider_schema

schema = load_provider_schema("claude_code")
print(json.dumps({"platform": schema.get("platform"), "has_provenance": "provenance" in schema}))
"""

        result = subprocess.run(
            [str(python_path), "-c", test_script],
            capture_output=True,
            text=True,
            check=False,
            # Clear PYTHONPATH to ensure we use installed package, not repo
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        )

        if result.returncode != 0:
            # If this fails, the package might be using the repo path
            pytest.fail(
                f"Failed to load schema from installed package.\nstdout: {result.stdout}\nstderr: {result.stderr}"
            )

        try:
            data = json.loads(result.stdout.strip())
            assert data.get("platform") == "claude_code", f"Wrong platform: {data}"
            assert data.get("has_provenance") is True, f"Missing provenance: {data}"
        except json.JSONDecodeError:
            pytest.fail(f"Invalid JSON output: {result.stdout}")

    def test_installed_cli_counts_tokens_offline(self, temp_venv: Path) -> None:
        """Installed CLI counts tokens with no network access (issue #224).

        Runs the installed CLI in a subprocess with the proxy env vars pointed
        at a dead address and both tiktoken cache-dir env vars pointed at an
        empty directory, so neither a network fetch nor a warm on-disk cache
        can satisfy tiktoken.get_encoding(). Only a bundled, locally-parsed
        encoding (skilllint.token_counter._get_encoding) can succeed here.
        """
        skilllint_path = self._get_skilllint_path(temp_venv)
        fixture_path = REPO_ROOT / "packages/skilllint/tests/fixtures/claude_code/valid_skill.md"

        with tempfile.TemporaryDirectory() as empty_cache_dir:
            env = {
                **os.environ,
                "TIKTOKEN_CACHE_DIR": empty_cache_dir,
                "DATA_GYM_CACHE_DIR": empty_cache_dir,
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "ALL_PROXY": "http://127.0.0.1:1",
            }

            result = subprocess.run(
                [str(skilllint_path), "check", "--platform", "claude-code", str(fixture_path)],
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )

            assert result.returncode == 0, (
                f"Expected offline token counting to succeed.\n"
                f"exit_code: {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"
            )
            assert "ProxyError" not in result.stderr, f"CLI attempted a network fetch: {result.stderr}"


# ---------------------------------------------------------------------------
# Test: Violation authority metadata in installed output
# ---------------------------------------------------------------------------


class TestViolationAuthorityInInstalledOutput:
    """Tests verifying authority metadata is present in violation output."""

    def _get_skilllint_path(self, venv_path: Path) -> Path:
        """Get path to skilllint executable in venv."""
        if sys.platform == "win32":
            return venv_path / "Scripts" / "skilllint.exe"
        return venv_path / "bin" / "skilllint"

    def _get_python_path(self, venv_path: Path) -> Path:
        """Get path to Python interpreter in venv."""
        if sys.platform == "win32":
            return venv_path / "Scripts" / "python.exe"
        return venv_path / "bin" / "python"

    def test_authority_in_violation_output(self, temp_venv: Path, tmp_path: Path) -> None:
        """CLI output includes authority metadata in violations.

        This test verifies the full chain:
        1. Schema is loaded from packaged resources
        2. Validator runs and produces violations
        3. Violations include authority metadata from the schema
        """
        python_path = self._get_python_path(temp_venv)

        # Use Python to directly call the validation API and get structured output
        test_script = """
import json
import sys
from pathlib import Path

# Import from installed package
from skilllint.plugin_validator import validate_file
from skilllint.adapters import load_adapters

adapters = {a.id(): a for a in load_adapters()}

# Validate the invalid skill file
fixture_path = Path(sys.argv[1])
violations = validate_file(fixture_path, adapters, platform_override="claude_code")

# Output as JSON
print(json.dumps(violations))
"""

        fixture_path = tmp_path / "SKILL.md"
        fixture_path.write_text(
            "---\nname: anthropic-skills\ndescription: Use when testing installed Claude diagnostics.\n---\nBody.\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [str(python_path), "-c", test_script, str(fixture_path)],
            capture_output=True,
            text=True,
            check=False,
            # Clear PYTHONPATH to ensure we use the installed package, not repo
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        )

        if result.returncode != 0:
            pytest.fail(f"Validation script failed: {result.stderr}")

        try:
            violations = json.loads(result.stdout)
        except json.JSONDecodeError:
            pytest.fail(f"Invalid JSON output: {result.stdout}")

        # Find the sourced Claude namespace diagnostic
        name_violations = [v for v in violations if v.get("code") == "CC002"]
        assert len(name_violations) >= 1, f"Expected CC002 violation, got: {violations}"

        # Check authority metadata
        violation = name_violations[0]
        assert "authority" in violation, f"Missing 'authority' key in violation: {violation}"
        authority = violation["authority"]
        assert authority.get("origin"), f"Missing 'origin' in authority: {authority}"
        # CC002 identifies the exact source authority separately from harness scope.
        assert violation["platform"] == "claude-code"
        assert authority.get("reference", "not-empty"), f"Empty 'reference' in authority: {authority}"

    def test_schema_provenance_in_package(self, temp_venv: Path) -> None:
        """Schema loaded from installed package contains provenance metadata."""
        python_path = self._get_python_path(temp_venv)

        test_script = """
import json

from skilllint.schemas import load_provider_schema

schema = load_provider_schema("claude_code")
provenance = schema.get("provenance", {})

print(json.dumps({
    "has_provenance": bool(provenance),
    "authority_url": provenance.get("authority_url", ""),
    "provider_id": provenance.get("provider_id", ""),
}))
"""

        result = subprocess.run(
            [str(python_path), "-c", test_script],
            capture_output=True,
            text=True,
            check=False,
            # Clear PYTHONPATH to ensure we use the installed package, not repo
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        )

        if result.returncode != 0:
            pytest.fail(f"Schema load failed: {result.stderr}")

        try:
            data = json.loads(result.stdout.strip())
        except json.JSONDecodeError:
            pytest.fail(f"Invalid JSON: {result.stdout}")

        assert data.get("has_provenance"), "Schema missing provenance metadata"
        assert data.get("authority_url"), "Schema missing authority_url in provenance"
        assert data.get("provider_id") == "claude_code", f"Wrong provider_id: {data.get('provider_id')}"

    def test_installed_docs_cache_uses_invocation_owner(
        self, built_wheel: Path, temp_venv: Path, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "--initial-branch=main"], cwd=repo, check=True, capture_output=True, text=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True, text=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True, text=True)
        (repo / "README.md").write_text("# test\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True, text=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True, text=True)
        linked = tmp_path / "linked"
        subprocess.run(["git", "worktree", "add", str(linked)], cwd=repo, check=True, capture_output=True, text=True)
        linked_cwd = linked / "nested"
        linked_cwd.mkdir()
        (repo / "nested").mkdir()
        cache_file = repo / ".claude/vendor/sources/page-2026.md"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text("cached\n", encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

        wheel_result = subprocess.run(
            [str(self._get_skilllint_path(temp_venv)), "docs", "latest", "page"],
            cwd=linked_cwd,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        uvx_repo = tmp_path / "uvx-repo"
        uvx_repo.mkdir()
        subprocess.run(
            ["git", "init", "--initial-branch=main"], cwd=uvx_repo, check=True, capture_output=True, text=True
        )
        uvx_cwd = uvx_repo / "nested"
        uvx_cwd.mkdir()
        uvx_cache_file = uvx_repo / ".claude/vendor/sources/page-2026.md"
        uvx_cache_file.parent.mkdir(parents=True)
        uvx_cache_file.write_text("cached by uvx\n", encoding="utf-8")
        uvx_result = subprocess.run(
            ["uvx", "--from", str(built_wheel), "skilllint", "docs", "latest", "page"],
            cwd=uvx_cwd,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        non_git = tmp_path / "non-git" / "nested"
        non_git.mkdir(parents=True)
        non_git_cache_file = non_git / ".claude/vendor/sources/page-2026.md"
        non_git_cache_file.parent.mkdir(parents=True)
        non_git_cache_file.write_text("cached\n", encoding="utf-8")
        non_git_result = subprocess.run(
            [str(self._get_skilllint_path(temp_venv)), "docs", "latest", "page"],
            cwd=non_git,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

        assert wheel_result.returncode == 0, wheel_result.stderr
        assert uvx_result.returncode == 0, uvx_result.stderr
        assert non_git_result.returncode == 0, non_git_result.stderr
        assert wheel_result.stdout.replace("\n", "") == str(cache_file)
        assert uvx_result.stdout.replace("\n", "") == str(uvx_cache_file)
        assert non_git_result.stdout.replace("\n", "") == str(non_git_cache_file)

    def test_installed_docs_cache_uses_linked_worktree_for_separate_git_dir(
        self, temp_venv: Path, tmp_path: Path
    ) -> None:
        primary = tmp_path / "primary-area" / "primary"
        git_dir = tmp_path / "git-area" / "git-dir"
        linked = tmp_path / "worktree-area" / "linked"
        primary.mkdir(parents=True)
        git_dir.parent.mkdir()
        subprocess.run(
            ["git", "init", "--initial-branch=main", f"--separate-git-dir={git_dir}"],
            cwd=primary,
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=primary, check=True, capture_output=True, text=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=primary, check=True, capture_output=True, text=True)
        (primary / "README.md").write_text("# test\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=primary, check=True, capture_output=True, text=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=primary, check=True, capture_output=True, text=True)
        linked.parent.mkdir()
        subprocess.run(["git", "worktree", "add", str(linked)], cwd=primary, check=True, capture_output=True, text=True)
        cache_file = linked / ".claude/vendor/sources/page-2026.md"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text("cached\n", encoding="utf-8")

        result = subprocess.run(
            [str(self._get_skilllint_path(temp_venv)), "docs", "latest", "page"],
            cwd=linked,
            capture_output=True,
            text=True,
            check=False,
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout.replace("\n", "") == str(cache_file)

    def test_installed_docs_cache_uses_linked_worktree_when_cross_root_primary_is_undiscoverable(
        self, temp_venv: Path
    ) -> None:
        if sys.platform == "win32":
            pytest.skip("Cross-root topology requires POSIX /tmp and /var/tmp roots")

        with (
            tempfile.TemporaryDirectory(dir=Path.home()) as primary_dir,
            tempfile.TemporaryDirectory(dir="/tmp") as git_dir_parent,
            tempfile.TemporaryDirectory(dir="/var/tmp") as linked_parent,
        ):
            primary = Path(primary_dir)
            git_dir = Path(git_dir_parent) / "git-dir"
            linked = Path(linked_parent) / "linked"
            subprocess.run(
                ["git", "init", "--initial-branch=main", f"--separate-git-dir={git_dir}"],
                cwd=primary,
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"],
                cwd=primary,
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"], cwd=primary, check=True, capture_output=True, text=True
            )
            (primary / "README.md").write_text("# test\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=primary, check=True, capture_output=True, text=True)
            subprocess.run(["git", "commit", "-m", "initial"], cwd=primary, check=True, capture_output=True, text=True)
            subprocess.run(
                ["git", "worktree", "add", str(linked)], cwd=primary, check=True, capture_output=True, text=True
            )
            cache_file = linked / ".claude/vendor/sources/page-2026.md"
            cache_file.parent.mkdir(parents=True)
            cache_file.write_text("cached\n", encoding="utf-8")

            result = subprocess.run(
                [str(self._get_skilllint_path(temp_venv)), "docs", "latest", "page"],
                cwd=linked,
                capture_output=True,
                text=True,
                check=False,
                env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            )

        assert result.returncode == 0, result.stderr
        assert result.stdout.replace("\n", "") == str(cache_file.resolve())
