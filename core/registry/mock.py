"""SQLite seeded mock registry adapter (labeled SYNTHETIC)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Literal

from core.registry.base import RegistryAdapter, fuzzy_name_match
from schemas import RegistryResult

_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = _ROOT / "data" / "registries.db"
DEFAULT_SEED_PATH = _ROOT / "data" / "seed_registries.json"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS contractor_licenses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    license_number  TEXT NOT NULL,
    entity_name     TEXT NOT NULL,
    state           TEXT NOT NULL,
    license_type    TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'ACTIVE',
    expiry_date     TEXT NOT NULL DEFAULT '',
    scope           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS osha_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_name     TEXT NOT NULL,
    inspection_id   TEXT NOT NULL DEFAULT '',
    citation_type   TEXT NOT NULL DEFAULT '',
    penalty_usd     REAL NOT NULL DEFAULT 0.0,
    date            TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    state           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS debarment_list (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_name     TEXT NOT NULL,
    agency          TEXT NOT NULL DEFAULT '',
    action_type     TEXT NOT NULL DEFAULT '',
    start_date      TEXT NOT NULL DEFAULT '',
    end_date        TEXT NOT NULL DEFAULT '',
    reason          TEXT NOT NULL DEFAULT ''
);
"""


def seed_mock_db(db_path: Path = DEFAULT_DB_PATH, seed_path: Path = DEFAULT_SEED_PATH) -> None:
    if db_path.is_file():
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if not seed_path.is_file():
        return
    seed = json.loads(seed_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(str(db_path))
    conn.executescript(_SCHEMA_SQL)
    for r in seed.get("contractor_licenses", []):
        conn.execute(
            "INSERT INTO contractor_licenses (license_number, entity_name, state, license_type, status, expiry_date, scope) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (r["license_number"], r["entity_name"], r["state"], r.get("license_type", ""),
             r.get("status", "ACTIVE"), r.get("expiry_date", ""), r.get("scope", "")),
        )
    for r in seed.get("osha_records", []):
        conn.execute(
            "INSERT INTO osha_records (vendor_name, inspection_id, citation_type, penalty_usd, date, description, state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (r["vendor_name"], r.get("inspection_id", ""), r.get("citation_type", ""),
             float(r.get("penalty_usd", 0.0)), r.get("date", ""), r.get("description", ""), r.get("state", "")),
        )
    for r in seed.get("debarment_list", []):
        conn.execute(
            "INSERT INTO debarment_list (entity_name, agency, action_type, start_date, end_date, reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (r["entity_name"], r.get("agency", ""), r.get("action_type", ""),
             r.get("start_date", ""), r.get("end_date", ""), r.get("reason", "")),
        )
    conn.commit()
    conn.close()


class MockSQLiteRegistry(RegistryAdapter):
    """Seeded SQLite registry adapter labeled SYNTHETIC."""

    source_label = "SYNTHETIC"

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH, seed_path: str | Path = DEFAULT_SEED_PATH) -> None:
        self.db_path = Path(db_path)
        self.seed_path = Path(seed_path)
        seed_mock_db(self.db_path, self.seed_path)

    def _connect(self) -> sqlite3.Connection | None:
        if not self.db_path.is_file():
            return None
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def lookup(
        self,
        kind: Literal["license", "debarment", "osha"],
        keys: dict[str, Any],
    ) -> RegistryResult:
        conn = self._connect()
        if conn is None:
            return RegistryResult(status="UNAVAILABLE", source_name="SYNTHETIC_SQLITE")
        try:
            entity_name = str(keys.get("entity_name", "") or "").strip()
            lic_no = str(keys.get("license_number", "") or "").strip()
            state = str(keys.get("state", "") or "").strip()

            if kind == "license":
                if lic_no:
                    row = conn.execute(
                        "SELECT * FROM contractor_licenses WHERE UPPER(license_number) = UPPER(?) LIMIT 1",
                        (lic_no,),
                    ).fetchone()
                    if row:
                        rec = dict(row)
                        return RegistryResult(
                            status="FOUND",
                            record=rec,
                            source_name="SYNTHETIC_SQLITE/contractor_licenses",
                            record_id=f"LIC-{rec['id']}-{rec['license_number']}",
                        )
                if entity_name:
                    rows = conn.execute("SELECT * FROM contractor_licenses").fetchall()
                    for r in rows:
                        rec = dict(r)
                        if fuzzy_name_match(entity_name, rec["entity_name"]):
                            if not state or state.lower() == rec["state"].lower():
                                return RegistryResult(
                                    status="FOUND",
                                    record=rec,
                                    source_name="SYNTHETIC_SQLITE/contractor_licenses",
                                    record_id=f"LIC-{rec['id']}-{rec['license_number']}",
                                )
                return RegistryResult(status="NOT_FOUND", source_name="SYNTHETIC_SQLITE/contractor_licenses")

            if kind == "debarment":
                rows = conn.execute("SELECT * FROM debarment_list").fetchall()
                hits = [dict(r) for r in rows if entity_name and fuzzy_name_match(entity_name, r["entity_name"])]
                return RegistryResult(
                    status="FOUND",
                    record={"debarment_hit": bool(hits), "records": hits},
                    source_name="SYNTHETIC_SQLITE/debarment_list",
                    record_id=f"DEB-{hits[0]['id']}" if hits else "DEB-CLEAR",
                )

            if kind == "osha":
                rows = conn.execute("SELECT * FROM osha_records").fetchall()
                hits = [dict(r) for r in rows if entity_name and fuzzy_name_match(entity_name, r["vendor_name"])]
                willful = any(
                    "willful" in h.get("citation_type", "").lower() or "fatality" in h.get("description", "").lower()
                    for h in hits
                )
                return RegistryResult(
                    status="FOUND",
                    record={"records": hits, "citation_count": len(hits), "willful_or_fatality": willful},
                    source_name="SYNTHETIC_SQLITE/osha_records",
                    record_id=f"OSHA-{len(hits)}",
                )

            return RegistryResult(status="NOT_FOUND", source_name="SYNTHETIC_SQLITE")
        finally:
            conn.close()
