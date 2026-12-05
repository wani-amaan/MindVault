"""FastAPI TestClient integration tests for MindVault endpoints, OCR, and fallbacks."""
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


def test_scanned_image_pdf_vision_ocr(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Build a real PDF containing ONLY an image (zero embedded text layer)
    img_pdf_path = tmp_path / "scanned.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
    pix.clear_with(255)
    doc_img = pymupdf.open()
    page = doc_img.new_page(width=200, height=100)
    page.insert_image(pymupdf.Rect(0, 0, 200, 100), pixmap=pix)
    doc_img.save(str(img_pdf_path))
    doc_img.close()

    # Without OCR keys (and assuming no tesseract), returns clear helpful 400
    monkeypatch.setattr("src.backend.ingestion._try_local_tesseract", lambda b: "")
    with open(img_pdf_path, "rb") as f:
        no_ocr = client.post(
            "/documents/upload",
            files={"file": ("scanned.pdf", f, "application/pdf")},
        )
    assert no_ocr.status_code == 400
    assert "scanned image PDF" in no_ocr.json()["detail"]

    # With Vision OCR callback succeeding -> ingests as pdf-ocr
    async def mock_vision_ocr(img_bytes: bytes, mime_type: str = "image/png", ui_keys=None) -> str:
        assert len(img_bytes) > 0
        assert ui_keys is not None and "gem-ocr-key" in ui_keys.gemini_keys
        return "Scanned invoice total is $4,200 dated 2024."

    monkeypatch.setattr(main_mod._router, "extract_text_from_image_bytes", mock_vision_ocr)
    with open(img_pdf_path, "rb") as f:
        ocr_res = client.post(
            "/documents/upload",
            files={"file": ("scanned.pdf", f, "application/pdf")},
            data={"api_keys": json.dumps({"gemini_keys": ["gem-ocr-key"], "groq_keys": [], "openrouter_keys": []})},
        )
    assert ocr_res.status_code == 201
    assert ocr_res.json()["source_type"] == "pdf-ocr"
    detail = client.get(f"/documents/{ocr_res.json()['id']}").json()
    assert "$4,200" in detail["raw_text"]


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

    async def mock_gather(title: str, text: str, topic_queries=None, max_sources: int = 16):
        srcs = [
            AuthoritativeSource(
                title="Lunar Geology",
                url="https://arxiv.org/abs/0001.0001",
                extract="The Moon consists of silicate rock and an iron-rich core.",
                source_name="arXiv Preprint",
                discovery_platform="arXiv",
                authority_tier="TIER_1_INSTITUTIONAL",
            )
        ]
        return DocumentDomain.ENGINEERING_SCIENCE, srcs, 1

    monkeypatch.setattr(fact_checker_mod, "gather_sources_for_topics", mock_gather)

    fb_res = client.post(f"/documents/{doc_id}/fact-check", json={})
    assert fb_res.status_code == 200
    fb = fb_res.json()
    assert fb["mode"] == "fallback_no_ai"
    assert fb["domain_detected"] == "ENGINEERING_SCIENCE"
    assert fb["total_claims_extracted"] >= 1
    assert len(fb["internal_conflicts"]) >= 1
    assert fb["internal_conflicts"][0]["status"] == "INTERNAL_CONFLICT"
    assert len(fb["factual_checks"]) == 1

    async def mock_generate(prompt: str, ui_keys=None, max_tokens: int = 4096):
        if "Extract EVERY distinct verifiable" in prompt:
            return json.dumps({
                "claims": [
                    {
                        "exact_text": "Project Alpha launched in 2021 with a budget of $10,000.",
                        "subject": "Project Alpha budget",
                        "relationship": "launched with budget",
                        "time_period": "2021",
                        "value_and_unit": "$10,000",
                        "metric_and_denominator": "total project budget USD",
                        "search_query": "Project Alpha",
                    },
                    {
                        "exact_text": "Project Alpha launched in 2021 with a budget of $50,000.",
                        "subject": "Project Alpha budget",
                        "relationship": "launched with budget",
                        "time_period": "2021",
                        "value_and_unit": "$50,000",
                        "metric_and_denominator": "total project budget USD",
                        "search_query": "Project Alpha",
                    },
                    {
                        "exact_text": "The Moon is made of green cheese.",
                        "subject": "Moon composition",
                        "relationship": "is made of",
                        "search_query": "Moon geology composition",
                    },
                ]
            }), "gemini (key #1)"
        if "Analyze ALL extracted claims below" in prompt:
            return json.dumps({
                "conflicts": [
                    {
                        "claim_a_id": "C1",
                        "claim_b_id": "C2",
                        "status": "INTERNAL_CONFLICT",
                        "claim": "Project Alpha budget in 2021 was both $10,000 and $50,000",
                        "quote": "budget of $10,000 | budget of $50,000",
                        "explanation": "Both claims describe 2021 total budget for Project Alpha.",
                        "confidence": "HIGH",
                    }
                ]
            }), "gemini (key #1)"
        return json.dumps({
            "summary": "Found 1 internal conflict and 1 factual inaccuracy.",
            "results": [
                {
                    "claim_id": "C3",
                    "status": "FACTUALLY_INCONSISTENT",
                    "confidence": "HIGH",
                    "explanation": "Lunar geology shows silicate rock, not cheese.",
                    "evidence_summary": "The Moon consists of silicate rock.",
                    "source_url": "https://arxiv.org/abs/0001.0001",
                    "source_name": "arXiv Preprint",
                }
            ],
        }), "gemini (key #1)"

    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    ai_res = client.post(
        f"/documents/{doc_id}/fact-check",
        json={"api_keys": {"gemini_keys": ["fake-key"], "groq_keys": [], "openrouter_keys": []}},
    )
    assert ai_res.status_code == 200
    report = ai_res.json()
    assert report["mode"] == "ai"
    assert report["total_claims_extracted"] == 3
    assert report["confirmed_contradictions_count"] == 1
    assert report["external_errors_count"] == 1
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
    assert "Claims Extracted / Checked" in exp["markdown"]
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

    fb_chat = client.post(
        "/chat/ask",
        json={"question": "When did Alpha Rover land?", "document_id": doc["id"]},
    )
    assert fb_chat.status_code == 200
    fb_body = fb_chat.json()
    assert fb_body["mode"] == "fallback_no_ai"
    assert "Alpha Rover" in fb_body["answer"]

    fb_miss = client.post(
        "/chat/ask",
        json={"question": "Who won the 1998 World Cup?", "document_id": doc["id"]},
    )
    assert fb_miss.status_code == 200
    assert "No matching answer" in fb_miss.json()["answer"]
    assert fb_miss.json()["citations"] == []

    async def mock_generate(prompt: str, ui_keys=None, max_tokens: int = 4096):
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
    assert len(body["citations"]) == 1

    async def mock_refusal(prompt: str, ui_keys=None, max_tokens: int = 4096):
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

    async def mock_ok(prompt: str, ui_keys=None, max_tokens: int = 4096):
        return "OK", "openrouter (key #1)"

    monkeypatch.setattr(main_mod._router, "generate", mock_ok)
    ok_res = client.post(
        "/ai/test-keys",
        json={"gemini_keys": [], "groq_keys": [], "openrouter_keys": ["or-test"]},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["status"] == "ok"


def test_large_pasted_document_multi_window_fact_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    big_text = ("This engineering benchmark measures latency at 12 ms per request.\n\n" * 350).strip()
    assert len(big_text) > 20000

    res = client.post(
        "/documents/text",
        json={"title": "Large Pasted Paper", "content": big_text},
    )
    assert res.status_code == 201
    doc_id = res.json()["id"]

    async def mock_gather(title: str, text: str, topic_queries=None, max_sources: int = 16):
        return DocumentDomain.ENGINEERING_SCIENCE, [], 0

    extract_calls = 0

    async def mock_generate(prompt: str, ui_keys=None, max_tokens: int = 4096):
        nonlocal extract_calls
        if "Extract EVERY distinct verifiable" in prompt:
            extract_calls += 1
            return json.dumps({
                "claims": [
                    {
                        "exact_text": f"Benchmark section {extract_calls} measures latency at 12 ms.",
                        "subject": "request latency",
                        "relationship": "measures",
                        "value_and_unit": "12 ms",
                        "search_query": "request latency benchmark",
                    }
                ]
            }), "gemini (key #1)"
        if "Analyze ALL extracted claims below" in prompt:
            return json.dumps({"conflicts": []}), "gemini (key #1)"
        return json.dumps({
            "summary": "Checked extracted latency claims.",
            "results": [
                {
                    "claim_id": "C1",
                    "status": "UNVERIFIED",
                    "confidence": "LOW",
                    "explanation": "Internal system benchmark without external reference.",
                },
                {
                    "claim_id": "C2",
                    "status": "UNVERIFIED",
                    "confidence": "LOW",
                    "explanation": "Internal system benchmark without external reference.",
                },
            ],
        }), "gemini (key #1)"

    monkeypatch.setattr(fact_checker_mod, "gather_sources_for_topics", mock_gather)
    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    fc = client.post(
        f"/documents/{doc_id}/fact-check",
        json={"api_keys": {"gemini_keys": ["k1"], "groq_keys": [], "openrouter_keys": []}},
    )
    assert fc.status_code == 200
    body = fc.json()
    assert extract_calls >= 2
    assert body["total_claims_extracted"] >= 2


def test_full_document_over_100k_chars_verified_without_cutoff(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # > 110,000 chars across multiple sections (must NOT stop at 100,000 chars)
    part = ("Section statement verifying solar constant at 1361 W/m2.\n\n" * 400).strip()
    huge_text = (part + "\n\n" + part + "\n\n" + part + "\n\n" + part + "\n\n" + part)
    assert len(huge_text) > 110000

    res = client.post(
        "/documents/text",
        json={"title": "Massive Full Book", "content": huge_text},
    )
    assert res.status_code == 201
    doc_id = res.json()["id"]

    async def mock_gather(title: str, text: str, topic_queries=None, max_sources: int = 28):
        return DocumentDomain.ENGINEERING_SCIENCE, [], 0

    batches_seen = 0

    async def mock_generate(prompt: str, ui_keys=None, max_tokens: int = 4096):
        nonlocal batches_seen
        if "Extract EVERY distinct verifiable" in prompt:
            batches_seen += 1
            return json.dumps({
                "claims": [
                    {
                        "exact_text": f"Batch {batches_seen} solar constant is 1361 W/m2.",
                        "subject": "solar constant",
                        "relationship": "equals",
                        "value_and_unit": "1361 W/m2",
                        "search_query": "solar irradiance constant",
                    }
                ]
            }), "gemini (key #1)"
        if "Analyze ALL extracted claims below" in prompt:
            return json.dumps({"conflicts": []}), "gemini (key #1)"
        parsed_req = json.loads(prompt.split("CLAIMS TO VERIFY:\n")[1].split("\n\nAUTHORITATIVE SOURCES:")[0])
        return json.dumps({
            "summary": "Verified full document.",
            "results": [
                {
                    "claim_id": c["claim_id"],
                    "status": "SUPPORTED",
                    "confidence": "HIGH",
                    "explanation": "Matches total solar irradiance measurements.",
                }
                for c in parsed_req
            ],
        }), "gemini (key #1)"

    monkeypatch.setattr(fact_checker_mod, "gather_sources_for_topics", mock_gather)
    monkeypatch.setattr(main_mod._router, "generate", mock_generate)

    fc = client.post(
        f"/documents/{doc_id}/fact-check",
        json={"api_keys": {"gemini_keys": ["k1"], "groq_keys": [], "openrouter_keys": []}},
    )
    assert fc.status_code == 200
    body = fc.json()
    assert batches_seen >= 11
    assert body["total_claims_extracted"] == batches_seen
    assert body["total_claims_checked"] == batches_seen
