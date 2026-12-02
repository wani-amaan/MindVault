"""Unit tests for domain classification, URL filtering, and source tier ranking."""
from __future__ import annotations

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
async def test_gather_ranks_institutional_ahead_of_wikipedia_and_blocks_social(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def mock_pubmed(client, query):
        return [
            AuthoritativeSource(
                title="Medical Paper",
                url="https://pubmed.ncbi.nlm.nih.gov/999/",
                extract="Peer-reviewed clinical abstract.",
                source_name="PubMed (NCBI)",
                authority_tier="TIER_1_INSTITUTIONAL",
            )
        ]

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
                authority_tier="TIER_2_REFERENCE",
            )
        ]

    monkeypatch.setattr(auth_mod, "fetch_pubmed", mock_pubmed)
    monkeypatch.setattr(auth_mod, "fetch_ddg_reference", mock_ddg)
    monkeypatch.setattr(auth_mod, "fetch_wikipedia", mock_wiki)

    domain, sources = await auth_mod.gather_authoritative_sources(
        "Clinical Trial",
        "A clinical study on patient diagnosis and medical therapy.",
    )
    assert domain == DocumentDomain.MEDICINE_HEALTH
    assert all("youtube.com" not in s.url for s in sources)
    assert sources[0].authority_tier == "TIER_1_INSTITUTIONAL"
    assert sources[0].source_name == "PubMed (NCBI)"
    assert any(s.source_name == "Wikipedia" for s in sources)
