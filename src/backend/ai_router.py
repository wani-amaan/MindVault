"""
ai_router.py - Multi-Provider Free AI Key Router
Supports Google Gemini, Groq, and OpenRouter with multi-key rotation & failover.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

import httpx
from dotenv import load_dotenv

from src.backend.models import ProviderKeys

load_dotenv()


class NoAIKeysError(RuntimeError):
    """Raised when no API keys are configured in UI or environment."""


class AllProvidersFailedError(RuntimeError):
    """Raised when every configured key/provider fails."""


def _parse_keys_env(*var_names: str) -> List[str]:
    keys: List[str] = []
    for name in var_names:
        raw = os.getenv(name, "")
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in keys:
                keys.append(cleaned)
    return keys


def _merge_keys(ui_keys: List[str], env_keys: List[str]) -> List[str]:
    merged: List[str] = []
    for k in [*ui_keys, *env_keys]:
        cleaned = (k or "").strip()
        if cleaned and cleaned not in merged:
            merged.append(cleaned)
    return merged


class MultiProviderAIRouter:
    GEMINI_MODELS = ("gemini-3-flash-preview", "gemini-3.1-flash-lite-preview", "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-flash-latest")
    GEMINI_URL_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
    GROQ_MODEL = "llama-3.3-70b-versatile"
    OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
    OPENROUTER_MODEL = "meta-llama/llama-3.3-70b-instruct:free"

    def __init__(self, timeout_seconds: float = 35.0) -> None:
        self.timeout_seconds = timeout_seconds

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
                last_exc = httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
                continue
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
        assert last_exc is not None
        raise last_exc

    async def _call_openai_compat(
        self,
        client: httpx.AsyncClient,
        url: str,
        model: str,
        prompt: str,
        api_key: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> str:
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if extra_headers:
            headers.update(extra_headers)
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 2048,
        }
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]

    async def generate(
        self, prompt: str, ui_keys: Optional[ProviderKeys] = None
    ) -> Tuple[str, str]:
        """
        Tries each configured key across Gemini -> Groq -> OpenRouter.
        Automatically rotates to the next key/provider on 401/403/429/5xx/timeout/error.
        Returns (response_text, provider_label).
        """
        pool = self.collect_key_pool(ui_keys)
        total_keys = sum(len(v) for v in pool.values())
        if total_keys == 0:
            raise NoAIKeysError(
                "No AI API keys configured. Add a free Gemini, Groq, or OpenRouter key in API Keys Settings (or .env)."
            )

        errors: List[str] = []
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for provider, keys in pool.items():
                for idx, key in enumerate(keys, start=1):
                    try:
                        if provider == "gemini":
                            text = await self._call_gemini(client, prompt, key)
                        elif provider == "groq":
                            text = await self._call_openai_compat(
                                client, self.GROQ_URL, self.GROQ_MODEL, prompt, key
                            )
                        else:
                            text = await self._call_openai_compat(
                                client,
                                self.OPENROUTER_URL,
                                self.OPENROUTER_MODEL,
                                prompt,
                                key,
                                extra_headers={"X-Title": "MindVault"},
                            )
                        return text, f"{provider} (key #{idx})"
                    except httpx.HTTPStatusError as exc:
                        errors.append(f"{provider}#{idx}: HTTP {exc.response.status_code}")
                    except Exception as exc:
                        errors.append(f"{provider}#{idx}: {type(exc).__name__}")

        raise AllProvidersFailedError(
            "All configured AI keys failed or were rate-limited: " + "; ".join(errors)
        )
