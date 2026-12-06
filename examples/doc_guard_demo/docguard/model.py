"""Value objects shared by parsing, resolution, and reporting."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class LinkKind(str, Enum):
    EXTERNAL = "external"
    LOCAL = "local"
    FRAGMENT = "fragment"


@dataclass(frozen=True)
class Link:
    source: Path
    label: str
    target: str
    path: str
    fragment: str | None
    line: int
    kind: LinkKind


@dataclass(frozen=True)
class Problem:
    source: Path
    line: int
    target: str
    reason: str

    def to_dict(self) -> dict[str, str | int]:
        return {
            "source": self.source.as_posix(),
            "line": self.line,
            "target": self.target,
            "reason": self.reason,
        }
