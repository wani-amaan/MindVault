"""
ai_router.py - Multi-Provider API Key Router
Supports unlimited comma/newline-separated keys (UI first, then .env) across
Google Gemini, Groq, and OpenRouter (both free and paid tiers) with automatic
model fallback and key rotation.
"""
from __future__ import annotations

import os
import re
import time
from typing import Dict, List, Optional, Sequence, Tuple

import httpx
from dotenv import load_dotenv

from src.backend.models import ProviderKeys

load_dotenv()


class NoAIKeysError(RuntimeError):
    """Raised when no API keys are configured in UI or environment."""


class AllProvidersFailedError(RuntimeError):
    """Raised when every configured key/provider fails."""


def _split_key_string(raw: str) -> List[str]:
    if not raw:
        return []
    return [part.strip() for part in re.split(r"[\s,;]+", raw) if part.strip()]


def _parse_keys_env(*var_names: str) -> List[str]:
    keys: List[str] = []
    for name in var_names:
        for cleaned in _split_key_string(os.getenv(name, "")):
            if cleaned not in keys:
                keys.append(cleaned)
    return keys


def _merge_keys(ui_keys: Sequence[str], env_keys: Sequence[str]) -> List[str]:
    """UI keys are prioritized first, followed by .env keys, with duplicates removed."""
    merged: List[str] = []
    for raw in [*ui_keys, *env_keys]:
        for cleaned in _split_key_string(raw):
            if cleaned not in merged:
                merged.append(cleaned)
    return merged


class MultiProviderAIRouter:
    GEMINI_MODELS = (
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite-preview",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
    )
    GEMINI_URL_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
    GROQ_MODELS = (
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
    )

    OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
    OPENROUTER_MODELS = (
        "meta-llama/llama-3.3-70b-instruct:free",
        "google/gemma-3-27b-it:free",
        "openai/gpt-4o-mini",
    )

    def __init__(self, timeout_seconds: float = 20.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._cooldowns: Dict[str, float] = {}

    def collect_key_pool(self, ui_keys: Optional[ProviderKeys] = None) -> Dict[str, List[str]]:
        ui = ui_keys or ProviderKeys()
        return {
            "gemini": _merge_keys(ui.gemini_keys, _parse_keys_env("GEMINI_API_KEYS", "GEMINI_API_KEY")),
            "groq": _merge_keys(ui.groq_keys, _parse_keys_env("GROQ_API_KEYS", "GROQ_API_KEY")),
            "openrouter": _merge_keys(ui.openrouter_keys, _parse_keys_env("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY")),
        }

    async def _call_gemini(self, client: httpx.AsyncClient, prompt: str, api_key: str) -> str:
        last_exc: Optional[Exception] = None
        for model in self.GEMINI_MODELS:
            url = self.GEMINI_URL_TEMPLATE.format(model=model)
            resp = await client.post(
                f"{url}?key={api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
            )
            if resp.status_code in (404, 503):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
                continue
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
        assert last_exc is not None
        raise last_exc

    async def _call_openai_compat_models(
        self,
        client: httpx.AsyncClient,
        url: str,
        models: Sequence[str],
        prompt: str,
        api_key: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> str:
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if extra_headers:
            headers.update(extra_headers)

        last_exc: Optional[Exception] = None
        for model in models:
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 2048,
            }
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code in (404, 503):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
                continue
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        assert last_exc is not None
        raise last_exc

    def clear_cooldowns(self) -> None:
        self._cooldowns.clear()

    def _is_cooling_down(self, provider: str, key: str) -> bool:
        until = self._cooldowns.get(f"{provider}:{key}", 0.0)
        return time.monotonic() < until

    def _mark_cooldown(self, provider: str, key: str, status_code: Optional[int]) -> None:
        if status_code in (401, 403):
            self._cooldowns[f"{provider}:{key}"] = time.monotonic() + 300.0
        elif status_code == 429:
            self._cooldowns[f"{provider}:{key}"] = time.monotonic() + 60.0

    async def generate(
        self,
        prompt: str,
        ui_keys: Optional[ProviderKeys] = None,
        bypass_cooldown: bool = False,
    ) -> Tuple[str, str]:
        """
        Tries each configured key (UI first, then .env) across Gemini -> Groq -> OpenRouter.
        Automatically tries model fallbacks on 404/503 and rotates keys on errors/rate limits.
        """
        pool = self.collect_key_pool(ui_keys)
        total_keys = sum(len(v) for v in pool.values())
        if total_keys == 0:
            raise NoAIKeysError(
                "No API keys configured in UI settings or .env."
            )

        errors: List[str] = []
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for provider, keys in pool.items():
                # Active keys first; cooled-down keys last (if all are cooling down, still try)
                ordered = sorted(
                    enumerate(keys, start=1),
                    key=lambda pair: (0 if bypass_cooldown or not self._is_cooling_down(provider, pair[1]) else 1),
                )
                for idx, key in ordered:
                    if not bypass_cooldown and self._is_cooling_down(provider, key) and len(keys) > 1:
                        errors.append(f"{provider}#{idx}: cooldown")
                        continue
                    try:
                        if provider == "gemini":
                            text = await self._call_gemini(client, prompt, key)
                        elif provider == "groq":
                            text = await self._call_openai_compat_models(
                                client, self.GROQ_URL, self.GROQ_MODELS, prompt, key
                            )
                        else:
                            text = await self._call_openai_compat_models(
                                client,
                                self.OPENROUTER_URL,
                                self.OPENROUTER_MODELS,
                                prompt,
                                key,
                                extra_headers={"X-Title": "MindVault"},
                            )
                        self._cooldowns.pop(f"{provider}:{key}", None)
                        return text, f"{provider} (key #{idx})"
                    except httpx.HTTPStatusError as exc:
                        self._mark_cooldown(provider, key, exc.response.status_code)
                        errors.append(f"{provider}#{idx}: HTTP {exc.response.status_code}")
                    except Exception as exc:
                        errors.append(f"{provider}#{idx}: {type(exc).__name__}")

        summary_errors = "; ".join(errors[:8])
        if len(errors) > 8:
            summary_errors += f"; ... (+{len(errors) - 8} more)"
        raise AllProvidersFailedError(
            "All configured API keys failed or were rate-limited: " + summary_errors
        )
