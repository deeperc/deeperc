"""Shared component-value parsing primitives.

Home for format-robust value-string → SI-unit parsers reused across value-range
checkers (step_08e M4-pullup resistor values today; future M11 crystal-cap
values, etc.). Deliberately step-independent so it is not owned by any one
checker.

The corpus (recon investigation/m4_pullup_value_recon.md, Step 2) carries
resistor value strings in wildly heterogeneous formats — plain (`10K`, `5.1k`),
RKM/IEC-60062 (`2k2`, `4k7`, `10kR`), European comma-decimal (`4,7K`),
symbol-name-embedded (`R_2k2_0402` — the single most common form), and
value/footprint (`2.2k/R0402`). A bare ``float()`` fails on every one of them.

`resistance_ohms` returns a normalized ohm float, or ``None`` when the string is
genuinely unparseable — callers MUST route ``None`` to UNRESOLVABLE, never a
silent pass (CLAUDE.md failure-handling rule).
"""

import re

# Resistance multiplier suffixes. R = ×1 (also the RKM decimal marker), k/K =
# kilo, M = mega, G = giga. Case-insensitive.
_MULT = {"R": 1.0, "K": 1e3, "M": 1e6, "G": 1e9}

# RKM infix: digit(s), a multiplier letter as the decimal point, digit(s).
# e.g. 2K2 -> 2.2k, 4K7 -> 4.7k, 1K5 -> 1.5k, 4R7 -> 4.7, 2M2 -> 2.2M
_RKM_INFIX_RE = re.compile(r"^(\d+)([RKMG])(\d+)$")

# Standard: number (optional decimal) + optional multiplier + optional trailing
# 'R' noise. e.g. 10K, 5.1K, 2K, 100, 470R, 10KR (K then trailing R), 0.5
_STD_RE = re.compile(r"^(\d*\.?\d+)\s*([RKMG]?)R?$")

# Leading-R RKM (sub-ohm): R47 -> 0.47, R100 -> 0.1
_LEADING_R_RE = re.compile(r"^R(\d+)$")

# A footprint code alone (0402/0603/0805/1206/2512 …) is a pure 4-digit token —
# never a resistance value. Used to skip footprint tokens inside symbol names.
_FOOTPRINT_TOKEN_RE = re.compile(r"^\d{4}$")

# TODO-581: an R-prefixed footprint code (R0402, R0603 …) as one underscore token
# of a value string is not a value either. vme-wren writes values as
# R0402_4K7_1%_0.0625W_100PPM, and the R0402 token used to parse as 0.0402 ohm
# (leading-R RKM), under the 10 ohm jumper floor, so every such pull-up was
# dropped. Skipped ONLY inside an underscore-joined string: a bare "R0402" still
# parses as before (0.0402 ohm), and "R47" / "R100" are untouched.
_FOOTPRINT_R_TOKEN_RE = re.compile(r"^R\d{4}$", re.IGNORECASE)


# TODO-748 D4: a token that is exactly one of these package sizes is never a value.
PACKAGE_SIZE_TOKENS = frozenset({"0201", "0402", "0603", "0805", "1206", "1210",
                                 "1812", "2010", "2512"})

# TODO-748 D4: a comma followed by exactly three digits is a thousands separator or
# otherwise ambiguous ("10,000", "4,700", "0,005"): unreadable. Any other decimal
# comma is a point ("4,7K" is 4.7K).
_COMMA_THREE_DIGITS_RE = re.compile(r",\d{3}(?!\d)")


def comma_to_point(token: str) -> str | None:
    """``token`` with a decimal comma read as a point, or None when the token has a
    comma followed by exactly three digits (unreadable)."""
    if _COMMA_THREE_DIGITS_RE.search(token):
        return None
    return token.replace(",", ".")


def _parse_core(su: str):
    """Parse an already-normalized (uppercased, comma→dot, no footprint) token."""
    m = _RKM_INFIX_RE.match(su)
    if m:
        whole, mult, frac = m.groups()
        return float(f"{whole}.{frac}") * _MULT[mult]
    m = _STD_RE.match(su)
    if m:
        num, mult = m.groups()
        val = float(num)
        return val * (_MULT[mult] if mult else 1.0)
    m = _LEADING_R_RE.match(su)
    if m:
        return float(f"0.{m.group(1)}")
    return None


