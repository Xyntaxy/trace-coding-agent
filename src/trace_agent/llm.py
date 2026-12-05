from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from httpx import Client as HttpClient
from openai import OpenAI

from .context import ContextBudget


class ModelClient(Protocol):
    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ModelMessage: ...


@dataclass(frozen=True)
class ModelFunction:
    name: str
    arguments: str


@dataclass(frozen=True)
class ModelToolCall:
    id: str
    function: ModelFunction


@dataclass(frozen=True)
class ModelUsage:
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None


@dataclass(frozen=True)
class ModelMessage:
    """Provider-independent assistant message consumed by AgentSession."""

    content: str | None = None
    tool_calls: tuple[ModelToolCall, ...] = ()
    usage: ModelUsage | None = None
    output_truncated: bool = False

    def model_dump(self, exclude_none: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {"role": "assistant"}
        if self.content is not None or not exclude_none:
            result["content"] = self.content
        if self.tool_calls:
            result["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    },
                }
                for call in self.tool_calls
            ]
        return result


class MockScriptExhausted(RuntimeError):
    """The runtime requested more responses than the script provides."""


class MockModelClient:
    """Replay a finite script through the same interface as the live provider."""

    def __init__(self, responses: list[ModelMessage | Exception]) -> None:
        self._responses = tuple(responses)
        self._index = 0
        self._calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []

    @property
    def calls(self) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        return deepcopy(self._calls)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelMessage:
        self._calls.append(deepcopy((messages, tools)))
        if self._index >= len(self._responses):
            raise MockScriptExhausted(
                f"mock model script exhausted after {len(self._responses)} responses"
            )
        response = self._responses[self._index]
        self._index += 1
        if isinstance(response, Exception):
            raise response
        return response


class OpenAIModelClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 90.0,
        max_retries: int = 2,
        context_budget: ContextBudget = ContextBudget(),
        http_client: HttpClient | None = None,
    ) -> None:
        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
        )
        self.model = model
        self.context_budget = context_budget

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelMessage:
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                max_completion_tokens=self.context_budget.output,
            )
        except Exception as exc:
            # Gateway diagnostics can echo a key, a request body or headers. Only expose
            # the exception type and numeric status to the session, trace and memory.
            status = getattr(exc, 'status_code', None)
            detail = f'HTTP {status}' if type(status) is int else type(exc).__name__
            raise RuntimeError(f'Model gateway request failed ({detail})') from None
        message = response.choices[0].message
        calls = []
        for call in message.tool_calls or ():
            if call.type != "function":
                raise ValueError(f"unsupported tool call type: {call.type}")
            calls.append(
                ModelToolCall(call.id, ModelFunction(call.function.name, call.function.arguments))
            )
        usage = response.usage
        return ModelMessage(
            content=message.content,
            output_truncated=getattr(response.choices[0], "finish_reason", None) == "length",
            tool_calls=tuple(calls),
            usage=ModelUsage(usage.prompt_tokens, usage.completion_tokens, usage.total_tokens)
            if usage is not None else None,
        )
