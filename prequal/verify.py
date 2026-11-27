"""Zero-hallucination citation verifier.

A fact is accepted only if (1) its quote is an exact substring of the cited page,
(2) its value appears inside that quote, and (3) its financial year, if any, does too.
Whitespace and Unicode forms are normalised; nothing else is forgiven.
"""
import re

from .models import Document, Fact
from .parsing import squash

MIN_QUOTE = 6


def _contains(haystack: str, needle: str) -> bool:
    """Substring match that refuses to start or end inside a longer word or number."""
    left = r"(?<![A-Za-z0-9])(?<!\d[.,])" if needle[:1].isalnum() else ""
    right = r"(?![A-Za-z0-9])(?![.,]\d)" if needle[-1:].isalnum() else ""
    return re.search(left + re.escape(needle) + right, haystack) is not None


def verify(facts: list[Fact], documents: list[Document]) -> list[Fact]:
    pages = {(d.filename, p.number): squash(p.text) for d in documents for p in d.pages}
    for fact in facts:
        page = pages.get((fact.source_file, fact.page_number))
        quote, value = squash(fact.quote), squash(fact.value_text)
        if page is None:
            note = "Cited file or page does not exist."
        elif len(quote) < MIN_QUOTE:
            note = "Quote is too short to count as evidence."
        elif not _contains(page, quote):
            note = "Quote was not found on the cited page."
        elif not value or not _contains(quote, value):
            note = "Value does not appear inside the quote."
        elif fact.period and squash(fact.period) not in quote:
            note = "Financial year does not appear inside the quote."
        else:
            note = ""
        fact.verified = not note
        fact.verification_note = note
    return facts
