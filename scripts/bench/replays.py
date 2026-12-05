"""Adapters keep native metrics and scoring intact while exposing one row per trial."""

import json
import os
import time
from unittest.mock import patch

import checkpoint_replay
import context_replay
import memory_replay
from trace_agent.checkpoint import Journal
from .fixtures import ROOT


def context(root):
    for arm, tasks in context_replay.compare().items():
        for task, row in tasks.items():
            yield (
                "context-" + task,
                arm,
                dict(
                    row,
                    scored=row["independent"],
                    model_calls=row["requests"],
                    estimated_input=row["cumulative"],
                ),
            )


def memory(root):
    held = json.loads((ROOT / "benchmarks/retrieval.json").read_text())
    memory_replay.baseline(root)
    for split in ("original", "held_out"):
        options = (
            dict(
                records=memory_replay.ROWS + held["rows"],
                queries=held["queries"],
                stale_ids=held["stale"],
                run_paired=False,
            )
            if split == "held_out"
            else {}
        )
        for arm in ("B0", "B1", "B2", "B3"):
            result = memory_replay.run_arm(root / split / arm, arm, **options)
            for seq, row in enumerate(result["rows"], 1):
                sent = row["sent"]
                yield (
                    f"recall-{split}-{seq}",
                    arm,
                    dict(
                        row,
                        stale=sum(x in held["stale"] for x in sent),
                        foreign=sum(x in held["foreign"] for x in sent),
                        seed_bytes=result["seed_bytes"],
                        model_calls=row["requests"],
                        tool_calls=row["tools"],
                    ),
                )
            for variant, row in result["paired"].items():
                yield (
                    "registry-" + variant,
                    arm,
                    dict(row, model_calls=row["requests"], tool_calls=row["tools"]),
                )


def fault(root, name, cut):
    work = root / "work"
    work.mkdir(parents=True)
    ledger = work / "ledger.txt"
    ledger.write_text("")
    start = time.monotonic()
    if checkpoint_replay.launch(root, "original", cut).returncode != 87:
        raise RuntimeError("fault cursor not reached")
    with patch.dict(os.environ, TRACE_CHECKPOINT_DIR=str(root / "checkpoints")):
        journal = Journal(work, "original")
        if name == "external_edit":
            ledger.write_text("external")
        before = journal.inspect()
        if name == "contention":
            with journal.writer():
                excluded = checkpoint_replay.launch(root, "resume")
                if excluded.returncode == 0 or "already has a writer" not in excluded.stderr:
                    raise RuntimeError("second writer was not refused as expected")
        result = checkpoint_replay.launch(root, "resume")
        after = journal.inspect()
    if result.returncode:
        if after["lifecycle"] != "waiting_review" or "cannot resume at" not in result.stderr:
            raise RuntimeError("unexpected resume error")
        row = dict(status="waiting_review", valid=None)
    else:
        row = json.loads(result.stdout)
    events = (root / "events").read_text().splitlines()
    return dict(
        row,
        scored=ledger.read_text().splitlines() == ["entry"],
        model_calls=events.count("model"),
        tool_calls=events.count("tool"),
        mutations=events.count("mutation"),
        extra_mutations=events.count("mutation") - 1,
        concurrent_refusal=name == "contention",
        prior_phase=before["phase"],
        changed=before["changed_since_checkpoint"],
        remaining_before=before["budget"]["remaining"],
        remaining=after["budget"]["remaining"],
        process_ms=round(1000 * (time.monotonic() - start), 2),
        checkpoint_bytes=after["bytes"],
    )


def runtime(root):
    for arm, row in checkpoint_replay.replay(root / "paired").items():
        yield "ledger", arm, row
    for name, cut in [
        ("unknown_effect", "after_effect"),
        ("external_edit", "[CHECKPOINT] accepted"),
        ("contention", "[CHECKPOINT] ready step=1 "),
        ("checking", "[CHECKPOINT] checking"),
    ]:
        yield "ledger-" + name, "resume", fault(root / name, name, cut)
