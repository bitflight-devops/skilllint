"""Plugin source-tree enumeration for byte-budget and source-bundle checks."""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePath

from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

from .models import SourceEntry
from .scan_runtime import EXCLUDED_DIR_NAMES, _is_ignored, _load_ignore_patterns


def _has_symlink_component(plugin_abs: Path, rel_path: Path) -> bool:
    """Return True if any directory segment between *plugin_abs* and *rel_path* is a symlink."""
    current = plugin_abs
    for part in rel_path.parts[:-1]:
        current /= part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                return True
        except OSError:
            return True
    return False


def _iter_git_plugin_candidates(plugin_root: Path, plugin_abs: Path) -> list[Path] | None:
    try:
        repo = Repo(plugin_abs, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError):
        return None
    repo_root = Path(repo.working_tree_dir).resolve() if repo.working_tree_dir is not None else None
    plugin_real = plugin_root.resolve()
    if repo_root is None or not plugin_real.is_relative_to(repo_root):
        return None
    rel_prefix = plugin_real.relative_to(repo_root).as_posix()
    ls_args = ["-z", "--cached", "--others", "--exclude-standard"]
    if rel_prefix != ".":
        ls_args.extend(["--", f":(literal){rel_prefix}"])
    try:
        raw = repo.git.ls_files(*ls_args, stdout_as_string=False, strip_newline_in_stdout=False)
        if not isinstance(raw, bytes):
            return None
        return [
            plugin_abs / (repo_root / os.fsdecode(item)).relative_to(plugin_real) for item in raw.split(b"\0") if item
        ]
    except (GitCommandError, ValueError):
        return None


def _iter_plugin_candidate_paths(plugin_root: Path) -> list[Path]:
    """Return candidate paths under *plugin_root* via git index/worktree or pruned os.walk."""
    plugin_abs = Path(os.path.normpath(plugin_root.absolute()))
    git_candidates = _iter_git_plugin_candidates(plugin_root, plugin_abs)
    if git_candidates is not None:
        return git_candidates

    candidates: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(plugin_root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]
        base = Path(dirpath)
        candidates.extend(base / name for name in filenames)
    return candidates


def enumerate_plugin_source_files(plugin_root: Path) -> list[SourceEntry]:
    """Enumerate regular non-symlinked source files in *plugin_root* with worktree byte sizes.

    Uses ``git`` tracked + untracked-non-ignored files when inside a Git
    repository, or ``os.walk(followlinks=False)`` otherwise, applying
    ``EXCLUDED_DIR_NAMES`` and ``.pluginvalidatorignore`` uniformly on both
    branches and skipping symlinks (files and intermediate directories) via
    ``lstat()``.
    """
    if not plugin_root.is_dir():
        return []
    plugin_abs = Path(os.path.normpath(plugin_root.absolute()))
    ignore_patterns = _load_ignore_patterns()
    entries: list[SourceEntry] = []
    seen_rel: set[str] = set()

    for candidate in _iter_plugin_candidate_paths(plugin_root):
        candidate_abs = Path(os.path.normpath(candidate.absolute()))
        if not candidate_abs.is_relative_to(plugin_abs):
            continue
        rel_obj = candidate_abs.relative_to(plugin_abs)
        rel_path = rel_obj.as_posix()
        if not rel_path or rel_path == "." or rel_path in seen_rel:
            continue
        if any(part in EXCLUDED_DIR_NAMES for part in PurePath(rel_path).parts[:-1]):
            continue
        if _has_symlink_component(plugin_abs, rel_obj):
            continue
        if ignore_patterns and _is_ignored(candidate, ignore_patterns):
            continue
        try:
            st = candidate.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        seen_rel.add(rel_path)
        entries.append(SourceEntry(path=candidate, rel_path=rel_path, size_bytes=st.st_size))

    return sorted(entries, key=lambda entry: entry.rel_path)


__all__ = ["enumerate_plugin_source_files"]
