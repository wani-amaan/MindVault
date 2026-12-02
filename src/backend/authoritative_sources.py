"""
authoritative_sources.py - Domain-Prioritized Authoritative Reference Fetcher
Classifies document domain (Law/Politics, Engineering/Science, Medicine/Health, General)
and queries public institutional/scholarly APIs (PubMed, OpenAlex, arXiv, official domains)
ahead of general encyclopedia references (Wikipedia). Excludes social media and video sites.
"""
from __future__ import annotations

import asyncio
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import List, Tuple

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
    "openalex.org",
    "ieee.org",
    "acm.org",
    "nature.com",
    "science.org",
    "nist.gov",
    "nasa.gov",
    "nejm.org",
    "thelancet.com",
    "bmj.com",
)

DOMAIN_KEYWORDS = {
    DocumentDomain.LAW_POLITICS: (
        "parliament", "supreme court", "constitution", "statute", "legislation",
        "president", "prime minister", "judiciary", "amendment", "treaty",
        "bill", "act", "election", "senate", "court", "verdict", "law", "policy",
    ),
    DocumentDomain.MEDICINE_HEALTH: (
        "clinical", "patient", "disease", "diagnosis", "therapy", "vaccine",
        "medicine", "medical", "symptom", "drug", "dosage", "hospital",
        "cancer", "diabetes", "infection", "cardiac", "virus", "who", "nih",
    ),
    DocumentDomain.ENGINEERING_SCIENCE: (
        "algorithm", "neural", "quantum", "thermodynamics", "semiconductor",
        "voltage", "circuit", "software", "architecture", "compiler", "protocol",
        "physics", "chemistry", "engineering", "benchmark", "latency", "ieee",
        "boiling", "freezing", "celsius", "kelvin", "newton",
    ),
}


def detect_document_domain(title: str, text: str) -> DocumentDomain:
    sample = f"{title} {text[:4000]}".lower()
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


def classify_url_tier(url: str) -> str:
    lowered = (url or "").lower()
    if any(marker in lowered for marker in TIER_1_DOMAIN_MARKERS):
        return "TIER_1_INSTITUTIONAL"
    return "TIER_2_REFERENCE"


def extract_search_queries(title: str, text: str, limit: int = 3) -> List[str]:
    queries: List[str] = []
    clean_title = re.sub(r"\.[a-zA-Z0-9]+$", "", (title or "")).strip()
    if clean_title and len(clean_title) >= 3:
        queries.append(clean_title)

    matches = re.findall(r"\b([A-Z][a-zA-Z0-9-]+(?:\s+[A-Z][a-zA-Z0-9-]+){0,2})\b", text[:4000])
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

    if not queries and text.strip():
        words = re.findall(r"[A-Za-z]{4,}", text[:1000])
        if words:
            queries.append(" ".join(words[:5]))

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
            journal = (item.get("fulljournalname") or item.get("source") or "PubMed").strip()
            pubdate = (item.get("pubdate") or "").strip()
            if title:
                out.append(
                    AuthoritativeSource(
                        title=title,
                        url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                        extract=f"Indexed in PubMed ({journal}, {pubdate}).",
                        source_name="PubMed (NCBI)",
                        authority_tier="TIER_1_INSTITUTIONAL",
                    )
                )
    except Exception:
        pass
    return out


async def fetch_openalex(client: httpx.AsyncClient, query: str) -> List[AuthoritativeSource]:
    out: List[AuthoritativeSource] = []
    try:
        resp = await client.get(
            "https://api.openalex.org/works",
            params={"search": query, "per-page": 2},
        )
        if resp.status_code != 200:
            return out
        for work in resp.json().get("results", []):
            title = (work.get("title") or "").strip()
            year = work.get("publication_year") or ""
            url = work.get("doi") or work.get("id") or ""
            venue = (
                (work.get("primary_location") or {}).get("source") or {}
            ).get("display_name") or "Scholarly Work"
            if title and url and not is_blocked_url(url):
                out.append(
                    AuthoritativeSource(
                        title=title,
                        url=url,
                        extract=f"Academic publication via {venue} ({year}).",
                        source_name="OpenAlex",
                        authority_tier="TIER_1_INSTITUTIONAL",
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
            summary = re.sub(r"\s+", " ", summary)[:350]
            if title and link:
                out.append(
                    AuthoritativeSource(
                        title=title,
                        url=link,
                        extract=summary,
                        source_name="arXiv",
                        authority_tier="TIER_1_INSTITUTIONAL",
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
        domain_hint = " official government supreme court parliament"
    elif domain == DocumentDomain.MEDICINE_HEALTH:
        domain_hint = " NIH WHO medical"
    elif domain == DocumentDomain.ENGINEERING_SCIENCE:
        domain_hint = " IEEE NIST science"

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
                    authority_tier=classify_url_tier(abs_url),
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
                        authority_tier="TIER_2_REFERENCE",
                    )
                )
    except Exception:
        pass
    return out


async def gather_authoritative_sources(
    title: str, text: str, max_sources: int = 6
) -> Tuple[DocumentDomain, List[AuthoritativeSource]]:
    domain = detect_document_domain(title, text)
    queries = extract_search_queries(title, text, limit=3)
    if not queries:
        return domain, []

    primary_query = queries[0]
    collected: List[AuthoritativeSource] = []

    async with httpx.AsyncClient(timeout=5.0, headers={"User-Agent": USER_AGENT}) as client:
        tasks = []
        if domain == DocumentDomain.MEDICINE_HEALTH:
            tasks.append(fetch_pubmed(client, primary_query))
            tasks.append(fetch_ddg_reference(client, primary_query, domain))
        elif domain == DocumentDomain.ENGINEERING_SCIENCE:
            tasks.append(fetch_openalex(client, primary_query))
            tasks.append(fetch_arxiv(client, primary_query))
            tasks.append(fetch_ddg_reference(client, primary_query, domain))
        elif domain == DocumentDomain.LAW_POLITICS:
            tasks.append(fetch_ddg_reference(client, primary_query, domain))
        else:
            tasks.append(fetch_ddg_reference(client, primary_query, domain))
            tasks.append(fetch_openalex(client, primary_query))

        for entity in queries:
            tasks.append(fetch_wikipedia(client, entity))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        for res in results:
            if isinstance(res, list):
                collected.extend(res)

    # Filter blocked URLs, deduplicate by URL, and rank Tier 1 ahead of Tier 2
    seen_urls = set()
    unique: List[AuthoritativeSource] = []
    for src in collected:
        if not src.url or is_blocked_url(src.url) or src.url in seen_urls:
            continue
        seen_urls.add(src.url)
        unique.append(src)

    unique.sort(key=lambda s: (0 if s.authority_tier == "TIER_1_INSTITUTIONAL" else 1))
    return domain, unique[:max_sources]
