"""Local web app.   python web/server.py   then open http://127.0.0.1:8000"""
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from flask import Flask, abort, jsonify, request, send_from_directory  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from prequal.engine import evaluate  # noqa: E402
from prequal.extract_llm import ExtractionError  # noqa: E402
from prequal.ingest import SUPPORTED, load_packet  # noqa: E402
from prequal.models import ProjectRequirements  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")


def create_app(data_dir: Path | None = None) -> Flask:
    data = Path(data_dir or os.environ.get("PREQUAL_DATA", ROOT / "data"))
    vendors, runs, req_file = data / "vendors", data / "runs", data / "project_requirements.json"
    vendors.mkdir(parents=True, exist_ok=True)
    runs.mkdir(parents=True, exist_ok=True)
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024

    def requirements() -> ProjectRequirements:
        return ProjectRequirements.model_validate_json(req_file.read_text(encoding="utf-8"))

    def vendor_dir(vendor_id: str) -> Path:
        if not ID_PATTERN.match(vendor_id) or not (vendors / vendor_id).is_dir():
            abort(404, "Vendor not found.")
        return vendors / vendor_id

    def fingerprint(folder: Path) -> str:
        digest = hashlib.sha256(requirements().model_dump_json().encode())
        for path in sorted(p for p in folder.iterdir() if p.is_file()):
            digest.update(path.name.encode() + path.read_bytes())
        return digest.hexdigest()

    def read_json(path: Path):
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def run(vendor_id: str, mode: str) -> dict:
        folder = vendor_dir(vendor_id)
        scorecard = evaluate(folder, requirements(), mode)
        record = {"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "fingerprint": fingerprint(folder), "scorecard": scorecard.model_dump(mode="json")}
        (runs / f"{vendor_id}.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
        return record

    def record(vendor_id: str) -> dict:
        folder = vendor_dir(vendor_id)
        saved = read_json(runs / f"{vendor_id}.json") or run(vendor_id, "offline")  # free first pass
        decision = read_json(runs / f"{vendor_id}.decision.json")
        if decision:
            decision["outdated"] = decision["run_at"] != saved["run_at"]
        return {"id": vendor_id, "run_at": saved["run_at"], "scorecard": saved["scorecard"],
                "outdated": saved["fingerprint"] != fingerprint(folder), "decision": decision}

    @app.before_request
    def guard():
        if request.host.split(":")[0] not in LOCAL_HOSTS:  # blocks DNS rebinding
            abort(403, "This app only answers on localhost.")
        # A custom header cannot be sent cross-site without a CORS preflight, which we never grant.
        if request.method not in {"GET", "HEAD"} and request.headers.get("X-Prequal") != "1":
            abort(403, "Missing request header.")

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(err):
        return jsonify(error=err.description), err.code

    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/static/<path:name>")
    def static_file(name):
        return send_from_directory(STATIC, name)

    @app.get("/api/bootstrap")
    def bootstrap():
        records, problems = [], []
        for folder in sorted(p for p in vendors.iterdir() if p.is_dir() and ID_PATTERN.match(p.name)):
            try:
                records.append(record(folder.name))
            except Exception as exc:  # one bad packet must not blank the register
                problems.append(f"{folder.name}: {exc}")
        return jsonify(requirements=requirements().model_dump(mode="json"), vendors=records, problems=problems,
                       llm_available=bool(os.environ.get("ANTHROPIC_API_KEY")))

    @app.post("/api/vendors/<vendor_id>/evaluate")
    def evaluate_one(vendor_id):
        mode = (request.get_json(silent=True) or {}).get("mode", "offline")
        if mode not in {"offline", "llm"}:
            abort(400, "Mode must be offline or llm.")
        if mode == "llm" and not os.environ.get("ANTHROPIC_API_KEY"):
            abort(400, "Set ANTHROPIC_API_KEY and restart the server to use Claude.")
        try:
            run(vendor_id, mode)
        except ExtractionError as exc:
            abort(400, str(exc))
        return jsonify(record(vendor_id))

    @app.put("/api/requirements")
    def save_requirements():
        try:
            new = ProjectRequirements.model_validate(request.get_json(silent=True))
        except ValidationError as exc:
            first = exc.errors()[0]
            abort(400, f"{'.'.join(map(str, first['loc'])) or 'Requirements'}: {first['msg']}")
        if new.completion_date < new.mobilization_date:
            abort(400, "Completion date must be after mobilization date.")
        if not new.required_financial_years:
            abort(400, "List at least one financial year.")
        req_file.write_text(new.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return jsonify(new.model_dump(mode="json"))

    @app.get("/api/vendors/<vendor_id>/pages")
    def pages(vendor_id):
        documents, _ = load_packet(vendor_dir(vendor_id))
        return jsonify({d.filename: {str(p.number): p.text for p in d.pages} for d in documents})

    @app.get("/vendors/<vendor_id>/files/<name>")
    def document(vendor_id, name):
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED:
            abort(404, "File not found.")
        # CSV is served as plain text so a browser never interprets vendor content.
        response = send_from_directory(vendor_dir(vendor_id), name,
                                       mimetype="application/pdf" if suffix == ".pdf" else "text/plain")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.post("/api/vendors")
    def upload():
        label = request.form.get("name", "").strip()
        vendor_id = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:60].strip("-")
        if not vendor_id:
            abort(400, "Enter a vendor name using letters or numbers.")
        if (vendors / vendor_id).exists():
            abort(400, "A vendor with this name already exists.")
        files = [f for f in request.files.getlist("files") if f.filename]
        if not files or len(files) > 40:
            abort(400, "Attach between 1 and 40 PDF or CSV files.")
        cleaned = {}
        for f in files:
            name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(f.filename.replace("\\", "/")).name).lstrip(". ")
            if Path(name).suffix.lower() not in SUPPORTED:
                abort(400, f"{f.filename}: only PDF and CSV files are accepted.")
            if name in cleaned:
                abort(400, f"Two files are named {name}. Rename one and try again.")
            cleaned[name] = f
        (vendors / vendor_id).mkdir()
        for name, f in cleaned.items():
            f.save(vendors / vendor_id / name)
        return jsonify(id=vendor_id), 201

    @app.post("/api/vendors/<vendor_id>/decision")
    def decide(vendor_id):
        current = record(vendor_id)
        body = request.get_json(silent=True) or {}
        decision, reviewer = body.get("decision"), str(body.get("reviewer", "")).strip()[:80]
        note = str(body.get("note", "")).strip()[:2000]
        if decision not in {"approved", "rejected", "documents_requested"}:
            abort(400, "Choose a decision.")
        if not reviewer:
            abort(400, "Enter your name so the decision can be traced.")
        if current["outdated"]:
            abort(400, "Re-evaluate first: documents or requirements changed since this scorecard.")
        if decision == "approved" and current["scorecard"]["overall_status"] != "PASS" and not note:
            abort(400, "Write a reason to approve a vendor that did not pass.")
        entry = {"decision": decision, "reviewer": reviewer, "note": note, "run_at": current["run_at"],
                 "status_at_decision": current["scorecard"]["overall_status"],
                 "decided_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with open(runs / "decision_log.jsonl", "a", encoding="utf-8") as log:
            log.write(json.dumps({"vendor_id": vendor_id, **entry}) + "\n")
        (runs / f"{vendor_id}.decision.json").write_text(json.dumps(entry), encoding="utf-8")
        return jsonify(record(vendor_id))

    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"Vendor Pre-Qualification running at http://127.0.0.1:{port}")
    create_app().run(host="127.0.0.1", port=port)
