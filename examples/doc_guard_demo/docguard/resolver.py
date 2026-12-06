"""Filesystem resolution for parsed Markdown destinations."""

from __future__ import annotations

from pathlib import Path

from .model import Link, LinkKind


def resolve_local(link: Link, project_root: str | Path) -> Path | None:
    """Resolve a checkable link to an absolute filesystem path."""
    if link.kind is LinkKind.EXTERNAL:
        return None
    if link.kind is LinkKind.FRAGMENT:
        return link.source.resolve()

    root = Path(project_root).resolve()
    return (root / link.path).resolve()


def is_within_project(path: Path, project_root: str | Path) -> bool:
    root = Path(project_root).resolve()
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True
