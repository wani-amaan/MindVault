"""
fact_checker.py - Domain-Prioritized Fact-Checker & Inconsistency Flagger
Separates internal/cross-document conflicts from external factual checks,
prioritizes institutional sources over general encyclopedias, and falls back
gracefully when API keys fail or are missing.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from src.backend.ai_router import (
    AllProvidersFailedError,
    MultiProviderAIRouter,
    NoAIKeysError,
)
from src.backend.authoritative_sources import gather_authoritative_sources
from src.backend.database import DatabaseEngine
from src.backend.models import (
    AuthoritativeSource,
    DocumentDomain,
    FactCheckClaimItem,
    FactCheckReport,
    FactCheckStatus,
    ProviderKeys,
)

FACT_CHECK_PROMPT = """You are a rigorous fact-checker and consistency auditor.

Analyze the TARGET DOCUMENT below.
You MUST separate findings into two clear categories:
1. "internal_conflicts": Contradictions, conflicting numbers, dates, budgets, or incompatible statements inside the target document OR between the target document and OTHER UPLOADED DOCUMENTS.
2. "factual_checks": External factual verification of claims against established knowledge and the AUTHORITATIVE SOURCES provided below.

SOURCE AUTHORITY RULES (STRICT):
- Detected document domain: {domain}
- ALWAYS give top priority to [TIER_1_INSTITUTIONAL] sources (official government/courts/parliament, PubMed, OpenAlex, arXiv, peer-reviewed or official standards) over [TIER_2_REFERENCE] (Wikipedia).
- NEVER rely on social media, blogs, or YouTube.
- If authoritative evidence is absent or uncertain, mark status as "UNVERIFIED" instead of guessing.
- Only include a source_url if it comes directly from the AUTHORITATIVE SOURCES below.

Return ONLY valid JSON with this exact structure:
{{
  "summary": "Brief 1-3 sentence overall assessment.",
  "internal_conflicts": [
    {{
      "claim": "Concise description of the internal or cross-document contradiction",
      "quote": "Short exact quote from the target document",
      "status": "INTERNAL_CONFLICT",
      "explanation": "Clearly state both conflicting figures, dates, or statements."
    }}
  ],
  "factual_checks": [
    {{
      "claim": "Concise factual claim from the document",
      "quote": "Short exact quote from the target document",
      "status": "SUPPORTED | FACTUALLY_INCONSISTENT | UNVERIFIED",
      "explanation": "Clear explanation citing the authoritative source or established domain facts.",
      "source_url": "URL from AUTHORITATIVE SOURCES or null",
      "source_name": "Name of source or null"
    }}
  ]
}}

TARGET DOCUMENT TITLE: {title}
TARGET DOCUMENT TEXT:
{doc_text}

OTHER UPLOADED DOCUMENTS (for cross-document consistency):
{other_docs}

AUTHORITATIVE SOURCES (ranked Tier 1 Institutional -> Tier 2 Reference):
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


def _parse_fact_check_json(raw_text: str) -> Dict[str, Any]:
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
        if re.fullmatch(r"(?:19|20)\d{2}", raw_num):
            continue
        if m not in nums:
            nums.append(m)
    return nums


def _extract_years(sentence: str) -> set[str]:
    return set(re.findall(r"\b(?:19|20)\d{2}\b", sentence))


