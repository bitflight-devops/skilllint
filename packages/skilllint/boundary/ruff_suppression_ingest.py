"""Validate the Ruff catalog, notebook, and configuration suppression inputs."""

from __future__ import annotations

import tomllib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

_PYTHON_MAGICS = frozenset({
    "%%capture",
    "%%debug",
    "%%ipytest",
    "%%prun",
    "%%pypy",
    "%%python",
    "%%python3",
    "%%time",
    "%%timeit",
})


class RuffRule(BaseModel):
    """Rule identifiers and category from the Ruff CLI catalog."""

    model_config = ConfigDict(strict=True, frozen=True)

    name: str
    code: str | None
    category: str | None = None


_RUFF_CATALOG = TypeAdapter(list[RuffRule])


def parse_ruff_catalog(raw: bytes) -> list[RuffRule]:
    """Validate the catalog fields used to resolve rule selectors.

    Returns:
        Typed Ruff catalog entries.
    """
    return _RUFF_CATALOG.validate_json(raw, strict=True)


class _LanguageInfo(BaseModel):
    name: str


class _KernelSpec(BaseModel):
    language: str | None = None


class _NotebookMetadata(BaseModel):
    language_info: _LanguageInfo | None = None
    kernelspec: _KernelSpec | None = None


class _EditorMetadata(BaseModel):
    language_id: str = Field(alias="languageId")


class _CellMetadata(BaseModel):
    vscode: _EditorMetadata | None = None


class _Cell(BaseModel):
    cell_type: Literal["code", "markdown", "raw"]
    metadata: _CellMetadata
    source: str | list[str]


class _Notebook(BaseModel):
    cells: list[_Cell]
    metadata: _NotebookMetadata


def _notebook_language(metadata: _NotebookMetadata) -> str | None:
    if metadata.language_info is not None:
        return metadata.language_info.name
    if metadata.kernelspec is not None:
        return metadata.kernelspec.language
    return "python"


def _python_cell_sources(cells: list[_Cell]) -> list[str]:
    sources = []
    for cell in cells:
        editor = cell.metadata.vscode
        if cell.cell_type != "code" or (editor is not None and editor.language_id != "python"):
            continue
        source = cell.source if isinstance(cell.source, str) else "".join(cell.source)
        if any(
            token[0] not in _PYTHON_MAGICS
            for line in source.splitlines()
            if (token := line.split(maxsplit=1)) and token[0].startswith("%%")
        ):
            continue
        sources.append(source + "\n")
    return sources


def parse_notebook_source(raw: bytes) -> bytes:
    """Read the Python code cells used by Ruff from a notebook snapshot.

    Returns:
        Concatenated Python source, or empty source for an absent or non-Python notebook.
    """
    if not raw:
        return b""
    notebook = _Notebook.model_validate_json(raw, strict=True)
    if _notebook_language(notebook.metadata) != "python":
        return b""
    return "".join(_python_cell_sources(notebook.cells)).encode()


class RuffSettings(BaseModel):
    """Local Ruff settings that participate in suppression comparisons."""

    model_config = ConfigDict(strict=True, frozen=True)

    select: list[str] | None = None
    extend_select: list[str] = Field(default_factory=list, alias="extend-select")
    ignore: list[str] = Field(default_factory=list)
    extend_ignore: list[str] = Field(default_factory=list, alias="extend-ignore")
    per_file_ignores: dict[str, list[str]] = Field(default_factory=dict, alias="per-file-ignores")
    extend_per_file_ignores: dict[str, list[str]] = Field(default_factory=dict, alias="extend-per-file-ignores")
    preview: bool | None = None


class _RuffConfig(RuffSettings):
    lint: RuffSettings = Field(default_factory=RuffSettings)


class _ProjectTools(BaseModel):
    ruff: _RuffConfig = Field(default_factory=_RuffConfig)


class _Pyproject(BaseModel):
    tool: _ProjectTools = Field(default_factory=_ProjectTools)


def parse_ruff_config(raw: bytes, *, pyproject: bool) -> RuffSettings:
    """Validate Ruff settings and apply lint-table precedence over legacy keys.

    Returns:
        The settings used in the suppression policy.
    """
    document = tomllib.loads(raw.decode())
    config = (
        _Pyproject.model_validate(document, strict=True).tool.ruff
        if pyproject
        else _RuffConfig.model_validate(document)
    )
    legacy = config.model_dump(exclude={"lint"}, exclude_unset=True, by_alias=True)
    settings = config.lint.model_dump(exclude_unset=True, by_alias=True)
    return RuffSettings.model_validate(legacy | settings)
