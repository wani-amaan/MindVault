"""
database.py - MindVault SQLite WAL + FTS5 Storage Engine
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

import aiosqlite

from src.backend.models import (
    AuditTrailEntry,
    ExecutionDiagnostics,
    AuthoritativeSource,
    ChunkRecord,
    DocumentRecord,
    ExtractedClaim,
    FactCheckClaimItem,
    FactCheckReport,
    FactCheckStatus,
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source_type TEXT NOT NULL,
    file_hash_sha256 TEXT NOT NULL UNIQUE,
    raw_text TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    page_number INTEGER NOT NULL DEFAULT 1,
    section_heading TEXT,
    paragraph_index INTEGER NOT NULL DEFAULT 0,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    document_id UNINDEXED,
    doc_title,
    content,
    tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS fact_checks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    summary TEXT NOT NULL,
    provider_used TEXT NOT NULL,
    domain_detected TEXT NOT NULL DEFAULT 'GENERAL',
    mode TEXT NOT NULL DEFAULT 'ai',
    status_note TEXT,
    coverage_note TEXT,
    total_claims_extracted INTEGER NOT NULL DEFAULT 0,
    total_claims_checked INTEGER NOT NULL DEFAULT 0,
    confirmed_contradictions_count INTEGER NOT NULL DEFAULT 0,
    potential_inconsistencies_count INTEGER NOT NULL DEFAULT 0,
    logical_gaps_count INTEGER NOT NULL DEFAULT 0,
    external_errors_count INTEGER NOT NULL DEFAULT 0,
    supported_count INTEGER NOT NULL DEFAULT 0,
    unverified_count INTEGER NOT NULL DEFAULT 0,
    sources_discovered_count INTEGER NOT NULL DEFAULT 0,
    sources_evaluated_count INTEGER NOT NULL DEFAULT 0,
    execution_diagnostics_json TEXT,
    audit_trail_json TEXT NOT NULL DEFAULT '[]',
    extracted_claims_json TEXT NOT NULL DEFAULT '[]',
    internal_conflicts_json TEXT NOT NULL DEFAULT '[]',
    factual_checks_json TEXT NOT NULL DEFAULT '[]',
    items_json TEXT NOT NULL DEFAULT '[]',
    sources_json TEXT NOT NULL DEFAULT '[]',
    wikipedia_sources_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc_idx ON chunks(document_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_fact_checks_doc_created ON fact_checks(document_id, created_at DESC);
"""


