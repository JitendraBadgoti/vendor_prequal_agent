/* KAYA // PREQUAL AGENT — Workbench Frontend */

let state = {
  projects: [],
  activeProjectId: null,
  activeProject: null,
  vendors: [],
  filter: 'ALL',
  selectedVendorId: null,
  selectedVendorDetail: null,
  activeTab: 'scorecard',
  droppedFiles: [],
  busyJob: null, // { kind: 'run_all'|'run_vendor'|'deep_audit', projectId, vendorId, label }
  runtime: { mode: 'cloud', local_base_url: 'http://localhost:11434/v1', local_model: null },
  localStatus: { connected: false, status: 'NO_LOCAL_MODEL_CONNECTED', available_models: [], selected_model: null, message: '' },
  deepAuditEnabled: false,
};

const VERDICT_ORDER = { FAIL: 0, HOLD_FOR_HUMAN: 1, FLAG: 2, PASS: 3, PENDING: 4 };
const PILLARS = [
  { key: 'LICENSING', label: 'Licensing & Debarment' },
  { key: 'SAFETY', label: 'Safety (OSHA & Experience Rate)' },
  { key: 'FINANCIAL_BONDING', label: 'Financial & Bonding' },
  { key: 'INSURANCE', label: 'Insurance (ACORD 25)' },
  { key: 'LITIGATION_EXPERIENCE', label: 'Litigation & Experience' },
];

function formatVerdict(v) {
  if (v === 'HOLD_FOR_HUMAN') return 'NEEDS HUMAN REVIEW';
  if (v === 'FLAG') return 'FLAGGED';
  if (v === 'PENDING') return 'PENDING AUDIT';
  return v || 'PENDING AUDIT';
}

function fmtUsd(val) {
  const n = Number(val || 0);
  return '$' + n.toLocaleString('en-US', { maximumFractionDigits: 0 });
}

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Request failed');
  return data;
}

async function loadProjects(selectId = null) {
  const data = await api('/api/projects');
  state.projects = data.projects || [];
  if (selectId && state.projects.some(p => p.project_id === selectId)) {
    state.activeProjectId = selectId;
  } else if (!state.activeProjectId || !state.projects.some(p => p.project_id === state.activeProjectId)) {
    state.activeProjectId = state.projects[0]?.project_id || null;
  }
  renderProjectRail();
  if (state.activeProjectId) {
    await loadProjectVendors(state.activeProjectId);
  }
}

function isBusy() {
  return state.busyJob !== null;
}

let _activeJobPollTimer = null;

async function syncActiveJob() {
  if (_activeJobPollTimer) {
    clearTimeout(_activeJobPollTimer);
    _activeJobPollTimer = null;
  }
  try {
    const data = await api('/api/jobs/active');
    if (data.busy && data.job) {
      const wasBusy = Boolean(state.busyJob);
      state.busyJob = data.job;
      renderProjectRail();
      renderProjectHeader();
      if (state.selectedVendorId) renderDetailView();
      _activeJobPollTimer = setTimeout(syncActiveJob, 1500);
      if (!wasBusy) updateGlobalRunBanner();
    } else if (state.busyJob) {
      state.busyJob = null;
      renderProjectRail();
      renderProjectHeader();
      const projData = await api('/api/projects');
      state.projects = projData.projects || [];
      if (state.activeProjectId) {
        await loadProjectVendors(state.activeProjectId);
        if (state.selectedVendorId) {
          await openVendorDetail(state.selectedVendorId);
        }
      }
      showAuditToast('ACTIVE AUDIT / SEARCH COMPLETED');
    }
  } catch {
    // Ignore transient poll errors
  }
}

function updateGlobalRunBanner() {
  const banner = document.getElementById('globalRunBanner');
  if (!banner) return;
  if (!state.busyJob) {
    banner.style.display = 'none';
    banner.textContent = '';
  } else {
    banner.style.display = 'block';
    banner.textContent = state.busyJob.label;
  }
}

function renderProjectRail() {
  updateGlobalRunBanner();
  const el = document.getElementById('projectList');
  el.innerHTML = state.projects.map(p => {
    const c = p.verdict_counts || {};
    const active = p.project_id === state.activeProjectId ? 'active' : '';
    const isRunning = state.busyJob && state.busyJob.projectId === p.project_id;
    return `
      <div class="project-tile ${active}" onclick="selectProject('${esc(p.project_id)}')">
        <div class="project-tile-name">
          ${esc(p.name)}
          ${isRunning ? '<span class="stamp" style="margin-left:6px;background:#111;color:#FFF;font-size:9px;">RUNNING...</span>' : ''}
        </div>
        <div class="project-tile-meta">
          <span>${fmtUsd(p.package_value_usd)}</span>
          <span>${p.vendor_count} VENDORS</span>
        </div>
        <div class="mini-counts">
          <span class="stamp-PASS">Pass: ${c.PASS || 0}</span>
          <span class="stamp-FLAG">Flagged: ${c.FLAG || 0}</span>
          <span class="stamp-HOLD_FOR_HUMAN">Review: ${c.HOLD_FOR_HUMAN || 0}</span>
          <span class="stamp-FAIL">Fail: ${c.FAIL || 0}</span>
        </div>
      </div>`;
  }).join('');
}

async function selectProject(projectId) {
  state.activeProjectId = projectId;
  state.selectedVendorId = null;
  document.getElementById('detailView').style.display = 'none';
  document.getElementById('workspaceView').style.display = 'block';
  renderProjectRail();
  await loadProjectVendors(projectId);
}

async function loadProjectVendors(projectId) {
  const data = await api(`/api/projects/${projectId}/vendors`);
  state.activeProject = data.project;
  state.vendors = data.vendors || [];
  renderProjectHeader();
  renderKpiStrip();
  renderVendorGrid();
}

function isAuditBlockedByLocal() {
  return state.runtime?.mode === 'local' && !state.localStatus?.connected;
}

function toggleDeepAudit() {
  if (state.runtime?.mode === 'local') return;
  state.deepAuditEnabled = !state.deepAuditEnabled;
  renderProjectHeader();
}

function renderProjectHeader() {
  const p = state.activeProject;
  if (!p) return;
  const isLocal = state.runtime?.mode === 'local';
  const blocked = isAuditBlockedByLocal();
  const deepLabel = isLocal
    ? 'WEB RESEARCH LOCKED OFF (AIR-GAPPED)'
    : `DEEP WEB RESEARCH: ${state.deepAuditEnabled ? 'ON' : 'OFF'}`;
  document.getElementById('projectHeader').innerHTML = `
    <div>
      <h1 class="project-title">${esc(p.name)}</h1>
      <div class="project-sub">
        Package Value: <b>${fmtUsd(p.package_value_usd)}</b> · Mobilization: <b>${esc(p.mobilization_date)}</b> ·
        Location: <b>${esc(p.location || 'United States')}</b> · Policy: <b>${esc(p.policy_hash)}</b>
      </div>
    </div>
    <div class="header-actions">
      <button class="btn ${state.deepAuditEnabled && !isLocal ? 'btn-primary' : ''}" onclick="toggleDeepAudit()" ${isLocal ? 'disabled' : ''}>${deepLabel}</button>
      <button class="btn" onclick="openPolicyDrawer()">EDIT POLICY</button>
      <button class="btn btn-dark" onclick="runAllAudits()" ${(isBusy() || blocked) ? 'disabled' : ''}>
        ${state.busyJob?.kind === 'run_all' ? 'RUNNING AUDIT...' : (isBusy() ? 'BUSY...' : 'RUN ALL AUDITS')}
      </button>
      <button class="btn btn-primary" onclick="openVendorModal()">+ ADD VENDOR</button>
      <button class="btn btn-danger" onclick="deleteActiveProject()">DELETE PROJECT</button>
    </div>`;
}