def detect_local_internal_conflicts(doc_text: str) -> List[FactCheckClaimItem]:
    """Deterministic fallback scanner for conflicting numbers on overlapping subjects."""
    sentences = _extract_sentences(doc_text)[:500]
    conflicts: List[FactCheckClaimItem] = []
    seen_pairs = set()

    for i in range(len(sentences)):
        s1 = sentences[i]
        tok1 = _content_tokens(s1)
        nums1 = _extract_non_year_numbers(s1)
        yrs1 = _extract_years(s1)
        if not nums1 or len(tok1) < 2:
            continue

        for j in range(i + 1, len(sentences)):
            s2 = sentences[j]
            tok2 = _content_tokens(s2)
            nums2 = _extract_non_year_numbers(s2)
            yrs2 = _extract_years(s2)
            if not nums2:
                continue

            overlap = tok1 & tok2
            if len(overlap) < 2:
                continue

            # If both sentences explicitly mention different years, skip (likely evolution over time)
            if yrs1 and yrs2 and not (yrs1 & yrs2):
                continue

            if set(nums1) != set(nums2):
                pair_key = (s1[:80], s2[:80])
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                conflicts.append(
                    FactCheckClaimItem(
                        claim=f"Conflicting figures ({', '.join(nums1)} vs {', '.join(nums2)}) for shared topic ({', '.join(sorted(overlap)[:3])})",
                        quote=f"{s1} | {s2}"[:240],
                        status=FactCheckStatus.INTERNAL_CONFLICT,
                        explanation=(
                            f"Local consistency check found differing values ({', '.join(nums1)} vs {', '.join(nums2)}) "
                            f"within the same context."
                        ),
                    )
                )
    return conflicts


