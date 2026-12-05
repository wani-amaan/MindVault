"""
authoritative_sources.py - Multi-Topic Authoritative Reference Retrieval & Evaluation
Queries OpenAlex (with abstract reconstruction & underlying venue evaluation),
Crossref, PubMed, arXiv, DuckDuckGo, and Wikipedia across distinct document topics.
Excludes social media and video sites, and separates discovery platforms from authorities.
"""
from __future__ import annotations

import asyncio
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx

from src.backend.models import AuthoritativeSource, DocumentDomain

USER_AGENT = "MindVault/1.0"

BLOCKED_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "x.com",
    "twitter.com",
    "reddit.com",
    "quora.com",
    "pinterest.com",
    "blogspot.com",
)

TIER_1_DOMAIN_MARKERS = (
    ".gov",
    ".gov.in",
    ".nic.in",
    ".edu",
    ".ac.",
    ".mil",
    "supremecourt",
    "parliament",
    "sansad.in",
    "congress.gov",
    "legislation.gov.uk",
    "un.org",
    "icj-cij.org",
    "who.int",
    "nih.gov",
    "cdc.gov",
    "fda.gov",
    "ncbi.nlm.nih.gov",
    "pubmed",
    "arxiv.org",
    "ieee.org",
    "acm.org",
    "nature.com",
    "science.org",
    "nist.gov",
    "nasa.gov",
    "nejm.org",
    "thelancet.com",
    "bmj.com",
    "annualreviews.org",
    "nber.org",
)

DOMAIN_KEYWORDS = {
    DocumentDomain.LAW_POLITICS: (
        "parliament", "supreme court", "constitution", "statute", "legislation",
        "president", "prime minister", "judiciary", "amendment", "treaty",
        "bill", "act", "election", "senate", "court", "verdict", "law", "policy",
        "league of nations", "united nations", "federation",
    ),
    DocumentDomain.MEDICINE_HEALTH: (
        "clinical", "patient", "disease", "diagnosis", "therapy", "vaccine",
        "medicine", "medical", "symptom", "drug", "dosage", "hospital",
        "cancer", "diabetes", "infection", "cardiac", "virus", "genome", "dna",
    ),
    DocumentDomain.ENGINEERING_SCIENCE: (
        "algorithm", "neural", "quantum", "thermodynamics", "semiconductor",
        "voltage", "circuit", "software", "architecture", "compiler", "protocol",
        "physics", "chemistry", "engineering", "benchmark", "latency", "ieee",
        "solar", "nuclear", "electricity", "co2", "climate", "railway", "coal",
    ),
}


def detect_document_domain(title: str, text: str) -> DocumentDomain:
    sample = f"{title} {text[:6000]}".lower()
    best_domain = DocumentDomain.GENERAL
    best_hits = 0
    for domain, keywords in DOMAIN_KEYWORDS.items():
        hits = sum(1 for kw in keywords if re.search(rf"\b{re.escape(kw)}\b", sample))
        if hits > best_hits:
            best_hits = hits
            best_domain = domain
    return best_domain if best_hits >= 1 else DocumentDomain.GENERAL


def is_blocked_url(url: str) -> bool:
    lowered = (url or "").lower()
    return any(dom in lowered for dom in BLOCKED_DOMAINS)


def classify_url_tier(url: str, venue_type: str = "") -> str:
    lowered = (url or "").lower()
    if venue_type == "journal" or any(marker in lowered for marker in TIER_1_DOMAIN_MARKERS):
        return "TIER_1_INSTITUTIONAL"
    if "wikipedia.org" in lowered:
        return "TIER_2_REFERENCE"
    return "TIER_2_REFERENCE"


def _reconstruct_openalex_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    pos_map: Dict[int, str] = {}
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int):
                pos_map[pos] = word
    if not pos_map:
        return ""
    ordered = [pos_map[k] for k in sorted(pos_map)]
    return " ".join(ordered)[:550]


def extract_search_queries(title: str, text: str, limit: int = 16) -> List[str]:
    """Extracts diverse topic/entity queries across the document when no claim queries exist."""
    queries: List[str] = []
    # Prefer section headings first (skip generic hypothesis titles)
    for line in text.splitlines():
        s = line.strip().lstrip("#").strip()
        if 4 <= len(s) <= 80 and len(s.split()) <= 8 and not s.endswith("."):
            if s not in queries:
                queries.append(s)
        if len(queries) >= limit:
            return queries

    matches = re.findall(r"\b([A-Z][a-zA-Z0-9-]+(?:\s+[A-Z][a-zA-Z0-9-]+){0,2})\b", text[:8000])
    stop = {
        "The", "This", "That", "These", "Those", "There", "However",
        "In", "On", "At", "For", "And", "But", "Also", "Page", "Section",
    }
    for m in matches:
        clean = m.strip()
        if clean not in stop and len(clean) >= 3 and clean not in queries:
            queries.append(clean)
        if len(queries) >= limit:
            break

    if not queries and title:
        clean_title = re.sub(r"\.[a-zA-Z0-9]+$", "", title).strip()
        if clean_title:
            queries.append(clean_title)
    return queries[:limit]


