"""TODO-718 Phase 1: deterministic cache validation gate (pure; enforcing, ENFORCE is True).

The gate judges each pin-group field of a cache dict, the one served from disk
(step_03_resolver._load_pin_groups_from_root, canonical and staging) or the one
a fresh extraction just produced (extractors.run_extractor / write_majority_cache,
right after extraction_validator.validate). It returns one Finding per
would-refuse or advisory: check id, field, value, reason, refusing or advisory.

Pure: no file writes, no network, no state beyond the constants below. The two
seam helpers mutate only the dict they are handed, and only when enforcing.

Enforcement (ENFORCE is True; Phase 2 flipped it. Nothing below fires if it is False):
  - load: each refused field is recorded on its group under REFUSED_KEY
    ({field: "CHECK: reason"}). step_05_validator.resolve_field then serves the
    field as (None, "<field> unevaluated: CACHE_GATE_REJECTED (...)"), step_08
    names CACHE_GATE_REJECTED, and validate_supply_group refuses the whole power
    group (step_08b reports CACHE_GATE_REJECTED), i.e. today's per-group route.
  - extraction: a refused field is nulled in the raw dict (an _alts entry's
    value is nulled), before the cache write.

Ruled checks (TODO-718 Rulings round 4):
  G1    VIH_min above the stem's highest positive numeric supply_max, or
        VIL_max >= VIH_min (both numeric). Ground groups (supply_max <= 0) never
        set the ceiling; a stem with no numeric positive supply_max skips arm 1.
        No low floor.
  G2    power groups: supply_abs_max < supply_max, absolute_max_voltage <
        supply_max (strict; equality passes; supply_max <= 0 skipped). ADVISORY:
        a signal group's absolute_max_voltage equal to the highest supply_max.
  G3a   extraction: a value whose every occurrence in its own quote is a
        constituent of a balanced parenthesised rail expression
        (0.41*(VDD-2)+1.3 -> 0.41, 2 and 1.3).
  G3b   load: a bare numeric value < 1 V whose quote holds a rail-coefficient
        form (k*RAIL, k RAIL, kRAIL, RAIL+c, RAIL-c, k*(RAIL-c)). A rail named
        only in condition text does not trip.
  Q     (narrowed, resume ruling R2) refuses only when the quote CONTRADICTS the
        value: it holds numbers in volts (mV read as V/1000), and the value is
        none of them and none derived from them (rail forms at the stem's
        supply_min/supply_max or a quoted nominal, nominal x (1 +/- p%), -X and
        2X for a stated +/-X; tolerance 0.5% or 0.01 V). A derived value is
        ADVISORY Q_DERIVED, a quote with no volts number ADVISORY Q_NO_NUMBER, a
        missing quote ADVISORY Q_NO_QUOTE; a stem with no citations at all is one NO_CITATIONS
        advisory (G3b and Q cannot run there).
  ALTS  G3b, Q (and at extraction G3a, rule a, rule f) on each *_alts entry.
  ADVISORY (Rulings round 2): ?|NAME placeholders, pin-number coverage, pins
        tied to a package the stem's check did not list.
"""
from __future__ import annotations

import logging
import math
import re
import unicodedata
from dataclasses import dataclass

from steps.step_05_validator import CACHE_GATE_REJECTED, parse_rail_expr

logger = logging.getLogger(__name__)

ENFORCE = True
REFUSED_KEY = "cache_gate_refused"

LOGIC = ("VIH_min", "VIL_max", "VOH_min", "VOL_max")
EXPR_FIELDS = LOGIC + ("absolute_max_voltage",)
SUPPLY = ("supply_min", "supply_max", "supply_abs_max")
NUMERIC = EXPR_FIELDS + SUPPLY
SUPPLY_GROUP_FIELDS = SUPPLY + ("absolute_max_voltage",)   # fields that refuse a whole power group
_EPS = 1e-6