class DatabaseEngine:
    def __init__(self, db_path: str = "data/mindvault.db") -> None:
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)

    async def initialize(self) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA_SQL)

            async with db.execute("PRAGMA table_info(chunks);") as cursor:
                chunk_cols = {r[1] for r in await cursor.fetchall()}
            for col_name, col_def in [
                ("section_heading", "TEXT"),
                ("paragraph_index", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                if col_name not in chunk_cols:
                    await db.execute(f"ALTER TABLE chunks ADD COLUMN {col_name} {col_def};")

            async with db.execute("PRAGMA table_info(fact_checks);") as cursor:
                fc_cols = {r[1] for r in await cursor.fetchall()}
            for col_name, col_def in [
                ("domain_detected", "TEXT NOT NULL DEFAULT 'GENERAL'"),
                ("mode", "TEXT NOT NULL DEFAULT 'ai'"),
                ("status_note", "TEXT"),
                ("coverage_note", "TEXT"),
                ("total_claims_extracted", "INTEGER NOT NULL DEFAULT 0"),
                ("total_claims_checked", "INTEGER NOT NULL DEFAULT 0"),
                ("confirmed_contradictions_count", "INTEGER NOT NULL DEFAULT 0"),
                ("potential_inconsistencies_count", "INTEGER NOT NULL DEFAULT 0"),
                ("logical_gaps_count", "INTEGER NOT NULL DEFAULT 0"),
                ("external_errors_count", "INTEGER NOT NULL DEFAULT 0"),
                ("supported_count", "INTEGER NOT NULL DEFAULT 0"),
                ("unverified_count", "INTEGER NOT NULL DEFAULT 0"),
                ("sources_discovered_count", "INTEGER NOT NULL DEFAULT 0"),
                ("sources_evaluated_count", "INTEGER NOT NULL DEFAULT 0"),
                ("execution_diagnostics_json", "TEXT"),
                ("audit_trail_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("extracted_claims_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("internal_conflicts_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("factual_checks_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("sources_json", "TEXT NOT NULL DEFAULT '[]'"),
            ]:
                if col_name not in fc_cols:
                    await db.execute(f"ALTER TABLE fact_checks ADD COLUMN {col_name} {col_def};")

            await db.commit()

    async def get_document_by_hash(self, sha256_hash: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, title, source_type, file_hash_sha256, chunk_count, created_at FROM documents WHERE file_hash_sha256 = ?",
                (sha256_hash,),
            ) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def insert_document_with_chunks(
        self, doc: DocumentRecord, chunks: List[ChunkRecord]
    ) -> DocumentRecord:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA foreign_keys = ON;")
            await db.execute(
                """
                INSERT INTO documents (id, title, source_type, file_hash_sha256, raw_text, chunk_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc.id,
                    doc.title,
                    doc.source_type,
                    doc.file_hash_sha256,
                    doc.raw_text,
                    len(chunks),
                    doc.created_at,
                ),
            )
            await db.executemany(
                """
                INSERT INTO chunks (id, document_id, chunk_index, page_number, section_heading, paragraph_index, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.id,
                        c.document_id,
                        c.chunk_index,
                        c.page_number,
                        c.section_heading,
                        c.paragraph_index,
                        c.content,
                        c.created_at,
                    )
                    for c in chunks
                ],
            )
            await db.executemany(
                """
                INSERT INTO chunks_fts (chunk_id, document_id, doc_title, content)
                VALUES (?, ?, ?, ?)
                """,
                [(c.id, c.document_id, doc.title, c.content) for c in chunks],
            )
            await db.commit()
        doc.chunk_count = len(chunks)
        return doc

    async def list_documents(self) -> List[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT id, title, source_type, file_hash_sha256, chunk_count,
                       substr(raw_text, 1, 240) AS preview, created_at
                FROM documents
                ORDER BY created_at DESC
                """
            ) as cursor:
                return [dict(r) for r in await cursor.fetchall()]

    async def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM documents WHERE id = ?", (doc_id,)
            ) as cursor:
                doc_row = await cursor.fetchone()
                if not doc_row:
                    return None
                doc_dict = dict(doc_row)

            async with db.execute(
                """
                SELECT id, document_id, chunk_index, page_number, section_heading, paragraph_index, content, created_at
                FROM chunks
                WHERE document_id = ?
                ORDER BY chunk_index ASC
                """,
                (doc_id,),
            ) as cursor:
                doc_dict["chunks"] = [dict(r) for r in await cursor.fetchall()]

            return doc_dict

    async def delete_document(self, doc_id: str) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA foreign_keys = ON;")
            async with db.execute(
                "SELECT id FROM documents WHERE id = ?", (doc_id,)
            ) as cursor:
                if not await cursor.fetchone():
                    return False

            await db.execute("DELETE FROM chunks_fts WHERE document_id = ?", (doc_id,))
            await db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            await db.commit()
            return True

    async def search_chunks(
        self, query: str, document_id: Optional[str] = None, limit: int = 6
    ) -> List[Dict[str, Any]]:
        sanitized = "".join(c for c in query if c.isalnum() or c in (" ", "-", "_")).strip()
        _fts_stop = {
            "what", "when", "where", "which", "who", "whom", "why", "how",
            "is", "was", "are", "were", "the", "and", "for", "with", "that",
            "this", "from", "into", "about", "did", "does", "have", "has", "had",
        }
        raw_words = [w for w in sanitized.split() if len(w) > 1]
        words = [w for w in raw_words if w.lower() not in _fts_stop] or raw_words

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows: List[Any] = []

            if words:
                fts_match = " OR ".join(f'"{w}"*' for w in words)
                sql = """
                    SELECT c.id AS chunk_id, c.document_id, d.title AS document_title,
                           c.chunk_index, c.page_number, c.section_heading, c.content,
                           bm25(chunks_fts) AS rank
                    FROM chunks_fts fts
                    JOIN chunks c ON fts.chunk_id = c.id
                    JOIN documents d ON c.document_id = d.id
                    WHERE chunks_fts MATCH ?
                """
                params: List[Any] = [fts_match]
                if document_id:
                    sql += " AND c.document_id = ?"
                    params.append(document_id)
                sql += " ORDER BY rank LIMIT ?"
                params.append(limit)

                try:
                    async with db.execute(sql, tuple(params)) as cursor:
                        rows = list(await cursor.fetchall())
                except Exception:
                    rows = []

            if not rows:
                fb_sql = """
                    SELECT c.id AS chunk_id, c.document_id, d.title AS document_title,
                           c.chunk_index, c.page_number, c.section_heading, c.content, 0.0 AS rank
                    FROM chunks c
                    JOIN documents d ON c.document_id = d.id
                """
                fb_params: List[Any] = []
                if document_id:
                    fb_sql += " WHERE c.document_id = ?"
                    fb_params.append(document_id)
                fb_sql += " ORDER BY d.created_at DESC, c.chunk_index ASC LIMIT ?"
                fb_params.append(limit)

                async with db.execute(fb_sql, tuple(fb_params)) as cursor:
                    rows = list(await cursor.fetchall())

            return [dict(r) for r in rows]

    async def save_fact_check(self, report: FactCheckReport) -> FactCheckReport:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA foreign_keys = ON;")
            await db.execute(
                """
                INSERT INTO fact_checks (
                    id, document_id, summary, provider_used, domain_detected, mode,
                    status_note, coverage_note, total_claims_extracted, total_claims_checked,
                    confirmed_contradictions_count, potential_inconsistencies_count,
                    logical_gaps_count, external_errors_count, supported_count, unverified_count,
                    sources_discovered_count, sources_evaluated_count,
                    execution_diagnostics_json, audit_trail_json, extracted_claims_json, internal_conflicts_json, factual_checks_json,
                    items_json, sources_json, wikipedia_sources_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.id,
                    report.document_id,
                    report.summary,
                    report.provider_used,
                    report.domain_detected,
                    report.mode,
                    report.status_note,
                    report.coverage_note,
                    report.total_claims_extracted,
                    report.total_claims_checked,
                    report.confirmed_contradictions_count,
                    report.potential_inconsistencies_count,
                    report.logical_gaps_count,
                    report.external_errors_count,
                    report.supported_count,
                    report.unverified_count,
                    report.sources_discovered_count,
                    report.sources_evaluated_count,
                    json.dumps(report.execution_diagnostics.model_dump()) if report.execution_diagnostics else None,
                    json.dumps([a.model_dump() for a in report.audit_trail]),
                    json.dumps([c.model_dump() for c in report.extracted_claims]),
                    json.dumps([i.model_dump() for i in report.internal_conflicts]),
                    json.dumps([i.model_dump() for i in report.factual_checks]),
                    json.dumps([i.model_dump() for i in report.items]),
                    json.dumps([s.model_dump() for s in report.sources]),
                    json.dumps(report.wikipedia_sources),
                    report.created_at,
                ),
            )
            await db.commit()
        return report

    async def get_latest_fact_check(self, doc_id: str) -> Optional[FactCheckReport]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT * FROM fact_checks
                WHERE document_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (doc_id,),
            ) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return None
                data = dict(row)
                items = [FactCheckClaimItem(**i) for i in json.loads(data.get("items_json") or "[]")]
                internal_conflicts = [
                    FactCheckClaimItem(**i) for i in json.loads(data.get("internal_conflicts_json") or "[]")
                ]
                factual_checks = [
                    FactCheckClaimItem(**i) for i in json.loads(data.get("factual_checks_json") or "[]")
                ]
                if not internal_conflicts and not factual_checks and items:
                    internal_conflicts = [
                        i for i in items if i.status in (FactCheckStatus.INTERNAL_CONFLICT, FactCheckStatus.POTENTIAL_INCONSISTENCY)
                    ]
                    factual_checks = [
                        i for i in items if i.status not in (FactCheckStatus.INTERNAL_CONFLICT, FactCheckStatus.POTENTIAL_INCONSISTENCY)
                    ]

                diag_raw = json.loads(data['execution_diagnostics_json']) if data.get('execution_diagnostics_json') else None
                diag = ExecutionDiagnostics(**diag_raw) if diag_raw else None
                audit_trail = [
                    AuditTrailEntry(**a) for a in json.loads(data.get("audit_trail_json") or "[]")
                ]
                extracted = [
                    ExtractedClaim(**c) for c in json.loads(data.get("extracted_claims_json") or "[]")
                ]
                sources = [AuthoritativeSource(**s) for s in json.loads(data.get("sources_json") or "[]")]
                wiki_raw = json.loads(data.get("wikipedia_sources_json") or "[]")

                return FactCheckReport(
                    id=data["id"],
                    document_id=data["document_id"],
                    summary=data["summary"],
                    provider_used=data["provider_used"],
                    domain_detected=data.get("domain_detected") or "GENERAL",
                    mode=data.get("mode") or "ai",
                    status_note=data.get("status_note"),
                    coverage_note=data.get("coverage_note"),
                    total_claims_extracted=int(data.get("total_claims_extracted") or 0),
                    total_claims_checked=int(data.get("total_claims_checked") or 0),
                    confirmed_contradictions_count=int(data.get("confirmed_contradictions_count") or 0),
                    potential_inconsistencies_count=int(data.get("potential_inconsistencies_count") or 0),
                    logical_gaps_count=int(data.get("logical_gaps_count") or 0),
                    external_errors_count=int(data.get("external_errors_count") or 0),
                    supported_count=int(data.get("supported_count") or 0),
                    unverified_count=int(data.get("unverified_count") or 0),
                    sources_discovered_count=int(data.get("sources_discovered_count") or 0),
                    sources_evaluated_count=int(data.get("sources_evaluated_count") or 0),
                    execution_diagnostics=diag,
                    audit_trail=audit_trail,
                    extracted_claims=extracted,
                    internal_conflicts=internal_conflicts,
                    factual_checks=factual_checks,
                    items=items or [*internal_conflicts, *factual_checks],
                    sources=sources,
                    wikipedia_sources=wiki_raw,
                    created_at=data["created_at"],
                )

    async def get_other_documents_context(self, exclude_doc_id: str, limit: int = 5) -> List[Dict[str, str]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT id, title, substr(raw_text, 1, 1000) AS excerpt
                FROM documents
                WHERE id != ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (exclude_doc_id, limit),
            ) as cursor:
                return [dict(r) for r in await cursor.fetchall()]

    async def get_other_documents_full(self, exclude_doc_id: str, limit: int = 5) -> List[Dict[str, str]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT id, title, raw_text
                FROM documents
                WHERE id != ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (exclude_doc_id, limit),
            ) as cursor:
                return [dict(r) for r in await cursor.fetchall()]
