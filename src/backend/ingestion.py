"""
ingestion.py - Structure-Preserving Document Ingestion & Scanned PDF OCR
Preserves headings, paragraph boundaries, sentence integrity, overlapping context,
and supports local/Vision OCR when a PDF has scanned image pages without embedded text.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Awaitable, Callable, List, Optional, Tuple

import pymupdf

from src.backend.models import ChunkRecord, DocumentRecord, generate_uuid

MAX_CHUNK_CHARS = 1200
MAX_OCR_PAGES = 15

OcrCallback = Callable[[bytes, str], Awaitable[str]]


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_sha256_file(file_path: str) -> str:
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _is_heading(line: str) -> Optional[str]:
    s = line.strip()
    if not s or len(s) > 120:
        return None
    if s.startswith("#"):
        return s.lstrip("#").strip()
    if re.match(r"^(?:Section|Part|Chapter)\s+[A-Za-z0-9IVX]+[:.\-\s]", s, re.I):
        return s
    # Short title-like line without terminal punctuation
    if len(s.split()) <= 10 and s[-1] not in ".!?;:," and s[0].isupper() and not re.search(r"\d{4}.*\d{4}", s):
        if s.isupper() or s.istitle():
            return s
    return None


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def split_into_chunks(
    doc_id: str, pages: List[Tuple[int, str]], max_chars: int = MAX_CHUNK_CHARS
) -> List[ChunkRecord]:
    """
    Splits page texts into structure-preserving chunks:
    - Tracks headings and paragraph indices.
    - Never breaks mid-sentence.
    - Carries a 1-sentence context overlap when splitting long sections.
    """
    chunks: List[ChunkRecord] = []
    chunk_idx = 0
    para_counter = 0
    current_heading: Optional[str] = None

    for page_num, text in pages:
        paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
        buffer = ""
        buffer_heading = current_heading
        buffer_para_start = para_counter
        overlap_tail = ""

        def flush_buffer() -> None:
            nonlocal chunk_idx, buffer, overlap_tail
            content = buffer.strip()
            if not content:
                return
            chunks.append(
                ChunkRecord(
                    document_id=doc_id,
                    chunk_index=chunk_idx,
                    page_number=page_num,
                    section_heading=buffer_heading,
                    paragraph_index=buffer_para_start,
                    content=content,
                )
            )
            chunk_idx += 1
            sents = _split_sentences(content)
            overlap_tail = sents[-1] if sents and len(sents[-1]) <= 260 else ""
            buffer = ""

        for para in paragraphs:
            para_lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
            heading_candidate = _is_heading(para_lines[0]) if len(para_lines) == 1 else None
            if heading_candidate:
                flush_buffer()
                overlap_tail = ""
                current_heading = heading_candidate
                buffer_heading = current_heading
                buffer_para_start = para_counter
                buffer = para
                para_counter += 1
                continue

            if len(para) > max_chars:
                flush_buffer()
                sentences = _split_sentences(para)
                cur = overlap_tail
                for sent in sentences:
                    if cur and len(cur) + len(sent) + 1 > max_chars:
                        chunks.append(
                            ChunkRecord(
                                document_id=doc_id,
                                chunk_index=chunk_idx,
                                page_number=page_num,
                                section_heading=current_heading,
                                paragraph_index=para_counter,
                                content=cur.strip(),
                            )
                        )
                        chunk_idx += 1
                        prev_sents = _split_sentences(cur)
                        tail = prev_sents[-1] if prev_sents and len(prev_sents[-1]) <= 260 else ""
                        cur = f"{tail} {sent}".strip() if tail and tail != sent else sent
                    else:
                        cur = f"{cur} {sent}".strip() if cur else sent
                if cur:
                    chunks.append(
                        ChunkRecord(
                            document_id=doc_id,
                            chunk_index=chunk_idx,
                            page_number=page_num,
                            section_heading=current_heading,
                            paragraph_index=para_counter,
                            content=cur.strip(),
                        )
                    )
                    chunk_idx += 1
                    prev_sents = _split_sentences(cur)
                    overlap_tail = prev_sents[-1] if prev_sents and len(prev_sents[-1]) <= 260 else ""
                para_counter += 1
                continue

            if buffer and len(buffer) + len(para) + 2 > max_chars:
                flush_buffer()
                buffer_heading = current_heading
                buffer_para_start = para_counter
                buffer = f"{overlap_tail}\n\n{para}".strip() if overlap_tail else para
            else:
                if not buffer:
                    buffer_heading = current_heading
                    buffer_para_start = para_counter
                buffer = f"{buffer}\n\n{para}".strip() if buffer else para
            para_counter += 1

        flush_buffer()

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


def _try_local_tesseract(png_bytes: bytes) -> str:
    try:
        import io
        import pytesseract
        from PIL import Image

        img = Image.open(io.BytesIO(png_bytes))
        return pytesseract.image_to_string(img).strip()
    except Exception:
        return ""


async def ingest_file_async(
    file_path: str,
    original_filename: Optional[str] = None,
    ocr_callback: Optional[OcrCallback] = None,
) -> Tuple[DocumentRecord, List[ChunkRecord]]:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    filename = original_filename or os.path.basename(file_path)
    ext = os.path.splitext(filename)[1].lower()
    if ext not in (".pdf", ".txt", ".md"):
        raise ValueError(f"Unsupported file format '{ext}'. Supported formats: .pdf, .txt, .md")

    sha = compute_sha256_file(file_path)
    doc_id = generate_uuid()
    pages: List[Tuple[int, str]] = []
    used_ocr = False

    if ext == ".pdf":
        pdf = pymupdf.open(file_path)
        empty_page_indices: List[int] = []
        try:
            for idx in range(len(pdf)):
                page_text = pdf[idx].get_text("text").strip()
                if page_text:
                    pages.append((idx + 1, page_text))
                else:
                    empty_page_indices.append(idx)

            # Fallback OCR for scanned PDF pages without embedded text
            if empty_page_indices and len(pages) == 0:
                ocr_target_pages = empty_page_indices[:MAX_OCR_PAGES]
                for idx in ocr_target_pages:
                    pix = pdf[idx].get_pixmap(dpi=150)
                    png_bytes = pix.tobytes("png")
                    extracted = _try_local_tesseract(png_bytes)
                    if not extracted and ocr_callback is not None:
                        try:
                            extracted = await ocr_callback(png_bytes, "image/png")
                        except Exception:
                            extracted = ""
                    if extracted and extracted.strip():
                        used_ocr = True
                        pages.append((idx + 1, extracted.strip()))
        finally:
            pdf.close()

        if not pages:
            raise ValueError(
                f"No readable text found in '{filename}'. If this is a scanned image PDF, "
                "add a Gemini or OpenRouter API key in API Keys to extract text via Vision OCR."
            )
        source_type = "pdf-ocr" if used_ocr else "pdf"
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


def ingest_file(
    file_path: str, original_filename: Optional[str] = None
) -> Tuple[DocumentRecord, List[ChunkRecord]]:
    """Synchronous wrapper for non-OCR file ingestion."""
    import asyncio

    return asyncio.run(ingest_file_async(file_path, original_filename=original_filename))