@dataclass(frozen=True)
class Finding:
    check: str                 # G1 | G2 | G3a | G3b | Q | ALTS:<check> | advisory ids
    group_index: int | None
    group_name: str | None
    field: str | None          # "VIH_min", "VIH_min_alts[2]", or None for a stem-level advisory
    value: object
    reason: str
    refusing: bool
    quote: str | None = None


# ------------------------------------------------------------------ helpers
def _num(x) -> float | None:
    """A bare numeric value: int/float (not bool) or a numeric string; finite only."""
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, (int, float)):
        v = float(x)
    elif isinstance(x, str):
        try:
            v = float(x.strip())
        except ValueError:
            return None
    else:
        return None
    return v if math.isfinite(v) else None


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s))
    s = s.translate(str.maketrans({"–": "-", "—": "-", "−": "-", "×": "*", "·": "*"}))
    return re.sub(r"\s+", " ", s).strip()


def _is_power(g: dict) -> bool:
    return g.get("pin_type") == "power"


def _has_expr_or_alts(g: dict, f: str) -> bool:
    e = g.get(f + "_expr")
    return bool((isinstance(e, str) and e.strip()) or g.get(f + "_alts"))


def _quote(g: dict, key: str) -> str | None:
    c = (g.get("citations") or {}).get(key)
    q = c.get("quote") if isinstance(c, dict) else None
    return q if isinstance(q, str) and q.strip() else None


def top_supply_max(groups: list) -> float | None:
    """Highest positive numeric supply_max over the stem's power groups (ground groups excluded)."""
    vals = [v for g in groups if isinstance(g, dict) and _is_power(g)
            for v in [_num(g.get("supply_max"))] if v is not None and v > 0]
    return max(vals) if vals else None


# quote numbers: optional sign (hyphen read as minus too), leading-dot decimals, optional mV unit
_QNUM = re.compile(r"(?<![\w])(?<!\d\.)([-+]?)(\d+(?:\.\d+)?|(?<!\.)\.\d+)(?![\d])(\s*mV\b)?")


def _quote_readings(q: str):
    for m in _QNUM.finditer(_norm(q)):
        x = float(m.group(2))
        if m.group(3):
            x /= 1000.0
        yield x
        yield -x


def value_in_quote(q: str, v: float) -> bool:
    return any(abs(x - v) < _EPS for x in _quote_readings(q))


# ---- narrowed Q (TODO-718 resume ruling R2): refuse only on a contradiction
_UNIT = re.compile(r"(?<![A-Za-z])(mV|V|%|[mµu]?A|[kMG]?Hz|°C|[pnµu]?F|Ω|W)(?![A-Za-z0-9])")
_PM_BEFORE = re.compile(r"(?:±|\+/-|\+/)\s*$")


def _tol_eq(a: float, b: float) -> bool:
    """Equal within 0.5% or 0.01 V, whichever is larger (sign-symmetric, as the plain Q match always was)."""
    tol = max(0.005 * abs(a), 0.01)
    return abs(abs(a) - abs(b)) <= tol


def quote_numbers(q: str):
    """(magnitude_in_V_or_raw, unit, plus_minus) per number of the quote. Footnote markers
    '(2)' are skipped; the unit is the first unit token after the number (mV read as V/1000);
    a number with no unit token after it is read as volts (every gated field is a voltage)."""
    s = _norm(q)
    out = []
    for m in _QNUM.finditer(s):
        a, b = m.start(2), m.end(2)
        if a > 0 and s[a - 1] == "(" and s[b:b + 1] == ")" and "." not in m.group(2):
            continue                                   # footnote marker
        x = float(m.group(2))
        if m.group(3):
            unit = "mV"
        else:
            # the unit token must follow across only numbers, footnotes, rail tokens and separators
            gap = re.compile(r"(?:[\s,;:/±+\-~≤≥<>=]|\(\d{1,2}\)|\d+(?:\.\d+)?|\.\d+|" + _RAIL + r")*")
            u = _UNIT.match(s, gap.match(s, b).end())
            unit = u.group(1) if u else None
        if unit == "mV":
            x, unit = x / 1000.0, "V"
        out.append((x, unit or "V", bool(_PM_BEFORE.search(s[:a]))))
    return out


