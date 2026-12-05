"""Stage 4a: Registry Adapter interface & name-matching helpers (core/registry/base.py)."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from difflib import SequenceMatcher
from typing import Any, Literal

from schemas import RegistryResult

try:
    from rapidfuzz.fuzz import token_set_ratio as _rf_token_set_ratio
except ImportError:
    _rf_token_set_ratio = None  # type: ignore[assignment]

_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation",
    "co", "company", "lp", "llp", "plc", "pllc", "pc", "gmbh",
}


def normalize_legal_name(name: str) -> str:
    t = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower())
    words = [w for w in t.split() if w not in _SUFFIXES]
    return " ".join(words)


def fuzzy_name_match(name_a: str, name_b: str, threshold: float = 90.0) -> bool:
    na = normalize_legal_name(name_a)
    nb = normalize_legal_name(name_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if _rf_token_set_ratio is not None:
        return float(_rf_token_set_ratio(na, nb)) >= threshold
    # Pure-Python token-set approximation
    ta, tb = set(na.split()), set(nb.split())
    if ta <= tb or tb <= ta:
        return True
    return SequenceMatcher(None, na, nb).ratio() * 100.0 >= threshold


class RegistryAdapter(ABC):
    source_label: str = "BASE"

    @abstractmethod
    def lookup(
        self,
        kind: Literal["license", "debarment", "osha"],
        keys: dict[str, Any],
    ) -> RegistryResult:
        """Query the registry for *kind* using *keys* (license_number, state, entity_name, fein)."""


class CompositeRegistry(RegistryAdapter):
    """Queries multiple adapters in order; returns first FOUND, else NOT_FOUND or UNAVAILABLE."""

    source_label = "COMPOSITE"

    def __init__(self, adapters: list[RegistryAdapter]) -> None:
        self.adapters = adapters

    def lookup(
        self,
        kind: Literal["license", "debarment", "osha"],
        keys: dict[str, Any],
    ) -> RegistryResult:
        saw_unavailable = False
        last_not_found: RegistryResult | None = None
        for adapter in self.adapters:
            res = adapter.lookup(kind, keys)
            if res.status == "FOUND":
                return res
            if res.status == "UNAVAILABLE":
                saw_unavailable = True
            else:
                last_not_found = res
        if saw_unavailable and last_not_found is None:
            return RegistryResult(status="UNAVAILABLE", source_name="COMPOSITE")
        return last_not_found or RegistryResult(status="NOT_FOUND", source_name="COMPOSITE")
