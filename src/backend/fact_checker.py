"""
fact_checker.py - Structured Analytical Auditing, Math/Date Verification & Fact-Checking Engine
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.backend.ai_router import (
    AllProvidersFailedError,
    MultiProviderAIRouter,
    NoAIKeysError,
)
from src.backend.authoritative_sources import (
    extract_search_queries,
    gather_sources_for_topics,
    is_externally_verifiable_text,
)
from src.backend.database import DatabaseEngine
from src.backend.semantic_metrics import run_cross_and_financial_checks
from src.backend.ingestion import split_into_chunks
from pydantic import BaseModel, Field, ValidationError
from src.backend.models import (
    ExecutionDiagnostics,
    AuditTrailEntry,
    AuthoritativeSource,
    ChunkRecord,
    DocumentDomain,
    ExtractedClaim,
    FactCheckClaimItem,
    FactCheckReport,
    FactCheckStatus,
    ProviderKeys,
)

MAX_EXTRACTION_CHARS: Optional[int] = None
EXTRACTION_BATCH_CHARS = 10000
MAX_CLAIMS_TO_VERIFY: Optional[int] = None

EXTRACT_CLAIMS_PROMPT = """Extract EVERY distinct verifiable factual, numerical, chronological, financial, policy, or causal claim from the sections below.

For each claim, preserve ALL qualifiers accurately:
- exact_text: verbatim sentence or concise clause from the document
- subject: core entity or topic
- relationship: predicate/direction of change
- time_period: exact date, month/year, year, or century (e.g., "15 March 2025", "20th century", "2025", "2026") or null
- value_and_unit: exact numeric value and unit (e.g., "80%", "15 percentage points", "?850 crore", "500,000 students") or null
- metric_and_denominator: exact measurement and denominator (e.g., "public transport preference share", "operating expenses", "labor hours per unit output", "workforce share") or null
- geographic_scope: e.g., "global", "national", "40 districts" or null
- population_or_group: e.g., "urban residents", "students", "employees" or null
- conditions: qualifying conditions or null
- is_externally_verifiable: boolean (false if the claim is about an unnamed/fictional company, unnamed government department, or purely internal survey/report; true if it asserts a real-world scientific, historical, geographic, or general empirical claim like induced demand, CO2, or DNA)
- search_query: concise 3-6 word topic query ONLY if is_externally_verifiable is true, else null

Return ONLY valid JSON:
{{
  "claims": [
    {{
      "exact_text": "...",
      "subject": "...",
      "relationship": "...",
      "time_period": null,
      "value_and_unit": null,
      "metric_and_denominator": null,
      "geographic_scope": null,
      "population_or_group": null,
      "conditions": null,
      "is_externally_verifiable": true,
      "search_query": "..."
    }}
  ]
}}

DOCUMENT TITLE: {title}
SECTIONS:
{sections_text}
"""

CONTRADICTION_ANALYSIS_PROMPT = """Audit ALL extracted claims below across the ENTIRE document (and OTHER UPLOADED DOCUMENTS) for:
1. INTERNAL_CONFLICT (Direct mathematical or logical contradiction on the same subject, metric, denominator, unit, scope, and overlapping time period)
2. POTENTIAL_INCONSISTENCY (Policy tension, changing definitions/accounting basis like net vs operating profit, percentage points vs relative %, or chronological/phase ambiguity requiring clarification)
3. MATH_OR_DATE_ERROR (Incorrect percentage math like 1,000 -> 850 reported as -20% instead of -15%; elapsed duration math errors like Jan 2022 -> Mar 2025 called "exactly 3 years" or "4 full years"; target deadline mismatch like 3 years vs 2-year target)
4. LOGICAL_OR_STATISTICAL_GAP (Small/unrepresentative sample without methodology, ambiguous metric denominator, unsupported conclusion without comparative evidence, implementation gap without concrete measures, counter-evidence ignored)

STRICT COMPATIBILITY RULES (PREVENT FALSE POSITIVES):
- NEVER compare unrelated metrics (e.g., revenue growth vs customer count, preference % vs usage growth %, expense categories vs future workforce plan, district count vs student count, calendar day numbers vs counts).
- NEVER flag cumulative totals over time (e.g., 500,000 students by Dec 2024 vs 650,000 by Mar 2025; 10 -> 25 -> 40 districts) as contradictions.
- NEVER flag 20th-century vs 2022 claims as internal contradictions.
- For percentage-point vs relative-% differences (e.g., 70% to 85% described as 15% vs 21.4%), classify as POTENTIAL_INCONSISTENCY (terminological ambiguity), NOT INTERNAL_CONFLICT.

Return ONLY valid JSON:
{{
  "conflicts": [
    {{
      "claim_a_id": "C1",
      "claim_b_id": "C2",
      "status": "INTERNAL_CONFLICT | POTENTIAL_INCONSISTENCY | MATH_OR_DATE_ERROR | LOGICAL_OR_STATISTICAL_GAP",
      "claim": "Concise finding title",
      "quote": "Quote A | Quote B",
      "comparison_basis": "Subject, metric, unit, period, and scope compared",
      "explanation": "Clear reasoning explaining why this finding is valid.",
      "confidence": "HIGH | MEDIUM | LOW",
      "recommended_correction": "Specific clarification or correction needed"
    }}
  ]
}}

EXTRACTED CLAIMS ACROSS DOCUMENT:
{claims_json}

OTHER UPLOADED DOCUMENTS:
{other_docs}
"""

VERIFY_CLAIMS_PROMPT = """Verify each extracted claim below against established facts and the RELEVANT AUTHORITATIVE SOURCES provided.

STRICT RULES:
1. If a claim has is_externally_verifiable=false (e.g., internal figures of an unnamed company/department), set status="NOT_EXTERNALLY_VERIFIABLE" and explain that internal/fictional records cannot be checked externally without primary filings.
2. Only cite a source_url from AUTHORITATIVE SOURCES below if that source ACTUALLY discusses and provides evidence for that specific claim. Never attach unrelated articles as evidence!
3. Use "UNVERIFIED" whenever retrieved sources are insufficient and domain consensus does not establish truth/falsity.
4. Use "FACTUALLY_INCONSISTENT" only when well-established scientific/historical facts or relevant authoritative sources clearly refute the claim.

Return ONLY valid JSON:
{{
  "summary": "Brief assessment of factual verification and analytical findings.",
  "results": [
    {{
      "claim_id": "C1",
      "status": "SUPPORTED | FACTUALLY_INCONSISTENT | UNVERIFIED | NOT_EXTERNALLY_VERIFIABLE",
      "confidence": "HIGH | MEDIUM | LOW",
      "evidence_strength": "Strong | Moderate | Weak | None | Contradictory",
      "explanation": "Specific factual reasoning.",
      "evidence_summary": "Relevant evidence or why evidence is absent/not applicable.",
      "recommended_correction": "Optional suggested correction or null",
      "source_url": "Relevant URL from AUTHORITATIVE SOURCES or null",
      "source_name": "Underlying publication/institution name or null"
    }}
  ]
}}

CLAIMS TO VERIFY:
{claims_json}

AUTHORITATIVE SOURCES:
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

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}


@dataclass
class TypedQuantity:
    value: float
    raw: str
    unit_family: str  # PERCENT | CURRENCY | DURATION_YEARS | PPM | COUNT_PEOPLE | COUNT_GEO | GENERIC
    metric_tag: str
    direction: str  # UP | DOWN | STATE


class _LLMClaimSchema(BaseModel):
    exact_text: str = ""
    subject: Optional[str] = "Unknown"
    relationship: Optional[str] = "states"
    time_period: Optional[str] = None
    value_and_unit: Optional[str] = None
    metric_and_denominator: Optional[str] = None
    geographic_scope: Optional[str] = None
    population_or_group: Optional[str] = None
    conditions: Optional[str] = None
    is_externally_verifiable: bool = True
    search_query: Optional[str] = None


class _LLMExtractSchema(BaseModel):
    claims: List[_LLMClaimSchema] = Field(default_factory=list)


class _LLMConflictItemSchema(BaseModel):
    claim_a_id: Optional[str] = None
    claim_b_id: Optional[str] = None
    status: Optional[str] = "INTERNAL_CONFLICT"
    claim: Optional[str] = "Conflict detected"
    quote: Optional[str] = ""
    comparison_basis: Optional[str] = None
    explanation: Optional[str] = ""
    confidence: Optional[str] = "MEDIUM"
    recommended_correction: Optional[str] = None


