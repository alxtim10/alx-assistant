"""Wrapper LLM. Seluruh kode lain hanya bergantung pada LLMClient + tipe di file ini,
sehingga provider bisa diganti dengan mengimplementasikan LLMClient baru."""
from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

import httpx

log = logging.getLogger(__name__)
T = TypeVar("T")


class LLMError(Exception):
    """Kegagalan pemanggilan LLM (setelah retry)."""


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]


@dataclass
class ToolCallResult:
    name: str
    response: dict[str, Any]


@dataclass
class LLMMessage:
    role: Literal["user", "assistant", "tool"]
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolCallResult] = field(default_factory=list)
    raw: Any = None  # konten asli provider (mis. thought signature), dipakai ulang apa adanya


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    message: LLMMessage  # untuk ditambahkan ke history


class LLMClient(ABC):
    @abstractmethod
    async def generate(
        self, system: str, messages: list[LLMMessage], tools: list[ToolSpec]
    ) -> LLMResponse: ...


async def call_with_retry(
    fn: Callable[[], Awaitable[T]],
    is_retryable: Callable[[Exception], bool],
    delay: float = 1.0,
) -> T:
    """Coba sekali lagi (total 2 percobaan) kalau error-nya timeout / 429 / 5xx."""
    try:
        return await fn()
    except Exception as exc:  # noqa: BLE001
        if not is_retryable(exc):
            raise LLMError(str(exc)) from exc
        log.warning("LLM error (retry sekali): %r", exc)
    await asyncio.sleep(delay)
    try:
        return await fn()
    except Exception as exc:  # noqa: BLE001
        raise LLMError(str(exc)) from exc


class GeminiClient(LLMClient):
    def __init__(
        self, api_key: str, model: str, timeout_seconds: float = 30.0, retry_delay: float = 1.0
    ) -> None:
        from google import genai

        self._model = model
        self._timeout = timeout_seconds
        self._retry_delay = retry_delay
        self._client = genai.Client(api_key=api_key)

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        from google.genai import errors

        if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
            return True
        if isinstance(exc, errors.APIError):
            code = getattr(exc, "code", None)
            return code == 429 or (isinstance(code, int) and code >= 500)
        return False

    def _to_contents(self, messages: list[LLMMessage]) -> list[Any]:
        from google.genai import types

        contents: list[Any] = []
        for m in messages:
            if m.raw is not None:
                contents.append(m.raw)
            elif m.role == "tool":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(name=r.name, response=r.response)
                            for r in m.tool_results
                        ],
                    )
                )
            else:
                role = "model" if m.role == "assistant" else "user"
                contents.append(types.Content(role=role, parts=[types.Part(text=m.text or "")]))
        return contents

    async def generate(
        self, system: str, messages: list[LLMMessage], tools: list[ToolSpec]
    ) -> LLMResponse:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name,
                            description=t.description,
                            parameters_json_schema=t.parameters,
                        )
                        for t in tools
                    ]
                )
            ]
            if tools
            else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        contents = self._to_contents(messages)

        async def _call() -> Any:
            return await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=self._model, contents=contents, config=config
                ),
                timeout=self._timeout,
            )

        resp = await call_with_retry(_call, self._retryable, self._retry_delay)

        candidates = resp.candidates or []
        content = candidates[0].content if candidates else None
        parts = (content.parts if content else None) or []
        text = "".join(p.text for p in parts if p.text and not getattr(p, "thought", False))
        calls = [
            ToolCall(name=p.function_call.name, args=dict(p.function_call.args or {}))
            for p in parts
            if p.function_call
        ]
        return LLMResponse(
            text=text.strip(),
            tool_calls=calls,
            message=LLMMessage(role="assistant", text=text, tool_calls=calls, raw=content),
        )
