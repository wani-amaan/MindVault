"""
Regression suite validating MindVault against the professor's three diagnostic scenarios:
- Test 1: Urban Transportation Policy (false 80% vs 40% conflict eliminated; logical/stat gaps caught; no 'According' -> Gospel)
- Test 2: Corporate Financial Report (percentage math, percentage-point vs relative % ambiguity, no false cross-metric conflicts)
- Test 3: Education Programme Chronology (date-duration arithmetic, 100% coverage vs exception, target vs achievement, no date-vs-count conflicts, no 'March' -> Fast Marching)
"""
from __future__ import annotations

from src.backend.authoritative_sources import (
    extract_search_queries,
    is_externally_verifiable_text,
    score_source_relevance,
)
from src.backend.fact_checker import detect_local_internal_conflicts
from src.backend.models import FactCheckStatus


TEST_1_PARAGRAPH = """
The government recently announced that it wants to reduce traffic congestion in major cities by encouraging people to use public transportation instead of private vehicles. According to the government's announcement, public transportation is the most effective solution to urban traffic problems because it reduces the number of vehicles on the road and consequently lowers pollution levels.

However, the government is simultaneously planning to construct additional highways and expand existing roads to accommodate the increasing number of private vehicles. Officials argue that expanding road infrastructure will significantly reduce congestion because vehicles will have more space to move freely.

The government also claims that increasing road capacity will permanently solve traffic congestion, although several urban planning studies have suggested that expanding road capacity can sometimes encourage additional driving, eventually bringing congestion back to previous levels. This phenomenon is commonly discussed under the concept of induced demand.

Furthermore, the government states that 80% of urban residents prefer public transportation over private vehicles. However, the survey supporting this claim was conducted among only 200 individuals in a single metropolitan area, and no information has been provided about the sampling methodology, demographic distribution, or survey questions.

The transportation minister also stated that public transportation usage has increased by 40% over the last five years. However, the government has not clarified whether this figure represents an increase in the total number of passengers, the percentage of the population using public transportation, or the number of public transportation journeys per individual.

Despite these uncertainties, the government has concluded that its transportation policy has already been successful and that there is no need to reconsider its existing strategy. It also argues that cities that have invested heavily in highways have generally experienced better traffic conditions, although no comparative data or independent research has been provided to support this conclusion.

Finally, the government insists that reducing private vehicle usage is essential for environmental protection, but it has not announced any concrete measures to improve public transportation frequency, affordability, accessibility, or geographical coverage. It nevertheless expects citizens to voluntarily abandon private vehicles in favour of public transportation.
"""

TEST_2_PARAGRAPH = """
A technology company published its annual performance report, claiming that its revenue increased by 35% during the financial year 2025 compared with the previous financial year. The company attributed this growth primarily to increased customer demand, successful marketing campaigns and expansion into international markets.

However, in another section of the same report, the company stated that its total revenue for 2025 was \u20b9850 crore, representing a 20% decline compared with the previous year's revenue of \u20b91,000 crore. The report does not explain the difference between these two growth figures.

The company also announced that its customer base increased from 500,000 customers in 2024 to 750,000 customers in 2025. Based on these figures, management concluded that customer acquisition increased by 50%. However, the company did not clarify whether these figures represent registered users, active customers, paying subscribers or cumulative accounts.

Furthermore, the company reported that its customer retention rate improved from 70% to 85% during the same period. Management described this as a 15% improvement in customer retention. However, elsewhere in the report, it described the same improvement as a 21.4% increase. Both figures appear in the company's official documentation.

The company also stated that its operating expenses decreased by 10% in 2025, demonstrating improved operational efficiency. However, the financial statements show that employee-related expenses increased by 18%, marketing expenditure increased by 25%, and administrative expenses decreased by 30%. No complete breakdown of other operating expenses has been provided.

The chief executive officer stated that the company became profitable for the first time in 2025. However, the financial report also states that the company recorded a net profit in 2023, followed by a net loss in 2024. The report does not explain whether the CEO was referring to operating profitability, net profitability or profitability under a different accounting measure.

In addition, the company announced that it plans to increase its workforce by 40% during 2026 while simultaneously reducing total employee expenditure by 20%. Management believes that automation and artificial intelligence will allow the company to achieve both objectives.

Finally, the company concluded that its business strategy was unquestionably successful because revenue, customer acquisition, profitability and operational efficiency had all improved during 2025.
"""