def _resistance_ohms_plain(value_str) -> float | None:
    """Normalize a resistor value string to ohms, or ``None`` if unparseable.

    Handles plain (`10K`, `5.1k`, `2k`), RKM (`2k2`, `4k7`, `10kR`, `4R7`),
    European comma-decimal (`4,7K`), value/footprint (`2.2k/R0402`), and
    symbol-name-embedded (`R_2k2_0402`, `R_200k_0402`) forms. Returns ``None``
    for empty / non-value strings (e.g. ``DNP``) — callers route ``None`` to
    UNRESOLVABLE.
    """
    if value_str is None:
        return None
    s = str(value_str).strip()
    if not s:
        return None

    # TODO-748 D4: a package-size token (0402, 1206 ...) is never a value: dropped
    # when a readable value follows ("0402/10k", "0402 10k" -> 10k), unreadable when
    # nothing follows ("1206", "0402/DNP").
    segs = [x.strip() for x in s.split("/")]
    segs = [x for x in segs if x not in PACKAGE_SIZE_TOKENS]
    if not segs:
        return None
    s = segs[0]
    words = s.split()
    if len(words) > 1 and any(w in PACKAGE_SIZE_TOKENS for w in words):
        words = [w for w in words if w not in PACKAGE_SIZE_TOKENS]
        s = " ".join(words)
    if not s:
        return None

    # symbol-name-embedded: R_2k2_0402 / R_200k_0402 → pick the value-bearing
    # underscore token (skip a leading bare 'R' symbol prefix and footprint codes).
    if "_" in s:
        parts = [p for p in s.split("_") if p]
        if parts and parts[0].upper() == "R":
            parts = parts[1:]
        cand = None
        for p in parts:
            if _FOOTPRINT_TOKEN_RE.match(p) or _FOOTPRINT_R_TOKEN_RE.match(p):
                continue
            if re.search(r"\d", p) and re.fullmatch(r"(?i)[\d.,rkmg]+", p):
                cand = p
                break
        if cand is not None:
            s = cand

    # European comma decimal → dot  (4,7K -> 4.7K); comma + exactly 3 digits is
    # unreadable (TODO-748 D4)
    s = comma_to_point(s)
    if s is None:
        return None
    s = s.strip()

    return _parse_core(s.upper())


# ── TODO-750 D4: ordinary value texts (a unit, then tails) ─────────────────────
# A value is a number in a form the parsers read ("10k", "4k7", "4,7K", "0R", "0E",
# "4E7", "2R2", "10 k"), then optionally a unit (omega U+03A9, ohm sign U+2126, "ohm"
# or "ohms", any case), then any number of tails separated by spaces, "_" or "/": a
# tolerance ("1%", "+/-1%", "±0.5%"), a power rating ("0.1W", "1/16W", "1/4 W",
# "100mW") or a package size ("0402", "R0402"). value_core returns the value alone
# ("10k"), or None for any other text. Any other word makes it None, so the caller's
# own answer for that text stands.
_TOL_TAIL_RE = re.compile(r"(?:±|\+/-|\+-)?\s*\d+(?:[.,]\d+)?\s*%")
# TODO-749 D4: a tolerance counts as a tail only after a space, "_", "/" or a
# plus-minus sign ("10k 5%", "10k/5%", "10k_5%", "10k±5%", "10k +/-1%"). Glued to the
# value ("4k75%", "10k5%") it is not a tail: the text is unreadable, not 4000.
_TOL_TAIL_SUB_RE = re.compile(
    r"(?:(?<=[\s_/])\s*|(?:±|\+/-|\+-)\s*)\d+(?:[.,]\d+)?\s*%")
_POWER_TAIL_RE = re.compile(r"(?i)(?<![\w.,])(?:\d+\s*/\s*\d+|\d+(?:\.\d+)?)\s*m?W(?![\w])")
_UNIT_RE = r"(?:\u03a9|\u2126|ohms?)"
_VALUE_TOKEN_RE = re.compile(
    r"(?i)^(\d+(?:[.,]\d+)?(?:[RKMGE]\d*)?)(" + _UNIT_RE + r")?$")
_MULT_UNIT_TOKEN_RE = re.compile(r"(?i)^([KMG])?(" + _UNIT_RE + r")?$")
_SEPS_RE = re.compile(r"[\s_/]+")


