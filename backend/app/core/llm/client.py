"""Wrapper LLM. Seluruh kode lain hanya bergantung pada LLMClient + tipe di file ini,
sehingga provider bisa diganti dengan mengimplementasikan LLMClient baru."""
from __future__ import annotations

import asyncio
import json
import logging
import time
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
class LLMUsage:
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    latency_ms: int | None = None


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    message: LLMMessage  # untuk ditambahkan ke history
    usage: LLMUsage | None = None


class LLMClient(ABC):
    @abstractmethod
    async def generate(
        self, system: str, messages: list[LLMMessage], tools: list[ToolSpec]
    ) -> LLMResponse: ...

    async def generate_json(
        self, system: str, prompt: str, schema: dict[str, Any]
    ) -> tuple[dict[str, Any], LLMUsage | None]:
        """Panggilan ringkas untuk output JSON terstruktur (tanpa tools)."""
        resp = await self.generate(system, [LLMMessage(role="user", text=prompt)], [])
        text = resp.text.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 2 and lines[0].startswith("```"):
                lines = lines[1:]
                if lines and lines[-1].strip().startswith("```"):
                    lines = lines[:-1]
                text = "\n".join(lines).strip()
        return json.loads(text), resp.usage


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
        self,
        api_key: str,
        model: str,
        timeout_seconds: float = 30.0,
        retry_delay: float = 1.0,
        thinking: str = "minimal",
    ) -> None:
        from google import genai

        self._model = model
        self._timeout = timeout_seconds
        self._retry_delay = retry_delay
        self._thinking = thinking
        self._client = genai.Client(api_key=api_key)
        self._thinking_config()  # validasi nilai GEMINI_THINKING sejak start

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        from google.genai import errors

        if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
            return True
        if isinstance(exc, errors.APIError):
            code = getattr(exc, "code", None)
            return code == 429 or (isinstance(code, int) and code >= 500)
        return False

    def _thinking_config(self) -> Any:
        """Thinking sekecil mungkin untuk obrolan biasa (target balasan < 5 detik).
        'default' = biarkan bawaan model. Gemini 2.5: budget 0; Gemini 3.x: level."""
        from google.genai import types

        mode = (self._thinking or "").strip().lower()
        if mode in ("", "default"):
            return None
        if self._model.startswith("gemini-2.5"):
            return types.ThinkingConfig(thinking_budget=0 if mode == "minimal" else -1)
        levels = {"minimal": "MINIMAL", "low": "LOW", "medium": "MEDIUM", "high": "HIGH"}
        if mode not in levels:
            raise ValueError(f"GEMINI_THINKING tidak valid: {self._thinking!r}")
        return types.ThinkingConfig(thinking_level=levels[mode])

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
            thinking_config=self._thinking_config(),
        )
        contents = self._to_contents(messages)

        async def _call() -> Any:
            return await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=self._model, contents=contents, config=config
                ),
                timeout=self._timeout,
            )

        t0 = time.perf_counter()
        resp = await call_with_retry(_call, self._retryable, self._retry_delay)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        meta = getattr(resp, "usage_metadata", None)
        usage = LLMUsage(
            model=self._model,
            input_tokens=getattr(meta, "prompt_token_count", None) if meta is not None else None,
            output_tokens=getattr(meta, "candidates_token_count", None) if meta is not None else None,
            thinking_tokens=getattr(meta, "thoughts_token_count", None) if meta is not None else None,
            latency_ms=latency_ms,
        )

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
            usage=usage,
        )

    async def generate_json(
        self, system: str, prompt: str, schema: dict[str, Any]
    ) -> tuple[dict[str, Any], LLMUsage | None]:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
            temperature=0.0,
            thinking_config=self._thinking_config(),
        )
        contents = [types.Content(role="user", parts=[types.Part(text=prompt)])]

        t0 = time.perf_counter()
        try:
            resp = await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=self._model, contents=contents, config=config
                ),
                timeout=self._timeout,
            )
        except Exception as exc:  # noqa: BLE001
            raise LLMError(str(exc)) from exc
        latency_ms = int((time.perf_counter() - t0) * 1000)

        meta = getattr(resp, "usage_metadata", None)
        usage = LLMUsage(
            model=self._model,
            input_tokens=getattr(meta, "prompt_token_count", None) if meta is not None else None,
            output_tokens=getattr(meta, "candidates_token_count", None) if meta is not None else None,
            thinking_tokens=getattr(meta, "thoughts_token_count", None) if meta is not None else None,
            latency_ms=latency_ms,
        )
        candidates = resp.candidates or []
        content = candidates[0].content if candidates else None
        parts = (content.parts if content else None) or []
        text = "".join(p.text for p in parts if p.text and not getattr(p, "thought", False)).strip()
        if not text:
            raise LLMError("empty JSON response from router")
        return json.loads(text), usage
