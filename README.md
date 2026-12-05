# Kaya Vendor Pre-Qualification Specialist

A 6-stage, zero-hallucination **Model Context Protocol (MCP)** specialist for mission-critical data center procurement ($4.5M 480V Switchgear & Distribution).

---

## Core Design Principles

1. **LLM extracts, Python decides:** Stage 2 (`core/llm_router.py`) extracts typed values and verbatim quotes; grounding verification, registry corroboration, arithmetic forensics, policy evaluation, confidence scoring, and final verdicts are 100% deterministic Python.
2. **Evidence-gated verdicts:** Every extracted fact receives an `evidence_status` (`VERIFIED`, `CORRECTED_PAGE`, `UNVERIFIED`, `MISSING`, or `REGISTRY_UNAVAILABLE`). Only `VERIFIED` / `CORRECTED_PAGE` facts can produce `PASS` or `FAIL`; weaker or missing evidence escalates to `HOLD_FOR_HUMAN`.
3. **Policy as data:** Rules and thresholds live in `config/policy_us_datacenter_480v.json`. Mutating a project's policy re-evaluates cached facts via `redecide_from_facts()` with zero LLM calls.
4. **Untrusted input defense:** Stage 1c (`core/injection_scan.py`) detects and strips hidden PDF text (near-white fill, `< 2 pt`, off-page coordinates, render mode `3`) and prompt-injection phrases before extraction.
5. **Dual-Mode Runtime:** Run in **Cloud** mode (Gemini + optional Cloud-only Deep Web Research) or **Air-Gapped Local** mode (Ollama / LM Studio `/v1`, fail-closed `503` if disconnected, Deep Web Research locked OFF `403`).

---

## Quickstart (One-Command Launch)

```bash
pip install -e .
cp .env.example .env   # Add GEMINI_API_KEY for Cloud mode
python run.py          # Starts FastMCP HTTP (:8000) + Web UI (:5000) in Cloud mode
```

### Additional Launch Modes

```bash
python run.py --local                                   # Air-Gapped Local mode (Ollama / LM Studio)
python run.py --mcp-stdio                               # Stdio MCP mode for Amber / Claude Desktop
python run.py --host 127.0.0.1 --ui-port 5000 --mcp-port 8000
```

Standalone entrypoints remain available:
- `python server.py` (stdio) / `python server.py --http` (Streamable HTTP on `:8000`)
- `python webui.py` (Flask workbench on `http://127.0.0.1:5000`)

---

## Amber / MCP Client Configuration

Connect Amber or Claude Desktop via stdio (`python run.py --mcp-stdio`) or Streamable HTTP (`http://127.0.0.1:8000/mcp`):

```json
{
  "mcpServers": {
    "kaya-vendor-prequal": {
      "command": "python",
      "args": ["run.py", "--mcp-stdio"],
      "cwd": "/path/to/vendor_prequal_agent"
    }
  }
}
```

### Exposed FastMCP 3.0 Tools (12 Tools)
- **Full & Pool Workflows:** `prequalify_vendor`, `evaluate_vendor_pool`, `resubmit_documents`
- **Runtime & Web Due Diligence:** `check_local_runtime_status`, `run_vendor_deep_audit`
- **Evidence & Policy:** `get_finding_evidence`, `list_policies`
- **Single-Pillar Audits:** `audit_licensing`, `audit_safety`, `audit_bonding`, `audit_insurance`, `audit_litigation`

---

## Models, Cost & Latency per Run (Verified Live Telemetry)

- **Cloud Extraction Chain:** `gemini-3.1-flash-lite` (primary) → `gemini-3.5-flash-lite` (fallback) → `gemini-flash-lite-latest`
- **Air-Gapped Local Mode:** Any OpenAI-compatible `/v1` server (e.g., Ollama / LM Studio) at **$0.00 / run**

### Live Non-Cached Smoke Test (`bypass_cache=True`)

| Vendor | Verdict | Confidence | Risk Tier | Model | Tokens (In+Out) | USD Cost | Latency |
|---|---|---:|---|---|---:|---:|---:|
| `vendor_a` (PowerFlow Electric Inc) | `FAIL` | `0.85` | `BLOCKED` | `gemini-3.1-flash-lite` | `5,510` (`2,639+2,871`) | `$0.004966` | `37.1s` |
| `vendor_b` (GridSpec Industrial LLC) | `FLAG` | `0.8688` | `MEDIUM` | `gemini-3.1-flash-lite` | `5,506` (`2,633+2,873`) | `$0.004968` | `25.6s` |
| `vendor_c` (VoltMaster Systems Corp) | `HOLD_FOR_HUMAN` | `0.3906` | `HIGH` | `gemini-3.1-flash-lite` | `2,144` (`1,023+1,121`) | `$0.001937` | `9.7s` |
| `vendor_c` + `vendor_c_resubmit` | `FLAG` | `0.8673` | `MEDIUM` | `gemini-3.1-flash-lite` *(cached + diff)* | — | — | `0.08s` |
| `vendor_real_rosendin` (Rosendin Electric, Inc.) | `HOLD_FOR_HUMAN` | `0.1562` | `HIGH` | `gemini-3.5-flash-lite` | `946` (`553+393`) | `$0.001148` | `8.9s` |
| `vendor_d` (Unseen Trap Packet) | `FAIL` | `0.98` | `BLOCKED` | Caught `1.00pt` hidden injection + TRIR `12.0` vs `0.45` + expired registry `LIC-4-VA-EC-9901244` | — | — | — |

### Automated Verification & Evals
- **Unit & API Suite:** `python -m pytest tests/ -v` → **28 passed**
- **Evaluation Harness (`python evals/run_eval.py`):**
  - `dev` (`n=20`): `0` false-PASSes (`0.0%` false-PASS rate), `100%` citation validity (`1.0`), `50%` exact verdict accuracy (`0.5` due to intentional missing-doc `HOLD_FOR_HUMAN` escalations)
  - `heldout` (`n=20`): `0` false-PASSes (`0.0%` false-PASS rate), `100%` citation validity (`1.0`), `50%` exact verdict accuracy (`0.5`)

---

## Confidence Formula & Verdict Precedence

- **Per-Finding Confidence (`core/confidence.py`):**
  ```text
  c = 0.45 * grounding
    + 0.20 * corroboration
    + 0.15 * source_quality
    + 0.10 * cross_doc_agreement
    + 0.10 * llm_conf
  ```
  *(Unverified / non-`VERIFIED` facts are capped at `0.30`.)*
- **Report-Level Confidence:**
  - Verified `FAIL`: minimum confidence across verified `FAIL` findings.
  - `HOLD` / missing documents: mean confidence across all evaluated findings (calibrated partial coverage).
  - `PASS` / `FLAG`: mean confidence across verified findings.
- **Verdict Precedence:** `FAIL` (`BLOCKED`) > `HOLD_FOR_HUMAN` (`HIGH`) > `FLAG` (`MEDIUM`) > `PASS` (`LOW`).

---

## Data Provenance & Ethics

- `sample_data/vendor_a` through `vendor_d`, `sample_data/vendor_c_resubmit`, and `data/seed_registries.json` are **synthetic procurement packets** generated reproducibly via `python scripts/generate_sample_pdfs.py`.
- `sample_data/vendor_real_rosendin` contains **zero fabricated private statistics** (no synthetic EMR, TRIR, or financials) and is used strictly to verify live public web OSINT and URL grounding.
