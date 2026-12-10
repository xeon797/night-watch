"""Gemini REST client for rule compilation.

Uses the public `generateContent` endpoint over plain HTTPS with the API key
in the `x-goog-api-key` header (never in the URL, never logged).

The client is deliberately thin: it knows how to send one prompt and parse one
response. Policy (which model, how many retries, whether to retry at all)
belongs to `GeminiCompiler`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_MODEL = ""
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
COOLDOWN_429_S = 30.0
COOLDOWN_503_S = 2.0

#: Errors that mean "this model will never work" - skip it for the rest of
#: the process rather than burning the budget on it.
_INVALID_MODEL_MARKERS = (
    "is not found",
    "not found for api version",
    "invalid model",
    "unknown model",
    "is not supported",
    "model not found",
)


class GeminiError(RuntimeError):
    """A Gemini call failed."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after_s: float | None = None,
        invalid_model: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after_s = retry_after_s
        self.invalid_model = invalid_model


@dataclass(slots=True)
class GeminiResult:
    """A successful model response."""

    text: str
    model: str
    latency_ms: int
    usage: dict[str, Any] = field(default_factory=dict)


def _strip_code_fences(text: str) -> str:
    """Remove a ```json ... ``` wrapper if the model emitted one."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    # ```json\n ... \n```
    stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
    stripped = stripped.removesuffix("```")
    return stripped.strip()


def parse_model_json(text: str) -> dict[str, Any]:
    """Parse a model response into JSON, defensively.

    Strips code fences, and if the model wrapped the object in prose, finds the
    outermost balanced {...} span.
    """
    cleaned = _strip_code_fences(text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        if start == -1:
            raise GeminiError("model response contained no JSON object") from None
        depth = 0
        in_string = False
        escape = False
        end = -1
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end == -1:
            raise GeminiError("model response contained no complete JSON object") from None
        try:
            parsed = json.loads(cleaned[start:end])
        except json.JSONDecodeError as exc:
            raise GeminiError(f"model response was not valid JSON: {exc}") from None
    if not isinstance(parsed, dict):
        raise GeminiError("model response was not a JSON object")
    return parsed


class TokenBucket:
    """A simple async token bucket limiting requests per minute."""

    def __init__(self, rpm: int, capacity: int | None = None) -> None:
        self.rpm = max(1, rpm)
        self.capacity = max(1, min(self.rpm, capacity if capacity is not None else self.rpm))
        self._tokens = float(self.capacity)
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, deadline: float | None = None) -> None:
        """Wait for a token without crossing an optional monotonic deadline."""
        while True:
            async with self._lock:
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    raise GeminiError("compile budget exhausted while waiting for request rate limit")
                elapsed = now - self._updated
                self._updated = now
                self._tokens = min(
                    float(self.capacity), self._tokens + elapsed * (self.rpm / 60.0)
                )
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                deficit = 1.0 - self._tokens
                wait_s = deficit * (60.0 / self.rpm)
                if deadline is not None:
                    wait_s = min(wait_s, deadline - now)
            await asyncio.sleep(min(wait_s, 5.0))


class GeminiClient:
    """A thin, budget-aware Gemini REST client."""

    def __init__(
        self,
        api_key: str | None = None,
        models: list[str] | None = None,
        rpm: int | None = None,
        concurrency: int | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        thinking_budget: int | None = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        raw_models = models if models is not None else _models_from_env()
        self.models: list[str] = [m.strip() for m in raw_models if m.strip()]
        conc_value = concurrency if concurrency is not None else _int_env("GEMINI_CONCURRENCY", 2)
        rpm_value = rpm if rpm is not None else _int_env("GEMINI_RPM", 5)
        self.bucket = TokenBucket(rpm_value, capacity=max(1, conc_value))
        self.semaphore = asyncio.Semaphore(max(1, conc_value))
        self.thinking_budget = (
            thinking_budget if thinking_budget is not None else _int_env("GEMINI_THINKING_BUDGET", 0) or None
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.0, read=30.0, write=10.0, pool=2.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
        self._invalid_models: set[str] = set()
        self._model_cooldowns: dict[str, float] = {}
        self._warned_missing_key = False

    @property
    def available(self) -> bool:
        """True when an API key is configured."""
        return bool(self.api_key)

    @property
    def usable_models(self) -> list[str]:
        """Models that are neither invalid nor in a quota/demand cooldown."""
        now = time.monotonic()
        return [
            model
            for model in self.models
            if model not in self._invalid_models
            and self._model_cooldowns.get(model, 0.0) <= now
        ]

    def mark_invalid_model(self, model: str) -> None:
        """Remember that a model name is bad (log loudly, once)."""
        if model in self._invalid_models:
            return
        self._invalid_models.add(model)
        logger.error(
            "Gemini model %s was rejected by the API and will not be used again "
            "(check the model name; the rest of the chain still works)",
            model,
        )

    async def aclose(self) -> None:
        """Close the underlying HTTP client if we own it."""
        if self._owns_client:
            await self._client.aclose()

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        model: str,
        deadline: float | None = None,
    ) -> GeminiResult:
        """Call `generateContent` and return the parsed JSON object.

        `deadline` is a monotonic timestamp; the call is aborted (and a
        GeminiError raised) when it would exceed it.
        """
        if not self.api_key:
            raise GeminiError("GEMINI_API_KEY is not set")

        payload = self._build_payload(system_prompt, user_prompt)
        url = f"{GEMINI_BASE_URL}/{model}:generateContent"

        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise GeminiError("compile budget exhausted before the call")

        async def _request() -> tuple[httpx.Response, int]:
            await self.bucket.acquire(deadline)
            async with self.semaphore:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    raise GeminiError("compile budget exhausted before the call")
                started = time.monotonic()
                try:
                    response = await self._client.post(
                        url,
                        headers={
                            "x-goog-api-key": self.api_key,
                            "content-type": "application/json",
                        },
                        json=payload,
                        timeout=httpx.Timeout(
                            connect=min(2.0, left) if left is not None else 2.0,
                            read=max(0.01, left) if left is not None else 30.0,
                            write=max(0.01, left) if left is not None else 10.0,
                            pool=max(0.01, left) if left is not None else 2.0,
                        ),
                    )
                except httpx.TimeoutException as exc:
                    raise GeminiError(f"model call timed out: {exc}") from None
                except httpx.HTTPError as exc:
                    raise GeminiError(f"model call failed: {exc}") from None
                return response, int((time.monotonic() - started) * 1000)

        try:
            if remaining is None:
                response, latency_ms = await _request()
            else:
                async with asyncio.timeout(remaining):
                    response, latency_ms = await _request()
        except TimeoutError:
            raise GeminiError("compile budget exhausted during the model call") from None

        if response.status_code != 200:
            error = self._error_for(response, model)
            if response.status_code in (429, 503):
                cooldown = COOLDOWN_429_S if response.status_code == 429 else COOLDOWN_503_S
                self._model_cooldowns[model] = time.monotonic() + cooldown
                logger.warning(
                    "Gemini model %s cooled down for %.0fs after HTTP %s",
                    model,
                    cooldown,
                    response.status_code,
                )
            raise error

        try:
            data = response.json()
        except ValueError:
            raise GeminiError(f"model returned a non-JSON body (HTTP {response.status_code})") from None

        text = self._extract_text(data)
        usage = data.get("usageMetadata") or {}
        parse_model_json(text)  # validates the body; raises GeminiError on bad JSON
        return GeminiResult(text=text, model=model, latency_ms=latency_ms, usage=usage)

    def _build_payload(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        generation_config: dict[str, Any] = {
            "temperature": 0,
            "responseMimeType": "application/json",
            "maxOutputTokens": 4096,
        }
        # Only send thinkingConfig when explicitly configured: models that do
        # not support it reject the request with HTTP 400.
        if self.thinking_budget is not None:
            generation_config["thinkingConfig"] = {"thinkingBudget": self.thinking_budget}
        return {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": generation_config,
        }

    def _extract_text(self, data: dict[str, Any]) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            raise GeminiError("model returned no candidates")
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        texts = [p.get("text") for p in parts if isinstance(p.get("text"), str)]
        if not texts:
            raise GeminiError("model returned no text parts")
        return "".join(texts)

    def _error_for(self, response: httpx.Response, model: str) -> GeminiError:
        body = response.text
        lower = body.lower()
        invalid = response.status_code == 404 or any(m in lower for m in _INVALID_MODEL_MARKERS)
        if invalid:
            self.mark_invalid_model(model)
        retry_after = _retry_after_seconds(response)
        return GeminiError(
            f"model call failed with HTTP {response.status_code}: {body[:400]}",
            status=response.status_code,
            retry_after_s=retry_after,
            invalid_model=invalid,
        )


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Honour Retry-After, or error.details retryDelay, for a 429/503."""
    header = response.headers.get("retry-after")
    if header:
        try:
            return max(0.0, float(header))
        except ValueError:
            pass
    try:
        data = response.json()
    except ValueError:
        return None
    details = data.get("error", {}).get("details") or []
    for detail in details:
        delay = detail.get("retryDelay")
        if isinstance(delay, str) and delay.endswith("s"):
            try:
                return max(0.0, float(delay[:-1]))
            except ValueError:
                continue
    return None


def _models_from_env() -> list[str]:
    raw = os.environ.get("GEMINI_MODELS", "").strip()
    if not raw:
        raw = os.environ.get("GEMINI_MODEL", "").strip()
    return [m.strip() for m in raw.split(",") if m.strip()]


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


__all__ = [
    "DEFAULT_MODEL",
    "GEMINI_BASE_URL",
    "GeminiClient",
    "GeminiError",
    "GeminiResult",
    "TokenBucket",
    "parse_model_json",
]
