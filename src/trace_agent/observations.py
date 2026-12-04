"""Content-addressed, local observation pages. References are scoped to one runtime."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def excerpt(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    # Preserve the beginning, a diagnostic in the middle, and the final status line.
    match = re.search(r'(?i)(?:traceback|assertionerror|\berror\b|\bfailed\b|:\d+:)', text)
    separator = '\n…\n'
    if limit < 9:
        return text[:limit]
    part = (limit - 2 * len(separator)) // 3
    middle = ''
    if match:
        start = max(text.rfind('\n', 0, match.start()) + 1, match.start() - part // 2)
        middle = text[start:start + part]
    return separator.join([text[:part], middle, text[-part:]])


class ObservationStore:
    def __init__(self):
        self.directory: Path | None = None
        self._refs: set[str] = set()

    def save(self, text: str) -> str:
        data = text.encode('utf-8')
        ref = hashlib.sha256(data).hexdigest()
        if ref not in self._refs:
            if self.directory is None:
                self.directory = Path(tempfile.mkdtemp(prefix='traceagent-observations-'))
            (self.directory / ref).write_bytes(data)
            self._refs.add(ref)
        return ref

    def read(self, ref: str, offset: int = 0, length: int = 1000) -> dict:
        if not isinstance(ref, str) or ref not in self._refs:
            raise ValueError('unknown observation reference')
        if type(offset) is not int or offset < 0 or type(length) is not int or not 1 <= length <= 4000:
            raise ValueError('expected a nonnegative character offset and length from 1 to 4000')
        with (self.directory / ref).open(encoding='utf-8', newline='') as stream:
            remaining = offset
            while remaining:
                segment = stream.read(min(remaining, 65536))
                if not segment:
                    break
                remaining -= len(segment)
            page = stream.read(length)
            more = bool(stream.read(1))
        return dict(ref=ref, offset=offset, content=page, next_offset=offset+len(page) if more else None)
