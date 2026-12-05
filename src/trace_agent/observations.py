"""Content-addressed, local observation pages. References are scoped to one runtime."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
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


def capacity_setting(name, default):
    value = int(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f'{name} must be positive')
    return value


class ObservationStore:
    def __init__(self):
        self.directory: Path | None = None
        state = Path(os.getenv('XDG_STATE_HOME') or Path.home()/'.local'/'state')
        self.root = Path(os.getenv('TRACE_OBSERVATION_DIR') or state/'traceagent'/'observation-pages')
        self.pool_limit = capacity_setting('TRACE_OBSERVATION_POOL_BYTES', 512 * 1024**2)
        self.max_bytes = capacity_setting('TRACE_OBSERVATION_MAX_BYTES', 64 * 1024**2)
        self.used_bytes = 0
        self.before_save = None
        self.source_reader = None
        self._refs: set[str] = set()

    def save(self, text: str) -> str:
        if self.before_save:
            self.before_save(text)
        data = text.encode('utf-8')
        ref = hashlib.sha256(data).hexdigest()
        if ref not in self._refs:
            if len(data) + self.used_bytes > self.max_bytes:
                raise OSError('observation capacity reached; existing evidence preserved')
            self._admit(ref, data)
            self.directory = self.root
            self.used_bytes += len(data)
            self._refs.add(ref)
        return ref

    def pool_bytes(self):
        if not self.root.exists():
            return 0
        # Include interrupted staging files. The SQLite writer lock has no archive payload.
        return sum(p.stat().st_size for p in self.root.iterdir() if not p.name.startswith('writer.sqlite'))

    def _admit(self, ref, data):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.root / ref
        try:
            with closing(sqlite3.connect(self.root/'writer.sqlite')) as guard:
                guard.execute('BEGIN IMMEDIATE')
                if target.exists():
                    if hashlib.sha256(target.read_bytes()).hexdigest() != ref:
                        raise OSError('stored observation failed integrity check')
                    return
                if self.pool_bytes() + len(data) > self.pool_limit:
                    raise OSError('shared observation capacity reached; existing evidence preserved')
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.root, prefix='pending-', delete=False) as output:
                        temporary = Path(output.name)
                        output.write(data)
                    temporary.replace(target)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
        except sqlite3.Error as exc:
            raise OSError('cannot reserve shared observation storage') from exc

    def original(self, digest):
        if digest not in self._refs:
            raise ValueError('unknown observation reference')
        return (self.directory / digest).read_bytes().decode('utf-8')

    def read(self, ref: str, offset: int = 0, length: int = 1000) -> dict:
        if self.source_reader and isinstance(ref, str) and ref.startswith(('l0:', 'original:l0:')):
            return self.source_reader(ref, offset, length)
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

    def references(self):
        return sorted(self._refs)

    def restore_references(self, refs):
        size = 0
        for ref in refs:
            if not isinstance(ref, str) or not re.fullmatch('[0-9a-f]{64}', ref):
                raise ValueError('invalid observation reference')
            data = (self.root / ref).read_bytes()
            if hashlib.sha256(data).hexdigest() != ref:
                raise ValueError('observation checksum mismatch')
            size += len(data)
        if size > self.max_bytes:
            raise ValueError('referenced observations exceed capacity')
        self.directory = self.root
        self._refs = set(refs)
        self.used_bytes = size
