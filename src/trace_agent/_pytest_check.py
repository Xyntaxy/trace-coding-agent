"""Private subprocess entry point for caller-selected pytest node IDs."""
import json
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

import pytest


class Results:
    def __init__(self):
        self.checks = {}

    def pytest_runtest_logreport(self, report):
        if report.when == 'call' or not report.passed:
            self.checks[report.nodeid] = report.passed and not hasattr(report, 'wasxfail')


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path.cwd()))
    results = Results()
    # Avoid timestamp-based bytecode from a same-size edit within one second.
    with TemporaryDirectory() as cache:
        sys.pycache_prefix = cache
        status = pytest.main(['--rootdir=.', '-o', 'addopts=', '-q', *sys.argv[1:]], plugins=[results])
    print(json.dumps({'checks': results.checks}))
    sys.exit(status)
