"""
fact_checker.py - Multi-Stage Fact-Checking & Contradiction Reasoning Engine
Stage 1: Extract structured atomic claims across all document sections/chunks.
Stage 2: Document-wide contradiction analysis with time-range & metric compatibility gates.
Stage 3: Multi-topic authoritative source retrieval (targeting 10+ relevant sources when broad).
Stage 4: Claim-by-claim verification with explicit coverage metrics and zero-key fallback.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.backend.ai_router import (
    AllProvidersFailedError,
    MultiProviderAIRouter,
    NoAIKeysError,
)
from src.backend.authoritative_sources import (
    extract_search_queries,
    gather_sources_for_topics,
)
from src.backend.database import DatabaseEngine
from src.backend.models import (
    AuthoritativeSource,
    ChunkRecord,
    DocumentDomain,
    ExtractedClaim,
    FactCheckClaimItem,
    FactCheckReport,
    FactCheckStatus,
    ProviderKeys,
)
from src.backend.ingestion import split_into_chunks

MAX_EXTRACTION_CHARS: Optional[int] = None
EXTRACTION_BATCH_CHARS = 10000
MAX_CLAIMS_TO_VERIFY: Optional[int] = None

EXTRACT_CLAIMS_PROMPT = """Extract EVERY distinct verifiable factual, numerical, historical, scientific, or causal claim from the document sections below. Do NOT summarize or skip claims.

For each claim, preserve ALL qualifiers accurately:
- exact_text: short verbatim quote or sentence from the document
- subject: main entity or topic
- relationship: asserted predicate/action
- time_period: exact year, century, or date scope (e.g., "20th century", "2022", "1427", "18th century") or null
- value_and_unit: exact number/percentage/unit (e.g., "280 ppm", "92%", "45% of global electricity") or null
- metric_and_denominator: exact metric & denominator (e.g., "labor hours per unit agricultural output", "percentage of total workforce in agriculture") or null
- geographic_scope: e.g., "global", "northern England", "Europe" or null
- population_or_group: e.g., "world population", "agricultural workers" or null
- conditions: any qualifying conditions or null
- search_query: concise 3-6 word authoritative search query to verify this claim externally

Return ONLY valid JSON:
{{
  "claims": [
    {{
      "exact_text": "...",
      "subject": "...",
      "relationship": "...",
      "time_period": null,
      "value_and_unit": null,
      "metric_and_denominator": null,
      "geographic_scope": null,
      "population_or_group": null,
      "conditions": null,
      "search_query": "..."
    }}
  ]
}}

DOCUMENT TITLE: {title}
SECTIONS:
{sections_text}
"""

CONTRADICTION_ANALYSIS_PROMPT = """Analyze ALL extracted claims below across the ENTIRE document (and OTHER UPLOADED DOCUMENTS) to find internal inconsistencies.

STRICT LOGICAL COMPATIBILITY RULES (DO NOT VIOLATE):
1. Time Period Compatibility: Do NOT declare a confirmed contradiction between claims from non-overlapping time periods!
   Example: "World population remained below 3 billion throughout the 20th century" (1901-2000) and "World population reached 8 billion in 2022" (21st century) do NOT contradict each other internally (even if the 20th-century claim is externally false!).
2. Metric & Denominator Compatibility: Do NOT declare a confirmed contradiction between different statistical metrics or denominators!
   Example: "Agricultural labor requirements fell by 92%" (labor per unit of output) vs "Agricultural employment share rose from 68% to 81%" (share of workforce) are DIFFERENT metrics?do NOT mark as a confirmed INTERNAL_CONFLICT. If unclear or counterintuitive, use "POTENTIAL_INCONSISTENCY" or omit.
3. Confirmed "INTERNAL_CONFLICT" requires: same subject, overlapping time period, compatible geographic/population scope, comparable metric & denominator, and true logical/mathematical impossibility (e.g., CO2 constant at 280 ppm vs rose to 417 ppm; Wind >70% + Nuclear 45% in 1930 global electricity >100%; "no major armed conflict after 1815" vs World Wars).

Return ONLY valid JSON:
{{
  "conflicts": [
    {{
      "claim_a_id": "C1",
      "claim_b_id": "C2",
      "status": "INTERNAL_CONFLICT | POTENTIAL_INCONSISTENCY",
      "claim": "Concise conflict summary",
      "quote": "Quote A | Quote B",
      "explanation": "Explicitly justify why subjects, time periods, metrics, and scopes match (or why it is only a potential inconsistency).",
      "confidence": "HIGH | MEDIUM | LOW"
    }}
  ]
}}

