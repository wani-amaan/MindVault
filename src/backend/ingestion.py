"""
ingestion.py - Document & Text Chunking Engine
Supports pasted text, .txt, .md, and .pdf (via PyMuPDF).
"""
from __future__ import annotations

import hashlib
import os
from typing import List, Tuple

import pymupdf

from src.backend.models import ChunkRecord, DocumentRecord, generate_uuid

MAX_CHUNK_CHARS = 900


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_sha256_file(file_path: str) -> str:
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def split_into_chunks(
    doc_id: str, pages: List[Tuple[int, str]], max_chars: int = MAX_CHUNK_CHARS
) -> List[ChunkRecord]:
    """Splits page texts cleanly by paragraphs, wrapping oversized paragraphs."""
    chunks: List[ChunkRecord] = []
    chunk_idx = 0

    for page_num, text in pages:
        paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
        buffer = ""

        for para in paragraphs:
            if len(para) > max_chars:
                if buffer:
                    chunks.append(
                        ChunkRecord(
                            document_id=doc_id,
                            chunk_index=chunk_idx,
                            page_number=page_num,
                            content=buffer.strip(),
                        )
                    )
                    chunk_idx += 1
                    buffer = ""
                # Split long paragraph cleanly at word boundaries
                words = para.split()
                cur = ""
                for w in words:
                    if cur and len(cur) + len(w) + 1 > max_chars:
                        chunks.append(
                            ChunkRecord(
                                document_id=doc_id,
                                chunk_index=chunk_idx,
                                page_number=page_num,
                                content=cur.strip(),
                            )
                        )
                        chunk_idx += 1
                        cur = w
                    else:
                        cur = f"{cur} {w}".strip()
                if cur:
                    chunks.append(
                        ChunkRecord(
                            document_id=doc_id,
                            chunk_index=chunk_idx,
                            page_number=page_num,
                            content=cur.strip(),
                        )
                    )
                    chunk_idx += 1
            elif buffer and len(buffer) + len(para) + 2 > max_chars:
                chunks.append(
                    ChunkRecord(
                        document_id=doc_id,
                        chunk_index=chunk_idx,
                        page_number=page_num,
                        content=buffer.strip(),
                    )
                )
                chunk_idx += 1
                buffer = para
            else:
                buffer = f"{buffer}\n\n{para}".strip() if buffer else para

        if buffer:
            chunks.append(
                ChunkRecord(
                    document_id=doc_id,
                    chunk_index=chunk_idx,
                    page_number=page_num,
                    content=buffer.strip(),
                )
            )
            chunk_idx += 1

    return chunks


def ingest_plain_text(title: str, content: str) -> Tuple[DocumentRecord, List[ChunkRecord]]:
    doc_id = generate_uuid()
    clean_text = content.strip()
    sha = compute_sha256_bytes(clean_text.encode("utf-8"))
    chunks = split_into_chunks(doc_id, [(1, clean_text)])
    doc = DocumentRecord(
        id=doc_id,
        title=title.strip(),
        source_type="text",
        file_hash_sha256=sha,
        raw_text=clean_text,
        chunk_count=len(chunks),
    )
    return doc, chunks


def ingest_file(file_path: str, original_filename: str | None = None) -> Tuple[DocumentRecord, List[ChunkRecord]]:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    filename = original_filename or os.path.basename(file_path)
    ext = os.path.splitext(filename)[1].lower()
    if ext not in (".pdf", ".txt", ".md"):
        raise ValueError(f"Unsupported file format '{ext}'. Supported formats: .pdf, .txt, .md")

    sha = compute_sha256_file(file_path)
    doc_id = generate_uuid()
    pages: List[Tuple[int, str]] = []

    if ext == ".pdf":
        pdf = pymupdf.open(file_path)
        try:
            for idx in range(len(pdf)):
                page_text = pdf[idx].get_text("text").strip()
                if page_text:
                    pages.append((idx + 1, page_text))
        finally:
            pdf.close()
        source_type = "pdf"
    else:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read().strip()
        if text:
            pages.append((1, text))
        source_type = ext.lstrip(".")

    full_text = "\n\n".join(text for _, text in pages).strip()
    if not full_text:
        raise ValueError(f"No readable text found in '{filename}'.")

    chunks = split_into_chunks(doc_id, pages)
    doc = DocumentRecord(
        id=doc_id,
        title=filename,
        source_type=source_type,
        file_hash_sha256=sha,
        raw_text=full_text,
        chunk_count=len(chunks),
    )
    return doc, chunks
