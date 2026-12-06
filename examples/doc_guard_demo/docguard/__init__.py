"""DocGuard's public API."""

from .checker import check_file, check_tree
from .model import Link, LinkKind, Problem
from .parser import parse_links

__all__ = ["Link", "LinkKind", "Problem", "check_file", "check_tree", "parse_links"]