EXTRACTED CLAIMS ACROSS DOCUMENT:
{claims_json}

OTHER UPLOADED DOCUMENTS:
{other_docs}
"""

VERIFY_CLAIMS_PROMPT = """Verify each extracted claim below against established facts and the AUTHORITATIVE SOURCES provided.

STRICT RULES:
1. Prioritize [TIER_1_INSTITUTIONAL] peer-reviewed/official sources over [TIER_2_REFERENCE] (Wikipedia) and [TIER_3_INDEX].
2. Distinguish clearly between:
   - "FACTUALLY_INCONSISTENT": Demonstrably false against established domain knowledge or authoritative sources (including false historical dates, impossible efficiencies, reversed founding dates, false physical constants).
   - "SUPPORTED": Corroborated by authoritative sources or well-established domain consensus.
   - "UNVERIFIED": Insufficient evidence in retrieved sources and uncertain domain verification?NEVER mark uncertain claims as false!
3. Do NOT fabricate URLs. Only use a source_url that appears verbatim in AUTHORITATIVE SOURCES below (otherwise null).
4. Evaluate EVERY claim ID listed in CLAIMS TO VERIFY.

Return ONLY valid JSON:
{{
  "summary": "Brief factual accuracy assessment for this batch.",
  "results": [
    {{
      "claim_id": "C1",
      "status": "SUPPORTED | FACTUALLY_INCONSISTENT | UNVERIFIED",
      "confidence": "HIGH | MEDIUM | LOW",
      "explanation": "Specific factual explanation referencing dates, numbers, or sources.",
      "evidence_summary": "Key evidence from source or domain consensus.",
      "source_url": "URL from AUTHORITATIVE SOURCES or null",
      "source_name": "Underlying publication/institution name or null"
    }}
  ]
}}

CLAIMS TO VERIFY:
{claims_json}

