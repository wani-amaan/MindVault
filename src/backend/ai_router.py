"""
ai_router.py - Multi-Provider API Key Router
Supports unlimited comma/newline-separated keys (UI first, then .env) across
Google Gemini, Groq, and OpenRouter (free and paid tiers) with native JSON mode,
model fallback, cooldown tracking, execution diagnostics, and Vision OCR.
"""
from __future__ import annotations

import base64
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
    OPENROUTER_VISION_MODELS = (
        "google/gemma-3-27b-it:free",
        "openai/gpt-4o-mini",
    )

    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._cooldowns: Dict[str, float] = {}
        self.last_call_meta: Dict[str, Any] = {}
        self._last_finish_reason: Optional[str] = None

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

    def collect_key_pool(self, ui_keys: Optional[ProviderKeys] = None) -> Dict[str, List[str]]:
        ui = ui_keys or ProviderKeys()
        return {
            "gemini": _merge_keys(ui.gemini_keys, _parse_keys_env("GEMINI_API_KEYS", "GEMINI_API_KEY")),
            "groq": _merge_keys(ui.groq_keys, _parse_keys_env("GROQ_API_KEYS", "GROQ_API_KEY")),
            "openrouter": _merge_keys(ui.openrouter_keys, _parse_keys_env("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY")),
        }

    async def _call_gemini(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        api_key: str,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> Tuple[str, str]:
        last_exc: Optional[Exception] = None
        for model in self.GEMINI_MODELS:
            url = self.GEMINI_URL_TEMPLATE.format(model=model)
            effective_max = max(max_tokens, 16384) if json_mode else max_tokens
            gen_cfg: Dict[str, Any] = {"temperature": 0.1, "maxOutputTokens": effective_max}
            if json_mode:
                gen_cfg["responseMimeType"] = "application/json"
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

            resp = await client.post(
                f"{url}?key={api_key}",
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": gen_cfg,
                },
            )
            if resp.status_code == 400 and "thinkingConfig" in gen_cfg:
                gen_cfg.pop("thinkingConfig", None)
                resp = await client.post(
                    f"{url}?key={api_key}",
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": gen_cfg,
                    },
                )
            if resp.status_code == 400 and "responseMimeType" in gen_cfg:
                gen_cfg.pop("responseMimeType", None)
                resp = await client.post(
                    f"{url}?key={api_key}",
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": gen_cfg,
                    },
                )

            if resp.status_code in (404, 503):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
                continue
            resp.raise_for_status()
            data = resp.json()
            cand = data["candidates"][0]
            parts = cand.get("content", {}).get("parts", [])
            non_thought = [
                part.get("text", "")
                for part in parts
                if isinstance(part, dict) and not part.get("thought") and part.get("text")
            ]
            text = "".join(non_thought) if non_thought else (parts[0].get("text", "") if parts else "")
            self._last_finish_reason = cand.get("finishReason")
            return text, model
        assert last_exc is not None
        raise last_exc

    async def _call_gemini_vision(
        self, client: httpx.AsyncClient, image_bytes: bytes, mime_type: str, api_key: str
    ) -> str:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        ocr_prompt = (
            "Extract all readable text verbatim from this scanned document page. "
            "Preserve headings, paragraphs, dates, numbers, and tables cleanly. "
            "Return only the extracted text without commentary."
        )
        last_exc: Optional[Exception] = None
        for model in self.GEMINI_MODELS:
            url = self.GEMINI_URL_TEMPLATE.format(model=model)
            resp = await client.post(
                f"{url}?key={api_key}",
                json={
                    "contents": [
                        {
                            "parts": [
                                {"text": ocr_prompt},
                                {"inline_data": {"mime_type": mime_type, "data": b64}},
                            ]
                        }
                    ],
                    "generationConfig": {"temperature": 0.0, "maxOutputTokens": 4096},
                },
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
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> Tuple[str, str]:
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if extra_headers:
            headers.update(extra_headers)

        last_exc: Optional[Exception] = None
        for model in models:
            payload: Dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": max_tokens,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}

            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 400 and json_mode:
                payload.pop("response_format", None)
                resp = await client.post(url, headers=headers, json=payload)

            if resp.status_code in (404, 503):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
                continue
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"], model
        assert last_exc is not None
        raise last_exc

    async def _call_openrouter_vision(
        self, client: httpx.AsyncClient, image_bytes: bytes, mime_type: str, api_key: str
    ) -> str:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-Title": "MindVault",
        }
        last_exc: Optional[Exception] = None
        for model in self.OPENROUTER_VISION_MODELS:
            payload = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Extract all readable text verbatim from this scanned document page. Return only the extracted text.",
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                            },
                        ],
                    }
                ],
                "temperature": 0.0,
                "max_tokens": 4096,
            }
            resp = await client.post(self.OPENROUTER_URL, headers=headers, json=payload)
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

    async def generate(
        self,
        prompt: str,
        ui_keys: Optional[ProviderKeys] = None,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> Tuple[str, str]:
        pool = self.collect_key_pool(ui_keys)
        total_keys = sum(len(v) for v in pool.values())
        if total_keys == 0:
            self.last_call_meta = {"request_status": "no_keys", "provider": None, "model": None}
            raise NoAIKeysError("No API keys configured in UI settings or .env.")

        errors: List[str] = []
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for provider, keys in pool.items():
                ordered = sorted(
                    enumerate(keys, start=1),
                    key=lambda pair: (0 if not self._is_cooling_down(provider, pair[1]) else 1),
                )
                for idx, key in ordered:
                    if self._is_cooling_down(provider, key) and len(keys) > 1:
                        errors.append(f"{provider}#{idx}: cooldown")
                        continue
                    try:
                        if provider == "gemini":
                            text, used_model = await self._call_gemini(
                                client, prompt, key, max_tokens=max_tokens, json_mode=json_mode
                            )
                        elif provider == "groq":
                            text, used_model = await self._call_openai_compat_models(
                                client,
                                self.GROQ_URL,
                                self.GROQ_MODELS,
                                prompt,
                                key,
                                max_tokens=max_tokens,
                                json_mode=json_mode,
                            )
                        else:
                            text, used_model = await self._call_openai_compat_models(
                                client,
                                self.OPENROUTER_URL,
                                self.OPENROUTER_MODELS,
                                prompt,
                                key,
                                extra_headers={"X-Title": "MindVault"},
                                max_tokens=max_tokens,
                                json_mode=json_mode,
                            )
                        self._cooldowns.pop(f"{provider}:{key}", None)
                        self.last_call_meta = {
                            "request_status": "http_200",
                            "provider": provider,
                            "model": used_model,
                            "finish_reason": self._last_finish_reason,
                        }
                        return text, f"{provider} (key #{idx})"
                    except httpx.HTTPStatusError as exc:
                        self._mark_cooldown(provider, key, exc.response.status_code)
                        errors.append(f"{provider}#{idx}: HTTP {exc.response.status_code}")
                    except Exception as exc:
                        errors.append(f"{provider}#{idx}: {type(exc).__name__}")

        summary_errors = "; ".join(errors[:8])
        if len(errors) > 8:
            summary_errors += f"; ... (+{len(errors) - 8} more)"
        self.last_call_meta = {"request_status": "failed", "failure_reason": summary_errors}
        raise AllProvidersFailedError(
            "All configured API keys failed or were rate-limited: " + summary_errors
        )

    async def extract_text_from_image_bytes(
        self,
        image_bytes: bytes,
        mime_type: str = "image/png",
        ui_keys: Optional[ProviderKeys] = None,
    ) -> str:
        pool = self.collect_key_pool(ui_keys)
        vision_pool = {
            "gemini": pool.get("gemini", []),
            "openrouter": pool.get("openrouter", []),
        }
        if not vision_pool["gemini"] and not vision_pool["openrouter"]:
            raise NoAIKeysError(
                "No Gemini or OpenRouter API keys available for Vision OCR on scanned PDF pages."
            )

        errors: List[str] = []
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for provider, keys in vision_pool.items():
                for idx, key in enumerate(keys, start=1):
                    try:
                        if provider == "gemini":
                            text = await self._call_gemini_vision(client, image_bytes, mime_type, key)
                        else:
                            text = await self._call_openrouter_vision(client, image_bytes, mime_type, key)
                        return text.strip()
                    except httpx.HTTPStatusError as exc:
                        errors.append(f"{provider}#{idx}: HTTP {exc.response.status_code}")
                    except Exception as exc:
                        errors.append(f"{provider}#{idx}: {type(exc).__name__}")

        raise AllProvidersFailedError("Vision OCR failed: " + "; ".join(errors[:6]))
