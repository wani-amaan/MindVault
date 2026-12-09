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
    POTENTIAL_INCONSISTENCY = "POTENTIAL_INCONSISTENCY"
    MATH_OR_DATE_ERROR = "MATH_OR_DATE_ERROR"
    LOGICAL_OR_STATISTICAL_GAP = "LOGICAL_OR_STATISTICAL_GAP"
    NOT_EXTERNALLY_VERIFIABLE = "NOT_EXTERNALLY_VERIFIABLE"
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
    discovery_platform: Optional[str] = None
    publication_year: Optional[int] = None
    authority_tier: str  # "TIER_1_INSTITUTIONAL" | "TIER_2_REFERENCE" | "TIER_3_INDEX"
    relevance_score: float = 0.0
    evaluation_status: str = "DISCOVERED"  # "DISCOVERED" | "RELEVANT" | "SUPPORTS" | "CONTRADICTS" | "REJECTED_LOW_RELEVANCE"


class AuditTrailEntry(BaseModel):
    finding_id: str
    claim_a: str
    claim_b: Optional[str] = None
    comparison_basis: str
    classification: str
    confidence: str
    reason: str
    recommended_correction: Optional[str] = None


class ExtractedClaim(BaseModel):
    claim_id: str
    exact_text: str
    subject: str
    relationship: str
    time_period: Optional[str] = None
    value_and_unit: Optional[str] = None
    metric_and_denominator: Optional[str] = None
    geographic_scope: Optional[str] = None
    population_or_group: Optional[str] = None
    conditions: Optional[str] = None
    is_externally_verifiable: bool = True
    section_heading: Optional[str] = None
    page_number: int = 1
    paragraph_index: int = 0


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
    section_heading: Optional[str] = None
    paragraph_index: int = 0
    content: str
    created_at: str = Field(default_factory=utc_now)


class DocumentRecord(BaseModel):
    id: str = Field(default_factory=generate_uuid)
    title: str
    source_type: str  # "text", "pdf", "pdf-ocr", "txt", "md"
    file_hash_sha256: str
    raw_text: str
    chunk_count: int = 0
    created_at: str = Field(default_factory=utc_now)


class FactCheckClaimItem(BaseModel):
    finding_id: Optional[str] = None
    claim: str
    quote: str = ""
    status: FactCheckStatus = FactCheckStatus.UNVERIFIED
    explanation: str
    confidence: Optional[str] = None  # "HIGH" | "MEDIUM" | "LOW"
    evidence_strength: Optional[str] = None  # "Strong" | "Moderate" | "Weak" | "None" | "Contradictory"
    evidence_summary: Optional[str] = None
    recommended_correction: Optional[str] = None
    source_url: Optional[str] = None
    source_name: Optional[str] = None
    authority_tier: Optional[str] = None
    section_heading: Optional[str] = None
    page_number: Optional[int] = None


class FactCheckRequest(BaseModel):
    api_keys: Optional[ProviderKeys] = None


class ExecutionDiagnostics(BaseModel):
    provider: Optional[str] = None
    model: Optional[str] = None
    request_status: str = "not_run"
    parse_status: str = "not_run"
    schema_validation_status: str = "not_run"
    retries: int = 0
    failure_reason: Optional[str] = None
    fallback_activated: bool = False
    subsystems: dict = Field(default_factory=dict)


class FactCheckReport(BaseModel):
    id: str = Field(default_factory=generate_uuid)
    document_id: str
    summary: str
    provider_used: str
    domain_detected: str = DocumentDomain.GENERAL.value
    mode: str = "ai"  # "ai" | "fallback_no_ai"
    status_note: Optional[str] = None
    coverage_note: Optional[str] = None
    total_claims_extracted: int = 0
    total_claims_checked: int = 0
    confirmed_contradictions_count: int = 0
    potential_inconsistencies_count: int = 0
    logical_gaps_count: int = 0
    external_errors_count: int = 0
    supported_count: int = 0
    unverified_count: int = 0
    sources_discovered_count: int = 0
    sources_evaluated_count: int = 0
    execution_diagnostics: Optional[ExecutionDiagnostics] = None
    audit_trail: List[AuditTrailEntry] = Field(default_factory=list)
    extracted_claims: List[ExtractedClaim] = Field(default_factory=list)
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