class _LLMConflictsSchema(BaseModel):
    conflicts: List[_LLMConflictItemSchema] = Field(default_factory=list)


class _LLMVerifyItemSchema(BaseModel):
    claim_id: Optional[str] = None
    claim: Optional[str] = None
    status: Optional[str] = "UNVERIFIED"
    confidence: Optional[str] = "MEDIUM"
    evidence_strength: Optional[str] = None
    explanation: Optional[str] = ""
    evidence_summary: Optional[str] = None
    recommended_correction: Optional[str] = None
    source_url: Optional[str] = None
    source_name: Optional[str] = None


class _LLMVerifySchema(BaseModel):
    summary: Optional[str] = None
    results: List[_LLMVerifyItemSchema] = Field(default_factory=list)


def _extract_balanced_json(text: str) -> str:
    """Extracts the outermost JSON object from text, ignoring fences and surrounding prose."""
    cleaned = text.strip().lstrip("\ufeff")
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned)
    start = cleaned.find("{")
    if start == -1:
        return cleaned
    depth = 0
    in_str = False
    esc = False
    end = -1
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
    return cleaned[start : end + 1] if end != -1 else cleaned[start:]


def _recover_truncated_json_array(candidate: str) -> Optional[Dict[str, Any]]:
    """Recovers complete objects from a truncated JSON array (e.g. cut off by max_tokens)."""
    for array_key in ("claims", "conflicts", "results"):
        m = re.search(rf'"{array_key}"\s*:\s*\[', candidate)
        if not m:
            continue
        arr_start = m.end()
        items: List[Any] = []
        i = arr_start
        while i < len(candidate):
            obj_start = candidate.find("{", i)
            if obj_start == -1:
                break
            depth = 0
            in_str = False
            esc = False
            obj_end = -1
            for j in range(obj_start, len(candidate)):
                ch = candidate[j]
                if esc:
                    esc = False
                    continue
                if ch == "\\":
                    esc = True
                    continue
                if ch == '"':
                    in_str = not in_str
                    continue
                if not in_str:
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            obj_end = j
                            break
            if obj_end == -1:
                break
            obj_str = re.sub(r",\s*([}\]])", r"\1", candidate[obj_start : obj_end + 1])
            try:
                items.append(json.loads(obj_str, strict=False))
            except Exception:
                pass
            i = obj_end + 1
        if items:
            return {array_key: items}
    return None


def _escape_unescaped_inner_quotes(text: str) -> str:
    """Escapes interior double quotes inside JSON string values when not followed by :, ,, }, or ]."""
    out: List[str] = []
    in_str = False
    esc = False
    n = len(text)
    for i, ch in enumerate(text):
        if esc:
            out.append(ch)
            esc = False
            continue
        if ch == "\\":
            out.append(ch)
            esc = True
            continue
        if ch == '"':
            if not in_str:
                in_str = True
                out.append(ch)
            else:
                j = i + 1
                while j < n and text[j] in " \t\r\n":
                    j += 1
                next_ch = text[j] if j < n else ""
                if next_ch in (":", ",", "}", "]", ""):
                    in_str = False
                    out.append(ch)
                else:
                    out.append('\\"')
        else:
            out.append(ch)
    return "".join(out)


def _repair_common_json_issues(candidate: str) -> str:
    repaired = re.sub(r",\s*([}\]])", r"\1", candidate)
    repaired = repaired.replace("\u201c", '\\"').replace("\u201d", '\\"')
    repaired = re.sub(r"\}\s*\{", "}, {", repaired)
    repaired = re.sub(r'("\s*)\n(\s*")', r'\1,\n\2', repaired)
    repaired = _escape_unescaped_inner_quotes(repaired)
    return repaired


def _parse_json_payload(raw_text: str) -> Dict[str, Any]:
    if not raw_text or not raw_text.strip():
        raise json.JSONDecodeError("Empty response", "", 0)

    candidate = _extract_balanced_json(raw_text)
    for attempt_str in (candidate, _repair_common_json_issues(candidate)):
        try:
            data = json.loads(attempt_str, strict=False)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass

    recovered = _recover_truncated_json_array(candidate)
    if recovered is not None:
        return recovered

    return json.loads(candidate, strict=False)


def _strip_calendar_dates(text: str) -> str:
    """Removes calendar dates (e.g. '15 March 2025', 'January 1, 2022', 'March 2025') before quantity extraction."""
    month_pat = r"(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
    out = re.sub(rf"\b\d{{1,2}}\s+{month_pat}(?:\s+\d{{4}})?\b", " <DATE> ", text, flags=re.I)
    out = re.sub(rf"\b{month_pat}\s+\d{{1,2}}(?:,\s*\d{{4}}|\s+\d{{4}})?\b", " <DATE> ", out, flags=re.I)
    out = re.sub(rf"\b{month_pat}\s+\d{{4}}\b", " <DATE> ", out, flags=re.I)
    out = re.sub(r"\b(?:1[0-9]|20)\d{2}\b", " <YEAR> ", out)
    return out


def _extract_calendar_dates(text: str) -> List[Tuple[dt.date, str]]:
    month_pat = r"(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
    found: List[Tuple[dt.date, str]] = []
    for m in re.finditer(rf"\b(\d{{1,2}})\s+{month_pat}\s+((?:1[0-9]|20)\d{{2}})\b", text, flags=re.I):
        day, mon, yr = int(m.group(1)), _MONTHS[m.group(2).lower()], int(m.group(3))
        try:
            found.append((dt.date(yr, mon, day), m.group(0)))
        except ValueError:
            pass
    for m in re.finditer(rf"\b{month_pat}\s+(\d{{1,2}}),?\s+((?:1[0-9]|20)\d{{2}})\b", text, flags=re.I):
        mon, day, yr = _MONTHS[m.group(1).lower()], int(m.group(2)), int(m.group(3))
        try:
            found.append((dt.date(yr, mon, day), m.group(0)))
        except ValueError:
            pass
    return found


def parse_time_range(text: Optional[str]) -> Optional[Tuple[int, int]]:
    if not text:
        return None
    s = text.lower()

    cent_match = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\s+century\b", s)
    if cent_match:
        c = int(cent_match.group(1))
        return ((c - 1) * 100 + 1, c * 100)

    after_match = re.search(r"\bafter\s+((?:1[0-9]|20)\d{2})\b", s)
    if after_match:
        y = int(after_match.group(1))
        return (y + 1, 2100)

    before_match = re.search(r"\bbefore\s+((?:1[0-9]|20)\d{2})\b", s)
    if before_match:
        y = int(before_match.group(1))
        return (0, y - 1)

    years = [int(y) for y in re.findall(r"\b(?:1[0-9]|20)\d{2}\b", s)]
    if years:
        return (min(years), max(years))
    return None


def time_periods_overlap(period_a: Optional[str], period_b: Optional[str]) -> bool:
    ra = parse_time_range(period_a)
    rb = parse_time_range(period_b)
    if ra is None or rb is None:
        return True
    return not (ra[1] < rb[0] or rb[1] < ra[0])


def metrics_are_incompatible(metric_a: Optional[str], metric_b: Optional[str]) -> bool:
    if not metric_a or not metric_b:
        return False
    ma = metric_a.lower()
    mb = metric_b.lower()
    per_unit_markers = ("per unit", "requirement", "productivity", "intensity", "efficiency")
    share_markers = ("share", "employment", "workforce", "portion", "percentage of total", "preference", "usage")
    a_unit = any(k in ma for k in per_unit_markers)
    b_unit = any(k in mb for k in per_unit_markers)
    a_share = any(k in ma for k in share_markers)
    b_share = any(k in mb for k in share_markers)
    if (a_unit and b_share) or (b_unit and a_share):
        return True
    return False