_KTOK = r"(\d+(?:\.\d+)?|\.\d+)"
def _form_res():
    # built on use: _RAIL is defined further down the module
    paren = re.compile(r"(?<![\w.])" + _KTOK + r"\s*[*xX]?\s*\(\s*" + _RAIL + r"\s*([+\-])\s*" + _KTOK + r"\s*\)")
    flat = re.compile(r"(?:(?<![\w.])" + _KTOK + r"\s*[*xX]?\s*)?" + _RAIL + r"(?:\s*\)?\s*([+\-])\s*" + _KTOK + r")?")
    return paren, flat


def rail_forms(q: str):
    """[(label, fn(R) -> V)] for each rail form in the quote: k*(RAIL±c), k*RAIL, RAIL±c, k*RAIL±c."""
    s = _norm(q)
    forms = []
    _FORM_PAREN, _FORM_FLAT = _form_res()
    for m in _FORM_PAREN.finditer(s):
        k, sg, c = float(m.group(1)), m.group(2), float(m.group(3))
        c = c if sg == "+" else -c
        forms.append((m.group(0), lambda R, k=k, c=c: k * (R + c)))
    for m in _FORM_FLAT.finditer(s):
        k = float(m.group(1)) if m.group(1) else None
        c = None
        if m.group(3):
            c = float(m.group(3)) * (1 if m.group(2) == "+" else -1)
        if k is None and c is None:
            continue
        txt = m.group(0)
        if k is not None:
            forms.append((f"{txt} as k*RAIL", lambda R, k=k: k * R))
        if c is not None:
            forms.append((f"{txt} as RAIL{'+' if c >= 0 else '-'}c", lambda R, c=c: R + c))
        if k is not None and c is not None:
            forms.append((f"{txt} as k*RAIL+c", lambda R, k=k, c=c: k * R + c))
    return forms


def derive(q: str, v: float, rail_values) -> str | None:
    """The first ruled derivation of the quote that yields v (within tolerance), named; else None."""
    nums = quote_numbers(q)
    volts = [(x, pm) for x, u, pm in nums if u == "V"]
    pcts = [x for x, u, pm in nums if u == "%" and pm]
    for label, fn in rail_forms(q):
        for src, R in [("supply", r) for r in rail_values] + [("quote nominal", x) for x, _ in volts]:
            if _tol_eq(fn(R), v):
                return f"rail form {label!r} at {src} {R:g} V = {fn(R):g}"
    for n, _ in volts:
        for p in pcts:
            for sgn in (1, -1):
                d = n * (1 + sgn * p / 100.0)
                if _tol_eq(d, v):
                    return f"nominal {n:g} V x (1{'+' if sgn > 0 else '-'}{p:g}%) = {d:g}"
    for x, pm in volts:
        if pm and _tol_eq(-x, v) and v < 0:
            return f"-X for the stated ±{x:g}"
        if pm and _tol_eq(2 * x, v):
            return f"2X span for the stated ±{x:g} = {2 * x:g}"
    return None


def q_verdict(q: str, v: float, rail_values=()) -> tuple[str, str | None]:
    """('in', None) value in the quote | ('no_number', None) no number in volts |
    ('derived', how) a ruled derivation yields it | ('contradicts', None) refuse."""
    volts = [x for x, u, _ in quote_numbers(q) if u == "V"]
    if any(_tol_eq(x, v) for x in volts):
        return "in", None
    if not volts:
        return "no_number", None
    how = derive(q, v, rail_values)
    return ("derived", how) if how else ("contradicts", None)


def stem_rail_values(groups: list) -> list[float]:
    """Numeric supply_min / supply_max of the stem's power groups."""
    out = []
    for g in groups:
        if isinstance(g, dict) and _is_power(g):
            for f in ("supply_min", "supply_max"):
                x = _num(g.get(f))
                if x is not None and x not in out:
                    out.append(x)
    return out


