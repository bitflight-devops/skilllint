from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.check_documentation_contract import _validate_links, validate_documentation_contract


def test_maintained_documents_have_owners_and_valid_links() -> None:
    assert validate_documentation_contract() == []


def test_new_tracked_document_is_checked_using_its_recorded_owner(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    new_doc = docs / "new.md"
    new_doc.write_text("# New guide\n\n[Details](#new-guide)\n", encoding="utf-8")
    owners = docs / "documentation-ownership.toml"
    owners.write_text("[owners]\n", encoding="utf-8")
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "docs"], cwd=tmp_path, check=True)

    assert "unowned=['docs/new.md']" in "\n".join(validate_documentation_contract(tmp_path))
    owners.write_text('[owners]\n"docs/new.md" = "New guide"\n', encoding="utf-8")
    assert validate_documentation_contract(tmp_path) == []

    new_doc.write_text("# Renamed\n\n[Details](#new-guide)\n[Deleted guide](deleted.md)\n", encoding="utf-8")
    assert validate_documentation_contract(tmp_path) == [
        "docs/new.md: missing anchor #new-guide",
        "docs/new.md: missing link deleted.md",
    ]


def test_extensionless_local_links_are_validated(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("[License](LICENSE)\n", encoding="utf-8")
    (tmp_path / "LICENSE").write_text("license\n", encoding="utf-8")

    assert _validate_links("README.md", "[License](LICENSE)", tmp_path) == []
    assert _validate_links("README.md", "[Missing](CONTRIBUTING)", tmp_path)


def test_fragment_only_links_resolve_against_current_document(tmp_path: Path) -> None:
    document = tmp_path / "README.md"
    document.write_text("# Usage\n\n[Usage](#usage)\n", encoding="utf-8")

    assert _validate_links("README.md", "[Usage](#usage)", tmp_path) == []
    assert _validate_links("README.md", "[Missing](#missing)", tmp_path)
