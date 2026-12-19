"""TODO-675: ONE deterministic name finder for every name-based datasheet lookup.

Used by the PDF finders (pipeline._find_pdf_recursive, step_03_resolver._find_pdf),
the cache-directory scan (step_03_resolver._scan_cache_root), board eligibility
(run_checks.is_eligible) and the diagnostic copy. Directory / walk / listdir order
never decides anything.

Rule (names lower-cased; base MPN = part_number minus BASE_SUFFIX_RE; full MPN =
part_number as given, stripped). Within a step the FULL MPN is tried before the BASE MPN:
  1. a stored name EQUAL to the full MPN, else to the base MPN;
  2. else the LONGEST stored name that the MPN (full, then base) starts with
     (stored names shorter than MIN_MPN_LENGTH never act as prefixes);
  3. else a stored name that CONTAINS the MPN (full, then base), only if exactly one does;
  4. else nothing.
More than one candidate at the deciding tier -> ambiguous (nothing). A passive-value
string (D2) binds nothing at all.

The STM32 family tier and the cache scan's V1 normalised tier stay in their callers and
run only after this finder returns a clean miss (see step_03_resolver._scan_cache_root and
pipeline._find_pdf_recursive). Explicit bindings (part_bindings) still precede everything.
This module must not import step_03_resolver (it imports this); the callers pass
BASE_SUFFIX_RE in.
"""
from __future__ import annotations

import re

MIN_MPN_LENGTH = 4

HIT = "hit"
MISS = "miss"
AMBIGUOUS = "ambiguous"

# D2: a string shaped like a component value rather than an MPN -- a number with an
# optional SI prefix and unit or R/K/M multiplier: 100K, 100k, 100R, 100kR, 220R, 500mA,
# 32.768kHz, 4k7, 4R7. A bare number (7805) is NOT value-shaped (it needs a suffix).
_VALUE_RE = re.compile(
    r"^\d+(?:[.,]\d+)?\s*"
    r"(?:[pnuµμmkKMG]?(?:Hz|ohms?|[RΩFHVAW])R?|[pnuµμmkKMG]R?)$"
    r"|^\d+[RKM]\d+$",
    re.IGNORECASE,
)


def is_value_shaped(part_number: str) -> bool:
    return bool(_VALUE_RE.match((part_number or "").strip()))


def pick(part_number: str, names, base_suffix_re) -> tuple[str | None, str]:
    """Return (chosen_name, outcome) for part_number against an iterable of stored
    names (PDF stems or cache directory names). outcome is HIT / MISS / AMBIGUOUS;
    chosen_name is the stored name exactly as given (original case)."""
    pn = (part_number or "").strip()
    if not pn or is_value_shaped(pn):
        return None, MISS
    full = pn.lower()
    base = base_suffix_re.sub("", pn).strip().lower()
    probes = [full] if base == full else [full, base]
    # distinct stored names keyed by lower-case form; a duplicate lower-case name is
    # one candidate (callers that need to tell two files apart pass distinct names)
    stored: dict[str, str] = {}
    for n in names:
        stored.setdefault(n.lower(), n)
    lowered = list(stored)

    # 1. exact equality, full then base
    for p in probes:
        if p in stored:
            return stored[p], HIT

    # 2. longest stored name the MPN starts with, full then base
    for p in probes:
        pre = [n for n in lowered if len(n) >= MIN_MPN_LENGTH and p.startswith(n)]
        if pre:
            top = max(len(n) for n in pre)
            best = [n for n in pre if len(n) == top]
            if len(best) == 1:
                return stored[best[0]], HIT
            return None, AMBIGUOUS

    # 3. a unique stored name containing the MPN, full then base
    for p in probes:
        if len(p) < MIN_MPN_LENGTH:
            continue
        cont = [n for n in lowered if p in n]
        if len(cont) == 1:
            return stored[cont[0]], HIT
        if len(cont) > 1:
            return None, AMBIGUOUS

    return None, MISS


def pick_path(part_number: str, paths, base_suffix_re, stem_of) -> tuple[str | None, str]:
    """pick() over file paths: stem_of(path) is the stored name. Two paths with the same
    lower-cased stem are two candidates for that name -> AMBIGUOUS if that name is chosen."""
    by_name: dict[str, list[str]] = {}
    for p in paths:
        by_name.setdefault(stem_of(p).lower(), []).append(p)
    name, outcome = pick(part_number, list(by_name), base_suffix_re)
    if name is None:
        return None, outcome
    cands = by_name[name.lower()]
    if len(cands) > 1:
        return None, AMBIGUOUS
    return cands[0], HIT