class DocumentFactChecker:
    def __init__(self, db: DatabaseEngine, router: Optional[MultiProviderAIRouter] = None) -> None:
        self.db = db
        self.router = router or MultiProviderAIRouter()

    def _parse_claim_list(
        self,
        raw_list: List[Dict[str, Any]],
        default_status: FactCheckStatus,
        source_map: Dict[str, AuthoritativeSource],
    ) -> List[FactCheckClaimItem]:
        parsed: List[FactCheckClaimItem] = []
        for raw_item in raw_list:
            raw_status = str(raw_item.get("status", default_status.value)).upper().strip()
            try:
                status = FactCheckStatus(raw_status)
            except ValueError:
                status = default_status

            url = raw_item.get("source_url") or None
            matched_src = source_map.get(url) if url else None
            parsed.append(
                FactCheckClaimItem(
                    claim=str(raw_item.get("claim", "")).strip() or "Unnamed claim",
                    quote=str(raw_item.get("quote", "")).strip(),
                    status=status,
                    explanation=str(raw_item.get("explanation", "")).strip(),
                    source_url=url,
                    source_name=raw_item.get("source_name") or (matched_src.source_name if matched_src else None),
                    authority_tier=matched_src.authority_tier if matched_src else None,
                )
            )
        return parsed

    def _build_no_ai_fallback_report(
        self,
        doc_id: str,
        raw_text: str,
        domain: DocumentDomain,
        sources: List[AuthoritativeSource],
        reason: str,
    ) -> FactCheckReport:
        internal_conflicts = detect_local_internal_conflicts(raw_text)
        factual_checks: List[FactCheckClaimItem] = []

        for src in sources:
            factual_checks.append(
                FactCheckClaimItem(
                    claim=f"Reference retrieved from {src.source_name}: {src.title}",
                    quote="",
                    status=FactCheckStatus.UNVERIFIED,
                    explanation=src.extract,
                    source_url=src.url,
                    source_name=src.source_name,
                    authority_tier=src.authority_tier,
                )
            )

        if not factual_checks:
            factual_checks.append(
                FactCheckClaimItem(
                    claim="External verification unavailable without AI keys or network reachability",
                    quote="",
                    status=FactCheckStatus.UNVERIFIED,
                    explanation="Add a working Gemini, Groq, or OpenRouter key in API Keys (or check internet access) for full claim verification.",
                )
            )

        summary = (
            f"Reference Fallback Mode ({domain.value}): {len(internal_conflicts)} potential internal "
            f"numerical conflict(s) detected locally and {len(sources)} external reference(s) retrieved."
        )

        wiki_compat = [
            {"title": s.title, "url": s.url, "extract": s.extract}
            for s in sources
            if s.source_name == "Wikipedia"
        ]

        return FactCheckReport(
            document_id=doc_id,
            summary=summary,
            provider_used="reference-fallback (no AI)",
            domain_detected=domain.value,
            mode="fallback_no_ai",
            status_note=reason,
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

        capped_text = raw_text[:100000]
        window_size = 20000
        windows: List[str] = []
        pos = 0
        while pos < len(capped_text):
            end = min(pos + window_size, len(capped_text))
            if end < len(capped_text):
                split_at = max(capped_text.rfind("\n\n", pos, end), capped_text.rfind(". ", pos, end))
                if split_at > pos + (window_size // 2):
                    end = split_at + 1
            windows.append(capped_text[pos:end].strip())
            pos = end
        if not windows:
            windows = [capped_text]

        other_docs = await self.db.get_other_documents_context(exclude_doc_id=doc_id, limit=4)
        other_docs_str = (
            "\n\n".join(f"[{d['title']}]\n{d['excerpt']}" for d in other_docs)
            if other_docs
            else "(None)"
        )

        domain, sources = await gather_authoritative_sources(title, capped_text[:12000], max_sources=6)
        source_map = {s.url: s for s in sources}

        sources_str = (
            "\n\n".join(
                f"[{s.authority_tier} | {s.source_name}] {s.title} ({s.url}): {s.extract}"
                for s in sources
            )
            if sources
            else "(Offline or no external institutional/reference records retrieved)"
        )

        all_internal: List[FactCheckClaimItem] = []
        all_factual: List[FactCheckClaimItem] = []
        summaries: List[str] = []
        provider_used = ""
        last_error: Optional[Exception] = None

        for idx, win_text in enumerate(windows, start=1):
            win_label = f"{title} (Part {idx}/{len(windows)})" if len(windows) > 1 else title
            prompt = FACT_CHECK_PROMPT.format(
                domain=domain.value,
                title=win_label,
                doc_text=win_text,
                other_docs=other_docs_str,
                sources_context=sources_str,
            )
            try:
                raw_ai_output, used = await self.router.generate(prompt, ui_keys=ui_keys)
                parsed = _parse_fact_check_json(raw_ai_output)
                provider_used = used
            except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError) as exc:
                last_error = exc
                if idx == 1:
                    break
                continue

            s_part = str(parsed.get("summary") or "").strip()
            if s_part:
                summaries.append(s_part)

            raw_internal = parsed.get("internal_conflicts")
            raw_factual = parsed.get("factual_checks")
            if raw_internal is None and raw_factual is None and parsed.get("items"):
                all_legacy = self._parse_claim_list(
                    parsed.get("items") or [], FactCheckStatus.UNVERIFIED, source_map
                )
                all_internal.extend(i for i in all_legacy if i.status == FactCheckStatus.INTERNAL_CONFLICT)
                all_factual.extend(i for i in all_legacy if i.status != FactCheckStatus.INTERNAL_CONFLICT)
            else:
                all_internal.extend(
                    self._parse_claim_list(raw_internal or [], FactCheckStatus.INTERNAL_CONFLICT, source_map)
                )
                all_factual.extend(
                    self._parse_claim_list(raw_factual or [], FactCheckStatus.UNVERIFIED, source_map)
                )

        if not provider_used:
            report = self._build_no_ai_fallback_report(
                doc_id=doc_id,
                raw_text=raw_text,
                domain=domain,
                sources=sources,
                reason=str(last_error or "No AI response"),
            )
            await self.db.save_fact_check(report)
            return report

        # Deduplicate across windows by normalized claim text
        def _dedup(items: List[FactCheckClaimItem]) -> List[FactCheckClaimItem]:
            seen = set()
            out: List[FactCheckClaimItem] = []
            for item in items:
                key = item.claim.lower().strip()
                if key not in seen:
                    seen.add(key)
                    out.append(item)
            return out

        internal_conflicts = _dedup(all_internal)
        factual_checks = _dedup(all_factual)
        summary = " ".join(summaries) if summaries else "Fact-check completed."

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
            internal_conflicts=internal_conflicts,
            factual_checks=factual_checks,
            items=[*internal_conflicts, *factual_checks],
            sources=sources,
            wikipedia_sources=wiki_compat,
        )
        await self.db.save_fact_check(report)
        return report