def _infer_metric_tag(window_lower: str) -> str:
    tag_rules = [
        ("preference", ("prefer", "preference")),
        ("usage_growth", ("usage", "ridership", "journeys")),
        ("sales_volume", ("sales volume", "units sold")),
        ("operating_profit_margin", ("operating profit margin", "operating margin")),
        ("operating_profit", ("operating profit", "operating income")),
        ("revenue", ("consolidated revenue", "total revenue", "revenue", "turnover")),
        ("budget", ("budget", "funding", "allocation")),
        ("operating_expenses", ("operating expense", "operating expenditure", "total expense")),
        ("employee_expenses", ("employee expense", "employee-related expense", "employee expenditure", "payroll")),
        ("marketing_expenses", ("marketing expense", "marketing expenditure")),
        ("admin_expenses", ("administrative expense", "admin expense")),
        ("retention", ("retention",)),
        ("customer_base", ("customer base", "customers", "subscribers", "users")),
        ("customer_acquisition", ("customer acquisition",)),
        ("workforce", ("workforce", "headcount", "staff")),
        ("coverage", ("coverage",)),
        ("districts", ("district",)),
        ("students", ("student", "beneficiar")),
        ("co2", ("co2", "carbon dioxide")),
        ("population", ("population",)),
        ("wind_electricity", ("wind",)),
        ("nuclear_electricity", ("nuclear",)),
        ("solar_electricity", ("solar",)),
        ("sample_size", ("survey", "respondents", "individuals sampled", "conducted among")),
    ]
    for tag, markers in tag_rules:
        if any(m in window_lower for m in markers):
            return tag
    return "general"


def _infer_direction(window_lower: str) -> str:
    if any(w in window_lower for w in ("increase", "increased", "grew", "growth", "rose", "rise", "expand", "improved", "up ")):
        return "UP"
    if any(w in window_lower for w in ("decrease", "decreased", "decline", "declined", "fell", "fall", "drop", "dropped", "reduce", "reduced", "down ")):
        return "DOWN"
    return "STATE"


def _extract_typed_quantities(sentence: str) -> List[TypedQuantity]:
    """Extracts numbers ONLY with strict unit_family and local metric_tag (dates stripped)."""
    stripped = _strip_calendar_dates(sentence)
    quantities: List[TypedQuantity] = []

    word_to_num = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    # Match numeric expressions with optional currency prefix and trailing unit words
    pat = re.compile(
        r"(?:(\$|\u20ac|\u00a3|\u20b9)\s*)?(?<![A-Za-z])(\d[\d,]*(?:\.\d+)?)\s*"
        r"(%|percent|percentage\s+points?|ppm|crore|lakh|billion|million|thousand|"
        r"years?|months?|districts?|students?|beneficiaries|customers?|users?|respondents?|individuals?)?",
        flags=re.I,
    )
    for m in pat.finditer(stripped):
        cur_sym = m.group(1) or ""
        num_str = m.group(2).replace(",", "")
        unit_word = (m.group(3) or "").lower().strip()
        try:
            val = float(num_str)
        except ValueError:
            continue

        start_w = max(0, m.start() - 80)
        end_w = min(len(stripped), m.end() + 80)
        ctx = stripped[start_w:end_w].lower()

        if cur_sym or unit_word in ("crore", "lakh"):
            unit_family = "CURRENCY"
        elif "%" in unit_word or "percent" in unit_word:
            unit_family = "PERCENT"
        elif unit_word == "ppm":
            unit_family = "PPM"
        elif unit_word.startswith(("year", "month")):
            unit_family = "DURATION_YEARS"
        elif unit_word.startswith("district"):
            unit_family = "COUNT_GEO"
        elif unit_word.startswith(("student", "beneficiar", "customer", "user", "respondent", "individual")) or any(
            w in ctx for w in ("students", "customers", "respondents", "individuals", "beneficiaries")
        ):
            unit_family = "COUNT_PEOPLE"
        elif unit_word in ("billion", "million", "thousand"):
            unit_family = "COUNT_PEOPLE" if "population" in ctx else "COUNT_SCALED"
        else:
            unit_family = "GENERIC"

        metric_tag = _infer_metric_tag(ctx)
        direction = _infer_direction(ctx)
        quantities.append(
            TypedQuantity(
                value=val,
                raw=m.group(0).strip(),
                unit_family=unit_family,
                metric_tag=metric_tag,
                direction=direction,
            )
        )

    # Also capture spelled-out durations like "three years", "four full years", "two years"
    for m in re.finditer(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:full\s+)?years?\b", stripped, flags=re.I):
        val = float(word_to_num[m.group(1).lower()])
        ctx = stripped[max(0, m.start() - 40) : min(len(stripped), m.end() + 40)].lower()
        quantities.append(
            TypedQuantity(
                value=val,
                raw=m.group(0),
                unit_family="DURATION_YEARS",
                metric_tag=_infer_metric_tag(ctx),
                direction="STATE",
            )
        )

    return quantities


def _extract_sentences(text: str) -> List[str]:
    raw = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    return [s.strip() for s in raw if len(s.strip()) >= 12]


def _content_tokens(sentence: str) -> set[str]:
    words = re.findall(r"[a-z]{4,}", sentence.lower())
    return {w for w in words if w not in _STOPWORDS}


def _check_date_duration_errors(sentences: Sequence[str]) -> List[FactCheckClaimItem]:
    """Detects date-arithmetic inconsistencies between launch/report dates and stated elapsed years."""
    findings: List[FactCheckClaimItem] = []
    launch_date: Optional[Tuple[dt.date, str]] = None
    report_date: Optional[Tuple[dt.date, str]] = None

    for s in sentences:
        sl = s.lower()
        dates = _extract_calendar_dates(s)
        if not dates:
            continue
        if any(k in sl for k in ("launched on", "started on", "began on")):
            launch_date = dates[0]
        if any(k in sl for k in ("published on", "report date", "published in")) or (
            "published" in sl and len(dates) >= 1
        ):
            report_date = dates[0]

    if not launch_date or not report_date or report_date[0] <= launch_date[0]:
        return findings

    actual_days = (report_date[0] - launch_date[0]).days
    actual_years = actual_days / 365.25

    for s in sentences:
        sl = s.lower()
        word_to_num = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
        m = re.search(
            r"\b(exactly|completed)\s+(one|two|three|four|five|six|\d+)\s+(?:full\s+)?years?\b",
            sl,
        )
        if not m:
            continue
        mode_word = m.group(1)
        raw_num = m.group(2)
        stated_years = float(word_to_num.get(raw_num, raw_num))

        if mode_word == "exactly" and abs(actual_years - stated_years) > 0.08:
            findings.append(
                FactCheckClaimItem(
                    claim=f"Date-calculation error: '{m.group(0)}' conflicts with {launch_date[1]} to {report_date[1]}",
                    quote=s[:240],
                    status=FactCheckStatus.MATH_OR_DATE_ERROR,
                    explanation=(
                        f"Between {launch_date[1]} and {report_date[1]}, actual elapsed time is ~{actual_years:.2f} years "
                        f"({actual_days} days), not exactly {stated_years:g} years."
                    ),
                    confidence="HIGH",
                    recommended_correction=f"State the actual elapsed duration (~{int(actual_years)} years and {int((actual_years % 1)*12)} months).",
                )
            )
        elif mode_word == "completed" and actual_years + 0.01 < stated_years:
            findings.append(
                FactCheckClaimItem(
                    claim=f"Date-calculation error: '{m.group(0)}' had not elapsed by {report_date[1]}",
                    quote=s[:240],
                    status=FactCheckStatus.MATH_OR_DATE_ERROR,
                    explanation=(
                        f"From {launch_date[1]} to {report_date[1]} is ~{actual_years:.2f} years, so {stated_years:g} full years had not elapsed."
                    ),
                    confidence="HIGH",
                    recommended_correction=f"Correct elapsed duration to {int(actual_years)} completed years.",
                )
            )
    return findings


