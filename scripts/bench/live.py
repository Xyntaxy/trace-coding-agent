"""Pinned Magpie Chat Completions pilot. Count the transport attempt before sending it."""

import json
import os

import httpx
from trace_agent.context import ContextBudget, estimate
from trace_agent.llm import OpenAIModelClient
from .fixtures import PILOT


def discover():
    url = PILOT["base_url"] + "/models"
    with httpx.Client(trust_env=False, timeout=5, follow_redirects=False) as client:
        response = client.get(url)
        response.raise_for_status()
        models = response.json()["data"]
    if not any(m["id"] == PILOT["model"] and m.get("owned_by") == PILOT["owner"] for m in models):
        raise RuntimeError("pinned model/owner unavailable")
    return dict(listed=len(models), model=PILOT["model"], owner=PILOT["owner"], endpoint=url)


class WireLedger:
    def __init__(self, root, task, arm):
        self.path = root / "wire.jsonl"
        self.task, self.arm = task, arm
        self.reason = None
        self.usage = []
        self.posts = 0

    def stop(self, reason):
        self.reason = reason
        raise RuntimeError(reason)

    def append(self, kind, **row):
        with self.path.open("a") as f:
            f.write(json.dumps(dict(kind=kind, task=self.task, arm=self.arm, **row)) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def request(self, req):
        body = json.loads(req.content)
        if (
            req.method != "POST"
            or str(req.url) != PILOT["base_url"] + "/chat/completions"
            or body.get("model") != PILOT["model"]
            or body.get("max_completion_tokens") != PILOT["output_limit_per_post"]
        ):
            self.stop("route_mismatch")
        prior = (
            [json.loads(line) for line in self.path.read_text().splitlines()] if self.path.exists() else []
        )
        attempts = [row for row in prior if row["kind"] == "attempt"]
        estimate_input = 8 + estimate(body["tools"]) + sum(map(estimate, body["messages"]))
        if (
            len(attempts) >= PILOT["posts_total"]
            or sum(r["arm"] == self.arm and r["task"] == self.task for r in attempts)
            >= PILOT["posts_per_arm"]
            or estimate_input > PILOT["estimated_input_limit_per_post"]
        ):
            self.stop("budget_exhausted")
        self.append("attempt", seq=len(attempts) + 1, estimated_input=estimate_input)
        self.posts += 1

    def response(self, res):
        self.append("http", status=res.status_code)
        if res.status_code != 200:
            self.stop("authentication_failure" if res.status_code in (401, 403) else "infrastructure_failure")
        body = json.loads(res.read())
        usage = body.get("usage") or {}
        keys = ("prompt_tokens", "completion_tokens", "total_tokens")
        if not all(type(usage.get(k)) is int and usage[k] >= 0 for k in keys):
            self.stop("missing_usage")
        counts = {k: usage[k] for k in keys}
        self.usage.append(counts)
        self.append("usage", **counts, model_matches=body.get("model") == PILOT["model"])
        if body.get("model") != PILOT["model"] or body.get("provider", PILOT["owner"]) != PILOT["owner"]:
            self.stop("route_mismatch")
        if (
            usage["prompt_tokens"] > PILOT["estimated_input_limit_per_post"]
            or usage["completion_tokens"] > PILOT["output_limit_per_post"]
        ):
            self.stop("budget_exhausted")

    def client(self, transport=None):
        http_client = httpx.Client(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=45,
            event_hooks={"request": [self.request], "response": [self.response]},
        )
        key = (
            os.getenv("OPENAI_API_KEY")
            if os.getenv("OPENAI_BASE_URL", "").rstrip("/") == PILOT["base_url"]
            else None
        )
        return OpenAIModelClient(
            api_key=key or "local-sdk-placeholder",
            model=PILOT["model"],
            base_url=PILOT["base_url"],
            timeout=45,
            max_retries=0,
            context_budget=ContextBudget(16768, 512, 256),
            http_client=http_client,
        )
