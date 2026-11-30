"""Job sources: export them, split notebooks into cells, follow their references."""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field

from .api import ApiError, dbfs_api_path

_HEADER = re.compile(r"^(?:#|--|//) Databricks notebook source\s*$")
_SEPARATOR = re.compile(r"^(?:#|--|//) COMMAND -+\s*$")
_MAGIC_LINE = re.compile(r"^(?:#|--|//) MAGIC ?(?P<body>.*)$")
_CELL_MAGICS = {
    "%python": "python", "%sql": "sql", "%scala": "scala", "%r": "r",
    "%md": "markdown", "%md-sandbox": "markdown", "%sh": "shell", "%fs": "fs",
}
_EXTENSION_LANGUAGES = {
    ".py": "python", ".sql": "sql", ".scala": "scala", ".r": "r",
    ".sh": "shell", ".bash": "shell", ".txt": "text",
}
_CLOUD_SCHEMES = ("s3://", "s3a://", "s3n://", "abfss://", "abfs://", "wasbs://", "gs://", "adl://")
COMMENT_PREFIXES = {
    "python": ("#",), "sql": ("--",), "scala": ("//", "/*", "*"), "r": ("#",), "shell": ("#",),
}
ANALYZED_LANGUAGES = frozenset({"python", "sql", "scala", "r", "shell"})


def origin_of(path: str) -> str:
    """Where a path lives: workspace, dbfs, volume, cloud, or relative (a Git source)."""
    if path.startswith(("dbfs:", "/dbfs/")):
        return "dbfs"
    if path.startswith("/Volumes/"):
        return "volume"
    if path.startswith(_CLOUD_SCHEMES):
        return "cloud"
    if path.startswith("/"):
        return "workspace"
    return "relative"


def language_for_path(path: str, default: str = "python") -> str:
    return _EXTENSION_LANGUAGES.get(posixpath.splitext(path)[1].lower(), default)


@dataclass(frozen=True)
class SourceLine:
    number: int  # 1-based line in the exported file
    cell: int  # 1-based cell index
    cell_line: int  # 1-based line within the cell, as the notebook editor shows it
    text: str  # code with any MAGIC prefix removed


@dataclass(frozen=True)
class Cell:
    index: int
    language: str
    lines: tuple[SourceLine, ...]


@dataclass
class SourceFile:
    path: str
    language: str  # the notebook's default language, or the file's language
    kind: str  # "notebook" | "file" | "sql_file" | "init_script" | "requirements"
    text: str
    origin: str = "workspace"
    truncated: bool = False

    @property
    def is_notebook(self) -> bool:
        return self.kind == "notebook"

    def cells(self) -> list[Cell]:
        return split_cells(self.text, self.language)


def split_cells(text: str, default_language: str) -> list[Cell]:
    raw_lines = text.split("\n")
    if not raw_lines or not _HEADER.match(raw_lines[0]):
        cell = _make_cell(1, default_language, list(enumerate(raw_lines, start=1)))
        return [cell] if cell.lines else []
    cells: list[Cell] = []
    current: list[tuple[int, str]] = []
    index = 1
    for number, line in enumerate(raw_lines[1:], start=2):
        if _SEPARATOR.match(line):
            cells.append(_make_cell(index, default_language, current))
            index += 1
            current = []
        else:
            current.append((number, line))
    cells.append(_make_cell(index, default_language, current))
    return [cell for cell in cells if cell.lines]


def _make_cell(index: int, default_language: str, numbered: list[tuple[int, str]]) -> Cell:
    # The exporter puts blank lines around separators that aren't part of the cell.
    while numbered and not numbered[0][1].strip():
        numbered.pop(0)
    while numbered and not numbered[-1][1].strip():
        numbered.pop()
    language = default_language
    magic = bool(numbered) and all(_MAGIC_LINE.match(line) for _, line in numbered)
    bodies = [
        (number, _MAGIC_LINE.match(line)["body"] if magic else line) for number, line in numbered
    ]
    if magic:
        first_number, first = bodies[0]
        parts = first.strip().split(maxsplit=1)
        if parts and parts[0] in _CELL_MAGICS:
            language = _CELL_MAGICS[parts[0]]
            bodies[0] = (first_number, parts[1] if len(parts) > 1 else "")
    lines = tuple(
        SourceLine(number, index, position, body)
        for position, (number, body) in enumerate(bodies, start=1)
    )
    return Cell(index, language, lines)