def _check_percentage_and_math(sentences: Sequence[str]) -> List[FactCheckClaimItem]:
    """Verifies arithmetic consistency on 'from A to B' / 'B vs previous A' percentage changes and pp vs %."""
    findings: List[FactCheckClaimItem] = []
    for idx, s in enumerate(sentences):
        sl = _strip_calendar_dates(s).lower()
        # 1. Currency or count change with stated percentage: "850 crore ... 20% decline compared with 1,000 crore"
        m_rev = re.search(
            r"(?:\$|\u20ac|\u00a3|\u20b9)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:crore|lakh|million|billion)?.*?"
            r"(\d+(?:\.\d+)?)\s*%\s*(decline|decrease|drop|increase|growth|rise).*?"
            r"(?:previous|from|compared\s+with).*?(?:\$|\u20ac|\u00a3|\u20b9)?\s*(\d[\d,]*(?:\.\d+)?)",
            sl,
        )
        if m_rev:
            curr = float(m_rev.group(1).replace(",", ""))
            stated_pct = float(m_rev.group(2))
            dir_word = m_rev.group(3)
            prev = float(m_rev.group(4).replace(",", ""))
            if prev > 0 and curr != prev:
                actual_pct = abs((curr - prev) / prev * 100.0)
                if abs(actual_pct - stated_pct) > 1.5:
                    findings.append(
                        FactCheckClaimItem(
                            claim=f"Arithmetic mismatch: {prev:g} to {curr:g} is {actual_pct:.1f}%, not {stated_pct:g}% {dir_word}",
                            quote=s[:240],
                            status=FactCheckStatus.MATH_OR_DATE_ERROR,
                            explanation=(
                                f"Computing the percentage change from {prev:g} to {curr:g} gives {actual_pct:.1f}%, "
                                f"which contradicts the stated {stated_pct:g}% {dir_word}."
                            ),
                            confidence="HIGH",
                            recommended_correction=f"Correct the percentage figure to {actual_pct:.1f}% or verify the underlying base figure.",
                        )
                    )

        # 2. Percentage-point vs relative percentage ambiguity ("from 70% to 85%" + "15%" + "21.4%")
        m_pp = re.search(r"from\s+(\d+(?:\.\d+)?)\s*%\s+to\s+(\d+(?:\.\d+)?)\s*%", sl)
        if m_pp:
            a, b = float(m_pp.group(1)), float(m_pp.group(2))
            if a > 0 and b > a:
                pp_diff = round(b - a, 2)
                rel_pct = round((b - a) / a * 100.0, 1)
                context_window = " ".join(sentences[idx : min(len(sentences), idx + 4)]).lower()
                has_pp = re.search(rf"\b{pp_diff:g}\s*%", context_window)
                has_rel = re.search(rf"\b{rel_pct:.1f}\s*%", context_window)
                if has_pp and has_rel:
                    findings.append(
                        FactCheckClaimItem(
                            claim=f"Statistical terminology ambiguity: {pp_diff:g}% (percentage points) vs {rel_pct:.1f}% (relative increase)",
                            quote=" ".join(sentences[idx : min(len(sentences), idx + 3)])[:250],
                            status=FactCheckStatus.POTENTIAL_INCONSISTENCY,
                            explanation=(
                                f"Moving from {a:g}% to {b:g}% is both a {pp_diff:g} percentage-point gain and a {rel_pct:.1f}% relative increase. "
                                "Using '%' for both without stating 'percentage points' creates ambiguity, though both calculations are mathematically valid."
                            ),
                            confidence="HIGH",
                            recommended_correction=f"Clarify '{pp_diff:g} percentage points' vs '{rel_pct:.1f}% relative increase'.",
                        )
                    )
    return findings


def _check_coverage_and_targets(sentences: Sequence[str]) -> List[FactCheckClaimItem]:
    """Detects 100% coverage vs unimplemented exceptions, and target deadline vs achievement conflicts."""
    findings: List[FactCheckClaimItem] = []

    # 1. 100% coverage vs N unimplemented exceptions
    for i, s1 in enumerate(sentences):
        s1l = s1.lower()
        if re.search(r"\b100\s*%\s+(?:[a-z]+\s+){0,2}(?:coverage|completion|implemented)\b", s1l):
            tok1 = _content_tokens(s1)
            for j, s2 in enumerate(sentences):
                if i == j:
                    continue
                s2l = s2.lower()
                if any(neg in s2l for neg in ("had not yet implemented", "not implemented", "failed to implement", "remain uncovered", "excluded")):
                    if len(tok1 & _content_tokens(s2)) >= 1 and time_periods_overlap(s1, s2):
                        findings.append(
                            FactCheckClaimItem(
                                claim="Direct contradiction: 100% coverage claimed despite unimplemented units",
                                quote=f"{s1} | {s2}"[:250],
                                status=FactCheckStatus.INTERNAL_CONFLICT,
                                explanation=(
                                    "One statement claims 100% coverage while another acknowledges specific units had not yet implemented the program."
                                ),
                                confidence="HIGH",
                                recommended_correction="Reconcile the coverage percentage or state the exact exception scope.",
                            )
                        )
                        break

    # 2. Target deadline mismatch ("within N years" achieved vs "original target ... within M years")
    word_to_num = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
    for i, s1 in enumerate(sentences):
        s1l = s1.lower()
        if "achieved" in s1l and "within" in s1l:
            m1 = re.search(r"within\s+(one|two|three|four|five|\d+)\s+years?", s1l)
            if not m1:
                continue
            achieved_yrs = float(word_to_num.get(m1.group(1), m1.group(1)))
            for j, s2 in enumerate(sentences):
                if i == j:
                    continue
                s2l = s2.lower()
                if any(k in s2l for k in ("original target", "originally supposed", "original objective", "initial target")):
                    m2 = re.search(r"within\s+(one|two|three|four|five|\d+)\s+years?", s2l)
                    if m2:
                        target_yrs = float(word_to_num.get(m2.group(1), m2.group(1)))
                        if achieved_yrs > target_yrs:
                            findings.append(
                                FactCheckClaimItem(
                                    claim=f"Target-vs-achievement conflict: claimed success in {achieved_yrs:g} years vs original {target_yrs:g}-year deadline",
                                    quote=f"{s1} | {s2}"[:250],
                                    status=FactCheckStatus.INTERNAL_CONFLICT,
                                    explanation=(
                                        f"Completing the objective in {achieved_yrs:g} years does not satisfy an original {target_yrs:g}-year target."
                                    ),
                                    confidence="HIGH",
                                    recommended_correction="Acknowledge the deadline delay rather than claiming full adherence to the original target.",
                                )
                            )
    return findings


def _detect_logical_and_statistical_gaps(sentences: Sequence[str]) -> List[FactCheckClaimItem]:
    """Detects general evidential, statistical, policy, and causal reasoning gaps."""
    gaps: List[FactCheckClaimItem] = []
    for s in sentences:
        sl = s.lower()
        if re.search(r"\bonly\s+\d+\s+(?:individuals|respondents|people|participants)\b", sl) or (
            "no information" in sl and any(k in sl for k in ("sampling", "methodology", "demographic"))
        ):
            gaps.append(
                FactCheckClaimItem(
                    claim="Insufficient statistical methodology / sample reliability",
                    quote=s[:240],
                    status=FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP,
                    explanation="Survey results lack sampling methodology, demographic distribution, or representative scale details.",
                    confidence="HIGH",
                    recommended_correction="Provide sampling method, margin of error, and demographic breakdown.",
                )
            )
        elif any(k in sl for k in ("has not clarified whether", "did not clarify whether", "does not explain whether")):
            gaps.append(
                FactCheckClaimItem(
                    claim="Ambiguous metric or accounting definition",
                    quote=s[:240],
                    status=FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP,
                    explanation="Key terms or denominators are undefined, preventing reliable quantitative interpretation.",
                    confidence="HIGH",
                    recommended_correction="Explicitly specify the exact measurement unit, numerator, and denominator.",
                )
            )
        elif any(k in sl for k in ("no comparative data", "no independent research", "no complete breakdown")) or (
            "despite these uncertainties" in sl and "concluded" in sl
        ):
            gaps.append(
                FactCheckClaimItem(
                    claim="Unsupported conclusion without comparative evidence or complete breakdown",
                    quote=s[:240],
                    status=FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP,
                    explanation="A strong success/causal conclusion is asserted while acknowledging missing comparative data or breakdown.",
                    confidence="HIGH",
                    recommended_correction="Supply comparative baselines or full category breakdowns before asserting causality or success.",
                )
            )
        elif "has not announced any concrete measures" in sl or (
            "nevertheless expects" in sl and "without" in " ".join(sentences)
        ):
            gaps.append(
                FactCheckClaimItem(
                    claim="Policy implementation gap",
                    quote=s[:240],
                    status=FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP,
                    explanation="Policy goals rely on behavioral shifts without specifying concrete operational, financial, or infrastructure measures.",
                    confidence="MEDIUM",
                    recommended_correction="Specify concrete implementation mechanisms and measurable milestones.",
                )
            )
        elif "for the first time in" in sl:
            gaps.append(
                FactCheckClaimItem(
                    claim="Potential accounting-basis conflict on 'first-time' milestone",
                    quote=s[:240],
                    status=FactCheckStatus.POTENTIAL_INCONSISTENCY,
                    explanation="Claiming a milestone 'for the first time' requires verifying whether earlier records used the same metric (e.g., operating vs net profit).",
                    confidence="MEDIUM",
                    recommended_correction="Clarify the exact accounting/measurement definition.",
                )
            )
    return gaps


