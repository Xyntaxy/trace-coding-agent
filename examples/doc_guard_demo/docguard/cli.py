"""Command-line entry point for DocGuard."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .checker import check_file, check_tree


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check local links in Markdown files")
    parser.add_argument("path", nargs="?", default="docs", help="Markdown file or directory")
    parser.add_argument("--json", action="store_true", help="emit a JSON problem list")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    target = Path(args.path).resolve()
    if not target.exists():
        print(f"Path does not exist: {args.path}")
        return 2

    problems = check_file(target) if target.is_file() else check_tree(target)
    if args.json:
        print(json.dumps([item.to_dict() for item in problems], indent=2))
    else:
        for item in problems:
            print(f"{item.source}:{item.line}: {item.reason}: {item.target}")
        print(f"Checked {args.path}: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
