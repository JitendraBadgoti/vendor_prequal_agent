"""Offline extractor: label patterns and keyword clauses, no model and no cost.

It is tuned to the layouts of the bundled synthetic packets (plus common label
synonyms). For real vendor paperwork use the Claude extractor (extract_llm.py).
"""
import re

from .models import Document, Fact

# (field, applicable document types, label regex). The value is whatever follows the label.
LABELS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("license.entity_name", ("license",), r"(?:Name of (?:the )?Contractor|Registered Name|Licensee)"),
    ("license.license_no", ("license",), r"Licen[cs]e (?:No\.?|Number)"),
    ("license.contractor_class", ("license",), r"Contractor Class"),
    ("license.valid_until", ("license",), r"(?:Valid (?:Until|Up ?to|Till)|Date of Expiry)"),
    ("license.status", ("license",), r"(?:Licen[cs]e|Registration) Status"),
    ("license.scope", ("license",), r"(?:Scope of (?:Work|Licen[cs]e)|Authorised Scope)"),
    ("insurance.entity_name", ("insurance",), r"(?:Name of (?:the )?Insured|Insured Party)"),
    ("insurance.valid_until", ("insurance",), r"(?:Policy Expiry Date|Policy Valid Until|Expiry of Cover)"),
    ("insurance.gl_limit", ("insurance",), r"(?:General Liability Limit|Limit of Liability)"),
    ("safety.entity_name", ("safety",), r"(?:Organisation Audited|Name of Organisation)"),
    ("safety.emr", ("safety",), r"(?:Experience Modification Rate(?: \(EMR\))?|EMR)"),
    ("safety.trir", ("safety",), r"(?:Total Recordable Incident Rate(?: \(TRIR\))?|TRIR)"),
    ("safety.audit_date", ("safety",), r"(?:Date of Audit|Audit Date)"),
    ("safety.iso45001_valid_until", ("safety",), r"ISO 45001(?::2018)? Certificate Valid Until"),
    ("financial.entity_name", ("financial",), r"(?:Name of (?:the )?Company|Company Name)"),
    ("solvency.entity_name", ("solvency",), r"(?:Name of Account Holder|Account Holder)"),
    ("solvency.amount", ("solvency",), r"(?:Solvency Amount|Certified Solvent Up ?to)"),
    ("solvency.issue_date", ("solvency",), r"Date of Issue"),
    ("legal.entity_name", ("legal",), r"(?:Name of (?:the )?Deponent Firm|Declarant Firm)"),
)

YEARLY = (
    ("financial.turnover", r"(?:Annual Turnover|Revenue from Operations)"),
    ("financial.current_assets", r"(?:Total )?Current Assets"),
    ("financial.current_liabilities", r"(?:Total )?Current Liabilities"),
    ("financial.total_debt", r"Total (?:Debt|Borrowings)"),
    ("financial.net_worth", r"(?:Net Worth|Total Equity)"),
    ("financial.audit_status", r"Audit Status"),
)
_YEAR = r"FY\s?\d{2,4}\s?[-–]\s?\d{2,4}"


def _fact(doc: Document, page: int, field: str, value: str, quote: str, **extra) -> Fact:
    return Fact(field=field, value_text=value.strip(), quote=quote.strip(),
                source_file=doc.filename, page_number=page, **extra)


def _sentences(text: str) -> list[str]:
    """Split flowing clause text without breaking after 'No.', 'Rs.' or 'Pvt.'.

    Headings (numbered, or short unpunctuated lines) end a block so they never join a clause.
    """
    blocks: list[list[str]] = [[]]
    for line in text.split("\n"):
        line = line.strip()
        if re.match(r"\d+\.\s+[A-Z][^.:]*$", line) or (len(line) < 40 and not re.search(r"[.:,]", line)
                                                    and re.match(r"[A-Z][a-z]+(?: [a-z]+)*$", line)):
            blocks.append([])
        elif line:
            blocks[-1].append(line)
    boundary = r"(?<=[a-z0-9\)]\.)(?<!No\.)(?<!Rs\.)(?<!Pvt\.)(?<!Ltd\.)\s+(?=[A-Z0-9])"
    return [s for block in blocks if block for s in re.split(boundary, " ".join(" ".join(block).split()))]


