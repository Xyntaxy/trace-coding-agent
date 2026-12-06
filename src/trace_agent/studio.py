"""Read-only views over runtime evidence and an operator-selected evaluation run."""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
from pathlib import Path

from .acceptance import fingerprint
from .checkpoint import SECRET, Journal, CheckpointError
from .runtime import RuntimeState

PRIVATE = re.compile(
    r"\b(?:reasoning_content|chain_of_thought)\b|<think>|\bgithub_pat_\w+|"
    r"\bBasic\s+[A-Za-z0-9+/=]{8,}|\bhttps?://[^\s/@]+:[^\s/@]+@|"
    r"\b(?:refresh_token|access_token|client_secret|id_token|token|password|authorization|secret|reasoning)"
    r"[\\\"'\s]*[:=][\\\"'\s]*[^\s,}\"'\\]{3,}",
    re.IGNORECASE,
)
PRIVATE_KEYS = {
    "api_key",
    "token",
    "password",
    "authorization",
    "secret",
    "client_secret",
    "refresh_token",
    "access_token",
    "id_token",
    "private_key",
    "x-api-key",
    "reasoning",
    "reasoning_content",
    "chain_of_thought",
}


def public(value, provider_key=None):
    """Suppress entire sensitive fields before excerpting or paging them."""
    if isinstance(value, dict):
        return {
            public(k, provider_key): public(v, provider_key)
            for k, v in value.items()
            if str(k).casefold() not in PRIVATE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [public(v, provider_key) for v in value]
    if isinstance(value, str):
        if (
            SECRET.search(value)
            or PRIVATE.search(value)
            or any(
                isinstance(k, str) and k and k in value for k in (provider_key, os.getenv("OPENAI_API_KEY"))
            )
        ):
            return "[redacted]"
    return value


def proof_view(session, report):
    snapshot, error = RuntimeState.workspace_snapshot(session.router.runtime.workspace)
    current = fingerprint(snapshot) if snapshot is not None and not error else None
    acceptance = report.get("acceptance") or {}
    attempts = acceptance.get("attempts", [])
    recorded = report.get("workspace_fingerprint")
    evidence = []
    invalidated = {(e["turn"], e["step"], e["scope"]) for e in session.runtime.evidence if not e["valid"]}
    for item in report.get("verification_evidence", []):
        hashes = item.get("hashes", {})
        matches = (
            (item["turn"], item["step"], item["scope"]) not in invalidated
            and current is not None
            and all(snapshot.get(p) == h for p, h in hashes.items())
        )
        evidence.append(
            dict(
                item,
                current=bool(
                    item.get("valid")
                    and matches
                    and (
                        item.get("scope") not in {"workspace_tests", "task_acceptance"} or recorded == current
                    )
                ),
            )
        )

    def current_attempt(attempt):
        return bool(
            current
            and attempt.get("valid")
            and attempt.get("fingerprint") == current
            and (attempt.get("turn"), attempt.get("step"), "task_acceptance") not in invalidated
        )

    state = acceptance.get("status", "unspecified")
    if state == "accepted" and (not attempts or not current_attempt(attempts[-1])):
        state = "invalidated"
    return dict(
        status=state,
        snapshot=current,
        recorded=recorded,
        evidence=evidence,
        files={p: (snapshot or {}).get(p) for p in report.get("changed_files", [])},
        attempts=[dict(a, current=current_attempt(a)) for a in attempts],
    )


def checkpoint_list(workspace):
    directory = Journal(workspace, "index").directory
    rows = []
    for file in sorted(directory.glob("*.db")):
        try:
            rows.append(Journal(workspace, file.stem).inspect())
        except (ValueError, OSError, CheckpointError, sqlite3.DatabaseError):
            rows.append(dict(id=file.stem, lifecycle="unreadable"))
    return rows


def memory_page(memory, layer, offset, key=None):
    if layer not in {"L0", "L1", "L2", "L3"} or offset < 0:
        raise ValueError("invalid memory page")
    if not memory:
        return dict(rows=[], next_offset=None)
    store = memory.store
    with store.transaction() as db:
        nodes = db.execute(
            "SELECT node_id,layer,node_type,task_id,created_at,status,version,"
            "CASE WHEN layer != 'L0' THEN content END AS preview FROM nodes WHERE project_id=? "
            "AND layer=? ORDER BY rowid DESC LIMIT 26 OFFSET ?",
            (memory.project_id, layer, offset),
        ).fetchall()
        rows = {
            n["node_id"]: dict(n, preview=public(n["preview"] or "", key)[:1000], entities=[], edges=[])
            for n in nodes[:25]
        }
        if rows:
            ids = ",".join("?" for _ in rows)
            for node, kind, name in db.execute(
                f"SELECT DISTINCT node_id,entity_type,name FROM node_entities JOIN entities USING(entity_id) "
                f"WHERE project_id=? AND node_id IN ({ids}) ORDER BY entity_type,name",
                (memory.project_id, *rows),
            ):
                rows[node]["entities"].append(dict(type=kind, name=name))
            for node, relation, target in db.execute(
                f"SELECT source_id,relation,target_id FROM edges JOIN nodes ON target_id=node_id "
                f"WHERE project_id=? AND source_id IN ({ids}) ORDER BY relation,target_id",
                (memory.project_id, *rows),
            ):
                rows[node]["edges"].append(dict(relation=relation, target=target))
    return dict(rows=list(rows.values()), next_offset=offset + 25 if len(nodes) > 25 else None)


def observation_page(session, ref, offset, key):
    if offset < 0:
        raise ValueError("invalid page offset")
    store = session.observations
    # Redact the complete source before slicing. An arbitrary offset must not reveal part of a credential.
    page = store.read(ref, 0, 4000)
    original = page.get("original_ref")
    chunks = [page["content"]]
    while page["next_offset"] is not None:
        if page["next_offset"] >= 2_000_000:
            raise ValueError("source exceeds Studio preview limit")
        page = store.read(ref, page["next_offset"], 4000)
        chunks.append(page["content"])
    text = public("".join(chunks), key)
    return dict(
        ref=ref,
        content=text[offset : offset + 1500],
        original_ref=original,
        next_offset=offset + 1500 if len(text) > offset + 1500 else None,
    )


class EvaluationRun:
    """Only named artifacts beneath the configured run; client requests select rows, never paths."""

    def __init__(self, directory):
        self.root = Path(directory).resolve() if directory else None

    def file(self, name):
        path = (self.root / name).resolve()
        if not path.is_relative_to(self.root) or not path.is_file() or path.stat().st_size > 32 * 1024**2:
            raise ValueError("evaluation artifact unavailable or too large")
        return path

    def view(self, index=None):
        if not self.root:
            return dict(rows=[], summary=[], format=None)
        if (self.root / "results.jsonl").is_file():
            fmt = "jsonl"
            with self.file("results.jsonl").open(encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
        elif (self.root / "results.csv").is_file():
            fmt = "csv"
            with self.file("results.csv").open(encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
        else:
            return dict(rows=[], summary=[], format=None)
        if index is not None:
            if not 0 <= index < len(rows):
                raise ValueError("unknown evaluation row")
            row = rows[index]
            raw = None
            name = row.get("raw") or ""
            if Path(name).name == "rows.jsonl" and not Path(name).is_absolute():
                with self.file(name).open(encoding="utf-8") as f:
                    for line in f:
                        item = json.loads(line)
                        if item.get("task") == row["task"] and item.get("strategy") == row["strategy"]:
                            raw = item
                            break
            return dict(row=row, raw=raw)
        summary = (
            json.loads(self.file("summary.json").read_text()) if (self.root / "summary.json").exists() else []
        )
        return dict(
            format=fmt,
            summary=summary,
            rows=[{k: r.get(k) for k in ("suite", "strategy", "task", "outcome", "provider")} for r in rows],
        )