_RUN_MAGIC = re.compile(r"""^%run\s+(?:"(?P<double>[^"]+)"|'(?P<single>[^']+)'|(?P<bare>\S+))""")
_PIP_MAGIC = re.compile(r"^%pip\s+install\s+(?P<args>.+)$")
_NOTEBOOK_RUN_CALL = re.compile(r"\bdbutils\.notebook\.run\(\s*(?P<first>[^,)]*)")
_STRING_LITERAL = re.compile(r"""^(?P<quote>["'])(?P<value>[^"']+)(?P=quote)$""")
_URI_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:")
_PATH_START = ("/", "./", "../", "dbfs:")


@dataclass(frozen=True)
class Reference:
    """A file a source pulls in: a notebook it runs, or a requirements file or wheel it installs."""

    kind: str  # "notebook" | "requirements" | "wheel"
    target: str | None  # None when the path is only known at run time
    cell: int
    line: int  # within the cell

    @property
    def where(self) -> str:
        return f"cell {self.cell}, line {self.line}"


def find_references(text: str, default_language: str) -> list[Reference]:
    """Notebooks run with %run or dbutils.notebook.run, and files given to %pip install."""
    references: list[Reference] = []
    for cell in split_cells(text, default_language):
        comment_prefixes = COMMENT_PREFIXES.get(cell.language, ())
        for line in cell.lines:
            code = line.text.strip()
            if not code or code.startswith(comment_prefixes):
                continue
            run = _RUN_MAGIC.match(code)
            if run:
                target = run["double"] or run["single"] or run["bare"]
                references.append(Reference("notebook", target, cell.index, line.cell_line))
                continue
            pip = _PIP_MAGIC.match(code)
            if pip:
                references.extend(_pip_references(pip["args"], cell.index, line.cell_line))
                continue
            for call in _NOTEBOOK_RUN_CALL.finditer(code):
                # Only a plain string literal is a static path; variables and f-strings aren't.
                literal = _STRING_LITERAL.match(call["first"].strip())
                references.append(
                    Reference("notebook", literal["value"] if literal else None, cell.index, line.cell_line)
                )
    return references


def _pip_references(args: str, cell: int, line: int) -> list[Reference]:
    tokens = args.split()
    references: list[Reference] = []
    for index, token in enumerate(tokens):
        previous = tokens[index - 1] if index else ""
        if token in ("-r", "--requirement"):
            value = tokens[index + 1] if index + 1 < len(tokens) else ""
            static = bool(value) and not value.startswith(("-", "$"))
            references.append(Reference("requirements", value if static else None, cell, line))
        elif token.startswith("--requirement="):
            value = token.split("=", 1)[1]
            references.append(Reference("requirements", value or None, cell, line))
        elif previous not in ("-r", "--requirement") and token.endswith(".whl") and token.startswith(_PATH_START):
            references.append(Reference("wheel", token, cell, line))
    return references


def resolve_reference(target: str, base_dir: str) -> str:
    """An absolute path for a reference written relative to the file that makes it."""
    if target.startswith("/"):
        return posixpath.normpath(target)
    if _URI_SCHEME.match(target):  # dbfs:/..., s3://...
        return target
    return posixpath.normpath(posixpath.join(base_dir, target))


def dbfs_local_path(path: str, root: str) -> str:
    """Resolve a DBFS path under its local root, rejecting traversal and symlink escapes."""
    api_path = dbfs_api_path(path)
    if ".." in api_path.split("/"):
        raise ValueError("DBFS paths can't contain '..'")
    resolved_root = os.path.realpath(root)
    resolved_path = os.path.realpath(resolved_root.rstrip("/") + api_path)
    if os.path.commonpath((resolved_root, resolved_path)) != resolved_root:
        raise ValueError("DBFS path escapes its local root")
    return resolved_path


@dataclass
class CollectedSources:
    files: list[SourceFile] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)