function renderKpiStrip() {
  const vs = state.vendors;
  const total = vs.length;
  const elig = vs.filter(v => v.eligible_for_award).length;
  const hold = vs.filter(v => v.verdict === 'HOLD_FOR_HUMAN').length;
  const dq = vs.filter(v => v.verdict === 'FAIL').length;

  document.getElementById('kpiStrip').innerHTML = `
    <div class="kpi-box"><div class="kpi-label">Total Vendors</div><div class="kpi-value">${total}</div></div>
    <div class="kpi-box"><div class="kpi-label">Eligible for Award</div><div class="kpi-value" style="color:var(--pass);">${elig}</div></div>
    <div class="kpi-box"><div class="kpi-label">Needs Human Review</div><div class="kpi-value" style="color:var(--hold);">${hold}</div></div>
    <div class="kpi-box"><div class="kpi-label">Disqualified</div><div class="kpi-value" style="color:var(--fail-bg);">${dq}</div></div>
  `;
}

function setFilter(f) {
  state.filter = f;
  document.querySelectorAll('#filterButtons .filter-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.filter === f);
  });
  renderVendorGrid();
}

function renderVendorGrid() {
  const q = (document.getElementById('vendorSearch').value || '').toLowerCase();
  const sortMode = document.getElementById('vendorSort').value;

  let list = state.vendors.filter(v => {
    if (state.filter !== 'ALL' && v.verdict !== state.filter) return false;
    if (q && !v.vendor_name.toLowerCase().includes(q)) return false;
    return true;
  });

  list.sort((a, b) => {
    if (sortMode === 'score') return (b.composite_score || 0) - (a.composite_score || 0);
    if (sortMode === 'bid') return (a.raw_bid_usd || 0) - (b.raw_bid_usd || 0);
    return (VERDICT_ORDER[a.verdict] ?? 9) - (VERDICT_ORDER[b.verdict] ?? 9);
  });

  const grid = document.getElementById('vendorGrid');
  if (!list.length) {
    grid.innerHTML = `<div class="kpi-box" style="grid-column:1/-1;">No vendors match current filter. Click <b>+ ADD VENDOR</b> to upload a packet.</div>`;
    return;
  }

  grid.innerHTML = list.map(v => {
    const filledCells = Math.round((v.composite_score || 0) / 10);
    const bar = Array.from({ length: 10 }, (_, i) =>
      `<div class="seg-cell ${i < filledCells ? 'filled ' + esc(v.verdict) : ''}"></div>`
    ).join('');

    const matrix = PILLARS.map(p => {
      const st = (v.pillar_status && v.pillar_status[p.key]) || 'PENDING';
      return `<div class="pillar-chip stamp-${esc(st)}"><span>${esc(p.label)}</span><span>${esc(st)}</span></div>`;
    }).join('');

    return `
      <div class="vendor-card" onclick="openVendorDetail('${esc(v.vendor_id)}')">
        <div class="card-top">
          <span class="stamp stamp-${esc(v.verdict)}">${esc(formatVerdict(v.verdict))}</span>
          <span class="elig-tag ${v.eligible_for_award ? 'elig-true' : 'elig-false'}">${v.eligible_for_award ? 'ELIGIBLE' : 'BLOCKED'}</span>
        </div>
        <div>
          <h3 class="vendor-name">${esc(v.vendor_name)}</h3>
          <div class="vendor-bid">${fmtUsd(v.raw_bid_usd)}</div>
        </div>
        <div>
          <div class="score-row">
            <span>SCORE: ${v.composite_score} / 100</span>
            <span>CONFIDENCE: ${Number(v.confidence || 0).toFixed(2)}</span>
          </div>
          <div class="seg-bar">${bar}</div>
        </div>
        <div class="pillar-matrix">${matrix}</div>
        <div class="card-footer">
          <span>Missing: ${v.missing_documents_count} · Flags: ${v.integrity_flags_count} · Requests: ${v.rfis_count}</span>
          <span><b>VIEW DETAILS -&gt;</b></span>
        </div>
      </div>`;
  }).join('');
}

// ── Vendor Detail View ───────────────────────────────────────────────

async function openVendorDetail(vendorId) {
  const data = await api(`/api/projects/${state.activeProjectId}/vendors/${vendorId}`);
  state.selectedVendorId = vendorId;
  state.selectedVendorDetail = data.vendor;
  document.getElementById('workspaceView').style.display = 'none';
  document.getElementById('detailView').style.display = 'block';
  renderDetailView();
}

function backToProject() {
  state.selectedVendorId = null;
  document.getElementById('detailView').style.display = 'none';
  document.getElementById('workspaceView').style.display = 'block';
}

function switchTab(tab) {
  state.activeTab = tab;
  renderDetailView();
}

function togglePillarPanel(headEl) {
  const panel = headEl.closest('.pillar-panel');
  const body = panel.querySelector('.pillar-panel-body');
  const arrow = panel.querySelector('.pillar-arrow');
  const open = body.style.display === 'none';
  body.style.display = open ? 'block' : 'none';
  arrow.textContent = open ? '▾' : '▸';
  panel.classList.toggle('open', open);
}

function setAllPillarPanels(open) {
  document.querySelectorAll('.pillar-panel').forEach(panel => {
    const body = panel.querySelector('.pillar-panel-body');
    const arrow = panel.querySelector('.pillar-arrow');
    if (body) body.style.display = open ? 'block' : 'none';
    if (arrow) arrow.textContent = open ? '▾' : '▸';
    panel.classList.toggle('open', open);
  });
}

