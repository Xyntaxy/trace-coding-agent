"""Task descriptors for native replay adapters. Fixture recipes refer to the hashed source files."""

from .fixtures import CATALOG, ROOT
import json
import memory_replay


def descriptor(suite, name, arm):
    if suite in ("verification", "system", "pilot_replay", "pilot") and name in CATALOG["tasks"]:
        spec = CATALOG["tasks"][name]
        return dict(
            id="bench/" + name,
            type=spec["type"],
            split=spec["split"],
            version=spec["version"],
            goal=spec["goal"],
            source=spec["source"],
            snapshot="benchmarks/tasks.json#" + name,
            allowed=spec["allowed"],
            grader="pristine public + withheld pytest" if "nodes" in spec else "frozen answer and scope",
            budgets=CATALOG["budgets"],
            history=spec.get("history"),
            fault=None,
        )
    common = dict(id=suite + "/" + name, version=1, split="development", history=None, fault=None)
    if suite == "context":
        repair = name == "context-repair"
        return dict(
            common,
            type="context",
            source="scripts/context_replay.py",
            snapshot=name,
            goal={
                "context-inspect": "Inspect the module and report findings.",
                "context-repair": "Repair value.txt",
                "context-history": "Locate each diagnostic in twelve successive logs.",
                "context-versions": "Inspect the initial and updated parser.",
            }[name],
            allowed=["value.txt"] if repair else [],
            grader="workspace invariant, request facts and protocol",
            budgets=dict(model_per_turn=20, input_limit=30464, wall_seconds_per_suite=120),
        )
    if suite == "memory":
        source = "scripts/memory_replay.py"
        if name.startswith("recall-"):
            _, split, seq = name.split("-")
            held = split == "held_out"
            queries = (
                json.loads((ROOT / "benchmarks/retrieval.json").read_text())["queries"]
                if held
                else memory_replay.QUERIES
            )
            query, labels, expected = queries[int(seq) - 1]
            common.update(split=split, history="versioned L0/L1 rows + linked file and function entities")
            return dict(
                common,
                type="location",
                goal=query,
                allowed=[],
                source=source,
                snapshot="benchmarks/retrieval.json" if held else source + "#ROWS",
                grader=dict(relevant=sorted(labels), answer_file=expected, k=2),
                budgets=dict(model=20, wall_seconds_per_suite=120),
            )
        common["history"] = "verified registry producer in previous session"
        return dict(
            common,
            type="cross_session",
            source=source,
            goal="Resolve registry.py",
            snapshot="longitudinal/" + name,
            allowed=["answer.txt"],
            grader="external current registered value",
            budgets=dict(model=20, attempts=1, wall_seconds_per_suite=120),
        )
    if suite == "runtime":
        common["fault"] = {
            "normal": None,
            "restart": "ready step=1",
            "resume": {
                "ledger": "ready step=1",
                "ledger-unknown_effect": "after_effect",
                "ledger-external_edit": "accepted + external edit",
                "ledger-contention": "ready + exclusive owner",
                "ledger-checking": "checking",
            }.get(name),
        }[arm]
        return dict(
            common,
            type="recovery",
            source="scripts/checkpoint_replay.py",
            snapshot={"ledger.txt": ""},
            goal="Append exactly one entry to ledger.txt.",
            allowed=["ledger.txt"],
            grader="independent ledger lines == [entry]",
            budgets=dict(model_per_task=2, attempts=1, worker_seconds=30, wall_seconds_per_suite=120),
        )
    return dict(common, type="archived" if suite in ("p01", "p02") else "worker", source=suite)
