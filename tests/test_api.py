"""FastAPI TestClient integration tests for all MindVault v1.0.0 endpoints."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pymupdf
import pytest
from fastapi.testclient import TestClient

import src.backend.fact_checker as fact_checker_mod
import src.backend.main as main_mod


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

    # Duplicate content should return 409
    dup_res = client.post(
        "/documents/text",
        json={
            "title": "Duplicate Notes",
            "content": "Water boils at 100 degrees Celsius at standard sea level pressure.\n\nLight travels in a vacuum at roughly 299,792 kilometers per second.",
        },
    )
    assert dup_res.status_code == 409

    # List & Get
    list_res = client.get("/documents")
    assert list_res.status_code == 200
    assert len(list_res.json()["documents"]) == 1

    detail_res = client.get(f"/documents/{doc_id}")
    assert detail_res.status_code == 200
    assert "Water boils" in detail_res.json()["raw_text"]
    assert len(detail_res.json()["chunks"]) >= 1

    # FTS5 Search
    search_res = client.get("/documents/search", params={"q": "Celsius"})
    assert search_res.status_code == 200
    hits = search_res.json()["results"]
    assert len(hits) == 1
    assert hits[0]["document_id"] == doc_id

    # Delete
    del_res = client.delete(f"/documents/{doc_id}")
    assert del_res.status_code == 200
    assert client.get(f"/documents/{doc_id}").status_code == 404


def test_upload_pdf_txt_md_and_error_cases(client: TestClient, tmp_path: Path) -> None:
    # Create a real 2-page PDF in memory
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

    # Upload Markdown
    md_res = client.post(
        "/documents/upload",
        files={"file": ("readme.md", b"# Heading\n\nMarkdown paragraph content.", "text/markdown")},
    )
    assert md_res.status_code == 201
    assert md_res.json()["source_type"] == "md"

    # Unsupported file type
    bad_ext = client.post(
        "/documents/upload",
        files={"file": ("script.exe", b"binary", "application/octet-stream")},
    )
    assert bad_ext.status_code == 415

    # Empty file
    empty_res = client.post(
        "/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert empty_res.status_code == 400


def test_fact_check_requires_keys_and_persists_report(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = client.post(
        "/documents/text",
        json={
            "title": "Budget Draft",
            "content": "The team spent $10,000 in Q1. Later, the report claims total Q1 spending was $25,000. The Moon is made of green cheese.",
        },
    ).json()
    doc_id = doc["id"]

    # Without API keys -> honest 400 error
    no_key_res = client.post(f"/documents/{doc_id}/fact-check", json={})
    assert no_key_res.status_code == 400
    assert "No AI API keys" in no_key_res.json()["detail"]

    # Mock Wikipedia + AI Router
    async def mock_wiki(entities):
        return [
            {
                "title": "Moon",
                "url": "https://en.wikipedia.org/wiki/Moon",
                "extract": "The Moon is Earth's only natural satellite composed of rock and metal.",
            }
        ]

    async def mock_generate(prompt: str, ui_keys=None):
        payload = {
            "summary": "Found 1 internal spending conflict and 1 factual error.",
            "items": [
                {
                    "claim": "Q1 spending was both $10,000 and $25,000",
                    "quote": "spent $10,000 in Q1... total Q1 spending was $25,000",
                    "status": "INTERNAL_CONFLICT",
                    "explanation": "Two different Q1 spending figures appear in the same document.",
                    "source_url": None,
                },
                {
                    "claim": "The Moon is made of green cheese",
                    "quote": "The Moon is made of green cheese.",
                    "status": "FACTUALLY_INCONSISTENT",
                    "explanation": "Wikipedia confirms the Moon is composed of rock and metal.",
                    "source_url": "https://en.wikipedia.org/wiki/Moon",
                },
            ],
        }
        return json.dumps(payload), "gemini (key #1)"

    monkeypatch.setattr(fact_checker_mod, "fetch_wikipedia_context", mock_wiki)
    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    fc_res = client.post(
        f"/documents/{doc_id}/fact-check",
        json={"api_keys": {"gemini_keys": ["fake-key"], "groq_keys": [], "openrouter_keys": []}},
    )
    assert fc_res.status_code == 200
    report = fc_res.json()
    assert report["provider_used"] == "gemini (key #1)"
    assert len(report["items"]) == 2
    assert report["items"][0]["status"] == "INTERNAL_CONFLICT"

    # Verify saved report persists in SQLite
    saved_res = client.get(f"/documents/{doc_id}/fact-check")
    assert saved_res.status_code == 200
    assert saved_res.json()["report"]["id"] == report["id"]

    # Export fact-check report as Markdown
    export_res = client.post(f"/documents/{doc_id}/fact-check/export")
    assert export_res.status_code == 200
    exp = export_res.json()
    assert exp["filename"].endswith("-fact-check.md")
    assert "Budget Draft" in exp["markdown"]
    assert Path(exp["saved_path"]).exists()
    Path(exp["saved_path"]).unlink(missing_ok=True)



def test_grounded_chat_citations_and_no_docs_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No documents uploaded yet -> clear message without needing an AI call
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
    assert "July 2024" in body["answer"]
    assert body["provider_used"] == "groq (key #1)"
    assert len(body["citations"]) == 1
    assert body["citations"][0]["document_title"] == "Mission Log"
    assert body["citations"][0]["chunk_index"] == 0

    # Refusal when info isn't in documents must return empty citations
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
    # Missing keys -> 400
    missing = client.post("/ai/test-keys", json={"gemini_keys": [], "groq_keys": [], "openrouter_keys": []})
    assert missing.status_code == 400
    assert "No AI API keys" in missing.json()["detail"]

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