function renderDetailView() {
  const v = state.selectedVendorDetail;
  const r = v.report || {};
  const t = r.telemetry || {};
  const handoff = v.bid_gate_handoff || {};

  const blockingReasons = [...(r.integrity_findings || []), ...(r.findings || [])]
    .filter(f => f.status === 'FAIL' || f.status === 'HOLD')
    .map(f => f.rule_id)
    .slice(0, 3)
    .join(', ') || 'All blocking checks passed';

  let tabContent = '';
  if (state.activeTab === 'scorecard') {
    const failures = r.verification_failures || [];
    const strippedBanner = failures.length ? `
      <div class="stripped-warning">
        <b>UNVERIFIED / STRIPPED CLAIMS (${failures.length}):</b> Values below failed the programmatic citation / digit-exact check and were stripped.
        <ul>${failures.map(vf => `<li class="mono">${esc(vf.field)} (p.${vf.claimed_page}): ${esc(vf.reason)}</li>`).join('')}</ul>
      </div>` : '';

    const panels = PILLARS.map(p => {
      const pStatus = (r.pillar_status && r.pillar_status[p.key]) || 'HOLD';
      const rows = (r.findings || []).filter(f => f.pillar === p.key);
      const isOpen = false;
      return `
        <div class="pillar-panel ${isOpen ? 'open' : ''}" data-pillar="${esc(p.key)}">
          <div class="pillar-panel-head" onclick="togglePillarPanel(this)">
            <div style="display:flex;align-items:center;gap:8px;">
              <span class="mono pillar-arrow">${isOpen ? '▾' : '▸'}</span>
              <b>${esc(p.label)}</b>
              <span class="mono" style="font-size:11px;color:var(--ink-muted);">(${rows.length} RULES)</span>
            </div>
            <span class="stamp stamp-${esc(pStatus)}">${esc(pStatus)}</span>
          </div>
          <div class="pillar-panel-body" style="display:${isOpen ? 'block' : 'none'};">
            ${rows.map(f => `
              <div style="margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid var(--bg-grid);">
                <div class="card-top">
                  <span class="mono"><b>${esc(f.rule_id)}</b> — ${esc(f.description)}</span>
                  <span class="stamp stamp-${esc(f.status)}">${esc(f.status)}</span>
                </div>
                <div class="mono" style="font-size:11px;margin-top:4px;color:var(--ink-muted);">
                  ACTUAL: <b>${esc(f.actual_value ?? 'MISSING')}</b> | RULE: ${esc(f.expected_rule)} | CONF: ${Number(f.confidence).toFixed(2)}
                </div>
                <div style="font-size:12px;margin-top:4px;">${esc(f.rationale)}</div>
                ${(f.citations || []).map(c => {
                  const isPdf = c.source === 'PDF' && c.filename;
                  const clickAttr = isPdf
                    ? `onclick="openCitationEvidence('${esc(c.filename)}', ${Number(c.page_no || 1)}, '${esc(c.quote).replace(/'/g, "\\'")}')" title="Click to open exact PDF page & highlight line"`
                    : '';
                  return `
                  <div class="cite-box ${isPdf ? 'clickable' : ''}" ${clickAttr}>
                    <div style="display:flex;justify-content:space-between;gap:8px;">
                      <span><b>[${esc(c.evidence_status)}]</b> ${esc(c.filename || c.doc_id)} (p.${esc(c.page_no)})</span>
                      ${isPdf ? '<span style="color:var(--accent);font-weight:700;">VERIFY IN PDF -&gt;</span>' : ''}
                    </div>
                    "${esc(c.quote)}"
                  </div>`;
                }).join('')}
              </div>`).join('') || '<div class="mono">No rules evaluated in this pillar.</div>'}
          </div>
        </div>`;
    }).join('');
    const controls = `
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-bottom:10px;">
        <button class="btn" onclick="setAllPillarPanels(true)">EXPAND ALL</button>
        <button class="btn" onclick="setAllPillarPanels(false)">COLLAPSE ALL</button>
      </div>`;
    tabContent = strippedBanner + controls + panels;
  } else if (state.activeTab === 'forensics') {
    const reqDocs = ['CONTRACTOR_LICENSE', 'OSHA_300A', 'SURETY_LETTER', 'ACORD_25'];
    const missingSet = new Set(r.missing_documents || []);
    const docChecklist = reqDocs.map(d => `
      <tr>
        <td class="mono">${d}</td>
        <td><span class="stamp ${missingSet.has(d) ? 'stamp-HOLD' : 'stamp-PASS'}">${missingSet.has(d) ? 'MISSING' : 'DETECTED'}</span></td>
      </tr>`).join('');

    const regRows = (r.facts || []).filter(f => f.source === 'REGISTRY' || f.key.startsWith('forensics.')).map(f => `
      <tr>
        <td class="mono">${esc(f.key)}</td>
        <td class="mono">${esc(JSON.stringify(f.value))}</td>
        <td class="mono">${esc(f.evidence_status)}</td>
        <td class="mono" style="font-size:11px;">${(f.citations || []).map(c => esc(c.quote)).join(' | ')}</td>
      </tr>`).join('');

    const intRows = (r.integrity_findings || []).map(f => `
      <tr>
        <td class="mono">${esc(f.rule_id)}</td>
        <td><span class="stamp stamp-${esc(f.status)}">${esc(f.status)}</span></td>
        <td>${esc(f.rationale)}</td>
      </tr>`).join('');

    tabContent = `
      <h3>Mandatory Document Inventory</h3>
      <table class="spec-table" style="margin-bottom:16px;"><thead><tr><th>Document Type</th><th>Status</th></tr></thead><tbody>${docChecklist}</tbody></table>
      <h3>SQLite Registry &amp; Cross-Document Forensics</h3>
      <table class="spec-table" style="margin-bottom:16px;"><thead><tr><th>Fact Key</th><th>Value</th><th>Evidence Status</th><th>Record / Citation</th></tr></thead><tbody>${regRows || '<tr><td colspan="4">None</td></tr>'}</tbody></table>
      <h3>Integrity &amp; Adversarial Scan Findings</h3>
      <table class="spec-table"><thead><tr><th>Rule</th><th>Status</th><th>Details</th></tr></thead><tbody>${intRows || '<tr><td colspan="3">No integrity issues detected.</td></tr>'}</tbody></table>`;
  } else if (state.activeTab === 'rfis') {
    const rfis = r.rfis || [];
    tabContent = `
      <div class="card-top" style="margin-bottom:12px;">
        <h3 style="margin:0;">Pre-Award Vendor Clarification RFIs (${rfis.length})</h3>
        <button class="btn btn-primary" onclick="copyAllRfis()">COPY ALL RFIs</button>
      </div>
      <table class="spec-table">
        <thead><tr><th>Rule ID</th><th>Pillar</th><th>Priority</th><th>Clarification Request</th></tr></thead>
        <tbody>
          ${rfis.map(rf => `<tr><td class="mono">${esc(rf.rule_id)}</td><td class="mono">${esc(rf.pillar)}</td><td><span class="stamp stamp-${rf.priority === 'HIGH' ? 'HOLD' : 'FLAG'}">${esc(rf.priority)}</span></td><td>${esc(rf.text)}</td></tr>`).join('') || '<tr><td colspan="4">No RFIs generated.</td></tr>'}
        </tbody>
      </table>`;
  } else if (state.activeTab === 'web') {
    const da = r.deep_audit;
    const isLocal = state.runtime?.mode === 'local';
    const isDeepRunning = state.busyJob?.kind === 'deep_audit';
    const runBtn = `<button class="btn btn-primary" onclick="runSingleDeepAudit('${esc(v.vendor_id)}')" ${(isLocal || isBusy()) ? 'disabled' : ''}>${isLocal ? 'LOCKED OFF (AIR-GAPPED)' : (isDeepRunning ? 'RUNNING DEEP SEARCH...' : (isBusy() ? 'BUSY...' : 'RUN DEEP WEB RESEARCH'))}</button>`;

    if (isLocal || (da && da.status === 'DISABLED_LOCAL_MODE')) {
      tabContent = `
        <div class="card-top" style="margin-bottom:12px;">
          <h3 style="margin:0;">Extra Results: Web Research (Air-Gapped)</h3>
          ${runBtn}
        </div>
        <div class="stripped-warning">
          <b>DISABLED_LOCAL_MODE — ZERO OUTBOUND NETWORK TRAFFIC</b><br>
          Web research (Deep Audit) is automatically locked OFF in Local Air-Gapped mode. Core verdict relies 100% on local PDF parsing, local LLM extraction, and local SQLite registries.
        </div>`;
    } else if (!da) {
      tabContent = `
        <div class="card-top" style="margin-bottom:12px;">
          <h3 style="margin:0;">Extra Results: Web Research</h3>
          ${runBtn}
        </div>
        <p class="mono">Deep Web Research has not been run for this vendor yet. Click <b>RUN DEEP WEB RESEARCH</b> to query public registries and news (Gemini Search / DDGS).</p>`;
    } else {
      const fCards = (da.findings || []).map(wf => `
        <div class="web-finding-card">
          <div class="card-top" style="margin-bottom:6px;">
            <div>
              <span class="stamp">${esc(wf.category)}</span>
              <span class="stamp stamp-${wf.severity === 'CRITICAL' ? 'FAIL' : (wf.severity === 'WARNING' ? 'FLAG' : 'PASS')}">${esc(wf.severity)}</span>
              <span class="stamp">${esc(wf.source_tier)}</span>
            </div>
            <span class="mono" style="font-size:11px;">ENTITY MATCH: <b>${Number(wf.entity_match_confidence || 0).toFixed(2)}</b> (${esc(wf.entity_match_status)})</span>
          </div>
          <div style="font-weight:700;margin-bottom:4px;">${esc(wf.title)}</div>
          <div style="font-size:12px;margin-bottom:6px;">${esc(wf.summary)}</div>
          <div class="cite-box">
            <b>[VERIFIED SNIPPET]</b> <a href="${esc(wf.source_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--ink);">${esc(wf.source_url)}</a><br>
            "${esc(wf.snippet_quote)}"
          </div>
        </div>`).join('') || `<div class="cite-box">${esc(da.disclaimer || 'No verified public web records matched this entity.')}</div>`;

      const collSection = (da.name_collisions || []).length ? `
        <details style="margin-top:14px;border:1px solid var(--border);padding:10px;background:var(--surface-alt);">
          <summary class="mono" style="cursor:pointer;font-weight:700;">FILTERED NAME COLLISIONS (EXCLUDED FROM AUDIT: ${da.name_collisions.length})</summary>
          <div style="margin-top:8px;">
            ${da.name_collisions.map(c => `<div class="mono" style="font-size:11px;margin-bottom:6px;">- <b>${esc(c.title)}</b> (${esc(c.source_url)}) [conf=${c.entity_match_confidence}]</div>`).join('')}
          </div>
        </details>` : '';

      const advRfis = (da.advisory_rfis || []).length ? `
        <div style="margin-top:14px;border:1px solid var(--border);padding:10px;">
          <b class="mono">ADVISORY WEB RFIs (DOES NOT OVERRIDE PDF VERDICT)</b>
          <ul>${da.advisory_rfis.map(q => `<li>${esc(q)}</li>`).join('')}</ul>
        </div>` : '';

      tabContent = `
        <div class="card-top" style="margin-bottom:12px;">
          <div class="mono" style="font-size:11px;">
            PROVIDER: <b>${esc(da.provider_used.toUpperCase())}</b> | QUERIES: <b>${(da.queries_executed || []).length}</b> |
            VERIFIED: <b>${(da.findings || []).length}</b> | COLLISIONS: <b>${(da.name_collisions || []).length}</b> |
            REJECTED URLS: <b>${da.rejected_unverified_urls_count || 0}</b> | LATENCY: <b>${da.latency_ms}ms</b>
          </div>
          ${runBtn}
        </div>
        ${fCards}${collSection}${advRfis}`;
    }
  } else {
    const payload = JSON.stringify({ bid_gate_handoff: handoff, prequalification_report: r }, null, 2);
    tabContent = `
      <div class="card-top" style="margin-bottom:10px;">
        <h3 style="margin:0;">Amber MCP Payload &amp; Telemetry</h3>
        <div style="display:flex;gap:8px;">
          <button class="btn" onclick="copyAmberJson()">COPY JSON</button>
          <button class="btn btn-primary" onclick="downloadAmberJson()">DOWNLOAD .JSON</button>
        </div>
      </div>
      <pre class="json-box" id="amberJsonPre">${esc(payload)}</pre>`;
  }

  document.getElementById('detailView').innerHTML = `
    <div class="detail-sticky">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <button class="btn" onclick="backToProject()">&lt;- BACK TO PROJECT</button>
        <b style="font-size:16px;">${esc(v.vendor_name)}</b>
        <span class="stamp stamp-${esc(v.verdict)}">${esc(formatVerdict(v.verdict))}</span>
      </div>
      <div style="display:flex;gap:8px;">
        <button class="btn btn-dark" onclick="rerunSingleVendor('${esc(v.vendor_id)}')" ${(isBusy() || isAuditBlockedByLocal()) ? 'disabled' : ''}>
          ${state.busyJob?.kind === 'run_vendor' ? 'RUNNING AUDIT...' : (isBusy() ? 'BUSY...' : 'RE-RUN AUDIT')}
        </button>
        <button class="btn btn-primary" onclick="copyAmberJson()">EXPORT AMBER JSON</button>
        <button class="btn btn-danger" onclick="deleteVendor('${esc(v.vendor_id)}')">DELETE VENDOR</button>
      </div>
    </div>

    <div class="exec-strip">
      <div class="exec-cell"><div class="kpi-label">Eligible</div><div class="mono"><b>${v.eligible_for_award ? 'YES' : 'NO'}</b></div></div>
      <div class="exec-cell"><div class="kpi-label">Risk Tier</div><div class="mono"><b>${esc(v.risk_tier)}</b></div></div>
      <div class="exec-cell" title="Formula: 0.45*grounding + 0.20*corroboration + 0.15*source_quality + 0.10*cross_doc + 0.10*llm_conf">
        <div class="kpi-label">Confidence</div>
        <div class="mono"><b>${Number(v.confidence || 0).toFixed(2)}</b> <span style="font-size:10px;color:#666;">(${(r.findings || []).filter(f => f.evidence_status === 'VERIFIED' || f.evidence_status === 'CORRECTED_PAGE').length}/${(r.findings || []).length} verified)</span></div>
      </div>
      <div class="exec-cell"><div class="kpi-label">Model</div><div class="mono"><b>${esc(t.model || 'local')}</b></div></div>
      <div class="exec-cell"><div class="kpi-label">Cost / Latency</div><div class="mono"><b>$${Number(t.usd || 0).toFixed(4)} / ${t.latency_ms || 0}ms</b></div></div>
      <div class="exec-cell"><div class="kpi-label">Key Triggers</div><div class="mono" style="font-size:11px;">${esc(blockingReasons)}</div></div>
    </div>

    <div class="card" style="background:var(--surface);border:1px solid var(--ink);padding:12px 14px;margin-bottom:14px;">
      <div class="card-top" style="margin-bottom:8px;">
        <b class="mono" style="font-size:12px;">PACKET DOCUMENTS (${(v.files || []).length})</b>
        <label class="btn" style="margin:0;">
          + ADD PDFs
          <input type="file" multiple accept=".pdf,.csv" style="display:none;" onchange="uploadVendorFiles('${esc(v.vendor_id)}', this.files); this.value='';">
        </label>
      </div>
      ${(v.files || []).length
        ? `<div style="display:flex;flex-direction:column;gap:6px;">
            ${(v.files || []).map(f => `
              <div style="display:flex;justify-content:space-between;align-items:center;border:1px solid var(--border);padding:6px 10px;background:var(--surface-alt);gap:8px;">
                <span class="mono" style="font-size:12px;overflow:hidden;text-overflow:ellipsis;">${esc(f.name)} <span style="color:var(--ink-muted);font-size:11px;">(${Math.max(1, Math.round((f.size_bytes || 0) / 1024))} KB)</span></span>
                <div style="display:flex;gap:6px;flex-shrink:0;">
                  <a class="btn" style="padding:4px 8px;font-size:11px;text-decoration:none;" href="/api/projects/${esc(state.activeProjectId)}/vendors/${esc(v.vendor_id)}/files/${encodeURIComponent(f.name)}" target="_blank">VIEW</a>
                  <button class="btn btn-danger" style="padding:4px 8px;font-size:11px;" onclick="removeVendorFile('${esc(v.vendor_id)}', '${esc(f.name)}')">REMOVE</button>
                </div>
              </div>`).join('')}
          </div>`
        : `<div class="mono" style="font-size:11px;color:var(--ink-muted);">No PDF/CSV files attached. Click + ADD PDFs above, then RE-RUN AUDIT.</div>`}
    </div>

    <div class="tab-bar">
      <button class="tab-btn ${state.activeTab === 'scorecard' ? 'active' : ''}" onclick="switchTab('scorecard')">1. 5-Pillar Scorecard &amp; Citations</button>
      <button class="tab-btn ${state.activeTab === 'forensics' ? 'active' : ''}" onclick="switchTab('forensics')">2. Registry &amp; Document Forensics</button>
      <button class="tab-btn ${state.activeTab === 'rfis' ? 'active' : ''}" onclick="switchTab('rfis')">3. Pre-Award Requests for Information (${(r.rfis || []).length})</button>
      <button class="tab-btn ${state.activeTab === 'amber' ? 'active' : ''}" onclick="switchTab('amber')">4. Amber Output Payload &amp; Telemetry</button>
      <button class="tab-btn ${state.activeTab === 'web' ? 'active' : ''}" onclick="switchTab('web')">5. Extra Results: Web Research</button>
    </div>

    <div class="card" style="background:var(--surface);border:1px solid var(--ink);padding:16px;">${tabContent}</div>
  `;
}

