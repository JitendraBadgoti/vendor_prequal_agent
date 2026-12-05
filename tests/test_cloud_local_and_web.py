"""Tests for Dual-Mode Runtime (Cloud vs Local Air-Gapped) and Cloud Deep Web Research."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.deep_audit as deep_audit
import core.local_runtime as local_runtime
from core.workspace_store import WorkspaceStore
from schemas import RuntimeConfig, TelemetryMeta, WebFinding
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


def test_local_probe_unused_port_returns_disconnected():
    # Port 59999 should be unused
    st = local_runtime.check_local_connection("http://127.0.0.1:59999/v1")
    assert st.connected is False
    assert st.status == "NO_LOCAL_MODEL_CONNECTED"


def test_local_mode_disconnected_returns_503_never_falls_back(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(local_runtime, "DEFAULT_RUNTIME_CONFIG_PATH", tmp_path / "rt.json")
    client = _make_client(tmp_path)

    client.post("/api/runtime/config", json={
        "mode": "local",
        "local_base_url": "http://127.0.0.1:59999/v1",
    })

    alpha_id = client.get("/api/projects").get_json()["projects"][0]["project_id"]
    r_run = client.post(f"/api/projects/{alpha_id}/vendors/vendor_b/run", json={"deep_audit": True})
    assert r_run.status_code == 503
    assert r_run.get_json()["error"] == "NO_LOCAL_MODEL_CONNECTED"


def test_local_mode_locks_deep_audit_off_and_blocks_403(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(local_runtime, "DEFAULT_RUNTIME_CONFIG_PATH", tmp_path / "rt.json")
    client = _make_client(tmp_path)

    client.post("/api/runtime/config", json={
        "mode": "local",
        "local_base_url": "http://127.0.0.1:59999/v1",
    })

    # Status endpoint reports deep_audit_allowed == False
    st = client.get("/api/runtime/status").get_json()
    assert st["deep_audit_allowed"] is False

    # Direct deep-audit endpoint returns 403 DISABLED_LOCAL_MODE
    alpha_id = client.get("/api/projects").get_json()["projects"][0]["project_id"]
    r_da = client.post(f"/api/projects/{alpha_id}/vendors/vendor_b/deep-audit", json={})
    assert r_da.status_code == 403
    assert r_da.get_json()["error"] == "DISABLED_LOCAL_MODE"

    # Direct call to run_deep_audit returns DISABLED_LOCAL_MODE with zero network calls
    da_rep = deep_audit.run_deep_audit("GridSpec Industrial LLC", runtime_config=RuntimeConfig(mode="local"))
    assert da_rep.enabled is False
    assert da_rep.status == "DISABLED_LOCAL_MODE"


def test_deep_audit_url_whitelist_and_entity_disambiguation(monkeypatch):
    # Mock search results: one matching TX vendor, one wrong-state FL collision
    fake_results = [
        {
            "url": "https://www.osha.gov/pls/imis/establishment.html?id=114287",
            "title": "GridSpec Industrial LLC — Texas OSHA Inspection",
            "snippet": "GridSpec Industrial LLC in Texas received one serious citation for 480V lockout/tagout.",
        },
        {
            "url": "https://sunbiz.org/gridspec-florida",
            "title": "GridSpec Residential Electric LLC — Miami, Florida",
            "snippet": "GridSpec Residential Electric LLC is a residential contractor in Miami, Florida.",
        },
    ]
    monkeypatch.setattr(deep_audit, "_execute_searches", lambda q: (fake_results, "ddgs", False))

    # LLM returns 1 confirmed, 1 wrong-state collision, and 1 hallucinated URL
    def fake_llm(sys_p, user_p, schema, runtime_config=None):
        out = deep_audit._WebSynthesisOutput(
            findings=[
                WebFinding(
                    category="SAFETY_OSHA",
                    severity="WARNING",
                    title="Texas OSHA Inspection",
                    summary="One serious citation on 480V lockout/tagout.",
                    source_url="https://www.osha.gov/pls/imis/establishment.html?id=114287",
                    snippet_quote="GridSpec Industrial LLC in Texas received one serious citation for 480V lockout/tagout.",
                    entity_match_confidence=0.9,
                    entity_match_status="CONFIRMED_MATCH",
                ),
                WebFinding(
                    category="LICENSING_PUBLIC",
                    severity="INFO",
                    title="Florida Company",
                    summary="Residential contractor in Miami, Florida.",
                    source_url="https://sunbiz.org/gridspec-florida",
                    snippet_quote="GridSpec Residential Electric LLC is a residential contractor in Miami, Florida.",
                    entity_match_confidence=0.8,
                    entity_match_status="CONFIRMED_MATCH",  # deterministic disambiguator must downgrade this!
                ),
                WebFinding(
                    category="DEBARMENT_EXCLUSION",
                    severity="CRITICAL",
                    title="Fabricated Debarment",
                    summary="Made up URL.",
                    source_url="https://sam.gov/fabricated-url-not-in-search",
                    snippet_quote="Fabricated quote.",
                    entity_match_confidence=0.9,
                    entity_match_status="CONFIRMED_MATCH",
                ),
            ],
            advisory_rfis=["Confirm OSHA lockout/tagout corrective action."],
        )
        return out, TelemetryMeta(mode="cloud", model="gemini-3.1-flash-lite", usd=0.001)

    monkeypatch.setattr(deep_audit, "call_structured_llm", fake_llm)

    rep = deep_audit.run_deep_audit(
        "GridSpec Industrial LLC",
        state="Texas",
        license_number="TX-EC-5591042",
        runtime_config=RuntimeConfig(mode="cloud"),
    )
    assert rep.enabled is True
    assert rep.rejected_unverified_urls_count == 1  # fabricated URL stripped
    assert len(rep.findings) == 1
    assert rep.findings[0].source_tier == "GOV_REGISTRY"
    assert len(rep.name_collisions) == 1
    assert rep.name_collisions[0].entity_match_status == "POSSIBLE_NAME_COLLISION"
    assert rep.name_collisions[0].entity_match_confidence <= 0.45


def test_mocked_local_v1_models_probe_connected(monkeypatch):
    def fake_get_json(url: str, timeout: float = 2.0):
        if url.endswith("/models"):
            return {"data": [{"id": "qwen2.5:14b"}, {"id": "llama3.1:8b"}]}
        return None

    monkeypatch.setattr(local_runtime, "_http_get_json", fake_get_json)
    st = local_runtime.check_local_connection("http://localhost:11434/v1")
    assert st.connected is True
    assert st.status == "CONNECTED"
    assert st.available_models == ["qwen2.5:14b", "llama3.1:8b"]
    assert st.selected_model == "qwen2.5:14b"
