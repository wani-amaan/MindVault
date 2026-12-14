"""
Integration & unit tests for clause-scoped metric identity, cross-document comparison,
financial margin reconciliation, timeline phase coexistence, and external relevance filtering.
"""
from __future__ import annotations

from pathlib import Path
import pytest

from src.backend.authoritative_sources import (
    is_externally_verifiable_text,
    score_source_relevance,
)
from src.backend.database import DatabaseEngine
from src.backend.fact_checker import DocumentFactChecker
from src.backend.models import DocumentRecord
from src.backend.semantic_metrics import (
    assess_comparison_eligibility,
    extract_semantic_quantities,
    run_cross_and_financial_checks,
)


DOC_A = """
Annual Report FY2025-26:
Total revenue for FY2025-26 was \u20b91,200 crore, while sales volume rose 25% from 160,000 units in FY2024-25 to 200,000 units in FY2025-26.
Operating profit increased by 20% from \u20b9150 crore in FY2024-25 to \u20b9180 crore in FY2025-26.
The current-year operating profit margin was 15.5%, compared with 15% in the previous year.
Operating expenditure rose from \u20b9700 crore to \u20b9780 crore (an 11.43% increase).
Workforce changed from 4,500 employees to 4,000 employees while production grew from 180,000 units to 200,000 units.
Customer complaints fell from 3,200 to 3,000 (a 6.25% reduction), proving improved product quality.
The principal automation programme was completed in December 2025, while monitoring activities continued until March 2026.
"""

DOC_B = """
Consolidated Summary FY2025-26:
Consolidated revenue for FY2025-26 was \u20b91,150 crore, and sales volume reached 200,000 units (up from 160,000 units in FY2024-25).
Operating profit rose 20% from \u20b9150 crore in FY2024-25 to \u20b9180 crore in FY2025-26.
Operating profit margin improved from 15% to 15.65%.
Operating expenditure increased from \u20b9700 crore to \u20b9780 crore.
"""


def test_revenue_never_confused_with_sales_volume_or_volume_growth() -> None:
    quants = extract_semantic_quantities(DOC_A, "doc-a", "Doc A")

    rev_q = [q for q in quants if q.metric_name == "revenue"]
    vol_q = [q for q in quants if q.metric_name == "sales_volume"]

    assert len(rev_q) == 1
    assert rev_q[0].unit_family == "CURRENCY"
    assert rev_q[0].value == 1200.0

    # 25%, 160,000 units, 200,000 units must ALL be tagged sales_volume (never revenue!)
    assert any(q.unit_family == "PHYSICAL_UNITS" and q.value == 200000.0 for q in vol_q)
    assert any(q.unit_family == "PHYSICAL_UNITS" and q.value == 160000.0 for q in vol_q)
    assert any(q.unit_family == "PERCENT" and q.value == 25.0 for q in vol_q)

    # Revenue vs sales volume must be INCOMPATIBLE
    assert assess_comparison_eligibility(rev_q[0], vol_q[0]) == "INCOMPATIBLE"


def test_cross_document_scope_discrepancy_margin_reconciliation_and_complaint_gap() -> None:
    findings = run_cross_and_financial_checks(
        primary_doc_id="doc-a",
        primary_title="Annual Report",
        primary_text=DOC_A,
        other_docs=[{"id": "doc-b", "title": "Consolidated Summary", "raw_text": DOC_B}],
    )
    claims_joined = " | ".join(f.claim for f in findings)

    # 1. Cross-document total (1200) vs consolidated (1150) revenue flagged as POTENTIAL_INCONSISTENCY (scope discrepancy)
    assert any(
        "scope discrepancy" in f.claim.lower() and "revenue" in f.claim.lower()
        for f in findings
    )

    # 2. Cross-document operating profit margin 15.5% vs 15.65% flagged for reconciliation
    assert any(
        "operating profit margin" in f.claim.lower() and "15.5%" in f.claim and "15.65%" in f.claim
        for f in findings
    )

    # 3. Doc A internal margin reconciliation (180 / 1200 = 15.00% vs stated 15.5%) flagged
    assert any(
        "15.00%" in f.claim and "15.5%" in f.claim
        for f in findings
    )

    # 4. Raw complaint reduction used to prove product quality flagged as LOGICAL_OR_STATISTICAL_GAP
    assert any(
        "complaint" in f.claim.lower()
        for f in findings
    )

    # 5. Must NOT falsely flag sales volume (200,000 units / 25%) as revenue conflict
    assert "200,000" not in claims_joined
    assert "160,000" not in claims_joined

    # 6. Must NOT falsely flag Dec 2025 completion vs Mar 2026 monitoring as conflict
    assert "december 2025" not in claims_joined.lower()


def test_private_financial_claims_not_externally_verifiable_and_mining_units_rejected() -> None:
    assert not is_externally_verifiable_text("Consolidated revenue for FY2025-26 was ?1,150 crore.")
    assert not is_externally_verifiable_text("Sales volume reached 200,000 units in FY2025-26.")
    assert (
        score_source_relevance(
            "sales volume units",
            "Mining-waste masonry units for sustainable construction",
            "Strength testing of bricks containing mining waste.",
        )
        < 0.35
    )


@pytest.mark.asyncio
async def test_end_to_end_two_document_fact_check_pipeline(tmp_path: Path) -> None:
    db = DatabaseEngine(str(tmp_path / "cross_doc.db"))
    await db.initialize()

    await db.insert_document_with_chunks(
        DocumentRecord(
            id="doc-a",
            title="Annual Report",
            source_type="text",
            file_hash_sha256="hash-a",
            raw_text=DOC_A,
        ),
        [],
    )
    await db.insert_document_with_chunks(
        DocumentRecord(
            id="doc-b",
            title="Consolidated Summary",
            source_type="text",
            file_hash_sha256="hash-b",
            raw_text=DOC_B,
        ),
        [],
    )

    checker = DocumentFactChecker(db)
    report = await checker.run_fact_check(
        {"id": "doc-a", "title": "Annual Report", "raw_text": DOC_A, "chunks": []},
        ui_keys=None,
    )

    assert report.mode == "fallback_no_ai"
    assert report.sources_evaluated_count == 0
    # Cross-doc scope discrepancy + margin discrepancies must appear even without AI
    assert any("15.00%" in i.claim for i in report.internal_conflicts)
    assert any("scope discrepancy" in i.claim.lower() for i in report.internal_conflicts)