def detect_local_internal_conflicts(doc_text: str) -> List[FactCheckClaimItem]:
    """
    Deterministic conflict & analytical scanner using STRICT unit-family,
    metric-family, and time-overlap compatibility gates (zero naked number comparisons).
    """
    sentences = _extract_sentences(doc_text)
    findings: List[FactCheckClaimItem] = []
    seen_claims = set()

    def _add(item: FactCheckClaimItem) -> None:
        key = item.claim.lower().strip()
        if key not in seen_claims:
            seen_claims.add(key)
            findings.append(item)

    # Run general math, date-duration, and coverage rules
    for item in _check_date_duration_errors(sentences):
        _add(item)
    for item in _check_percentage_and_math(sentences):
        _add(item)
    for item in _check_coverage_and_targets(sentences):
        _add(item)

    # Compare typed quantities ONLY within identical unit_family, identical metric_tag, and overlapping time
    sent_quants = [(s, _extract_typed_quantities(s)) for s in sentences]
    for i in range(len(sent_quants)):
        s1, q1_list = sent_quants[i]
        if not q1_list:
            continue
        for j in range(i + 1, len(sent_quants)):
            s2, q2_list = sent_quants[j]
            if not q2_list:
                continue
            if not time_periods_overlap(s1, s2):
                continue

            # Check each pair of quantities with matching unit_family and matching specific metric_tag
            for q1 in q1_list:
                for q2 in q2_list:
                    if q1.unit_family != q2.unit_family:
                        continue
                    if q1.metric_tag == "general" or q2.metric_tag == "general":
                        continue
                    if q1.metric_tag != q2.metric_tag:
                        continue
                    if q1.value == q2.value and q1.direction == q2.direction:
                        continue

                    # Same subject/metric, same unit, overlapping time, incompatible direction/value
                    if (
                        (q1.direction == "UP" and q2.direction == "DOWN")
                        or (q1.direction == "DOWN" and q2.direction == "UP")
                        or (q1.direction == "STATE" and q2.direction in ("UP", "DOWN") and q1.metric_tag == "co2")
                        or (q1.value != q2.value and q1.direction == q2.direction and q1.metric_tag in ("revenue", "co2", "budget") and len(_content_tokens(s1) & _content_tokens(s2)) >= 2)
                    ):
                        _add(
                            FactCheckClaimItem(
                                claim=f"Conflicting {q1.metric_tag.replace('_', ' ')} figures ({q1.raw} vs {q2.raw})",
                                quote=f"{s1} | {s2}"[:250],
                                status=FactCheckStatus.INTERNAL_CONFLICT,
                                explanation=(
                                    f"Both statements measure {q1.metric_tag.replace('_', ' ')} ({q1.unit_family}) "
                                    f"over an overlapping scope/time period with incompatible values or directions ({q1.raw} vs {q2.raw})."
                                ),
                                confidence="HIGH",
                                recommended_correction="Reconcile the conflicting measurements or clarify whether different scopes/metrics apply.",
                            )
                        )

    # Check impossible combined electricity/share totals (>100%)
    for i, (s1, q1_list) in enumerate(sent_quants):
        for q1 in q1_list:
            if q1.unit_family == "PERCENT" and q1.metric_tag in ("wind_electricity", "solar_electricity", "nuclear_electricity"):
                for j in range(i + 1, len(sent_quants)):
                    s2, q2_list = sent_quants[j]
                    if not time_periods_overlap(s1, s2):
                        continue
                    for q2 in q2_list:
                        if (
                            q2.unit_family == "PERCENT"
                            and q2.metric_tag in ("wind_electricity", "solar_electricity", "nuclear_electricity")
                            and q2.metric_tag != q1.metric_tag
                            and (q1.value + q2.value) > 100.0
                        ):
                            _add(
                                FactCheckClaimItem(
                                    claim=f"Impossible combined share ({q1.raw} + {q2.raw} > 100%)",
                                    quote=f"{s1} | {s2}"[:250],
                                    status=FactCheckStatus.INTERNAL_CONFLICT,
                                    explanation=f"Combined shares ({q1.value:g}% + {q2.value:g}% = {q1.value + q2.value:g}%) exceed 100% within the same period.",
                                    confidence="HIGH",
                                    recommended_correction="Verify the shares or base totals so components do not exceed 100%.",
                                )
                            )

    # Add logical & statistical weakness findings
    for gap in _detect_logical_and_statistical_gaps(sentences):
        _add(gap)

    return findings


def _fallback_extract_claims(chunks: Sequence[ChunkRecord]) -> List[ExtractedClaim]:
    claims: List[ExtractedClaim] = []
    idx = 1
    for ch in chunks:
        for sent in _extract_sentences(ch.content):
            if len(sent) < 20:
                continue
            tr = parse_time_range(sent)
            quants = _extract_typed_quantities(sent)
            claims.append(
                ExtractedClaim(
                    claim_id=f"C{idx}",
                    exact_text=sent[:260],
                    subject=ch.section_heading or "Document Statement",
                    relationship="asserts",
                    time_period=f"{tr[0]}-{tr[1]}" if tr else None,
                    value_and_unit=", ".join(q.raw for q in quants) if quants else None,
                    is_externally_verifiable=is_externally_verifiable_text(sent),
                    section_heading=ch.section_heading,
                    page_number=ch.page_number,
                    paragraph_index=ch.paragraph_index,
                )
            )
            idx += 1
    return claims


def _build_audit_trail(
    internal_items: Sequence[FactCheckClaimItem],
    factual_items: Sequence[FactCheckClaimItem],
) -> List[AuditTrailEntry]:
    trail: List[AuditTrailEntry] = []
    c_idx = 1
    for item in internal_items:
        fid = item.finding_id or f"INT-{c_idx:03d}"
        item.finding_id = fid
        parts = item.quote.split(" | ", 1) if " | " in item.quote else [item.quote, None]
        trail.append(
            AuditTrailEntry(
                finding_id=fid,
                claim_a=parts[0] or item.claim,
                claim_b=parts[1] if len(parts) > 1 else None,
                comparison_basis=item.evidence_summary or "Document-wide semantic, unit, and temporal check",
                classification=item.status.value,
                confidence=item.confidence or "MEDIUM",
                reason=item.explanation,
                recommended_correction=item.recommended_correction,
            )
        )
        c_idx += 1

    f_idx = 1
    for item in factual_items:
        if item.status == FactCheckStatus.UNVERIFIED and not item.source_url:
            continue
        fid = item.finding_id or f"EXT-{f_idx:03d}"
        item.finding_id = fid
        trail.append(
            AuditTrailEntry(
                finding_id=fid,
                claim_a=item.claim,
                claim_b=None,
                comparison_basis=f"External check ({item.source_name or 'Domain knowledge'})",
                classification=item.status.value,
                confidence=item.confidence or "MEDIUM",
                reason=item.explanation,
                recommended_correction=item.recommended_correction,
            )
        )
        f_idx += 1
    return trail


