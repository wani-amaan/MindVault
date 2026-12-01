"""Unit tests for MultiProviderAIRouter key pooling and rotation."""
from __future__ import annotations

import httpx
import pytest

from src.backend.ai_router import (
    AllProvidersFailedError,
    MultiProviderAIRouter,
    NoAIKeysError,
)
from src.backend.models import ProviderKeys


def test_collect_key_pool_merges_ui_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "env-g1, env-g2")
    monkeypatch.setenv("GEMINI_API_KEY", "env-g2")
    monkeypatch.setenv("GROQ_API_KEY", "env-groq1")
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)

    router = MultiProviderAIRouter()
    ui_keys = ProviderKeys(
        gemini_keys=["ui-g1", "env-g1"],
        openrouter_keys=["ui-or1"],
    )
    pool = router.collect_key_pool(ui_keys)

    assert pool["gemini"] == ["ui-g1", "env-g1", "env-g2"]
    assert pool["groq"] == ["env-groq1"]
    assert pool["openrouter"] == ["ui-or1"]


@pytest.mark.asyncio
async def test_generate_raises_when_no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    router = MultiProviderAIRouter()
    with pytest.raises(NoAIKeysError):
        await router.generate("Hello")


@pytest.mark.asyncio
async def test_generate_rotates_on_429_and_401(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    calls: list[str] = []

    class MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, headers=None, json=None):
            req = httpx.Request("POST", url)
            if "generativelanguage.googleapis.com" in url:
                calls.append("gemini")
                if "key=g1" in url:
                    return httpx.Response(429, request=req, json={"error": "rate limit"})
                return httpx.Response(401, request=req, json={"error": "unauthorized"})
            if "api.groq.com" in url:
                calls.append("groq")
                return httpx.Response(
                    200,
                    request=req,
                    json={"choices": [{"message": {"content": "Groq succeeded!"}}]},
                )
            return httpx.Response(500, request=req)

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClient)

    router = MultiProviderAIRouter()
    ui_keys = ProviderKeys(gemini_keys=["g1", "g2"], groq_keys=["gr1"])
    text, provider = await router.generate("Test prompt", ui_keys=ui_keys)

    assert text == "Groq succeeded!"
    assert provider == "groq (key #1)"
    assert calls == ["gemini", "gemini", "groq"]


@pytest.mark.asyncio
async def test_generate_raises_when_all_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, headers=None, json=None):
            return httpx.Response(429, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "AsyncClient", FailingClient)

    router = MultiProviderAIRouter()
    with pytest.raises(AllProvidersFailedError):
        await router.generate("Test", ui_keys=ProviderKeys(openrouter_keys=["or1"]))
