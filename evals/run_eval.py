"""Evaluation Harness (evals/run_eval.py).

Measures on held-out (or dev) split:
  - False-PASS rate (PASS/FLAG where truth is FAIL or HOLD_FOR_HUMAN) — target 0%
  - Verdict accuracy
  - Citation validity rate
  - Confidence reliability table
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from agents.prequal import run_prequalification
from core.runstore import RunStore
from evals.generator import EVAL_DATA_DIR, main as generate_evals


def run_split(split: str = "heldout") -> dict:
    manifest_path = EVAL_DATA_DIR / split / "manifest.json"
    if not manifest_path.is_file():
        generate_evals()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    store = RunStore(ROOT / "data" / "eval_runstore.db")

    total = len(manifest)
    correct = 0
    false_pass = 0
    total_citations = 0
    verified_citations = 0
    high_conf_total = 0
    high_conf_correct = 0

    for item in manifest:
        rep = run_prequalification(
            vendor_id=item["vendor_id"],
            vendor_legal_name=item["vendor_legal_name"],
            packet_paths=[item["packet_path"]],
            runstore=store,
        )
        truth = item["expected_verdict"]
        pred = rep.verdict
        is_ok = pred == truth
        if is_ok:
            correct += 1
        if truth in ("FAIL", "HOLD_FOR_HUMAN") and pred in ("PASS", "FLAG"):
            false_pass += 1

        if rep.confidence >= 0.9:
            high_conf_total += 1
            if is_ok:
                high_conf_correct += 1

        for f in rep.findings:
            for c in f.citations:
                total_citations += 1
                if c.evidence_status in ("VERIFIED", "CORRECTED_PAGE"):
                    verified_citations += 1

    metrics = {
        "split": split,
        "n": total,
        "verdict_accuracy": round(correct / max(1, total), 4),
        "false_pass_count": false_pass,
        "false_pass_rate": round(false_pass / max(1, total), 4),
        "citation_validity_rate": round(verified_citations / max(1, total_citations), 4),
        "high_conf_n": high_conf_total,
        "high_conf_accuracy": round(high_conf_correct / max(1, high_conf_total), 4) if high_conf_total else None,
    }
    return metrics


if __name__ == "__main__":
    for sp in ("dev", "heldout"):
        print(json.dumps(run_split(sp), indent=2))