def classify_clause(field: str, sentence: str) -> str:
    """Keyword reading of one legal or safety clause.

    "none" needs a negation attached to the subject itself, so that "was issued and has
    not been lifted" is never read as clean.
    """
    s = sentence.lower()

    def has(pattern: str) -> bool:
        return re.search(pattern, s) is not None

    ended = has(r"\b(?:lifted|revoked|expired|closed out)\b") and not has(r"\bnot (?:yet )?(?:been )?(?:lifted|revoked|expired|closed)")
    if field == "safety.stop_work":
        if has(r"\b(?:no|nil|never)\b[^.;]{0,40}stop[- ]work|stop[- ]work[^.;]{0,30}\b(?:never|not)(?: been)? (?:issued|served)"
               r"|\b(?:not|never) (?:been )?(?:issued|served|received|subject to)[^.;]{0,30}stop[- ]work"):
            return "none"
        return "past" if ended else "active"
    if field == "legal.debarment":
        if has(r"\b(?:has been|have been|is|are|stands|currently) (?:currently )?(?:debarred|blacklisted)"):
            return "past" if ended else "active"
        if ended:
            return "past"
        return "none" if has(r"\b(?:no|not|never|neither|nil)\b[^.;]{0,60}(?:debar|blacklist)") else "unclear"
    if field == "legal.fraud_judgment":
        if has(r"\b(?:convicted|held guilty)\b") and not has(r"\b(?:not|never) (?:been )?(?:convicted|held guilty)"):
            return "active"
        return "none" if has(r"\b(?:no|not|never|neither|nil)\b[^;]{0,80}fraud") else "unclear"
    if field == "legal.tax_default":
        return "none" if has(r"\b(?:no|nil|never)\b[^.;]{0,40}(?:tax|default|dues)|\bnot (?:in )?default") else "active"
    if field == "legal.verification":
        if has(r"self[- ]declar|\bnot (?:been )?(?:notari[sz]ed|verified|sworn)"):
            return "self_declared"
        return "verified" if has(r"notari[sz]ed|sworn before|verified by") else "unclear"
    return ""


CLAUSES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("safety.stop_work", ("safety",), r"stop[- ]work"),
    ("legal.debarment", ("legal",), r"debar|blacklist"),
    ("legal.fraud_judgment", ("legal",), r"fraud"),
    ("legal.tax_default", ("legal",), r"tax (?:default|dues|demand)|default in (?:the )?payment of .*tax"),
    ("legal.verification", ("legal",), r"notari[sz]|self[- ]declar|sworn before"),
)


def extract(documents: list[Document]) -> list[Fact]:
    facts: list[Fact] = []
    for doc in documents:
        csv_file = doc.filename.lower().endswith(".csv")
        for page in doc.pages:
            for line in page.text.split("\n"):
                line = line.strip()
                for field, types, label in LABELS:
                    if doc.doc_type in types:
                        m = re.match(rf"^{label}\s*[:|]\s*(.+)$", line, re.I)
                        if m:
                            facts.append(_fact(doc, page.number, field, m.group(1).strip(), line))
                # GSTIN and CIN appear on several documents and are reconciled across them.
                for field, label in (("gstin", "GSTIN"), ("cin", "CIN")):
                    m = re.search(rf"\b{label}\s*[:|]\s*([A-Z0-9]{{8,25}})", line)
                    if m and doc.doc_type != "unknown":
                        facts.append(_fact(doc, page.number, f"{doc.doc_type}.{field}", m.group(1), m.group(0)))
                if doc.doc_type == "financial":
                    for field, label in YEARLY:
                        pattern = (rf"^{label}\s*\|\s*({_YEAR})\s*\|\s*(.+)$" if csv_file
                                   else rf"^{label}\s+({_YEAR})\s*:\s*(.+)$")
                        m = re.match(pattern, line, re.I)
                        if m:
                            facts.append(_fact(doc, page.number, field, m.group(2), line,
                                               period=m.group(1)))
            for sentence in _sentences(page.text):
                for field, types, trigger in CLAUSES:
                    if doc.doc_type in types and re.search(trigger, sentence, re.I) and sentence.endswith("."):
                        facts.append(_fact(doc, page.number, field, sentence, sentence,
                                           classification=classify_clause(field, sentence), confidence=0.85))
                if doc.doc_type == "legal":
                    if re.search(r"arbitration", sentence, re.I):
                        amount = re.search(r"(?:INR|Rs\.?|₹)\s?[\d,]+(?:\.\d+)?(?:\s?(?:Crores?|Cr|Lakhs?))?", sentence)
                        if amount:
                            closed = (re.search(r"\b(settled|disposed|withdrawn|concluded|closed)\b", sentence, re.I)
                                      and not re.search(r"\b(not|pending|ongoing)\b", sentence, re.I))
                            facts.append(_fact(doc, page.number, "legal.arbitration_claim", amount.group(0), sentence,
                                               classification="closed" if closed else "ongoing", confidence=0.85))
                        elif re.search(r"\b(no|nil|none)\b", sentence, re.I):
                            facts.append(_fact(doc, page.number, "legal.arbitration_claim", sentence,
                                               sentence, classification="none", confidence=0.85))
    return facts
