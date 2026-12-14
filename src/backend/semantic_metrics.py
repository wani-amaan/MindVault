"""
semantic_metrics.py - Clause-Scoped Semantic Metric Extraction, Eligibility Gating & Financial Math
Provides general-purpose metric identity, unit normalization, scope awareness,
ratio/margin/productivity verification, and cross-document compatibility comparison.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from src.backend.models import FactCheckClaimItem, FactCheckStatus


@dataclass
class SemanticQuantity:
    value: float
    raw: str
    unit_family: str          # CURRENCY | PHYSICAL_UNITS | PERCENT | PERCENT_POINTS | PPM | COUNT_PEOPLE | COUNT_EVENTS | COUNT_GEO | DURATION_YEARS
    metric_name: str          # Specific metric identity
    measurement_kind: str     # absolute | growth_pct | margin_pct | target | state
    direction: str            # UP | DOWN | STATE
    time_period: Optional[str]
    scope_qualifier: Optional[str]  # consolidated | standalone | total | national | global | regional
    sentence: str
    clause: str
    doc_id: str = ""
    doc_title: str = ""


METRIC_ONTOLOGY: Sequence[Tuple[str, Tuple[str, ...]]] = (
    ("operating_profit_margin", ("operating profit margin", "operating margin")),
    ("net_profit_margin", ("net profit margin", "net margin")),
    ("gross_margin", ("gross profit margin", "gross margin")),
    ("profit_margin", ("profit margin",)),
    ("operating_profit", ("operating profit", "operating income", "ebit")),
    ("net_profit", ("net profit", "net income", "net loss")),
    ("operating_expenses", ("operating expense", "operating expenses", "operating expenditure", "total expenditure", "opex")),
    ("employee_expenses", ("employee expense", "employee-related expense", "employee expenditure", "payroll")),
    ("marketing_expenses", ("marketing expense", "marketing expenditure")),
    ("admin_expenses", ("administrative expense", "admin expense")),
    ("sales_volume", ("sales volume", "units sold", "quantity sold", "volume sold")),
    ("production_volume", ("production volume", "units produced", "total production", "production")),
    ("productivity_per_employee", ("output per employee", "production per employee", "productivity")),
    ("workforce_size", ("workforce", "headcount", "employees", "staff")),
    ("complaint_rate", ("complaint rate", "complaints per unit", "complaints per customer")),
    ("customer_complaints", ("customer complaints", "complaints")),
    ("customer_retention", ("customer retention", "retention rate")),
    ("customer_acquisition", ("customer acquisition",)),
    ("customer_base", ("customer base", "active customers", "paying subscribers", "customers")),
    ("revenue", ("consolidated revenue", "total revenue", "annual revenue", "revenue", "turnover")),
    ("budget", ("budget", "funding", "allocation")),
    ("district_coverage", ("district coverage", "coverage")),
    ("districts", ("districts", "district")),
    ("students", ("students", "beneficiaries", "enrolment")),
    ("co2", ("co2", "carbon dioxide")),
    ("population", ("world population", "population")),
    ("wind_electricity", ("wind power", "wind electricity", "wind")),
    ("nuclear_electricity", ("nuclear power", "nuclear electricity", "nuclear")),
    ("solar_electricity", ("solar power", "solar electricity", "solar")),
    ("sample_size", ("individuals", "respondents", "participants")),
)

_MONTH_PATTERN = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
)


def strip_dates_for_numbers(text: str) -> str:
    out = re.sub(rf"\b\d{{1,2}}\s+{_MONTH_PATTERN}(?:\s+\d{{4}})?\b", " <DATE> ", text, flags=re.I)
    out = re.sub(rf"\b{_MONTH_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}}|\s+\d{{4}})?\b", " <DATE> ", out, flags=re.I)
    out = re.sub(rf"\b{_MONTH_PATTERN}\s+\d{{4}}\b", " <DATE> ", out, flags=re.I)
    out = re.sub(r"\bFY\s*\d{4}(?:\s*[-\u2013]\s*\d{2,4})?\b", " <FY> ", out, flags=re.I)
    out = re.sub(r"\b(?:1[0-9]|20)\d{2}\b", " <YEAR> ", out)
    return out


def extract_reporting_period(text: str) -> Optional[str]:
    fy = re.search(r"\bFY\s*(\d{4})(?:\s*[-\u2013]\s*(\d{2,4}))?\b", text, flags=re.I)
    if fy:
        y1 = fy.group(1)
        y2 = fy.group(2)
        if y2:
            if len(y2) == 2:
                y2 = y1[:2] + y2
            return f"FY{y1}-{y2}"
        return f"FY{y1}"

    cent = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\s+century\b", text, flags=re.I)
    if cent:
        return cent.group(0).lower()

    my = re.search(rf"\b{_MONTH_PATTERN}\s+((?:1[0-9]|20)\d{{2}})\b", text, flags=re.I)
    if my:
        return my.group(0)

    years = re.findall(r"\b(?:1[0-9]|20)\d{2}\b", text)
    if years:
        return years[0] if len(years) == 1 else f"{min(years)}-{max(years)}"

    lower = text.lower()
    if "current year" in lower or "current-year" in lower:
        return "CURRENT_YEAR"
    if "previous year" in lower or "previous-year" in lower or "prior year" in lower:
        return "PREVIOUS_YEAR"
    return None


def extract_scope_qualifier(text: str) -> Optional[str]:
    lower = text.lower()
    for sc in ("consolidated", "standalone", "total", "global", "national", "regional"):
        if re.search(rf"\b{sc}\b", lower):
            return sc
    return None


def split_clauses(sentence: str) -> List[str]:
    parts = re.split(r"(?:;|,\s*(?:while|whereas|although|and)\b|\bwhile\b|\bwhereas\b)", sentence, flags=re.I)
    return [p.strip() for p in parts if p.strip()]


def infer_metric_name(clause_lower: str, sentence_lower: str) -> str:
    for metric, markers in METRIC_ONTOLOGY:
        if any(re.search(rf"\b{re.escape(m)}\b", clause_lower) for m in markers):
            return metric
    for metric, markers in METRIC_ONTOLOGY:
        if any(re.search(rf"\b{re.escape(m)}\b", sentence_lower) for m in markers):
            return metric
    return "general"


def infer_direction(text_lower: str) -> str:
    if any(w in text_lower for w in ("increase", "increased", "grew", "growth", "rose", "rise", "expand", "improved")):
        return "UP"
    if any(w in text_lower for w in ("decrease", "decreased", "decline", "declined", "fell", "fall", "drop", "dropped", "reduce", "reduced", "reduction")):
        return "DOWN"
    return "STATE"


def _resolve_relative_periods(quants: List[SemanticQuantity]) -> None:
    """Maps CURRENT_YEAR / PREVIOUS_YEAR to the document's latest / prior explicit period."""
    explicit: List[str] = []
    for q in quants:
        if q.time_period and q.time_period not in ("CURRENT_YEAR", "PREVIOUS_YEAR"):
            if q.time_period not in explicit:
                explicit.append(q.time_period)
    if not explicit:
        return

    def _sort_key(p: str) -> int:
        yrs = re.findall(r"\b(?:1[0-9]|20)\d{2}\b", p)
        return max(int(y) for y in yrs) if yrs else 0

    fy_explicit = [p for p in explicit if p.startswith("FY")]
    pool = fy_explicit if fy_explicit else explicit
    ordered = sorted(pool, key=_sort_key)
    latest = ordered[-1]
    previous = ordered[-2] if len(ordered) >= 2 else None
    for q in quants:
        if q.time_period == "CURRENT_YEAR":
            q.time_period = latest
        elif q.time_period == "PREVIOUS_YEAR" and previous:
            q.time_period = previous


