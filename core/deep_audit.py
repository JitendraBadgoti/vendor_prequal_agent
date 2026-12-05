"""Phase 4: Cloud-Only Deep Web Research Engine (core/deep_audit.py).

Searches public internet registries/news for supplementary vendor due diligence
when runtime_config.mode == "cloud". Strictly locked OFF in Local Air-Gapped mode.

Anti-hallucination pipeline:
  1. Closed-world LLM synthesis over numbered live search results
  2. Hard URL whitelist (any URL not in fetched results is discarded)
  3. Snippet verification + deterministic source_tier + entity disambiguation
     (wrong-state or weak-match results move to name_collisions)
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from typing import Any

from pydantic import BaseModel, Field

from core.llm_router import call_structured_llm
from core.prompts import WEB_RESEARCH_SYSTEM_PROMPT
from core.registry.base import normalize_legal_name
from core.verifier import normalize_text
from schemas import DeepAuditReport, RuntimeConfig, WebFinding

try:
    from rapidfuzz.fuzz import partial_ratio as _rf_partial_ratio
except ImportError:
    _rf_partial_ratio = None  # type: ignore[assignment]

_NEWS_DOMAINS = (
    "enr.com", "constructiondive.com", "reuters.com", "bloomberg.com",
    "bizjournals.com", "wsj.com", "datacenterdynamics.com", "datacenterknowledge.com",
)
_COURT_DOMAINS = (
    "courtlistener.com", "unicourt.com", "pacermonitor.com", "justia.com",
    "cslb.ca.gov", "tdlr.texas.gov", "nscb.nv.gov", "dpor.virginia.gov",
)

_US_STATE_NAMES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca",
    "colorado": "co", "connecticut": "ct", "delaware": "de", "florida": "fl", "georgia": "ga",
    "hawaii": "hi", "idaho": "id", "illinois": "il", "indiana": "in", "iowa": "ia",
    "kansas": "ks", "kentucky": "ky", "louisiana": "la", "maine": "me", "maryland": "md",
    "massachusetts": "ma", "michigan": "mi", "minnesota": "mn", "mississippi": "ms", "missouri": "mo",
    "montana": "mt", "nebraska": "ne", "nevada": "nv", "new hampshire": "nh", "new jersey": "nj",
    "new mexico": "nm", "new york": "ny", "north carolina": "nc", "north dakota": "nd", "ohio": "oh",
    "oklahoma": "ok", "oregon": "or", "pennsylvania": "pa", "rhode island": "ri", "south carolina": "sc",
    "south dakota": "sd", "tennessee": "tn", "texas": "tx", "utah": "ut", "vermont": "vt",
    "virginia": "va", "washington": "wa", "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy",
}
_ABBR_TO_STATE = {v: k for k, v in _US_STATE_NAMES.items()}


class _WebSynthesisOutput(BaseModel):
    findings: list[WebFinding] = Field(default_factory=list)
    advisory_rfis: list[str] = Field(default_factory=list)
    disclaimer: str = ""


def _clean_search_name(vendor_name: str) -> str:
    """Strip trailing legal suffixes/punctuation (, Inc., LLC, Corp.) for broader search recall."""
    s = re.sub(r"[,.]", " ", vendor_name)
    s = re.sub(r"\b(inc|llc|ltd|corp|incorporated|limited|corporation)\b", "", s, flags=re.I)
    return " ".join(s.split())


def _build_queries(
    vendor_name: str,
    state: str | None = None,
    license_number: str | None = None,
) -> list[str]:
    cname = _clean_search_name(vendor_name) or vendor_name
    st = (state or "").strip()
    lic = (license_number or "").strip()
    return [
        f'{cname} sam.gov exclusion OR debarred',
        f'{cname} {st} osha.gov inspection OR citation'.strip(),
        f'{cname} {st} contractor license {lic}'.strip(),
        f'{cname} {st} construction lawsuit OR bankruptcy OR lien'.strip(),
        f'{cname} {st} electrical data center switchgear'.strip(),
    ]


def _search_ddgs(query: str) -> list[dict[str, str]]:
    try:
        from ddgs import DDGS  # type: ignore
        raw = DDGS().text(query, max_results=5) or []
        return [
            {
                "url": str(r.get("href", "") or r.get("url", "")).strip(),
                "title": str(r.get("title", "")).strip(),
                "snippet": str(r.get("body", "") or r.get("snippet", ""))[:1200],
            }
            for r in raw
            if r.get("href") or r.get("url")
        ]
    except ImportError:
        # Lightweight stdlib DuckDuckGo HTML fallback when ddgs package is not installed
        import html as _html
        data = urllib.parse.urlencode({"q": query}).encode("utf-8")
        req = urllib.request.Request(
            "https://html.duckduckgo.com/html/",
            data=data,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            page = resp.read().decode("utf-8", errors="ignore")
        links = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
        snippets = re.findall(r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', page, re.S)
        out: list[dict[str, str]] = []
        for idx, (href, title_raw) in enumerate(links[:5]):
            real_url = href
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                real_url = qs.get("uddg", [href])[0]
            title_clean = _html.unescape(re.sub(r"<[^>]+>", "", title_raw)).strip()
            snip_raw = snippets[idx] if idx < len(snippets) else ""
            snip_clean = _html.unescape(re.sub(r"<[^>]+>", "", snip_raw)).strip()[:1200]
            if real_url.startswith("http"):
                out.append({"url": real_url, "title": title_clean, "snippet": snip_clean})
        return out


def _search_gemini_grounding(
    queries: list[str],
    api_key: str,
    model: str = "gemini-3.1-flash-lite",
) -> list[dict[str, str]]:
    """Query Google Search via Gemini Grounding (`tools: [{'google_search': {}}]`)."""
    prompt = (
        "Search the public web for the following construction contractor due-diligence queries "
        "and summarize only factual findings (licensing, OSHA inspections, SAM.gov debarment, "
        "litigation/liens, and data center electrical track record):\n"
        + "\n".join(f"- {q}" for q in queries)
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 2048},
    }

    candidates_models = [model] + [m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest") if m != model]
    data: dict[str, Any] | None = None
    for m in candidates_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception:
            continue

    if not data:
        return []

    cands = data.get("candidates") or []
    if not cands:
        return []
    cand = cands[0]
    gm = cand.get("groundingMetadata") or {}
    chunks = gm.get("groundingChunks") or []
    supports = gm.get("groundingSupports") or []
    full_text = "".join(
        p.get("text", "") for p in (cand.get("content", {}).get("parts") or []) if not p.get("thought")
    )

    # Map each groundingChunk index to its supported text segments
    chunk_snippets: dict[int, list[str]] = {}
    for sup in supports:
        seg_text = str((sup.get("segment") or {}).get("text", "")).strip()
        if not seg_text:
            continue
        for idx in sup.get("groundingChunkIndices") or []:
            chunk_snippets.setdefault(int(idx), []).append(seg_text)

    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, ch in enumerate(chunks):
        web = ch.get("web") or {}
        uri = str(web.get("uri", "")).strip()
        title = str(web.get("title", "")).strip()
        if not uri or uri in seen:
            continue
        seen.add(uri)
        snip = " ".join(chunk_snippets.get(idx, [])) or full_text[:600]
        results.append({
            "url": uri,
            "title": title or uri,
            "snippet": snip[:1200],
        })
    return results


def _execute_searches(queries: list[str]) -> tuple[list[dict[str, str]], str, bool]:
    """Run queries across Gemini Google Search Grounding -> ddgs fallback."""
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    gemini_model = os.environ.get("PREQUAL_MODEL", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite"

    if gemini_key:
        try:
            g_results = _search_gemini_grounding(queries, gemini_key, gemini_model)
            if g_results:
                return g_results, "gemini_search", False
        except Exception:
            pass

    provider = "ddgs"
    seen_urls: set[str] = set()
    results: list[dict[str, str]] = []
    rate_limited = False

    for idx, q in enumerate(queries):
        try:
            if idx > 0:
                time.sleep(0.5)
            batch = _search_ddgs(q)
        except Exception as exc:
            msg = str(exc).lower()
            if "429" in msg or "rate" in msg or "limit" in msg:
                rate_limited = True
                break
            continue

        for item in batch:
            norm_u = item["url"].rstrip("/")
            if norm_u and norm_u not in seen_urls:
                seen_urls.add(norm_u)
                results.append(item)

    return results, provider, rate_limited


def _classify_source_tier(domain: str) -> str:
    d = domain.lower()
    if d.endswith(".gov") or ".gov/" in d:
        return "GOV_REGISTRY"
    if any(c in d for c in _COURT_DOMAINS):
        return "COURT_REGULATORY"
    if any(n in d for n in _NEWS_DOMAINS):
        return "NEWS_INDUSTRY"
    return "GENERAL_WEB"


def _snippet_verified(quote: str, source_text: str) -> bool:
    nq = normalize_text(quote)
    ns = normalize_text(source_text)
    if len(nq) < 8 or not ns:
        return False
    if nq in ns:
        return True
    if _rf_partial_ratio is not None:
        return float(_rf_partial_ratio(nq, ns)) >= 88.0
    return SequenceMatcher(None, nq, ns).ratio() >= 0.88


def _disambiguate_entity(
    vendor_name: str,
    target_state: str | None,
    title: str,
    snippet: str,
) -> tuple[str, float]:
    """Check core name tokens and detect wrong-state collisions."""
    core_tokens = [t for t in normalize_legal_name(vendor_name).split() if len(t) >= 3]
    haystack = normalize_text(f"{title} {snippet}")
    matched_tokens = sum(1 for t in core_tokens if t in haystack)
    token_ratio = matched_tokens / max(1, len(core_tokens))

    if token_ratio < 0.5:
        return "POSSIBLE_NAME_COLLISION", 0.35

    if target_state:
        st_clean = target_state.strip().lower()
        target_abbr = _US_STATE_NAMES.get(st_clean, st_clean if st_clean in _ABBR_TO_STATE else "")
        target_full = _ABBR_TO_STATE.get(target_abbr, st_clean)
        has_target_state = (
            (target_full and target_full in haystack)
            or (target_abbr and re.search(rf"\b{re.escape(target_abbr)}\b", haystack) is not None)
        )
        # Check if a DIFFERENT state is prominently mentioned without the target state
        other_state_hit = False
        for full_name, abbr in _US_STATE_NAMES.items():
            if abbr == target_abbr:
                continue
            if full_name in haystack or re.search(rf"\b{abbr}\b", haystack):
                other_state_hit = True
                break
        if other_state_hit and not has_target_state:
            return "POSSIBLE_NAME_COLLISION", 0.40

    conf = min(0.95, round(0.65 + 0.30 * token_ratio, 2))
    return "CONFIRMED_MATCH", conf


def run_deep_audit(
    vendor_name: str,
    state: str | None = None,
    city: str | None = None,
    license_number: str | None = None,
    runtime_config: RuntimeConfig | None = None,
) -> DeepAuditReport:
    """Execute Cloud-only Deep Web Research with URL whitelisting & entity disambiguation."""
    cfg = runtime_config or RuntimeConfig(mode="cloud")
    if cfg.mode == "local":
        return DeepAuditReport(
            enabled=False,
            status="DISABLED_LOCAL_MODE",
            provider_used="none",
            queries_executed=[],
            findings=[],
            name_collisions=[],
            rejected_unverified_urls_count=0,
            advisory_rfis=[],
            disclaimer=(
                "Web research (Deep Audit) is automatically disabled in Local Air-Gapped Mode "
                "to guarantee zero outbound network traffic."
            ),
            latency_ms=0,
            estimated_cost_usd=0.0,
        )

    started = time.perf_counter()
    queries = _build_queries(vendor_name, state=state, license_number=license_number)
    raw_results, provider, rate_limited = _execute_searches(queries)

    if not raw_results:
        return DeepAuditReport(
            enabled=True,
            status="PARTIAL_RATE_LIMITED" if rate_limited else "COMPLETED",
            provider_used=provider,  # type: ignore[arg-type]
            queries_executed=queries,
            findings=[],
            name_collisions=[],
            rejected_unverified_urls_count=0,
            advisory_rfis=[],
            disclaimer=(
                "No verified public web records matched this exact legal entity and jurisdiction. "
                "Entity may be private, newly formed, or synthetic; core verdict relies solely on "
                "uploaded PDFs and SQLite registries."
            ),
            latency_ms=int((time.perf_counter() - started) * 1000),
            estimated_cost_usd=0.0,
        )

    allowed_by_url: dict[str, dict[str, str]] = {r["url"]: r for r in raw_results}
    numbered_results = "\n".join(
        f"[{i}] URL: {r['url']}\n    TITLE: {r['title']}\n    SNIPPET: {r['snippet']}"
        for i, r in enumerate(raw_results, 1)
    )
    user_prompt = (
        f"Target Vendor: {vendor_name}\n"
        f"Jurisdiction: {city or ''}, {state or 'Unknown'}\n"
        f"License Number: {license_number or 'Unknown'}\n\n"
        f"LIVE SEARCH RESULTS:\n{numbered_results}"
    )

    synth, tel = call_structured_llm(
        WEB_RESEARCH_SYSTEM_PROMPT,
        user_prompt,
        _WebSynthesisOutput,
        runtime_config=cfg,
    )

    verified_findings: list[WebFinding] = []
    collisions: list[WebFinding] = []
    rejected_urls = 0

    for item in synth.findings:
        # Stage 2: Hard URL Whitelist
        raw = allowed_by_url.get(item.source_url.strip())
        if raw is None:
            rejected_urls += 1
            continue

        # Stage 3: Snippet grounding + deterministic tier + disambiguation
        source_text = f"{raw['title']} {raw['snippet']}"
        if not _snippet_verified(item.snippet_quote, source_text):
            rejected_urls += 1
            continue

        domain = urllib.parse.urlparse(item.source_url).netloc.lower().lstrip("www.")
        # Note: Gemini Google Search Grounding uses vertexaisearch redirect URLs; infer domain from title if needed
        if "vertexaisearch.cloud.google.com" in domain and raw.get("title"):
            title_dom = raw["title"].strip().lower()
            if "." in title_dom and " " not in title_dom:
                domain = title_dom.lstrip("www.")
        item.source_domain = domain
        item.source_tier = _classify_source_tier(domain)  # type: ignore[assignment]
        item.quote_verified = True

        match_status, match_conf = _disambiguate_entity(
            vendor_name, state, raw["title"], raw["snippet"]
        )
        if item.entity_match_status == "POSSIBLE_NAME_COLLISION" or match_status == "POSSIBLE_NAME_COLLISION":
            item.entity_match_status = "POSSIBLE_NAME_COLLISION"
            item.entity_match_confidence = min(item.entity_match_confidence or 0.45, match_conf, 0.45)
            collisions.append(item)
        else:
            item.entity_match_status = "CONFIRMED_MATCH"
            item.entity_match_confidence = max(item.entity_match_confidence, match_conf)
            verified_findings.append(item)

    disclaimer = synth.disclaimer
    if not verified_findings:
        disclaimer = (
            "No verified public web records matched this exact legal entity and jurisdiction. "
            "Entity may be private, newly formed, or synthetic; core verdict relies solely on "
            "uploaded PDFs and SQLite registries."
        )

    return DeepAuditReport(
        enabled=True,
        status="PARTIAL_RATE_LIMITED" if rate_limited else "COMPLETED",
        provider_used=provider,  # type: ignore[arg-type]
        queries_executed=queries,
        findings=verified_findings,
        name_collisions=collisions,
        rejected_unverified_urls_count=rejected_urls,
        advisory_rfis=synth.advisory_rfis if verified_findings else [],
        disclaimer=disclaimer,
        latency_ms=int((time.perf_counter() - started) * 1000),
        estimated_cost_usd=round(tel.estimated_cost_usd, 6),
    )
