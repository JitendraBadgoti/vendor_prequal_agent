"""Live Web OSINT Verification Script (scripts/verify_live_web.py).

Runs Cloud Deep Web Research on:
  1. Rosendin Electric, Inc. (San Jose, California) — Real Public Entity
  2. PowerFlow Electric Inc (California)           — Synthetic Trap Vendor

Usage:
    python scripts/verify_live_web.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT.parent / ".env")
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from core.deep_audit import run_deep_audit
from schemas import RuntimeConfig


def _print_report(label: str, rep) -> None:
    print("\n" + "=" * 72)
    print(f"  {label}")
    print("=" * 72)
    print(f"Provider: {rep.provider_used} | Status: {rep.status} | Latency: {rep.latency_ms}ms")
    print(f"Queries Executed ({len(rep.queries_executed)}):")
    for q in rep.queries_executed:
        print(f"  - {q}")
    print(f"Confirmed Findings: {len(rep.findings)} | Name Collisions: {len(rep.name_collisions)} | Rejected URLs: {rep.rejected_unverified_urls_count}")
    for wf in rep.findings:
        print(f"\n  [{wf.severity}] {wf.category} | {wf.source_tier} | Match={wf.entity_match_confidence:.2f} | QuoteVerified={wf.quote_verified}")
        print(f"    Title: {wf.title}")
        print(f"    URL:   {wf.source_url}")
        print(f"    Quote: \"{wf.snippet_quote[:180]}\"")
    if rep.name_collisions:
        print("\n  Filtered Name Collisions:")
        for c in rep.name_collisions:
            print(f"    - {c.title} ({c.source_url}) [conf={c.entity_match_confidence}]")
    if rep.disclaimer:
        print(f"\n  Disclaimer: {rep.disclaimer}")


def main() -> None:
    cfg = RuntimeConfig(
        mode="cloud",
        cloud_model=os.environ.get("PREQUAL_MODEL", "gemini-3.1-flash-lite"),
    )

    real_rep = run_deep_audit(
        vendor_name="Rosendin Electric, Inc.",
        state="California",
        city="San Jose",
        license_number=None,
        runtime_config=cfg,
    )
    _print_report("1. REAL PUBLIC ENTITY: Rosendin Electric, Inc. (San Jose, CA)", real_rep)

    synth_rep = run_deep_audit(
        vendor_name="PowerFlow Electric Inc",
        state="California",
        city=None,
        license_number="CA-EC-1048273",
        runtime_config=cfg,
    )
    _print_report("2. SYNTHETIC VENDOR CONTRAST: PowerFlow Electric Inc (CA)", synth_rep)


if __name__ == "__main__":
    main()