def extract_semantic_quantities(
    text: str, doc_id: str = "", doc_title: str = ""
) -> List[SemanticQuantity]:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if len(s.strip()) >= 10]
    results: List[SemanticQuantity] = []

    pat = re.compile(
        r"(?:(\$|\u20ac|\u00a3|\u20b9)\s*)?(?<![A-Za-z])(\d[\d,]*(?:\.\d+)?)\s*"
        r"(percentage\s+points?|%|percent|ppm|crore|lakh|billion|million|thousand|"
        r"units|items|tonnes|kg|years?|months?|districts?|students?|beneficiaries|"
        r"employees?|workers?|staff|customers?|users?|subscribers?|respondents?|individuals?|complaints?)?",
        flags=re.I,
    )

    for sent in sentences:
        sent_lower = sent.lower()
        sent_period = extract_reporting_period(sent)

        for clause in split_clauses(sent):
            clause_lower = clause.lower()
            clause_period = extract_reporting_period(clause) or sent_period
            clause_scope = extract_scope_qualifier(clause)
            stripped = strip_dates_for_numbers(clause)

            for m in pat.finditer(stripped):
                cur_sym = m.group(1) or ""
                num_str = m.group(2).replace(",", "")
                unit_word = (m.group(3) or "").lower().strip()
                try:
                    val = float(num_str)
                except ValueError:
                    continue

                local_ctx = stripped[max(0, m.start() - 48) : min(len(stripped), m.end() + 48)].lower()

                if cur_sym or unit_word in ("crore", "lakh"):
                    unit_family = "CURRENCY"
                elif "percentage point" in unit_word:
                    unit_family = "PERCENT_POINTS"
                elif "%" in unit_word or "percent" in unit_word:
                    unit_family = "PERCENT"
                elif unit_word.startswith(("unit", "item", "tonne", "kg")):
                    unit_family = "PHYSICAL_UNITS"
                elif unit_word.startswith("complaint") or "complaints" in local_ctx:
                    unit_family = "COUNT_EVENTS"
                elif unit_word == "ppm":
                    unit_family = "PPM"
                elif unit_word.startswith(("year", "month")):
                    unit_family = "DURATION_YEARS"
                elif unit_word.startswith("district"):
                    unit_family = "COUNT_GEO"
                elif unit_word.startswith(("employee", "worker", "staff", "student", "beneficiar", "customer", "user", "subscriber", "respondent", "individual")):
                    unit_family = "COUNT_PEOPLE"
                elif unit_word in ("billion", "million", "thousand"):
                    unit_family = "COUNT_PEOPLE" if "population" in local_ctx else "COUNT_SCALED"
                else:
                    if "units" in clause_lower:
                        unit_family = "PHYSICAL_UNITS"
                    elif "complaint" in clause_lower:
                        unit_family = "COUNT_EVENTS"
                    elif any(w in clause_lower for w in ("employees", "workforce", "customers", "students")):
                        unit_family = "COUNT_PEOPLE"
                    elif any(w in clause_lower for w in ("crore", "lakh", "revenue", "profit", "expense", "expenditure", "budget")):
                        unit_family = "CURRENCY"
                    else:
                        unit_family = "GENERIC"

                metric_name = infer_metric_name(local_ctx, clause_lower)
                if metric_name == "general":
                    metric_name = infer_metric_name(clause_lower, sent_lower)

                direction = infer_direction(local_ctx)
                if unit_family == "PERCENT":
                    if "margin" in metric_name:
                        mkind = "margin_pct"
                    elif direction in ("UP", "DOWN"):
                        mkind = "growth_pct"
                    else:
                        mkind = "state"
                else:
                    mkind = "absolute"

                raw_token = m.group(0).strip()
                raw_pos = clause.find(raw_token)
                near_period = None
                if raw_pos != -1:
                    after_slice = clause[raw_pos + len(raw_token) : min(len(clause), raw_pos + len(raw_token) + 28)]
                    after_head = re.split(r"(?:\(|,|;|\bup from\b|\bto\b|\bcompared\b)", after_slice, maxsplit=1, flags=re.I)[0]
                    near_period = extract_reporting_period(after_head)

                    if not near_period:
                        before_slice = clause[max(0, raw_pos - 28) : raw_pos].lower()
                        if re.search(r"\bfrom\s+(?:[\$\u20ac\u00a3\u20b9]\s*)?$", before_slice) or (
                            re.search(r"\bfrom\b", before_slice) and re.search(r"^\s*(?:crore|lakh|units|%)?\s+to\b", after_slice, flags=re.I)
                        ):
                            near_period = "PREVIOUS_YEAR"
                        elif re.search(r"\bto\s+(?:[\$\u20ac\u00a3\u20b9]\s*)?$", before_slice) and re.search(r"\bfrom\b", clause[:raw_pos].lower()):
                            near_period = "CURRENT_YEAR"
                        elif "up from" in after_slice.lower():
                            near_period = "CURRENT_YEAR"
                        else:
                            near_period = extract_reporting_period(before_slice)

                near_period = near_period or clause_period

                results.append(
                    SemanticQuantity(
                        value=val,
                        raw=raw_token,
                        unit_family=unit_family,
                        metric_name=metric_name,
                        measurement_kind=mkind,
                        direction=direction,
                        time_period=near_period,
                        scope_qualifier=clause_scope,
                        sentence=sent,
                        clause=clause,
                        doc_id=doc_id,
                        doc_title=doc_title,
                    )
                )

    _resolve_relative_periods(results)
    return results


