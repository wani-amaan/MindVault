"""
fact_checker.py - AI Document Fact-Checker & Inconsistency Flagger
Extracts claims, detects internal/cross-document conflicts, cross-checks Wikipedia,
and saves reports in SQLite.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional

import httpx

from src.backend.ai_router import MultiProviderAIRouter
from src.backend.database import DatabaseEngine
from src.backend.models import (
    FactCheckClaimItem,
    FactCheckReport,
    FactCheckStatus,
    ProviderKeys,
)

WIKI_USER_AGENT = "MindVault/1.0"

FACT_CHECK_PROMPT = """You are a careful, honest document fact-checker and inconsistency detector.

Analyze the TARGET DOCUMENT below. Also check if anything in it contradicts the OTHER UPLOADED DOCUMENTS or the WIKIPEDIA CONTEXT provided.

Return ONLY valid JSON (no markdown fences if possible, or a single ```json block) with this exact structure:
{{
  "summary": "Brief 1-3 sentence overall assessment of factual accuracy and internal consistency.",
  "items": [
    {{
      "claim": "Concise statement of the factual claim",
      "quote": "Short exact quote from the target document",
      "status": "SUPPORTED | FACTUALLY_INCONSISTENT | INTERNAL_CONFLICT | UNVERIFIED",
      "explanation": "Clear, specific reason why it is supported, inaccurate, or conflicting (cite contradicting numbers/dates or Wikipedia context if relevant).",
      "source_url": "Optional Wikipedia URL from the provided context or null"
    }}
  ]
}}

Rules:
- Status MUST be one of: SUPPORTED, FACTUALLY_INCONSISTENT, INTERNAL_CONFLICT, UNVERIFIED.
- Use INTERNAL_CONFLICT when numbers, dates, or statements contradict each other inside the document or against OTHER UPLOADED DOCUMENTS.
- Use FACTUALLY_INCONSISTENT when a claim is demonstrably false against established facts or Wikipedia context.
- Extract 3 to 10 key claims depending on document length.

TARGET DOCUMENT TITLE: {title}
TARGET DOCUMENT TEXT:
{doc_text}

OTHER UPLOADED DOCUMENTS (for cross-document consistency):
{other_docs}

WIKIPEDIA CONTEXT (online reference):
{wiki_context}
"""


def _extract_candidate_entities(text: str, title: str, limit: int = 3) -> List[str]:
    """Extracts up to `limit` capitalized entity/topic phrases for Wikipedia lookup."""
    candidates: List[str] = []
    # Check capitalized multi-word or single proper nouns (skip sentence starters when possible)
    matches = re.findall(r"\b([A-Z][a-zA-Z0-9-]+(?:\s+[A-Z][a-zA-Z0-9-]+){0,2})\b", text)
    stop = {"The", "This", "That", "These", "Those", "There", "However", "In", "On", "At", "For", "And", "But"}
    for m in matches:
        clean = m.strip()
        if clean not in stop and len(clean) >= 3 and clean not in candidates:
            candidates.append(clean)
        if len(candidates) >= limit:
            break
    if not candidates and title:
        clean_title = re.sub(r"\.[a-zA-Z0-9]+$", "", title).strip()
        if clean_title:
            candidates.append(clean_title)
    return candidates[:limit]


async def fetch_wikipedia_context(entities: List[str]) -> List[Dict[str, str]]:
    """Fetches concise Wikipedia summaries asynchronously; degrades gracefully offline."""
    results: List[Dict[str, str]] = []
    if not entities:
        return results

    headers = {"User-Agent": WIKI_USER_AGENT}
    async with httpx.AsyncClient(timeout=4.0, headers=headers) as client:
        for entity in entities:
            slug = urllib.parse.quote(entity.replace(" ", "_"))
            url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"
            try:
                resp = await client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    extract = (data.get("extract") or "").strip()
                    if extract:
                        page_url = (
                            data.get("content_urls", {}).get("desktop", {}).get("page")
                            or f"https://en.wikipedia.org/wiki/{slug}"
                        )
                        results.append(
                            {
                                "title": data.get("title", entity),
                                "url": page_url,
                                "extract": extract[:600],
                            }
                        )
            except Exception:
                continue
    return results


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


class DocumentFactChecker:
    def __init__(self, db: DatabaseEngine, router: Optional[MultiProviderAIRouter] = None) -> None:
        self.db = db
        self.router = router or MultiProviderAIRouter()

    async def run_fact_check(
        self, doc: Dict[str, Any], ui_keys: Optional[ProviderKeys] = None
    ) -> FactCheckReport:
        doc_id = doc["id"]
        title = doc["title"]
        raw_text = doc["raw_text"]

        # Cap document text sent to prompt to fit comfortably in free-tier context windows
        doc_excerpt = raw_text[:12000]
        other_docs = await self.db.get_other_documents_context(exclude_doc_id=doc_id, limit=4)
        other_docs_str = (
            "\n\n".join(f"[{d['title']}]\n{d['excerpt']}" for d in other_docs)
            if other_docs
            else "(None)"
        )

        entities = _extract_candidate_entities(doc_excerpt, title, limit=3)
        wiki_sources = await fetch_wikipedia_context(entities)
        wiki_str = (
            "\n\n".join(f"[{w['title']}] ({w['url']}): {w['extract']}" for w in wiki_sources)
            if wiki_sources
            else "(Offline or no matching Wikipedia summary found)"
        )

        prompt = FACT_CHECK_PROMPT.format(
            title=title,
            doc_text=doc_excerpt,
            other_docs=other_docs_str,
            wiki_context=wiki_str,
        )

        raw_ai_output, provider_used = await self.router.generate(prompt, ui_keys=ui_keys)

        parsed = _parse_fact_check_json(raw_ai_output)
        summary = str(parsed.get("summary") or "Fact-check completed.").strip()
        items: List[FactCheckClaimItem] = []

        for raw_item in parsed.get("items") or []:
            raw_status = str(raw_item.get("status", "UNVERIFIED")).upper().strip()
            try:
                status = FactCheckStatus(raw_status)
            except ValueError:
                status = FactCheckStatus.UNVERIFIED

            items.append(
                FactCheckClaimItem(
                    claim=str(raw_item.get("claim", "")).strip() or "Unnamed claim",
                    quote=str(raw_item.get("quote", "")).strip(),
                    status=status,
                    explanation=str(raw_item.get("explanation", "")).strip(),
                    source_url=raw_item.get("source_url") or None,
                )
            )

        report = FactCheckReport(
            document_id=doc_id,
            summary=summary,
            provider_used=provider_used,
            items=items,
            wikipedia_sources=wiki_sources,
        )
        await self.db.save_fact_check(report)
        return report
