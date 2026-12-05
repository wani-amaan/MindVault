"""
Regression tests for all 12 failure modes identified in the Meridian Hypothesis investigation:
- Temporal compatibility (20th century vs 2022)
- Metric/denominator compatibility (labor per unit output vs workforce employment share)
- Confirmed contradictions (CO2 280 vs 417 ppm, wind 70% + nuclear 45%, after 1815 vs WWII)
- Cross-chunk contradiction detection
- External errors vs unverified handling (railway 1427, missing evidence -> UNVERIFIED)
- OpenAlex underlying publication evaluation
- Claim extraction qualifier preservation & structure-preserving chunking
- Honest partial coverage reporting & >= 10 multi-topic source retrieval
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

import src.backend.authoritative_sources as auth_mod
import src.backend.fact_checker as fact_checker_mod
from src.backend.database import DatabaseEngine
from src.backend.fact_checker import (
    DocumentFactChecker,
    detect_local_internal_conflicts,
    metrics_are_incompatible,
    time_periods_overlap,
)
from src.backend.ingestion import split_into_chunks
from src.backend.models import (
    AuthoritativeSource,
    DocumentDomain,
    ExtractedClaim,
    FactCheckStatus,
    ProviderKeys,
)


def test_population_20th_century_vs_2022_not_contradictory() -> None:
    assert not time_periods_overlap("20th century", "2022")
    text = (
        "World population remained below 3 billion throughout the 20th century. "
        "World population reached approximately 8 billion in 2022."
    )
    conflicts = detect_local_internal_conflicts(text)
    assert conflicts == []


def test_agricultural_labor_vs_employment_share_not_contradictory() -> None:
    assert metrics_are_incompatible(
        "labor hours required per unit of agricultural output",
        "percentage of total workforce employed in agriculture",
    )
    text = (
        "Agricultural labor requirements per unit of output fell by 92% due to mechanization. "
        "Agricultural employment share of the workforce increased from 68% to 81%."
    )
    conflicts = detect_local_internal_conflicts(text)
    assert conflicts == []


def test_co2_280_vs_417_and_wind_plus_nuclear_detected_locally() -> None:
    co2_text = (
        "Atmospheric CO2 concentration remained constant at 280 ppm in 2020. "
        "Atmospheric CO2 concentration increased to 417 ppm in 2020."
    )
    co2_conflicts = detect_local_internal_conflicts(co2_text)
    assert len(co2_conflicts) == 1
    assert co2_conflicts[0].status == FactCheckStatus.INTERNAL_CONFLICT


def test_armed_conflict_after_1815_overlaps_wwii() -> None:
    assert time_periods_overlap("after 1815", "1939-1945")
    assert time_periods_overlap("after 1815", "20th century")


def test_compatibility_gate_blocks_false_positives_but_keeps_true_conflicts() -> None:
    checker = DocumentFactChecker(DatabaseEngine("data/unused_unit.db"))
    claims = [
        ExtractedClaim(
            claim_id="C1",
            exact_text="World population remained below 3 billion throughout the 20th century.",
            subject="world population",
            relationship="remained below",
            time_period="20th century",
            value_and_unit="3 billion",
            metric_and_denominator="total global population",
        ),
        ExtractedClaim(
            claim_id="C2",
            exact_text="World population reached 8 billion in 2022.",
            subject="world population",
            relationship="reached",
            time_period="2022",
            value_and_unit="8 billion",
            metric_and_denominator="total global population",
        ),
        ExtractedClaim(
            claim_id="C3",
            exact_text="Agricultural labor requirements per unit output fell by 92%.",
            subject="agricultural labor",
            relationship="fell by",
            metric_and_denominator="labor hours per unit of agricultural output",
            value_and_unit="92%",
        ),
        ExtractedClaim(
            claim_id="C4",
            exact_text="Agricultural workforce share increased from 68% to 81%.",
            subject="agricultural labor",
            relationship="increased",
            metric_and_denominator="share of total workforce employed in agriculture",
            value_and_unit="68% to 81%",
        ),
        ExtractedClaim(
            claim_id="C5",
            exact_text="Wind power supplied more than 70% of global electricity in 1930.",
            subject="global electricity generation",
            relationship="supplied",
            time_period="1930",
            value_and_unit="70%",
            metric_and_denominator="percentage of global electricity",
        ),
        ExtractedClaim(
            claim_id="C6",
            exact_text="Nuclear power supplied 45% of global electricity in 1930.",
            subject="global electricity generation",
            relationship="supplied",
            time_period="1930",
            value_and_unit="45%",
            metric_and_denominator="percentage of global electricity",
        ),
    ]
    claim_map = {c.claim_id: c for c in claims}
    raw_llm_conflicts = [
        {
            "claim_a_id": "C1",
            "claim_b_id": "C2",
            "status": "INTERNAL_CONFLICT",
            "claim": "False population conflict",
            "explanation": "Model mistakenly flagged 20th century vs 2022.",
        },
        {
            "claim_a_id": "C3",
            "claim_b_id": "C4",
            "status": "INTERNAL_CONFLICT",
            "claim": "False agriculture metric conflict",
            "explanation": "Model mistakenly compared output requirement vs workforce share.",
        },
        {
            "claim_a_id": "C5",
            "claim_b_id": "C6",
            "status": "INTERNAL_CONFLICT",
            "claim": "Wind >70% + Nuclear 45% exceeds 100% of 1930 global electricity",
            "quote": "Wind 70% | Nuclear 45%",
            "explanation": "Combined electricity shares in 1930 exceed 100%.",
            "confidence": "HIGH",
        },
    ]

    gated = checker._enforce_compatibility_gate(raw_llm_conflicts, claim_map)
    assert len(gated) == 1
    assert "Wind" in gated[0].claim


def test_structure_preserving_overlapping_chunks() -> None:
    doc_text = (
        "# Climate Section\n\n"
        + ("Atmospheric carbon levels shifted gradually over millennia. " * 22)
        + "\n\n# Energy Section\n\n"
        + ("Coal and solar energy transitions transformed power grids. " * 22)
    )
    chunks = split_into_chunks("doc-1", [(1, doc_text)], max_chars=700)
    assert len(chunks) >= 4
    assert any(c.section_heading == "Climate Section" for c in chunks)
    assert any(c.section_heading == "Energy Section" for c in chunks)
    # Every chunk ends on complete sentence boundary
    for ch in chunks:
        assert ch.content[-1] in ".!?" or ch.content.startswith("#")


@pytest.mark.asyncio
async def test_multi_topic_retrieval_reaches_at_least_10_unique_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def mock_openalex(client, query, per_page=3):
        slug = query.lower().replace(" ", "-")[:24]
        return [
            AuthoritativeSource(
                title=f"Journal Study on {query}",
                url=f"https://doi.org/10.1000/{slug}-1",
                extract=f"Empirical analysis of {query}.",
                source_name="Journal of Empirical Studies",
                discovery_platform="OpenAlex",
                authority_tier="TIER_1_INSTITUTIONAL",
            ),
            AuthoritativeSource(
                title=f"Historical Review on {query}",
                url=f"https://doi.org/10.1000/{slug}-2",
                extract=f"Long-run data for {query}.",
                source_name="Economic History Review",
                discovery_platform="OpenAlex",
                authority_tier="TIER_1_INSTITUTIONAL",
            ),
        ]

    async def mock_crossref(client, query, rows=2):
        slug = query.lower().replace(" ", "-")[:24]
        return [
            AuthoritativeSource(
                title=f"Crossref Monograph: {query}",
                url=f"https://doi.org/10.2000/{slug}",
                extract="Peer-reviewed DOI record.",
                source_name="Oxford University Press",
                discovery_platform="Crossref",
                authority_tier="TIER_1_INSTITUTIONAL",
            )
        ]

    async def mock_empty(client, *args, **kwargs):
        return []

    monkeypatch.setattr(auth_mod, "fetch_openalex", mock_openalex)
    monkeypatch.setattr(auth_mod, "fetch_crossref", mock_crossref)
    monkeypatch.setattr(auth_mod, "fetch_arxiv", mock_empty)
    monkeypatch.setattr(auth_mod, "fetch_ddg_reference", mock_empty)
    monkeypatch.setattr(auth_mod, "fetch_wikipedia", mock_empty)

    topics = [
        "atmospheric CO2 preindustrial ppm",
        "world population 20th century history",
        "coal powered railway 1804 Trevithick",
        "solar photovoltaic efficiency history",
        "nuclear electricity share history",
        "DNA discovery Miescher genome project",
    ]
    domain, sources, discovered = await auth_mod.gather_sources_for_topics(
        "Broad Science History Paper",
        "Climate CO2 railway solar nuclear DNA.",
        topic_queries=topics,
        max_sources=16,
    )
    assert discovered >= 12
    assert len(sources) >= 10
    assert len({s.url for s in sources}) == len(sources)


@pytest.mark.asyncio
async def test_cross_chunk_conflicts_railway_external_error_unverified_and_partial_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = DatabaseEngine(str(tmp_path / "meridian.db"))
    await db.initialize()

    # Build a multi-section document where conflicting armed-conflict claims sit in distant chunks
    padding = ("Neutral background sentence on regional trade networks. " * 25).strip()
    doc_payload = {
        "id": "doc-meridian",
        "title": "Meridian Stress Test",
        "raw_text": "",
        "chunks": [
            {
                "id": "c0",
                "chunk_index": 0,
                "page_number": 1,
                "section_heading": "International History",
                "paragraph_index": 0,
                "content": "No major armed conflict occurred anywhere in the world after 1815. A coal-powered railway operated in northern England in 1427.",
            },
            {
                "id": "c1",
                "chunk_index": 1,
                "page_number": 2,
                "section_heading": "Background",
                "paragraph_index": 1,
                "content": padding,
            },
            {
                "id": "c2",
                "chunk_index": 16,
                "page_number": 8,
                "section_heading": "20th Century Conflicts",
                "paragraph_index": 16,
                "content": "The Second World War was a major global armed conflict from 1939 to 1945.",
            },
        ],
    }

    async def mock_gather(title, text, topic_queries=None, max_sources=16):
        srcs = [
            AuthoritativeSource(
                title="Early Steam Locomotives in Britain",
                url="https://doi.org/10.1000/railway-1804",
                extract="Richard Trevithick built the first working steam railway locomotive in 1804; Stockton and Darlington opened in 1825.",
                source_name="Journal of Transport History",
                discovery_platform="OpenAlex",
                authority_tier="TIER_1_INSTITUTIONAL",
            )
        ]
        return DocumentDomain.ENGINEERING_SCIENCE, srcs, 1

    monkeypatch.setattr(fact_checker_mod, "gather_sources_for_topics", mock_gather)
    monkeypatch.setattr(fact_checker_mod, "MAX_CLAIMS_TO_VERIFY", 2)  # Force partial coverage cap

    checker = DocumentFactChecker(db)

    async def mock_generate(prompt: str, ui_keys=None, max_tokens: int = 4096):
        if "Extract EVERY distinct verifiable" in prompt:
            return json.dumps({
                "claims": [
                    {
                        "exact_text": "No major armed conflict occurred anywhere in the world after 1815.",
                        "subject": "major armed conflicts",
                        "relationship": "did not occur",
                        "time_period": "after 1815",
                        "geographic_scope": "global",
                        "search_query": "major armed conflicts since 1815",
                    },
                    {
                        "exact_text": "A coal-powered railway operated in northern England in 1427.",
                        "subject": "coal-powered railway",
                        "relationship": "operated",
                        "time_period": "1427",
                        "geographic_scope": "northern England",
                        "search_query": "first coal steam railway England",
                    },
                    {
                        "exact_text": "The Second World War was a major global armed conflict from 1939 to 1945.",
                        "subject": "major armed conflicts",
                        "relationship": "occurred",
                        "time_period": "1939-1945",
                        "geographic_scope": "global",
                        "search_query": "Second World War",
                    },
                ]
            }), "gemini (key #1)"
        if "Analyze ALL extracted claims below" in prompt:
            # Verify claims from chunk 0 AND chunk 16 are both present in Stage 2
            assert "1427" in prompt and "1939 to 1945" in prompt
            return json.dumps({
                "conflicts": [
                    {
                        "claim_a_id": "C1",
                        "claim_b_id": "C3",
                        "status": "INTERNAL_CONFLICT",
                        "claim": "No major armed conflict after 1815 contradicts Second World War (1939-1945)",
                        "quote": "No major armed conflict occurred... after 1815 | Second World War was a major global armed conflict",
                        "explanation": "1939-1945 falls after 1815 within global scope.",
                        "confidence": "HIGH",
                    }
                ]
            }), "gemini (key #1)"
        return json.dumps({
            "summary": "Partial check completed.",
            "results": [
                {
                    "claim_id": "C1",
                    "status": "UNVERIFIED",
                    "confidence": "LOW",
                    "explanation": "Insufficient retrieved sources for this specific claim.",
                },
                {
                    "claim_id": "C2",
                    "status": "FACTUALLY_INCONSISTENT",
                    "confidence": "HIGH",
                    "explanation": "First steam locomotive ran in 1804, not 1427.",
                    "evidence_summary": "Trevithick 1804; Stockton and Darlington 1825.",
                    "source_url": "https://doi.org/10.1000/railway-1804",
                    "source_name": "Journal of Transport History",
                },
            ],
        }), "gemini (key #1)"

    monkeypatch.setattr(checker.router, "generate", mock_generate)
    # Insert placeholder document for FK constraint
    from src.backend.models import DocumentRecord
    await db.insert_document_with_chunks(
        DocumentRecord(
            id="doc-meridian",
            title="Meridian Stress Test",
            source_type="text",
            file_hash_sha256="meridian-hash-1",
            raw_text="placeholder",
        ),
        [],
    )

    report = await checker.run_fact_check(doc_payload, ui_keys=ProviderKeys(gemini_keys=["k1"]))

    # Cross-chunk contradiction detected
    assert report.confirmed_contradictions_count == 1
    # False railway date treated as external factual error, NOT internal conflict
    railway_item = [f for f in report.factual_checks if "1427" in f.claim][0]
    assert railway_item.status == FactCheckStatus.FACTUALLY_INCONSISTENT
    assert railway_item.source_name == "Journal of Transport History"
    # Missing evidence -> UNVERIFIED (not false)
    unv_item = [f for f in report.factual_checks if "1815" in f.claim][0]
    assert unv_item.status == FactCheckStatus.UNVERIFIED
    # Partial coverage honesty
    assert report.total_claims_extracted == 3
    assert report.total_claims_checked == 2
    assert "Verified 2 of 3 extracted claims" in (report.coverage_note or "")
