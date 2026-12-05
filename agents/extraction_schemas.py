"""Stage 2: Per-document-type extraction schemas (agents/extraction_schemas.py).

Defines exactly which fields are extracted for each classified DocType.
Every field is extracted as value + verbatim quote + doc_id + page_no + llm_confidence.
"""
from __future__ import annotations

from schemas import DocType

SCHEMA_VERSION = "1.0"

DOC_TYPE_FIELDS: dict[DocType, list[str]] = {
    "CONTRACTOR_LICENSE": [
        "license.number",
        "license.class",
        "license.state",
        "license.holder_legal_name",
        "license.status",
        "license.issue_date",
        "license.expiry_date",
        "license.scope",
    ],
    "OSHA_300A": [
        "safety.establishment_name",
        "safety.emr_latest",
        "safety.trir_latest",
        "safety.dart_latest",
        "safety.total_cases",
        "safety.days_away_cases",
        "safety.hours_worked",
        "safety.citations_disclosed",
    ],
    "EMR_LETTER": [
        "safety.establishment_name",
        "safety.emr_latest",
        "safety.emr_prior_1",
        "safety.emr_prior_2",
        "safety.letter_date",
    ],
    "SURETY_LETTER": [
        "bond.surety_company",
        "bond.am_best_rating",
        "bond.single_project_limit_usd",
        "bond.aggregate_limit_usd",
        "bond.bonded_principal",
        "bond.letter_date",
    ],
    "FINANCIAL_STATEMENT": [
        "financial.entity_name",
        "financial.statement_date",
        "financial.working_capital_usd",
        "financial.net_worth_usd",
    ],
    "ACORD_25": [
        "insurance.named_insured",
        "insurance.cgl_per_occurrence_usd",
        "insurance.cgl_aggregate_usd",
        "insurance.umbrella_usd",
        "insurance.auto_usd",
        "insurance.workers_comp_usd",
        "insurance.expiry_date",
        "insurance.additional_insured_present",
        "insurance.waiver_of_subrogation_present",
    ],
    "ENDORSEMENT": [
        "insurance.additional_insured_present",
        "insurance.additional_insured_owner",
        "insurance.waiver_of_subrogation_present",
    ],
    "LITIGATION_DISCLOSURE": [
        "litigation.active_suits_count",
        "litigation.unresolved_judgment_usd",
        "litigation.judgment_status",
        "experience.comparable_projects_count",
        "experience.largest_project_usd",
    ],
    "PROJECT_REFERENCES": [
        "experience.comparable_projects_count",
        "experience.largest_project_usd",
    ],
    "OTHER": [
        "experience.comparable_projects_count",
    ],
}