async def fetch_pubmed(client: httpx.AsyncClient, query: str) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
    try:
        search_resp = await client.get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            params={"db": "pubmed", "term": query, "retmode": "json", "retmax": 2},
        )
        if search_resp.status_code != 200:
            return out
        ids = search_resp.json().get("esearchresult", {}).get("idlist", [])
        if not ids:
            return out

        sum_resp = await client.get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
            params={"db": "pubmed", "id": ",".join(ids), "retmode": "json"},
        )
        if sum_resp.status_code != 200:
            return out
        result = sum_resp.json().get("result", {})
        for pmid in ids:
            item = result.get(pmid)
            if not isinstance(item, dict):
                continue
            title = (item.get("title") or "").strip()
            journal = (item.get("fulljournalname") or item.get("source") or "Medical Journal").strip()
            pubdate = (item.get("pubdate") or "").strip()
            year_match = re.search(r"\b(19|20)\d{2}\b", pubdate)
            pub_year = int(year_match.group(0)) if year_match else None
            if title:
                out.append(
                    AuthoritativeSource(
                        title=title,
                        url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                        extract=f"Peer-reviewed article in {journal} ({pubdate}).",
                        source_name=journal,
                        discovery_platform="PubMed (NCBI)",
                        publication_year=pub_year,
                        authority_tier="TIER_1_INSTITUTIONAL",
                        evaluation_status="EVALUATED",
                    )
                )
    except Exception:
        pass
    return out


async def fetch_openalex(client: httpx.AsyncClient, query: str, per_page: int = 3) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
    try:
        resp = await client.get(
            "https://api.openalex.org/works",
            params={"search": query, "per-page": per_page},
        )
        if resp.status_code != 200:
            return out
        for work in resp.json().get("results", []):
            title = (work.get("title") or "").strip()
            year = work.get("publication_year")
            url = work.get("doi") or work.get("id") or ""
            source_obj = (work.get("primary_location") or {}).get("source") or {}
            venue = (source_obj.get("display_name") or "").strip()
            venue_type = (source_obj.get("type") or "").lower()
            cited_by = work.get("cited_by_count") or 0
            abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))

            if not title or not url or is_blocked_url(url):
                continue

            # Evaluate the underlying publication rather than treating OpenAlex itself as authority
            if venue:
                source_label = venue
                tier = "TIER_1_INSTITUTIONAL" if (venue_type == "journal" or cited_by >= 10) else "TIER_2_REFERENCE"
            else:
                source_label = "Unindexed Repository Record"
                tier = "TIER_3_INDEX"

            extract_text = abstract if abstract else f"Published in {source_label} ({year or 'n.d.'}; citations: {cited_by})."
            eval_status = "EVALUATED" if abstract or venue else "DISCOVERED"

            out.append(
                AuthoritativeSource(
                    title=title,
                    url=url,
                    extract=extract_text,
                    source_name=source_label,
                    discovery_platform="OpenAlex",
                    publication_year=year if isinstance(year, int) else None,
                    authority_tier=tier,
                    evaluation_status=eval_status,
                )
            )
    except Exception:
        pass
    return out


async def fetch_crossref(client: httpx.AsyncClient, query: str, rows: int = 2) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
    try:
        resp = await client.get(
            "https://api.crossref.org/works",
            params={"query": query, "rows": rows},
        )
        if resp.status_code != 200:
            return out
        for item in resp.json().get("message", {}).get("items", []):
            titles = item.get("title") or []
            title = (titles[0] if titles else "").strip()
            url = (item.get("URL") or "").strip()
            containers = item.get("container-title") or []
            venue = (containers[0] if containers else item.get("publisher") or "").strip()
            abstract = re.sub(r"<[^>]+>", " ", item.get("abstract") or "").strip()
            abstract = re.sub(r"\s+", " ", abstract)[:450]
            date_parts = ((item.get("issued") or {}).get("date-parts") or [[]])[0]
            pub_year = date_parts[0] if date_parts and isinstance(date_parts[0], int) else None

            if not title or not url or is_blocked_url(url):
                continue

            tier = "TIER_1_INSTITUTIONAL" if containers else "TIER_2_REFERENCE"
            out.append(
                AuthoritativeSource(
                    title=title,
                    url=url,
                    extract=abstract or f"DOI record published by {venue or 'Academic Publisher'} ({pub_year or 'n.d.'}).",
                    source_name=venue or "Academic Publisher",
                    discovery_platform="Crossref",
                    publication_year=pub_year,
                    authority_tier=tier,
                    evaluation_status="EVALUATED" if abstract or venue else "DISCOVERED",
                )
            )
    except Exception:
        pass
    return out


