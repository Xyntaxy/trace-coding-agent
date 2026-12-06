"""High-level checks over Markdown files and directory trees."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .model import LinkKind, Problem
from .parser import parse_links
from .resolver import is_within_project, resolve_local


def markdown_files(root: str | Path) -> list[Path]:
    root_path = Path(root)
    if root_path.is_file():
        return [root_path] if root_path.suffix.casefold() == ".md" else []
    return sorted(path for path in root_path.rglob("*.md") if path.is_file())


def check_file(source: str | Path, project_root: str | Path | None = None) -> list[Problem]:
    source_path = Path(source).resolve()
    root = Path(project_root).resolve() if project_root else source_path.parent
    text = source_path.read_text(encoding="utf-8")
    problems: list[Problem] = []

    for link in parse_links(text, source_path):
        if link.kind is LinkKind.EXTERNAL:
            continue
        destination = resolve_local(link, root)
        if destination is None:
            continue
        if not is_within_project(destination, root):
            problems.append(Problem(source_path, link.line, link.target, "outside-project"))
        elif not destination.is_file():
            problems.append(Problem(source_path, link.line, link.target, "missing-file"))
    return problems


def check_tree(root: str | Path) -> list[Problem]:
    root_path = Path(root).resolve()
    return _flatten(check_file(path, root_path) for path in markdown_files(root_path))


def _flatten(groups: Iterable[list[Problem]]) -> list[Problem]:
    return [problem for group in groups for problem in group]
