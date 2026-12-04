from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MemoryNode:
    node_id: str
    project_id: str
    task_id: str
    layer: str
    node_type: str
    content: str
    status: str = "active"
    confidence: float = 1.0
    created_at: str = ""
    valid_from: str = ""
    valid_to: str = ""
    version: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MemoryEdge:
    source_id: str
    target_id: str
    relation: str
    task_id: str
    created_at: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Entity:
    entity_id: str
    project_id: str
    entity_type: str
    name: str
    normalized_name: str


@dataclass(frozen=True)
class TraceStep:
    node_id: str
    layer: str
    node_type: str
    content: str
    relation_from_parent: str | None = None


@dataclass(frozen=True)
class RetrievedMemory:
    node: MemoryNode
    score: float
    trace: list[TraceStep]
    matched_entities: list[str] = field(default_factory=list)
    entities: list[dict[str, str]] = field(default_factory=list)

    validity: str = 'historical'
    evidence_kind: str = 'historical_record'

    def as_context(self) -> str:
        sources = [step.node_id for step in self.trace if step.layer == "L0"]
        source_text = ", ".join(sources[:3]) or "no L0 source"
        return (
            f"{self.node.node_id} ({self.evidence_kind}, {self.validity}): "
            f"{self.node.content}\nSource (read_observation): {source_text}"
        )

    def as_evidence(self) -> dict[str, Any]:
        return {
            "node_id": self.node.node_id,
            "project_id": self.node.project_id,
            "task_id": self.node.task_id,
            "provenance": {key: self.node.metadata[key] for key in ("final_event", "step", "turn", "attempt",
                "after_hash", "hashes", "path", "workspace_fingerprint", "contract") if key in self.node.metadata},
            "layer": self.node.layer,
            "node_type": self.node.node_type,
            "content": self.node.content,
            "validity": self.validity,
            "evidence_kind": self.evidence_kind,
            "score": round(self.score, 4),
            "verified": self.evidence_kind == "contract_acceptance" and self.validity == "current",
            "recorded_verified": bool(self.node.metadata.get("verified")),
            "entities": list(self.entities),
            "trace": [
                {
                    "node_id": step.node_id,
                    "layer": step.layer,
                    "node_type": step.node_type,
                    "content": step.content,
                    "relation": step.relation_from_parent,
                }
                for step in self.trace
            ],
        }