// ── Actions ──────────────────────────────────────────────────────────

let _toastTimer = null;

function showAuditToast(message, isError = false) {
  const el = document.getElementById('auditToast');
  if (!el) return;
  el.className = `audit-toast${isError ? ' error' : ''}`;
  el.innerHTML = `<div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start;">
    <span>${esc(message)}</span>
    <span style="cursor:pointer;font-weight:700;" onclick="this.closest('.audit-toast').style.display='none'">[X]</span>
  </div>`;
  el.style.display = 'block';
  if (_toastTimer) clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { el.style.display = 'none'; }, 6000);
}

async function runAllAudits() {
  const targetPid = state.activeProjectId;
  if (!targetPid || isBusy()) return;
  const pName = state.activeProject?.name?.split('—')[0]?.trim() || targetPid;
  state.busyJob = { kind: 'run_all', projectId: targetPid, vendorId: null, label: `RUNNING AUDIT: ${pName}` };
  renderProjectRail();
  renderProjectHeader();
  try {
    const res = await api(`/api/projects/${targetPid}/run-all`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ deep_audit: state.runtime?.mode === 'cloud' && state.deepAuditEnabled }),
    });
    const projData = await api('/api/projects');
    state.projects = projData.projects || [];
    const vs = res.vendors || [];
    const models = [...new Set(vs.map(v => v.telemetry?.model).filter(Boolean))].join(', ') || 'gemini-3.1-flash-lite';
    const totalUsd = vs.reduce((s, v) => s + Number(v.telemetry?.usd || 0), 0);
    showAuditToast(`GEMINI AUDIT SUCCESS (${vs.length} vendors) | Model: ${models} | Cost: $${totalUsd.toFixed(4)}`);
    if (state.activeProjectId === targetPid) {
      await loadProjectVendors(targetPid);
    }
  } catch (err) {
    showAuditToast(`GEMINI AUDIT ERROR: ${err.message}`, true);
  } finally {
    state.busyJob = null;
    renderProjectRail();
    if (state.activeProjectId === targetPid) {
      renderProjectHeader();
    }
    if (state.selectedVendorId) renderDetailView();
  }
}

