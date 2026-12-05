"""Import unsynthesized wire counts from the two archived real-model runs."""

import json
from pathlib import Path


def load(path):
    return json.loads(path.read_text())


def tokens(wire):
    usage = [r["usage"] for r in wire if r.get("usage")]
    return {
        name: sum(u[name] for u in usage) if usage else None
        for name in ("prompt_tokens", "completion_tokens", "total_tokens")
    }


def archive(stage, directory):
    directory = Path(directory)
    ledger = [
        json.loads(line)
        for line in (directory / ("ledger.jsonl" if stage == "p02" else "requests.jsonl"))
        .read_text()
        .splitlines()
    ]
    by_number = {r["n"]: r for r in ledger}
    seen = set()
    if stage == "p02":
        cases = [(name, directory / name / "wire.json") for name in ("order", "calculator", "allocation")]
    else:
        cases = [
            (name, directory / (name + ".json"))
            for name in ("probe", "probe-v2", "calculator-v2", "order-v2", "gate-v2", "limit-v2")
        ]
    for name, path in cases:
        record = load(path)
        wire = record if stage == "p02" else record["records"]
        for r in wire:
            if r["n"] in seen or by_number[r["n"]]["case"] != r["case"]:
                raise ValueError("archive ledger mismatch")
            seen.add(r["n"])
        if stage == "p02":
            result = load(path.parent / "result.json")
            score, tools = result["success"], sum(result["tools"].values())
            model = wire[0]["model"]
        else:
            result = record
            score = record.get("exact")
            if "after" in record:
                score = record["after"][0] == 0 and record["fixture_intact"]
            tools, model = len(record["tools"]), wire[0]["model"]
        yield (
            name,
            "archive",
            dict(
                status=result["status"],
                scored=score,
                model=model,
                model_calls=len(wire),
                tool_calls=tools,
                elapsed_ms=1000 * result["elapsed"],
                http=[r["http"] for r in wire],
                **tokens(wire),
            ),
        )
    if seen != set(by_number) or len(seen) != len(ledger):
        raise ValueError("archive incomplete")
