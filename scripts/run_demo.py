"""End-to-end demo script for Kaya Vendor Pre-Qualification Specialist.

Runs evaluate_vendor_pool across Vendors A–D, demonstrates resubmit_documents
on Vendor C, and prints handoff JSON + telemetry.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server
from scripts.generate_sample_pdfs import main as gen_pdfs

SAMPLE_DIR = ROOT / "sample_data"


def main() -> None:
    if not (SAMPLE_DIR / "vendor_a").is_dir():
        gen_pdfs()

    packets = [
        {
            "vendor_id": "v-a",
            "vendor_legal_name": "PowerFlow Electric Inc",
            "packet": sorted(str(p) for p in (SAMPLE_DIR / "vendor_a").glob("*.pdf")),
        },
        {
            "vendor_id": "v-b",
            "vendor_legal_name": "GridSpec Industrial LLC",
            "packet": sorted(str(p) for p in (SAMPLE_DIR / "vendor_b").glob("*.pdf")),
        },
        {
            "vendor_id": "v-c",
            "vendor_legal_name": "VoltMaster Systems Corp",
            "packet": sorted(str(p) for p in (SAMPLE_DIR / "vendor_c").glob("*.pdf")),
        },
        {
            "vendor_id": "v-d",
            "vendor_legal_name": "Phantom Shield Electric LLC",
            "packet": sorted(str(p) for p in (SAMPLE_DIR / "vendor_d").glob("*.pdf")),
        },
    ]

    pool = server.evaluate_vendor_pool(packets)
    print("=== POOL EVALUATION ===")
    print(f"Eligible (ordered by risk): {pool['eligible_vendors']}")
    for r in pool["reports"]:
        print(
            f"  [{r['verdict']:14s}] {r['vendor_legal_name']:30s} "
            f"Risk={r['risk_tier']:7s} Conf={r['confidence']:.2f} "
            f"Integrity={len(r['integrity_findings'])} Latency={r['telemetry']['latency_ms']}ms"
        )

    # Demonstrate resubmit_documents on Vendor C
    rep_c = next(r for r in pool["reports"] if r["vendor_id"] == "v-c")
    extra = sorted(str(p) for p in (SAMPLE_DIR / "vendor_c_resubmit").glob("*.pdf"))
    resub = server.resubmit_documents(rep_c["run_id"], extra)
    print("\n=== RESUBMIT DOCUMENTS (Vendor C) ===")
    print(json.dumps(resub["diff"], indent=2))


if __name__ == "__main__":
    main()
