"""Stage 3: Grounding gate (core/verifier.py).

For every extracted field:
  1. Locate: Normalize both sides (NFKC, whitespace collapse, quote/dash
     unification, de-hyphenate line breaks, lowercase). Search claimed page,
     then rest of that document, then whole packet. If found on another page,
     set CORRECTED_PAGE and fix citation. If not found exactly, allow fuzzy
     match (rapidfuzz partial_ratio >= 92) on non-digit characters only.
  2. Value-from-quote: Parse the value out of the quote with typed parsers
     (currency incl. "$2.5M", percent, decimal, dates, license IDs, enums).
     The parsed value must equal the extracted value. Ambiguous dates
     (03/04/2026) follow policy.locale, or fail if unspecified.
  3. Digit-exact: The ordered digit tokens in the quote must equal those in
     the matched source span. Closes the hole where "EMR is 0.96" fuzzy-matches
     "EMR is 0.98" at 95%. On OCR pages, confusable characters (O/0, l/1) are
     treated as failure for critical numeric fields.

On any failure: value=None, VerificationFailure logged, evidence_status=UNVERIFIED.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any

from schemas import (
    Citation,
    EvidenceStatus,
    ExtractedField,
    Fact,
    PageSpan,
    VerificationFailure,
)

try:
    from rapidfuzz.fuzz import partial_ratio as _rf_partial_ratio
    _HAS_RAPIDFUZZ = True
except ImportError:
    _HAS_RAPIDFUZZ = False
    _rf_partial_ratio = None  # type: ignore[assignment]

MIN_QUOTE_LEN = 4
FUZZY_THRESHOLD = 92

_ZERO_WORD_RE = re.compile(
    r"\b(?:zero|none|nil|no\s+active|no\s+pending|no\s+unresolved|no\s+open|no\s+willful|no\s+citations|clean\s+record|n/a|no\s+litigation|no\s+claims)\b|\$0(?:\.00)?\b",
    re.IGNORECASE,
)

_MONEY_SCALES = {
    "k": 1_000.0,
    "thousand": 1_000.0,
    "m": 1_000_000.0,
    "mn": 1_000_000.0,
    "million": 1_000_000.0,
    "b": 1_000_000_000.0,
    "bn": 1_000_000_000.0,
    "billion": 1_000_000_000.0,
}


# ── Text Normalization ─────────────────────────────────────────────────

def normalize_text(text: str) -> str:
    """NFKC, de-hyphenate line breaks, unify quotes/dashes, collapse whitespace, lowercase."""
    t = unicodedata.normalize("NFKC", text)
    # De-hyphenate line breaks: "con-\ntractor" -> "contractor"
    t = re.sub(r"-\s*\r?\n\s*", "", t)
    # Unify curly quotes and dashes
    t = t.replace("\u2018", "'").replace("\u2019", "'")
    t = t.replace("\u201c", '"').replace("\u201d", '"')
    t = re.sub(r"[\u2010-\u2015\u2212]", "-", t)
    t = t.replace("|", " ")
    t = " ".join(t.split()).lower()
    return t


def _strip_digits(text: str) -> str:
    return re.sub(r"\d+", "", text)


def _digit_tokens(text: str) -> list[str]:
    """Ordered digit sequences in text."""
    return re.findall(r"\d+", text)


def _fuzzy_non_digit_ratio(needle: str, haystack: str) -> float:
    n = _strip_digits(needle)
    h = _strip_digits(haystack)
    if not n or not h:
        return 0.0
    if _HAS_RAPIDFUZZ and _rf_partial_ratio is not None:
        return float(_rf_partial_ratio(n, h))
    # Pure-Python fallback: best window SequenceMatcher ratio
    if n in h:
        return 100.0
    len_n = len(n)
    if len_n >= len(h):
        return SequenceMatcher(None, n, h).ratio() * 100.0
    best = 0.0
    step = max(1, len_n // 4)
    for i in range(0, len(h) - len_n + 1, step):
        window = h[i : i + len_n]
        r = SequenceMatcher(None, n, window).ratio() * 100.0
        if r > best:
            best = r
            if best >= 99.0:
                break
    return best


def _extract_matching_window(norm_quote: str, norm_page: str) -> str | None:
    """Return the matched substring on norm_page if found exactly or via non-digit fuzzy match."""
    if len(norm_quote) < MIN_QUOTE_LEN:
        return None
    idx = norm_page.find(norm_quote)
    if idx != -1:
        return norm_page[idx : idx + len(norm_quote)]

    # Fuzzy match on non-digit characters, then check digit-token equality
    score = _fuzzy_non_digit_ratio(norm_quote, norm_page)
    if score < FUZZY_THRESHOLD:
        return None

    # Find best alignment window on norm_page
    q_len = len(norm_quote)
    best_idx = 0
    best_r = 0.0
    for i in range(0, max(1, len(norm_page) - q_len + 1)):
        win = norm_page[i : i + q_len + 4]
        r = SequenceMatcher(None, norm_quote, win).ratio()
        if r > best_r:
            best_r = r
            best_idx = i
    matched = norm_page[best_idx : best_idx + q_len + 4]
    return matched if best_r >= 0.75 else None


def _digits_match(quote: str, matched_span: str) -> bool:
    """Ordered digit tokens in quote must equal those in matched_span."""
    q_digits = _digit_tokens(quote)
    s_digits = _digit_tokens(matched_span)
    if not q_digits:
        return True
    # Exact sequence match or contiguous subsequence match
    if q_digits == s_digits:
        return True
    n = len(q_digits)
    for i in range(len(s_digits) - n + 1):
        if s_digits[i : i + n] == q_digits:
            return True
    return False


def _has_ocr_confusable(quote: str) -> bool:
    """Detect O/0 or l/1 confusable characters adjacent to digits in OCR text."""
    return bool(re.search(r"(?:\d[OlI]|[OlI]\d)", quote))


# ── Typed Value-from-Quote Parsers ─────────────────────────────────────

def parse_currency(text: str) -> float | None:
    t = normalize_text(text)
    matches = re.findall(
        r"(?:\$|usd\s*\$?\s*)([\d,]+(?:\.\d+)?)\s*(million|mn|m|billion|bn|b|thousand|k)?\b",
        t,
    )
    if not matches:
        # Also allow bare numbers with explicit scale word
        matches = re.findall(
            r"\b([\d,]+(?:\.\d+)?)\s*(million|mn|billion|bn|thousand|k)\b",
            t,
        )
    if not matches:
        # Clean numeric string (e.g. "2000000", "2,000,000", "2000000.00")
        m_plain = re.fullmatch(r"(?:usd\s*)?\$?\s*([\d,]+(?:\.\d+)?)", t)
        if m_plain:
            try:
                return float(m_plain.group(1).replace(",", ""))
            except ValueError:
                return None
        return None
    vals = []
    for num_str, scale in matches:
        try:
            v = float(num_str.replace(",", "")) * _MONEY_SCALES.get(scale, 1.0)
            vals.append(v)
        except ValueError:
            continue
    return vals[0] if len(vals) == 1 else (vals[-1] if vals else None)


def parse_all_currencies(text: str) -> list[float]:
    t = normalize_text(text)
    out: list[float] = []
    for num_str, scale in re.findall(
        r"\$?\s*([\d,]+(?:\.\d+)?)\s*(million|mn|m|billion|bn|b|thousand|k)?\b",
        t,
    ):
        if "$" not in t and not scale:
            continue
        try:
            out.append(float(num_str.replace(",", "")) * _MONEY_SCALES.get(scale, 1.0))
        except ValueError:
            pass
    return out


def parse_decimal(text: str) -> float | None:
    t = normalize_text(text)
    nums = re.findall(r"-?\d+(?:\.\d+)?", t)
    if len(nums) == 1:
        return float(nums[0])
    return None


def parse_all_dates_with_locale(text: str, locale: str = "US") -> tuple[list[date], list[str]]:
    """Parse all date occurrences in text respecting locale.

    Returns (list_of_dates, list_of_errors).
    """
    t = " ".join(text.strip().split())
    dates: list[date] = []
    errors: list[str] = []
    matched_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= ms or s >= me) for ms, me in matched_spans)

    # ISO YYYY-MM-DD (unambiguous; tolerates line-wrap spaces around hyphens like "2024- 07-01")
    for m_iso in re.finditer(r"\b(\d{4})\s*-\s*(\d{2})\s*-\s*(\d{2})\b", t):
        try:
            iso_val = f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
            d = datetime.strptime(iso_val, "%Y-%m-%d").date()
            if d not in dates:
                dates.append(d)
            matched_spans.append(m_iso.span())
        except ValueError:
            errors.append("invalid_iso_date")

    # Month name formats (unambiguous, e.g. "September 1, 2027", "Sep. 1, 2027", "01 Sep 2027")
    for pat, fmts in [
        (r"\b([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})\b", ("%B %d %Y", "%b %d %Y")),
        (r"\b(\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4})\b", ("%d %B %Y", "%d %b %Y")),
    ]:
        for m in re.finditer(pat, t):
            if _overlaps(*m.span()):
                continue
            raw = m.group(1).replace(",", "").replace(".", "")
            for f in fmts:
                try:
                    d = datetime.strptime(raw, f).date()
                    if d not in dates:
                        dates.append(d)
                    matched_spans.append(m.span())
                    break
                except ValueError:
                    continue

    # Slash / dash numeric dates: AA/BB/YYYY
    for m_num in re.finditer(r"\b(\d{1,2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{4})\b", t):
        if _overlaps(*m_num.span()):
            continue
        a, b, y = int(m_num.group(1)), int(m_num.group(2)), int(m_num.group(3))
        if a > 12 and b <= 12:
            try:
                d = date(y, b, a)
                if d not in dates:
                    dates.append(d)
            except ValueError:
                errors.append("invalid_date")
        elif b > 12 and a <= 12:
            try:
                d = date(y, a, b)
                if d not in dates:
                    dates.append(d)
            except ValueError:
                errors.append("invalid_date")
        elif a <= 12 and b <= 12 and a != b:
            if locale == "US":
                d = date(y, a, b)
                if d not in dates:
                    dates.append(d)
            elif locale == "INTL":
                d = date(y, b, a)
                if d not in dates:
                    dates.append(d)
            else:
                errors.append("ambiguous_date_locale_unspecified")
        elif a == b and a <= 12:
            d = date(y, a, b)
            if d not in dates:
                dates.append(d)

    if not dates and not errors:
        errors.append("no_date_found")
    return dates, errors


def parse_date_with_locale(text: str, locale: str = "US") -> tuple[date | None, str]:
    """Parse a date string respecting locale.

    Returns (date_obj, error_reason).
    Ambiguous numeric dates like 03/04/2026:
      - locale == "US" -> MM/DD/YYYY (March 4, 2026)
      - locale == "INTL" -> DD/MM/YYYY (April 3, 2026)
      - locale == "AUTO" -> ambiguous, return (None, "ambiguous_date_locale_unspecified")
    """
    dates, errors = parse_all_dates_with_locale(text, locale)
    if dates:
        return dates[0], ""
    return None, (errors[0] if errors else "no_date_found")


def _expanded_row_contexts(norm_quote: str, page: PageSpan) -> list[str]:
    """Return local context windows (full matched line + next 2 lines) for ALL occurrences on page."""
    text = page.text or ""
    if not text:
        return []
    lines = text.splitlines()
    first_line_q = normalize_text(norm_quote.splitlines()[0]) if "\n" in norm_quote else norm_quote
    contexts: list[str] = []
    for idx, ln in enumerate(lines):
        n_ln = normalize_text(ln)
        if not n_ln:
            continue
        if (
            norm_quote in n_ln
            or (first_line_q and len(first_line_q) >= MIN_QUOTE_LEN and first_line_q in n_ln)
            or _fuzzy_non_digit_ratio(norm_quote, n_ln) >= FUZZY_THRESHOLD
        ):
            tail = "\n".join(lines[idx + 1 : idx + 3])[:220]
            combined = ln + ("\n" + tail if tail else "")
            contexts.append(combined)
    return contexts


def _expanded_row_context(norm_quote: str, page: PageSpan) -> str:
    """Build a strictly local context window (full matched line + next line, capped at +180 chars)."""
    ctxs = _expanded_row_contexts(norm_quote, page)
    return ctxs[0][:360] if ctxs else ""


_DATE_KEYWORD_RE = re.compile(
    r"\b(?:issue|issued|expir\w*|valid|through|term|date|dated|letter|effective)\b",
    re.IGNORECASE,
)


def _date_grounded_on_page(ev_date: date, page: PageSpan, locale: str = "US") -> bool:
    """Return True if ev_date appears literally on page within 140 chars of a date keyword."""
    text = page.text or ""
    if not text:
        return False
    t_norm = " ".join(text.split())
    candidates: list[tuple[int, int, date]] = []
    for m in re.finditer(r"\b(\d{4})\s*-\s*(\d{2})\s*-\s*(\d{2})\b", t_norm):
        try:
            d = datetime.strptime(f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "%Y-%m-%d").date()
            candidates.append((m.start(), m.end(), d))
        except ValueError:
            pass
    for pat, fmts in [
        (r"\b([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})\b", ("%B %d %Y", "%b %d %Y")),
        (r"\b(\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4})\b", ("%d %B %Y", "%d %b %Y")),
    ]:
        for m in re.finditer(pat, t_norm):
            raw = m.group(1).replace(",", "").replace(".", "")
            for f in fmts:
                try:
                    d = datetime.strptime(raw, f).date()
                    candidates.append((m.start(), m.end(), d))
                    break
                except ValueError:
                    continue
    for m in re.finditer(r"\b(\d{1,2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{4})\b", t_norm):
        parsed, _ = parse_all_dates_with_locale(m.group(0), locale)
        for d in parsed:
            candidates.append((m.start(), m.end(), d))

    for s, e, d in candidates:
        if d == ev_date:
            win = t_norm[max(0, s - 140) : min(len(t_norm), e + 140)]
            if _DATE_KEYWORD_RE.search(win):
                return True
    return False


def _count_verified_project_rows(quote: str) -> list[int]:
    """Deterministically count distinct project rows or currency entries in a verified quote."""
    counts: list[int] = []
    header_kw = re.compile(r"\b(?:project\s*name|client|contract\s*value|owner|location|scope)\b", re.I)
    sep_row = re.compile(r"^\|\s*[-:\s|]+\|\s*$")

    table_rows = 0
    for ln in quote.splitlines():
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and not sep_row.match(s):
            # Exclude pure header rows (contains header keywords and no currency/$ amount)
            if header_kw.search(s) and "$" not in s:
                continue
            table_rows += 1
    if table_rows > 0:
        counts.append(table_rows)

    currency_hits = re.findall(
        r"\$\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:k|m|mn|b|bn|million|thousand|billion))?\b",
        quote,
        re.IGNORECASE,
    )
    if currency_hits:
        counts.append(len(currency_hits))
    return counts


def _values_match(
    field_name: str,
    extracted_value: Any,
    quote: str,
    locale: str = "US",
    row_context: str = "",
) -> tuple[bool, Any, str]:
    """Check that extracted_value can be parsed from quote (or local row_context) and equals it.

    Returns (ok, canonical_value, failure_reason).
    """
    if extracted_value is None or str(extracted_value).strip() == "":
        return False, None, "empty_extracted_value"

    nq = normalize_text(quote)
    nrc = normalize_text(row_context) if row_context else ""
    combined_norm = f"{nq} {nrc}".strip() if nrc else nq

    # 0. Boolean fields (e.g., additional_insured_present, waiver_of_subrogation_present)
    if isinstance(extracted_value, bool) or field_name.endswith("_present"):
        ev_bool = extracted_value if isinstance(extracted_value, bool) else str(extracted_value).strip().lower() in ("true", "yes", "1")
        has_neg = bool(re.search(r"\b(not\s+included|omitted|none|excluded|no\s+additional|no\s+waiver)\b", nq))
        _ai_terms = (
            "additional insured",
            "add'l insured",
            "addl insured",
            "additional insd",
            "cg 20 10",
            "cg 20 37",
            "blanket ai",
        )
        if "additional_insured" in field_name and not any(term in combined_norm for term in _ai_terms):
            return False, None, "additional_insured_not_in_quote"
        if "waiver_of_subrogation" in field_name and "waiver of subrogation" not in combined_norm:
            return False, None, "waiver_of_subrogation_not_in_quote"
        if ev_bool is (not has_neg):
            return True, ev_bool, ""
        return False, None, f"boolean_polarity_mismatch: extracted={ev_bool}, quote='{quote}'"

    val_str = str(extracted_value).strip()
    nv = normalize_text(val_str)

    # 1. Currency fields
    if field_name.endswith("_usd") or "limit" in field_name or "amount" in field_name or "capital" in field_name:
        try:
            ev_num = float(val_str) if isinstance(extracted_value, (int, float)) else parse_currency(val_str)
        except (ValueError, TypeError):
            ev_num = parse_currency(val_str)
        if ev_num is None:
            return False, None, "unparseable_currency_value"
        q_nums = parse_all_currencies(quote)
        if not q_nums:
            # Check if bare number in quote matches
            for m in re.findall(r"[\d,]+(?:\.\d+)?", nq):
                try:
                    q_nums.append(float(m.replace(",", "")))
                except ValueError:
                    pass
        if any(abs(qn - ev_num) <= max(1.0, ev_num * 0.001) for qn in q_nums):
            return True, ev_num, ""
        if row_context:
            rc_nums = parse_all_currencies(row_context)
            if any(abs(qn - ev_num) <= max(1.0, ev_num * 0.001) for qn in rc_nums):
                return True, ev_num, ""
        return False, None, f"currency_mismatch: extracted={ev_num}, quote_vals={q_nums}"

    # 2. Date fields
    if "date" in field_name or "expiry" in field_name or "period" in field_name:
        ev_date, err1 = parse_date_with_locale(val_str, locale)
        q_dates, q_errs = parse_all_dates_with_locale(quote, locale)
        if "ambiguous_date_locale_unspecified" in q_errs and (ev_date is None or ev_date not in q_dates):
            return False, None, "ambiguous_date_locale_unspecified"
        if ev_date is not None and ev_date in q_dates:
            return True, ev_date.isoformat(), ""
        if ev_date is not None and row_context:
            rc_dates, rc_errs = parse_all_dates_with_locale(row_context, locale)
            if "ambiguous_date_locale_unspecified" in rc_errs and ev_date not in rc_dates:
                return False, None, "ambiguous_date_locale_unspecified"
            if ev_date in rc_dates:
                return True, ev_date.isoformat(), ""
            if rc_dates:
                q_dates = rc_dates
        if ev_date is not None and q_dates:
            return False, None, f"date_mismatch: {ev_date} not in {[d.isoformat() for d in q_dates]}"
        if nv in nq:
            return True, val_str, ""
        return False, None, err1 or (q_errs[0] if q_errs else "date_not_in_quote")

    # 3. Numeric / rate / count fields
    if any(k in field_name for k in ("emr", "trir", "dart", "hours", "cases", "count", "projects_count")):
        try:
            ev_num = float(val_str)
        except ValueError:
            ev_num = parse_decimal(val_str)
        if ev_num is None:
            return False, None, "unparseable_numeric"
        q_nums = [float(x.replace(",", "")) for x in re.findall(r"-?\d[\d,]*(?:\.\d+)?", nq)]
        if any(abs(qn - ev_num) <= 1e-4 for qn in q_nums):
            return True, ev_num, ""
        if field_name == "experience.comparable_projects_count" and ev_num >= 1 and ev_num == int(ev_num):
            if int(ev_num) in _count_verified_project_rows(quote):
                return True, ev_num, ""
        if ev_num == 0.0 and not q_nums and _ZERO_WORD_RE.search(nq):
            return True, 0.0, ""
        return False, None, f"numeric_mismatch: extracted={ev_num}, quote_nums={q_nums}"

    # 4. String / enum / ID fields: extracted value must appear in normalized quote
    if nv in ("0", "0.0", "0.00"):
        if re.search(r"\b0+(?:\.0+)?\b", nq) or _ZERO_WORD_RE.search(nq):
            return True, val_str, ""
    if nv in nq:
        return True, val_str, ""
    # Strip punctuation for ID comparison (e.g. CA-EC-1048273)
    alnum_v = re.sub(r"[^a-z0-9]", "", nv)
    alnum_q = re.sub(r"[^a-z0-9]", "", nq)
    if len(alnum_v) >= 2 and alnum_v in alnum_q:
        return True, val_str, ""
    return False, None, f"value_not_in_quote: '{val_str}'"


def _find_bbox(quote: str, page: PageSpan) -> list[float]:
    """Find approximate bounding box on page.spans matching the quote."""
    if not page.spans:
        return []
    nq = normalize_text(quote)
    for sp in page.spans:
        if sp.is_hidden:
            continue
        ns = normalize_text(sp.text)
        if ns and (ns in nq or nq in ns):
            return sp.bbox
    return []


# ── Main Grounding Gate ────────────────────────────────────────────────

_CRITICAL_NUMERIC_PREFIXES = ("safety.", "bond.", "insurance.", "financial.")


def verify_extracted_fields(
    extracted: list[ExtractedField],
    pages: list[PageSpan],
    locale: str = "US",
) -> tuple[list[Fact], list[VerificationFailure]]:
    """Run Stage 3 grounding gate on all Stage 2 extracted fields.

    Returns (facts, verification_failures).
    """
    facts: list[Fact] = []
    failures: list[VerificationFailure] = []

    # Index pages by (doc_id, page_no) and list all pages for cross-page search
    page_by_key: dict[tuple[str, int], PageSpan] = {
        (p.doc_id, p.page_no): p for p in pages
    }
    pages_by_doc: dict[str, list[PageSpan]] = {}
    for p in pages:
        pages_by_doc.setdefault(p.doc_id, []).append(p)

    for ef in extracted:
        if ef.not_found or ef.value is None:
            facts.append(Fact(
                key=ef.field,
                value=None,
                evidence_status="MISSING",
                source="PDF",
                citations=[],
                confidence=0.0,
                llm_confidence=ef.llm_confidence,
            ))
            continue

        quote = ef.quote or ""
        norm_q = normalize_text(quote)
        if len(norm_q) < MIN_QUOTE_LEN:
            failures.append(VerificationFailure(
                field=ef.field,
                doc_id=ef.doc_id,
                claimed_page=ef.page_no,
                claimed_value=ef.value,
                claimed_quote=quote,
                reason="quote_too_short",
            ))
            facts.append(Fact(
                key=ef.field,
                value=None,
                evidence_status="UNVERIFIED",
                source="PDF",
                llm_confidence=ef.llm_confidence,
            ))
            continue

        # 1. Locate: claimed page -> rest of doc -> whole packet
        matched_page: PageSpan | None = None
        matched_span_text: str | None = None
        status: EvidenceStatus = "VERIFIED"

        claimed = page_by_key.get((ef.doc_id, ef.page_no))
        if claimed:
            m = _extract_matching_window(norm_q, normalize_text(claimed.text))
            if m is not None:
                matched_page = claimed
                matched_span_text = m

        if matched_page is None:
            # Search rest of that document
            for p in pages_by_doc.get(ef.doc_id, []):
                if p.page_no == ef.page_no:
                    continue
                m = _extract_matching_window(norm_q, normalize_text(p.text))
                if m is not None:
                    matched_page = p
                    matched_span_text = m
                    status = "CORRECTED_PAGE"
                    break

        if matched_page is None:
            # Search whole packet
            for p in pages:
                if p.doc_id == ef.doc_id:
                    continue
                m = _extract_matching_window(norm_q, normalize_text(p.text))
                if m is not None:
                    matched_page = p
                    matched_span_text = m
                    status = "CORRECTED_PAGE"
                    break

        if matched_page is None or matched_span_text is None:
            failures.append(VerificationFailure(
                field=ef.field,
                doc_id=ef.doc_id,
                claimed_page=ef.page_no,
                claimed_value=ef.value,
                claimed_quote=quote,
                reason="quote_not_found_in_packet",
            ))
            facts.append(Fact(
                key=ef.field,
                value=None,
                evidence_status="UNVERIFIED",
                source="PDF",
                llm_confidence=ef.llm_confidence,
            ))
            continue

        # 3. Digit-exact check
        if not _digits_match(norm_q, matched_span_text):
            failures.append(VerificationFailure(
                field=ef.field,
                doc_id=matched_page.doc_id,
                claimed_page=matched_page.page_no,
                claimed_value=ef.value,
                claimed_quote=quote,
                reason="digit_mismatch_between_quote_and_source",
            ))
            facts.append(Fact(
                key=ef.field,
                value=None,
                evidence_status="UNVERIFIED",
                source="PDF",
                llm_confidence=ef.llm_confidence,
            ))
            continue

        # OCR confusable check for critical numeric fields
        if matched_page.is_ocr and ef.field.startswith(_CRITICAL_NUMERIC_PREFIXES):
            if _has_ocr_confusable(quote):
                failures.append(VerificationFailure(
                    field=ef.field,
                    doc_id=matched_page.doc_id,
                    claimed_page=matched_page.page_no,
                    claimed_value=ef.value,
                    claimed_quote=quote,
                    reason="ocr_confusable_character_in_critical_numeric_field",
                ))
                facts.append(Fact(
                    key=ef.field,
                    value=None,
                    evidence_status="UNVERIFIED",
                    source="PDF",
                    is_ocr=True,
                    ocr_conf=matched_page.ocr_conf,
                    llm_confidence=ef.llm_confidence,
                ))
                continue

        # 2. Value-from-quote check (with multi-occurrence local row context & page-grounded date fallback)
        row_ctxs = _expanded_row_contexts(norm_q, matched_page)
        row_ctx = row_ctxs[0] if row_ctxs else ""
        ok_val, canonical_val, val_err = _values_match(
            ef.field, ef.value, quote, locale=locale, row_context=row_ctx
        )
        if not ok_val and len(row_ctxs) > 1:
            for alt_ctx in row_ctxs[1:]:
                ok_alt, can_alt, err_alt = _values_match(
                    ef.field, ef.value, quote, locale=locale, row_context=alt_ctx
                )
                if ok_alt:
                    ok_val, canonical_val, val_err = True, can_alt, ""
                    break
        if not ok_val and ("date" in ef.field or "expiry" in ef.field or "period" in ef.field):
            ev_d, _ = parse_date_with_locale(str(ef.value), locale)
            if ev_d is not None and _date_grounded_on_page(ev_d, matched_page, locale=locale):
                ok_val, canonical_val, val_err = True, ev_d.isoformat(), ""
        if not ok_val:
            failures.append(VerificationFailure(
                field=ef.field,
                doc_id=matched_page.doc_id,
                claimed_page=matched_page.page_no,
                claimed_value=ef.value,
                claimed_quote=quote,
                reason=val_err,
            ))
            facts.append(Fact(
                key=ef.field,
                value=None,
                evidence_status="UNVERIFIED",
                source="PDF",
                is_ocr=matched_page.is_ocr,
                ocr_conf=matched_page.ocr_conf,
                llm_confidence=ef.llm_confidence,
            ))
            continue

        bbox = _find_bbox(quote, matched_page)
        cite = Citation(
            source="PDF",
            doc_id=matched_page.doc_id,
            filename=matched_page.filename,
            page_no=matched_page.page_no,
            quote=quote,
            bbox=bbox,
            evidence_status=status,
        )
        facts.append(Fact(
            key=ef.field,
            value=canonical_val,
            evidence_status=status,
            source="PDF",
            citations=[cite],
            llm_confidence=ef.llm_confidence,
            is_ocr=matched_page.is_ocr,
            ocr_conf=matched_page.ocr_conf,
        ))

    return facts, failures
