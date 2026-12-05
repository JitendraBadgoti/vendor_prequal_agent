"""Owner CSV-backed registry adapter for approved/debarred/OSHA lists."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Literal

from core.registry.base import RegistryAdapter, fuzzy_name_match
from schemas import RegistryResult


class CSVRegistryAdapter(RegistryAdapter):
    """Reads owner-supplied CSV lists (licenses.csv, debarment.csv, osha.csv)."""

    source_label = "OWNER_CSV"

    def __init__(self, csv_dir: str | Path) -> None:
        self.csv_dir = Path(csv_dir)

    def _read_rows(self, filename: str) -> list[dict[str, str]] | None:
        path = self.csv_dir / filename
        if not path.is_file():
            return None
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))

    def lookup(
        self,
        kind: Literal["license", "debarment", "osha"],
        keys: dict[str, Any],
    ) -> RegistryResult:
        entity_name = str(keys.get("entity_name", "") or "").strip()
        lic_no = str(keys.get("license_number", "") or "").strip()

        if kind == "license":
            rows = self._read_rows("licenses.csv")
            if rows is None:
                return RegistryResult(status="NOT_FOUND", source_name="OWNER_CSV")
            for idx, r in enumerate(rows, 1):
                if (lic_no and r.get("license_number", "").strip().upper() == lic_no.upper()) or (
                    entity_name and fuzzy_name_match(entity_name, r.get("entity_name", ""))
                ):
                    return RegistryResult(
                        status="FOUND",
                        record=dict(r),
                        source_name="OWNER_CSV/licenses.csv",
                        record_id=f"CSV-LIC-{idx}",
                    )
            return RegistryResult(status="NOT_FOUND", source_name="OWNER_CSV/licenses.csv")

        if kind == "debarment":
            rows = self._read_rows("debarment.csv")
            if rows is None:
                return RegistryResult(status="NOT_FOUND", source_name="OWNER_CSV")
            hits = [dict(r) for r in rows if entity_name and fuzzy_name_match(entity_name, r.get("entity_name", ""))]
            return RegistryResult(
                status="FOUND",
                record={"debarment_hit": bool(hits), "records": hits},
                source_name="OWNER_CSV/debarment.csv",
                record_id="CSV-DEB-HIT" if hits else "CSV-DEB-CLEAR",
            )

        if kind == "osha":
            rows = self._read_rows("osha.csv")
            if rows is None:
                return RegistryResult(status="NOT_FOUND", source_name="OWNER_CSV")
            hits = [dict(r) for r in rows if entity_name and fuzzy_name_match(entity_name, r.get("vendor_name", ""))]
            willful = any("willful" in h.get("citation_type", "").lower() for h in hits)
            return RegistryResult(
                status="FOUND",
                record={"records": hits, "citation_count": len(hits), "willful_or_fatality": willful},
                source_name="OWNER_CSV/osha.csv",
                record_id=f"CSV-OSHA-{len(hits)}",
            )

        return RegistryResult(status="NOT_FOUND", source_name="OWNER_CSV")
