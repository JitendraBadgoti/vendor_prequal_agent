"""Flask Web UI & Multi-Project REST API (webui.py).

Strict Square UI Procurement Workbench for Kaya Vendor Pre-Qualification Specialist.
Keep server.py (FastMCP) intact; this app powers the interactive web workbench.

Usage:
    python webui.py   # http://127.0.0.1:5000
"""
from __future__ import annotations

import io
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pdfplumber
from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from PIL import Image, ImageDraw

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT.parent / ".env")
    load_dotenv(_ROOT / ".env")
except ImportError:
    pass

from core.local_runtime import (
    LocalModelNotConnectedError,
    check_local_connection,
    load_runtime_config,
    save_runtime_config,
)
from core.parser import parse_file
from core.registry.mock import seed_mock_db
from core.verifier import normalize_text
from core.workspace_store import UPLOADS_DIR, WorkspaceStore
from schemas import RuntimeConfig


def create_app(store: WorkspaceStore | None = None) -> Flask:
    seed_mock_db()
    ws = store or WorkspaceStore()

    app = Flask(
        __name__,
        template_folder=str(_ROOT / "templates"),
        static_folder=str(_ROOT / "static"),
    )
    app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB upload cap

    job_lock = threading.Lock()
    active_job: dict[str, Any] | None = None

    def _try_start_job(kind: str, project_id: str, vendor_id: str | None, label: str) -> dict[str, Any] | None:
        nonlocal active_job
        with job_lock:
            if active_job is not None:
                return dict(active_job)
            active_job = {
                "kind": kind,
                "projectId": project_id,
                "vendorId": vendor_id,
                "label": label,
                "started_at": time.time(),
            }
            return None

    def _finish_job() -> None:
        nonlocal active_job
        with job_lock:
            active_job = None

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/jobs/active")
    def api_active_job():
        with job_lock:
            job = dict(active_job) if active_job is not None else None
        return jsonify({"busy": job is not None, "job": job})

    # ── Runtime & Local Model Endpoints ────────────────────────────────

    @app.get("/api/runtime/status")
    def api_runtime_status():
        cfg = load_runtime_config()
        local_status = check_local_connection(cfg.local_base_url, cfg.local_model)
        return jsonify({
            "config": cfg.model_dump(mode="json"),
            "local_status": local_status.model_dump(mode="json"),
            "deep_audit_allowed": cfg.mode == "cloud",
        })

    @app.post("/api/runtime/config")
    def api_runtime_config():
        body = request.get_json(silent=True) or {}
        cur = load_runtime_config()
        mode = body.get("mode", cur.mode)
        if mode not in ("cloud", "local"):
            return jsonify({"error": "mode must be 'cloud' or 'local'"}), 400
        local_url = str(body.get("local_base_url", cur.local_base_url)).strip() or cur.local_base_url
        local_model = body.get("local_model", cur.local_model)
        cloud_model = str(body.get("cloud_model", cur.cloud_model)).strip() or cur.cloud_model

        new_cfg = RuntimeConfig(
            mode=mode,
            cloud_model=cloud_model,
            local_base_url=local_url,
            local_model=local_model,
        )
        save_runtime_config(new_cfg)
        if new_cfg.mode == "cloud" and "local_base_url" not in body:
            local_status_dict = {
                "connected": False,
                "status": "NO_LOCAL_MODEL_CONNECTED",
                "base_url": new_cfg.local_base_url,
                "available_models": [],
                "selected_model": new_cfg.local_model,
                "message": "Cloud mode active.",
            }
        else:
            local_status_dict = check_local_connection(new_cfg.local_base_url, new_cfg.local_model).model_dump(mode="json")
        return jsonify({
            "config": new_cfg.model_dump(mode="json"),
            "local_status": local_status_dict,
            "deep_audit_allowed": new_cfg.mode == "cloud",
        })

    # ── Projects ───────────────────────────────────────────────────────

    @app.get("/api/projects")
    def api_list_projects():
        return jsonify({"projects": ws.list_projects()})

    @app.post("/api/projects")
    def api_create_project():
        body = request.get_json(silent=True) or {}
        name = str(body.get("name", "")).strip()
        if not name:
            return jsonify({"error": "Project name is required."}), 400
        policy_overrides = body.get("policy") or {}
        for k in ("max_emr", "min_single_bond_ratio", "min_cgl_usd", "require_additional_insured", "required_documents"):
            if k in body and k not in policy_overrides:
                policy_overrides[k] = body[k]

        proj = ws.create_project(
            name=name,
            location=str(body.get("location", "")).strip(),
            package_value_usd=float(body.get("package_value_usd", 4_500_000.0)),
            mobilization_date=str(body.get("mobilization_date", "2027-03-01")).strip(),
            policy_overrides=policy_overrides,
        )
        return jsonify({"project": proj}), 201

    @app.put("/api/projects/<project_id>/policy")
    def api_update_policy(project_id: str):
        body = request.get_json(silent=True) or {}
        re_eval = bool(body.get("re_evaluate", True))
        proj = ws.update_project_policy(project_id, body, re_evaluate=re_eval)
        if not proj:
            return jsonify({"error": "Project not found."}), 404
        vendors = ws.list_vendors(project_id, include_full=False)
        return jsonify({"project": proj, "vendors": vendors})

    @app.delete("/api/projects/<project_id>")
    def api_delete_project(project_id: str):
        ok = ws.delete_project(project_id)
        if not ok:
            return jsonify({"error": "Project not found."}), 404
        return jsonify({"deleted": True, "project_id": project_id})

    # ── Vendors ────────────────────────────────────────────────────────

    @app.get("/api/projects/<project_id>/vendors")
    def api_list_vendors(project_id: str):
        proj = ws.get_project(project_id)
        if not proj:
            return jsonify({"error": "Project not found."}), 404
        vendors = ws.list_vendors(project_id, include_full=False)
        return jsonify({"project": proj, "vendors": vendors})

    @app.post("/api/projects/<project_id>/vendors")
    def api_add_vendor(project_id: str):
        proj = ws.get_project(project_id)
        if not proj:
            return jsonify({"error": "Project not found."}), 404

        if request.content_type and "multipart/form-data" in request.content_type:
            vendor_name = str(request.form.get("vendor_name", "")).strip()
            raw_bid_usd = float(request.form.get("raw_bid_usd", 0.0) or 0.0)
            license_number = str(request.form.get("license_number", "")).strip()
            state = str(request.form.get("state", "")).strip()
            city = str(request.form.get("city", "")).strip()
            entity_type = str(request.form.get("entity_type", "")).strip()
            web_only = str(request.form.get("web_only", "false")).lower() in ("true", "1", "yes", "on")
            run_immediately = str(request.form.get("run_immediately", "true")).lower() in ("true", "1", "yes", "on")
            files = [f for f in request.files.getlist("files") if f and f.filename]
        else:
            body = request.get_json(silent=True) or {}
            vendor_name = str(body.get("vendor_name", "")).strip()
            raw_bid_usd = float(body.get("raw_bid_usd", 0.0) or 0.0)
            license_number = str(body.get("license_number", "")).strip()
            state = str(body.get("state", "")).strip()
            city = str(body.get("city", "")).strip()
            entity_type = str(body.get("entity_type", "")).strip()
            web_only = bool(body.get("web_only", False))
            run_immediately = bool(body.get("run_immediately", True))
            files = []

        if not vendor_name:
            return jsonify({"error": "vendor_name is required."}), 400

        valid_files = []
        for f in files:
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(f.filename.replace("\\", "/")).name)
            if Path(safe_name).suffix.lower() in (".pdf", ".csv"):
                valid_files.append((f, safe_name))

        if not valid_files:
            return jsonify({
                "error": "At least one PDF or CSV packet file is required."
            }), 400

        if not entity_type:
            entity_type = "SYNTHETIC"

        slug = re.sub(r"[^a-z0-9]+", "-", vendor_name.lower()).strip("-")[:32] or "vendor"
        vendor_id = f"{slug}-{uuid.uuid4().hex[:6]}"

        run_now = bool(run_immediately)
        if run_now:
            busy = _try_start_job("run_vendor", project_id, vendor_id, f"ADDING & AUDITING: {vendor_name}")
            if busy is not None:
                return jsonify({"error": f"Another job is already running: {busy['label']}", "job": busy}), 409

        upload_dir = UPLOADS_DIR / project_id / vendor_id
        upload_dir.mkdir(parents=True, exist_ok=True)
        for f, safe_name in valid_files:
            f.save(upload_dir / safe_name)

        try:
            vendor = ws.add_vendor(
                project_id=project_id,
                vendor_name=vendor_name,
                raw_bid_usd=raw_bid_usd,
                license_number=license_number,
                folder_path=str(upload_dir),
                vendor_id=vendor_id,
                run_immediately=run_now,
                state=state,
                city=city,
                entity_type=entity_type,
                deep_audit=False,
            )
        except LocalModelNotConnectedError as exc:
            return jsonify(exc.payload), 503
        except Exception as exc:
            return jsonify({"error": f"Add vendor failed: {exc}"}), 502
        finally:
            if run_now:
                _finish_job()
        return jsonify({"vendor": vendor}), 201

    @app.post("/api/projects/<project_id>/vendors/<vendor_id>/run")
    def api_run_vendor(project_id: str, vendor_id: str):
        body = request.get_json(silent=True) or {}
        cfg = load_runtime_config()
        deep_audit = False if cfg.mode == "local" else bool(body.get("deep_audit", False))
        v_info = ws.get_vendor(project_id, vendor_id)
        v_label = v_info["vendor_name"] if v_info else vendor_id
        busy = _try_start_job("run_vendor", project_id, vendor_id, f"RUNNING AUDIT: {v_label}")
        if busy is not None:
            return jsonify({"error": f"Another job is already running: {busy['label']}", "job": busy}), 409
        try:
            vendor = ws.run_vendor_audit(
                project_id, vendor_id, deep_audit=deep_audit, runtime_config=cfg
            )
        except LocalModelNotConnectedError as exc:
            return jsonify(exc.payload), 503
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": f"Audit failed: {exc}"}), 502
        finally:
            _finish_job()
        return jsonify({"vendor": vendor})

    @app.post("/api/projects/<project_id>/vendors/<vendor_id>/deep-audit")
    def api_vendor_deep_audit(project_id: str, vendor_id: str):
        cfg = load_runtime_config()
        if cfg.mode == "local":
            return jsonify({
                "error": "DISABLED_LOCAL_MODE",
                "message": "Web research is locked OFF in Local Air-Gapped mode.",
            }), 403
        v_info = ws.get_vendor(project_id, vendor_id)
        v_label = v_info["vendor_name"] if v_info else vendor_id
        busy = _try_start_job("deep_audit", project_id, vendor_id, f"RUNNING DEEP SEARCH: {v_label}")
        if busy is not None:
            return jsonify({"error": f"Another job is already running: {busy['label']}", "job": busy}), 409
        try:
            vendor = ws.run_vendor_deep_audit(project_id, vendor_id, runtime_config=cfg)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": f"Deep audit failed: {exc}"}), 502
        finally:
            _finish_job()
        return jsonify({"vendor": vendor})

    @app.post("/api/projects/<project_id>/run-all")
    def api_run_all(project_id: str):
        proj = ws.get_project(project_id)
        if not proj:
            return jsonify({"error": "Project not found."}), 404
        body = request.get_json(silent=True) or {}
        cfg = load_runtime_config()
        deep_audit = False if cfg.mode == "local" else bool(body.get("deep_audit", False))
        busy = _try_start_job("run_all", project_id, None, f"RUNNING ALL AUDITS: {proj['name']}")
        if busy is not None:
            return jsonify({"error": f"Another job is already running: {busy['label']}", "job": busy}), 409
        try:
            vendors = ws.run_all_vendors(project_id, deep_audit=deep_audit, runtime_config=cfg)
        except LocalModelNotConnectedError as exc:
            return jsonify(exc.payload), 503
        except Exception as exc:
            return jsonify({"error": f"Audit failed: {exc}"}), 502
        finally:
            _finish_job()
        return jsonify({"project": proj, "vendors": vendors})

    @app.get("/api/projects/<project_id>/vendors/<vendor_id>")
    def api_get_vendor(project_id: str, vendor_id: str):
        vendor = ws.get_vendor(project_id, vendor_id)
        if not vendor:
            return jsonify({"error": "Vendor not found."}), 404
        vendor["files"] = _list_vendor_files(vendor["folder_path"])
        return jsonify({"vendor": vendor})

    def _list_vendor_files(folder_path: str) -> list[dict[str, Any]]:
        folder = Path(folder_path)
        if not folder.is_dir():
            return []
        out = []
        for p in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
            if p.is_file() and p.suffix.lower() in (".pdf", ".csv"):
                out.append({"name": p.name, "size_bytes": p.stat().st_size})
        return out

    @app.post("/api/projects/<project_id>/vendors/<vendor_id>/files")
    def api_upload_vendor_files(project_id: str, vendor_id: str):
        vendor = ws.get_vendor(project_id, vendor_id)
        if not vendor:
            return jsonify({"error": "Vendor not found."}), 404
        files = [f for f in request.files.getlist("files") if f and f.filename]
        folder = Path(vendor["folder_path"]).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        saved: list[str] = []
        for f in files:
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(f.filename.replace("\\", "/")).name)
            if Path(safe_name).suffix.lower() in (".pdf", ".csv"):
                f.save(folder / safe_name)
                saved.append(safe_name)
        if not saved:
            return jsonify({"error": "No valid .pdf or .csv files uploaded."}), 400
        vendor["files"] = _list_vendor_files(str(folder))
        return jsonify({"saved": saved, "files": vendor["files"], "vendor": vendor}), 201

    @app.delete("/api/projects/<project_id>/vendors/<vendor_id>/files/<path:filename>")
    def api_delete_vendor_file(project_id: str, vendor_id: str, filename: str):
        vendor = ws.get_vendor(project_id, vendor_id)
        if not vendor:
            return jsonify({"error": "Vendor not found."}), 404
        folder = Path(vendor["folder_path"]).resolve()
        target = (folder / Path(filename).name).resolve()
        if target.parent != folder or not target.is_file():
            return jsonify({"error": "File not found."}), 404
        target.unlink()
        files = _list_vendor_files(str(folder))
        vendor["files"] = files
        return jsonify({"deleted": True, "filename": target.name, "files": files, "vendor": vendor})

    @app.delete("/api/projects/<project_id>/vendors/<vendor_id>")
    def api_delete_vendor(project_id: str, vendor_id: str):
        ok = ws.delete_vendor(project_id, vendor_id)
        if not ok:
            return jsonify({"error": "Vendor not found."}), 404
        return jsonify({"deleted": True, "vendor_id": vendor_id})

    @app.get("/api/projects/<project_id>/vendors/<vendor_id>/files/<path:filename>")
    def api_serve_vendor_file(project_id: str, vendor_id: str, filename: str):
        vendor = ws.get_vendor(project_id, vendor_id)
        if not vendor:
            return jsonify({"error": "Vendor not found."}), 404
        folder = Path(vendor["folder_path"]).resolve()
        target = (folder / Path(filename).name).resolve()
        if target.parent != folder or not target.is_file():
            return jsonify({"error": "File not found."}), 404
        mime = "application/pdf" if target.suffix.lower() == ".pdf" else "text/plain"
        return send_from_directory(str(folder), target.name, mimetype=mime)

    @app.get("/api/projects/<project_id>/vendors/<vendor_id>/evidence")
    def api_get_evidence_line(project_id: str, vendor_id: str):
        vendor = ws.get_vendor(project_id, vendor_id)
        if not vendor:
            return jsonify({"error": "Vendor not found."}), 404
        filename = Path(request.args.get("filename", "")).name
        page_no = int(request.args.get("page_no", "1") or "1")
        quote = request.args.get("quote", "")
        if not filename:
            return jsonify({"error": "filename is required."}), 400

        folder = Path(vendor["folder_path"]).resolve()
        target = (folder / filename).resolve()
        if target.parent != folder or not target.is_file():
            return jsonify({"error": "File not found."}), 404

        pages, _ = parse_file(target)
        page_obj = next((p for p in pages if p.page_no == page_no), pages[0] if pages else None)
        if not page_obj:
            return jsonify({"error": "Page not found."}), 404

        lines = page_obj.text.splitlines()
        norm_q = normalize_text(quote)
        matched_lines: list[int] = []
        if norm_q:
            for idx, ln in enumerate(lines, 1):
                nl = normalize_text(ln)
                if nl and (norm_q in nl or nl in norm_q):
                    matched_lines.append(idx)

        pdf_url = f"/api/projects/{project_id}/vendors/{vendor_id}/files/{filename}#page={page_no}"
        preview_url = (
            f"/api/projects/{project_id}/vendors/{vendor_id}/evidence-preview?"
            + urlencode({"filename": filename, "page_no": str(page_obj.page_no), "quote": quote})
            if target.suffix.lower() == ".pdf"
            else ""
        )
        return jsonify({
            "filename": filename,
            "page_no": page_obj.page_no,
            "total_pages": len(pages),
            "quote": quote,
            "matched_lines": matched_lines,
            "lines": [{"line_no": i, "text": ln} for i, ln in enumerate(lines, 1)],
            "pdf_url": pdf_url,
            "preview_url": preview_url,
        })

    @app.get("/api/projects/<project_id>/vendors/<vendor_id>/evidence-preview")
    def api_get_evidence_preview(project_id: str, vendor_id: str):
        vendor = ws.get_vendor(project_id, vendor_id)
        if not vendor:
            return jsonify({"error": "Vendor not found."}), 404
        filename = Path(request.args.get("filename", "")).name
        page_no = int(request.args.get("page_no", "1") or "1")
        quote = request.args.get("quote", "")
        folder = Path(vendor["folder_path"]).resolve()
        target = (folder / filename).resolve()
        if target.parent != folder or not target.is_file() or target.suffix.lower() != ".pdf":
            return jsonify({"error": "PDF file not found."}), 404

        res = 150
        scale = res / 72.0
        with pdfplumber.open(target) as pdf:
            idx = max(0, min(page_no - 1, len(pdf.pages) - 1))
            p_plumber = pdf.pages[idx]
            img = p_plumber.to_image(resolution=res).original.copy().convert("RGB")
            words = p_plumber.extract_words() or []

        # Match normalized quote tokens against page words to underline exact text in PDF
        norm_q = normalize_text(quote)
        q_tokens = [tok for tok in re.split(r"\s+", norm_q) if tok]
        matched_words: list[dict[str, Any]] = []
        if q_tokens and words:
            w_norms = [normalize_text(w.get("text", "")) for w in words]
            n_q = len(q_tokens)
            # 1) Exact contiguous token sequence match
            for i in range(len(words) - n_q + 1):
                if w_norms[i : i + n_q] == q_tokens:
                    matched_words = words[i : i + n_q]
                    break
            # 2) Fallback: match by joined substring within a sliding window
            if not matched_words:
                joined_q = " ".join(q_tokens)
                for i in range(len(words)):
                    win_str = ""
                    for j in range(i, min(len(words), i + n_q + 6)):
                        if not w_norms[j]:
                            continue
                        win_str = (win_str + " " + w_norms[j]).strip()
                        if joined_q in win_str:
                            matched_words = words[i : j + 1]
                            break
                    if matched_words:
                        break
            # 3) Fallback: group words by visual line (top within 4pt) and match line text
            if not matched_words:
                line_groups: list[list[dict[str, Any]]] = []
                for w in sorted(words, key=lambda x: (round(x["top"] / 4.0), x["x0"])):
                    if not line_groups or abs(w["top"] - line_groups[-1][0]["top"]) > 4.0:
                        line_groups.append([w])
                    else:
                        line_groups[-1].append(w)
                for grp in line_groups:
                    line_str = normalize_text(" ".join(w.get("text", "") for w in grp))
                    if line_str and (norm_q in line_str or line_str in norm_q):
                        matched_words.extend(grp)
            # 4) Fallback for multi-line wrapped table rows (group within 24pt band & score token overlap)
            if not matched_words:
                q_set = {tok for tok in q_tokens if len(tok) >= 2}
                bands: list[list[dict[str, Any]]] = []
                for w in sorted(words, key=lambda x: (x["top"], x["x0"])):
                    if not bands or abs(w["top"] - bands[-1][0]["top"]) > 24.0:
                        bands.append([w])
                    else:
                        bands[-1].append(w)
                best_hits: list[dict[str, Any]] = []
                best_score = 0
                for band in bands:
                    hits = [w for w in band if normalize_text(w.get("text", "")) in q_set]
                    distinct = {normalize_text(w.get("text", "")) for w in hits}
                    if len(distinct) > best_score:
                        best_score = len(distinct)
                        best_hits = hits
                if best_score >= max(1, min(2, len(q_set))):
                    matched_words = best_hits

        if matched_words:
            base_rgba = img.convert("RGBA")
            overlay = Image.new("RGBA", base_rgba.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            # Group matched words by row so highlight & underline span continuously across spaces
            row_groups: list[list[dict[str, Any]]] = []
            for w in sorted(matched_words, key=lambda x: (round(x["top"] / 4.0), x["x0"])):
                if not row_groups or abs(w["top"] - row_groups[-1][0]["top"]) > 5.0:
                    row_groups.append([w])
                else:
                    row_groups[-1].append(w)
            for grp in row_groups:
                x0 = max(0.0, min(w["x0"] for w in grp) * scale - 2)
                x1 = min(float(img.width), max(w["x1"] for w in grp) * scale + 2)
                top = max(0.0, min(w["top"] for w in grp) * scale - 2)
                bottom = max(w["bottom"] for w in grp) * scale
                y_line = min(img.height - 2, bottom + 2)
                draw.rectangle([(x0, top), (x1, y_line)], fill=(34, 197, 94, 75))
                draw.line([(x0, y_line), (x1, y_line)], fill=(22, 163, 74, 255), width=4)
            img = Image.alpha_composite(base_rgba, overlay).convert("RGB")

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(buf.getvalue(), mimetype="image/png")

    return app


app = create_app() if "pytest" not in sys.modules else None  # type: ignore[assignment]

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port)
