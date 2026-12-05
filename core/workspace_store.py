"""Persistent multi-project & multi-vendor workspace store (core/workspace_store.py).

Stores projects, custom PrequalPolicy configurations, vendor records, and their
latest PrequalificationReport JSON in SQLite (data/workspace.db).

Auto-seeds on first launch with:
  - Project Alpha — 480V Switchgear & Distribution ($4,500,000)
  - Vendors A, B, C from sample_data/ (evaluated via real run_prequalification)
"""
from __future__ import annotations

import copy
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.prequal import redecide_from_facts, run_prequalification
from core.deep_audit import run_deep_audit
from core.local_runtime import load_runtime_config
from core.policy_engine import load_policy
from core.runstore import RunStore
from schemas import PrequalificationReport, ProjectContext, RuntimeConfig

_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKSPACE_DB = _ROOT / "data" / "workspace.db"
SAMPLE_DIR = _ROOT / "sample_data"
UPLOADS_DIR = _ROOT / "data" / "uploads"

_DDL = """
CREATE TABLE IF NOT EXISTS projects (
    project_id        TEXT PRIMARY KEY,
    name              TEXT NOT NULL,
    location          TEXT NOT NULL DEFAULT '',
    package_value_usd REAL NOT NULL DEFAULT 4500000.0,
    mobilization_date TEXT NOT NULL DEFAULT '2027-03-01',
    policy_json       TEXT NOT NULL,
    policy_hash       TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_vendors (
    vendor_id          TEXT NOT NULL,
    project_id         TEXT NOT NULL,
    vendor_name        TEXT NOT NULL,
    raw_bid_usd        REAL NOT NULL DEFAULT 0.0,
    license_number     TEXT NOT NULL DEFAULT '',
    state              TEXT NOT NULL DEFAULT '',
    city               TEXT NOT NULL DEFAULT '',
    entity_type        TEXT NOT NULL DEFAULT 'SYNTHETIC',
    folder_path        TEXT NOT NULL,
    latest_run_id      TEXT NOT NULL DEFAULT '',
    latest_report_json TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    PRIMARY KEY (project_id, vendor_id),
    FOREIGN KEY (project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _policy_hash(policy: dict[str, Any]) -> str:
    import hashlib
    canonical = json.dumps(policy, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_amber_handoff(report: PrequalificationReport | dict[str, Any]) -> dict[str, Any]:
    """Produce the canonical bid_gate_handoff object for Amber / UI export."""
    if isinstance(report, PrequalificationReport):
        r = report.model_dump(mode="json")
    else:
        r = report
    handoff = r.get("handoff", {})
    return {
        "schema_version": handoff.get("schema_version", "1.0"),
        "vendor_id": r.get("vendor_id"),
        "vendor_legal_name": r.get("vendor_legal_name"),
        "eligible_for_award": r.get("eligible_for_award", False),
        "verdict": r.get("verdict", "HOLD_FOR_HUMAN"),
        "risk_tier": r.get("risk_tier", "HIGH"),
        "max_bondable_usd": handoff.get("max_bondable_package_usd"),
        "conditional_rfis": handoff.get("conditional_rfis", []),
        "blocking_findings": handoff.get("blocking_findings", []),
        "confidence_score": r.get("confidence", 0.0),
        "requires_human_review": r.get("requires_human_review", True),
        "policy_hash": handoff.get("policy_hash") or r.get("telemetry", {}).get("policy_hash", ""),
        "report_ref": r.get("run_id", ""),
    }


def compute_composite_score(report: dict[str, Any]) -> int:
    """Compute a 0–100 display score from the 5 pillar statuses."""
    pts = {"PASS": 20, "FLAG": 14, "HOLD": 6, "FAIL": 0}
    ps = report.get("pillar_status", {})
    if not ps:
        return 0
    total = sum(pts.get(v, 0) for v in ps.values())
    if report.get("verdict") == "FAIL":
        return min(total, 49)
    if report.get("verdict") == "HOLD_FOR_HUMAN":
        return min(total, 79)
    if report.get("verdict") == "FLAG":
        return min(total, 92)
    return min(total, 100)


def _resolve_vendor_folder(folder_path: str, vendor_id: str) -> Path:
    """Resolve a vendor's packet directory, self-healing moved/flattened sample paths."""
    p = Path(folder_path) if folder_path else Path()
    if folder_path and p.is_dir():
        return p
    for cand in (SAMPLE_DIR / vendor_id, SAMPLE_DIR / p.name if p.name else None):
        if cand is not None and cand.is_dir():
            return cand
    return p