async function rerunSingleVendor(vendorId) {
  const targetPid = state.activeProjectId;
  if (!targetPid || isBusy()) return;
  const vName = state.selectedVendorDetail?.vendor_name || vendorId;
  state.busyJob = { kind: 'run_vendor', projectId: targetPid, vendorId, label: `RUNNING AUDIT: ${vName}` };
  renderProjectRail();
  renderProjectHeader();
  if (state.selectedVendorId === vendorId) renderDetailView();
  try {
    const res = await api(`/api/projects/${targetPid}/vendors/${vendorId}/run`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ deep_audit: state.runtime?.mode === 'cloud' && state.deepAuditEnabled }),
    });
    const v = res.vendor || {};
    const t = v.telemetry || {};
    showAuditToast(`GEMINI AUDIT SUCCESS: ${v.vendor_name || vendorId} -> ${v.verdict} | ${t.model || 'gemini'} (${t.prompt_tokens || 0}+${t.completion_tokens || 0} tok, $${Number(t.usd || 0).toFixed(4)})`);
    const projData = await api('/api/projects');
    state.projects = projData.projects || [];
    if (state.activeProjectId === targetPid) {
      await loadProjectVendors(targetPid);
      if (state.selectedVendorId === vendorId) {
        await openVendorDetail(vendorId);
      }
    }
  } catch (err) {
    showAuditToast(`GEMINI AUDIT ERROR: ${err.message}`, true);
  } finally {
    state.busyJob = null;
    renderProjectRail();
    renderProjectHeader();
    if (state.activeProjectId === targetPid && state.selectedVendorId === vendorId) {
      renderDetailView();
    }
  }
}

async function deleteVendor(vendorId) {
  await api(`/api/projects/${state.activeProjectId}/vendors/${vendorId}`, { method: 'DELETE' });
  backToProject();
  await loadProjects(state.activeProjectId);
}

