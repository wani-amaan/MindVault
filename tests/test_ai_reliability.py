"""Unit & integration tests for JSON parsing, repair, schema validation, retries, and diagnostics."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from src.backend.ai_router import MultiProviderAIRouter
from src.backend.database import DatabaseEngine
from src.backend.fact_checker import DocumentFactChecker, _parse_json_payload
from src.backend.models import DocumentRecord, ProviderKeys


def test_parse_json_handles_fences_prose_trailing_commas_and_truncation() -> None:
    messy = (
        "Here is the JSON output:\n"
        "```json\n"
        '{"claims": [{"exact_text": "Claim one.", "subject": "A",},]}\n'
        "```\nThank you!"
    )
    parsed = _parse_json_payload(messy)
    assert len(parsed["claims"]) == 1
    assert parsed["claims"][0]["exact_text"] == "Claim one."

    missing_comma = (
        '{\n'
        '  "claims": [\n'
        '    {"exact_text": "Line 1\nLine 2", "subject": "X"}\n'
        '    {"exact_text": "Line 3", "subject": "Y"}\n'
        '  ]\n'
        '}'
    )
    parsed2 = _parse_json_payload(missing_comma)
    assert len(parsed2["claims"]) == 2

    truncated = (
        '{"claims": ['
        '{"exact_text": "Complete claim 1", "subject": "S1"}, '
        '{"exact_text": "Complete claim 2", "subject": "S2"}, '
        '{"exact_text": "Cut off mid-way'
    )
    parsed3 = _parse_json_payload(truncated)
    assert len(parsed3["claims"]) == 2
    assert parsed3["claims"][1]["subject"] == "S2"


@pytest.mark.asyncio
async def test_gemini_json_mode_sets_response_mime_type(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_payloads: list[dict] = []

    class MockClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, headers=None, json=None):
            captured_payloads.append(json or {})
            req = httpx.Request("POST", url)
            return httpx.Response(
                200,
                request=req,
                json={"candidates": [{"content": {"parts": [{"text": "{\"claims\": []}"}]}}]},
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockClient)
    router = MultiProviderAIRouter()
    _, prov = await router.generate(
        "Extract", ui_keys=ProviderKeys(gemini_keys=["g1"]), json_mode=True
    )
    assert prov == "gemini (key #1)"
    assert captured_payloads[0]["generationConfig"]["responseMimeType"] == "application/json"
    assert router.last_call_meta["model"] == "gemini-3-flash-preview"


@pytest.mark.asyncio
async def test_retry_recovers_from_malformed_json_and_records_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = DatabaseEngine(str(tmp_path / "retry.db"))
    await db.initialize()
    await db.insert_document_with_chunks(
        DocumentRecord(
            id="doc-retry",
            title="Retry Doc",
            source_type="text",
            file_hash_sha256="retry-hash",
            raw_text="Water boils at 100 C.",
        ),
        [],
    )
    checker = DocumentFactChecker(db)

    call_count = 0

    async def mock_generate(prompt: str, ui_keys=None, max_tokens: int = 4096, json_mode: bool = False):
        nonlocal call_count
        call_count += 1
        if "Extract EVERY distinct verifiable" in prompt:
            if call_count == 1:
                return '{"claims": [broken json without quotes,,,', "gemini (key #1)"
            return json.dumps({
                "claims": [
                    {
                        "exact_text": "Water boils at 100 C.",
                        "subject": "water boiling point",
                        "relationship": "boils at",
                        "is_externally_verifiable": False,
                    }
                ]
            }), "gemini (key #1)"
        if "Audit ALL extracted claims below" in prompt:
            return json.dumps({"conflicts": []}), "gemini (key #1)"
        return json.dumps({
            "summary": "Verified cleanly after retry.",
            "results": [
                {
                    "claim_id": "C1",
                    "status": "SUPPORTED",
                    "confidence": "HIGH",
                    "explanation": "Standard boiling point of water at 1 atm.",
                }
            ],
        }), "gemini (key #1)"

    monkeypatch.setattr(checker.router, "generate", mock_generate)
    report = await checker.run_fact_check(
        {"id": "doc-retry", "title": "Retry Doc", "raw_text": "Water boils at 100 C.", "chunks": []},
        ui_keys=ProviderKeys(gemini_keys=["g1"]),
    )

    assert report.mode == "ai"
    assert report.execution_diagnostics is not None
    assert report.execution_diagnostics.fallback_activated is False
    assert report.execution_diagnostics.retries >= 1
    assert report.execution_diagnostics.subsystems["claim_extraction"] == "completed"
    assert report.execution_diagnostics.subsystems["external_verification"] == "completed"


@pytest.mark.asyncio
async def test_gemini_skips_thought_parts_and_sets_thinking_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    sent_payloads: list[dict] = []

    class MockClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, headers=None, json=None):
            sent_payloads.append(json or {})
            req = httpx.Request("POST", url)
            return httpx.Response(
                200,
                request=req,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {
                                "parts": [
                                    {"thought": True, "text": "Internal reasoning trace..."},
                                    {"text": '{"claims": [{"exact_text": "Revenue was \u20b91,150 crore."}]}'},
                                ]
                            },
                        }
                    ]
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockClient)
    router = MultiProviderAIRouter()
    out, _ = await router.generate("Extract", ui_keys=ProviderKeys(gemini_keys=["g1"]), json_mode=True)
    assert "Internal reasoning" not in out
    assert "1,150 crore" in out
    cfg = sent_payloads[0]["generationConfig"]
    assert cfg["maxOutputTokens"] >= 16384
    assert cfg["thinkingConfig"] == {"thinkingBudget": 0}
    assert router.last_call_meta["finish_reason"] == "STOP"


def test_parse_json_handles_escaped_quotes_and_unicode() -> None:
    # Properly escaped quotes + Unicode currency
    raw_escaped = r'{"claims": [{"exact_text": "CEO said \"profitable\" for \u20b9850 crore.", "subject": "profitability"}]}'
    parsed = _parse_json_payload(raw_escaped)
    assert len(parsed["claims"]) == 1
    assert "profitable" in parsed["claims"][0]["exact_text"]

    # Unescaped interior quotes (common LLM syntax error causing Expecting ',' delimiter)
    raw_unescaped = '{"claims": [{"exact_text": "CEO said "profitable" for \u20b9850 crore.", "subject": "profitability"}]}'
    parsed_repaired = _parse_json_payload(raw_unescaped)
    assert len(parsed_repaired["claims"]) == 1
    assert "profitable" in parsed_repaired["claims"][0]["exact_text"]
