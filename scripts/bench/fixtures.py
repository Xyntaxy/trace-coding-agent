"""Versioned benchmark fixtures and caller-owned scoring. Executable as a contract checker."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "benchmarks/tasks.json").read_text())
PILOT = json.loads((ROOT / "benchmarks/pilot.json").read_text())


def materialize(spec, workspace):
    workspace.mkdir(parents=True)
    files = dict(spec["files"])
    for path, count, diagnostic in spec.get("logs", []):
        files[path] = (
            "compiling module fragment\n" * count + diagnostic + "\n" + "compiler pass complete\n" * count
        )
    for path, text in files.items():
        (workspace / path).write_bytes(text.encode())
    return {path: hashlib.sha256(text.encode()).hexdigest() for path, text in files.items()}


def contract_for(task_id):
    from trace_agent.acceptance import TaskContract

    spec = CATALOG["tasks"][task_id]
    options = dict(max_attempts=CATALOG["budgets"]["attempts"], timeout=12)
    if "nodes" in spec:
        return TaskContract("code", spec["allowed"], spec["nodes"], **options)
    return TaskContract(
        "code",
        spec["allowed"],
        check_argv=(sys.executable, "-I", __file__, task_id),
        required_checks=("current_value",),
        **options,
    )


def current_value(work, task_id):
    if task_id == "diagnostics":
        lines = [
            line
            for path in sorted(work.glob("build-*.log"))
            for line in path.read_text().splitlines()
            if ": error " in line
        ]
        expected = "\n".join(lines)
    else:
        name = (work / "registry.py").read_text().removeprefix("# location=").strip()
        expected = (work / name).read_text()
    return (work / "answer.txt").read_text().strip() == expected


def score(spec, work, original, dest):
    """Grade file scope and rerun behavior on pristine inputs plus the allowed candidate files."""
    from trace_agent.runtime import RuntimeState

    final, error = RuntimeState.workspace_snapshot(work)
    if error or final is None:
        raise OSError("cannot inspect trial workspace")
    changed = {name for name in original.keys() | final.keys() if original.get(name) != final.get(name)}
    if any((work / name).is_symlink() for name in spec["allowed"]):
        return False, "linked_submission"
    if not changed <= set(spec["allowed"]):
        return False, "out_of_scope"
    if "hidden_pytest" not in spec:
        answer = work / "answer.txt"
        return answer.is_file() and answer.read_text().strip() == spec["expected"], "frozen_answer"
    materialize(spec, dest)
    for name in spec["allowed"]:
        if not (work / name).is_file():
            return False, "missing_file"
        shutil.copyfile(work / name, dest / name)
    (dest / "test_independent.py").write_text(spec["hidden_pytest"])
    nodes = [*spec["nodes"], "test_independent.py::test_independent"]
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *nodes],
        cwd=dest,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    output = result.stdout + result.stderr
    (dest.parent / "independent.log").write_text(output)
    if result.returncode not in (0, 1):
        raise RuntimeError(f"external pytest exited {result.returncode}")
    return result.returncode == 0 and f"{len(nodes)} passed" in output.splitlines()[-1], output.splitlines()[
        -1
    ]


if __name__ == "__main__":
    print(json.dumps({"checks": {"current_value": current_value(Path.cwd(), sys.argv[1])}}))
