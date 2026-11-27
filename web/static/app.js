"use strict";
/* Vendor documents are untrusted: everything inserted into the page goes through esc(). */
const DEMO = window.PREQUAL_DEMO || null; // set only in the self-contained preview build
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const state = { data: null, filter: "ALL", query: "", mode: "offline", issuesOnly: false, pages: {} };

const LABEL = { PASS: ["Pass", "✓"], FLAG: ["Flag", "!"], FAIL: ["Fail", "✕"], MISSING_EVIDENCE: ["Missing", "?"] };
const PILLARS = { LICENSING: "Licensing and registration", SAFETY: "Safety and insurance", FINANCIAL: "Financial health", LEGAL: "Legal and litigation" };
const SHORT = { LICENSING: "Licensing", SAFETY: "Safety", FINANCIAL: "Financial", LEGAL: "Legal" };
const DECISION = { approved: "Approved for RFP", rejected: "Rejected", documents_requested: "Documents requested" };

const badge = (v) => `<span class="badge ${v}"><b aria-hidden="true">${LABEL[v][1]}</b>${LABEL[v][0]}</span>`;
const money = (n) => n >= 1e7 ? `INR ${(n / 1e7).toLocaleString("en-IN", { maximumFractionDigits: 2 })} Cr` : `INR ${n.toLocaleString("en-IN")}`;
const day = (s) => new Date(`${s}T00:00:00Z`).toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });

async function api(method, url, body) {
  const init = { method, headers: { "X-Prequal": "1" } };
  if (body instanceof FormData) init.body = body;
  else if (body) { init.body = JSON.stringify(body); init.headers["Content-Type"] = "application/json"; }
  const res = await fetch(url, init);
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(json.error || `Request failed (${res.status}).`);
  return json;
}
let toastTimer;
function toast(message) {
  const el = $("#toast");
  el.textContent = message; el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 5000);
}
const needsServer = () => toast("This preview is read-only. Run the app on your computer to use this.");

async function load() {
  state.data = DEMO ? DEMO.bootstrap : await api("GET", "/api/bootstrap");
}
async function pagesFor(id) {
  if (DEMO) return DEMO.pages[id] || {};
  state.pages[id] ??= await api("GET", `/api/vendors/${encodeURIComponent(id)}/pages`);
  return state.pages[id];
}
const find = (id) => state.data.vendors.find((v) => v.id === id);
const replace = (rec) => { state.data.vendors = state.data.vendors.map((v) => (v.id === rec.id ? rec : v)); };

/* ---------- shell ---------- */
function renderEngine() {
  const el = $("#engine");
  if (DEMO) { el.innerHTML = "<p>Read-only preview with synthetic vendors, evaluated by the offline rules.</p>"; return; }
  const llm = state.data.llm_available;
  el.innerHTML = `<label for="mode">Document reading</label>
    <select id="mode"><option value="offline">Offline patterns</option>
    <option value="llm" ${llm ? "" : "disabled"}>Claude extraction</option></select>
    <p>${llm ? "Claude mode sends document text to the Anthropic API. Verdicts are still computed in Python."
      : "Set ANTHROPIC_API_KEY and restart to read real vendor paperwork with Claude."}</p>`;
  $("#mode").value = state.mode;
  $("#mode").onchange = (e) => { state.mode = e.target.value; };
}