async function deleteActiveProject() {
  if (!state.activeProjectId) return;
  const name = state.activeProject?.name || state.activeProjectId;
  if (!confirm(`Delete project "${name}" and all its vendors?`)) return;
  await api(`/api/projects/${state.activeProjectId}`, { method: 'DELETE' });
  state.activeProjectId = null;
  await loadProjects();
}

// ── Runtime & Local Model Management ─────────────────────────────────

async function loadRuntimeStatus() {
  try {
    const data = await api('/api/runtime/status');
    state.runtime = data.config;
    state.localStatus = data.local_status;
    if (state.runtime.mode === 'local') state.deepAuditEnabled = false;
    renderRuntimeUI();
  } catch (e) { /* ignore on init */ }
}

function renderRuntimeUI() {
  const isLocal = state.runtime?.mode === 'local';
  const cloudBtn = document.getElementById('modeCloudBtn');
  const localBtn = document.getElementById('modeLocalBtn');
  if (cloudBtn) cloudBtn.classList.toggle('active', !isLocal);
  if (localBtn) localBtn.classList.toggle('active', isLocal);

  const badge = document.getElementById('runtimeStatusBadge');
  const banner = document.getElementById('localDisconnectedBanner');

  if (!isLocal) {
    if (badge) {
      badge.className = 'runtime-status-card';
      badge.innerHTML = `
        <div>
          <div class="runtime-status-title">■ CLOUD API READY</div>
          <div class="runtime-status-model">${esc(state.runtime?.cloud_model || 'gemini-3.1-flash-lite')}</div>
        </div>`;
    }
    if (banner) banner.style.display = 'none';
  } else if (state.localStatus?.connected) {
    if (badge) {
      badge.className = 'runtime-status-card';
      badge.innerHTML = `
        <div>
          <div class="runtime-status-title">■ LOCAL READY</div>
          <div class="runtime-status-model">${esc(state.localStatus.selected_model)}</div>
        </div>
        <button class="runtime-mini-btn" onclick="openLocalModal()">CFG</button>`;
    }
    if (banner) banner.style.display = 'none';
  } else {
    if (badge) {
      badge.className = 'runtime-status-card disconnected';
      badge.innerHTML = `
        <div>
          <div class="runtime-status-title">□ DISCONNECTED</div>
          <div class="runtime-status-model">NO LOCAL MODEL</div>
        </div>
        <button class="runtime-mini-btn" onclick="openLocalModal()">CONNECT</button>`;
    }
    if (banner) banner.style.display = 'flex';
  }
  renderProjectHeader();
  if (state.selectedVendorId) renderDetailView();
}

async function switchRuntimeMode(mode) {
  state.runtime.mode = mode;
  if (mode === 'local') state.deepAuditEnabled = false;
  renderRuntimeUI();
  try {
    const data = await api('/api/runtime/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    });
    state.runtime = data.config;
    state.localStatus = data.local_status;
    if (mode === 'local') state.deepAuditEnabled = false;
    renderRuntimeUI();
  } catch (err) {
    showAuditToast(`RUNTIME SWITCH ERROR: ${err.message}`, true);
  }
}

function openLocalModal() {
  document.getElementById('localUrlInput').value = state.runtime?.local_base_url || 'http://localhost:11434/v1';
  document.getElementById('localModal').classList.add('open');
  testLocalConnection();
}

function closeLocalModal() {
  document.getElementById('localModal').classList.remove('open');
}

function setLocalPreset(url) {
  document.getElementById('localUrlInput').value = url;
  testLocalConnection();
}

async function testLocalConnection() {
  const url = document.getElementById('localUrlInput').value.trim();
  const resBox = document.getElementById('localTestResult');
  const selWrap = document.getElementById('localModelSelectWrap');
  const sel = document.getElementById('localModelSelect');
  resBox.textContent = 'Probing ' + url + '...';

  const data = await api('/api/runtime/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ local_base_url: url }),
  });
  state.localStatus = data.local_status;
  if (data.local_status.connected) {
    resBox.innerHTML = `<b>CONNECTED</b> — ${data.local_status.available_models.length} model(s) detected.`;
    sel.innerHTML = data.local_status.available_models.map(m =>
      `<option value="${esc(m)}" ${m === data.local_status.selected_model ? 'selected' : ''}>${esc(m)}</option>`
    ).join('');
    selWrap.style.display = 'flex';
  } else {
    selWrap.style.display = 'none';
    resBox.innerHTML = `<b>${esc(data.local_status.status)}</b>: ${esc(data.local_status.message)}<br><br>Setup:<br><code>ollama pull qwen3:8b && ollama serve</code><br>or start LM Studio Local Server on port 1234.`;
  }
}

async function saveLocalConfig() {
  const url = document.getElementById('localUrlInput').value.trim();
  const sel = document.getElementById('localModelSelect');
  const model = sel && sel.value ? sel.value : null;
  const data = await api('/api/runtime/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'local', local_base_url: url, local_model: model }),
  });
  state.runtime = data.config;
  state.localStatus = data.local_status;
  state.deepAuditEnabled = false;
  closeLocalModal();
  renderRuntimeUI();
}

function copyAllRfis() {
  const rfis = (state.selectedVendorDetail?.report?.rfis || [])
    .map(r => `[${r.priority}] (${r.rule_id}) ${r.text}`).join('\n');
  navigator.clipboard.writeText(rfis);
}

function copyAmberJson() {
  const payload = JSON.stringify({
    bid_gate_handoff: state.selectedVendorDetail?.bid_gate_handoff,
    prequalification_report: state.selectedVendorDetail?.report,
  }, null, 2);
  navigator.clipboard.writeText(payload);
}