def periods_compatible(p1: Optional[str], p2: Optional[str]) -> bool:
    if not p1 or not p2:
        return True
    a, b = p1.lower().strip(), p2.lower().strip()
    if a == b:
        return True
    if a.startswith("fy") and b.startswith("fy") and a != b:
        return False
    if (a == "previous_year" and b == "current_year") or (b == "previous_year" and a == "current_year"):
        return False
    y1 = re.findall(r"\b(?:1[0-9]|20)\d{2}\b", a)
    y2 = re.findall(r"\b(?:1[0-9]|20)\d{2}\b", b)
    if y1 and y2:
        r1 = (int(min(y1)), int(max(y1)))
        r2 = (int(min(y2)), int(max(y2)))
        return not (r1[1] < r2[0] or r2[1] < r1[0])
    return True


def assess_comparison_eligibility(q1: SemanticQuantity, q2: SemanticQuantity) -> str:
    if q1.metric_name == "general" or q2.metric_name == "general":
        return "INCOMPATIBLE"
    if q1.metric_name != q2.metric_name:
        return "INCOMPATIBLE"
    if q1.unit_family != q2.unit_family:
        return "INCOMPATIBLE"
    if q1.measurement_kind != q2.measurement_kind:
        return "INCOMPATIBLE"
    if not periods_compatible(q1.time_period, q2.time_period):
        return "INCOMPATIBLE"

    if q1.scope_qualifier and q2.scope_qualifier and q1.scope_qualifier != q2.scope_qualifier:
        return "SCOPE_DIFFERENCE"
    return "EXACT_MATCH"


