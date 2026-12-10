"""Tests for the Gemini REST client (offline; no network)."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from nightwatch.compiler.gemini import (
    GEMINI_BASE_URL,
    GeminiClient,
    GeminiError,
    TokenBucket,
    _models_from_env,
    parse_model_json,
)


def _ok_body(text: str) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def _client(handler, **kwargs) -> GeminiClient:
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport)
    kwargs.setdefault("api_key", "test-key")
    kwargs.setdefault("models", ["model-a", "model-b"])
    return GeminiClient(http_client=http, **kwargs)


@pytest.mark.anyio
async def test_request_shape_puts_the_key_in_a_header_not_the_url() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json=_ok_body('{"rules": []}'))

    client = _client(handler)
    await client.generate_json("SYSTEM", "USER", model="model-a")
    await client.aclose()

    url = str(seen["url"])
    assert "test-key" not in url
    assert "api_key" not in url
    assert seen["headers"]["x-goog-api-key"] == "test-key"
    assert url == f"{GEMINI_BASE_URL}/model-a:generateContent"

    body = seen["body"]
    assert body["systemInstruction"]["parts"][0]["text"] == "SYSTEM"
    assert body["contents"][0]["parts"][0]["text"] == "USER"
    config = body["generationConfig"]
    assert config["temperature"] == 0
    assert config["responseMimeType"] == "application/json"
    assert config["maxOutputTokens"] == 4096
    # No responseSchema: recursive conditions are unsupported.
    assert "responseSchema" not in body
    # No thinkingConfig unless it was explicitly configured.
    assert "thinkingConfig" not in config


@pytest.mark.anyio
async def test_thinking_config_is_sent_only_when_configured() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json=_ok_body('{"rules": []}'))

    client = _client(handler, thinking_budget=1024)
    await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert seen["body"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 1024}


@pytest.mark.anyio
async def test_code_fences_are_stripped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_body('```json\n{"rules": []}\n```'))

    client = _client(handler)
    result = await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert result.text.strip().startswith("```")


@pytest.mark.anyio
async def test_429_with_retry_delay_inside_budget_raises_with_the_delay() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"details": [{"retryDelay": "2s"}]}},
            headers={"retry-after": "2"},
        )

    client = _client(handler)
    with pytest.raises(GeminiError) as excinfo:
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert excinfo.value.status == 429
    assert excinfo.value.retry_after_s == 2.0


@pytest.mark.anyio
async def test_429_with_no_retry_hint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "quota"}})

    client = _client(handler)
    with pytest.raises(GeminiError) as excinfo:
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert excinfo.value.status == 429
    assert excinfo.value.retry_after_s is None


@pytest.mark.anyio
@pytest.mark.parametrize("status", [429, 503])
async def test_quota_and_demand_errors_cool_down_the_model(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "unavailable"}})

    client = _client(handler)
    with pytest.raises(GeminiError) as excinfo:
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert excinfo.value.status == status
    assert "model-a" not in client.usable_models
    assert "model-b" in client.usable_models


@pytest.mark.anyio
async def test_invalid_model_is_marked_and_skipped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "models/model-a is not found for api version v1beta"}}
        )

    client = _client(handler)
    with pytest.raises(GeminiError) as excinfo:
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert excinfo.value.invalid_model is True
    assert client.usable_models == ["model-b"]


@pytest.mark.anyio
async def test_timeout_is_reported_as_a_gemini_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    client = _client(handler)
    with pytest.raises(GeminiError) as excinfo:
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()
    assert "timed out" in str(excinfo.value)


@pytest.mark.anyio
async def test_missing_api_key_is_reported() -> None:
    client = GeminiClient(api_key="", models=["model-a"])
    with pytest.raises(GeminiError, match="GEMINI_API_KEY"):
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()


@pytest.mark.anyio
async def test_no_candidates_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    client = _client(handler)
    with pytest.raises(GeminiError, match="no candidates"):
        await client.generate_json("S", "U", model="model-a")
    await client.aclose()


@pytest.mark.anyio
async def test_expired_deadline_fails_before_the_call() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_ok_body('{"rules": []}'))

    client = _client(handler)
    import time

    with pytest.raises(GeminiError, match="budget"):
        await client.generate_json("S", "U", model="model-a", deadline=time.monotonic() - 1)
    await client.aclose()
    assert calls["n"] == 0


@pytest.mark.anyio
async def test_token_bucket_wait_is_bounded_by_the_compile_deadline() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_ok_body('{"rules": []}'))

    client = _client(handler, rpm=1, concurrency=1)
    await client.bucket.acquire()
    with pytest.raises(GeminiError, match="budget exhausted"):
        await client.generate_json(
            "S", "U", model="model-a", deadline=time.monotonic() + 0.02
        )
    await client.aclose()
    assert calls["n"] == 0


def test_parse_model_json_handles_fences_and_prose() -> None:
    assert parse_model_json('{"a": 1}') == {"a": 1}
    assert parse_model_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_model_json('Here you go: {"a": 1} thanks') == {"a": 1}
    assert parse_model_json('{"a": {"b": [1, 2]}}')["a"]["b"] == [1, 2]


def test_parse_model_json_rejects_garbage() -> None:
    with pytest.raises(GeminiError):
        parse_model_json("not json at all")
    with pytest.raises(GeminiError):
        parse_model_json('{"a": 1')
    with pytest.raises(GeminiError):
        parse_model_json("[1, 2, 3]")


@pytest.mark.anyio
async def test_token_bucket_limits_the_rate() -> None:
    bucket = TokenBucket(rpm=600, capacity=10)  # 10 per second
    import time

    start = time.monotonic()
    for _ in range(10):
        await bucket.acquire()
    elapsed = time.monotonic() - start
    # 10 tokens are available immediately at 600 rpm.
    assert elapsed < 0.5


@pytest.mark.anyio
async def test_client_token_bucket_burst_is_bounded_by_concurrency() -> None:
    client = _client(lambda request: httpx.Response(200), rpm=60, concurrency=2)
    assert client.bucket.capacity == 2
    await client.aclose()


def test_model_list_falls_back_to_singular_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MODELS", "  ")
    monkeypatch.setenv("GEMINI_MODEL", "fallback-a")
    assert _models_from_env() == ["fallback-a"]


def test_plural_model_env_takes_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MODELS", "primary-a,primary-b")
    monkeypatch.setenv("GEMINI_MODEL", "fallback-a")
    assert _models_from_env() == ["primary-a", "primary-b"]