/* ---------- register ---------- */
function projectStrip() {
  const r = state.data.requirements;
  const items = [["Contract value", money(r.contract_value)], ["Turnover needed", money(r.contract_value * r.turnover_multiple)],
    ["Mobilization", day(r.mobilization_date)], ["Completion", day(r.completion_date)],
    ["Evaluated as of", r.evaluation_date ? day(r.evaluation_date) : "Today"]];
  return `<dl class="panel facts">${items.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>`;
}
function registerRows() {
  const q = state.query.toLowerCase();
  const rank = { PASS: 0, FLAG: 1, FAIL: 2 };
  const list = state.data.vendors
    .filter((v) => state.filter === "ALL" || v.scorecard.overall_status === state.filter)
    .filter((v) => v.scorecard.vendor_name.toLowerCase().includes(q))
    .sort((a, b) => rank[a.scorecard.overall_status] - rank[b.scorecard.overall_status] || b.scorecard.composite_score - a.scorecard.composite_score);
  if (!list.length) return `<tr><td colspan="8" class="empty">No vendors match. Clear the search or add a vendor.</td></tr>`;
  return list.map((v) => {
    const s = v.scorecard;
    const open = s.pillar_breakdown.filter((r) => r.verdict !== "PASS").length;
    const dec = v.decision && !v.decision.outdated ? DECISION[v.decision.decision] : v.decision ? "Decide again" : "Not decided";
    return `<tr class="click" data-id="${esc(v.id)}">
      <td class="vendor"><a href="#v-${esc(v.id)}">${esc(s.vendor_name)}</a>
        <div class="muted small">${open ? `${open} item${open > 1 ? "s" : ""} to resolve` : "All checks passed"}${v.outdated ? ". Needs re-evaluation" : ""}</div></td>
      ${Object.keys(PILLARS).map((p) => { const st = s.pillar_status[p]; return `<td class="cell"><span class="${st}"><b aria-hidden="true">${LABEL[st][1]}</b>${LABEL[st][0]}</span></td>`; }).join("")}
      <td><div class="score"><strong>${s.composite_score}</strong><span class="track"><i class="${s.overall_status}" style="width:${s.composite_score}%"></i></span></div></td>
      <td>${badge(s.overall_status)}</td><td class="muted small">${esc(dec)}</td></tr>`;
  }).join("");
}
function viewRegister() {
  const all = state.data.vendors;
  const count = (k) => (k === "ALL" ? all.length : all.filter((v) => v.scorecard.overall_status === k).length);
  $("#view").innerHTML = `
    <div class="head"><div><h1>Vendor register</h1><p class="muted">${esc(state.data.requirements.project_name)}: ${esc(state.data.requirements.trade_package)}</p></div>
      <div class="actions"><button id="rerun">Re-evaluate all</button><a class="btn primary" href="#add">Add vendor</a></div></div>
    ${state.data.problems.length ? `<div class="note">Some vendor folders could not be evaluated:<ul>${state.data.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>` : ""}
    ${projectStrip()}
    <div class="panel"><div class="toolbar"><div class="seg" role="group" aria-label="Filter by status">
      ${[["ALL", "All"], ["PASS", "Pass"], ["FLAG", "Needs review"], ["FAIL", "Fail"]].map(([k, t]) => `<button data-filter="${k}" aria-pressed="${state.filter === k}">${t} ${count(k)}</button>`).join(" ")}
      </div><input id="search" type="search" placeholder="Search vendor name" aria-label="Search vendor name" value="${esc(state.query)}"></div>
      <div class="scroll"><table class="matrix"><thead><tr><th>Vendor</th>${Object.values(SHORT).map((s) => `<th>${s}</th>`).join("")}<th>Score</th><th>Overall</th><th>Decision</th></tr></thead>
      <tbody id="rows">${registerRows()}</tbody></table></div></div>`;
  const bindRows = () => document.querySelectorAll("tr.click").forEach((tr) => { tr.onclick = () => { location.hash = `v-${tr.dataset.id}`; }; });
  bindRows();
  document.querySelectorAll("[data-filter]").forEach((b) => { b.onclick = () => { state.filter = b.dataset.filter; viewRegister(); }; });
  $("#search").oninput = (e) => { state.query = e.target.value; $("#rows").innerHTML = registerRows(); bindRows(); };
  $("#rerun").onclick = async (e) => {
    if (DEMO) return needsServer();
    e.target.disabled = true;
    const failures = [];
    for (const [i, v] of state.data.vendors.entries()) {
      e.target.textContent = `Evaluating ${i + 1} of ${state.data.vendors.length}…`;
      try { replace(await api("POST", `/api/vendors/${v.id}/evaluate`, { mode: state.mode })); } catch (err) { failures.push(err.message); }
    }
    viewRegister();
    toast(failures.length ? `${failures.length} failed: ${failures[0]}` : "All vendors re-evaluated.");
  };
}

/* ---------- scorecard ---------- */
function timeline(s) {
  const r = state.data.requirements;
  if (!s.timeline.length) return "";
  const t = (d) => Date.parse(`${d}T00:00:00Z`);
  const marks = [["Evaluated", s.evaluation_date], ["Mobilization", r.mobilization_date], ["Completion", r.completion_date]];
  const times = [...marks.map((m) => t(m[1])), ...s.timeline.map((i) => t(i.expires))];
  const span = Math.max(...times) - Math.min(...times) || 1;
  const lo = Math.min(...times) - span * 0.08, hi = Math.max(...times) + span * 0.08;
  const x = (d) => ((t(d) - lo) / (hi - lo) * 100).toFixed(2);
  const verdictOf = { "Contractor licence": "license_validity", "Liability insurance": "insurance_validity", "ISO 45001 certificate": "iso45001" };
  const window_ = `<span class="tl-window" style="left:${x(r.mobilization_date)}%;width:${x(r.completion_date) - x(r.mobilization_date)}%"></span>`;
  return `<section class="panel timeline"><h2>Will cover last through the project?</h2>
    <p class="muted small">The shaded band runs from mobilization to completion. Each bar ends on the expiry date.</p>
    ${s.timeline.map((i) => {
      const row = s.pillar_breakdown.find((p) => p.criterion_id === verdictOf[i.label]);
      const v = row ? row.verdict : "MISSING_EVIDENCE";
      return `<div class="tl-row"><span>${esc(i.label)}</span><span class="tl-lane">${window_}<span class="tl-bar ${v}" style="width:${x(i.expires)}%"></span><span class="tl-end" style="left:${x(i.expires)}%"></span></span><span class="small"><b>${day(i.expires)}</b></span></div>`;
    }).join("")}
    <div class="tl-row tl-axis"><span></span><span class="tl-lane">${marks.map(([n, d], i) => `<span class="tl-tick ${i === 1 ? "low" : ""}" style="left:${x(d)}%">${n}</span>`).join("")}</span><span></span></div></section>`;
}
function pillarPanel(s, key) {
  const rows = s.pillar_breakdown.map((r, i) => [r, i]).filter(([r]) => r.pillar === key);
  const shown = rows.filter(([r]) => !state.issuesOnly || r.verdict !== "PASS");
  return `<section class="panel"><div class="pillar-head"><h2>${PILLARS[key]}</h2>${badge(s.pillar_status[key])}</div>
    ${shown.length ? `<table class="criteria"><tbody>${shown.map(([r, i]) => `<tr class="click" data-row="${i}">
      <td><button class="link" aria-haspopup="dialog">${esc(r.criterion)}</button></td>
      <td>${r.extracted_value ? esc(r.extracted_value.length > 70 ? `${r.extracted_value.slice(0, 68)}…` : r.extracted_value) : '<span class="muted">No accepted value</span>'}</td>
      <td class="muted">${esc(r.rationale)}</td><td>${badge(r.verdict)}</td></tr>`).join("")}</tbody></table>`
      : '<p class="pad muted">Every check in this pillar passed.</p>'}</section>`;
}
function vendorRequest(s) {
  const open = s.pillar_breakdown.filter((r) => r.verdict !== "PASS");
  const lines = open.map((r, i) => `${i + 1}. ${r.criterion}: ${r.rationale} (Requirement: ${r.threshold_required})`);
  const docs = s.missing_documents.map((d) => `- ${d}`);
  return `Subject: Pre-qualification clarifications, ${state.data.requirements.project_name}

Dear ${s.vendor_name} team,

We are reviewing your pre-qualification submission. Please respond to the points below with supporting documents.
${docs.length ? `\nMissing documents:\n${docs.join("\n")}\n` : ""}
Points to clarify:
${lines.join("\n") || "None."}

This request is not a decision on your submission.

Regards,`;
}
function viewVendor(id) {
  const rec = find(id);
  if (!rec) { $("#view").innerHTML = '<p class="empty">Vendor not found. <a href="#register">Back to the register</a></p>'; return; }
  const s = rec.scorecard, st = s.overall_status;
  const n = (v) => s.pillar_breakdown.filter((r) => r.verdict === v).length;
  const headline = st === "PASS" ? "Clear to receive the RFP" : st === "FAIL" ? "Do not issue the RFP: a hard requirement failed" : "Review needed before issuing the RFP";
  const dec = rec.decision;
  $("#view").innerHTML = `
    <div class="head"><div><a href="#register" class="small no-print">Back to register</a><h1>${esc(s.vendor_name)}</h1>
      <p class="muted">Evaluated as of ${day(s.evaluation_date)} against ${esc(state.data.requirements.project_name)}</p></div>
      <div class="actions"><button id="request">Draft vendor request</button>${DEMO ? "" : '<button id="export">Download JSON</button><button id="print">Print or save PDF</button>'}<button id="again" class="primary">Re-evaluate</button></div></div>
    <div class="stack">
    ${rec.outdated ? '<div class="note">Documents or project requirements changed after this scorecard was made. Re-evaluate before deciding.</div>' : ""}
    <section class="panel verdict"><div class="ring" style="--v:${s.composite_score};--c:var(--${st.toLowerCase()})" role="img" aria-label="Score ${s.composite_score} of 100"><span>${s.composite_score}<small>of 100</small></span></div>
      <div>${badge(st)}<h2 style="margin:8px 0 4px">${headline}</h2><p class="muted">${n("PASS")} passed, ${n("FLAG")} flagged, ${n("FAIL")} failed, ${n("MISSING_EVIDENCE")} missing evidence.</p></div>
      <dl class="telemetry"><dt>Model</dt><dd>${esc(s.model_used)}</dd><dt>Time taken</dt><dd>${s.latency_seconds.toFixed(2)} s</dd><dt>Estimated cost</dt><dd>$${s.estimated_cost_usd.toFixed(5)}</dd><dt>Rejected citations</dt><dd>${s.rejected_facts}</dd></dl></section>
    ${s.missing_documents.length ? `<div class="note"><b>Missing documents</b><ul>${s.missing_documents.map((m) => `<li>${esc(m)}</li>`).join("")}</ul></div>` : ""}
    ${s.warnings.length ? `<div class="note"><b>Check these yourself</b><ul>${s.warnings.map((m) => `<li>${esc(m)}</li>`).join("")}</ul></div>` : ""}
    <div id="draft"></div>
    ${timeline(s)}
    <label class="no-print"><input type="checkbox" id="issues" ${state.issuesOnly ? "checked" : ""}> Show only items that did not pass</label>
    ${Object.keys(PILLARS).map((k) => pillarPanel(s, k)).join("")}
    <div class="two">
      <section class="panel pad"><h2>Your decision</h2>
        ${dec ? `<p style="margin-top:8px"><b>${DECISION[dec.decision]}</b> by ${esc(dec.reviewer)}${dec.note ? `: ${esc(dec.note)}` : ""}${dec.outdated ? ' <span class="badge FLAG">Made on an earlier scorecard</span>' : ""}</p>` : '<p class="muted" style="margin-top:8px">The agent recommends. A procurement manager decides.</p>'}
        <form id="decide"><label class="field"><span>Your name</span><input name="reviewer" autocomplete="name"></label>
          <label class="field"><span>Reason or conditions</span><textarea name="note" rows="3"></textarea></label>
          <div class="actions"><button name="d" value="approved">Approve for RFP</button><button name="d" value="documents_requested">Request documents</button><button name="d" value="rejected">Reject</button></div></form></section>
      <section class="panel pad"><h2>Documents read</h2><ul class="plain">${s.documents.map((d) => `<li><span>${DEMO ? esc(d.filename) : `<a href="/vendors/${esc(id)}/files/${encodeURIComponent(d.filename)}" target="_blank" rel="noopener">${esc(d.filename)}</a>`}</span><span class="muted small">${esc(d.type)}, ${d.pages} page${d.pages > 1 ? "s" : ""}</span></li>`).join("")}</ul></section>
    </div></div>`;

  document.querySelectorAll("tr[data-row]").forEach((tr) => { tr.onclick = () => openEvidence(id, s.pillar_breakdown[+tr.dataset.row], tr.querySelector("button")); });
  $("#issues").onchange = (e) => { state.issuesOnly = e.target.checked; viewVendor(id); };
  $("#request").onclick = () => {
    $("#draft").innerHTML = `<section class="panel pad"><h2>Request to vendor</h2><p class="muted small">A draft for you to edit. Nothing is sent.</p><textarea id="draft-text" rows="14">${esc(vendorRequest(s))}</textarea><button id="copy">Copy text</button></section>`;
    $("#copy").onclick = async () => {
      try { await navigator.clipboard.writeText($("#draft-text").value); toast("Copied."); }
      catch { $("#draft-text").select(); toast("Press Ctrl+C or Cmd+C to copy the selected text."); }
    };
    $("#draft").scrollIntoView({ block: "nearest" });
  };
  if (!DEMO) {
    $("#print").onclick = () => window.print();
    $("#export").onclick = () => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(s, null, 2)], { type: "application/json" }));
      a.download = `${id}-scorecard.json`; a.click(); URL.revokeObjectURL(a.href);
    };
  }
  $("#again").onclick = async (e) => {
    if (DEMO) return needsServer();
    e.target.disabled = true; e.target.textContent = "Evaluating…";
    try { replace(await api("POST", `/api/vendors/${id}/evaluate`, { mode: state.mode })); delete state.pages[id]; viewVendor(id); toast("Re-evaluated."); }
    catch (err) { toast(err.message); e.target.disabled = false; e.target.textContent = "Re-evaluate"; }
  };
  $("#decide").onsubmit = async (e) => {
    e.preventDefault();
    if (DEMO) return needsServer();
    const form = new FormData(e.target);
    try {
      replace(await api("POST", `/api/vendors/${id}/decision`, { decision: e.submitter.value, reviewer: form.get("reviewer"), note: form.get("note") }));
      viewVendor(id); toast("Decision recorded.");
    } catch (err) { toast(err.message); }
  };
}