def run_cross_and_financial_checks(
    primary_doc_id: str,
    primary_title: str,
    primary_text: str,
    other_docs: Sequence[Dict[str, str]],
) -> List[FactCheckClaimItem]:
    findings: List[FactCheckClaimItem] = []
    seen = set()

    def _add(item: FactCheckClaimItem) -> None:
        k = item.claim.lower().strip()
        if k not in seen:
            seen.add(k)
            findings.append(item)

    primary_quants = extract_semantic_quantities(primary_text, primary_doc_id, primary_title)
    other_quants: List[SemanticQuantity] = []
    for od in other_docs:
        other_quants.extend(
            extract_semantic_quantities(od.get("raw_text", ""), od.get("id", ""), od.get("title", "Other Document"))
        )

    all_pairs_sources = [(primary_quants, primary_quants, False), (primary_quants, other_quants, True)]
    for list_a, list_b, is_cross in all_pairs_sources:
        for i, q1 in enumerate(list_a):
            start_j = 0 if is_cross else i + 1
            for j in range(start_j, len(list_b)):
                q2 = list_b[j]
                if not is_cross and q1.sentence == q2.sentence:
                    continue
                elig = assess_comparison_eligibility(q1, q2)
                if elig == "INCOMPATIBLE":
                    continue
                if q1.value == q2.value:
                    continue

                prefix = f"Cross-document ({q1.doc_title} vs {q2.doc_title})" if is_cross else "Within-document"
                metric_lbl = q1.metric_name.replace("_", " ")

                if elig == "SCOPE_DIFFERENCE":
                    _add(
                        FactCheckClaimItem(
                            claim=f"{prefix} scope discrepancy in {metric_lbl}: {q1.scope_qualifier} ({q1.raw}) vs {q2.scope_qualifier} ({q2.raw})",
                            quote=f"{q1.sentence} | {q2.sentence}"[:260],
                            status=FactCheckStatus.POTENTIAL_INCONSISTENCY,
                            explanation=(
                                f"Both statements report {metric_lbl} for {q1.time_period or 'the same period'}, "
                                f"but differ in scope ('{q1.scope_qualifier}' vs '{q2.scope_qualifier}'). "
                                "Verify whether consolidation or entity boundaries explain the difference."
                            ),
                            confidence="HIGH",
                            evidence_summary=f"Metric={q1.metric_name}, Period={q1.time_period}, Scopes={q1.scope_qualifier} vs {q2.scope_qualifier}",
                            recommended_correction="Reconcile scope definitions (e.g., total vs consolidated) across documents.",
                        )
                    )
                elif (
                    (q1.direction == "UP" and q2.direction == "DOWN")
                    or (q1.direction == "DOWN" and q2.direction == "UP")
                    or (q1.value != q2.value and q1.measurement_kind in ("absolute", "margin_pct"))
                ):
                    is_margin = q1.measurement_kind == "margin_pct"
                    status = FactCheckStatus.POTENTIAL_INCONSISTENCY if is_margin else FactCheckStatus.INTERNAL_CONFLICT
                    _add(
                        FactCheckClaimItem(
                            claim=f"{prefix} discrepancy in {metric_lbl}: {q1.raw} vs {q2.raw}",
                            quote=f"{q1.sentence} | {q2.sentence}"[:260],
                            status=status,
                            explanation=(
                                f"Both statements measure {metric_lbl} ({q1.unit_family}) for {q1.time_period or 'overlapping period'} "
                                f"with matching scope, yet report different values ({q1.raw} vs {q2.raw})."
                            ),
                            confidence="HIGH",
                            evidence_summary=f"Metric={q1.metric_name}, Unit={q1.unit_family}, Period={q1.time_period}",
                            recommended_correction=f"Reconcile the differing {metric_lbl} figures ({q1.raw} vs {q2.raw}).",
                        )
                    )

    doc_buckets: Dict[str, List[SemanticQuantity]] = {primary_title: primary_quants}
    for od in other_docs:
        t = od.get("title", "Other Document")
        doc_buckets[t] = [q for q in other_quants if q.doc_title == t]

    for doc_name, quants in doc_buckets.items():
        revs = [q for q in quants if q.metric_name == "revenue" and q.unit_family == "CURRENCY" and q.value > 0]
        ops = [q for q in quants if q.metric_name == "operating_profit" and q.unit_family == "CURRENCY" and q.value > 0]
        margins = [q for q in quants if q.metric_name == "operating_profit_margin" and q.unit_family == "PERCENT"]

        for margin_q in margins:
            matching_ops = [o for o in ops if periods_compatible(o.time_period, margin_q.time_period)]
            matching_revs = [r for r in revs if periods_compatible(r.time_period, margin_q.time_period)]
            if matching_ops and matching_revs:
                op_q = matching_ops[-1]
                rev_q = matching_revs[-1]
                calc_margin = (op_q.value / rev_q.value) * 100.0
                if abs(calc_margin - margin_q.value) > 0.25:
                    _add(
                        FactCheckClaimItem(
                            claim=f"Margin reconciliation issue in {doc_name}: stated {margin_q.raw} vs calculated {calc_margin:.2f}%",
                            quote=f"{op_q.clause} | {rev_q.clause} | {margin_q.clause}"[:260],
                            status=FactCheckStatus.POTENTIAL_INCONSISTENCY,
                            explanation=(
                                f"Using {op_q.raw} operating profit divided by {rev_q.raw} revenue yields {calc_margin:.2f}%, "
                                f"which differs from the stated {margin_q.raw} operating profit margin. Verify whether a different denominator or rounding basis applies."
                            ),
                            confidence="HIGH",
                            evidence_summary=f"Formula: ({op_q.value:g} / {rev_q.value:g}) * 100 = {calc_margin:.2f}% vs stated {margin_q.value:g}%",
                            recommended_correction="Clarify the operating profit margin formula or reconcile the stated percentage.",
                        )
                    )

        full_doc_text = " ".join(q.sentence for q in quants).lower()
        has_complaints = any(q.metric_name == "customer_complaints" for q in quants)
        has_rate = "complaint rate" in full_doc_text or "complaints per" in full_doc_text
        if has_complaints and not has_rate and any(
            k in full_doc_text for k in ("improved product quality", "product quality", "customer satisfaction")
        ):
            _add(
                FactCheckClaimItem(
                    claim="Unsupported quality inference from raw complaint counts without rate/denominator",
                    quote=next((q.sentence for q in quants if q.metric_name == "customer_complaints"), "")[:240],
                    status=FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP,
                    explanation=(
                        "A decline in absolute complaint count does not independently establish improved product quality or satisfaction "
                        "without normalizing by total sales/customer volume (complaint rate) or survey methodology."
                    ),
                    confidence="MEDIUM",
                    recommended_correction="Provide complaints per unit sold or customer survey evidence to support quality conclusions.",
                )
            )

    return findings