AUTHORITATIVE SOURCES:
{sources_context}
"""

_STOPWORDS = {
    "about", "above", "after", "again", "against", "also", "among", "another",
    "because", "before", "being", "between", "could", "during", "first",
    "found", "from", "have", "having", "however", "into", "later", "other",
    "same", "should", "since", "some", "such", "than", "that", "their",
    "there", "these", "they", "this", "those", "through", "under", "until",
    "very", "were", "what", "when", "where", "which", "while", "with", "would",
}


def _parse_json_payload(raw_text: str) -> Dict[str, Any]:
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            cleaned = cleaned[brace_start : brace_end + 1]
    return json.loads(cleaned)


def parse_time_range(text: Optional[str]) -> Optional[Tuple[int, int]]:
    """
    Parses years, year spans, and ordinal centuries (e.g. '20th century' -> (1901, 2000))
    into inclusive (start_year, end_year) bounds for compatibility gating.
    """
    if not text:
        return None
    s = text.lower()

    cent_match = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\s+century\b", s)
    if cent_match:
        c = int(cent_match.group(1))
        return ((c - 1) * 100 + 1, c * 100)

    after_match = re.search(r"\bafter\s+((?:1[0-9]|20)\d{2})\b", s)
    if after_match:
        y = int(after_match.group(1))
        return (y + 1, 2100)

    before_match = re.search(r"\bbefore\s+((?:1[0-9]|20)\d{2})\b", s)
    if before_match:
        y = int(before_match.group(1))
        return (0, y - 1)

    years = [int(y) for y in re.findall(r"\b(?:1[0-9]|20)\d{2}\b", s)]
    if years:
        return (min(years), max(years))
    return None


def time_periods_overlap(period_a: Optional[str], period_b: Optional[str]) -> bool:
    ra = parse_time_range(period_a)
    rb = parse_time_range(period_b)
    if ra is None or rb is None:
        return True  # Unknown period -> cannot exclude overlap solely by date
    return not (ra[1] < rb[0] or rb[1] < ra[0])


def metrics_are_incompatible(metric_a: Optional[str], metric_b: Optional[str]) -> bool:
    if not metric_a or not metric_b:
        return False
    ma = metric_a.lower()
    mb = metric_b.lower()
    # Detect distinct ratio/denominator families (e.g., labor per unit output vs share of total workforce)
    per_unit_markers = ("per unit", "requirement", "productivity", "intensity", "efficiency")
    share_markers = ("share", "employment", "workforce", "portion", "percentage of total")
    a_unit = any(k in ma for k in per_unit_markers)
    b_unit = any(k in mb for k in per_unit_markers)
    a_share = any(k in ma for k in share_markers)
    b_share = any(k in mb for k in share_markers)
    if (a_unit and b_share) or (b_unit and a_share):
        return True
    return False


def _extract_sentences(text: str) -> List[str]:
    raw = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    return [s.strip() for s in raw if len(s.strip()) >= 12]


def _content_tokens(sentence: str) -> set[str]:
    words = re.findall(r"[a-z]{4,}", sentence.lower())
    return {w for w in words if w not in _STOPWORDS}


def _extract_non_year_numbers(sentence: str) -> List[str]:
    matches = re.findall(r"(?:\$|\u20ac|\u00a3)?\b\d[\d,]*(?:\.\d+)?%?\b", sentence)
    nums: List[str] = []
    for m in matches:
        raw_num = m.lstrip("$\u20ac\u00a3").rstrip("%").replace(",", "")
        if re.fullmatch(r"(?:1[0-9]|20)\d{2}", raw_num):
            continue
        if m not in nums:
            nums.append(m)
    return nums


def detect_local_internal_conflicts(doc_text: str) -> List[FactCheckClaimItem]:
    """Deterministic fallback scanner with time-range & metric compatibility checks."""
    sentences = _extract_sentences(doc_text)
    conflicts: List[FactCheckClaimItem] = []
    seen_pairs = set()

    for i in range(len(sentences)):
        s1 = sentences[i]
        tok1 = _content_tokens(s1)
        nums1 = _extract_non_year_numbers(s1)
        if not nums1 or len(tok1) < 2:
            continue

        for j in range(i + 1, len(sentences)):
            s2 = sentences[j]
            tok2 = _content_tokens(s2)
            nums2 = _extract_non_year_numbers(s2)
            if not nums2:
                continue

            overlap = tok1 & tok2
            if len(overlap) < 2:
                continue

            if not time_periods_overlap(s1, s2):
                continue

            if metrics_are_incompatible(s1, s2):
                continue

            if set(nums1) != set(nums2):
                pair_key = (s1[:80], s2[:80])
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                conflicts.append(
                    FactCheckClaimItem(
                        claim=f"Conflicting figures ({', '.join(nums1)} vs {', '.join(nums2)}) for shared topic ({', '.join(sorted(overlap)[:3])})",
                        quote=f"{s1} | {s2}"[:260],
                        status=FactCheckStatus.INTERNAL_CONFLICT,
                        explanation=(
                            f"Local consistency check found differing values ({', '.join(nums1)} vs {', '.join(nums2)}) "
                            f"within overlapping time and topic scope."
                        ),
                        confidence="MEDIUM",
                    )
                )
    return conflicts


def _fallback_extract_claims(chunks: Sequence[ChunkRecord]) -> List[ExtractedClaim]:
    claims: List[ExtractedClaim] = []
    idx = 1
    for ch in chunks:
        for sent in _extract_sentences(ch.content):
            if len(sent) < 20:
                continue
            tr = parse_time_range(sent)
            nums = _extract_non_year_numbers(sent)
            claims.append(
                ExtractedClaim(
                    claim_id=f"C{idx}",
                    exact_text=sent[:260],
                    subject=ch.section_heading or "Document Statement",
                    relationship="asserts",
                    time_period=f"{tr[0]}-{tr[1]}" if tr else None,
                    value_and_unit=", ".join(nums) if nums else None,
                    section_heading=ch.section_heading,
                    page_number=ch.page_number,
                    paragraph_index=ch.paragraph_index,
                )
            )
            idx += 1
    return claims


class DocumentFactChecker:
    def __init__(self, db: DatabaseEngine, router: Optional[MultiProviderAIRouter] = None) -> None:
        self.db = db
        self.router = router or MultiProviderAIRouter()

    def _chunks_from_doc(self, doc: Dict[str, Any]) -> List[ChunkRecord]:
        doc_id = doc["id"]
        raw_chunks = doc.get("chunks") or []
        if raw_chunks:
            return [
                ChunkRecord(
                    id=c.get("id", ""),
                    document_id=doc_id,
                    chunk_index=int(c.get("chunk_index", idx)),
                    page_number=int(c.get("page_number", 1)),
                    section_heading=c.get("section_heading"),
                    paragraph_index=int(c.get("paragraph_index", idx)),
                    content=c.get("content", ""),
                )
                for idx, c in enumerate(raw_chunks)
                if c.get("content")
            ]
        return split_into_chunks(doc_id, [(1, doc.get("raw_text", ""))])

    async def _extract_claims_ai(
        self,
        title: str,
        chunks: Sequence[ChunkRecord],
        ui_keys: Optional[ProviderKeys],
    ) -> Tuple[List[ExtractedClaim], List[str], str]:
        """Stage 1: Extract structured atomic claims across all sections."""
        batches: List[List[ChunkRecord]] = []
        cur_batch: List[ChunkRecord] = []
        cur_len = 0
        total_len = 0

        for ch in chunks:
            if MAX_EXTRACTION_CHARS is not None and total_len >= MAX_EXTRACTION_CHARS:
                break
            c_len = len(ch.content)
            if cur_batch and cur_len + c_len > EXTRACTION_BATCH_CHARS:
                batches.append(cur_batch)
                cur_batch = [ch]
                cur_len = c_len
            else:
                cur_batch.append(ch)
                cur_len += c_len
            total_len += c_len
        if cur_batch:
            batches.append(cur_batch)

        extracted: List[ExtractedClaim] = []
        search_queries: List[str] = []
        provider_used = ""
        claim_counter = 1

        for batch_idx, batch in enumerate(batches):
            formatted = []
            for ch in batch:
                hdr = f"[Page {ch.page_number} | Heading: {ch.section_heading or 'General'}]"
                formatted.append(f"{hdr}\n{ch.content}")

            prompt = EXTRACT_CLAIMS_PROMPT.format(
                title=title,
                sections_text="\n\n---\n\n".join(formatted),
            )
            try:
                raw_out, used = await self.router.generate(prompt, ui_keys=ui_keys, max_tokens=4096)
                provider_used = used
            except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError):
                if batch_idx == 0:
                    raise
                break
            parsed = _parse_json_payload(raw_out)

            default_page = batch[0].page_number
            default_heading = batch[0].section_heading
            default_para = batch[0].paragraph_index

            for item in parsed.get("claims") or []:
                exact = str(item.get("exact_text") or "").strip()
                if not exact:
                    continue
                extracted.append(
                    ExtractedClaim(
                        claim_id=f"C{claim_counter}",
                        exact_text=exact,
                        subject=str(item.get("subject") or "Unknown").strip(),
                        relationship=str(item.get("relationship") or "states").strip(),
                        time_period=item.get("time_period"),
                        value_and_unit=item.get("value_and_unit"),
                        metric_and_denominator=item.get("metric_and_denominator"),
                        geographic_scope=item.get("geographic_scope"),
                        population_or_group=item.get("population_or_group"),
                        conditions=item.get("conditions"),
                        section_heading=default_heading,
                        page_number=default_page,
                        paragraph_index=default_para,
                    )
                )
                sq = str(item.get("search_query") or "").strip()
                if sq and sq not in search_queries:
                    search_queries.append(sq)
                claim_counter += 1

        return extracted, search_queries, provider_used

    def _enforce_compatibility_gate(
        self,
        raw_conflicts: Sequence[Dict[str, Any]],
        claim_map: Dict[str, ExtractedClaim],
    ) -> List[FactCheckClaimItem]:
        """Filters or downgrades LLM conflict findings that fail temporal or metric compatibility."""
        out: List[FactCheckClaimItem] = []
        for rc in raw_conflicts:
            ca = claim_map.get(str(rc.get("claim_a_id") or ""))
            cb = claim_map.get(str(rc.get("claim_b_id") or ""))
            status_str = str(rc.get("status") or "INTERNAL_CONFLICT").upper().strip()
            try:
                status = FactCheckStatus(status_str)
            except ValueError:
                status = FactCheckStatus.INTERNAL_CONFLICT

            explanation = str(rc.get("explanation") or "").strip()
            if ca and cb:
                if not time_periods_overlap(ca.time_period, cb.time_period):
                    # Non-overlapping centuries/years are NOT an internal contradiction
                    continue
                if metrics_are_incompatible(ca.metric_and_denominator, cb.metric_and_denominator):
                    # Different statistical denominators -> do not falsely mark as confirmed internal conflict
                    continue

            out.append(
                FactCheckClaimItem(
                    claim=str(rc.get("claim") or "Conflict detected").strip(),
                    quote=str(rc.get("quote") or "").strip(),
                    status=status,
                    explanation=explanation,
                    confidence=str(rc.get("confidence") or "MEDIUM").upper(),
                    section_heading=ca.section_heading if ca else None,
                    page_number=ca.page_number if ca else None,
                )
            )
        return out

    async def _analyze_contradictions_ai(
        self,
        claims: Sequence[ExtractedClaim],
        other_docs_str: str,
        ui_keys: Optional[ProviderKeys],
    ) -> List[FactCheckClaimItem]:
        if len(claims) < 2 and other_docs_str == "(None)":
            return []

        claim_map = {c.claim_id: c for c in claims}
        compact_claims = [
            {
                "claim_id": c.claim_id,
                "exact_text": c.exact_text[:220],
                "subject": c.subject,
                "relationship": c.relationship,
                "time_period": c.time_period,
                "value_and_unit": c.value_and_unit,
                "metric_and_denominator": c.metric_and_denominator,
                "geographic_scope": c.geographic_scope,
                "section_heading": c.section_heading,
                "page_number": c.page_number,
            }
            for c in claims
        ]
        if len(compact_claims) <= 150:
            prompt = CONTRADICTION_ANALYSIS_PROMPT.format(
                claims_json=json.dumps(compact_claims, indent=1),
                other_docs=other_docs_str,
            )
            raw_out, _ = await self.router.generate(prompt, ui_keys=ui_keys, max_tokens=4096)
            parsed = _parse_json_payload(raw_out)
            return self._enforce_compatibility_gate(parsed.get("conflicts") or [], claim_map)

        # For massive documents (>150 claims), group by subject + run overlapping passes
        all_conflicts: List[FactCheckClaimItem] = []
        seen_keys = set()
        step = 100
        win = 140
        for start in range(0, len(compact_claims), step):
            chunk_claims = compact_claims[start : start + win]
            prompt = CONTRADICTION_ANALYSIS_PROMPT.format(
                claims_json=json.dumps(chunk_claims, indent=1),
                other_docs=other_docs_str,
            )
            try:
                raw_out, _ = await self.router.generate(prompt, ui_keys=ui_keys, max_tokens=4096)
                parsed = _parse_json_payload(raw_out)
                for item in self._enforce_compatibility_gate(parsed.get("conflicts") or [], claim_map):
                    key = item.claim.lower().strip()
                    if key not in seen_keys:
                        seen_keys.add(key)
                        all_conflicts.append(item)
            except (AllProvidersFailedError, json.JSONDecodeError):
                continue
        return all_conflicts

    async def _verify_claims_ai(
        self,
        claims: Sequence[ExtractedClaim],
        sources: List[AuthoritativeSource],
        ui_keys: Optional[ProviderKeys],
    ) -> Tuple[List[FactCheckClaimItem], List[str], str]:
        source_map = {s.url: s for s in sources}
        sources_str = (
            "\n\n".join(
                f"[{s.authority_tier} | {s.source_name} (via {s.discovery_platform or 'Web'}, {s.publication_year or 'n.d.'})] {s.title} ({s.url}): {s.extract}"
                for s in sources
            )
            if sources
            else "(No external sources retrieved)"
        )

        claims_to_check = list(claims[:MAX_CLAIMS_TO_VERIFY]) if MAX_CLAIMS_TO_VERIFY is not None else list(claims)
        batch_size = 18
        factual_items: List[FactCheckClaimItem] = []
        summaries: List[str] = []
        provider_used = ""

        for i in range(0, len(claims_to_check), batch_size):
            batch = claims_to_check[i : i + batch_size]
            prompt = VERIFY_CLAIMS_PROMPT.format(
                claims_json=json.dumps([c.model_dump() for c in batch], indent=1),
                sources_context=sources_str,
            )
            try:
                raw_out, used = await self.router.generate(prompt, ui_keys=ui_keys, max_tokens=4096)
                provider_used = used
                parsed = _parse_json_payload(raw_out)
            except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError):
                if i == 0:
                    raise
                break
            s_part = str(parsed.get("summary") or "").strip()
            if s_part:
                summaries.append(s_part)

            claim_lookup = {c.claim_id: c for c in batch}
            for r in parsed.get("results") or []:
                cid = str(r.get("claim_id") or "")
                orig = claim_lookup.get(cid)
                raw_status = str(r.get("status") or "UNVERIFIED").upper().strip()
                try:
                    status = FactCheckStatus(raw_status)
                except ValueError:
                    status = FactCheckStatus.UNVERIFIED

                url = r.get("source_url") or None
                matched_src = source_map.get(url) if url else None
                if url and not matched_src:
                    # Drop hallucinated URLs not present in retrieved sources
                    url = None

                if matched_src:
                    if status == FactCheckStatus.SUPPORTED:
                        matched_src.evaluation_status = "SUPPORTS"
                    elif status == FactCheckStatus.FACTUALLY_INCONSISTENT:
                        matched_src.evaluation_status = "CONTRADICTS"

                factual_items.append(
                    FactCheckClaimItem(
                        claim=orig.exact_text if orig else str(r.get("claim") or "Claim"),
                        quote=orig.exact_text if orig else "",
                        status=status,
                        explanation=str(r.get("explanation") or "").strip(),
                        confidence=str(r.get("confidence") or "MEDIUM").upper(),
                        evidence_summary=str(r.get("evidence_summary") or "").strip() or None,
                        source_url=url,
                        source_name=r.get("source_name") or (matched_src.source_name if matched_src else None),
                        authority_tier=matched_src.authority_tier if matched_src else None,
                        section_heading=orig.section_heading if orig else None,
                        page_number=orig.page_number if orig else None,
                    )
                )

        return factual_items, summaries, provider_used

    def _build_no_ai_fallback_report(
        self,
        doc_id: str,
        raw_text: str,
        chunks: Sequence[ChunkRecord],
        domain: DocumentDomain,
        sources: List[AuthoritativeSource],
        discovered_count: int,
        reason: str,
    ) -> FactCheckReport:
        extracted = _fallback_extract_claims(chunks)
        internal_conflicts = detect_local_internal_conflicts(raw_text)
        factual_checks: List[FactCheckClaimItem] = []

        for src in sources:
            factual_checks.append(
                FactCheckClaimItem(
                    claim=f"Reference ({src.source_name}): {src.title}",
                    quote="",
                    status=FactCheckStatus.UNVERIFIED,
                    explanation=src.extract,
                    confidence="LOW",
                    source_url=src.url,
                    source_name=src.source_name,
                    authority_tier=src.authority_tier,
                )
            )

        if not factual_checks:
            factual_checks.append(
                FactCheckClaimItem(
                    claim="External claim verification unavailable without AI keys or network reachability",
                    quote="",
                    status=FactCheckStatus.UNVERIFIED,
                    explanation="Add a working Gemini, Groq, or OpenRouter key in API Keys for full multi-stage claim verification.",
                    confidence="LOW",
                )
            )

        coverage_note = (
            f"Reference Fallback Mode: scanned {len(extracted)} extracted statements locally "
            f"and retrieved {len(sources)} external reference(s). Full claim-by-claim verification requires an active AI key."
        )

        wiki_compat = [
            {"title": s.title, "url": s.url, "extract": s.extract}
            for s in sources
            if s.source_name == "Wikipedia"
        ]

        return FactCheckReport(
            document_id=doc_id,
            summary=coverage_note,
            provider_used="reference-fallback (no AI)",
            domain_detected=domain.value,
            mode="fallback_no_ai",
            status_note=reason,
            coverage_note=coverage_note,
            total_claims_extracted=len(extracted),
            total_claims_checked=0,
            confirmed_contradictions_count=len(internal_conflicts),
            potential_inconsistencies_count=0,
            external_errors_count=0,
            supported_count=0,
            unverified_count=len(factual_checks),
            sources_discovered_count=discovered_count,
            sources_evaluated_count=sum(1 for s in sources if s.evaluation_status != "DISCOVERED"),
            extracted_claims=extracted,
            internal_conflicts=internal_conflicts,
            factual_checks=factual_checks,
            items=[*internal_conflicts, *factual_checks],
            sources=sources,
            wikipedia_sources=wiki_compat,
        )

    async def run_fact_check(
        self, doc: Dict[str, Any], ui_keys: Optional[ProviderKeys] = None
    ) -> FactCheckReport:
        doc_id = doc["id"]
        title = doc["title"]
        raw_text = doc["raw_text"]
        chunks = self._chunks_from_doc(doc)

        other_docs = await self.db.get_other_documents_context(exclude_doc_id=doc_id, limit=4)
        other_docs_str = (
            "\n\n".join(f"[{d['title']}]\n{d['excerpt']}" for d in other_docs)
            if other_docs
            else "(None)"
        )

        try:
            extracted_claims, ai_queries, provider_used = await self._extract_claims_ai(
                title, chunks, ui_keys
            )
            topic_queries = ai_queries or extract_search_queries(title, raw_text, limit=8)
            domain, sources, discovered_count = await gather_sources_for_topics(
                title, raw_text, topic_queries=topic_queries, max_sources=28
            )

            internal_conflicts = await self._analyze_contradictions_ai(
                extracted_claims, other_docs_str, ui_keys
            )
            factual_checks, summaries, verify_provider = await self._verify_claims_ai(
                extracted_claims, sources, ui_keys
            )
            provider_used = verify_provider or provider_used

        except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError) as exc:
            fallback_queries = extract_search_queries(title, raw_text, limit=8)
            domain, sources, discovered_count = await gather_sources_for_topics(
                title, raw_text, topic_queries=fallback_queries, max_sources=24
            )
            report = self._build_no_ai_fallback_report(
                doc_id=doc_id,
                raw_text=raw_text,
                chunks=chunks,
                domain=domain,
                sources=sources,
                discovered_count=discovered_count,
                reason=str(exc),
            )
            await self.db.save_fact_check(report)
            return report

        confirmed_count = sum(
            1 for i in internal_conflicts if i.status == FactCheckStatus.INTERNAL_CONFLICT
        )
        potential_count = sum(
            1 for i in internal_conflicts if i.status == FactCheckStatus.POTENTIAL_INCONSISTENCY
        )
        ext_errors = sum(
            1 for f in factual_checks if f.status == FactCheckStatus.FACTUALLY_INCONSISTENT
        )
        supported_cnt = sum(1 for f in factual_checks if f.status == FactCheckStatus.SUPPORTED)
        unverified_cnt = sum(1 for f in factual_checks if f.status == FactCheckStatus.UNVERIFIED)
        evaluated_cnt = sum(1 for s in sources if s.evaluation_status != "DISCOVERED")

        notes: List[str] = []
        if MAX_EXTRACTION_CHARS is not None and len(raw_text) > MAX_EXTRACTION_CHARS:
            notes.append(f"Document truncated at {MAX_EXTRACTION_CHARS:,} characters during extraction.")
        if len(factual_checks) < len(extracted_claims):
            notes.append(
                f"Verified {len(factual_checks)} of {len(extracted_claims)} extracted claims."
            )
        if len(sources) < 10:
            notes.append(
                f"Retrieved {len(sources)} distinct external sources from public APIs (fewer than 10 relevant records were available)."
            )
        coverage_note = " ".join(notes) if notes else (
            f"Extracted {len(extracted_claims)} claims across {len(chunks)} document sections; "
            f"checked {len(factual_checks)} claims against {len(sources)} external sources."
        )

        summary = " ".join(summaries) if summaries else (
            f"Checked {len(factual_checks)} claims: {confirmed_count} internal conflict(s), "
            f"{ext_errors} factual error(s), {unverified_cnt} unverified."
        )

        wiki_compat = [
            {"title": s.title, "url": s.url, "extract": s.extract}
            for s in sources
            if s.source_name == "Wikipedia"
        ]

        report = FactCheckReport(
            document_id=doc_id,
            summary=summary,
            provider_used=provider_used,
            domain_detected=domain.value,
            mode="ai",
            status_note=None,
            coverage_note=coverage_note,
            total_claims_extracted=len(extracted_claims),
            total_claims_checked=len(factual_checks),
            confirmed_contradictions_count=confirmed_count,
            potential_inconsistencies_count=potential_count,
            external_errors_count=ext_errors,
            supported_count=supported_cnt,
            unverified_count=unverified_cnt,
            sources_discovered_count=discovered_count,
            sources_evaluated_count=evaluated_cnt,
            extracted_claims=extracted_claims,
            internal_conflicts=internal_conflicts,
            factual_checks=factual_checks,
            items=[*internal_conflicts, *factual_checks],
            sources=sources,
            wikipedia_sources=wiki_compat,
        )
        await self.db.save_fact_check(report)
        return report