/* ---------- evidence drawer ---------- */
function highlight(text, quote) {
  // Match the quote while tolerating line wraps, mirroring the Python verifier.
  const words = quote.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const m = quote.trim() ? new RegExp(words.join("\\s+")).exec(text) : null;
  if (!m) return esc(text);
  return `${esc(text.slice(0, m.index))}<mark>${esc(m[0])}</mark>${esc(text.slice(m.index + m[0].length))}`;
}
let returnFocus = null;
function closeDrawer() { $("#drawer").hidden = true; document.body.style.overflow = ""; returnFocus?.focus(); }
async function openEvidence(id, row, opener) {
  returnFocus = opener;
  let pages = {};
  try { pages = await pagesFor(id); } catch (err) { toast(err.message); }
  const d = $("#drawer");
  d.innerHTML = `<div class="sheet" role="dialog" aria-modal="true" aria-labelledby="ev-title">
    <header><div><h2 id="ev-title">${esc(row.criterion)}</h2><div style="margin-top:6px">${badge(row.verdict)}</div></div><button id="close">Close</button></header>
    <p>${esc(row.rationale)}</p>
    <dl class="kv"><dt>Requirement</dt><dd>${esc(row.threshold_required)}</dd><dt>Found</dt><dd>${row.extracted_value ? esc(row.extracted_value) : "No accepted value"}</dd>
      ${row.calculation ? `<dt>Calculation</dt><dd class="calc">${esc(row.calculation)}</dd>` : ""}
      <dt>Confidence</dt><dd>${row.citations.some((c) => c.verified) ? `${Math.round(row.confidence * 100)}%` : "Not applicable"}</dd></dl>
    <h2>Evidence</h2>
    ${row.citations.length ? row.citations.map((c) => `<div class="cite"><div class="cite-head"><span><b>${esc(c.source_file)}</b>, page ${c.page_number}</span>
        <span>${c.verified ? '<span class="badge PASS">Quote verified on page</span>' : '<span class="badge FAIL">Quote rejected</span>'}
        ${DEMO ? "" : ` <a href="/vendors/${esc(id)}/files/${encodeURIComponent(c.source_file)}#page=${c.page_number}" target="_blank" rel="noopener">Open file</a>`}</span></div>
        ${c.verified ? "" : `<p class="pad">Claimed quote: ${esc(c.verbatim_quote)}</p>`}
        <div class="page">${highlight(pages[c.source_file]?.[c.page_number] ?? "Page text is not available.", c.verified ? c.verbatim_quote : "")}</div></div>`).join("")
      : '<p class="muted" style="margin-top:8px">Nothing in the packet supports this check. Ask the vendor for the document.</p>'}
  </div>`;
  d.hidden = false;
  document.body.style.overflow = "hidden";
  d.querySelectorAll(".page").forEach((p) => { const m = p.querySelector("mark"); if (m) p.scrollTop = Math.max(0, m.offsetTop - 60); });
  $("#close").onclick = closeDrawer;
  d.onclick = (e) => { if (e.target === d) closeDrawer(); };
  $("#close").focus();
}
document.addEventListener("keydown", (e) => {
  if ($("#drawer").hidden) return;
  if (e.key === "Escape") closeDrawer();
  if (e.key === "Tab") { // keep focus inside the dialog
    const items = [...$("#drawer").querySelectorAll("button, a[href]")];
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
});

/* ---------- requirements ---------- */
const REQ_GROUPS = [
  ["Project", [["project_name", "Project name", "text"], ["trade_package", "Trade package", "text"], ["contract_value", "Contract value (INR)", "number"], ["mobilization_date", "Mobilization date", "date"], ["completion_date", "Completion date", "date"], ["evaluation_date", "Evaluate as of (blank means today)", "date"]]],
  ["Licensing", [["required_scope_groups", "Scope terms (one group per line, alternatives separated by commas)", "groups"], ["accepted_contractor_classes", "Accepted contractor classes", "list"], ["license_expiry_warning_days", "Licence expiry warning (days)", "number"]]],
  ["Safety and insurance", [["emr_pass_max", "EMR passes at or below", "number"], ["emr_fail_above", "EMR fails above", "number"], ["trir_max", "Maximum TRIR", "number"], ["min_general_liability", "Minimum general liability (INR)", "number"], ["safety_audit_max_age_days", "Safety audit maximum age (days)", "number"]]],
  ["Financial", [["turnover_multiple", "Average turnover, times contract value", "number"], ["required_financial_years", "Financial years required", "list"], ["min_current_ratio", "Minimum current ratio", "number"], ["max_revenue_drop_pct", "Maximum one-year revenue fall (%)", "number"], ["max_debt_to_equity", "Maximum debt to equity", "number"], ["min_solvency_pct_of_contract", "Solvency, % of contract value", "number"], ["solvency_max_age_days", "Solvency certificate maximum age (days)", "number"]]],
  ["Legal and review", [["max_arbitration_pct_of_turnover", "Maximum arbitration, % of turnover", "number"], ["min_confidence", "Send to a person below this extraction confidence (0 to 1)", "number"]]],
];
function viewRequirements() {
  const r = state.data.requirements;
  const input = ([k, label, type]) => {
    if (type === "groups") return `<label class="field"><span>${label}</span><textarea name="${k}" rows="3">${esc(r[k].map((g) => g.join(", ")).join("\n"))}</textarea></label>`;
    const value = type === "list" ? r[k].join(", ") : r[k] ?? "";
    return `<label class="field"><span>${label}</span><input name="${k}" type="${type === "list" ? "text" : type}" ${type === "number" ? 'step="any"' : ""} value="${esc(value)}"></label>`;
  };
  $("#view").innerHTML = `<div class="head"><div><h1>Project requirements</h1><p class="muted">The thresholds every vendor is measured against. Saving marks existing scorecards for re-evaluation.</p></div></div>
    <form id="req" class="stack">${REQ_GROUPS.map(([title, fields]) => `<section class="panel pad"><h2>${title}</h2><div class="formgrid">${fields.map(input).join("")}</div></section>`).join("")}
    <button class="primary">Save requirements</button></form>`;
  $("#req").onsubmit = async (e) => {
    e.preventDefault();
    if (DEMO) return needsServer();
    const form = new FormData(e.target), out = { ...r };
    const split = (t) => t.split(",").map((x) => x.trim()).filter(Boolean);
    REQ_GROUPS.flatMap((g) => g[1]).forEach(([k, , type]) => {
      const v = String(form.get(k)).trim();
      out[k] = type === "number" ? (v === "" ? null : Number(v)) : type === "list" ? split(v) : type === "groups" ? v.split("\n").map(split).filter((g) => g.length) : type === "date" ? v || null : v;
    });
    try { await api("PUT", "/api/requirements", out); await load(); toast("Requirements saved. Re-evaluate vendors to apply them."); location.hash = "register"; }
    catch (err) { toast(err.message); }
  };
}

/* ---------- add vendor ---------- */
function viewAdd() {
  $("#view").innerHTML = `<div class="head"><div><h1>Add vendor</h1><p class="muted">Upload the licence, insurance certificate, safety audit, financial statements, solvency certificate and legal affidavit.</p></div></div>
    ${state.data.llm_available ? "" : '<div class="note info">Offline mode only recognises layouts like the sample packets. For real vendor paperwork, set ANTHROPIC_API_KEY so Claude can read it. Anything unrecognised is reported as missing, never guessed.</div>'}
    <form id="add" class="panel pad"><label class="field"><span>Vendor name</span><input name="name" required></label>
      <label class="field"><span>PDF or CSV files</span><input name="files" type="file" accept=".pdf,.csv" multiple required></label>
      <button class="primary">Upload and evaluate</button></form>`;
  $("#add").onsubmit = async (e) => {
    e.preventDefault();
    if (DEMO) return needsServer();
    const button = e.target.querySelector("button");
    button.disabled = true; button.textContent = "Evaluating…";
    try {
      const { id } = await api("POST", "/api/vendors", new FormData(e.target));
      await api("POST", `/api/vendors/${id}/evaluate`, { mode: state.mode });
      await load(); location.hash = `v-${id}`;
    } catch (err) { toast(err.message); await load(); button.disabled = false; button.textContent = "Upload and evaluate"; }
  };
}

/* ---------- rules ---------- */
function viewRules() {
  const r = state.data.requirements;
  const rows = [
    ["Licensing", "Expired, revoked or suspended licence. Entity name, GSTIN or CIN differs between documents.", `Expires within ${r.license_expiry_warning_days} days or before completion. Scope does not name the project trade. Class not accepted.`],
    ["Safety and insurance", `Active stop-work order. Expired insurance. Cover below ${money(r.min_general_liability)}. EMR above ${r.emr_fail_above}.`, `EMR above ${r.emr_pass_max} up to ${r.emr_fail_above}. TRIR above ${r.trir_max}. No current safety audit or ISO 45001. Policy ends before completion.`],
    ["Financial health", `Average turnover below ${r.turnover_multiple} times contract value. Negative net worth.`, `Current ratio below ${r.min_current_ratio}. Revenue fall above ${r.max_revenue_drop_pct}%. Debt to equity above ${r.max_debt_to_equity}. Provisional accounts. Weak or old solvency certificate.`],
    ["Legal and litigation", "Active debarment or criminal fraud judgment.", `Open arbitration above ${r.max_arbitration_pct_of_turnover}% of turnover. Tax default. Unverified self-declaration.`],
  ];
  $("#view").innerHTML = `<div class="head"><div><h1>How it decides</h1><p class="muted">A reader (patterns or Claude) copies text out of the documents. Python checks the quote, reads the numbers and dates, and applies these rules.</p></div></div>
    <div class="stack"><div class="panel scroll"><table><thead><tr><th>Pillar</th><th>${badge("FAIL")} when</th><th>${badge("FLAG")} when</th></tr></thead><tbody>${rows.map((x) => `<tr>${x.map((c, i) => `<td>${i ? esc(c) : `<b>${esc(c)}</b>`}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
    <section class="panel pad"><h2>When evidence is missing</h2><p style="margin-top:8px">A check is marked ${badge("MISSING_EVIDENCE")} if the value is absent, or if its quote is not found word for word on the cited page. The agent never estimates a figure or borrows an older year.</p>
    <p>Score: each pillar is worth 25 points. A pass earns a check's full share, a flag half, a fail or missing item nothing. A failed vendor is capped at 49.</p></section></div>`;
}

/* ---------- router ---------- */
function route() {
  closeDrawer(); returnFocus = null;
  const hash = location.hash.slice(1);
  const id = hash.startsWith("v-") ? hash.slice(2) : null;
  const page = id ? "register" : hash;
  const name = ["add", "requirements", "rules"].includes(page) ? page : "register";
  document.querySelectorAll("[data-nav]").forEach((a) => (a.dataset.nav === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  if (id) viewVendor(id);
  else ({ add: viewAdd, requirements: viewRequirements, rules: viewRules }[page] || viewRegister)();
  window.scrollTo(0, 0);
}
load().then(() => { renderEngine(); window.addEventListener("hashchange", route); route(); })
  .catch((err) => { $("#view").innerHTML = `<p class="empty">Could not load the app. ${esc(err.message)}</p>`; });