class SourceCollector:
    """Exports sources through the REST API, following %run and requirements references.

    Results are cached, so a notebook shared by many jobs is exported once.
    """

    def __init__(
        self,
        api,
        *,
        max_depth: int = 5,
        max_bytes: int = 2_000_000,
        local_dbfs_root: str | None = "auto",
    ):
        self._api = api
        self._max_depth = max_depth
        self._max_bytes = max_bytes
        self._cache: dict[tuple[str, str, str], SourceFile | str] = {}
        # On a cluster, /dbfs also reaches mounts, which the DBFS REST API may not.
        if local_dbfs_root == "auto":
            local_dbfs_root = "/dbfs" if os.path.isdir("/dbfs") else None
        self._local_dbfs_root = local_dbfs_root

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def collect(self, path: str, origin: str, kind: str) -> CollectedSources:
        collected = CollectedSources()
        seen: set[tuple[str, str]] = set()
        queue = [(path, origin, kind, 0)]
        while queue:
            current, current_origin, current_kind, depth = queue.pop(0)
            if (current_origin, current) in seen:
                continue
            seen.add((current_origin, current))
            loaded = self.load(current, current_origin, current_kind)
            if isinstance(loaded, str):
                collected.gaps.append(loaded)
                continue
            collected.files.append(loaded)
            if loaded.truncated:
                collected.gaps.append(
                    f"{loaded.path}: only the first {self._max_bytes} bytes were analyzed"
                )
            if loaded.kind not in ("notebook", "file"):
                continue
            references = find_references(loaded.text, loaded.language)
            if depth >= self._max_depth:
                if references:
                    collected.gaps.append(
                        f"{loaded.path}: references beyond depth {self._max_depth} were not analyzed"
                    )
                continue
            for reference in references:
                if reference.target is None:
                    collected.gaps.append(
                        f"{loaded.path}: {reference.kind} reference at {reference.where} "
                        f"uses a dynamic path, so it was not followed"
                    )
                    continue
                target = resolve_reference(reference.target, posixpath.dirname(loaded.path))
                if reference.kind == "wheel":
                    collected.gaps.append(
                        f"{loaded.path}: wheel {target} installed at {reference.where} "
                        f"is not analyzed (binary package)"
                    )
                    continue
                queue.append((target, origin_of(target), reference.kind, depth + 1))
        return collected

    def load(self, path: str, origin: str, kind: str) -> SourceFile | str:
        """The exported source, or a sentence explaining why it couldn't be read."""
        key = (origin, path, kind)
        if key not in self._cache:
            self._cache[key] = self._load(path, origin, kind)
        return self._cache[key]

    def _load(self, path: str, origin: str, kind: str) -> SourceFile | str:
        if origin == "volume":
            return f"{path}: Unity Catalog volume path, not read"
        if origin == "cloud":
            return f"{path}: cloud storage path, not read (export it to the workspace to include it)"
        if origin not in ("workspace", "dbfs"):
            return f"{path}: {origin} path, not read"
        try:
            if origin == "dbfs":
                text, truncated = self._read_dbfs(path)
                source = SourceFile(path, language_for_path(path, _default_language(kind)), kind, text, "dbfs")
            else:
                source = self._load_workspace(path, kind)
                truncated = False
        except ApiError as error:
            reason = {404: "not found", 403: "permission denied"}.get(error.status, error.short)
            return f"{path}: could not be read ({reason})"
        except OSError as error:
            return f"{path}: could not be read ({error.strerror or error})"
        except ValueError as error:
            return f"{path}: could not be read ({error})"
        if isinstance(source, str):
            return source
        if truncated or len(source.text) > self._max_bytes:
            source.text = source.text[: self._max_bytes]
            source.truncated = True
        return source

    def _read_dbfs(self, path: str) -> tuple[str, bool]:
        if ".." in dbfs_api_path(path).split("/"):
            raise ValueError("DBFS paths can't contain '..'")
        try:
            return self._api.dbfs_read_text(path, self._max_bytes)
        except ApiError:
            if not self._local_dbfs_root:
                raise
        local_path = dbfs_local_path(path, self._local_dbfs_root)
        with open(local_path, "rb") as handle:
            data = handle.read(self._max_bytes + 1)
        return data[: self._max_bytes].decode("utf-8", "replace"), len(data) > self._max_bytes

    def _load_workspace(self, path: str, kind: str) -> SourceFile | str:
        status = self._api.get_status(path)
        object_type = status.get("object_type")
        if object_type == "NOTEBOOK":
            language = str(status.get("language", "PYTHON")).lower()
            return SourceFile(path, language, "notebook", self._api.export_text(path, notebook=True))
        if object_type == "FILE":
            text = self._api.export_text(path, notebook=False)
            return SourceFile(path, language_for_path(path, _default_language(kind)), kind, text)
        return f"{path}: is a {str(object_type or 'unknown object').lower()}, not a notebook or file"


def _default_language(kind: str) -> str:
    return {"sql_file": "sql", "init_script": "shell", "requirements": "text"}.get(kind, "python")
