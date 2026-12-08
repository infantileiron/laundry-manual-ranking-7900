"""Device-aware manual index.

The handover scenarios described by the business put a machine/device number
inside a long paragraph whose fault wording is shared by several near-duplicate
pages (same fault template, consecutive page numbers).  Plain bag-of-bigrams
scores those pages equally and the page-number tie break wins.

This module precomputes, for every published snapshot:

* the legacy CJK-bigram / ASCII token sets used by the scorer,
* identifier signatures extracted from every searchable field (record id,
  ``device_no``-style fields and codes embedded in the prose),
* inverted maps from identifier signature to the pages carrying it.

Exact identifier hits carry a dominant, uncapped bonus so the page whose
device number appears in the handover paragraph is always ranked first,
while the original lexical/tag behaviour stays intact for short queries.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import unicodedata
from collections import OrderedDict

from .text import normalize, terms

# A whole handover paragraph can be far longer than the old 300-character demo
# queries.  Keep a generous bound so a real shift description is never rejected.
QUERY_TEXT_MAX = 12_000

# Identifier patterns.  Longer / more specific labels are tried first.
_CODE_LABELS = (
    "设备编号", "设备编码", "设备代码", "设备序列号", "设备号",
    "机器编号", "机器编码", "机器序列号", "机器号",
    "机台编号", "机台号", "机号",
    "资产编号", "序列号", "编号", "编码", "号码",
)
_LABEL_RE = re.compile(
    r"(?:" + "|".join(_CODE_LABELS) + r")\D{0,6}?"
    r"([A-Za-z0-9][A-Za-z0-9\-_.]{1,28})"
)
# BH-07-085 / CL-H-LINT / L-07 / PAGE-TD-0094 / SB.BH.0001 : separated codes.
_SEPARATED_RE = re.compile(r"[A-Za-z]{1,10}(?:[-_.][A-Za-z0-9]{1,8}){1,5}")
# BH0001 / MACHINE234 : letter prefix directly followed by digits.
_COMPACT_RE = re.compile(r"[A-Za-z]{1,10}[0-9]{2,}(?:[-_.][A-Za-z0-9]{1,8})?")
# Bare numeric device numbers (>= 4 digits), only used as a low-weight fallback.
_NUMERIC_RE = re.compile(r"(?<![0-9A-Za-z])([0-9]{4,8})(?![0-9A-Za-z])")
# Fields whose whole value is an identifier even when the pattern misses it.
_ID_FIELD_RE = re.compile(
    r"(^|_)(id|code|no|num|number|sn|serial|device|machine|equip|equipment)"
    r"($|_)|编号|机号|号码|编码|代码",
    re.IGNORECASE,
)

_CACHE_MAX = 16
_CACHE: "OrderedDict[object, ManualIndex]" = OrderedDict()
_CACHE_LOCK = threading.Lock()


def code_normalize(value: str) -> str:
    """NFKC + casefold + drop separators so BH-07-085 == bh_07085."""
    folded = unicodedata.normalize("NFKC", str(value)).casefold()
    return re.sub(r"[^a-z0-9一-鿿]", "", folded)


def digit_core(canon: str) -> str:
    return re.sub(r"\D", "", canon)


def extract_signatures(text: str) -> list[tuple[str, str]]:
    """Return deduped ``(canonical_signature, digit_core)`` pairs for a query."""
    if not isinstance(text, str):
        return []
    scanned = unicodedata.normalize("NFKC", text)
    raw_codes: list[str] = []
    seen_spans: list[tuple[int, int]] = []

    def add(match: re.Match) -> None:
        raw_codes.append(match.group(1) if match.groups() else match.group(0))
        seen_spans.append(match.span())

    for pattern in (_LABEL_RE, _SEPARATED_RE, _COMPACT_RE):
        for match in pattern.finditer(scanned):
            add(match)
    # Bare numbers are only added when not already inside a captured code span.
    for match in _NUMERIC_RE.finditer(scanned):
        start, end = match.span()
        if any(not (end <= s or start >= e) for s, e in seen_spans):
            continue
        raw_codes.append(match.group(1))

    signatures: list[tuple[str, str]] = []
    seen = set()
    for raw in raw_codes:
        canon = code_normalize(raw)
        if len(canon) < 2:
            continue
        key = (canon, digit_core(canon))
        if key in seen:
            continue
        seen.add(key)
        signatures.append(key)
    return signatures


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_strings(item)


def record_signatures(record: dict) -> set[str]:
    """All canonical identifier signatures carried by one record."""
    signatures: set[str] = set()
    record_id = record.get("id")
    if isinstance(record_id, str) and record_id:
        canon = code_normalize(record_id)
        if canon:
            signatures.add(canon)
    for key, value in record.items():
        if isinstance(key, str) and _ID_FIELD_RE.search(key):
            if isinstance(value, str) and value.strip():
                canon = code_normalize(value)
                if canon:
                    signatures.add(canon)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and item.strip():
                        canon = code_normalize(item)
                        if canon:
                            signatures.add(canon)
        for fragment in _iter_strings(value):
            for canon, _digits in extract_signatures(fragment):
                signatures.add(canon)
    return signatures


def fingerprint(records) -> str:
    material = json.dumps(records, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    return "fp:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


class ManualIndex:
    """Precomputed lexical and identifier structures for one snapshot."""

    def __init__(self, records):
        self.records = records
        self.lex_terms: dict[str, frozenset[str]] = {}
        self.norm_tags: dict[str, tuple[str, ...]] = {}
        self.canon_sets: dict[str, set[str]] = {}
        self.digit_sets: dict[str, set[str]] = {}
        self.canon_docs: dict[str, set[str]] = {}
        self.digit_docs: dict[str, set[str]] = {}

        for row in records:
            if not isinstance(row, dict):
                continue
            rid = row.get("id")
            if not isinstance(rid, str) or not rid:
                continue
            section = row.get("section") or ""
            text = row.get("text") or ""
            if isinstance(section, str) and isinstance(text, str):
                self.lex_terms[rid] = frozenset(terms(section + " " + text))
            tags = row.get("tags")
            if isinstance(tags, list):
                self.norm_tags[rid] = tuple(
                    normalize(tag) if isinstance(tag, str) else None for tag in tags
                )
            sigs = record_signatures(row)
            if sigs:
                self.canon_sets[rid] = sigs
                digits = {digit_core(sig) for sig in sigs if digit_core(sig)}
                if digits:
                    self.digit_sets[rid] = digits
                for sig in sigs:
                    self.canon_docs.setdefault(sig, set()).add(rid)
                for core in digits:
                    self.digit_docs.setdefault(core, set()).add(rid)

    def code_bonus(self, query_text: str) -> dict[str, int]:
        """Return per-document additive identifier score for a query."""
        bonus: dict[str, int] = {}
        for canon, digits in extract_signatures(query_text):
            docs = self.canon_docs.get(canon)
            if docs:
                # A signature unique to one page is the decisive device key.
                weight = 120 if len(docs) == 1 else 30
                for rid in docs:
                    bonus[rid] = bonus.get(rid, 0) + weight
            if digits and len(digits) >= 3:
                core_docs = self.digit_docs.get(digits)
                if core_docs:
                    weight = 40 if len(core_docs) == 1 else 10
                    for rid in core_docs:
                        bonus[rid] = bonus.get(rid, 0) + weight
        return bonus


def get_index(records, cache_key: str | None = None) -> ManualIndex:
    """Return a cached index for ``records``.

    ``cache_key`` is used by the service layer to bind an index to a concrete
    published release (generation + checksum).  Without it the canonical
    content fingerprint of the records is used, which covers batched preview
    calls and direct engine usage.
    """
    with _CACHE_LOCK:
        if cache_key is not None:
            cached = _CACHE.get(cache_key)
            if cached is not None:
                _CACHE.move_to_end(cache_key)
                return cached
        fp = fingerprint(records)
        cached = _CACHE.get(fp)
        if cached is not None:
            _CACHE.move_to_end(fp)
            if cache_key is not None:
                _CACHE[cache_key] = cached
                _CACHE.move_to_end(cache_key)
            return cached

    index = ManualIndex(records)
    with _CACHE_LOCK:
        _CACHE[fp] = index
        _CACHE.move_to_end(fp)
        if cache_key is not None:
            _CACHE[cache_key] = index
            _CACHE.move_to_end(cache_key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return index