function downloadAmberJson() {
  const v = state.selectedVendorDetail;
  const payload = JSON.stringify({ bid_gate_handoff: v.bid_gate_handoff, prequalification_report: v.report }, null, 2);
  const blob = new Blob([payload], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${v.vendor_id}_amber_handoff.json`;
  a.click();
}

// ── Modals & Policy Drawer ───────────────────────────────────────────

function openProjectModal() { document.getElementById('projectModal').classList.add('open'); }
function closeProjectModal() { document.getElementById('projectModal').classList.remove('open'); }

async function submitNewProject(e) {
  e.preventDefault();
  const payload = {
    name: document.getElementById('pName').value,
    location: document.getElementById('pLocation').value,
    package_value_usd: Number(document.getElementById('pValue').value),
    mobilization_date: document.getElementById('pMobDate').value,
    policy: {
      max_emr: Number(document.getElementById('pMaxEmr').value),
      min_single_bond_ratio: Number(document.getElementById('pBondRatio').value),
      min_cgl_usd: Number(document.getElementById('pMinCgl').value),
      require_additional_insured: document.getElementById('pAddlInsured').checked,
    },
  };
  const data = await api('/api/projects', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  closeProjectModal();
  await loadProjects(data.project.project_id);
}

function openVendorModal() {
  const form = document.getElementById('vendorForm');
  if (form) form.reset();
  state.droppedFiles = [];
  document.getElementById('fileList').textContent = '';
  document.getElementById('runProgress').style.display = 'none';
  document.getElementById('runProgress').textContent = '';
  document.getElementById('vendorModal').classList.add('open');
}
function closeVendorModal() { document.getElementById('vendorModal').classList.remove('open'); }

function updateFileList() {
  const input = document.getElementById('vFiles');
  const files = state.droppedFiles.length ? state.droppedFiles : Array.from(input.files || []);
  document.getElementById('fileList').textContent = files.map(f => f.name).join(', ');
}

const dz = document.getElementById('dropZone');
dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('dragover'); });
dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
dz.addEventListener('drop', e => {
  e.preventDefault();
  dz.classList.remove('dragover');
  state.droppedFiles = Array.from(e.dataTransfer.files || []);
  updateFileList();
});

async function submitNewVendor(e) {
  e.preventDefault();
  const prog = document.getElementById('runProgress');
  const vName = document.getElementById('vName').value.trim();
  const runNow = document.getElementById('vRunNow').checked;
  const files = state.droppedFiles.length ? state.droppedFiles : Array.from(document.getElementById('vFiles').files || []);

  if (!vName) {
    prog.style.display = 'block';
    prog.textContent = 'ERROR: Vendor Legal Name is required.';
    showAuditToast('Vendor Legal Name is required.', true);
    return;
  }
  if (files.length === 0) {
    prog.style.display = 'block';
    prog.textContent = 'ERROR: At least one PDF/CSV packet is required.';
    showAuditToast('Attach at least one PDF/CSV packet.', true);
    return;
  }
  if (isBusy()) {
    prog.style.display = 'block';
    prog.textContent = `ERROR: Another job is already running (${state.busyJob.label}).`;
    return;
  }

  const targetPid = state.activeProjectId;
  const fd = new FormData();
  fd.append('vendor_name', vName);
  fd.append('raw_bid_usd', document.getElementById('vBid').value);
  fd.append('license_number', document.getElementById('vLic').value);
  fd.append('state', document.getElementById('vState').value);
  fd.append('city', document.getElementById('vCity').value);
  fd.append('run_immediately', runNow ? 'true' : 'false');
  files.forEach(f => fd.append('files', f));

  closeVendorModal();

  if (runNow) {
    state.busyJob = { kind: 'run_vendor', projectId: targetPid, vendorId: null, label: `ADDING & AUDITING: ${vName}` };
    renderProjectRail();
    renderProjectHeader();
  }

  try {
    const res = await api(`/api/projects/${targetPid}/vendors`, { method: 'POST', body: fd });
    const v = res.vendor || {};
    showAuditToast(`VENDOR ADDED: ${v.vendor_name || vName}${v.verdict ? ' -> ' + v.verdict : ''}`);
    await loadProjects(targetPid);
  } catch (err) {
    showAuditToast(`ADD VENDOR ERROR: ${err.message}`, true);
  } finally {
    if (runNow) {
      state.busyJob = null;
      renderProjectRail();
      renderProjectHeader();
    }
  }
}

function openPolicyDrawer() {
  const p = state.activeProject;
  if (!p) return;
  const c = p.policy?.constants || {};
  const bondRule = (p.policy?.rules || []).find(r => r.id === 'BOND_SINGLE_PROJECT_MIN');
  const aiRule = (p.policy?.rules || []).find(r => r.id === 'COI_ADDL_INSURED');
  document.getElementById('polPkgVal').value = p.package_value_usd;
  document.getElementById('polMobDate').value = p.mobilization_date;
  document.getElementById('polMaxEmr').value = c.emr_cap ?? 1.15;
  document.getElementById('polEmrWatch').value = c.emr_watch_max ?? 1.00;
  document.getElementById('polBondRatio').value = bondRule?.multiplier ?? 1.0;
  document.getElementById('polMinCgl').value = c.min_cgl_per_occurrence_usd ?? 2000000;
  document.getElementById('polAddlInsured').checked = (aiRule?.on_violation || 'FLAG') !== 'PASS';
  document.getElementById('policyDrawer').classList.add('open');
}

function closePolicyDrawer() { document.getElementById('policyDrawer').classList.remove('open'); }

async function openCitationEvidence(filename, pageNo, quote) {
  const qs = new URLSearchParams({ filename, page_no: String(pageNo), quote });
  const data = await api(`/api/projects/${state.activeProjectId}/vendors/${state.selectedVendorId}/evidence?${qs}`);

  document.getElementById('evTitle').textContent = `${data.filename} (Page ${data.page_no} of ${data.total_pages})`;
  document.getElementById('evSub').textContent = `EXACT QUOTE: "${data.quote}" | MATCHED LINE(S): ${data.matched_lines.join(', ') || 'See page'}`;
  document.getElementById('evOpenRaw').href = data.pdf_url;

  const imgEl = document.getElementById('evPdfImg');
  const frameEl = document.getElementById('evPdfFrame');
  if (data.preview_url) {
    imgEl.src = data.preview_url;
    imgEl.style.display = 'block';
    frameEl.style.display = 'none';
    frameEl.src = 'about:blank';
  } else {
    imgEl.style.display = 'none';
    imgEl.src = '';
    frameEl.style.display = 'block';
    frameEl.src = data.pdf_url;
  }

  const matchedSet = new Set(data.matched_lines || []);
  const pane = document.getElementById('evLinesPane');
  pane.innerHTML = (data.lines || []).map(l => `
    <div class="ev-line ${matchedSet.has(l.line_no) ? 'matched' : ''}" id="evLine_${l.line_no}">
      <span class="ev-line-no">L${l.line_no}</span>
      <span>${esc(l.text)}</span>
    </div>`).join('');

  document.getElementById('evidenceModal').classList.add('open');
  if (data.matched_lines && data.matched_lines.length) {
    const target = document.getElementById(`evLine_${data.matched_lines[0]}`);
    if (target) target.scrollIntoView({ block: 'center' });
  }
}

function closeEvidenceModal() {
  document.getElementById('evidenceModal').classList.remove('open');
  document.getElementById('evPdfFrame').src = 'about:blank';
  const imgEl = document.getElementById('evPdfImg');
  if (imgEl) imgEl.src = '';
}

async function uploadVendorFiles(vendorId, fileList) {
  if (!fileList || !fileList.length) return;
  const fd = new FormData();
  Array.from(fileList).forEach(f => fd.append('files', f));
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/vendors/${vendorId}/files`, {
      method: 'POST',
      body: fd,
    });
    state.selectedVendorDetail = res.vendor;
    renderDetailView();
    showAuditToast(`ADDED ${(res.saved || []).length} FILE(S) — CLICK RE-RUN AUDIT TO UPDATE VERDICT`);
  } catch (err) {
    showAuditToast(`UPLOAD ERROR: ${err.message}`, true);
  }
}

