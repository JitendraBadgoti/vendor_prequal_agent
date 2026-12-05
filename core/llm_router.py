"""Stage 2: Dual-Mode Unified LLM Router (core/llm_router.py).

Supports:
  - Cloud mode: Gemini API (GEMINI_API_KEY, default gemini-3.1-flash-lite)
  - Local mode: Air-gapped OpenAI-compatible local runtime (Ollama / LM Studio)
    with response_format JSON schema, temperature=0, and Ollama num_ctx=16384.
    Never falls back to Cloud when local is disconnected.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Type, TypeVar

from pydantic import BaseModel

from agents.extraction_schemas import DOC_TYPE_FIELDS, SCHEMA_VERSION
from core.local_runtime import (
    LocalModelNotConnectedError,
    check_local_connection,
    load_runtime_config,
)
from core.prompts import PDF_EXTRACTION_SYSTEM_PROMPT
from core.runstore import RunStore
from schemas import ExtractedField, PageSpan, RuntimeConfig, TelemetryMeta

try:
    import openai as _openai
except ImportError:
    _openai = None  # type: ignore[assignment]

T = TypeVar("T", bound=BaseModel)

_GEMINI_PRICES = {
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.1-flash-lite-preview": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-flash-lite-latest": (0.25, 1.50),
    "gemini-3.5-flash": (1.50, 9.00),
}


def _strip_code_fences(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else t


def _build_extraction_prompt(page: PageSpan, wanted_fields: list[str]) -> str:
    return (
        f"Fields to extract: {', '.join(wanted_fields)}\n"
        'Return JSON: {"fields": [{"field": str, "value": any, "quote": str, '
        '"page_no": int, "llm_confidence": float, "not_found": bool}]}\n'
        f"<document filename=\"{page.filename}\" doc_id=\"{page.doc_id}\" page_no=\"{page.page_no}\">\n"
        f"{page.text[:12000]}\n</document>"
    )


def _call_gemini(
    api_key: str,
    model: str,
    page: PageSpan,
    wanted_fields: list[str],
) -> tuple[list[ExtractedField], int, int]:
    """Low-level Gemini PDF-page extraction call (also monkeypatched in unit tests)."""
    prompt = f"{PDF_EXTRACTION_SYSTEM_PROMPT}\n\n{_build_extraction_prompt(page, wanted_fields)}"
    raw_text, p_tok, c_tok = _call_gemini_raw(api_key, model, prompt)
    parsed = json.loads(_strip_code_fences(raw_text))
    fields: list[ExtractedField] = []
    for item in parsed.get("fields", []):
        item.setdefault("doc_id", page.doc_id)
        item.setdefault("page_no", page.page_no)
        if item.get("quote") is None:
            item["quote"] = ""
        if item.get("llm_confidence") is None:
            item["llm_confidence"] = 0.0
        if item.get("value") is None and not item.get("not_found"):
            item["not_found"] = True
        fields.append(ExtractedField.model_validate(item))
    return fields, p_tok, c_tok


def _call_gemini_raw(api_key: str, model: str, prompt: str) -> tuple[str, int, int]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
        },
    }

    last_err: Exception | None = None
    data: dict[str, Any] | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="ignore")[:300]
            last_err = RuntimeError(f"Gemini HTTP {exc.code}: {err_body}")
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise last_err from exc
    if data is None:
        raise last_err or RuntimeError("Gemini call failed")

    usage = data.get("usageMetadata", {})
    p_tok = int(usage.get("promptTokenCount", 0))
    c_tok = int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0))
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {data.get('promptFeedback', {})}")
    parts = candidates[0].get("content", {}).get("parts", [])
    raw_text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return raw_text, p_tok, c_tok


def _call_local_openai(
    base_url: str,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    json_schema: dict[str, Any],
) -> tuple[str, int, int]:
    """Call local OpenAI-compatible endpoint (Ollama / LM Studio) with temperature=0 and num_ctx=16384."""
    schema_hint = f"\n\nRequired JSON Schema:\n{json.dumps(json_schema)}"
    messages = [
        {"role": "system", "content": system_prompt + schema_hint},
        {"role": "user", "content": user_prompt},
    ]
    is_ollama = ":11434" in base_url
    resp_format = {
        "type": "json_schema",
        "json_schema": {"name": "structured_output", "schema": json_schema, "strict": True},
    }

    if _openai is not None:
        client = _openai.OpenAI(base_url=base_url, api_key="local", timeout=90.0)
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": 0,
            "response_format": resp_format,
        }
        if is_ollama:
            kwargs["extra_body"] = {"options": {"num_ctx": 16384}}
        resp = client.chat.completions.create(**kwargs)
        text = resp.choices[0].message.content or ""
        p_tok = int(getattr(resp.usage, "prompt_tokens", 0) or 0)
        c_tok = int(getattr(resp.usage, "completion_tokens", 0) or 0)
        return text, p_tok, c_tok

    # Stdlib HTTP fallback when openai package is not installed
    body: dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "temperature": 0,
        "response_format": resp_format,
    }
    if is_ollama:
        body["options"] = {"num_ctx": 16384}
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    return text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))


def call_structured_llm(
    system_prompt: str,
    user_prompt: str,
    response_schema: Type[T],
    runtime_config: RuntimeConfig | None = None,
) -> tuple[T, TelemetryMeta]:
    """Unified structured-output router for Cloud (Gemini) and Local (Ollama/LM Studio)."""
    started = time.perf_counter()
    cfg = runtime_config or load_runtime_config()
    schema_dict = response_schema.model_json_schema()

    if cfg.mode == "local":
        status = check_local_connection(cfg.local_base_url, cfg.local_model)
        if not status.connected or not status.selected_model:
            raise LocalModelNotConnectedError(status)
        model_used = cfg.local_model or status.selected_model
        raw_text, p_tok, c_tok = _call_local_openai(
            status.base_url, model_used, system_prompt, user_prompt, schema_dict
        )
        try:
            parsed = response_schema.model_validate_json(_strip_code_fences(raw_text))
        except Exception:
            # One retry with strict JSON-repair prompt
            repair_prompt = f"Fix this invalid output into valid JSON matching the schema. Return JSON only.\n\n{raw_text}"
            raw_text2, pt2, ct2 = _call_local_openai(
                status.base_url, model_used, system_prompt, repair_prompt, schema_dict
            )
            p_tok += pt2
            c_tok += ct2
            parsed = response_schema.model_validate_json(_strip_code_fences(raw_text2))

        latency = round((time.perf_counter() - started) * 1000, 2)
        return parsed, TelemetryMeta(
            mode="local",
            runtime_mode="local",
            model=model_used,
            model_name=model_used,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            usd=0.0,
            estimated_cost_usd=0.0,
            latency_ms=latency,
            web_search_enabled=False,
        )

    # Cloud mode (Gemini)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError(
            "GEMINI_API_KEY not set — add a key in .env or switch to Air-Gapped Local Mode."
        )
    primary = cfg.cloud_model or os.environ.get("PREQUAL_MODEL", "gemini-3.1-flash-lite")
    candidates = [primary] + [m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest") if m != primary]
    full_prompt = f"{system_prompt}\n\nRequired JSON Schema:\n{json.dumps(schema_dict)}\n\n{user_prompt}"

    last_exc: Exception | None = None
    raw_text = ""
    p_tok = 0
    c_tok = 0
    used_model = primary
    for cand in candidates:
        try:
            raw_text, p_tok, c_tok = _call_gemini_raw(gemini_key, cand, full_prompt)
            used_model = cand
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc

    parsed = response_schema.model_validate_json(_strip_code_fences(raw_text))
    p_in, p_out = _GEMINI_PRICES.get(used_model, (0.25, 1.50))
    usd = round((p_tok * p_in + c_tok * p_out) / 1_000_000, 6)
    latency = round((time.perf_counter() - started) * 1000, 2)
    return parsed, TelemetryMeta(
        mode="cloud",
        runtime_mode="cloud",
        model=used_model,
        model_name=used_model,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        usd=usd,
        estimated_cost_usd=usd,
        latency_ms=latency,
        web_search_enabled=True,
    )


class _PageFieldsWrapper(BaseModel):
    fields: list[ExtractedField] = []


def extract_packet(
    pages: list[PageSpan],
    runstore: RunStore | None = None,
    bypass_cache: bool = False,
    runtime_config: RuntimeConfig | None = None,
) -> tuple[list[ExtractedField], dict[str, Any]]:
    """Run Stage 2 extraction across classified pages in Cloud or Local mode."""
    started = time.perf_counter()
    cfg = runtime_config or load_runtime_config()

    if cfg.mode == "local":
        status = check_local_connection(cfg.local_base_url, cfg.local_model)
        if not status.connected or not status.selected_model:
            raise LocalModelNotConnectedError(status)
        active_model = cfg.local_model or status.selected_model
    else:
        gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not gemini_key:
            raise RuntimeError(
                "GEMINI_API_KEY not set — add a key in .env or switch to Air-Gapped Local Mode."
            )
        active_model = cfg.cloud_model or os.environ.get("PREQUAL_MODEL", "gemini-3.1-flash-lite")

    used_model = active_model
    all_extracted: list[ExtractedField] = []
    prompt_tokens = 0
    completion_tokens = 0

    all_core_fields: list[str] = []
    for dt_key, f_list in DOC_TYPE_FIELDS.items():
        if dt_key != "OTHER":
            for fk in f_list:
                if fk not in all_core_fields:
                    all_core_fields.append(fk)

    for page in pages:
        page_types = list(page.doc_types) if getattr(page, "doc_types", None) else [page.doc_type]
        wanted: list[str] = []
        for dt in page_types:
            for fk in DOC_TYPE_FIELDS.get(dt, DOC_TYPE_FIELDS["OTHER"]):
                if fk not in wanted:
                    wanted.append(fk)
        # Fallback for OTHER/unclassified pages or compact mixed-layout packets (<= 8 pages)
        if page_types == ["OTHER"] or (len(pages) <= 8 and len(page_types) > 1):
            for fk in all_core_fields:
                if fk not in wanted:
                    wanted.append(fk)
        cache_doc_type = "+".join(sorted(page_types)) if len(page_types) > 1 else page.doc_type

        if not page.text.strip():
            continue

        if not bypass_cache and runstore is not None and page.sha256:
            cached = runstore.get_cached_extraction(
                page.sha256, page.page_no, cache_doc_type, SCHEMA_VERSION, active_model
            )
            if cached is not None:
                all_extracted.extend(cached)
                continue

        if cfg.mode == "local":
            parsed_wrap, tel = call_structured_llm(
                PDF_EXTRACTION_SYSTEM_PROMPT,
                _build_extraction_prompt(page, wanted),
                _PageFieldsWrapper,
                runtime_config=cfg,
            )
            fields = parsed_wrap.fields
            for f in fields:
                f.doc_id = f.doc_id or page.doc_id
                f.page_no = f.page_no or page.page_no
            prompt_tokens += tel.prompt_tokens
            completion_tokens += tel.completion_tokens
        else:
            candidates = [active_model] + [
                m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest") if m != active_model
            ]
            last_exc: Exception | None = None
            fields = []
            for cand in candidates:
                try:
                    fields, pt, ct = _call_gemini(gemini_key, cand, page, wanted)
                    used_model = cand
                    prompt_tokens += pt
                    completion_tokens += ct
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
            if last_exc is not None:
                raise last_exc

        if runstore is not None and page.sha256:
            runstore.save_cached_extraction(
                page.sha256, page.page_no, cache_doc_type, SCHEMA_VERSION, active_model, fields
            )
        all_extracted.extend(fields)

    if cfg.mode == "local":
        usd = 0.0
    else:
        p_in, p_out = _GEMINI_PRICES.get(used_model, (0.25, 1.50))
        usd = round((prompt_tokens * p_in + completion_tokens * p_out) / 1_000_000, 6)

    meta = {
        "mode": cfg.mode,
        "runtime_mode": cfg.mode,
        "model": used_model,
        "model_name": used_model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "usd": usd,
        "estimated_cost_usd": usd,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "web_search_enabled": cfg.mode == "cloud",
    }
    return all_extracted, meta