def value_core(text) -> str | None:
    """The value of an ordinary value text ("10k 1%" -> "10k", "10 kOhm" -> "10k"), or
    None when the text is not a number, an optional unit and tails only."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    # the value comes first: a text that opens with a tail ("1%/10k") is not read here
    if _TOL_TAIL_RE.match(s) or _POWER_TAIL_RE.match(s):
        return None
    s = _TOL_TAIL_SUB_RE.sub(" ", s)
    s = _POWER_TAIL_RE.sub(" ", s)
    toks = [t for t in _SEPS_RE.split(s) if t]
    toks = [t for t in toks if t not in PACKAGE_SIZE_TOKENS
            and not _FOOTPRINT_R_TOKEN_RE.match(t)]
    if not toks:
        return None
    m = _VALUE_TOKEN_RE.match(toks[0])
    if not m:
        return None
    core = m.group(1)
    rest = toks[1:]
    # a separate multiplier and/or unit: "10 k", "10 kOhm", "10 ohm"
    if rest and not m.group(2):
        m2 = _MULT_UNIT_TOKEN_RE.match(rest[0])
        if m2 and (m2.group(1) or m2.group(2)):
            if m2.group(1):
                if not re.fullmatch(r"\d+(?:[.,]\d+)?", core):
                    return None
                core += m2.group(1)
            rest = rest[1:]
    if rest:
        return None
    return core


# ── TODO-749 fix 2 D1-D4: a small m is always milli ─────────────────────────────
# In a resistor value a small m used as a multiplier is milli, with or without a unit,
# a space or tails: "10m", "10 m", "3.0m", "5m 1%", "10m / 1W", "R_10m_0402" (D1);
# a unit after it is "ohm", "ohms", the omega signs or R/r ("10mR", "10 mR", D2); a
# small m between digits is the decimal point and milli ("4m7", "1m0", "4m7 1%", D3);
# a number that starts with a point follows the same rules (".5m", ".5mR", D4).
# A capital M stays mega, and "100mW" (a power rating: a letter follows the m) is not
# this form. A tolerance glued behind "4m7" ("4m75%") is read as it is behind "4k7":
# unreadable.
_SM_NUM = r"(?:\d+(?:[.,]\d+)?|\.\d+)"
_SM_UNIT = r"(?:\u03a9|\u2126|[Rr]|(?i:ohms?))"
_SM_END = r"(?![A-Za-z0-9\u03a9\u2126])"
_MILLI_INFIX_RE = re.compile(
    r"(?<![A-Za-z0-9.,])(\d+)m(\d+)(?:\s*" + _SM_UNIT + r")?(?![A-Za-z0-9\u03a9\u2126.,])")
_MILLI_MULT_RE = re.compile(
    r"(?<![A-Za-z0-9.,])(" + _SM_NUM + r")\s*m(?:\s*" + _SM_UNIT + r")?" + _SM_END)


def small_m_read(text):
    """(kind, rewritten) for the small-m rule shared by both resistor parsers:
    ("milli", text with the small m (and its unit) removed; the caller divides its
    result by 1000) or (None, text) when the text has no small m to rule on."""
    if text is None:
        return None, text
    s = str(text)
    t = _MILLI_INFIX_RE.sub(lambda m: m.group(1) + "R" + m.group(2), s)
    t = _MILLI_MULT_RE.sub(
        lambda m: ("0" + m.group(1)) if m.group(1)[0] == "." else m.group(1), t)
    if t == s:
        return None, text
    return "milli", t.strip()


def resistance_ohms(value_str) -> float | None:
    """TODO-749: a small m is milli (small_m_read); then _resistance_ohms_read."""
    kind, text = small_m_read(value_str)
    if kind == "milli":
        v = _resistance_ohms_read(text)
        return None if v is None else v / 1000.0
    return _resistance_ohms_read(value_str)


def _resistance_ohms_read(value_str) -> float | None:
    """The resistor value of ``value_str`` in ohms, or None (see _resistance_ohms_plain).
    TODO-750 D4: a text the plain rules do not read is tried again as a value with a
    unit and tails (value_core); "E" is a decimal point there (0E = 0, 4E7 = 4.7)."""
    v = _resistance_ohms_plain(value_str)
    if v is not None:
        return v
    core = value_core(value_str)
    if core is None:
        return None
    m = re.fullmatch(r"(?i)(\d+)E(\d*)", core)
    if m:
        core = f"{m.group(1)}R{m.group(2)}"
    return _resistance_ohms_plain(core)
