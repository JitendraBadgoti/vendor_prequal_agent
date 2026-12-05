"""Versioned SQLite run store & extraction cache (core/runstore.py).

- Caches Stage 2 extractions by (page_sha256, schema_version, model_id)
- Stores append-only versioned PrequalificationReports for audit trail,
  resubmit_documents, get_finding_evidence, and zero-LLM policy re-decision.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from schemas import ExtractedField, PrequalificationReport

_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNSTORE_PATH = _ROOT / "data" / "runstore.db"

_DDL = """
CREATE TABLE IF NOT EXISTS extraction_cache (
    page_sha256     TEXT NOT NULL,
    page_no         INTEGER NOT NULL,
    doc_type        TEXT NOT NULL,
    schema_version  TEXT NOT NULL,
    model_id        TEXT NOT NULL,
    extracted_json  TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (page_sha256, page_no, doc_type, schema_version, model_id)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    vendor_id       TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    prior_run_id    TEXT,
    policy_hash     TEXT NOT NULL,
    verdict         TEXT NOT NULL,
    report_json     TEXT NOT NULL,
    packet_paths_json TEXT NOT NULL DEFAULT '[]',
    project_context_json TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_runs_vendor ON runs(vendor_id);
"""


class RunStore:
    def __init__(self, db_path: str | Path = DEFAULT_RUNSTORE_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.executescript(_DDL)
        conn.commit()
        conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    # ── Extraction Cache ───────────────────────────────────────────────

    def get_cached_extraction(
        self,
        page_sha256: str,
        page_no: int,
        doc_type: str,
        schema_version: str,
        model_id: str,
    ) -> list[ExtractedField] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT extracted_json FROM extraction_cache "
                "WHERE page_sha256=? AND page_no=? AND doc_type=? AND schema_version=? AND model_id=?",
                (page_sha256, page_no, doc_type, schema_version, model_id),
            ).fetchone()
            if not row:
                return None
            items = json.loads(row["extracted_json"])
            return [ExtractedField.model_validate(i) for i in items]
        finally:
            conn.close()

    def save_cached_extraction(
        self,
        page_sha256: str,
        page_no: int,
        doc_type: str,
        schema_version: str,
        model_id: str,
        fields: list[ExtractedField],
    ) -> None:
        conn = self._connect()
        try:
            payload = json.dumps([f.model_dump(mode="json") for f in fields])
            conn.execute(
                "INSERT OR REPLACE INTO extraction_cache "
                "(page_sha256, page_no, doc_type, schema_version, model_id, extracted_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (page_sha256, page_no, doc_type, schema_version, model_id, payload),
            )
            conn.commit()
        finally:
            conn.close()

    # ── Versioned Run Audit Trail ──────────────────────────────────────

    def save_run(
        self,
        report: PrequalificationReport,
        packet_paths: list[str],
        project_context: dict[str, Any],
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO runs "
                "(run_id, vendor_id, version, prior_run_id, policy_hash, verdict, report_json, packet_paths_json, project_context_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    report.run_id,
                    report.vendor_id,
                    report.version,
                    report.prior_run_id,
                    report.telemetry.policy_hash,
                    report.verdict,
                    report.model_dump_json(),
                    json.dumps(packet_paths),
                    json.dumps(project_context),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return None
            return {
                "run_id": row["run_id"],
                "vendor_id": row["vendor_id"],
                "version": row["version"],
                "prior_run_id": row["prior_run_id"],
                "policy_hash": row["policy_hash"],
                "verdict": row["verdict"],
                "report": PrequalificationReport.model_validate_json(row["report_json"]),
                "packet_paths": json.loads(row["packet_paths_json"]),
                "project_context": json.loads(row["project_context_json"]),
            }
        finally:
            conn.close()
