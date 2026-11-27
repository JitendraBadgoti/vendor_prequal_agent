# Vendor Prequal

Turns a contractor's document packet into a PASS / FLAG / FAIL scorecard in which every
value points to a file, a page and a word-for-word quote. Comes with a web app, an MCP
tool for an orchestrator, and six synthetic vendor packets.

## Run it

Python 3.10 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python generator/make_packets.py     # creates the six test vendors
python web/server.py                 # open http://127.0.0.1:8000
```

No install at all: open `dist/demo.html` in a browser (read-only preview).

## Two ways of reading documents

| | Offline patterns (default) | Claude extraction |
|---|---|---|
| Needs | Nothing | `ANTHROPIC_API_KEY` |
| Good for | The sample packets, demos, tests | Real, varied vendor paperwork |
| Cost | Zero | Reported per scorecard |

```bash
export ANTHROPIC_API_KEY=...                 # Windows PowerShell: $env:ANTHROPIC_API_KEY="..."
export PREQUAL_MODEL=claude-haiku-5-5        # default; or claude-sonnet-5-5
python web/server.py                         # then pick "Claude extraction" in the sidebar
```

Claude mode sends document text to the Anthropic API. **It has been tested only against a
stubbed response, not the live API.** Run one real packet before relying on it.
Model prices are in `prequal/extract_llm.py`; update them if pricing changes.

## MCP tool

```bash
python mcp_server.py        # stdio
```

```json
{"mcpServers": {"vendor-prequal": {
  "command": "/absolute/path/to/.venv/bin/python",
  "args": ["/absolute/path/to/vendor-prequal/mcp_server.py"],
  "env": {"PREQUAL_ALLOWED_ROOT": "/absolute/path/to/vendor-packets"}
}}}
```

`evaluate_vendor_prequal(vendor_folder_path, project_requirements_json)` returns a
`VendorScorecard` (see `prequal/models.py`). It refuses folders outside
`PREQUAL_ALLOWED_ROOT`. `PREQUAL_MODE` is `auto` (Claude if a key is set), `offline` or `llm`.
The server uses the `fastmcp` package if installed, otherwise the official `mcp` SDK.

## How a verdict is made

1. **Read** PDF and CSV files page by page. Document type comes from the heading, not the file name.
2. **Extract** values with their quotes (patterns or Claude). Extractors never calculate.
3. **Verify** that the quote is on the cited page, the value is inside the quote, and the year is too.
   Anything else becomes `MISSING_EVIDENCE`.
4. **Decide** in Python (`prequal/rules.py`): dates, ratios, thresholds, entity and GSTIN/CIN matching.
5. **Sweep** for adverse wording that no extracted value accounts for, and send it to a person.

## The six test vendors (evaluated as of 27 Nov 2026)

| Vendor | Result | Why |
|---|---|---|
| Northgrid Electromech | PASS | Clean |
| Sahyadri Power Systems | FLAG | Insurance ends mid-project; debt to equity 2.15 (financials in CSV) |
| Kestrel MEP Contractors | FLAG | No audited FY2025-26 figures |
| Voltline Engineering | FAIL | Expired licence |
| Harbourline Infra | FAIL | Active debarment |
| Apex MEP Works | FAIL | Insurance in a different company's name; plus EMR and arbitration flags |

## Choices I made where the brief was silent (change if you disagree)

- EMR above 1.2 fails; exactly 1.0 passes; above 1.0 up to 1.2 is flagged.
- Insurance or licence ending before mobilization or before completion is flagged; already expired fails.
- General liability below the minimum fails. TRIR above the limit and tax defaults are flagged.
- A "current" safety audit is one dated within 365 days.
- Arbitration is compared with the latest year's turnover.
- Missing evidence makes the overall result FLAG, never PASS. A failed vendor's score is capped at 49.
- Project figures (INR 80 Cr contract and so on) are sample values in `data/project_requirements.json`.

## Limits

- A verified quote proves the text exists, not that the extractor read it correctly (for example,
  the wrong column of a table). People should open the evidence for anything that matters.
- No OCR: scanned pages are reported for manual review.
- Amounts must be in INR with the unit beside the number. Figures whose unit sits only in a
  table header are reported as unreadable.
- Registration numbers are checked for format and consistency, not against government portals.
- The web app is for one person on localhost: no sign-in, and reviewer names are self-reported.
  Decisions are logged in `data/runs/decision_log.jsonl`.
- Test documents are fictional and marked as synthetic.

## Tests

```bash
python -m pytest -q
```
