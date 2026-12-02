"""Unit tests for MultiProviderAIRouter key pooling, ordering, and model fallback."""
from __future__ import annotations

import httpx
import pytest

from src.backend.ai_router import (
    AllProvidersFailedError,
    MultiProviderAIRouter,
    NoAIKeysError,
)
from src.backend.models import ProviderKeys


def test_collect_key_pool_prioritizes_ui_before_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "env-g1, env-g2;env-g3")
    monkeypatch.setenv("GEMINI_API_KEY", "env-g2")
    monkeypatch.setenv("GROQ_API_KEY", "env-groq1")
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)

    router = MultiProviderAIRouter()
    ui_keys = ProviderKeys(
        gemini_keys=["ui-g1, ui-g2", "env-g1"],
        openrouter_keys=["ui-or1"],
    )
    pool = router.collect_key_pool(ui_keys)

    assert pool["gemini"] == ["ui-g1", "ui-g2", "env-g1", "env-g2", "env-g3"]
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
async def test_generate_rotates_keys_and_falls_back_models_on_404_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    calls: list[tuple[str, str]] = []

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
                calls.append(("gemini", url))
                if "key=g1" in url:
                    return httpx.Response(429, request=req, json={"error": "rate limit"})
                return httpx.Response(401, request=req, json={"error": "unauthorized"})
            if "api.groq.com" in url:
                model = (json or {}).get("model", "")
                calls.append(("groq", model))
                if model == "llama-3.3-70b-versatile":
                    return httpx.Response(503, request=req, json={"error": "overloaded"})
                return httpx.Response(
                    200,
                    request=req,
                    json={"choices": [{"message": {"content": "Groq fallback succeeded!"}}]},
                )
            return httpx.Response(500, request=req)

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClient)

    router = MultiProviderAIRouter()
    ui_keys = ProviderKeys(gemini_keys=["g1", "g2"], groq_keys=["gr1"])
    text, provider = await router.generate("Test prompt", ui_keys=ui_keys)

    assert text == "Groq fallback succeeded!"
    assert provider == "groq (key #1)"
    assert [c[0] for c in calls] == ["gemini", "gemini", "groq", "groq"]
    assert calls[2][1] == "llama-3.3-70b-versatile"
    assert calls[3][1] == "llama-3.1-8b-instant"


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


@pytest.mark.asyncio
async def test_cooldown_skips_dead_key_on_second_call(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY", "GEMINI_API_KEYS",
        "GROQ_API_KEY", "GROQ_API_KEYS",
        "OPENROUTER_API_KEY", "OPENROUTER_API_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    tried: list[str] = []

    class MockClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, headers=None, json=None):
            req = httpx.Request("POST", url)
            if "key=bad" in url:
                tried.append("bad")
                return httpx.Response(401, request=req)
            tried.append("good")
            return httpx.Response(
                200,
                request=req,
                json={"candidates": [{"content": {"parts": [{"text": "OK"}]}}]},
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockClient)
    router = MultiProviderAIRouter()
    keys = ProviderKeys(gemini_keys=["bad", "good"])

    _, prov1 = await router.generate("One", ui_keys=keys)
    _, prov2 = await router.generate("Two", ui_keys=keys)
    assert prov1 == "gemini (key #2)"
    assert prov2 == "gemini (key #2)"
    # Second call should skip "bad" completely
    assert tried == ["bad", "good", "good"]
