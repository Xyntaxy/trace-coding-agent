"""Caller-owned task criteria and independent, bounded acceptance checks."""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def fingerprint(snapshot: dict[str, str]) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class TaskContract:
    kind: str
    allowed_files: tuple[str, ...] = ()
    pytest_nodes: tuple[str, ...] = ()
    check_argv: tuple[str, ...] = ()
    required_checks: tuple[str, ...] = ()
    require_change: bool = True
    max_attempts: int = 2
    timeout: float = 30

    def __post_init__(self) -> None:
        if self.kind not in ('code', 'documentation', 'read_only'):
            raise ValueError('kind must be code, documentation, or read_only')
        for key in ('allowed_files', 'pytest_nodes', 'check_argv', 'required_checks'):
            value = getattr(self, key)
            if not isinstance(value, (tuple, list)) or not all(isinstance(v, str) and v.strip() for v in value):
                raise ValueError(f'{key} must be a list of non-empty strings')
            object.__setattr__(self, key, tuple(value))
        if (type(self.require_change) is not bool or type(self.max_attempts) is not int or self.max_attempts < 1
                or type(self.timeout) not in (int, float) or not math.isfinite(self.timeout) or self.timeout <= 0):
            raise ValueError('invalid task contract limits or require_change')
        if self.kind == 'read_only':
            if self.allowed_files or self.pytest_nodes or self.check_argv or self.required_checks:
                raise ValueError('read_only accepts no write paths or executable checks')
            object.__setattr__(self, 'require_change', False)
            return
        if not self.allowed_files or bool(self.pytest_nodes) == bool(self.check_argv):
            raise ValueError('supply allowed_files and exactly one acceptance runner')
        if bool(self.check_argv) != bool(self.required_checks):
            raise ValueError('an external checker needs named required_checks')
        test_files = set()
        for node in self.pytest_nodes:
            file, sep, name = node.partition('::')
            if not sep or not name or not file.endswith('.py') or file.startswith('-'):
                raise ValueError('pytest_nodes must name individual test node IDs')
            test_files.add(file)
        for path in (*test_files, *self.allowed_files):
            if (Path(path).is_absolute() or Path(path).as_posix() != path or '\\' in path
                    or set(path.split('/')) & {'', '.', '..', '.git', '.trace-agent', '.venv', 'venv',
                                                '.pytest_cache', '__pycache__', 'node_modules', '.pytest-tmp'}):
                raise ValueError(f'expected a relative workspace file: {path}')
        frozen = {'pytest.ini', 'pyproject.toml', 'setup.cfg', 'tox.ini', 'conftest.py'}
        if self.pytest_nodes and any(p in test_files or Path(p).name in frozen for p in self.allowed_files):
            raise ValueError('acceptance tests and pytest configuration must be frozen')

    def describe(self) -> str:
        return json.dumps(dict(kind=self.kind, allowed_files=self.allowed_files,
                               required=self.pytest_nodes or self.required_checks,
                               require_change=self.require_change, max_attempts=self.max_attempts))

    def run(self, workspace: Path) -> dict[str, Any]:
        pytest_check = bool(self.pytest_nodes)
        command = ([sys.executable, '-I', str(Path(__file__).with_name('_pytest_check.py')), *self.pytest_nodes]
                   if pytest_check else list(self.check_argv))
        record = dict(command=command, cwd=str(workspace), check_type='behavior_tests' if pytest_check else 'external',
                      exit_code=None, timed_out=False, passed=False, output='')
        env = os.environ.copy()
        if pytest_check:
            env.pop('PYTEST_ADDOPTS', None)
            env.pop('PYTEST_PLUGINS', None)
            env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHONDONTWRITEBYTECODE='1')
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(command, cwd=workspace, env=env, stdout=output, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, timeout=self.timeout, check=False)
                record['exit_code'] = result.returncode
            except subprocess.TimeoutExpired:
                record['timed_out'] = True
            except (ValueError, OSError) as exc:
                record['error'] = str(exc)
            output.seek(max(0, output.tell() - 12000))
            record['output'] = output.read().decode('utf-8', 'replace').strip()
        if record['exit_code'] == 0:
            try:
                checks = json.loads(record['output'].splitlines()[-1])['checks']
                required = self.pytest_nodes if pytest_check else self.required_checks
                record['passed'] = isinstance(checks, dict) and all(checks.get(k) is True for k in required)
            except (IndexError, ValueError, KeyError, TypeError):
                record['error'] = 'Checker returned no valid named check results.'
        return record


@dataclass
class ContractRun:
    contract: TaskContract
    goal: str
    baseline: dict[str, str]
    attempts: list[dict[str, Any]] = field(default_factory=list)
    state: str = 'pending'
    reason: str = ''

    def evaluate(self, workspace: Path, snapshot: dict[str, str], step: int, turn: int,
                 pending: set[str]) -> dict[str, Any]:
        contract = self.contract
        changed = {p for p in snapshot.keys() | self.baseline.keys() if snapshot.get(p) != self.baseline.get(p)}
        outside = changed.difference(contract.allowed_files)
        record = dict(turn=turn, step=step, source='runtime_contract', cwd=str(workspace),
                      fingerprint=fingerprint(snapshot), files=sorted(changed), baseline_fingerprint=fingerprint(self.baseline),
                      command=[], exit_code=None,
                      timed_out=False, check_type='scope', output='', passed=False, valid=False)
        input_paths = {*contract.allowed_files, *(node.partition('::')[0] for node in contract.pytest_nodes)}
        linked = [p for p in input_paths if (workspace / p).resolve() != workspace / p]
        if linked:
            record['output'] = 'Contract inputs must be regular workspace paths: ' + ', '.join(sorted(linked))
        elif outside:
            record['output'] = 'Files outside the allowed scope changed: ' + ', '.join(sorted(outside))
        elif contract.kind == 'read_only':
            record.update(passed=True, output='Workspace matches the read-only baseline.')
        elif pending.difference(contract.allowed_files):
            record['output'] = 'Outstanding unverified files are outside the contract scope.'
        elif contract.require_change and not changed:
            record['output'] = 'An in-scope workspace change is required.'
        else:
            record.update(contract.run(workspace))
        self.attempts.append(record)
        return record

    def report(self) -> dict[str, Any]:
        return dict(goal=self.goal, contract=asdict(self.contract), status=self.state, reason=self.reason,
                    attempts=[dict(item) for item in self.attempts])
