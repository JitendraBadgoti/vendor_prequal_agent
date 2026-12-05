"""Integration tests for Multi-Project Flask Web UI & REST API (tests/test_webui_api.py)."""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.workspace_store import WorkspaceStore
from webui import create_app


def _make_client(tmp_path: Path):
    store = WorkspaceStore(
        db_path=tmp_path / "workspace.db",
        runstore_path=tmp_path / "runstore.db",
        auto_seed=True,
    )
    app = create_app(store=store)
    app.config["TESTING"] = True
    return app.test_client()


def test_index_and_seeded_project_alpha(tmp_path: Path):
    client = _make_client(tmp_path)
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert b"KAYA // PREQUAL AGENT" in r_idx.data

    r_proj = client.get("/api/projects")
    assert r_proj.status_code == 200
    projects = r_proj.get_json()["projects"]
    assert len(projects) == 1
    alpha = projects[0]
    assert "Project Alpha" in alpha["name"]
    assert alpha["vendor_count"] == 5
    assert alpha["verdict_counts"]["FAIL"] == 1
    assert alpha["verdict_counts"]["FLAG"] == 1
    assert alpha["verdict_counts"]["HOLD_FOR_HUMAN"] == 2


def test_policy_update_flips_verdict_live(tmp_path: Path):
    client = _make_client(tmp_path)
    alpha_id = client.get("/api/projects").get_json()["projects"][0]["project_id"]

    # Tighten EMR cap to 0.90 -> GridSpec (EMR 0.96) flips from FLAG to FAIL
    r_put = client.put(
        f"/api/projects/{alpha_id}/policy",
        json={"max_emr": 0.90, "re_evaluate": True},
    )
    assert r_put.status_code == 200
    vendors = {v["vendor_id"]: v for v in r_put.get_json()["vendors"]}
    assert vendors["vendor_b"]["verdict"] == "FAIL"
    assert vendors["vendor_b"]["eligible_for_award"] is False


def test_create_project_upload_vendor_audit_and_delete(tmp_path: Path):
    client = _make_client(tmp_path)

    # Create project
    r_new = client.post("/api/projects", json={
        "name": "Project Beta — 13.8kV",
        "location": "Phoenix, AZ",
        "package_value_usd": 6_000_000,
        "mobilization_date": "2027-06-01",
        "max_emr": 1.0,
    })
    assert r_new.status_code == 201
    pid = r_new.get_json()["project"]["project_id"]

    # Upload vendor PDF from sample_data/vendor_b
    sample_pdf = ROOT / "sample_data" / "vendor_b" / "01_contractor_license.pdf"
    r_add = client.post(
        f"/api/projects/{pid}/vendors",
        data={
            "vendor_name": "GridSpec Industrial LLC",
            "raw_bid_usd": "5800000",
            "license_number": "TX-EC-5591042",
            "run_immediately": "true",
            "files": (io.BytesIO(sample_pdf.read_bytes()), "01_contractor_license.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert r_add.status_code == 201
    vid = r_add.get_json()["vendor"]["vendor_id"]

    # Fetch detail + Amber handoff
    r_det = client.get(f"/api/projects/{pid}/vendors/{vid}")
    assert r_det.status_code == 200
    detail = r_det.get_json()["vendor"]
    assert detail["bid_gate_handoff"] is not None
    assert "eligible_for_award" in detail["bid_gate_handoff"]
    assert detail["verdict"] == "HOLD_FOR_HUMAN"  # only license uploaded, missing OSHA/Surety/COI

    # Delete vendor & project
    assert client.delete(f"/api/projects/{pid}/vendors/{vid}").status_code == 200
    assert client.delete(f"/api/projects/{pid}").status_code == 200


def test_strict_square_css_zero_border_radius():
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    radii = re.findall(r"border-radius\s*:\s*([^;]+);", css, re.IGNORECASE)
    assert radii, "Expected explicit border-radius: 0px rules in styles.css"
    for r in radii:
        assert r.strip().lower().startswith("0"), f"Non-zero border-radius found: {r}"


def test_evidence_and_pdf_file_endpoints(tmp_path: Path):
    client = _make_client(tmp_path)
    alpha_id = client.get("/api/projects").get_json()["projects"][0]["project_id"]

    r_ev = client.get(
        f"/api/projects/{alpha_id}/vendors/vendor_a/evidence",
        query_string={
            "filename": "05_litigation_and_refs.pdf",
            "page_no": "1",
            "quote": "Unresolved Judgments: $0",
        },
    )
    assert r_ev.status_code == 200
    ev = r_ev.get_json()
    assert ev["matched_lines"]
    assert ev["pdf_url"].endswith("05_litigation_and_refs.pdf#page=1")

    r_pdf = client.get(f"/api/projects/{alpha_id}/vendors/vendor_a/files/05_litigation_and_refs.pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.mimetype == "application/pdf"
    assert r_pdf.data.startswith(b"%PDF")

    assert ev.get("preview_url")
    r_prev = client.get(ev["preview_url"])
    assert r_prev.status_code == 200
    assert r_prev.mimetype == "image/png"
    assert r_prev.data.startswith(b"\x89PNG")


def test_add_and_remove_vendor_files(tmp_path: Path):
    client = _make_client(tmp_path)
    r_p = client.post("/api/projects", json={"name": "File Mgmt Project", "package_value_usd": 1000000})
    pid = r_p.get_json()["project"]["project_id"]

    pdf1 = ROOT / "sample_data" / "vendor_b" / "01_contractor_license.pdf"
    pdf2 = ROOT / "sample_data" / "vendor_b" / "02_surety_letter.pdf"
    with open(pdf1, "rb") as fh:
        r_v = client.post(
            f"/api/projects/{pid}/vendors",
            data={"vendor_name": "FileTest Co", "raw_bid_usd": "900000", "run_immediately": "false", "files": (fh, "01_contractor_license.pdf")},
            content_type="multipart/form-data",
        )
    assert r_v.status_code == 201
    vid = r_v.get_json()["vendor"]["vendor_id"]

    with open(pdf2, "rb") as fh:
        r_up = client.post(
            f"/api/projects/{pid}/vendors/{vid}/files",
            data={"files": (fh, "02_surety_letter.pdf")},
            content_type="multipart/form-data",
        )
    assert r_up.status_code == 201
    names = [f["name"] for f in r_up.get_json()["files"]]
    assert "01_contractor_license.pdf" in names and "02_surety_letter.pdf" in names

    r_del = client.delete(f"/api/projects/{pid}/vendors/{vid}/files/02_surety_letter.pdf")
    assert r_del.status_code == 200
    assert [f["name"] for f in r_del.get_json()["files"]] == ["01_contractor_license.pdf"]
