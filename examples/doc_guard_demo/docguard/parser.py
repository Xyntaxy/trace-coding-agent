"""Extraction of inline links from Markdown text."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from .model import Link, LinkKind


LINK_PATTERN = re.compile(r"(?<!!)\[([^\]\n]+)\]\(([^\s)]+)(?:\s+['\"][^'\"]*['\"])?\)")


def _destination_parts(destination: str) -> tuple[str, str | None]:
    if destination.startswith("#"):
        return "", destination[1:]
    return destination, None


def _kind(destination: str) -> LinkKind:
    scheme = urlsplit(destination).scheme.casefold()
    if scheme in {"http", "https"}:
        return LinkKind.EXTERNAL
    if destination.startswith("#"):
        return LinkKind.FRAGMENT
    return LinkKind.LOCAL


def parse_links(text: str, source: str | Path) -> list[Link]:
    """Return Markdown links in source order with one-based line numbers."""
    source_path = Path(source)
    links: list[Link] = []
    for match in LINK_PATTERN.finditer(text):
        target = match.group(2)
        path, fragment = _destination_parts(target)
        links.append(
            Link(
                source=source_path,
                label=match.group(1),
                target=target,
                path=path,
                fragment=fragment,
                line=text.count("\n", 0, match.start()) + 1,
                kind=_kind(target),
            )
        )
    return links
