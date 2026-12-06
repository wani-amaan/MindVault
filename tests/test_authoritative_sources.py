"""Unit tests for domain classification, URL filtering, OpenAlex evaluation, and multi-topic retrieval."""
from __future__ import annotations

import httpx
import pytest

import src.backend.authoritative_sources as auth_mod
from src.backend.models import AuthoritativeSource, DocumentDomain


def test_domain_detection() -> None:
    assert (
        auth_mod.detect_document_domain(
            "Constitutional Review",
            "The Supreme Court and Parliament debated the legislation and bill.",
        )
        == DocumentDomain.LAW_POLITICS
    )
    assert (
        auth_mod.detect_document_domain(
            "Clinical Trial",
            "Patient diagnosis, hospital dosage, and medical therapy guidelines.",
        )
        == DocumentDomain.MEDICINE_HEALTH
    )
    assert (
        auth_mod.detect_document_domain(
            "Distributed Systems",
            "Software architecture, compiler latency, and IEEE protocol benchmarks.",
        )
        == DocumentDomain.ENGINEERING_SCIENCE
    )


def test_blocked_domains_and_tier_classification() -> None:
    assert auth_mod.is_blocked_url("https://www.youtube.com/watch?v=123")
    assert auth_mod.is_blocked_url("https://x.com/someone/status/1")
    assert not auth_mod.is_blocked_url("https://www.who.int/news")

    assert auth_mod.classify_url_tier("https://www.supremecourt.gov/opinions") == "TIER_1_INSTITUTIONAL"
    assert auth_mod.classify_url_tier("https://pubmed.ncbi.nlm.nih.gov/12345/") == "TIER_1_INSTITUTIONAL"
    assert auth_mod.classify_url_tier("https://en.wikipedia.org/wiki/Water") == "TIER_2_REFERENCE"


@pytest.mark.asyncio
async def test_openalex_evaluates_underlying_journal_and_reconstructs_abstract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MockClient:
        async def get(self, url: str, params=None):
            req = httpx.Request("GET", url)
            return httpx.Response(
                200,
                request=req,
                json={
                    "results": [
                        {
                            "title": "Atmospheric Carbon Dioxide History",
                            "publication_year": 2016,
                            "doi": "https://doi.org/10.1146/annurev-resource-100815-095343",
                            "cited_by_count": 42,
                            "primary_location": {
                                "source": {
                                    "display_name": "Annual Review of Resource Economics",
                                    "type": "journal",
                                }
                            },
                            "abstract_inverted_index": {
                                "Preindustrial": [0],
                                "CO2": [1],
                                "concentrations": [2],
                                "averaged": [3],
                                "280": [4],
                                "ppm.": [5],
                            },
                        },
                        {
                            "title": "Unvetted Repository Note",
                            "publication_year": 2020,
                            "doi": "https://openalex.org/W999",
                            "cited_by_count": 0,
                            "primary_location": {"source": None},
                            "abstract_inverted_index": None,
                        },
                    ]
                },
            )

    sources = await auth_mod.fetch_openalex(MockClient(), "atmospheric CO2")
    assert len(sources) == 2
    assert sources[0].source_name == "Annual Review of Resource Economics"
    assert sources[0].discovery_platform == "OpenAlex"
    assert sources[0].authority_tier == "TIER_1_INSTITUTIONAL"
    assert "Preindustrial CO2 concentrations averaged 280 ppm." in sources[0].extract

    # Unindexed repository without journal metadata must NOT be treated as Tier 1 authority
    assert sources[1].authority_tier == "TIER_3_INDEX"
    assert sources[1].evaluation_status == "REJECTED_LOW_RELEVANCE"


@pytest.mark.asyncio
async def test_gather_ranks_institutional_ahead_of_wikipedia_and_blocks_social(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def mock_pubmed(client, query):
        return [
            AuthoritativeSource(
                title="Medical Paper",
                url="https://pubmed.ncbi.nlm.nih.gov/999/",
                extract="Peer-reviewed clinical abstract.",
                source_name="New England Journal of Medicine",
                discovery_platform="PubMed (NCBI)",
                authority_tier="TIER_1_INSTITUTIONAL",
            )
        ]

    async def mock_empty(client, *args, **kwargs):
        return []

    async def mock_ddg(client, query, domain):
        return [
            AuthoritativeSource(
                title="Video",
                url="https://www.youtube.com/watch?v=abc",
                extract="Should be filtered out.",
                source_name="YouTube",
                authority_tier="TIER_2_REFERENCE",
            )
        ]

    async def mock_wiki(client, entity):
        return [
            AuthoritativeSource(
                title="Clinical Trial",
                url="https://en.wikipedia.org/wiki/Clinical_trial",
                extract="Encyclopedia summary.",
                source_name="Wikipedia",
                discovery_platform="Wikipedia REST",
                authority_tier="TIER_2_REFERENCE",
            )
        ]

    monkeypatch.setattr(auth_mod, "fetch_pubmed", mock_pubmed)
    monkeypatch.setattr(auth_mod, "fetch_openalex", mock_empty)
    monkeypatch.setattr(auth_mod, "fetch_crossref", mock_empty)
    monkeypatch.setattr(auth_mod, "fetch_ddg_reference", mock_ddg)
    monkeypatch.setattr(auth_mod, "fetch_wikipedia", mock_wiki)

    domain, sources = await auth_mod.gather_authoritative_sources(
        "Clinical Trial",
        "A clinical study on patient diagnosis and medical therapy.",
    )
    assert domain == DocumentDomain.MEDICINE_HEALTH
    assert all("youtube.com" not in s.url for s in sources)
    assert sources[0].authority_tier == "TIER_1_INSTITUTIONAL"
    assert sources[0].source_name == "New England Journal of Medicine"
    assert any(s.source_name == "Wikipedia" for s in sources)
