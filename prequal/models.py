"""Data contracts shared by the engine, the MCP tool and the web app."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Pillar = Literal["LICENSING", "SAFETY", "FINANCIAL", "LEGAL"]
Verdict = Literal["PASS", "FLAG", "FAIL", "MISSING_EVIDENCE"]
Status = Literal["PASS", "FLAG", "FAIL"]
PILLARS: tuple[str, ...] = ("LICENSING", "SAFETY", "FINANCIAL", "LEGAL")


class ProjectRequirements(BaseModel):
    """Project Threshold Config. Every number the rules compare against lives here."""

    model_config = ConfigDict(extra="forbid")

    project_name: str
    trade_package: str = ""
    currency: Literal["INR"] = "INR"
    contract_value: float = Field(gt=0)
    evaluation_date: date | None = None  # None = today
    mobilization_date: date
    completion_date: date

    # Licensing
    license_expiry_warning_days: int = Field(60, ge=0)
    required_scope_groups: list[list[str]] = Field(
        default_factory=list,
        description="The licence scope must contain at least one term from every group.",
    )
    accepted_contractor_classes: list[str] = Field(default_factory=list)

    # Safety and insurance
    emr_pass_max: float = 1.0
    emr_fail_above: float = 1.2
    trir_max: float = 1.0
    min_general_liability: float = Field(ge=0)
    safety_audit_max_age_days: int = 365

    # Financial
    turnover_multiple: float = 1.5
    required_financial_years: list[str]
    min_current_ratio: float = 1.1
    max_revenue_drop_pct: float = 25.0
    max_debt_to_equity: float = 2.0
    min_solvency_pct_of_contract: float = 20.0
    solvency_max_age_days: int = 365

    # Legal
    max_arbitration_pct_of_turnover: float = 10.0

    # Extraction confidence below this is sent to a human
    min_confidence: float = Field(0.6, ge=0, le=1)


class Page(BaseModel):
    number: int
    text: str


class Document(BaseModel):
    filename: str
    doc_type: str
    pages: list[Page]


class Fact(BaseModel):
    """One value an extractor claims to have found. Nothing here is trusted until verified."""

    field: str
    value_text: str  # copied verbatim from inside the quote
    quote: str  # copied verbatim from the page
    source_file: str
    page_number: int
    period: str = ""  # financial year, for yearly figures
    classification: str = ""  # for clauses: none / active / past / unclear ...
    confidence: float = Field(0.95, ge=0, le=1)
    verified: bool = False
    verification_note: str = ""


class Citation(BaseModel):
    source_file: str
    page_number: int
    verbatim_quote: str
    verified: bool


class PillarEvidence(BaseModel):
    pillar: Pillar
    criterion: str
    extracted_value: str | None
    threshold_required: str
    verdict: Verdict
    source_file: str
    page_number: int
    verbatim_quote: str = Field(description="Exact substring from source_file at page_number")
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    # Extensions to the base contract
    criterion_id: str
    calculation: str = ""
    citations: list[Citation] = Field(default_factory=list, description="Every quote this verdict rests on")


class TimelineItem(BaseModel):
    label: str
    expires: date
    source_file: str


class VendorScorecard(BaseModel):
    vendor_name: str
    overall_status: Status
    composite_score: int = Field(ge=0, le=100)
    pillar_breakdown: list[PillarEvidence]
    missing_documents: list[str]
    human_action_required: bool
    model_used: str
    latency_seconds: float
    estimated_cost_usd: float
    # Extensions to the base contract
    pillar_status: dict[str, Verdict]
    documents: list[dict]
    warnings: list[str]
    timeline: list[TimelineItem]
    evaluation_date: date
    input_tokens: int = 0
    output_tokens: int = 0
    rejected_facts: int = 0