# rail tokens (uppercase); a "V DD" subscript split is read as VDD
_RAIL = (r"(?:(?:IO|A|D|P|U)?V ?(?:DDIO|CCIO|DDA|DD|CC)[A-Z0-9_]*"
         r"|V(?:IN|BAT|REF|BUS|LOGIC|IO)[A-Z0-9_]*)(?![a-z])")   # VSS / GND are not rails here
_NUMTOK = r"(?<![\w.])(?:\d+(?:\.\d+)?|\.\d+)"
_COEF_RE = re.compile(_NUMTOK + r"\s*(?:[*xX]\s*)?\(?\s*" + _RAIL)            # k*RAIL, k RAIL, kRAIL, k*(RAIL
_OFFSET_RE = re.compile(_RAIL + r"\s*\)?\s*[+\-]\s*(?:\d+(?:\.\d+)?|\.\d+)")  # RAIL+c, RAIL-c, (RAIL-c)


def rail_coefficient_form(q: str) -> str | None:
    """The first rail-coefficient form in the quote, or None. Condition text
    ('4.5V < VDD <= 5.5V') carries no coefficient or offset and does not match."""
    s = _norm(q)
    m = _COEF_RE.search(s) or _OFFSET_RE.search(s)
    return m.group(0) if m else None


def _paren_spans(s: str):
    """(start, end) of each balanced parenthesised group holding a rail token, widened over a
    leading 'k*' / 'k ' coefficient and a trailing '+c' / '-c' offset."""
    out = []
    for i, ch in enumerate(s):
        if ch != "(":
            continue
        depth = 0
        for j in range(i, len(s)):
            if s[j] == "(":
                depth += 1
            elif s[j] == ")":
                depth -= 1
                if depth == 0:
                    break
        else:
            continue
        if not re.search(_RAIL, s[i:j + 1]):
            continue
        a, b = i, j + 1
        m = re.search(_NUMTOK + r"\s*\*?\s*$", s[:a])
        if m:
            a = m.start()
        m = re.match(r"\s*[+\-]\s*(?:\d+(?:\.\d+)?|\.\d+)(?![\d.])", s[b:])
        if m:
            b += m.end()
        out.append((a, b))
    return out


def balanced_constituent(q: str, v: float) -> str | None:
    """G3a: the span, when every occurrence of v in q lies inside a balanced parenthesised
    rail expression that parse_rail_expr accepts; else None."""
    s = _norm(q)
    spans = [(a, b) for a, b in _paren_spans(s)
             if parse_rail_expr(re.sub(r"\s+", "", s[a:b]).replace("V ", "V")) is not None
             or parse_rail_expr(s[a:b]) is not None]
    if not spans:
        return None
    occ = [m.start() for m in _QNUM.finditer(s)
           if abs(float(m.group(2)) - abs(v)) < _EPS]
    if not occ:
        return None
    hit = None
    for p in occ:
        inside = next(((a, b) for a, b in spans if a <= p < b), None)
        if inside is None:
            return None
        hit = hit or s[inside[0]:inside[1]]
    return hit


