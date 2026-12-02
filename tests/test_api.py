"""FastAPI TestClient integration tests for MindVault endpoints and fallbacks."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pymupdf
import pytest
from fastapi.testclient import TestClient

import src.backend.fact_checker as fact_checker_mod
import src.backend.main as main_mod
from src.backend.models import AuthoritativeSource, DocumentDomain


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    db_file = tmp_path / "test_mindvault.db"
    monkeypatch.setattr(main_mod, "DB_PATH", str(db_file))
    monkeypatch.setattr(main_mod, "_db", None)
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    with TestClient(main_mod.app) as c:
        yield c


def test_health_endpoint(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["version"] == "1.0.0"
    assert data["app"] == "MindVault"


def test_text_ingest_reader_search_and_delete(client: TestClient) -> None:
    create_res = client.post(
        "/documents/text",
        json={
            "title": "Physics Notes",
            "content": "Water boils at 100 degrees Celsius at standard sea level pressure.\n\nLight travels in a vacuum at roughly 299,792 kilometers per second.",
        },
    )
    assert create_res.status_code == 201
    doc_id = create_res.json()["id"]
    assert create_res.json()["chunk_count"] >= 1

    dup_res = client.post(
        "/documents/text",
        json={
            "title": "Duplicate Notes",
            "content": "Water boils at 100 degrees Celsius at standard sea level pressure.\n\nLight travels in a vacuum at roughly 299,792 kilometers per second.",
        },
    )
    assert dup_res.status_code == 409

    list_res = client.get("/documents")
    assert list_res.status_code == 200
    assert len(list_res.json()["documents"]) == 1

    detail_res = client.get(f"/documents/{doc_id}")
    assert detail_res.status_code == 200
    assert "Water boils" in detail_res.json()["raw_text"]
    assert len(detail_res.json()["chunks"]) >= 1

    search_res = client.get("/documents/search", params={"q": "Celsius"})
    assert search_res.status_code == 200
    hits = search_res.json()["results"]
    assert len(hits) == 1
    assert hits[0]["document_id"] == doc_id

    del_res = client.delete(f"/documents/{doc_id}")
    assert del_res.status_code == 200
    assert client.get(f"/documents/{doc_id}").status_code == 404


def test_upload_pdf_txt_md_and_error_cases(client: TestClient, tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    pdf = pymupdf.open()
    p1 = pdf.new_page()
    p1.insert_text((72, 72), "Page one states the project launched in 2021 with 50 users.")
    p2 = pdf.new_page()
    p2.insert_text((72, 72), "Page two states the project launched in 2019 with 500 users.")
    pdf.save(str(pdf_path))
    pdf.close()

    with open(pdf_path, "rb") as f:
        pdf_res = client.post(
            "/documents/upload",
            files={"file": ("sample.pdf", f, "application/pdf")},
        )
    assert pdf_res.status_code == 201
    assert pdf_res.json()["source_type"] == "pdf"
    assert pdf_res.json()["chunk_count"] == 2

    md_res = client.post(
        "/documents/upload",
        files={"file": ("readme.md", b"# Heading\n\nMarkdown paragraph content.", "text/markdown")},
    )
    assert md_res.status_code == 201
    assert md_res.json()["source_type"] == "md"

    bad_ext = client.post(
        "/documents/upload",
        files={"file": ("script.exe", b"binary", "application/octet-stream")},
    )
    assert bad_ext.status_code == 415

    empty_res = client.post(
        "/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert empty_res.status_code == 400


def test_fact_check_fallback_no_keys_and_ai_separated_report(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = client.post(
        "/documents/text",
        json={
            "title": "Budget Draft",
            "content": (
                "Project Alpha launched in 2021 with a budget of $10,000. "
                "Project Alpha launched in 2021 with a budget of $50,000. "
                "The Moon is made of green cheese."
            ),
        },
    ).json()
    doc_id = doc["id"]

    async def mock_gather(title: str, text: str, max_sources: int = 6):
        return DocumentDomain.ENGINEERING_SCIENCE, [
            AuthoritativeSource(
                title="Lunar Geology",
                url="https://arxiv.org/abs/0001.0001",
                extract="The Moon consists of silicate rock and an iron-rich core.",
                source_name="arXiv",
                authority_tier="TIER_1_INSTITUTIONAL",
            )
        ]

    monkeypatch.setattr(fact_checker_mod, "gather_authoritative_sources", mock_gather)

    # Without API keys -> graceful 200 fallback report (no error crash)
    fb_res = client.post(f"/documents/{doc_id}/fact-check", json={})
    assert fb_res.status_code == 200
    fb = fb_res.json()
    assert fb["mode"] == "fallback_no_ai"
    assert fb["domain_detected"] == "ENGINEERING_SCIENCE"
    assert len(fb["internal_conflicts"]) >= 1
    assert fb["internal_conflicts"][0]["status"] == "INTERNAL_CONFLICT"
    assert len(fb["factual_checks"]) == 1
    assert fb["sources"][0]["authority_tier"] == "TIER_1_INSTITUTIONAL"

    # With AI key -> separated internal_conflicts vs factual_checks
    async def mock_generate(prompt: str, ui_keys=None):
        payload = {
            "summary": "Found 1 internal conflict and 1 factual inaccuracy.",
            "internal_conflicts": [
                {
                    "claim": "Project Alpha budget in 2021 was both $10,000 and $50,000",
                    "quote": "budget of $10,000... budget of $50,000",
                    "status": "INTERNAL_CONFLICT",
                    "explanation": "Two different budgets are stated for 2021.",
                }
            ],
            "factual_checks": [
                {
                    "claim": "The Moon is made of green cheese",
                    "quote": "The Moon is made of green cheese.",
                    "status": "FACTUALLY_INCONSISTENT",
                    "explanation": "arXiv confirms the Moon consists of silicate rock.",
                    "source_url": "https://arxiv.org/abs/0001.0001",
                    "source_name": "arXiv",
                }
            ],
        }
        return json.dumps(payload), "gemini (key #1)"

    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    ai_res = client.post(
        f"/documents/{doc_id}/fact-check",
        json={"api_keys": {"gemini_keys": ["fake-key"], "groq_keys": [], "openrouter_keys": []}},
    )
    assert ai_res.status_code == 200
    report = ai_res.json()
    assert report["mode"] == "ai"
    assert report["provider_used"] == "gemini (key #1)"
    assert len(report["internal_conflicts"]) == 1
    assert len(report["factual_checks"]) == 1
    assert report["factual_checks"][0]["authority_tier"] == "TIER_1_INSTITUTIONAL"

    saved_res = client.get(f"/documents/{doc_id}/fact-check")
    assert saved_res.status_code == 200
    assert saved_res.json()["report"]["id"] == report["id"]

    export_res = client.post(f"/documents/{doc_id}/fact-check/export")
    assert export_res.status_code == 200
    exp = export_res.json()
    assert "## 1. Internal & Cross-Document Conflicts" in exp["markdown"]
    assert "## 2. External Factual Checks" in exp["markdown"]
    assert "[TIER_1_INSTITUTIONAL]" in exp["markdown"]
    Path(exp["saved_path"]).unlink(missing_ok=True)


def test_grounded_chat_citations_refusal_and_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_chat = client.post("/chat/ask", json={"question": "What is the launch date?"})
    assert empty_chat.status_code == 200
    assert "No documents have been uploaded yet" in empty_chat.json()["answer"]

    doc = client.post(
        "/documents/text",
        json={
            "title": "Mission Log",
            "content": "Alpha Rover landed on Mars in July 2024 carrying three spectrometers.",
        },
    ).json()

    # Zero-key fallback returns matching excerpt cleanly (200 OK, no error)
    fb_chat = client.post(
        "/chat/ask",
        json={"question": "When did Alpha Rover land?", "document_id": doc["id"]},
    )
    assert fb_chat.status_code == 200
    fb_body = fb_chat.json()
    assert fb_body["mode"] == "fallback_no_ai"
    assert "Alpha Rover" in fb_body["answer"]

    # Zero-key fallback on unrelated question cleanly reports no match (empty citations)
    fb_miss = client.post(
        "/chat/ask",
        json={"question": "Who won the 1998 World Cup?", "document_id": doc["id"]},
    )
    assert fb_miss.status_code == 200
    assert "No matching answer" in fb_miss.json()["answer"]
    assert fb_miss.json()["citations"] == []
    assert len(fb_body["citations"]) >= 1

    async def mock_generate(prompt: str, ui_keys=None):
        assert "Alpha Rover landed on Mars" in prompt
        return "Alpha Rover landed in July 2024 [Mission Log | Chunk #0].", "groq (key #1)"

    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    chat_res = client.post(
        "/chat/ask",
        json={
            "question": "When did Alpha Rover land?",
            "document_id": doc["id"],
            "api_keys": {"groq_keys": ["fake-groq"], "gemini_keys": [], "openrouter_keys": []},
        },
    )
    assert chat_res.status_code == 200
    body = chat_res.json()
    assert body["mode"] == "ai"
    assert "July 2024" in body["answer"]
    assert body["provider_used"] == "groq (key #1)"
    assert len(body["citations"]) == 1

    async def mock_refusal(prompt: str, ui_keys=None):
        return (
            "The uploaded documents do not contain enough information to answer this question.",
            "groq (key #1)",
        )

    monkeypatch.setattr(main_mod._router, "generate", mock_refusal)
    refusal_res = client.post(
        "/chat/ask",
        json={
            "question": "Who won the 1998 World Cup?",
            "api_keys": {"groq_keys": ["fake-groq"], "gemini_keys": [], "openrouter_keys": []},
        },
    )
    assert refusal_res.status_code == 200
    assert refusal_res.json()["citations"] == []


def test_ai_test_keys_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = client.post("/ai/test-keys", json={"gemini_keys": [], "groq_keys": [], "openrouter_keys": []})
    assert missing.status_code == 400

    async def mock_ok(prompt: str, ui_keys=None):
        return "OK", "openrouter (key #1)"

    monkeypatch.setattr(main_mod._router, "generate", mock_ok)
    ok_res = client.post(
        "/ai/test-keys",
        json={"gemini_keys": [], "groq_keys": [], "openrouter_keys": ["or-test"]},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["status"] == "ok"
    assert ok_res.json()["provider"] == "openrouter (key #1)"


def test_large_pasted_document_multi_window_fact_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # > 25,000 chars triggers 2 fact-check windows without truncation
    big_text = ("This engineering benchmark measures latency at 12 ms per request. " * 450).strip()
    assert len(big_text) > 25000

    res = client.post(
        "/documents/text",
        json={"title": "Large Pasted Paper", "content": big_text},
    )
    assert res.status_code == 201
    doc_id = res.json()["id"]

    async def mock_gather(title: str, text: str, max_sources: int = 6):
        return DocumentDomain.ENGINEERING_SCIENCE, []

    calls = 0

    async def mock_generate(prompt: str, ui_keys=None):
        nonlocal calls
        calls += 1
        return json.dumps({
            "summary": f"Window {calls} checked.",
            "internal_conflicts": [],
            "factual_checks": [
                {
                    "claim": f"Benchmark window {calls} claim",
                    "quote": "latency at 12 ms",
                    "status": "SUPPORTED",
                    "explanation": "Consistent across section.",
                }
            ],
        }), "gemini (key #1)"

    monkeypatch.setattr(fact_checker_mod, "gather_authoritative_sources", mock_gather)
    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    fc = client.post(
        f"/documents/{doc_id}/fact-check",
        json={"api_keys": {"gemini_keys": ["k1"], "groq_keys": [], "openrouter_keys": []}},
    )
    assert fc.status_code == 200
    assert calls == 2
    assert len(fc.json()["factual_checks"]) == 2
