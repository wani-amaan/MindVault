"""
models.py - MindVault Pydantic v2 Schemas & Domain Models
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional
import uuid

from pydantic import BaseModel, Field


def generate_uuid() -> str:
    return str(uuid.uuid4())


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class FactCheckStatus(str, Enum):
    SUPPORTED = "SUPPORTED"
    FACTUALLY_INCONSISTENT = "FACTUALLY_INCONSISTENT"
    INTERNAL_CONFLICT = "INTERNAL_CONFLICT"
    UNVERIFIED = "UNVERIFIED"


class DocumentDomain(str, Enum):
    LAW_POLITICS = "LAW_POLITICS"
    ENGINEERING_SCIENCE = "ENGINEERING_SCIENCE"
    MEDICINE_HEALTH = "MEDICINE_HEALTH"
    GENERAL = "GENERAL"


class AuthoritativeSource(BaseModel):
    title: str
    url: str
    extract: str
    source_name: str
    authority_tier: str  # "TIER_1_INSTITUTIONAL" | "TIER_2_REFERENCE"


class ProviderKeys(BaseModel):
    gemini_keys: List[str] = Field(default_factory=list)
    groq_keys: List[str] = Field(default_factory=list)
    openrouter_keys: List[str] = Field(default_factory=list)


class TextIngestRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    content: str = Field(..., min_length=1)


class ChunkRecord(BaseModel):
    id: str = Field(default_factory=generate_uuid)
    document_id: str
    chunk_index: int
    page_number: int = 1
    content: str
    created_at: str = Field(default_factory=utc_now)


class DocumentRecord(BaseModel):
    id: str = Field(default_factory=generate_uuid)
    title: str
    source_type: str  # "text", "pdf", "txt", "md"
    file_hash_sha256: str
    raw_text: str
    chunk_count: int = 0
    created_at: str = Field(default_factory=utc_now)


class FactCheckClaimItem(BaseModel):
    claim: str
    quote: str = ""
    status: FactCheckStatus = FactCheckStatus.UNVERIFIED
    explanation: str
    source_url: Optional[str] = None
    source_name: Optional[str] = None
    authority_tier: Optional[str] = None


class FactCheckRequest(BaseModel):
    api_keys: Optional[ProviderKeys] = None


class FactCheckReport(BaseModel):
    id: str = Field(default_factory=generate_uuid)
    document_id: str
    summary: str
    provider_used: str
    domain_detected: str = DocumentDomain.GENERAL.value
    mode: str = "ai"  # "ai" | "fallback_no_ai"
    status_note: Optional[str] = None
    internal_conflicts: List[FactCheckClaimItem] = Field(default_factory=list)
    factual_checks: List[FactCheckClaimItem] = Field(default_factory=list)
    items: List[FactCheckClaimItem] = Field(default_factory=list)
    sources: List[AuthoritativeSource] = Field(default_factory=list)
    wikipedia_sources: List[dict] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now)


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1)
    document_id: Optional[str] = None
    top_k: int = Field(default=6, ge=1, le=20)
    api_keys: Optional[ProviderKeys] = None


class ChatCitation(BaseModel):
    document_id: str
    document_title: str
    chunk_index: int
    excerpt: str


class ChatResponse(BaseModel):
    question: str
    answer: str
    provider_used: str
    mode: str = "ai"
    citations: List[ChatCitation] = Field(default_factory=list)