TEST_3_PARAGRAPH = """
A government department published a report on 15 March 2025 describing the implementation of a national education programme. According to the report, the programme was officially launched on 1 January 2022 and was initially scheduled to operate for three years, ending on 31 December 2024.

In the introduction, the department stated that the programme had been operational for exactly three years when the report was published. However, in the executive summary, it stated that the programme had completed four full years of operation by March 2025.

The report further states that the programme was initially implemented in 10 districts during January 2022. By December 2023, the programme had expanded to 25 districts, and by December 2024, it was operational in 40 districts.

However, a later section states that the programme was first expanded beyond the original 10 districts in June 2023. No explanation is provided for the difference between the reported expansion dates.

The department also claims that the programme was completed in December 2024. Nevertheless, it announced in January 2025 that implementation activities would continue until December 2026 under an extended phase.

According to the report, the programme reached 500,000 students by December 2024. A separate section states that 650,000 students had benefited from the programme by March 2025. The department describes both figures as the total number of students covered since the programme began.

Furthermore, the report claims that the programme achieved 100% district coverage by December 2024. However, it also acknowledges that five districts had not yet implemented the programme because of administrative delays.

The department argues that the programme was entirely successful because it achieved its original objective of reaching all districts within three years. However, its original target document, reproduced in an appendix, specifies that the programme was supposed to cover all districts within two years.

Finally, the department states that the programme was completed successfully in December 2024, while also describing it as an ongoing national initiative in its March 2025 conclusion.
"""


def test_1_urban_transport_eliminates_80_vs_40_and_flags_logical_gaps() -> None:
    findings = detect_local_internal_conflicts(TEST_1_PARAGRAPH)
    claims_text = " | ".join(f.claim for f in findings)

    # Must NOT falsely flag 80% preference vs 40% usage growth as a contradiction
    assert "80" not in claims_text or "40" not in claims_text

    # Must catch sample reliability, ambiguous metric, unsupported conclusion, and implementation gap
    gap_findings = [f for f in findings if f.status == FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP]
    assert len(gap_findings) >= 3

    # Query extraction & relevance gate must never pick 'According' -> Gospel According to Mark
    queries = extract_search_queries("test 1", TEST_1_PARAGRAPH, limit=10)
    assert all(q.lower() not in ("according", "furthermore", "officials") for q in queries)
    assert score_source_relevance("induced demand highway expansion traffic congestion", "The Gospel According to Mark", "Biblical gospel text.") < 0.35


def test_2_corporate_financials_math_percentage_points_and_no_cross_metric_conflicts() -> None:
    findings = detect_local_internal_conflicts(TEST_2_PARAGRAPH)

    # Direct revenue conflict (+35% vs -20%) detected
    assert any(
        f.status == FactCheckStatus.INTERNAL_CONFLICT and "revenue" in f.claim.lower()
        for f in findings
    )
    # 1,000 -> 850 = 15% vs stated 20% math error detected
    assert any(
        f.status == FactCheckStatus.MATH_OR_DATE_ERROR and "15.0%" in f.claim
        for f in findings
    )
    # 70% -> 85% (15pp vs 21.4%) flagged as potential/terminological ambiguity, not hard contradiction
    assert any(
        f.status == FactCheckStatus.POTENTIAL_INCONSISTENCY and "21.4%" in f.claim
        for f in findings
    )
    # Must NOT produce false conflicts across unrelated metrics (revenue vs customers, expenses vs workforce)
    internal_conflicts = [f for f in findings if f.status == FactCheckStatus.INTERNAL_CONFLICT]
    assert len(internal_conflicts) <= 2

    # Unnamed company revenue must not be sent to external scholarly search
    assert not is_externally_verifiable_text("A technology company reported total revenue of 850 crore in 2025.")


def test_3_education_chronology_date_math_coverage_target_and_no_date_vs_count() -> None:
    findings = detect_local_internal_conflicts(TEST_3_PARAGRAPH)
    claims_text = " | ".join(f.claim for f in findings)

    # Zero false positives comparing calendar dates or districts to student counts
    assert "650,000" not in claims_text
    assert "15 vs" not in claims_text

    # Date calculation errors caught ("exactly three years" & "four full years")
    date_errors = [f for f in findings if f.status == FactCheckStatus.MATH_OR_DATE_ERROR]
    assert len(date_errors) >= 2

    # 100% district coverage vs 5 unimplemented districts caught
    assert any(
        f.status == FactCheckStatus.INTERNAL_CONFLICT and "100% coverage" in f.claim
        for f in findings
    )
    # 3 years achieved vs 2-year original target caught
    assert any(
        f.status == FactCheckStatus.INTERNAL_CONFLICT and "Target-vs-achievement" in f.claim
        for f in findings
    )

    # 'Fast Marching Methods' must fail relevance filter
    assert score_source_relevance("national education programme district coverage", "Fast Marching Methods", "Numerical PDE solver for wavefronts.") < 0.35