# ------------------------------------------------------------------ evaluation
def evaluate(cache: dict, *, seam: str = "load", doc_text: str | None = None,
             stem: str | None = None) -> list[Finding]:
    """All findings for one cache dict. seam 'load' runs G1, G2, G3b, Q, ALTS and the
    advisories; seam 'extraction' adds G3a and, given doc_text, rules a and f on _alts."""
    groups = [g for g in (cache or {}).get("pin_groups") or []]
    out: list[Finding] = []
    top = top_supply_max(groups)
    rails = stem_rail_values(groups)
    any_citations = any(isinstance(g, dict) and g.get("citations") for g in groups)
    if not any_citations:
        out.append(Finding("NO_CITATIONS", None, None, None, None,
                           "stem has no citations block; G3b and Q cannot run (advisory)", False))
    doc = _doc(doc_text) if (seam == "extraction" and doc_text) else None

    for gi, g in enumerate(groups):
        if not isinstance(g, dict):
            continue
        gname = g.get("group_name")

        def add(check, field, value, reason, refusing, quote=None):
            out.append(Finding(check, gi, gname, field, value, reason, refusing, quote))

        # G1 (non-power groups: the signal path reads only those)
        if not _is_power(g) and not _has_expr_or_alts(g, "VIH_min"):
            vih = _num(g.get("VIH_min"))
            if vih is not None:
                if top is not None and vih > top + _EPS:
                    add("G1", "VIH_min", vih, f"VIH_min {vih} V above the stem's highest supply_max {top} V",
                        True, _quote(g, "VIH_min"))
                vil = _num(g.get("VIL_max"))
                if vil is not None and not _has_expr_or_alts(g, "VIL_max") and vil >= vih:
                    add("G1", "VIH_min", vih, f"VIL_max {vil} V >= VIH_min {vih} V", True, _quote(g, "VIH_min"))

        # G2
        if _is_power(g):
            smax = _num(g.get("supply_max"))
            if smax is not None and smax > 0:
                for f in ("supply_abs_max", "absolute_max_voltage"):
                    v = _num(g.get(f))
                    if v is not None and v < smax - _EPS:
                        add("G2", f, v, f"{f} {v} V below supply_max {smax} V", True, _quote(g, f))
        else:
            v = _num(g.get("absolute_max_voltage"))
            if (v is not None and top is not None and abs(v - top) < _EPS
                    and not _has_expr_or_alts(g, "absolute_max_voltage")):
                add("G2_SIGNAL_ABS_EQ_SUPPLY", "absolute_max_voltage", v,
                    f"signal-group absolute_max_voltage equals the highest supply_max {top} V (advisory)",
                    False, _quote(g, "absolute_max_voltage"))

        # G3 / Q on plain fields
        if any_citations:
            for f in NUMERIC:
                if _has_expr_or_alts(g, f):
                    continue
                v = _num(g.get(f))
                if v is None:
                    continue
                _quote_checks(add, "", f, f, v, _quote(g, f), seam, rails)

        # ALTS
        for f in EXPR_FIELDS:
            alts = g.get(f + "_alts")
            if not isinstance(alts, list):
                continue
            for k, e in enumerate(alts):
                v = _num(e.get("value")) if isinstance(e, dict) else _num(e)
                if v is None:
                    continue
                key = f"{f}_alts[{k}]"
                if any_citations:
                    _quote_checks(add, "ALTS:", key, f, v, _quote(g, key), seam, rails)
                if doc is not None:
                    _doc_rules(add, doc, key, f, v, stem or "")

        # advisories (Rulings round 2)
        pins = g.get("example_pins") or []
        n_ph = sum(1 for p in pins if isinstance(p, str) and p.startswith("?|"))
        if n_ph and not g.get("example_pins_by_package"):
            add("PIN_PLACEHOLDER", "example_pins", n_ph,
                f"{n_ph} ?|NAME entr{'y' if n_ph == 1 else 'ies'} with no per-package pairs (advisory)", False)

    # stem-level pin-number advisories
    pnc = ((cache or {}).get("extraction_meta") or {}).get("pin_numbers_checked")
    if not isinstance(pnc, dict):
        out.append(Finding("PIN_NUMBERS_UNCHECKED", None, None, None, None,
                           "no pin_numbers_checked record (advisory)", False))
    else:
        listed = set(pnc.get("packages") or [])
        for gi, g in enumerate(groups):
            bp = g.get("example_pins_by_package") if isinstance(g, dict) else None
            if isinstance(bp, dict) and listed:
                for pkg in bp:
                    if pkg not in listed:
                        out.append(Finding("PIN_OTHER_PACKAGE", gi, g.get("group_name"), "example_pins_by_package",
                                           pkg, f"package {pkg!r} not in the checked list {sorted(listed)} (advisory)",
                                           False))
    return out


