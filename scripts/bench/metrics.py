"""Aggregate within comparable populations; retain numerators, denominators and unavailable usage."""

from collections import Counter, defaultdict
from statistics import mean, median


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["suite"], row["strategy"]].append(row)
    summary = []
    for (suite, arm), items in groups.items():
        counts = Counter(r["outcome"] for r in items)
        stats = dict(
            suite=suite,
            strategy=arm,
            trials=len(items),
            outcomes=dict(counts),
            scored=sum(r["scored"] is not None for r in items),
            external_pass=sum(r["scored"] is True for r in items),
            false_completions=sum(r["status"] == "completed" and r["scored"] is False for r in items),
        )
        for key in (
            "model_calls",
            "tool_calls",
            "estimated_input",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
        ):
            known = [r[key] for r in items if r[key] is not None]
            stats[key] = sum(known) if known else None
            if 0 < len(known) < len(items):
                stats[key + "_known_trials"] = len(known)
        measured = [r["metrics"] for r in items if r["status"] not in ("worker_error", "worker_timeout")]
        if suite == "context" and measured:
            stats.update(peak=max(r["peak"] for r in measured), protocol=all(r["protocol"] for r in measured))
            for key in ("facts_retained", "facts_expected", "over_input_limit", "repeated_tool_bytes"):
                stats[key] = sum(r[key] for r in measured)
        if suite == "memory":
            stats["retrieval"] = {}
            for split in ("original", "held_out"):
                group = [r["metrics"] for r in items if r["task"].startswith("recall-" + split)]
                positive = [r for r in group if r["positive"]]
                if positive:
                    stats["retrieval"][split] = dict(
                        queries=len(group),
                        positive=len(positive),
                        recall_at_2=mean(r["recall"] for r in positive),
                        precision_at_2=mean(r["precision"] for r in positive),
                        mrr=mean(r["rr"] for r in positive),
                        stale=sum(r["stale"] for r in group),
                        foreign=sum(r["foreign"] for r in group),
                        injections=sum(len(r["sent"]) for r in group),
                        median_query_ms=median(r["ms"] for r in group),
                        seed_bytes=group[0]["seed_bytes"],
                    )
        if suite == "runtime":
            stats.update(
                waiting_review=counts["waiting_review"],
                auto_recovered=counts["success"] if arm == "resume" else None,
            )
        summary.append(stats)
    return summary
