"""TraceAgent-Bench v1. Run from the checkout; use a fresh output path outside it."""

import argparse
import csv
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from bench import replays
from bench.catalog import descriptor
from bench.fixtures import CATALOG, PILOT, ROOT
from bench.history import archive
from bench.live import WireLedger, discover
from bench.metrics import summarize
from bench.trials import trial

SUITES = ("context", "memory", "verification", "runtime", "system", "pilot_replay")
SOURCE = dict(
    context="scripts/context_replay.py",
    memory="scripts/memory_replay.py",
    runtime="scripts/checkpoint_replay.py",
    p01="docs/analysis/P01_MAGPIE_ACCEPTANCE.md",
    p02="docs/analysis/P02_REAL_MODEL_ACCEPTANCE.md",
)


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def outcome(row):
    status = row["status"]
    if row.get("failure"):
        return row["failure"]
    if status == "waiting_review":
        return status
    if row.get("http", [])[:1] in ([401], [403]):
        return "authentication_failure"
    if status in ("step_limit", "tool_limit", "context_budget_exceeded", "model_output_limit"):
        return "budget_exhausted"
    if status in ("acceptance_failed", "verification_invalidated"):
        return "acceptance_failed"
    if status != "completed":
        return "execution_failure"
    if row.get("evidence_current") is False:
        return "unverified"
    if row.get("scored") is None:
        return "unscored"
    return "success" if row["scored"] else "acceptance_failed"


def jobs(suite):
    if suite in ("pilot", "pilot_replay"):
        return PILOT["trials"]
    if suite in ("verification", "system"):
        arms = ("basic", "gate", "contract") if suite == "verification" else ("basic", "system_full")
        tasks = ("calculator", "order") if suite == "verification" else CATALOG["tasks"]
        return [(name, arm) for name in tasks for arm in arms]
    return [(suite, "collection")]


def collect(suite, task, arm, root, output, source):
    if suite in ("p01", "p02"):
        yield from archive(suite, source)
    elif suite in ("context", "memory", "runtime"):
        yield from getattr(replays, suite)(root)
    elif suite == "pilot":
        ledger = WireLedger(output, task, arm)
        client = ledger.client()
        try:
            row = trial(root, task, arm, client)
        finally:
            client.client.close()
        row["model_calls"] = ledger.posts
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            row[key] = sum(u[key] for u in ledger.usage) if ledger.usage else None
        if (
            not ledger.reason
            and row["status"] != "model_error"
            and [u for u in row["usage"] if u] != ledger.usage
        ):
            row.update(failure="infrastructure_failure", reason="provider/wire usage mismatch")
        if ledger.reason or row["status"] == "model_error":
            row["failure"] = (
                ledger.reason
                if ledger.reason in ("authentication_failure", "budget_exhausted")
                else "infrastructure_failure"
            )
            row["reason"] = ledger.reason or "transport or malformed model response"
        yield task, arm, row
    else:
        yield task, arm, trial(root, task, arm)


def worker(args):
    suite, task, arm = args.worker
    if suite == "pilot":
        if (
            args.approved_posts != PILOT["posts_total"]
            or [task, arm] not in PILOT["trials"]
            or not (args.output / "discovery.json").is_file()
        ):
            raise ValueError("pilot worker requires an approved, discovered trial")
    root = args.output / suite / task / arm
    root.mkdir(parents=True)
    os.environ.update(
        TRACE_OBSERVATION_DIR=str(root / "observations"),
        TRACE_CHECKPOINT_DIR=str(root / "checkpoints"),
        TRACE_CHECKPOINT_MAX_TOOL_CALLS=str(CATALOG["budgets"]["tools"]),
    )
    dest = root / "rows.jsonl"
    with dest.open("x") as stream:
        for name, policy, row in collect(suite, task, arm, root, args.output, args.archive):
            stream.write(json.dumps(dict(task=name, strategy=policy, metrics=row), allow_nan=False) + "\n")
            stream.flush()