def _quote_checks(add, prefix, key, field, v, q, seam, rails=()):
    if q is None:
        add(prefix + "Q_NO_QUOTE", key, v, "no stored quote for this value (advisory)", False)
        return
    if seam == "extraction":
        span = balanced_constituent(q, v)
        if span is not None:
            add(prefix + "G3a", key, v, f"constituent of the parenthesised expression {span!r}", True, q)
            return
    if v < 1.0:
        form = rail_coefficient_form(q)
        if form is not None:
            add(prefix + "G3b", key, v, f"bare value below 1 V; quote holds the rail form {form!r}", True, q)
    verdict, how = q_verdict(q, v, rails)
    if verdict == "no_number":
        add(prefix + "Q_NO_NUMBER", key, v, "quote holds no number in volts (advisory)", False, q)
    elif verdict == "derived":
        add(prefix + "Q_DERIVED", key, v, f"derived: {how} (advisory)", False, q)
    elif verdict == "contradicts":
        add(prefix + "Q", key, v, "quote holds volts numbers; the value is none of them and none derived", True, q)


def _doc(text):
    from steps import extraction_validator   # extraction seam only; never imported on the load path
    return extraction_validator.Doc(text)


def _doc_rules(add, doc, key, field, v, stem):
    """Rules a and f of the extraction validator on one _alts value (they run on plain fields only)."""
    from steps import extraction_validator as ev
    lines = sorted({i for *_, vl in doc.windows(v) for i in vl})
    if not lines:
        return
    if all(ev.rule_a(doc, i, v) == "FAIL" for i in lines):
        add("ALTS:a", key, v, "rule a: only an expression constituent in the input", True)
    if field in ev.SIDE and all(ev.rule_f(doc, i, v, field, stem) == "FAIL" for i in lines):
        add("ALTS:f", key, v, "rule f: wrong header column", True)


# ------------------------------------------------------------------ seams
def _log(findings, stem, seam, enforce):
    for f in findings:
        logger.debug("[CACHE GATE] %s %s %s %s[%s] %s=%r: %s", seam,
                     "REFUSE" if (f.refusing and enforce) else ("would-refuse" if f.refusing else "advisory"),
                     f.check, stem, f.group_name, f.field, f.value, f.reason)


def apply_refusals(cache: dict, findings: list[Finding]) -> None:
    """Record each refusing finding on its group under REFUSED_KEY (enforcing load only)."""
    groups = (cache or {}).get("pin_groups") or []
    for f in findings:
        if f.refusing and f.group_index is not None and f.field:
            g = groups[f.group_index]
            g.setdefault(REFUSED_KEY, {}).setdefault(f.field, f"{f.check}: {f.reason}")


def gate_loaded(cache: dict, stem: str, enforce: bool | None = None) -> list[Finding]:
    """Load seam. Logs every finding; only when enforcing marks the refused fields."""
    enforce = ENFORCE if enforce is None else enforce
    findings = evaluate(cache, seam="load", stem=stem)
    _log(findings, stem, "load", enforce)
    if enforce:
        apply_refusals(cache, findings)
    return findings


def gate_extracted(raw: dict, stem: str, model_input: str | None = None,
                   enforce: bool | None = None) -> list[Finding]:
    """Extraction seam. Logs every finding; only when enforcing nulls the refused values."""
    enforce = ENFORCE if enforce is None else enforce
    findings = evaluate(raw, seam="extraction", doc_text=model_input, stem=stem)
    _log(findings, stem, "extraction", enforce)
    if enforce:
        groups = (raw or {}).get("pin_groups") or []
        for f in findings:
            if not (f.refusing and f.group_index is not None and f.field):
                continue
            g = groups[f.group_index]
            m = re.fullmatch(r"(\w+)_alts\[(\d+)\]", f.field)
            if m:
                alts = g.get(m.group(1) + "_alts")
                k = int(m.group(2))
                if isinstance(alts, list) and k < len(alts) and isinstance(alts[k], dict):
                    alts[k]["value"] = None
            else:
                g[f.field] = None
    return findings


def refused_reason(group: dict | None, field: str) -> str | None:
    """The gate's refusal for one field of a served group, or None (always None while not enforcing)."""
    r = (group or {}).get(REFUSED_KEY)
    return r.get(field) if isinstance(r, dict) else None
