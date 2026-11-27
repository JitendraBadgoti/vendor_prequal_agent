"""Deterministic parsers. Models only copy text; all numbers and dates are read here."""
import re
import unicodedata
from datetime import date, datetime

_DATE_PATTERNS = (
    (r"\b\d{4}-\d{2}-\d{2}\b", ("%Y-%m-%d",)),
    (r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{4}\b", ("%d-%m-%Y",)),  # Indian day-first order
    (r"\b\d{1,2}[\s-](?:[A-Za-z]{3,9})[\s,-]+\d{4}\b", ("%d %B %Y", "%d %b %Y")),
    (r"\b[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}\b", ("%B %d %Y", "%b %d %Y")),
)


def squash(text: str) -> str:
    """Normalise Unicode and whitespace so line wraps do not break exact matching."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def parse_date(text: str) -> date | None:
    found: set[date] = set()
    for pattern, formats in _DATE_PATTERNS:
        for raw in re.findall(pattern, text):
            cleaned = raw
            if formats[0] == "%d-%m-%Y":
                cleaned = re.sub(r"[/.]", "-", raw)
            elif formats[0] != "%Y-%m-%d":
                cleaned = " ".join(re.sub(r"[,-]", " ", raw).split())
            for fmt in formats:
                try:
                    found.add(datetime.strptime(cleaned, fmt).date())
                    break
                except ValueError:
                    continue
    # Two different dates in one value is ambiguous: refuse to guess.
    return found.pop() if len(found) == 1 else None


_SCALES = {
    "crore": 1e7, "crores": 1e7, "cr": 1e7,
    "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5,
    "million": 1e6, "mn": 1e6,
    "billion": 1e9, "bn": 1e9,
}
_NUMBER = r"\(?-?\s?\d+(?:,\d+)*(?:\.\d+)?\)?"


def parse_money(text: str) -> float | None:
    """INR amount from text such as 'INR 182.40 Crore' or '(INR 4.5 Cr)'. Other currencies -> None."""
    t = squash(text)
    if re.search(r"(\$|€|£|\bUSD\b|\bEUR\b|\bGBP\b|\bAED\b)", t, re.I):
        return None
    negative = bool(re.match(r"^\s*(-|\()", t)) or "(-)" in t
    body = re.sub(r"(₹|\bINR\b|\bRs\.?)", " ", t, flags=re.I).replace("(-)", " ")
    matches = list(re.finditer(rf"({_NUMBER})\s*([A-Za-z]+)?", body))
    if len(matches) != 1:
        return None
    raw, unit = matches[0].group(1), (matches[0].group(2) or "").lower()
    if raw.startswith("-") or (raw.startswith("(") and raw.endswith(")")):
        negative = True
    value = float(re.sub(r"[(),\s-]", "", raw))
    # A small bare number usually means the unit sits in a table header. Refuse to guess it.
    if unit not in _SCALES and 0 < value < 100_000:
        return None
    value *= _SCALES.get(unit, 1.0)
    return -value if negative else value


def parse_ratio(text: str) -> float | None:
    numbers = re.findall(r"-?\d+(?:\.\d+)?", text)
    return float(numbers[0]) if len(numbers) == 1 else None


def normalise_year(text: str) -> str | None:
    """'FY 2023-2024', 'FY23-24' and 'FY2023-24' all become 'FY2023-24'."""
    m = re.search(r"(?:FY\s*)?(\d{4}|\d{2})\s*[-–/]\s*(\d{4}|\d{2})\b", text, re.I)
    if not m:
        return None
    start, end = m.group(1), m.group(2)
    start = int(start) if len(start) == 4 else 2000 + int(start)
    if (start + 1) % 100 != int(end) % 100:
        return None
    return f"FY{start}-{(start + 1) % 100:02d}"


_SUFFIXES = {
    "pvt": "private", "ltd": "limited", "co": "company", "corp": "corporation",
    "&": "and", "m/s": "",
}


def normalise_entity(name: str) -> str:
    """Compare legal names without being fooled by 'Pvt. Ltd.' vs 'Private Limited'."""
    t = squash(name).lower()
    t = re.sub(r"\bm/s\.?\s*", "", t)
    t = re.sub(r"\(\s*p\s*\)|\(\s*pvt\.?\s*\)", " private ", t)
    t = t.replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return " ".join(_SUFFIXES.get(word, word) for word in t.split())


def normalise_id(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def inr(value: float) -> str:
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1e7:
        return f"{sign}INR {value / 1e7:,.2f} Cr"
    if value >= 1e5:
        return f"{sign}INR {value / 1e5:,.2f} L"
    return f"{sign}INR {value:,.0f}"
