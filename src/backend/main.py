"""
main.py - MindVault FastAPI Backend (v1.0.0)
Core endpoints:
  - Health check (GET /)
  - Document & Text Ingestion + Reader (/documents/*)
  - Domain-Prioritized Fact-Checker & Export (/documents/{id}/fact-check*)
  - AI Key Connection Tester (/ai/test-keys)
  - Grounded Document Chat with Local Excerpt Fallback (/chat/ask)
"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional, Tuple

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

from src.backend.ai_router import (
    AllProvidersFailedError,
    MultiProviderAIRouter,
    NoAIKeysError,
)
from src.backend.database import DatabaseEngine
from src.backend.fact_checker import DocumentFactChecker
from src.backend.ingestion import ingest_file, ingest_plain_text
from src.backend.models import (
    ChatCitation,
    ChatRequest,
    ChatResponse,
    FactCheckRequest,
    ProviderKeys,
    TextIngestRequest,
)

MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB

DB_PATH = os.getenv("MINDVAULT_DB", "data/mindvault.db")
_db: Optional[DatabaseEngine] = None
_router = MultiProviderAIRouter()

app = FastAPI(
    title="MindVault API",
    description="Local-first Document Reader, Fact-Checker & Grounded Chat",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:1420",
        "http://127.0.0.1:1420",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "tauri://localhost",
        "http://tauri.localhost",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def get_db() -> DatabaseEngine:
    global _db
    if _db is None or _db.db_path != DB_PATH:
        _db = DatabaseEngine(DB_PATH)
        await _db.initialize()
    return _db


# --- Health ---

@app.get("/", tags=["Health"])
async def health() -> Dict[str, str]:
    return {"status": "ok", "version": "1.0.0", "app": "MindVault"}


# --- Documents & Reader ---

@app.post("/documents/text", tags=["Documents"], status_code=201)
async def create_text_document(payload: TextIngestRequest) -> Dict[str, Any]:
    db = await get_db()
    doc, chunks = ingest_plain_text(payload.title, payload.content)
    existing = await db.get_document_by_hash(doc.file_hash_sha256)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Duplicate content: already stored under '{existing['title']}'.",
        )
    saved = await db.insert_document_with_chunks(doc, chunks)
    return {
        "id": saved.id,
        "title": saved.title,
        "source_type": saved.source_type,
        "chunk_count": saved.chunk_count,
        "created_at": saved.created_at,
    }


@app.post("/documents/upload", tags=["Documents"], status_code=201)
async def upload_document(file: UploadFile = File(...)) -> Dict[str, Any]:
    filename = file.filename or "upload.txt"
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", ".txt", ".md"}:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{suffix}'. Upload a .pdf, .txt, or .md file.",
        )

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the 100 MB limit ({len(raw_bytes)} bytes).",
        )

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(raw_bytes)
        tmp_path = tmp.name

    try:
        try:
            doc, chunks = await asyncio.to_thread(ingest_file, tmp_path, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        db = await get_db()
        existing = await db.get_document_by_hash(doc.file_hash_sha256)
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"Duplicate file: already stored as '{existing['title']}'.",
            )

        saved = await db.insert_document_with_chunks(doc, chunks)
        return {
            "id": saved.id,
            "title": saved.title,
            "source_type": saved.source_type,
            "chunk_count": saved.chunk_count,
            "created_at": saved.created_at,
        }
    finally:
        Path(tmp_path).unlink(missing_ok=True)


@app.get("/documents", tags=["Documents"])
async def list_documents() -> Dict[str, Any]:
    db = await get_db()
    docs = await db.list_documents()
    return {"documents": docs}


@app.get("/documents/search", tags=["Documents"])
async def search_documents(
    q: Annotated[str, Query(min_length=1)],
    document_id: Optional[str] = None,
    limit: Annotated[int, Query(ge=1, le=30)] = 10,
) -> Dict[str, Any]:
    db = await get_db()
    hits = await db.search_chunks(query=q, document_id=document_id, limit=limit)
    return {"query": q, "results": hits}


@app.get("/documents/{doc_id}", tags=["Documents"])
async def get_document(doc_id: str) -> Dict[str, Any]:
    db = await get_db()
    doc = await db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    return doc


@app.delete("/documents/{doc_id}", tags=["Documents"])
async def delete_document(doc_id: str) -> Dict[str, Any]:
    db = await get_db()
    deleted = await db.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    return {"deleted": True, "id": doc_id}


# --- Fact-Checker & Export ---

@app.post("/documents/{doc_id}/fact-check", tags=["Fact-Check"])
async def fact_check_document(
    doc_id: str, payload: Optional[FactCheckRequest] = None
) -> Dict[str, Any]:
    db = await get_db()
    doc = await db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")

    checker = DocumentFactChecker(db, _router)
    ui_keys = payload.api_keys if payload else None
    report = await checker.run_fact_check(doc, ui_keys=ui_keys)
    return report.model_dump()


@app.get("/documents/{doc_id}/fact-check", tags=["Fact-Check"])
async def get_latest_fact_check(doc_id: str) -> Dict[str, Any]:
    db = await get_db()
    doc = await db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    report = await db.get_latest_fact_check(doc_id)
    if not report:
        return {"report": None}
    return {"report": report.model_dump()}


@app.post("/documents/{doc_id}/fact-check/export", tags=["Fact-Check"])
async def export_fact_check_markdown(doc_id: str) -> Dict[str, Any]:
    db = await get_db()
    doc = await db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    report = await db.get_latest_fact_check(doc_id)
    if not report:
        raise HTTPException(status_code=404, detail="No fact-check report found for this document.")

    lines = [
        f"# Fact-Check Report: {doc['title']}",
        "",
        f"- **Generated:** {report.created_at}",
        f"- **Domain:** {report.domain_detected}",
        f"- **Mode:** {report.mode}",
        f"- **Provider:** {report.provider_used}",
        "",
        "## Summary",
        report.summary,
        "",
        "## 1. Internal & Cross-Document Conflicts",
        "",
    ]

    if not report.internal_conflicts:
        lines.append("No internal or cross-document conflicts detected.")
        lines.append("")
    else:
        for idx, item in enumerate(report.internal_conflicts, start=1):
            lines.append(f"### {idx}. [{item.status.value}] {item.claim}")
            if item.quote:
                lines.append(f'> "{item.quote}"')
            lines.append(item.explanation)
            lines.append("")

    lines.extend(["## 2. External Factual Checks", ""])
    if not report.factual_checks:
        lines.append("No external factual items recorded.")
        lines.append("")
    else:
        for idx, item in enumerate(report.factual_checks, start=1):
            lines.append(f"### {idx}. [{item.status.value}] {item.claim}")
            if item.quote:
                lines.append(f'> "{item.quote}"')
            lines.append(item.explanation)
            if item.source_url:
                src_label = item.source_name or "Source"
                lines.append(f"Reference ({src_label}): {item.source_url}")
            lines.append("")

    if report.sources:
        lines.append("## Authoritative Sources Checked")
        for s in report.sources:
            lines.append(f"- [{s.authority_tier}] [{s.source_name}: {s.title}]({s.url})")
        lines.append("")

    markdown = "\n".join(lines)
    downloads_dir = Path.home() / "Downloads"
    out_dir = downloads_dir if downloads_dir.is_dir() else Path("exports")
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", doc["title"]).strip("._") or "report"
    out_path = out_dir / f"{safe_name}-fact-check.md"
    out_path.write_text(markdown, encoding="utf-8")

    return {"saved_path": str(out_path), "filename": out_path.name, "markdown": markdown}


# --- AI Key Connection Tester ---

@app.post("/ai/test-keys", tags=["AI"])
async def test_ai_keys(payload: Optional[ProviderKeys] = None) -> Dict[str, Any]:
    try:
        _router.clear_cooldowns()
        reply, provider_used = await _router.generate("Reply with OK.", ui_keys=payload)
        return {"status": "ok", "provider": provider_used, "reply": reply.strip()[:80]}
    except NoAIKeysError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except AllProvidersFailedError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# --- Grounded Document Chat ---

CHAT_SYSTEM_PROMPT = """You are MindVault's Grounded Document Assistant.