class DocumentFactChecker:
    def __init__(self, db: DatabaseEngine, router: Optional[MultiProviderAIRouter] = None) -> None:
        self.db = db
        self.router = router or MultiProviderAIRouter()

    async def _generate_validated_json(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        ui_keys: Optional[ProviderKeys],
        diagnostics: Dict[str, Any],
        max_tokens: int = 4096,
    ) -> Tuple[BaseModel, str]:
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            effective_prompt = prompt if attempt == 0 else (
                prompt + "\n\nCRITICAL: Your previous output had invalid JSON syntax. Return strictly valid RFC-8259 JSON only, escaping all internal quotes."
            )
            try:
                raw_out, used = await self.router.generate(
                    effective_prompt, ui_keys=ui_keys, max_tokens=max_tokens, json_mode=True
                )
            except TypeError:
                raw_out, used = await self.router.generate(
                    effective_prompt, ui_keys=ui_keys, max_tokens=max_tokens
                )
            try:
                raw_dict = _parse_json_payload(raw_out)
                validated = schema_cls.model_validate(raw_dict)
                diagnostics["parse_status"] = "parsed_repaired" if attempt > 0 else "parsed_ok"
                diagnostics["schema_validation_status"] = "valid"
                diagnostics["retries"] = diagnostics.get("retries", 0) + attempt
                return validated, used
            except (json.JSONDecodeError, ValidationError) as exc:
                last_exc = exc
                diagnostics["parse_status"] = "failed"
                diagnostics["schema_validation_status"] = "invalid"
                diagnostics["failure_reason"] = str(exc)
                diagnostics["retries"] = diagnostics.get("retries", 0) + 1
        assert last_exc is not None
        if isinstance(last_exc, ValidationError):
            raise json.JSONDecodeError(str(last_exc), "", 0)
        raise last_exc

    def _chunks_from_doc(self, doc: Dict[str, Any]) -> List[ChunkRecord]:
        doc_id = doc["id"]
        raw_chunks = doc.get("chunks") or []
        if raw_chunks:
            return [
                ChunkRecord(
                    id=c.get("id", ""),
                    document_id=doc_id,
                    chunk_index=int(c.get("chunk_index", idx)),
                    page_number=int(c.get("page_number", 1)),
                    section_heading=c.get("section_heading"),
                    paragraph_index=int(c.get("paragraph_index", idx)),
                    content=c.get("content", ""),
                )
                for idx, c in enumerate(raw_chunks)
                if c.get("content")
            ]
        return split_into_chunks(doc_id, [(1, doc.get("raw_text", ""))])

    async def _extract_claims_ai(
        self,
        title: str,
        chunks: Sequence[ChunkRecord],
        ui_keys: Optional[ProviderKeys],
        diagnostics: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[ExtractedClaim], List[str], str]:
        batches: List[List[ChunkRecord]] = []
        cur_batch: List[ChunkRecord] = []
        cur_len = 0
        total_len = 0

        for ch in chunks:
            if MAX_EXTRACTION_CHARS is not None and total_len >= MAX_EXTRACTION_CHARS:
                break
            c_len = len(ch.content)
            if cur_batch and cur_len + c_len > EXTRACTION_BATCH_CHARS:
                batches.append(cur_batch)
                cur_batch = [ch]
                cur_len = c_len
            else:
                cur_batch.append(ch)
                cur_len += c_len
            total_len += c_len
        if cur_batch:
            batches.append(cur_batch)

        extracted: List[ExtractedClaim] = []
        search_queries: List[str] = []
        provider_used = ""
        claim_counter = 1

        for batch_idx, batch in enumerate(batches):
            formatted = [
                f"[Page {ch.page_number} | Heading: {ch.section_heading or 'General'}]\n{ch.content}"
                for ch in batch
            ]
            prompt = EXTRACT_CLAIMS_PROMPT.format(
                title=title,
                sections_text="\n\n---\n\n".join(formatted),
            )
            diag = diagnostics if diagnostics is not None else {}
            try:
                validated, used = await self._generate_validated_json(
                    prompt, _LLMExtractSchema, ui_keys, diag, max_tokens=4096
                )
                provider_used = used
                parsed = validated.model_dump()
            except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError):
                if batch_idx == 0:
                    raise
                break

            default_page = batch[0].page_number
            default_heading = batch[0].section_heading
            default_para = batch[0].paragraph_index

            for item in parsed.get("claims") or []:
                exact = str(item.get("exact_text") or "").strip()
                if not exact:
                    continue
                ext_ver = bool(item.get("is_externally_verifiable", True))
                if not is_externally_verifiable_text(exact):
                    ext_ver = False
                extracted.append(
                    ExtractedClaim(
                        claim_id=f"C{claim_counter}",
                        exact_text=exact,
                        subject=str(item.get("subject") or "Unknown").strip(),
                        relationship=str(item.get("relationship") or "states").strip(),
                        time_period=item.get("time_period"),
                        value_and_unit=item.get("value_and_unit"),
                        metric_and_denominator=item.get("metric_and_denominator"),
                        geographic_scope=item.get("geographic_scope"),
                        population_or_group=item.get("population_or_group"),
                        conditions=item.get("conditions"),
                        is_externally_verifiable=ext_ver,
                        section_heading=default_heading,
                        page_number=default_page,
                        paragraph_index=default_para,
                    )
                )
                sq = str(item.get("search_query") or "").strip()
                if ext_ver and sq and sq not in search_queries:
                    search_queries.append(sq)
                claim_counter += 1

        return extracted, search_queries, provider_used

    def _enforce_compatibility_gate(
        self,
        raw_conflicts: Sequence[Dict[str, Any]],
        claim_map: Dict[str, ExtractedClaim],
    ) -> List[FactCheckClaimItem]:
        out: List[FactCheckClaimItem] = []
        for rc in raw_conflicts:
            ca = claim_map.get(str(rc.get("claim_a_id") or ""))
            cb = claim_map.get(str(rc.get("claim_b_id") or ""))
            status_str = str(rc.get("status") or "INTERNAL_CONFLICT").upper().strip()
            try:
                status = FactCheckStatus(status_str)
            except ValueError:
                status = FactCheckStatus.INTERNAL_CONFLICT

            if status == FactCheckStatus.INTERNAL_CONFLICT and ca and cb:
                if not time_periods_overlap(ca.time_period, cb.time_period):
                    continue
                if metrics_are_incompatible(ca.metric_and_denominator, cb.metric_and_denominator):
                    continue

            # Prevent false contradiction when principal completion + monitoring/deployment continuation coexist
            if status == FactCheckStatus.INTERNAL_CONFLICT and ca and cb:
                comb = f"{ca.exact_text} {cb.exact_text}".lower()
                if any(k in comb for k in ("monitoring", "extended phase", "deployment")) and "completed" in comb:
                    status = FactCheckStatus.POTENTIAL_INCONSISTENCY

            out.append(
                FactCheckClaimItem(
                    claim=str(rc.get("claim") or "Finding").strip(),
                    quote=str(rc.get("quote") or "").strip(),
                    status=status,
                    explanation=str(rc.get("explanation") or "").strip(),
                    confidence=str(rc.get("confidence") or "MEDIUM").upper(),
                    evidence_summary=str(rc.get("comparison_basis") or "").strip() or None,
                    recommended_correction=str(rc.get("recommended_correction") or "").strip() or None,
                    section_heading=ca.section_heading if ca else None,
                    page_number=ca.page_number if ca else None,
                )
            )
        return out

    async def _analyze_contradictions_ai(
        self,
        claims: Sequence[ExtractedClaim],
        raw_text: str,
        other_docs_str: str,
        ui_keys: Optional[ProviderKeys],
        diagnostics: Optional[Dict[str, Any]] = None,
    ) -> List[FactCheckClaimItem]:
        if len(claims) < 2 and other_docs_str == "(None)":
            return detect_local_internal_conflicts(raw_text)

        claim_map = {c.claim_id: c for c in claims}
        compact_claims = [
            {
                "claim_id": c.claim_id,
                "exact_text": c.exact_text[:220],
                "subject": c.subject,
                "relationship": c.relationship,
                "time_period": c.time_period,
                "value_and_unit": c.value_and_unit,
                "metric_and_denominator": c.metric_and_denominator,
                "geographic_scope": c.geographic_scope,
                "section_heading": c.section_heading,
                "page_number": c.page_number,
            }
            for c in claims
        ]

        ai_items: List[FactCheckClaimItem] = []
        if len(compact_claims) <= 150:
            prompt = CONTRADICTION_ANALYSIS_PROMPT.format(
                claims_json=json.dumps(compact_claims, indent=1),
                other_docs=other_docs_str,
            )
            validated, _ = await self._generate_validated_json(
                prompt, _LLMConflictsSchema, ui_keys, diagnostics if diagnostics is not None else {}, max_tokens=4096
            )
            parsed = validated.model_dump()
            ai_items = self._enforce_compatibility_gate(parsed.get("conflicts") or [], claim_map)
        else:
            seen_keys = set()
            for start in range(0, len(compact_claims), 100):
                chunk_claims = compact_claims[start : start + 140]
                prompt = CONTRADICTION_ANALYSIS_PROMPT.format(
                    claims_json=json.dumps(chunk_claims, indent=1),
                    other_docs=other_docs_str,
                )
                try:
                    validated, _ = await self._generate_validated_json(
                        prompt, _LLMConflictsSchema, ui_keys, diagnostics if diagnostics is not None else {}, max_tokens=4096
                    )
                    parsed = validated.model_dump()
                    for item in self._enforce_compatibility_gate(parsed.get("conflicts") or [], claim_map):
                        k = item.claim.lower().strip()
                        if k not in seen_keys:
                            seen_keys.add(k)
                            ai_items.append(item)
                except (AllProvidersFailedError, json.JSONDecodeError):
                    continue

        # Supplement with deterministic math/date checks if LLM missed exact arithmetic
        det_math = _check_date_duration_errors(_extract_sentences(raw_text)) + _check_percentage_and_math(
            _extract_sentences(raw_text)
        )
        def _sig(item: FactCheckClaimItem) -> Tuple[str, Tuple[str, ...]]:
            nums = tuple(sorted(set(re.findall(r"\d[\d,]*(?:\.\d+)?", f"{item.claim} {item.quote}"))))
            return (item.status.value, nums)

        existing_claims = {i.claim.lower()[:45] for i in ai_items}
        existing_sigs = {_sig(i) for i in ai_items if _sig(i)[1]}
        sem_items = run_cross_and_financial_checks(
            primary_doc_id="current",
            primary_title=getattr(self, "_current_title", "Document"),
            primary_text=raw_text,
            other_docs=getattr(self, "_current_other_docs_full", []),
        )
        for dm in [*det_math, *sem_items]:
            sig = _sig(dm)
            if dm.claim.lower()[:45] in existing_claims:
                continue
            if sig[1] and sig in existing_sigs:
                continue
            existing_claims.add(dm.claim.lower()[:45])
            if sig[1]:
                existing_sigs.add(sig)
            ai_items.append(dm)
        return ai_items

    async def _verify_claims_ai(
        self,
        claims: Sequence[ExtractedClaim],
        sources: List[AuthoritativeSource],
        ui_keys: Optional[ProviderKeys],
        diagnostics: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[FactCheckClaimItem], List[str], str]:
        source_map = {s.url: s for s in sources}
        sources_str = (
            "\n\n".join(
                f"[{s.authority_tier} | {s.source_name} (via {s.discovery_platform or 'Web'}, relevance={s.relevance_score})] {s.title} ({s.url}): {s.extract}"
                for s in sources
            )
            if sources
            else "(No relevant external sources retrieved)"
        )

        claims_to_check = (
            list(claims[:MAX_CLAIMS_TO_VERIFY]) if MAX_CLAIMS_TO_VERIFY is not None else list(claims)
        )
        batch_size = 18
        factual_items: List[FactCheckClaimItem] = []
        summaries: List[str] = []
        provider_used = ""

        for i in range(0, len(claims_to_check), batch_size):
            batch = claims_to_check[i : i + batch_size]
            prompt = VERIFY_CLAIMS_PROMPT.format(
                claims_json=json.dumps([c.model_dump() for c in batch], indent=1),
                sources_context=sources_str,
            )
            try:
                validated, used = await self._generate_validated_json(
                    prompt, _LLMVerifySchema, ui_keys, diagnostics if diagnostics is not None else {}, max_tokens=4096
                )
                provider_used = used
                parsed = validated.model_dump()
            except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError):
                if i == 0:
                    raise
                break

            s_part = str(parsed.get("summary") or "").strip()
            if s_part:
                summaries.append(s_part)

            claim_lookup = {c.claim_id: c for c in batch}
            for r in parsed.get("results") or []:
                cid = str(r.get("claim_id") or "")
                orig = claim_lookup.get(cid)
                raw_status = str(r.get("status") or "UNVERIFIED").upper().strip()
                try:
                    status = FactCheckStatus(raw_status)
                except ValueError:
                    status = FactCheckStatus.UNVERIFIED

                url = r.get("source_url") or None
                matched_src = source_map.get(url) if url else None
                if url and not matched_src:
                    url = None

                if matched_src:
                    if status == FactCheckStatus.SUPPORTED:
                        matched_src.evaluation_status = "SUPPORTS"
                    elif status == FactCheckStatus.FACTUALLY_INCONSISTENT:
                        matched_src.evaluation_status = "CONTRADICTS"

                factual_items.append(
                    FactCheckClaimItem(
                        claim=orig.exact_text if orig else str(r.get("claim") or "Claim"),
                        quote=orig.exact_text if orig else "",
                        status=status,
                        explanation=str(r.get("explanation") or "").strip(),
                        confidence=str(r.get("confidence") or "MEDIUM").upper(),
                        evidence_strength=str(r.get("evidence_strength") or "").strip() or None,
                        evidence_summary=str(r.get("evidence_summary") or "").strip() or None,
                        recommended_correction=str(r.get("recommended_correction") or "").strip() or None,
                        source_url=url,
                        source_name=r.get("source_name") or (matched_src.source_name if matched_src else None),
                        authority_tier=matched_src.authority_tier if matched_src else None,
                        section_heading=orig.section_heading if orig else None,
                        page_number=orig.page_number if orig else None,
                    )
                )

        return factual_items, summaries, provider_used

    def _build_no_ai_fallback_report(
        self,
        doc_id: str,
        raw_text: str,
        chunks: Sequence[ChunkRecord],
        domain: DocumentDomain,
        sources: List[AuthoritativeSource],
        discovered_count: int,
        reason: str,
    ) -> FactCheckReport:
        extracted = _fallback_extract_claims(chunks)
        # Combine math/date/logic checks with clause-scoped semantic & cross-document checks
        base_local = [
            item
            for item in detect_local_internal_conflicts(raw_text)
            if item.status != FactCheckStatus.INTERNAL_CONFLICT
            or "100% coverage" in item.claim
            or "Target-vs-achievement" in item.claim
            or "Impossible combined share" in item.claim
            or "co2" in item.claim.lower()
            or "budget" in item.claim.lower()
        ]
        semantic_items = run_cross_and_financial_checks(
            primary_doc_id=doc_id,
            primary_title=getattr(self, "_current_title", "Document"),
            primary_text=raw_text,
            other_docs=getattr(self, "_current_other_docs_full", []),
        )
        internal_items = []
        seen_c = set()
        for it in [*semantic_items, *base_local]:
            ck = it.claim.lower().strip()
            if ck not in seen_c:
                seen_c.add(ck)
                internal_items.append(it)
        factual_checks: List[FactCheckClaimItem] = []

        # Mark internal-only / unnamed-entity claims honestly instead of calling them externally verified
        internal_only_count = sum(1 for c in extracted if not c.is_externally_verifiable)
        if internal_only_count > 0:
            factual_checks.append(
                FactCheckClaimItem(
                    claim=f"{internal_only_count} internal/organizational statement(s) cannot be verified externally",
                    quote="",
                    status=FactCheckStatus.NOT_EXTERNALLY_VERIFIABLE,
                    explanation="Claims about unnamed companies, agencies, or internal surveys require primary filings rather than public scholarly APIs.",
                    confidence="HIGH",
                    evidence_strength="None",
                )
            )

        for src in sources:
            factual_checks.append(
                FactCheckClaimItem(
                    claim=f"Relevant reference ({src.source_name}, relevance {src.relevance_score:.2f}): {src.title}",
                    quote="",
                    status=FactCheckStatus.UNVERIFIED,
                    explanation=src.extract,
                    confidence="LOW",
                    evidence_strength="None",
                    source_url=src.url,
                    source_name=src.source_name,
                    authority_tier=src.authority_tier,
                )
            )

        if not factual_checks:
            factual_checks.append(
                FactCheckClaimItem(
                    claim="No relevant external references matched verifiable claims",
                    quote="",
                    status=FactCheckStatus.UNVERIFIED,
                    explanation="Add an active Gemini, Groq, or OpenRouter key in API Keys for full semantic claim-by-claim verification.",
                    confidence="LOW",
                    evidence_strength="None",
                )
            )

        confirmed_cnt = sum(1 for i in internal_items if i.status == FactCheckStatus.INTERNAL_CONFLICT)
        potential_cnt = sum(
            1
            for i in internal_items
            if i.status in (FactCheckStatus.POTENTIAL_INCONSISTENCY, FactCheckStatus.MATH_OR_DATE_ERROR)
        )
        gaps_cnt = sum(1 for i in internal_items if i.status == FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP)

        audit_trail = _build_audit_trail(internal_items, factual_checks)

        coverage_note = (
            f"Reference Fallback Mode ({reason}): ran local typed-unit, date-math, and reasoning checks across "
            f"{len(extracted)} extracted statements ({confirmed_cnt} direct conflict(s), {potential_cnt} math/potential issue(s), "
            f"{gaps_cnt} logical/statistical gap(s)). 0 claims were verified externally by AI."
        )

        return FactCheckReport(
            document_id=doc_id,
            summary=coverage_note,
            provider_used="reference-fallback (no AI)",
            domain_detected=domain.value,
            mode="fallback_no_ai",
            status_note=reason,
            coverage_note=coverage_note,
            total_claims_extracted=len(extracted),
            total_claims_checked=0,
            confirmed_contradictions_count=confirmed_cnt,
            potential_inconsistencies_count=potential_cnt,
            logical_gaps_count=gaps_cnt,
            external_errors_count=0,
            supported_count=0,
            unverified_count=len(factual_checks),
            sources_discovered_count=discovered_count,
            sources_evaluated_count=0,
            audit_trail=audit_trail,
            extracted_claims=extracted,
            internal_conflicts=internal_items,
            factual_checks=factual_checks,
            items=[*internal_items, *factual_checks],
            sources=sources,
            wikipedia_sources=[
                {"title": s.title, "url": s.url, "extract": s.extract}
                for s in sources
                if s.source_name == "Wikipedia"
            ],
        )

    async def run_fact_check(
        self, doc: Dict[str, Any], ui_keys: Optional[ProviderKeys] = None
    ) -> FactCheckReport:
        doc_id = doc["id"]
        title = doc["title"]
        raw_text = doc["raw_text"]
        chunks = self._chunks_from_doc(doc)

        other_docs = await self.db.get_other_documents_full(exclude_doc_id=doc_id, limit=4)
        self._current_title = title
        self._current_other_docs_full = other_docs
        other_docs_str = (
            "\n\n".join(f"[{d['title']}]\n{d['raw_text'][:6000]}" for d in other_docs)
            if other_docs
            else "(None)"
        )

        diag: Dict[str, Any] = {
            "retries": 0,
            "parse_status": "not_run",
            "schema_validation_status": "not_run",
            "failure_reason": None,
            "subsystems": {
                "claim_extraction": "pending",
                "numerical_date_logic": "pending",
                "contradiction_analysis": "pending",
                "external_retrieval": "pending",
                "external_verification": "pending",
            },
        }
        try:
            extracted_claims, ai_queries, provider_used = await self._extract_claims_ai(
                title, chunks, ui_keys, diagnostics=diag
            )
            diag["subsystems"]["claim_extraction"] = "completed"
            topic_queries = ai_queries or extract_search_queries(title, raw_text, limit=12)
            domain, sources, discovered_count = await gather_sources_for_topics(
                title, raw_text, topic_queries=topic_queries, max_sources=28
            )
            diag["subsystems"]["external_retrieval"] = "completed" if sources else "partial"

            internal_conflicts = await self._analyze_contradictions_ai(
                extracted_claims, raw_text, other_docs_str, ui_keys, diagnostics=diag
            )
            diag["subsystems"]["contradiction_analysis"] = "completed"
            diag["subsystems"]["numerical_date_logic"] = "completed"

            factual_checks, summaries, verify_provider = await self._verify_claims_ai(
                extracted_claims, sources, ui_keys, diagnostics=diag
            )
            diag["subsystems"]["external_verification"] = "completed"
            provider_used = verify_provider or provider_used

        except (NoAIKeysError, AllProvidersFailedError, json.JSONDecodeError) as exc:
            fallback_queries = extract_search_queries(title, raw_text, limit=10)
            domain, sources, discovered_count = await gather_sources_for_topics(
                title, raw_text, topic_queries=fallback_queries, max_sources=16
            )
            diag["subsystems"]["claim_extraction"] = "fallback"
            diag["subsystems"]["numerical_date_logic"] = "completed"
            diag["subsystems"]["contradiction_analysis"] = "fallback"
            diag["subsystems"]["external_retrieval"] = "completed" if sources else "partial"
            diag["subsystems"]["external_verification"] = "skipped"
            diag["failure_reason"] = diag.get("failure_reason") or str(exc)
            report = self._build_no_ai_fallback_report(
                doc_id=doc_id,
                raw_text=raw_text,
                chunks=chunks,
                domain=domain,
                sources=sources,
                discovered_count=discovered_count,
                reason=str(exc),
            )
            meta = getattr(self.router, "last_call_meta", {}) or {}
            report.execution_diagnostics = ExecutionDiagnostics(
                provider=meta.get("provider"),
                model=meta.get("model"),
                request_status=meta.get("request_status", "failed"),
                parse_status=diag.get("parse_status", "not_run"),
                schema_validation_status=diag.get("schema_validation_status", "not_run"),
                retries=int(diag.get("retries", 0)),
                failure_reason=diag["failure_reason"],
                fallback_activated=True,
                subsystems=diag["subsystems"],
            )
            await self.db.save_fact_check(report)
            return report

        confirmed_count = sum(1 for i in internal_conflicts if i.status == FactCheckStatus.INTERNAL_CONFLICT)
        potential_count = sum(
            1
            for i in internal_conflicts
            if i.status in (FactCheckStatus.POTENTIAL_INCONSISTENCY, FactCheckStatus.MATH_OR_DATE_ERROR)
        )
        gaps_cnt = sum(1 for i in internal_conflicts if i.status == FactCheckStatus.LOGICAL_OR_STATISTICAL_GAP)
        ext_errors = sum(1 for f in factual_checks if f.status == FactCheckStatus.FACTUALLY_INCONSISTENT)
        supported_cnt = sum(1 for f in factual_checks if f.status == FactCheckStatus.SUPPORTED)
        unverified_cnt = sum(
            1
            for f in factual_checks
            if f.status in (FactCheckStatus.UNVERIFIED, FactCheckStatus.NOT_EXTERNALLY_VERIFIABLE)
        )
        evaluated_cnt = sum(1 for s in sources if s.evaluation_status in ("SUPPORTS", "CONTRADICTS", "RELEVANT"))

        notes: List[str] = []
        if MAX_EXTRACTION_CHARS is not None and len(raw_text) > MAX_EXTRACTION_CHARS:
            notes.append(f"Document truncated at {MAX_EXTRACTION_CHARS:,} characters during extraction.")
        if len(factual_checks) < len(extracted_claims):
            notes.append(f"Verified {len(factual_checks)} of {len(extracted_claims)} extracted claims.")
        if len(sources) < 10:
            notes.append(
                f"Retrieved {len(sources)} relevant external sources from public APIs (fewer than 10 relevant records were available)."
            )
        coverage_note = " ".join(notes) if notes else (
            f"Extracted {len(extracted_claims)} claims across {len(chunks)} document sections; "
            f"checked {len(factual_checks)} claims against {evaluated_cnt} relevant external sources."
        )

        summary = " ".join(summaries) if summaries else (
            f"Checked {len(factual_checks)} claims: {confirmed_count} internal conflict(s), "
            f"{potential_count} potential/math issue(s), {gaps_cnt} logical gap(s), {ext_errors} external error(s)."
        )

        audit_trail = _build_audit_trail(internal_conflicts, factual_checks)
        meta = getattr(self.router, "last_call_meta", {}) or {}
        exec_diag = ExecutionDiagnostics(
            provider=meta.get("provider") or provider_used.split(" ")[0],
            model=meta.get("model"),
            request_status=meta.get("request_status", "http_200"),
            parse_status=diag.get("parse_status", "parsed_ok"),
            schema_validation_status=diag.get("schema_validation_status", "valid"),
            retries=int(diag.get("retries", 0)),
            failure_reason=None,
            fallback_activated=False,
            subsystems=diag["subsystems"],
        )

        report = FactCheckReport(
            document_id=doc_id,
            summary=summary,
            provider_used=provider_used,
            domain_detected=domain.value,
            mode="ai",
            status_note=None,
            coverage_note=coverage_note,
            total_claims_extracted=len(extracted_claims),
            total_claims_checked=len(factual_checks),
            confirmed_contradictions_count=confirmed_count,
            potential_inconsistencies_count=potential_count,
            logical_gaps_count=gaps_cnt,
            external_errors_count=ext_errors,
            supported_count=supported_cnt,
            unverified_count=unverified_cnt,
            sources_discovered_count=discovered_count,
            sources_evaluated_count=evaluated_cnt,
            execution_diagnostics=exec_diag,
            audit_trail=audit_trail,
            extracted_claims=extracted_claims,
            internal_conflicts=internal_conflicts,
            factual_checks=factual_checks,
            items=[*internal_conflicts, *factual_checks],
            sources=sources,
            wikipedia_sources=[
                {"title": s.title, "url": s.url, "extract": s.extract}
                for s in sources
                if s.source_name == "Wikipedia"
            ],
        )
        await self.db.save_fact_check(report)
        return report