def bounded_worker(cmd, log, timeout):
    # Include checker and fault-injection children in the Linux wall-time limit.
    with (
        log.open("wb") as stream,
        subprocess.Popen(cmd, stdout=stream, stderr=stream, start_new_session=True) as proc,
    ):
        try:
            return proc.wait(timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return "timeout"


def normalize(manifest, suite, item, raw, elapsed):
    task, arm, m = item["task"], item["strategy"], item["metrics"]
    provider = (
        "historical_magpie" if suite in ("p01", "p02") else "magpie" if suite == "pilot" else "scripted"
    )
    spec = (
        dict(id=suite + "/" + task, source="worker", version=1)
        if m["status"] in ("worker_error", "worker_timeout", "discovery_failure")
        else descriptor(suite, task, arm)
    )
    result = outcome(m)
    reason = m.get("reason")
    if not reason and result not in ("success", "unscored"):
        reason = m.get("score_detail") if m["status"] == "completed" else m["status"]
        reason = reason or "external score rejected the result"
    return dict(
        schema=1,
        suite=suite,
        task=task,
        task_version=spec.get("version", 1),
        strategy=arm,
        split=spec.get("split", "held_out" if "held_out" in task else "development"),
        source=spec.get("source", SOURCE.get(suite, "benchmarks/tasks.json")),
        git=manifest["git"],
        task_id=spec["id"],
        definition=spec,
        config_hash=manifest["config_hash"],
        provider=provider,
        model=m.get("model", PILOT["model"] if provider != "scripted" else "script"),
        endpoint=PILOT["base_url"] + "/chat/completions" if provider != "scripted" else None,
        status=m["status"],
        outcome=result,
        scored=m.get("scored"),
        reason=reason,
        model_calls=m.get("model_calls"),
        tool_calls=m.get("tool_calls"),
        estimated_input=m.get("estimated_input"),
        prompt_tokens=m.get("prompt_tokens"),
        completion_tokens=m.get("completion_tokens"),
        total_tokens=m.get("total_tokens"),
        elapsed_ms=m.get("elapsed_ms"),
        worker_ms=elapsed,
        raw=raw,
        metrics=m,
    )


def run(args):
    if args.output.resolve().is_relative_to(ROOT):
        raise ValueError("place results outside the checkout")
    suites = ["pilot"] if args.command == "pilot" else list(args.suite or SUITES)
    if args.command == "pilot" and args.approved_posts != PILOT["posts_total"]:
        raise ValueError("pilot requires explicit authorization for its exact POST cap")
    if len(set(suites)) != len(suites):
        raise ValueError("duplicate suite")
    if args.command == "offline":
        suites += [s for s in ("p01", "p02") if getattr(args, s)]
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    config_files = [
        *sorted((ROOT / "benchmarks").glob("*.json")),
        *sorted((ROOT / "scripts/bench").glob("*.py")),
        *sorted((ROOT / "scripts").glob("*.py")),
        *sorted((ROOT / "src/trace_agent").rglob("*.py")),
    ]
    hashes = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in config_files}
    manifest = dict(
        schema=1,
        git=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        dirty=bool(subprocess.check_output(["git", "status", "--porcelain"])),
        files=hashes,
        config_hash=hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
        budgets=CATALOG["budgets"],
        pilot=PILOT,
        suites=suites,
        python=sys.version,
        started=time.time(),
    )
    dump(args.output / "manifest.json", manifest)
    rows = []
    stop = False

    def save(suite, item, raw, elapsed):
        r = normalize(manifest, suite, item, raw, elapsed)
        rows.append(r)
        with (args.output / "results.jsonl").open("a") as f:
            f.write(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n")

    if args.command == "pilot":
        try:
            dump(args.output / "discovery.json", discover())
        except Exception as exc:
            save(
                "pilot",
                dict(
                    task="discovery",
                    strategy="preflight",
                    metrics=dict(
                        status="discovery_failure",
                        failure="authentication_failure"
                        if getattr(getattr(exc, "response", None), "status_code", None) in (401, 403)
                        else "infrastructure_failure",
                        reason=type(exc).__name__,
                        model_calls=0,
                    ),
                ),
                None,
                None,
            )
            stop = True
    for suite in suites:
        for task, arm in jobs(suite):
            if stop:
                break
            source = getattr(args, suite, None) if suite in ("p01", "p02") else None
            name = f"{suite}-{task}-{arm}"
            cmd = [
                sys.executable,
                __file__,
                "worker",
                "--output",
                str(args.output),
                "--worker",
                suite,
                task,
                arm,
            ]
            if suite == "pilot":
                cmd.extend(["--approved-posts", str(args.approved_posts)])
            if source:
                cmd.extend(["--archive", str(source)])
            start = time.monotonic()
            code = bounded_worker(cmd, args.output / (name + ".log"), CATALOG["budgets"]["wall_seconds"])
            ms = round(1000 * (time.monotonic() - start), 2)
            raw = Path(suite) / task / arm / "rows.jsonl"
            path = args.output / raw
            if path.exists():
                for line in path.read_text().splitlines():
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        code = code or "incomplete_result"
                        break
                    save(suite, item, str(raw), ms)
                    if suite == "pilot" and rows[-1]["outcome"] in (
                        "infrastructure_failure",
                        "authentication_failure",
                        "execution_failure",
                    ):
                        stop = True
                    if suite == "pilot" and item["metrics"].get("reason") == "budget_exhausted":
                        stop = True
            if code or not path.exists() or not path.stat().st_size:
                failed = dict(
                    status="worker_timeout" if code == "timeout" else "worker_error",
                    reason=str(code),
                    failure="budget_exhausted" if code == "timeout" else "infrastructure_failure",
                )
                if suite == "pilot":
                    wire = args.output / "wire.jsonl"
                    events = (
                        [json.loads(line) for line in wire.read_text().splitlines()] if wire.exists() else []
                    )
                    failed["model_calls"] = sum(
                        e["kind"] == "attempt" and e["task"] == task and e["arm"] == arm for e in events
                    )
                    known = [
                        e for e in events if e["kind"] == "usage" and e["task"] == task and e["arm"] == arm
                    ]
                    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                        failed[key] = sum(e[key] for e in known) if known else None
                    stop = True
                save(suite, dict(task=task, strategy=arm, metrics=failed), name + ".log", ms)
    with (args.output / "results.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[k for k in rows[0] if k not in ("definition", "metrics")],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)
    dump(args.output / "summary.json", summarize(rows))
    print(
        json.dumps(
            dict(output=str(args.output), rows=len(rows), outcomes=dict(Counter(r["outcome"] for r in rows)))
        )
    )
    return int(stop or any(r["status"] in ("worker_error", "worker_timeout") for r in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("offline", "pilot", "worker"):
        p = sub.add_parser(name)
        p.add_argument("--output", type=Path, required=True)
        if name == "offline":
            p.add_argument("--suite", action="append", choices=SUITES)
            p.add_argument("--p01", type=Path)
            p.add_argument("--p02", type=Path)
        if name == "pilot":
            p.add_argument("--approved-posts", type=int, required=True)
        if name == "worker":
            p.add_argument("--worker", nargs=3, required=True)
            p.add_argument("--archive")
            p.add_argument("--approved-posts", type=int)
    sub.add_parser("discover")
    sub.add_parser("plan")
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.command in ("discover", "plan"):
        print(json.dumps(discover() if args.command == "discover" else PILOT, indent=2))
        return 0
    if args.command == "worker":
        worker(args)
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