class WorkspaceStore:
    def __init__(
        self,
        db_path: str | Path = DEFAULT_WORKSPACE_DB,
        runstore_path: str | Path | None = None,
        auto_seed: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runstore = RunStore(runstore_path) if runstore_path else RunStore()
        conn = self._connect()
        conn.executescript(_DDL)
        # Safe migration for existing workspace.db files
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(project_vendors)").fetchall()}
        for col_name, col_def in (
            ("state", "TEXT NOT NULL DEFAULT ''"),
            ("city", "TEXT NOT NULL DEFAULT ''"),
            ("entity_type", "TEXT NOT NULL DEFAULT 'SYNTHETIC'"),
        ):
            if col_name not in cols:
                conn.execute(f"ALTER TABLE project_vendors ADD COLUMN {col_name} {col_def}")
        # Repair stale folder_path entries (e.g. after repo root flattening)
        for vrow in conn.execute("SELECT project_id, vendor_id, folder_path FROM project_vendors").fetchall():
            resolved = _resolve_vendor_folder(vrow["folder_path"], vrow["vendor_id"])
            if str(resolved) != vrow["folder_path"] and resolved.is_dir():
                conn.execute(
                    "UPDATE project_vendors SET folder_path=? WHERE project_id=? AND vendor_id=?",
                    (str(resolved), vrow["project_id"], vrow["vendor_id"]),
                )
        conn.commit()
        conn.close()
        if auto_seed:
            self.seed_default_if_empty()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # ── Auto-Seed Default Project Alpha ────────────────────────────────

    def seed_default_if_empty(self) -> None:
        conn = self._connect()
        try:
            cnt = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        finally:
            conn.close()

        if cnt == 0:
            proj_id = "proj-alpha-480v"
            self.create_project(
                name="Project Alpha — 480V Switchgear & Distribution",
                location="Ashburn, VA",
                package_value_usd=4_500_000.0,
                mobilization_date="2027-03-01",
                policy_overrides=None,
                project_id=proj_id,
            )

            defaults = [
                ("vendor_a", "PowerFlow Electric Inc", 4_100_000.0, "CA-EC-1048273", SAMPLE_DIR / "vendor_a"),
                ("vendor_b", "GridSpec Industrial LLC", 4_350_000.0, "TX-EC-5591042", SAMPLE_DIR / "vendor_b"),
                ("vendor_c", "VoltMaster Systems Corp", 4_500_000.0, "NV-EC-0087341", SAMPLE_DIR / "vendor_c"),
                ("vendor_e_meridian", "Meridian Power Systems Corp.", 4_400_000.0, "CA-EC-8842910", SAMPLE_DIR / "vendor_e_meridian"),
            ]
            for vid, vname, bid, lic, folder in defaults:
                if folder.is_dir():
                    self.add_vendor(
                        project_id=proj_id,
                        vendor_name=vname,
                        raw_bid_usd=bid,
                        license_number=lic,
                        folder_path=str(folder),
                        vendor_id=vid,
                        run_immediately=True,
                    )

            if (SAMPLE_DIR / "vendor_real_rosendin").is_dir():
                self.add_vendor(
                    project_id=proj_id,
                    vendor_name="Rosendin Electric, Inc.",
                    raw_bid_usd=4_500_000.0,
                    license_number="",
                    state="California",
                    city="San Jose",
                    entity_type="PUBLIC_REAL",
                    folder_path=str(SAMPLE_DIR / "vendor_real_rosendin"),
                    vendor_id="vendor_real_rosendin",
                    run_immediately=True,
                )

    # ── Project CRUD ───────────────────────────────────────────────────

    def create_project(
        self,
        name: str,
        location: str = "",
        package_value_usd: float = 4_500_000.0,
        mobilization_date: str = "2027-03-01",
        policy_overrides: dict[str, Any] | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        base_policy, _ = load_policy()
        pol = copy.deepcopy(base_policy)
        if policy_overrides:
            consts = pol.setdefault("constants", {})
            if "max_emr" in policy_overrides and policy_overrides["max_emr"] is not None:
                consts["emr_cap"] = float(policy_overrides["max_emr"])
            if "emr_watch_max" in policy_overrides and policy_overrides["emr_watch_max"] is not None:
                consts["emr_watch_max"] = float(policy_overrides["emr_watch_max"])
            if "min_cgl_usd" in policy_overrides and policy_overrides["min_cgl_usd"] is not None:
                consts["min_cgl_per_occurrence_usd"] = float(policy_overrides["min_cgl_usd"])
            if "min_umbrella_usd" in policy_overrides and policy_overrides["min_umbrella_usd"] is not None:
                consts["min_umbrella_usd"] = float(policy_overrides["min_umbrella_usd"])
            if "min_single_bond_ratio" in policy_overrides and policy_overrides["min_single_bond_ratio"] is not None:
                ratio = float(policy_overrides["min_single_bond_ratio"])
                for rule in pol.get("rules", []):
                    if rule.get("id") == "BOND_SINGLE_PROJECT_MIN":
                        rule["multiplier"] = ratio
            if "require_additional_insured" in policy_overrides:
                req_ai = bool(policy_overrides["require_additional_insured"])
                for rule in pol.get("rules", []):
                    if rule.get("id") == "COI_ADDL_INSURED":
                        rule["on_violation"] = "FLAG" if req_ai else "PASS"
                        rule["on_missing"] = "FLAG" if req_ai else "PASS"
            if "required_documents" in policy_overrides and isinstance(policy_overrides["required_documents"], list):
                pol["required_documents"] = policy_overrides["required_documents"]

        p_hash = _policy_hash(pol)
        pid = project_id or f"proj-{uuid.uuid4().hex[:8]}"
        now = _now_iso()

        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO projects (project_id, name, location, package_value_usd, mobilization_date, policy_json, policy_hash, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, name, location, float(package_value_usd), mobilization_date, json.dumps(pol), p_hash, now, now),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_project(pid)  # type: ignore[return-value]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM projects WHERE project_id = ?", (project_id,)).fetchone()
            if not row:
                return None
            return {
                "project_id": row["project_id"],
                "name": row["name"],
                "location": row["location"],
                "package_value_usd": row["package_value_usd"],
                "mobilization_date": row["mobilization_date"],
                "policy": json.loads(row["policy_json"]),
                "policy_hash": row["policy_hash"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        finally:
            conn.close()

    def list_projects(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            prows = conn.execute("SELECT * FROM projects ORDER BY created_at ASC").fetchall()
            out: list[dict[str, Any]] = []
            for p in prows:
                vrows = conn.execute(
                    "SELECT latest_report_json FROM project_vendors WHERE project_id = ?",
                    (p["project_id"],),
                ).fetchall()
                counts = {"PASS": 0, "FLAG": 0, "HOLD_FOR_HUMAN": 0, "FAIL": 0, "PENDING": 0}
                for vr in vrows:
                    if vr["latest_report_json"]:
                        rep = json.loads(vr["latest_report_json"])
                        v = rep.get("verdict", "HOLD_FOR_HUMAN")
                        counts[v] = counts.get(v, 0) + 1
                    else:
                        counts["PENDING"] += 1
                out.append({
                    "project_id": p["project_id"],
                    "name": p["name"],
                    "location": p["location"],
                    "package_value_usd": p["package_value_usd"],
                    "mobilization_date": p["mobilization_date"],
                    "policy_hash": p["policy_hash"],
                    "policy": json.loads(p["policy_json"]),
                    "vendor_count": len(vrows),
                    "verdict_counts": counts,
                    "created_at": p["created_at"],
                })
            return out
        finally:
            conn.close()

    def delete_project(self, project_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM projects WHERE project_id = ?", (project_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def update_project_policy(
        self,
        project_id: str,
        updates: dict[str, Any],
        re_evaluate: bool = True,
    ) -> dict[str, Any] | None:
        proj = self.get_project(project_id)
        if not proj:
            return None

        pol = copy.deepcopy(proj["policy"])
        pkg_val = float(updates.get("package_value_usd", proj["package_value_usd"]))
        mob_date = str(updates.get("mobilization_date", proj["mobilization_date"]))

        consts = pol.setdefault("constants", {})
        if "max_emr" in updates and updates["max_emr"] is not None:
            consts["emr_cap"] = float(updates["max_emr"])
        if "emr_watch_max" in updates and updates["emr_watch_max"] is not None:
            consts["emr_watch_max"] = float(updates["emr_watch_max"])
        if "min_cgl_usd" in updates and updates["min_cgl_usd"] is not None:
            consts["min_cgl_per_occurrence_usd"] = float(updates["min_cgl_usd"])
        if "min_umbrella_usd" in updates and updates["min_umbrella_usd"] is not None:
            consts["min_umbrella_usd"] = float(updates["min_umbrella_usd"])
        if "min_single_bond_ratio" in updates and updates["min_single_bond_ratio"] is not None:
            ratio = float(updates["min_single_bond_ratio"])
            for rule in pol.get("rules", []):
                if rule.get("id") == "BOND_SINGLE_PROJECT_MIN":
                    rule["multiplier"] = ratio
        if "require_additional_insured" in updates:
            req_ai = bool(updates["require_additional_insured"])
            for rule in pol.get("rules", []):
                if rule.get("id") == "COI_ADDL_INSURED":
                    rule["on_violation"] = "FLAG" if req_ai else "PASS"
                    rule["on_missing"] = "FLAG" if req_ai else "PASS"
        if "constants" in updates and isinstance(updates["constants"], dict):
            consts.update(updates["constants"])
        if "required_documents" in updates and isinstance(updates["required_documents"], list):
            pol["required_documents"] = updates["required_documents"]

        p_hash = _policy_hash(pol)
        now = _now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE projects SET package_value_usd=?, mobilization_date=?, policy_json=?, policy_hash=?, updated_at=? "
                "WHERE project_id=?",
                (pkg_val, mob_date, json.dumps(pol), p_hash, now, project_id),
            )
            conn.commit()
        finally:
            conn.close()

        if re_evaluate:
            self.re_evaluate_project_from_cache(project_id)

        return self.get_project(project_id)

    def re_evaluate_project_from_cache(self, project_id: str) -> list[dict[str, Any]]:
        """Re-decide every vendor in *project_id* from cached facts (zero LLM calls), falling back to full run if uncached."""
        proj = self.get_project(project_id)
        if not proj:
            return []
        pol = proj["policy"]
        p_hash = proj["policy_hash"]
        ctx = ProjectContext(
            package_value_usd=proj["package_value_usd"],
            mobilization_date=proj["mobilization_date"],
        )

        vendors = self.list_vendors(project_id, include_full=True)
        updated: list[dict[str, Any]] = []
        for v in vendors:
            rep_dict = v.get("report")
            if rep_dict and rep_dict.get("facts"):
                rep_obj = PrequalificationReport.model_validate(rep_dict)
                res = redecide_from_facts(
                    facts=rep_obj.facts,
                    policy_json=pol,
                    policy_hash=p_hash,
                    context=ctx,
                    integrity_findings=rep_obj.integrity_findings,
                    missing_documents=rep_obj.missing_documents,
                )
                rep_obj.verdict = res["verdict"]
                rep_obj.eligible_for_award = res["eligible_for_award"]
                rep_obj.risk_tier = res["risk_tier"]
                rep_obj.pillar_status = res["pillar_status"]
                rep_obj.findings = res["findings"]
                rep_obj.rfis = res["rfis"]
                rep_obj.requires_human_review = res["requires_human_review"]
                rep_obj.confidence = res["confidence"]
                rep_obj.telemetry.policy_hash = p_hash
                rep_obj.handoff.eligible_for_award = res["eligible_for_award"]
                rep_obj.handoff.risk_tier = res["risk_tier"]
                rep_obj.handoff.max_bondable_package_usd = res["max_bondable_package_usd"]
                rep_obj.handoff.conditional_rfis = [r for r in res["rfis"] if res["eligible_for_award"]]
                rep_obj.handoff.blocking_findings = [
                    f for f in res["findings"] + rep_obj.integrity_findings if f.status in ("FAIL", "HOLD")
                ]
                rep_obj.handoff.policy_hash = p_hash
                self._save_vendor_report(project_id, v["vendor_id"], rep_obj)
                updated.append(self.get_vendor(project_id, v["vendor_id"]))  # type: ignore[arg-type]
            else:
                updated.append(self.run_vendor_audit(project_id, v["vendor_id"]))
        return updated

    # ── Vendor CRUD & Execution ────────────────────────────────────────

    def add_vendor(
        self,
        project_id: str,
        vendor_name: str,
        raw_bid_usd: float = 0.0,
        license_number: str = "",
        folder_path: str = "",
        vendor_id: str | None = None,
        run_immediately: bool = False,
        state: str = "",
        city: str = "",
        entity_type: str = "SYNTHETIC",
        deep_audit: bool = False,
    ) -> dict[str, Any]:
        vid = vendor_id or f"v-{uuid.uuid4().hex[:8]}"
        if not folder_path:
            dest = UPLOADS_DIR / project_id / vid
            dest.mkdir(parents=True, exist_ok=True)
            folder_path = str(dest)

        now = _now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO project_vendors "
                "(vendor_id, project_id, vendor_name, raw_bid_usd, license_number, state, city, entity_type, folder_path, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (vid, project_id, vendor_name, float(raw_bid_usd), license_number, state, city, entity_type, folder_path, now, now),
            )
            conn.commit()
        finally:
            conn.close()

        if run_immediately:
            return self.run_vendor_audit(project_id, vid, deep_audit=deep_audit)
        return self.get_vendor(project_id, vid)  # type: ignore[return-value]

    def _save_vendor_report(
        self,
        project_id: str,
        vendor_id: str,
        report: PrequalificationReport,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE project_vendors SET latest_run_id=?, latest_report_json=?, updated_at=? "
                "WHERE project_id=? AND vendor_id=?",
                (report.run_id, report.model_dump_json(), _now_iso(), project_id, vendor_id),
            )
            conn.commit()
        finally:
            conn.close()

    def run_vendor_audit(
        self,
        project_id: str,
        vendor_id: str,
        deep_audit: bool = False,
        runtime_config: RuntimeConfig | None = None,
    ) -> dict[str, Any]:
        proj = self.get_project(project_id)
        if not proj:
            raise ValueError(f"Project not found: {project_id}")

        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM project_vendors WHERE project_id=? AND vendor_id=?",
                (project_id, vendor_id),
            ).fetchone()
            if not row:
                raise ValueError(f"Vendor not found: {vendor_id}")
        finally:
            conn.close()

        folder = _resolve_vendor_folder(row["folder_path"], vendor_id)
        packet_paths = sorted(
            str(p) for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() in (".pdf", ".csv")
        ) if folder.is_dir() else []
        if not packet_paths:
            raise ValueError(f"No PDF or CSV packet files found in vendor folder: {folder}")

        ctx = ProjectContext(
            package_value_usd=proj["package_value_usd"],
            mobilization_date=proj["mobilization_date"],
        )
        cfg = runtime_config or load_runtime_config()
        rep = run_prequalification(
            vendor_id=vendor_id,
            vendor_legal_name=row["vendor_name"],
            packet_paths=packet_paths,
            project_context=ctx,
            runstore=self.runstore,
            bypass_cache=True,
            runtime_config=cfg,
            deep_audit=False,
        )
        if deep_audit and cfg.mode == "cloud":
            fact_map = {f.key: f for f in rep.facts}
            lic_state = fact_map.get("license.state")
            lic_num = fact_map.get("license.number")
            rep.deep_audit = run_deep_audit(
                vendor_name=rep.vendor_legal_name or row["vendor_name"],
                state=(row["state"] or (str(lic_state.value) if lic_state and lic_state.value else None)),
                city=(row["city"] or None),
                license_number=(row["license_number"] or (str(lic_num.value) if lic_num and lic_num.value else None)),
                runtime_config=cfg,
            )
            rep.telemetry.web_search_enabled = rep.deep_audit.enabled

        # Apply project's custom policy thresholds if different from default
        if proj["policy_hash"] != rep.telemetry.policy_hash:
            res = redecide_from_facts(
                facts=rep.facts,
                policy_json=proj["policy"],
                policy_hash=proj["policy_hash"],
                context=ctx,
                integrity_findings=rep.integrity_findings,
                missing_documents=rep.missing_documents,
            )
            rep.verdict = res["verdict"]
            rep.eligible_for_award = res["eligible_for_award"]
            rep.risk_tier = res["risk_tier"]
            rep.pillar_status = res["pillar_status"]
            rep.findings = res["findings"]
            rep.rfis = res["rfis"]
            rep.requires_human_review = res["requires_human_review"]
            rep.confidence = res["confidence"]
            rep.telemetry.policy_hash = proj["policy_hash"]
            rep.handoff.eligible_for_award = res["eligible_for_award"]
            rep.handoff.risk_tier = res["risk_tier"]
            rep.handoff.max_bondable_package_usd = res["max_bondable_package_usd"]
            rep.handoff.conditional_rfis = [r for r in res["rfis"] if res["eligible_for_award"]]
            rep.handoff.blocking_findings = [
                f for f in res["findings"] + rep.integrity_findings if f.status in ("FAIL", "HOLD")
            ]
            rep.handoff.policy_hash = proj["policy_hash"]

        self._save_vendor_report(project_id, vendor_id, rep)
        return self.get_vendor(project_id, vendor_id)  # type: ignore[return-value]

    def run_all_vendors(
        self,
        project_id: str,
        deep_audit: bool = False,
        runtime_config: RuntimeConfig | None = None,
    ) -> list[dict[str, Any]]:
        vendors = self.list_vendors(project_id, include_full=False)
        return [
            self.run_vendor_audit(project_id, v["vendor_id"], deep_audit=deep_audit, runtime_config=runtime_config)
            for v in vendors
        ]

    def run_vendor_deep_audit(
        self,
        project_id: str,
        vendor_id: str,
        runtime_config: RuntimeConfig | None = None,
    ) -> dict[str, Any]:
        """Run on-demand Deep Web Research for a single vendor without re-parsing PDFs."""
        v = self.get_vendor(project_id, vendor_id)
        if not v:
            raise ValueError(f"Vendor not found: {vendor_id}")
        cfg = runtime_config or load_runtime_config()
        rep_dict = v.get("report")
        if not rep_dict:
            return self.run_vendor_audit(project_id, vendor_id, deep_audit=True, runtime_config=cfg)

        rep_obj = PrequalificationReport.model_validate(rep_dict)
        fact_map = {f.key: f for f in rep_obj.facts}
        lic_state = fact_map.get("license.state")
        lic_num = fact_map.get("license.number")

        da = run_deep_audit(
            vendor_name=rep_obj.vendor_legal_name or v["vendor_name"],
            state=(v.get("state") or (str(lic_state.value) if lic_state and lic_state.value else None)),
            city=(v.get("city") or None),
            license_number=(v.get("license_number") or (str(lic_num.value) if lic_num and lic_num.value else None)),
            runtime_config=cfg,
        )
        rep_obj.deep_audit = da
        rep_obj.telemetry.web_search_enabled = da.enabled
        self._save_vendor_report(project_id, vendor_id, rep_obj)
        return self.get_vendor(project_id, vendor_id)  # type: ignore[return-value]

    def _format_vendor_row(self, row: sqlite3.Row, include_full: bool = False) -> dict[str, Any]:
        rep = json.loads(row["latest_report_json"]) if row["latest_report_json"] else None
        summary = {
            "vendor_id": row["vendor_id"],
            "project_id": row["project_id"],
            "vendor_name": row["vendor_name"],
            "raw_bid_usd": row["raw_bid_usd"],
            "license_number": row["license_number"],
            "state": row["state"],
            "city": row["city"],
            "entity_type": row["entity_type"],
            "folder_path": str(_resolve_vendor_folder(row["folder_path"], row["vendor_id"])),
            "latest_run_id": row["latest_run_id"],
            "verdict": rep.get("verdict", "PENDING") if rep else "PENDING",
            "eligible_for_award": rep.get("eligible_for_award", False) if rep else False,
            "risk_tier": rep.get("risk_tier", "HIGH") if rep else "HIGH",
            "composite_score": compute_composite_score(rep) if rep else 0,
            "confidence": rep.get("confidence", 0.0) if rep else 0.0,
            "pillar_status": rep.get("pillar_status", {}) if rep else {},
            "missing_documents_count": len(rep.get("missing_documents", [])) if rep else 0,
            "integrity_flags_count": len(rep.get("integrity_findings", [])) if rep else 0,
            "rfis_count": len(rep.get("rfis", [])) if rep else 0,
            "telemetry": rep.get("telemetry", {}) if rep else {},
            "bid_gate_handoff": build_amber_handoff(rep) if rep else None,
            "updated_at": row["updated_at"],
        }
        if include_full and rep is not None:
            summary["report"] = rep
        return summary

    def list_vendors(self, project_id: str, include_full: bool = False) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM project_vendors WHERE project_id = ? ORDER BY created_at ASC",
                (project_id,),
            ).fetchall()
            return [self._format_vendor_row(r, include_full=include_full) for r in rows]
        finally:
            conn.close()

    def get_vendor(self, project_id: str, vendor_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM project_vendors WHERE project_id=? AND vendor_id=?",
                (project_id, vendor_id),
            ).fetchone()
            return self._format_vendor_row(row, include_full=True) if row else None
        finally:
            conn.close()

    def delete_vendor(self, project_id: str, vendor_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM project_vendors WHERE project_id=? AND vendor_id=?",
                (project_id, vendor_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
