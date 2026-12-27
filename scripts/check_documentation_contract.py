"""Check the repository's maintained documentation contract."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from marko import Markdown
from readme_renderer.markdown import render

ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which("git") or "git"
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SOURCE_FRAGMENT = re.compile(r"L\d+(?:C\d+)?(?:-L\d+(?:C\d+)?)?")


class _RenderedMarkdown(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.anchors: set[str] = set()
        self._heading_ids: set[str] = set()
        self._heading: list[str] | None = None
        self.feed(Markdown(extensions=["gfm"]).convert(text))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        target = attributes.get("href") if tag == "a" else attributes.get("src") if tag == "img" else None
        if target is not None:
            self.links.append(target)
        identifier = attributes.get("id") or (attributes.get("name") if tag == "a" else None)
        if identifier:
            self.anchors.add(identifier)
        if tag in HEADING_TAGS:
            self._heading = []

    def handle_data(self, data: str) -> None:
        if self._heading is not None:
            self._heading.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag not in HEADING_TAGS or self._heading is None:
            return
        label = "".join(self._heading).strip().lower().replace(" ", "-")
        base = "".join(c for c in label if c in "-_" or c.isalnum() or unicodedata.category(c).startswith("M"))
        identifier = base
        suffix = 1
        while identifier in self._heading_ids:
            identifier = f"{base}-{suffix}"
            suffix += 1
        self._heading_ids.add(identifier)
        self.anchors.add(identifier)
        self._heading = None


def _tracked(root: Path) -> set[str]:
    result = subprocess.run([GIT, "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True)
    return {path for path in result.stdout.split("\0") if path}


def _narrative(tracked: set[str]) -> set[str]:
    return {
        p
        for p in tracked
        if p in {"AGENTS.md", "CLAUDE.md", "README.md"}
        or (p.startswith("docs/") and p.endswith(".md"))
        or p in {"plugins/agentskills-skilllint/README.md", "plugins/agentskills-skilllint/skills/skilllint/SKILL.md"}
    }


def _validate_links(path: str, text: str, root: Path) -> list[str]:
    errors: list[str] = []
    root = root.resolve()
    source = (root / path).resolve()
    anchors: dict[Path, set[str]] = {}
    for raw in _RenderedMarkdown(text).links:
        url = urlsplit(raw)
        link, anchor = unquote(url.path), unquote(url.fragment)
        if url.scheme or url.netloc or link == "url" or any(token in link for token in "*[]{}"):
            continue
        base = root if link.startswith("/") else source.parent
        destination = (base / link.lstrip("/")).resolve() if link else source
        if not destination.is_relative_to(root) or not destination.exists():
            errors.append(f"{path}: missing link {raw}")
        elif (
            anchor
            and not SOURCE_FRAGMENT.fullmatch(anchor)
            and destination.is_file()
            and destination.suffix.lower() in {".md", ".markdown"}
        ):
            if destination not in anchors:
                anchors[destination] = _RenderedMarkdown(destination.read_text(encoding="utf-8")).anchors
            if anchor not in anchors[destination]:
                errors.append(f"{path}: missing anchor {raw}")
    return errors


def validate_documentation_contract(root: Path = ROOT) -> list[str]:
    """Return violations in the maintained file inventory and local links."""
    errors: list[str] = []
    narrative = _narrative(_tracked(root))
    ownership_path = root / "docs/documentation-ownership.toml"
    try:
        owners = tomllib.loads(ownership_path.read_text(encoding="utf-8"))["owners"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
        return [f"cannot load ownership: {exc}"]
    owned = set(owners)
    if narrative != owned:
        errors.append(
            f"documentation ownership mismatch: unowned={sorted(narrative - owned)} untracked={sorted(owned - narrative)}"
        )
    values = list(owners.values())
    if len(values) != len(set(values)):
        errors.append("ownership topics must be unique")
    for path in sorted(narrative):
        target = root / path
        if not target.is_file():
            errors.append(f"missing maintained document: {path}")
            continue
        errors.extend(_validate_links(path, target.read_text(encoding="utf-8"), root))
    return errors


def _artifact_readmes(directory: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for artifact in (*directory.glob("*.whl"), *directory.glob("*.tar.gz")):
        if artifact.suffix == ".whl":
            with zipfile.ZipFile(artifact) as archive:
                names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
                metadata = archive.read(names[0]).decode() if names else ""
        else:
            with tarfile.open(artifact) as archive:
                member = next((m for m in archive.getmembers() if m.name.endswith("/PKG-INFO")), None)
                stream = archive.extractfile(member) if member else None
                metadata = stream.read().decode() if stream else ""
        description = metadata.split("\n\n", 1)[1] if "\n\n" in metadata else ""
        result[artifact.name] = description.rstrip() + "\n"
    return result


def _artifact_results(directory: Path) -> tuple[dict[str, object], list[str]]:
    expected = (ROOT / "README.md").read_text(encoding="utf-8")
    results: dict[str, object] = {"artifacts": {}}
    errors: list[str] = []
    for name, description in _artifact_readmes(directory).items():
        match = description == expected
        rendered = render(description) is not None
        results["artifacts"][name] = {"long_description_matches": match, "rendered": rendered}
        if not match:
            errors.append(f"{name}: long description differs from README.md")
        if not rendered:
            errors.append(f"{name}: long description does not render")
    if not results["artifacts"]:
        errors.append("no wheel or sdist artifacts found")
    return results, errors


def main() -> int:
    """Run the contract checker and optional evidence modes.

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--external-json", type=Path)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--render-json", type=Path)
    args = parser.parse_args()
    errors = validate_documentation_contract()
    if args.external_json:
        links: list[dict[str, str]] = []
        for path in sorted(_narrative(_tracked(ROOT))):
            text = (ROOT / path).read_text(encoding="utf-8")
            links.extend(
                {"url": raw, "source": path, "status": "unverified"}
                for raw in _RenderedMarkdown(text).links
                if urlsplit(raw).scheme in {"http", "https"}
            )
        args.external_json.write_text(json.dumps({"links": links}, indent=2) + "\n", encoding="utf-8")
    if args.artifacts or args.render_json:
        if not args.artifacts or not args.render_json:
            errors.append("--artifacts and --render-json must be provided together")
        else:
            artifact_results, artifact_errors = _artifact_results(args.artifacts)
            errors.extend(artifact_errors)
            args.render_json.write_text(json.dumps(artifact_results, indent=2) + "\n", encoding="utf-8")
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