STRICT RULES:
1. Answer ONLY using the document sections provided below. Do not bring in outside facts.
2. Give clear, natural, concise, well-structured answers in plain language (use clean paragraphs or short bullet lists). Do not dump raw markdown headers or code blocks unless the user specifically asks for code.
3. Cite sources inline as [Document Title | Chunk #].
4. If the provided sections do NOT contain enough information to answer the question, respond ONLY with:
   "The uploaded documents do not contain enough information to answer this question."
5. Never invent quotes, numbers, or citations.

RETRIEVED SECTIONS:
{context}

USER QUESTION:
{question}
"""

_REFUSAL_PHRASES = (
    "do not contain enough information",
    "does not contain enough information",
    "not contain sufficient information",
    "no information in the uploaded documents",
    "not mentioned in the provided",
)


def _clean_excerpt(text: str, max_len: int = 140) -> str:
    """Strip markdown syntax and collapse whitespace into a tidy preview."""
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    cleaned = re.sub(r"^[#>\-\*\s]+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"[*_`~]+", "", cleaned)
    cleaned = re.sub(r"-{3,}", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(",.;:") + "..."


def _is_refusal_answer(answer: str) -> bool:
    lowered = answer.lower()
    return any(phrase in lowered for phrase in _REFUSAL_PHRASES)


def _build_local_chat_fallback(
    chunks: List[Dict[str, Any]], reason: str
) -> Tuple[str, List[ChatCitation]]:
    matched = [c for c in chunks if c.get("rank", 0.0) != 0.0]
    chosen = matched[:3] if matched else chunks[:2]

    lines = [
        f"Showing closest matching passages from your stored documents ({reason}).",
        "",
    ]
    citations: List[ChatCitation] = []
    for c in chosen:
        preview = _clean_excerpt(c["content"], max_len=240)
        lines.append(f"- **[{c['document_title']} | Section {c['chunk_index'] + 1}]** {preview}")
        citations.append(
            ChatCitation(
                document_id=c["document_id"],
                document_title=c["document_title"],
                chunk_index=c["chunk_index"],
                excerpt=_clean_excerpt(c["content"], max_len=140),
            )
        )
    return "\n".join(lines), citations


@app.post("/chat/ask", tags=["Chat"])
async def ask_chat(payload: ChatRequest) -> ChatResponse:
    db = await get_db()
    if payload.document_id:
        doc = await db.get_document(payload.document_id)
        if not doc:
            raise HTTPException(status_code=404, detail=f"Document '{payload.document_id}' not found.")

    chunks = await db.search_chunks(
        query=payload.question, document_id=payload.document_id, limit=payload.top_k
    )
    if not chunks:
        return ChatResponse(
            question=payload.question,
            answer="No documents have been uploaded yet. Upload or paste a document first to chat with it.",
            provider_used="none",
            mode="fallback_no_ai",
            citations=[],
        )

    context_blocks: List[str] = []
    for c in chunks:
        context_blocks.append(f"[{c['document_title']} | Chunk #{c['chunk_index']}]\n{c['content']}")

    prompt = CHAT_SYSTEM_PROMPT.format(
        context="\n\n---\n\n".join(context_blocks),
        question=payload.question,
    )

    try:
        answer_text, provider_used = await _router.generate(prompt, ui_keys=payload.api_keys)
    except (NoAIKeysError, AllProvidersFailedError) as exc:
        fallback_answer, fallback_citations = _build_local_chat_fallback(chunks, str(exc))
        return ChatResponse(
            question=payload.question,
            answer=fallback_answer,
            provider_used="local-search-fallback",
            mode="fallback_no_ai",
            citations=fallback_citations,
        )

    clean_answer = answer_text.strip()
    if _is_refusal_answer(clean_answer):
        citations: List[ChatCitation] = []
    else:
        matched_chunks = [c for c in chunks if c.get("rank", 0.0) != 0.0]
        cite_source = matched_chunks if matched_chunks else chunks[:3]
        citations = [
            ChatCitation(
                document_id=c["document_id"],
                document_title=c["document_title"],
                chunk_index=c["chunk_index"],
                excerpt=_clean_excerpt(c["content"], max_len=140),
            )
            for c in cite_source
        ]

    return ChatResponse(
        question=payload.question,
        answer=clean_answer,
        provider_used=provider_used,
        mode="ai",
        citations=citations,
    )


if __name__ == "__main__":
    uvicorn.run("src.backend.main:app", host="127.0.0.1", port=8765, reload=False)