async function removeVendorFile(vendorId, filename) {
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/vendors/${vendorId}/files/${encodeURIComponent(filename)}`, {
      method: 'DELETE',
    });
    state.selectedVendorDetail = res.vendor;
    renderDetailView();
    showAuditToast(`REMOVED ${filename} — CLICK RE-RUN AUDIT TO UPDATE VERDICT`);
  } catch (err) {
    showAuditToast(`REMOVE ERROR: ${err.message}`, true);
  }
}

async function savePolicy(e) {
  e.preventDefault();
  const payload = {
    package_value_usd: Number(document.getElementById('polPkgVal').value),
    mobilization_date: document.getElementById('polMobDate').value,
    max_emr: Number(document.getElementById('polMaxEmr').value),
    emr_watch_max: Number(document.getElementById('polEmrWatch').value),
    min_single_bond_ratio: Number(document.getElementById('polBondRatio').value),
    min_cgl_usd: Number(document.getElementById('polMinCgl').value),
    require_additional_insured: document.getElementById('polAddlInsured').checked,
    re_evaluate: true,
  };
  await api(`/api/projects/${state.activeProjectId}/policy`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  closePolicyDrawer();
  await loadProjects(state.activeProjectId);
}

// ── Runtime & Local Model Management ─────────────────────────────────

async function loadRuntimeStatus() {
  try {
    const data = await api('/api/runtime/status');
    state.runtime = data.config;
    state.localStatus = data.local_status;
    if (state.runtime.mode === 'local') state.deepAuditEnabled = false;
    renderRuntimeUI();
  } catch (e) { /* ignore on init */ }
}

function renderRuntimeUI() {
  const isLocal = state.runtime?.mode === 'local';
  const cloudBtn = document.getElementById('modeCloudBtn');
  const localBtn = document.getElementById('modeLocalBtn');
  if (cloudBtn) cloudBtn.classList.toggle('active', !isLocal);
  if (localBtn) localBtn.classList.toggle('active', isLocal);

  const badge = document.getElementById('runtimeStatusBadge');
  const banner = document.getElementById('localDisconnectedBanner');

  if (!isLocal) {
    if (badge) {
      badge.className = 'runtime-status-card';
      badge.innerHTML = `
        <div>
          <div class="runtime-status-title">■ CLOUD API READY</div>
          <div class="runtime-status-model">${esc(state.runtime?.cloud_model || 'gemini-3.1-flash-lite')}</div>
        </div>`;
    }
    if (banner) banner.style.display = 'none';
  } else if (state.localStatus?.connected) {
    if (badge) {
      badge.className = 'runtime-status-card';
      badge.innerHTML = `
        <div>
          <div class="runtime-status-title">■ LOCAL READY</div>
          <div class="runtime-status-model">${esc(state.localStatus.selected_model)}</div>
        </div>
        <button class="runtime-mini-btn" onclick="openLocalModal()">CFG</button>`;
    }
    if (banner) banner.style.display = 'none';
  } else {
    if (badge) {
      badge.className = 'runtime-status-card disconnected';
      badge.innerHTML = `
        <div>
          <div class="runtime-status-title">□ DISCONNECTED</div>
          <div class="runtime-status-model">NO LOCAL MODEL</div>
        </div>
        <button class="runtime-mini-btn" onclick="openLocalModal()">CONNECT</button>`;
    }
    if (banner) banner.style.display = 'flex';
  }
  renderProjectHeader();
  if (state.selectedVendorId) renderDetailView();
}

async function switchRuntimeMode(mode) {
  state.runtime.mode = mode;
  if (mode === 'local') state.deepAuditEnabled = false;
  renderRuntimeUI();
  try {
    const data = await api('/api/runtime/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    });
    state.runtime = data.config;
    state.localStatus = data.local_status;
    if (mode === 'local') state.deepAuditEnabled = false;
    renderRuntimeUI();
  } catch (err) {
    showAuditToast(`RUNTIME SWITCH ERROR: ${err.message}`, true);
  }
}

function openLocalModal() {
  document.getElementById('localUrlInput').value = state.runtime?.local_base_url || 'http://localhost:11434/v1';
  document.getElementById('localModal').classList.add('open');
  testLocalConnection();
}

function closeLocalModal() {
  document.getElementById('localModal').classList.remove('open');
}

function setLocalPreset(url) {
  document.getElementById('localUrlInput').value = url;
  testLocalConnection();
}

async function testLocalConnection() {
  const url = document.getElementById('localUrlInput').value.trim();
  const resBox = document.getElementById('localTestResult');
  const selWrap = document.getElementById('localModelSelectWrap');
  const sel = document.getElementById('localModelSelect');
  resBox.textContent = 'Probing ' + url + '...';

  const data = await api('/api/runtime/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ local_base_url: url }),
  });
  state.localStatus = data.local_status;
  if (data.local_status.connected) {
    resBox.innerHTML = `<b>CONNECTED</b> — ${data.local_status.available_models.length} model(s) detected.`;
    sel.innerHTML = data.local_status.available_models.map(m =>
      `<option value="${esc(m)}" ${m === data.local_status.selected_model ? 'selected' : ''}>${esc(m)}</option>`
    ).join('');
    selWrap.style.display = 'flex';
  } else {
    selWrap.style.display = 'none';
    resBox.innerHTML = `<b>${esc(data.local_status.status)}</b>: ${esc(data.local_status.message)}<br><br>Setup:<br><code>ollama pull qwen3:8b && ollama serve</code><br>or start LM Studio Local Server on port 1234.`;
  }
}

async function saveLocalConfig() {
  const url = document.getElementById('localUrlInput').value.trim();
  const sel = document.getElementById('localModelSelect');
  const model = sel && sel.value ? sel.value : null;
  const data = await api('/api/runtime/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'local', local_base_url: url, local_model: model }),
  });
  state.runtime = data.config;
  state.localStatus = data.local_status;
  state.deepAuditEnabled = false;
  closeLocalModal();
  renderRuntimeUI();
}

async function runSingleDeepAudit(vendorId) {
  const targetPid = state.activeProjectId;
  if (!targetPid || isBusy()) return;
  const vName = state.selectedVendorDetail?.vendor_name || vendorId;
  state.busyJob = { kind: 'deep_audit', projectId: targetPid, vendorId, label: `RUNNING DEEP SEARCH: ${vName}` };
  renderProjectRail();
  renderProjectHeader();
  if (state.selectedVendorId === vendorId) renderDetailView();
  try {
    const res = await api(`/api/projects/${targetPid}/vendors/${vendorId}/deep-audit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const da = res.vendor?.report?.deep_audit || {};
    showAuditToast(`WEB RESEARCH ${da.status}: ${(da.findings || []).length} verified, ${(da.name_collisions || []).length} collisions (${da.provider_used})`);
    if (state.activeProjectId === targetPid && state.selectedVendorId === vendorId) {
      await openVendorDetail(vendorId);
    }
  } catch (err) {
    showAuditToast(`WEB RESEARCH ERROR: ${err.message}`, true);
  } finally {
    state.busyJob = null;
    renderProjectRail();
    renderProjectHeader();
    if (state.activeProjectId === targetPid && state.selectedVendorId === vendorId) {
      renderDetailView();
    }
  }
}

loadRuntimeStatus();
loadProjects().then(() => syncActiveJob());