async def fetch_arxiv(client: httpx.AsyncClient, query: str) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
    try:
        resp = await client.get(
            "https://export.arxiv.org/api/query",
            params={"search_query": f"all:{query}", "start": 0, "max_results": 2},
        )
        if resp.status_code != 200:
            return out
        root = ET.fromstring(resp.text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("atom:entry", ns):
            title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
            summary = (entry.findtext("atom:summary", default="", namespaces=ns) or "").strip()
            link = (entry.findtext("atom:id", default="", namespaces=ns) or "").strip()
            title = re.sub(r"\s+", " ", title)
            summary = re.sub(r"\s+", " ", summary)[:400]
            if title and link:
                out.append(
                    AuthoritativeSource(
                        title=title,
                        url=link,
                        extract=summary,
                        source_name="arXiv Preprint",
                        discovery_platform="arXiv",
                        authority_tier="TIER_1_INSTITUTIONAL",
                        evaluation_status="EVALUATED",
                    )
                )
    except Exception:
        pass
    return out


async def fetch_ddg_reference(
    client: httpx.AsyncClient, query: str, domain: DocumentDomain
) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
    domain_hint = ""
    if domain == DocumentDomain.LAW_POLITICS:
        domain_hint = " official government parliament court"
    elif domain == DocumentDomain.MEDICINE_HEALTH:
        domain_hint = " NIH WHO"
    elif domain == DocumentDomain.ENGINEERING_SCIENCE:
        domain_hint = " IEEE NIST"

    try:
        resp = await client.get(
            "https://api.duckduckgo.com/",
            params={
                "q": f"{query}{domain_hint}",
                "format": "json",
                "no_html": 1,
                "skip_disambig": 1,
            },
        )
        if resp.status_code != 200:
            return out
        data = resp.json()
        abstract = (data.get("AbstractText") or "").strip()
        abs_url = (data.get("AbstractURL") or "").strip()
        heading = (data.get("Heading") or query).strip()
        abs_src = (data.get("AbstractSource") or "Reference").strip()
        if abstract and abs_url and not is_blocked_url(abs_url):
            out.append(
                AuthoritativeSource(
                    title=heading,
                    url=abs_url,
                    extract=abstract[:500],
                    source_name=abs_src,
                    discovery_platform="DuckDuckGo",
                    authority_tier=classify_url_tier(abs_url),
                    evaluation_status="EVALUATED",
                )
            )
    except Exception:
        pass
    return out


async def fetch_wikipedia(client: httpx.AsyncClient, entity: str) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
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
                out.append(
                    AuthoritativeSource(
                        title=data.get("title", entity),
                        url=page_url,
                        extract=extract[:550],
                        source_name="Wikipedia",
                        discovery_platform="Wikipedia REST",
                        authority_tier="TIER_2_REFERENCE",
                        evaluation_status="EVALUATED",
                    )
                )
    except Exception:
        pass
    return out


async def gather_sources_for_topics(
    title: str,
    text: str,
    topic_queries: Optional[Sequence[str]] = None,
    max_sources: int = 16,
) -> Tuple[DocumentDomain, List[AuthoritativeSource], int]:
    """
    Retrieves authoritative sources concurrently across multiple distinct document topics.
    Returns (detected_domain, ranked_sources, raw_discovered_count).
    """
    domain = detect_document_domain(title, text)
    queries = [q.strip() for q in (topic_queries or []) if q and q.strip()]
    if not queries:
        queries = extract_search_queries(title, text, limit=8)
    if not queries:
        return domain, [], 0

    # Deduplicate queries while preserving order
    unique_queries: List[str] = []
    for q in queries:
        if q.lower() not in {u.lower() for u in unique_queries}:
            unique_queries.append(q)
    unique_queries = unique_queries[:16]

    collected: List[AuthoritativeSource] = []
    async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": USER_AGENT}) as client:
        tasks = []
        for idx, q in enumerate(unique_queries):
            tasks.append(fetch_openalex(client, q, per_page=3))
            if idx < 5:
                tasks.append(fetch_crossref(client, q, rows=2))
                tasks.append(fetch_wikipedia(client, q))
            if domain == DocumentDomain.MEDICINE_HEALTH and idx < 4:
                tasks.append(fetch_pubmed(client, q))
            elif domain == DocumentDomain.ENGINEERING_SCIENCE and idx < 3:
                tasks.append(fetch_arxiv(client, q))
            if idx < 2:
                tasks.append(fetch_ddg_reference(client, q, domain))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        for res in results:
            if isinstance(res, list):
                collected.extend(res)

    raw_discovered_count = len(collected)

    seen_keys = set()
    unique: List[AuthoritativeSource] = []
    for src in collected:
        if not src.url or is_blocked_url(src.url):
            continue
        dedup_key = f"{src.url.lower()}|{src.title.lower()[:60]}"
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        unique.append(src)

    tier_rank = {
        "TIER_1_INSTITUTIONAL": 0,
        "TIER_2_REFERENCE": 1,
        "TIER_3_INDEX": 2,
    }
    unique.sort(key=lambda s: tier_rank.get(s.authority_tier, 3))
    return domain, unique[:max_sources], raw_discovered_count


async def gather_authoritative_sources(
    title: str, text: str, max_sources: int = 14
) -> Tuple[DocumentDomain, List[AuthoritativeSource]]:
    """Backward-compatible wrapper returning (domain, sources)."""
    domain, sources, _ = await gather_sources_for_topics(title, text, max_sources=max_sources)
    return domain, sources
