"""
Step 08b — Power Supply Voltage Compatibility Check

For each component, finds the net connected to its VCC/VDD/VCCA/VCCB pin,
looks up that net's confirmed voltage, and compares against the supply
voltage range extracted from the datasheet.

  Step 8  — checks SIGNAL nets between IC pins
  Step 8b — checks SUPPLY voltage on each IC's power pins
"""
import logging
import math
import re
from dataclasses import dataclass
from enum import Enum

logger = logging.getLogger(__name__)


# TODO-417 H2 (scope item 4): structured reason for an UNRESOLVABLE
# SupplyCheckResult — a 1:1 mapping keyed by CAUSE SITE (D2's re-verified 7-row
# table). `evidence_label` strings are UNCHANGED at every site (renderer compat)
# — this is a parallel, additive field, never a replacement for the prose.
class SupplyUnresolvableReason(Enum):
    VALIDATOR_REJECTED         = "VALIDATOR_REJECTED"          # line ~433
    SPEC_NOT_EXTRACTED         = "SPEC_NOT_EXTRACTED"          # line ~451
    NEGATIVE_RAIL              = "NEGATIVE_RAIL"               # line ~475
    CONVERTER_VIN_IMPLAUSIBLE  = "CONVERTER_VIN_IMPLAUSIBLE"   # line ~519
    RAIL_NAME_MISMATCH         = "RAIL_NAME_MISMATCH"          # line ~533
    SIBLING_RAIL_MISMATCH      = "SIBLING_RAIL_MISMATCH"       # line ~561 (core-vs-IO)
    WEAK_BRIDGE_PROPAGATION    = "WEAK_BRIDGE_PROPAGATION"     # line ~590
    # An 8th, DISTINCT site — evaluate_supply()'s own baseline "no voltage to
    # evaluate at all" return. NOT one of D2's 7 (those are all *downgrade*
    # sites in this function's per-pin loop, found by grepping the literal
    # `status = "UNRESOLVABLE"` / `status="UNRESOLVABLE"` assignment pattern —
    # this is a `return "UNRESOLVABLE", ...` inside a different function, so
    # that grep structurally could not and did not find it; the P3 census,
    # re-run by the SAME method, still returns exactly 7). Given its own member
    # here for enum completeness (no UNRESOLVABLE SupplyCheckResult should be
    # silently reason-less); excluded from the 7-row cause-site table.
    NET_VOLTAGE_NOT_CONFIRMED  = "NET_VOLTAGE_NOT_CONFIRMED"
    # evaluate_supply's second UNRESOLVABLE return: a matched group with neither a rated max nor an absolute max.
    NO_RATED_CEILING           = "NO_RATED_CEILING"
    # TODO-569: the row's refdes is merged in the netlist (steps/merged_refdes.py).
    MERGED_REFDES              = "MERGED_REFDES"
    # TODO-718: the cache gate refused a field of the bound group (only while cache_gate.ENFORCE).
    CACHE_GATE_REJECTED        = "CACHE_GATE_REJECTED"

from steps.step_05_validator import validate_supply_group, citation_for
from steps.part_class import (
    classify_part, is_ground_or_pad_pin, is_pseudo_part_by_provenance,
    refdes_class, refdes_letters,
)
from steps import pin_match
from steps import package_key
from steps.step_08_checker import is_passive_component, _metadata_key
from steps.step_06_power import (
    _converter_family,
    _VIN_PIN_RE,
    _VOUT_PIN_RE,
    infer_voltage_from_name,
    is_ground_net_deterministic,
)
from steps.passive_traversal import parse_resistor_value

# TODO-21: the canonical supply-pin base is now ONE shared constant, defined in
# steps/passive_traversal.py and consumed identically here, in step_08c
# (POWER_PIN_NAMES) and by the traversal walk itself (POWER_PIN_FUNCTIONS = this
# base | {"VBUS"}). Re-exported under the module-local name so existing importers
# (tests/test_supply_checker.py, out-of-tree scan scripts) keep working. This
# checker's own matching semantics are UNCHANGED — exact membership plus the
# reduce-to-canonical widen below; only the membership list is now shared.
from steps.passive_traversal import SUPPLY_PIN_NAMES


@dataclass
class SupplyCheckResult:
    refdes: str
    part_number: str
    supply_pin_name: str
    supply_pin_id: str
    connected_net: str
    actual_voltage: float | None
    rated_min: float | None
    rated_max: float | None
    rated_abs_max: float | None
    status: str                    # "PASS" | "FAIL" | "WARN" | "UNRESOLVABLE"
    confidence: str
    evidence_label: str
    explanation: str | None
    unresolvable_reason: SupplyUnresolvableReason | None = None
    citation: dict | None = None   # TODO-659: datasheet {page, section, quote} of the deciding bound


# Trailing voltage written with a 'V' (optionally separator-led): _3V3, 1V8, 5V0.
_VOLT_V_SUFFIX_RE = re.compile(r'[_-]?\d+V\d*$')
# Trailing digit run = voltage magnitude or bank/index (optionally separator-led):
# 33 (VCC33), _44 (VCCO_44), _1 (VDDIO_1).
_DIGIT_SUFFIX_RE = re.compile(r'[_-]?\d+$')


def _supply_pin_candidates(name: str) -> set[str]:
    """Reduce-to-canonical candidate generation.

    Given an already-uppercased/stripped pin name, return the set of candidate
    stems obtained by stripping ONLY recognized voltage/bank/side decorations and
    by normalizing separators. The caller tests each candidate against the
    canonical SUPPLY_PIN_NAMES set. This can only ever recognize *decorated forms
    of an already-curated canonical name* — it can never invent a new supply
    prefix (the residual stem must itself be canonical). Arbitrary trailing
    letters are never stripped, so control/sense pins (VCC_EN, VCCO_SENSE,
    VDD_OK, ...) cannot reduce to a canonical stem.
    """
    cands: set[str] = set()
    # Side/rail separator normalization: VCC_A -> VCCA, VCC_B -> VCCB.
    no_sep = name.replace('_', '').replace('-', '')
    variants = {name, no_sep}
    for v in list(variants):
        # Strip trailing voltage-with-V pattern: VIN_3V3 -> VIN, VCC5V0 -> VCC.
        stripped_v = _VOLT_V_SUFFIX_RE.sub('', v)
        if stripped_v != v and stripped_v:
            cands.add(stripped_v)
            cands.add(stripped_v.replace('_', '').replace('-', ''))
        # Strip trailing digit run: VCC33 -> VCC, VCCO_44 -> VCCO.
        stripped_d = _DIGIT_SUFFIX_RE.sub('', v)
        if stripped_d != v and stripped_d:
            cands.add(stripped_d)
            cands.add(stripped_d.replace('_', '').replace('-', ''))
    cands.update(variants)
    return cands


def _unbraced(name) -> str:
    """Delete KiCad subscript braces ("{" and "}") and nothing else: V_{IN} -> V_IN.

    TODO-528: a KiCad subscript pin name never reaches SUPPLY_PIN_NAMES through
    _supply_pin_candidates (which strips "_", "-" and voltage / digit decorations but not
    braces). Precedent: steps/part_class.is_ground_or_pad_pin already deletes both braces.
    """
    return (name or "").replace("{", "").replace("}", "")


def _is_supply_pin(pin_name: str) -> bool:
    """Raw-name supply gate. Brace names (V_{IN}) are deliberately NOT reduced here: the
    brace path lives in _admit_supply_pin (TODO-528), after the group listing."""
    if not pin_name:
        return False
    name = pin_name.upper().strip()
    if not name:
        return False
    # Fast path: exact canonical match (V+, VCC1, VCC2, VDD, ...).
    if name in SUPPLY_PIN_NAMES:
        return True
    # Reduce-to-canonical: a decorated form matches only if, after stripping a
    # recognized voltage/bank/side decoration, the residual stem is canonical.
    return any(c in SUPPLY_PIN_NAMES for c in _supply_pin_candidates(name))


def _pin_name_nominal_voltage(pin_name: str) -> float | None:
    """Best-effort nominal rail voltage encoded in a supply pin NAME.

    Used only by the rail-name/group-mismatch guard below. Returns e.g.
    VDD5 -> 5.0, VCC33 -> 3.3, VIN_3V3 -> 3.3, VCC50 -> 5.0; None when the name
    carries no voltage decoration (VCC, VDD, VCC_A, AVCC, ...).

    The single-/double-digit reading is intentionally permissive (VCC1 -> 1.0)
    because the guard only ever consults this on an already-FAIL/WARN pin and
    only fires when the value EXCEEDS the matched group's max — a benign index
    digit (1, 2) never exceeds a real supply max, so it cannot suppress a real
    over-voltage.
    """
    if not pin_name:
        return None
    name = pin_name.upper().strip()
    # 1. explicit V-form token (3V3, 5V0, 1V8, _3V3, bare 5V): reuse step_06 (TODO-672 D2).
    v = infer_voltage_from_name(name)
    if v is not None:
        return v
    # TODO-672 D5: the trailing-digit readings below apply only to a name with no
    # "_", "-" or whitespace (VDD5, VCC33, VDD18). A ball / bank / index suffix such as
    # VDD_L9 or VDDQ_A1 encodes no rail voltage.
    if re.search(r'[_\-\s]', name):
        return None
    # 2. trailing two-digit decimal-coded magnitude: VCC33->3.3, VDD18->1.8.
    m = re.search(r'(\d{2})$', name)
    if m:
        return int(m.group(1)) / 10.0
    # 3. trailing single digit: VDD5->5.0, VCC3->3.0 (also VCC1->1.0, inert).
    m = re.search(r'(\d)$', name)
    if m:
        return float(m.group(1))
    return None


def _rail_name_group_mismatch(pin_name: str, rated_max: float | None,
                              rated_abs_max: float | None) -> float | None:
    """Rail-name vs matched-group mismatch detector (multi-rail parts).

    When a part exposes several distinctly-named supply rails (e.g. VCC33 *and*
    VDD5) but datasheet extraction captured only ONE power group, every supply
    pin gets matched to that single group. A pin whose NAME implies a higher
    rail than the matched group's operating max is therefore being checked
    against the WRONG rail's spec — asserting over-voltage on it is a false
    positive. Returns the pin's name-implied voltage when it exceeds the matched
    group's max (caller downgrades FAIL/WARN -> UNRESOLVABLE), else None.

    Inert for the M1 witness: VCC33 (name 3.3V) matched to its own 3.3V group
    (max 3.6V) -> 3.3 !> 3.6 -> None -> the real over-voltage FAIL is preserved.
    """
    nominal = _pin_name_nominal_voltage(pin_name)
    if nominal is None:
        return None
    ceiling = rated_max if rated_max is not None else rated_abs_max
    if ceiling is None:
        return None
    return nominal if nominal > ceiling else None


_NEG_RAIL_NAMES = {"V-", "VCC-", "VEE"}


def _norm_rail(s) -> str:
    return re.sub(r"[^A-Z0-9+\-]", "", str(s or "").upper())


def is_negative_rail(group: dict) -> bool:
    """A negative supply rail — rail_name in {V-, VCC-, VEE} (format-tolerant) OR supply_max <= 0.
    Such a group sits at a negative potential; it must never be applied as a positive over-voltage
    ceiling (a `max=0.0` would false-FAIL any positive net). The checker has no bipolar model —
    the honest posture is UNRESOLVABLE (see the caller)."""
    if _norm_rail(group.get("supply_rail_name")) in _NEG_RAIL_NAMES:
        return True
    smax = group.get("supply_max")
    try:
        return smax is not None and float(smax) <= 0
    except (TypeError, ValueError):
        return False


def _range_contains(group: dict, v: float) -> bool:
    try:
        lo, hi = group.get("supply_min"), group.get("supply_max")
        return lo is not None and hi is not None and float(lo) <= v <= float(hi)
    except (TypeError, ValueError):
        return False


def _range_distance(group: dict, v: float) -> float:
    try:
        lo, hi = float(group.get("supply_min")), float(group.get("supply_max"))
    except (TypeError, ValueError):
        return float("inf")
    return (lo - v) if v < lo else (v - hi) if v > hi else 0.0


def _pick_by_voltage(cands: list, v: float | None) -> dict:
    """Among >1 candidate power groups, pick PRINCIPLED (order-independent): the group whose
    [supply_min, supply_max] contains v; if several contain it, the first (they agree v is
    in-range); if NONE contains v, the nearest range (a true over/under-voltage still evaluates
    as such downstream — do NOT demote it); if v is unknown or a single candidate, the first
    (voltage-aware pick impossible → preserve old first-match behaviour)."""
    if v is None or len(cands) == 1:
        return cands[0]
    containing = [g for g in cands if _range_contains(g, v)]
    if containing:
        return containing[0]
    return min(cands, key=lambda g: _range_distance(g, v))


def _log_latent_flip(cands: list, picked: dict, pin_name: str, v) -> None:
    """Telemetry: the voltage-aware pick differing from old first-match is a LATENT flip the
    corpus never triggers today — a nonzero count is the tripwire, logged at debug."""
    if len(cands) > 1 and picked is not cands[0]:
        logger.debug("[step_08b] voltage-aware pick for pin %s @ %sV chose rail %r (old first-match "
                     "would pick %r)", pin_name, v, picked.get("supply_rail_name"),
                     cands[0].get("supply_rail_name"))


def _find_matching_supply_group(pin_name: str, pin_groups_result: dict | None,
                                actual_voltage: float | None = None) -> dict | None:
    if not pin_groups_result:
        return None

    pin_upper = pin_name.upper().strip()
    # TODO-528 D2: a KiCad subscript pin (V_{IN}) also meets a rail named VIN / V_IN in Pass 1.
    # Brace pins only; a brace-free pin compares exactly as before. Rail-name side unchanged.
    pin_keys = {pin_upper}
    if "{" in pin_name or "}" in pin_name:
        ub = _unbraced(pin_name).upper().strip()
        pin_keys |= {ub, ub.replace('_', '').replace('-', '')}
    power = [g for g in pin_groups_result.get("pin_groups", []) if g.get("pin_type") == "power"]

    # Pass 1: exact rail_name == pin_name (the pin's OWN rail). Negatives are KEPT here — a pin
    # naming its own negative rail is routed to UNRESOLVABLE by the caller, not given a 0V ceiling.
    # LLM extractor may return non-string values; coerce defensively.
    exact = [g for g in power if str(g.get("supply_rail_name") or "").upper().strip() in pin_keys]
    if exact:
        picked = _pick_by_voltage(exact, actual_voltage)
        _log_latent_flip(exact, picked, pin_name, actual_voltage)
        return picked

    # Pass 2 fallback: a power group with a usable range, EXCLUDING negative rails so a positive
    # pin never falls back onto a negative group (TL072 V+ must not land on VCC-).
    fallback = [g for g in power
                if g.get("supply_min") is not None and g.get("supply_max") is not None
                and not is_negative_rail(g)]
    if fallback:
        picked = _pick_by_voltage(fallback, actual_voltage)
        _log_latent_flip(fallback, picked, pin_name, actual_voltage)
        return picked

    return None


def _listing_supply_groups(pin, groups_result, comp=None) -> list[dict]:
    """Power groups with a ceiling (supply_max or supply_abs_max) that LIST this pin, by
    the spec-lookup matcher's rule (steps/pin_match.listing_supply_groups, TODO-504):
    exact pin_id / pin_name / symbol name first; failing that, a normalized,
    alternate or number match (a nameless pin, or, when comp is given, a named pin's
    NAME-RELATED bind over comp's pins, TODO-531) admits only when every group it hits is
    a power group with a ceiling. An explicit null example_pins is treated as empty."""
    part_pins = (None if comp is None else
                 [(p.pin_id, p.pin_name, getattr(p, "symbol_name", "")) for p in comp.pins])
    package = (None if comp is None else  # TODO-550: the footprint's document package
               package_key.component_package(comp, package_key.cache_packages(groups_result)))
    return pin_match.listing_supply_groups(pin.pin_id, pin.pin_name or "", groups_result,
                                           symbol_name=getattr(pin, "symbol_name", ""),
                                           part_pins=part_pins, package=package)


def _admit_supply_pin(comp, pin, groups_result) -> list | bool:
    """TODO-484 A-prime supply-pin admission, shared by the sibling loop and the main gate.

    True  — the pin passes the name gate (_is_supply_pin): today's path, unchanged.
    list  — the name gate rejects it; on a part with extracted groups, the power groups
            with a ceiling that list it (non-empty admits; the pin binds to one of THESE,
            never via Pass 1 / Pass 2). Passive refdes, pseudo-parts and ground/pad pin
            names are never admitted this way ([]).
    True (2nd) — TODO-528: a KiCad subscript name (V_{IN}) that no group lists, whose
            brace-deleted form passes _is_supply_pin. Listing keeps precedence; only pins
            that previously got NO supply row change. Ground / pad names never reduce to a
            canonical supply name, so they stay [].
    """
    if _is_supply_pin(pin.pin_name):
        return True
    if (not groups_result or is_passive_component(comp.refdes)
            or is_pseudo_part_by_provenance(comp) or is_ground_or_pad_pin(pin.pin_name)):
        listed = []
    else:
        listed = _listing_supply_groups(pin, groups_result, comp)
    if listed:
        return listed
    if _is_supply_pin(_unbraced(pin.pin_name)):
        return True
    return []


# ── TODO-556 decision 19: a part's own regulator-output / bootstrap pins ───────
# A supply-admitted pin whose name (or, for a numeric pin name, the netlist's libparts
# symbol name, PinIR.symbol_name) carries one of these tokens is the part's OWN
# regulator output, core-capacitor or bootstrap node, not a supply input. When its net
# has no voltage it gets no supply row; it is disclosed per pin in not_checked_pins
# with reason OWN_SUPPLY_PIN. A pin on a net WITH a voltage keeps its row (70 PASS rows
# on the 67-board gate match a token). Bare VREG is not a token (VREG_VIN is an input);
# BST<letter> (DRV8300 BSTA / BSTB / BSTC) is. Measured by the TODO-556 checker build
# recon (todo556_cbr / _c) and the second UNRESOLVABLE analysis (todo556_unres2).
OWN_SUPPLY_PIN_TOKENS = frozenset({
    "VDDCR", "VCAP", "VCAP1", "VCAP2", "VCAP_1", "VCAP_2", "VREGOUT", "REGOUT",
    "VREG_OUT", "VDD_CORE_OUT", "VDDCORE_OUT", "LDO_OUT", "VOUT_LDO", "BST", "BOOT", "BTST",
    "CBOOT", "BOOTSTRAP", "CB", "VBST", "VDDA_OUT", "VDD_OUT", "VCORE_OUT", "DCOUPL",
    "VDDCORE", "VCC_CORE_OUT", "REGIN_OUT",
})
_OWN_BST_RE = re.compile(r"BST[A-Z]")
_OWN_NON_WORD_RE = re.compile(r"[^A-Z0-9_]")
_DIGITS_RE = re.compile(r"\d+")


def own_supply_pin_token(name) -> str | None:
    """The own-pin token a pin name carries, else None. The whole name, then each
    underscore-separated part, is tested (braces deleted, other separators -> "_")."""
    u = _OWN_NON_WORD_RE.sub("_", str(name or "").upper().replace("{", "").replace("}", "")).strip("_")
    for t in [u] + [t for t in u.split("_") if t]:
        if t in OWN_SUPPLY_PIN_TOKENS or _OWN_BST_RE.fullmatch(t):
            return t
    return None


def _own_pin_token(pin, comp=None) -> str | None:
    """Own-pin token from the pin name, or (a numeric name) from its symbol name.

    TODO-612 decision 12: on a CH340-family part (part number starting "CH340") a pin
    whose name or symbol name is V3 (braces, "_" and spaces deleted) gives token "V3":
    V3 is the part's internal 3.3 V regulator output when VCC is 5 V."""
    name = pin.pin_name or ""
    sym = getattr(pin, "symbol_name", "") or ""
    tok = own_supply_pin_token("" if _DIGITS_RE.fullmatch(name.strip()) else name)
    if tok is None and sym and not _DIGITS_RE.fullmatch(sym.strip()):
        tok = own_supply_pin_token(sym)
    if (tok is None and comp is not None
            and str(comp.part_number or "").strip().upper().startswith("CH340")
            and "V3" in (_squash_name(name), _squash_name(sym))):
        tok = "V3"
    return tok


def _squash_name(s) -> str:
    """Upper case with braces, underscores and whitespace deleted (V_{3} -> V3)."""
    return re.sub(r"[{}_\s]", "", str(s or "")).upper()


# ── TODO-612: on-demand voltage for a supply net behind a power path ───────────
# Rulings: TODO-612 Rulings page, round "2026-11-27" (decisions 1-11, all defaults).
# A supply-admitted pin whose net has no voltage, on a part with a supply group, may take
# a voltage worked out here, inside step_08b only (decision 2: 07b and every other
# checker are unchanged). Bridges (decisions 1, 3, 9): a 2-pin diode (drop up to
# DIODE_DROP_MAX_V, a disclosed constant, not part data), inductor / ferrite, solder
# jumper (JP / SJ, unless open: TODO-689) or resistor below 100 ohm, at most two hops;
# never a transistor.
# The voltage is used only when nothing else on the nets walked can source them
# (decision 4); connector pins neither block nor source, and are disclosed (decision 5).
# TODO-689: a JP / SJ part that is open (D1) and has no bridge evidence (D2) passes no
# voltage: it neither sources nor blocks, and is disclosed in open_jumpers (D3).
# The result is an interval [low, high]: the high end is the rail, the low end takes
# every diode drop on the path; several sources widen it (decision 6). A net whose name
# carries a voltage gets nothing (decision 11). No schema change (decision 7).
DIODE_DROP_MAX_V = 1.0
_PP_MAX_HOPS = 2
_PP_CONNECTOR_PREFIXES = frozenset({"J", "P", "CON", "CN", "X", "USB", "EXT", "UEXT", "HDR", "PWR", "H"})
_PP_TESTPOINT_PREFIXES = frozenset({"TP", "TEST", "TESTPOINT"})
_PP_OUT_PINTYPES = frozenset({"output", "power_out"})
_PP_REF_PREFIX_RE = re.compile(r"^([A-Za-z_]+)")
# A voltage in the net name's last "/" part: 3V3, 5V, 12V, 1.8V, 17V, 5.0V1 (decision 11).
_PP_NAME_VOLTAGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])\d+(\.\d+)?V\d*(?![A-Za-z])|(?<![A-Za-z0-9])\d+V\d+(?![A-Za-z])",
    re.IGNORECASE)
_PP_WORD_SPLIT_RE = re.compile(r"[^A-Za-z0-9]+")
_PP_OPEN_WORDS = frozenset({"OPEN", "OPENED"})
_PP_BRIDGE_WORDS = frozenset({"BRIDGED", "CLOSED"})


def _pp_words(text) -> list:
    """Upper-case words: the pieces left after splitting on every non-letter/digit."""
    return [w.upper() for w in _PP_WORD_SPLIT_RE.split(str(text or "")) if w]


def _pp_jumper_state(comp) -> str:
    """TODO-689 D1/D2 for a 2-pin JP / SJ part: "open", "open+bridge" (open, but the
    words BRIDGED / CLOSED or a 0 ohm value say it is bridged) or "not open"."""
    lib = _pp_words(getattr(comp, "libsource_part", ""))
    all_words = set(lib) | set(_pp_words(comp.value)) | set(_pp_words(comp.footprint))
    normally_open = any(a == "JUMPER" and b == "NO" for a, b in zip(lib, lib[1:]))
    if not (all_words & _PP_OPEN_WORDS or normally_open):
        return "not open"
    if all_words & _PP_BRIDGE_WORDS or parse_resistor_value(str(comp.value or "")) == 0:
        return "open+bridge"
    return "open"


_DIODE_ANODE_NAMES = frozenset({"A", "ANODE"})      # TODO-750 D1
_DIODE_CATHODE_NAMES = frozenset({"K", "C", "CATHODE"})

_PP_KIND_TEXT = {"D": "a diode", "L": "an inductor / ferrite", "JP": "a jumper", "R": "a resistor"}


@dataclass
class PowerPathResult:
    """outcome: DERIVED | BLOCKED | NAME_GUARD | NO_SOURCE. low / high are set for
    DERIVED. paths: one text per source (rail first). blockers: why nothing was derived
    (BLOCKED). connectors: "J4 pin 39" for every connector pin on a walked net.
    open_jumpers: "JP1, an open jumper to /VSYS, passes no voltage" for every open
    jumper met (TODO-689)."""
    outcome: str
    low: float | None = None
    high: float | None = None
    paths: tuple = ()
    blockers: tuple = ()
    connectors: tuple = ()
    open_jumpers: tuple = ()
    has_diode: bool = False


def _pp_prefix(ref) -> str:
    m = _PP_REF_PREFIX_RE.match(str(ref or ""))
    return m.group(1).upper() if m else ""


class PowerPathWalker:
    """The TODO-612 walk over one board's netlist. Built once per board; derive() is
    memoised per (net, the refdes skipped there)."""

    def __init__(self, components, nets, pintypes, ground_nets, voltage_for):
        from steps.net_name_utils import normalize_net_name
        self._norm = normalize_net_name
        self._by_ref = {c.refdes: c for c in components}
        self._net_nodes: dict[str, list] = {}
        for n in nets or []:
            self._net_nodes.setdefault(n.name, []).extend(n.pins)
        self._pintypes = pintypes or {}
        if ground_nets is None:
            ground_nets = [n for n in self._net_nodes if is_ground_net_deterministic(n)]
        self._ground = {normalize_net_name(n) for n in ground_nets}
        self._voltage_for = voltage_for
        self._memo: dict = {}
        self._open: set = set()

    def is_ground(self, net) -> bool:
        return self._norm(net) in self._ground

    def derive(self, net: str, own_refs: frozenset) -> PowerPathResult:
        key = (net, own_refs)
        if key not in self._memo:
            self._memo[key] = self._derive(net, own_refs)
        return self._memo[key]

    def _derive(self, net, own_refs) -> PowerPathResult:
        last = str(net or "").strip("/").split("/")[-1]
        if _PP_NAME_VOLTAGE_RE.search(last):
            return PowerPathResult("NAME_GUARD", blockers=(f"the net name carries a voltage ({last})",))
        self._open = set()
        srcs, blk, cons = self._walk(net, set(own_refs), 0, [])
        opened = tuple(sorted(self._open))
        for ref, pin_id in self._net_nodes.get(net, []):
            if ref in own_refs and self._pintypes.get((ref, pin_id)) in _PP_OUT_PINTYPES:
                blk.append(f"{ref} pin {pin_id} on the net is its own "
                           f"{self._pintypes.get((ref, pin_id))} pin")
        cons = tuple(sorted(set(cons)))
        if blk:
            return PowerPathResult("BLOCKED", blockers=tuple(blk), connectors=cons,
                                   open_jumpers=opened,
                                   paths=tuple(self._path_text(s) for s in srcs))
        if not srcs:
            return PowerPathResult("NO_SOURCE", connectors=cons, open_jumpers=opened)
        return PowerPathResult(
            "DERIVED", low=round(min(s[0] for s in srcs), 3), high=round(max(s[1] for s in srcs), 3),
            paths=tuple(sorted({self._path_text(s) for s in srcs})), connectors=cons,
            open_jumpers=opened,
            has_diode=any(k == "D" for s in srcs for _, k in s[3]))

    @staticmethod
    def _path_text(src) -> str:
        lo, hi, rail, hops = src
        steps = []
        for ref, kind in reversed(hops):
            steps.append(f"{ref}, {_PP_KIND_TEXT[kind]}")
        return f"{rail} through " + ", then ".join(steps)

    def _walk(self, net, skip, depth, hops):
        """(sources [(low, high, rail, hops)], blockers [str], connectors [str]) for one
        net. hops: [(refdes, kind)] from the row's net outward."""
        srcs, blk, cons = [], [], []
        seen = set()
        nodes = self._net_nodes.get(net, [])
        for ref, _pin_id in nodes:
            if ref in skip or str(ref).startswith("#") or ref in seen:
                continue
            seen.add(ref)
            comp = self._by_ref.get(ref)
            if comp is None:
                continue
            pins = comp.pins
            here = [p for p in pins if p.net == net]
            other = [p for p in pins if p.net != net]
            pre = _pp_prefix(ref)
            # TODO-748 D1/D3: the class of a capacitor, diode, inductor, bead or
            # resistor comes from the refdes letters, not the first letter. The
            # connector, test-point, transistor and jumper tests stay on `pre`.
            value = str(comp.value or "")
            cls = refdes_class(ref, len(pins), value)
            fp = str(comp.footprint or "").lower()
            if pre in _PP_TESTPOINT_PREFIXES or "testpoint" in fp:
                continue
            if pre in _PP_CONNECTOR_PREFIXES or "connector" in fp or "pinheader" in fp or "pin_header" in fp:
                cons += [f"{ref} pin {p.pin_id}" for p in here]
                continue
            if len(pins) == 2 and other and self.is_ground(other[0].net):
                continue                      # to ground: decoupling, TVS, pull-down
            if cls == "capacitor":
                o = other[0].net if other else None
                if o is None or self._voltage_for(o) is not None:
                    continue
                blk.append(f"{ref}, a capacitor to {o}, which has no voltage")
                continue
            if pre.startswith(("Q", "FET")):
                non_gate_here = [p for p in here if not (p.pin_name or "").strip().upper().startswith("G")]
                non_gate_other = [p for p in other if not (p.pin_name or "").strip().upper().startswith("G")
                                  and not self.is_ground(p.net)]
                if non_gate_here and non_gate_other:
                    blk.append(f"{ref}, a transistor to "
                               f"{', '.join(sorted({p.net for p in non_gate_other}))}")
                continue
            if len(pins) == 2 and other:
                o = other[0].net
                # TODO-750 D1: a D part and a 2-pin CR part are crossed, skipped or
                # blocked by the names of their pins (the test on "LED" in the value
                # stays; LED, LD and DL are not ruled bridges and block).
                if cls == "diode" and "LED" not in value.upper():
                    near = (here[0].pin_name or "").strip().upper()
                    far = (other[0].pin_name or "").strip().upper()
                    near_a, near_c = near in _DIODE_ANODE_NAMES, near in _DIODE_CATHODE_NAMES
                    far_a, far_c = far in _DIODE_ANODE_NAMES, far in _DIODE_CATHODE_NAMES
                    if (near_c or far_a) and not (near_a or far_c):
                        drop, kind = DIODE_DROP_MAX_V, "D"
                    elif (near_a or far_c) and not (near_c or far_a):
                        continue              # the anode is on this net: a clamp, not a source
                    else:
                        blk.append(f"{ref}, a diode to {o} whose direction is unknown "
                                   f"(its pins {here[0].pin_name!r} on this net and "
                                   f"{other[0].pin_name!r} are not named as anode and cathode)")
                        continue
                elif cls in ("bead", "inductor") and "LED" not in value.upper():
                    drop, kind = 0.0, "L"
                elif pre in ("JP", "SJ"):
                    if _pp_jumper_state(comp) == "open":
                        # TODO-689: an open jumper passes no voltage: not a source, not a
                        # blocker, nothing behind it walked; disclosed in open_jumpers
                        self._open.add(f"{ref}, an open jumper to {o}, passes no voltage")
                        continue
                    drop, kind = 0.0, "JP"
                elif cls == "resistor":
                    rv = parse_resistor_value(value)
                    if rv is None:
                        blk.append(f"{ref}, a resistor whose value {value!r} is not read")
                        continue
                    if rv >= 1000.0:
                        continue              # a pull-up or divider: not a source
                    if rv >= 100.0:
                        blk.append(f"{ref}, a {rv:g} ohm resistor to {o}")
                        continue
                    drop, kind = 0.0, "R"
                else:
                    blk.append(f"{ref}, a 2-pin part ({value}) that is not a ruled bridge, to {o}")
                    continue
                step = hops + [(ref, kind)]
                v = self._voltage_for(o)
                if v is not None:
                    v = float(v)
                    srcs.append((v - drop, v, o, step))
                    continue
                if self.is_ground(o):
                    continue
                if depth >= _PP_MAX_HOPS:
                    blk.append(f"{ref} leads on to {o}, beyond two hops")
                    continue
                if depth == _PP_MAX_HOPS - 1:
                    # a second hop to a net with no voltage: anything that could source
                    # it there is beyond two hops, and blocks
                    s2, b2, c2 = self._walk(o, skip | {ref}, depth + 1, step)
                    cons += c2
                    if s2 or b2:
                        blk.append(f"{ref} leads on to {o}, beyond two hops")
                    continue
                s2, b2, c2 = self._walk(o, skip | {ref}, depth + 1, step)
                cons += c2
                if b2:
                    blk += [f"through {ref}: {b}" for b in b2]
                    continue
                srcs += [(lo - drop, hi, rail, hp) for lo, hi, rail, hp in s2]
                continue
            types = {self._pintypes.get((r, p)) for r, p in nodes if r == ref}
            outs = sorted(t for t in types if t in _PP_OUT_PINTYPES)
            if outs:
                blk.append(f"{ref} has a {'/'.join(outs)} pin on {net}")
        return srcs, blk, cons


def evaluate_supply(
    actual_voltage: float | None,
    rated_min: float | None,
    rated_max: float | None,
    rated_abs_max: float | None,
    abs_max_source: str | None = None,
) -> tuple[str, str]:
    """
    Returns (status, evidence_label).

    FAIL: actual > supply_abs_max (damage) or actual > supply_max (out of spec)
    WARN: actual > 0.95 * supply_abs_max (transient overshoot) or actual < supply_min (undervoltage)
    PASS: supply_min <= actual <= supply_max. The PASS label names the bounds the
    datasheet actually gives (TODO-484 R1): both min and max → "within rated range
    {min}V - {max}V"; max only → "within rated max {max}V (datasheet states no rated
    minimum)"; neither, abs-max only → "below supply absolute max {abs}V (datasheet
    states no rated operating range)"; min and max → the range text. A group with
    neither a rated max nor an absolute max (voltage known, no ceiling) is
    UNRESOLVABLE, never PASS; an actual below a given supply_min still WARNs first.

    D2 label shape (TODO-398): every non-UNRESOLVABLE label carries a
    "Confirmed — " prefix (this checker asserts each of these off a
    datasheet-derived pin-group spec, never a heuristic) so step_10_report's
    existing startswith("Confirmed") tier-rewrite fires on cache-drift/
    unverified currency the same way it already does for every other
    checker's "Confirmed —" labels — see _rewrite_for_tier. UNRESOLVABLE
    keeps no prefix, matching this checker's own existing UNRESOLVABLE
    labels elsewhere in this module (though NOT step_08_checker.py's,
    which prefixes "Unresolvable — "; reported as a cross-checker
    convention difference, not changed here). `abs_max_source` is the
    pin-group's own free-text datasheet citation for the abs-max threshold
    (e.g. "Table 6: Voltage characteristics") — appended parenthetically
    only on the two labels that assert against rated_abs_max, and only
    when the caller actually has one; omitted entirely (no "(None)")
    otherwise.
    """
    if actual_voltage is None or not math.isfinite(actual_voltage):
        return "UNRESOLVABLE", "Net voltage not confirmed"

    abs_max_cite = f" ({abs_max_source})" if abs_max_source else ""

    # TODO-671 D2: above the rated max is FAIL before the near-abs-max WARN is considered,
    # so severity never falls as the voltage rises. Above abs max stays FAIL (its own label).
    if rated_abs_max is not None and actual_voltage > rated_abs_max:
        return "FAIL", (
            f"Confirmed — actual {actual_voltage}V exceeds supply absolute max "
            f"{rated_abs_max}V — device damage{abs_max_cite}"
        )

    if rated_max is not None and actual_voltage > rated_max:
        return "FAIL", (
            f"Confirmed — actual {actual_voltage}V exceeds rated supply max "
            f"{rated_max}V — out of spec, likely damage"
        )

    if rated_abs_max is not None and actual_voltage > 0.95 * rated_abs_max:
        return "WARN", (
            f"Confirmed — actual {actual_voltage}V is within 5% of supply abs "
            f"max {rated_abs_max}V — transient overshoot risk{abs_max_cite}"
        )

    if rated_min is not None and actual_voltage < rated_min:
        return "WARN", (
            f"Confirmed — actual {actual_voltage}V is below rated supply min "
            f"{rated_min}V — device may not operate correctly"
        )

    if rated_max is None and rated_abs_max is None:
        return "UNRESOLVABLE", (
            "No rated supply maximum in the part data; supply not evaluated against a ceiling"
        )

    if rated_min is None and rated_max is not None:
        return "PASS", (
            f"Confirmed — supply {actual_voltage}V within rated max {rated_max}V "
            f"(datasheet states no rated minimum)"
        )
    if rated_max is None and rated_abs_max is not None:
        return "PASS", (
            f"Confirmed — supply {actual_voltage}V below supply absolute max "
            f"{rated_abs_max}V (datasheet states no rated operating range)"
        )
    return "PASS", (
        f"Confirmed — supply {actual_voltage}V within rated range "
        f"{rated_min}V - {rated_max}V"
    )


def _supply_citation_key(status, lo, hi, rated_min, rated_max, rated_abs_max):
    """TODO-659 R1: the group field that decided an evaluate_supply / interval verdict
    (status is the evaluator's own, before any later relabel). lo == hi == the actual
    voltage for a point evaluation. None when no bound decided it."""
    if status == "FAIL":
        if rated_abs_max is not None and lo > rated_abs_max:
            return "supply_abs_max"
        if rated_max is not None and lo > rated_max:
            return "supply_max"
        return None
    if status == "WARN":
        if rated_abs_max is not None and hi > 0.95 * rated_abs_max:
            return "supply_abs_max"
        if rated_min is not None and lo < rated_min:
            return "supply_min"
        if rated_max is not None and hi > rated_max:
            return "supply_max"
        return None
    if status == "PASS":
        return "supply_max" if rated_max is not None else (
            "supply_abs_max" if rated_abs_max is not None else None)
    return None


def evaluate_supply_interval(
    pp: "PowerPathResult",
    rated_min: float | None,
    rated_max: float | None,
    rated_abs_max: float | None,
    abs_max_source: str | None = None,
) -> tuple[str, str]:
    """TODO-612 decision 6: judge a derived interval [pp.low, pp.high].

    FAIL only when the low end is above the rated max or the absolute max (certain);
    PASS only when the whole interval is inside [rated_min, rated_max] and the high end
    is at most 0.95 x absolute max; WARN otherwise (the interval straddles a bound).
    No rated max and no absolute max: UNRESOLVABLE, as evaluate_supply. The label names
    the interval and the path (decision 7); it starts "Assumed — " when a diode drop is
    assumed, else "Confirmed — "."""
    lo, hi = pp.low, pp.high
    head = "Assumed — " if pp.has_diode else "Confirmed — "
    span = f"{hi}V" if lo == hi else f"{lo}-{hi}V"
    where = f"supply {span} derived from {'; '.join(pp.paths)}"
    if pp.has_diode:
        where += f" (diode drop up to {DIODE_DROP_MAX_V}V assumed)"
    if pp.connectors:
        where += (f"; also on {', '.join(pp.connectors)}: a supply fed there is not checked")
    if pp.open_jumpers:
        where += f"; {'; '.join(pp.open_jumpers)}"
    abs_cite = f" ({abs_max_source})" if abs_max_source else ""
    if rated_max is None and rated_abs_max is None:
        return "UNRESOLVABLE", (
            "No rated supply maximum in the part data; supply not evaluated against a ceiling"
            f" — {where}")
    if rated_abs_max is not None and lo > rated_abs_max:
        return "FAIL", (f"{head}{where}: even the low end exceeds supply absolute max "
                        f"{rated_abs_max}V — device damage{abs_cite}")
    if rated_max is not None and lo > rated_max:
        return "FAIL", (f"{head}{where}: even the low end exceeds rated supply max "
                        f"{rated_max}V — out of spec, likely damage")
    problems = []
    if rated_min is not None and lo < rated_min:
        problems.append(f"the low end is below rated supply min {rated_min}V")
    if rated_max is not None and hi > rated_max:
        problems.append(f"the high end exceeds rated supply max {rated_max}V")
    if rated_abs_max is not None and hi > 0.95 * rated_abs_max:
        problems.append(f"the high end is within 5% of supply abs max {rated_abs_max}V{abs_cite}")
    if problems:
        return "WARN", f"{head}{where}: {'; '.join(problems)}"
    if rated_min is not None and rated_max is not None:
        bound = f"within rated range {rated_min}V - {rated_max}V"
    elif rated_max is not None:
        bound = f"within rated max {rated_max}V (datasheet states no rated minimum)"
    else:
        bound = (f"below supply absolute max {rated_abs_max}V (datasheet states no rated "
                 f"operating range)")
    return "PASS", f"{head}{where}: {bound}"


# ── Fix β / Option A: reject topologically-implausible converter VIN voltages ──
# Gemma misclassifies a converter's voltage-free, role-named VIN net (e.g.
# /Boost Converter Vin) by grabbing the board's dominant rail — on a boost that
# is the OUTPUT, producing a confident-but-wrong overvoltage FAIL. Prompt
# enrichment (Option D) does not move Gemma3:4b (see corpus_results/
# fix_beta_validation.md), so we reject the value deterministically *after*
# inference: a converter-VIN voltage that violates the part's rated input window
# (or, for a boost, is ≥ a known VOUT rail) is downgraded FAIL → UNRESOLVABLE
# rather than trusted. We deliberately do NOT fabricate a clamped number.
#
# Scope guard: only fires when the net name carries no deterministic voltage
# token (infer_voltage_from_name is None) — a named rail like P12V/P3V3 is
# trustworthy and is never second-guessed. Across the v2_10.2 corpus this
# affects only flight-computer U8.

def _ic_vout_voltage(comp, confirmed_voltages: dict) -> float | None:
    """Voltage of the converter's VOUT rail, if exactly one is known."""
    volts = {
        confirmed_voltages[p.net]
        for p in comp.pins
        if _VOUT_PIN_RE.match((p.pin_name or "").strip())
        and p.net in confirmed_voltages
    }
    return next(iter(volts)) if len(volts) == 1 else None


def _converter_vin_voltage_implausible(
    comp,
    pin,
    actual_voltage: float | None,
    rated_max: float | None,
    rated_abs_max: float | None,
    confirmed_voltages: dict,
) -> str | None:
    """Return a reason string if `actual_voltage` on this converter's VIN pin is
    topologically implausible (Gemma likely read the output rail), else None."""
    if actual_voltage is None:
        return None
    family = _converter_family(comp.part_number)
    if family is None:
        return None
    if not _VIN_PIN_RE.match((pin.pin_name or "").strip()):
        return None
    # Trust deterministically voltage-named rails; only adjudicate voltage-free
    # role-named nets (the diagnosed Gemma failure mode).
    if infer_voltage_from_name(pin.net) is not None:
        return None
    if rated_abs_max is not None and actual_voltage > rated_abs_max:
        return (f"converter VIN {actual_voltage}V exceeds rated input abs-max "
                f"{rated_abs_max}V — implausible for a {family} input; "
                f"Gemma likely misread the output rail")
    if rated_max is not None and actual_voltage > rated_max:
        return (f"converter VIN {actual_voltage}V exceeds rated input max "
                f"{rated_max}V — implausible for a {family} input; "
                f"Gemma likely misread the output rail")
    if family == "boost":
        vout = _ic_vout_voltage(comp, confirmed_voltages)
        if vout is not None and actual_voltage >= vout:
            return (f"boost VIN {actual_voltage}V ≥ VOUT {vout}V — "
                    f"topologically impossible for a boost input; "
                    f"Gemma likely misread the output rail")
    return None


def check_component_supplies(
    components: list,
    pin_groups: dict,           # part_number → pin_groups_result
    confirmed_voltages: dict,   # net_name → voltage_v
    derived_provenance: dict | None = None,  # net → {confidence, rail, voltage, bridge, bridge_type}
    *,
    not_checked_pins_out: list | None = None,
    not_checked_out: list | None = None,
    nets: list | None = None,
    pintypes: dict | None = None,
    ground_nets: list | None = None,
) -> list[SupplyCheckResult]:
    """not_checked_pins_out, when given, is extended with one OWN_SUPPLY_PIN dict per
    supply-admitted pin skipped by the own-pin rule (TODO-556 decision 19; the CH340
    V3 pin, TODO-612 decision 12).

    TODO-556 decision 27: a part classify_part classes as a connector gets no supply
    rows (a connector has no supply spec). not_checked_out, when given, is extended with
    one NON_IC_PART dict (checker "supply") per such part that has a supply-admitted pin.

    TODO-608: a pin admitted only because a supply group lists it (not by its name) gets
    no row when its net is a ground net (ground_nets, else step_06's ground-name rule).

    TODO-612: with nets given (the netlist's NetIR list; pintypes and ground_nets as in
    NetlistIR), a supply-admitted pin on a net with no voltage may take a voltage
    through a power path (PowerPathWalker, evaluate_supply_interval). Without nets the
    walk is off."""
    from steps.net_name_utils import normalize_net_name
    results = []
    derived_provenance = derived_provenance or {}
    _norm_prov = {normalize_net_name(n): p for n, p in derived_provenance.items()}

    def _voltage_for(net):
        v = confirmed_voltages.get(net)
        if v is not None:
            return v
        nn = normalize_net_name(net)
        for key, val in confirmed_voltages.items():
            if normalize_net_name(key) == nn:
                return val
        return None

    _ground_norm = None if ground_nets is None else {normalize_net_name(n) for n in ground_nets}

    def _is_ground_net(net) -> bool:
        if _ground_norm is not None:
            return normalize_net_name(net) in _ground_norm
        return is_ground_net_deterministic(net or "")

    walker = None
    supply_refs_by_net: dict[str, set] = {}
    if nets is not None:
        walker = PowerPathWalker(components, nets, pintypes, ground_nets, _voltage_for)
        # the parts that take supply from each net: skipped by the walk (decision 4)
        for c in components:
            cls = classify_part(c)
            if cls is not None and cls[0] == "connector":
                continue
            gr = pin_groups.get(_metadata_key(c))  # TODO-666
            for p in c.pins:
                if p.net and _admit_supply_pin(c, p, gr):
                    supply_refs_by_net.setdefault(p.net, set()).add(c.refdes)

    for comp in components:
        pn = comp.part_number
        groups_result = pin_groups.get(_metadata_key(comp))  # TODO-666

        part_cls = classify_part(comp)
        if part_cls is not None and part_cls[0] == "connector":
            # TODO-556 decision 27: TODO-554's non-IC rule, applied to supply.
            skipped = [p for p in comp.pins if _admit_supply_pin(comp, p, groups_result)]
            if skipped and not_checked_out is not None:
                not_checked_out.append({
                    "refdes": comp.refdes, "part_number": pn,
                    "part_class": part_cls[0], "class_evidence": part_cls[1],
                    "checker": "supply", "reason": "NON_IC_PART",
                    "nets": sorted({p.net for p in skipped}), "pins_with_rows": 0,
                })
            continue

        # Sibling supply rails on this part: {net → voltage} across all its supply
        # pins. Used by the rail/group-mismatch guard to tell a genuine
        # undervoltage from a wrong-rail binding (a distinct sibling rail that the
        # matched group actually describes). Computed per-part, not per-pin.
        sibling_rails: dict[str, float] = {}
        for sp in comp.pins:
            if _admit_supply_pin(comp, sp, groups_result):
                sv = _voltage_for(sp.net)
                if sv is not None:
                    sibling_rails[sp.net] = sv

        for pin in comp.pins:
            admit = _admit_supply_pin(comp, pin, groups_result)
            if not admit:
                continue
            if admit is not True and _is_ground_net(pin.net):
                # TODO-608: a group lists the pin (e.g. a numeric GND pin whose symbol
                # name is GND, listed in a module's VDD33 group), but it sits on a
                # ground net: a ground pin, not a supply input. No row.
                continue

            actual_voltage = _voltage_for(pin.net)

            if actual_voltage is None:
                own_tok = _own_pin_token(pin, comp)
                if own_tok is not None:
                    # TODO-556 decision 19: the part's own regulator / bootstrap node on
                    # a net with no voltage: no supply row, disclosed per pin.
                    if not_checked_pins_out is not None:
                        entry = {"refdes": comp.refdes, "part_number": pn,
                                 "pin_name": pin.pin_name, "net": pin.net,
                                 "checker": "supply", "reason": "OWN_SUPPLY_PIN",
                                 "token": own_tok}
                        sym = getattr(pin, "symbol_name", "") or ""
                        if sym and sym != pin.pin_name:
                            entry["symbol_name"] = sym
                        not_checked_pins_out.append(entry)
                    continue

            # TODO-671 D1: a pin that groups LIST (example_pins) is compared only against the
            # groups that list it, any-of (the one holding the rail, else the nearest). The
            # listing precedes the rail-name pass; a pin no group lists keeps the old pick.
            if admit is True:
                if (not groups_result or is_passive_component(comp.refdes)
                        or is_pseudo_part_by_provenance(comp)
                        or is_ground_or_pad_pin(pin.pin_name)):
                    listed_groups = []
                else:
                    listed_groups = _listing_supply_groups(pin, groups_result, comp)
            else:
                listed_groups = admit

            def _bind(v):
                if not listed_groups:
                    return _find_matching_supply_group(pin.pin_name, groups_result, v)
                g = _pick_by_voltage(listed_groups, v)
                _log_latent_flip(listed_groups, g, pin.pin_name, v)
                return g

            # TODO-612: a net with no voltage on a part that has a usable supply group
            # may take a voltage through a power path; the group is then bound by the
            # interval's high end (the voltage-aware pick).
            power_path = None
            if actual_voltage is None and walker is not None:
                probe = _bind(None)
                if (probe is not None and validate_supply_group(probe).ok
                        and not is_negative_rail(probe)):
                    power_path = walker.derive(
                        pin.net, frozenset(supply_refs_by_net.get(pin.net, ())))
            derived = power_path if (power_path is not None
                                     and power_path.outcome == "DERIVED") else None
            if derived is not None:
                actual_voltage = derived.high

            group = _bind(actual_voltage)

            if group is not None:
                supply_val = validate_supply_group(group)
                if not supply_val.ok:
                    results.append(SupplyCheckResult(
                        refdes=comp.refdes,
                        part_number=pn,
                        supply_pin_name=pin.pin_name,
                        supply_pin_id=pin.pin_id,
                        connected_net=pin.net,
                        actual_voltage=actual_voltage,
                        rated_min=None,
                        rated_max=None,
                        rated_abs_max=None,
                        status="UNRESOLVABLE",
                        confidence="low",
                        evidence_label=f"[validator:{supply_val.reason}] {supply_val.evidence}",
                        explanation=None,
                        unresolvable_reason=(SupplyUnresolvableReason.CACHE_GATE_REJECTED
                                             if supply_val.reason == "cache_gate_rejected"
                                             else SupplyUnresolvableReason.VALIDATOR_REJECTED),
                    ))
                    continue

            if group is None:
                results.append(SupplyCheckResult(
                    refdes=comp.refdes,
                    part_number=pn,
                    supply_pin_name=pin.pin_name,
                    supply_pin_id=pin.pin_id,
                    connected_net=pin.net,
                    actual_voltage=actual_voltage,
                    rated_min=None,
                    rated_max=None,
                    rated_abs_max=None,
                    status="UNRESOLVABLE",
                    confidence="low",
                    evidence_label="Supply spec not extracted from datasheet",
                    explanation=None,
                    unresolvable_reason=SupplyUnresolvableReason.SPEC_NOT_EXTRACTED,
                ))
                continue

            # Negative supply rail (V-/VCC-/VEE or max<=0): the checker has no bipolar model, so a
            # negative group must not be applied as a positive over-voltage ceiling (max=0.0 would
            # false-FAIL any positive net). Route UNRESOLVABLE — honest, not wrong. Selection already
            # keeps positive pins off negative groups (fallback excludes them); this catches a pin
            # whose OWN rail is the negative one. Verdict-neutral today (no negative group is
            # currently selected for any evaluated net in the corpus).
            if is_negative_rail(group):
                results.append(SupplyCheckResult(
                    refdes=comp.refdes,
                    part_number=pn,
                    supply_pin_name=pin.pin_name,
                    supply_pin_id=pin.pin_id,
                    connected_net=pin.net,
                    actual_voltage=actual_voltage,
                    rated_min=None,
                    rated_max=None,
                    rated_abs_max=None,
                    status="UNRESOLVABLE",
                    confidence="low",
                    evidence_label="Negative supply rail (V-/VCC-/VEE) — no bipolar model; "
                                   "not evaluated as a positive-voltage ceiling",
                    explanation=None,
                    unresolvable_reason=SupplyUnresolvableReason.NEGATIVE_RAIL,
                ))
                continue

            def _to_float(v) -> float | None:
                if v is None:
                    return None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None

            rated_min     = _to_float(group.get("supply_min"))
            rated_max     = _to_float(group.get("supply_max"))
            rated_abs_max = _to_float(group.get("supply_abs_max"))
            abs_max_source = group.get("abs_max_source")

            if derived is not None:
                status, evidence = evaluate_supply_interval(
                    derived, rated_min, rated_max, rated_abs_max, abs_max_source)
            else:
                status, evidence = evaluate_supply(
                    actual_voltage=actual_voltage,
                    rated_min=rated_min,
                    rated_max=rated_max,
                    rated_abs_max=rated_abs_max,
                    abs_max_source=abs_max_source,
                )
            eval_status = status          # TODO-659: the evaluator's verdict, pre-relabel
            if status != "UNRESOLVABLE":
                unresolvable_reason = None
            elif actual_voltage is None:
                unresolvable_reason = SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
                if power_path is not None and (
                        power_path.outcome in ("BLOCKED", "NAME_GUARD")
                        or power_path.open_jumpers):
                    # TODO-612 decision 7: say why no voltage was derived
                    # (TODO-689: an open jumper is named after any blockers)
                    sources = (f"; a path was found ({'; '.join(power_path.paths)})"
                               if power_path.paths else "")
                    why = list(power_path.blockers) + list(power_path.open_jumpers)
                    evidence = f"{evidence} — not derived: {'; '.join(why)}{sources}"
            else:
                unresolvable_reason = SupplyUnresolvableReason.NO_RATED_CEILING

            confidence = "high" if (rated_min is not None and rated_max is not None) else "medium"
            if derived is not None:
                confidence = "medium"         # TODO-612 decision 7
            if actual_voltage is None:
                confidence = "low"
            if unresolvable_reason is SupplyUnresolvableReason.NO_RATED_CEILING:
                confidence = "low"

            # Option A: a converter VIN whose value is topologically implausible
            # (over the rated input window, or — for a boost — ≥ a known VOUT
            # rail) is more likely an inference error than a real defect.
            # Downgrade to UNRESOLVABLE for human review rather than trust it.
            # Fires on the implausible value regardless of the prior PASS/FAIL —
            # a boost VIN ≥ VOUT is wrong even if it lands inside a loose window.
            # Not for a TODO-612 power-path voltage: that comes from the netlist's
            # topology, not from a voltage read off a net name.
            reason = None if derived is not None else _converter_vin_voltage_implausible(
                comp, pin, actual_voltage, rated_max, rated_abs_max,
                confirmed_voltages,
            )
            if reason is not None:
                status = "UNRESOLVABLE"
                confidence = "low"
                evidence = f"[converter-VIN rejected] {reason}"
                unresolvable_reason = SupplyUnresolvableReason.CONVERTER_VIN_IMPLAUSIBLE

            # Rail-name / matched-group mismatch (multi-rail part, single group
            # extracted): a pin whose NAME implies a higher rail than the
            # matched group's max is being checked against the wrong rail's
            # spec — don't assert over-voltage, surface as UNRESOLVABLE. Only
            # downgrades FAIL/WARN; never touches a PASS, so it can only improve
            # precision. Inert on the M1 witness (VCC33 3.3 !> 3.6).
            if status in ("FAIL", "WARN"):
                mismatch_v = _rail_name_group_mismatch(
                    pin.pin_name, rated_max, rated_abs_max)
                if mismatch_v is not None:
                    status = "UNRESOLVABLE"
                    confidence = "low"
                    evidence = (
                        f"[rail-name mismatch] pin '{pin.pin_name}' implies a "
                        f"~{mismatch_v}V rail but the only extracted supply group "
                        f"maxes at {rated_max}V — multi-rail part, this pin's rail "
                        f"spec was not extracted; cannot assert over-voltage"
                    )
                    unresolvable_reason = SupplyUnresolvableReason.RAIL_NAME_MISMATCH

            # Rail/group mismatch, UNDER-voltage direction (core-vs-IO). A WARN
            # "actual < supply_min" can mean either (1) a genuine undervoltage or
            # (2) a wrong-rail binding: a dedicated low rail (e.g. RP2040 DVDD on
            # +1V1=1.1V) matched a group whose range actually describes a DIFFERENT
            # sibling rail on the same multi-rail part (the IO supply). To avoid
            # masking a genuine undervoltage we gate on SIBLING-RAIL CONSISTENCY,
            # not a bare ratio: fire only when another supply pin of this part sits
            # on a different net whose voltage falls inside this matched group's
            # range — proving the group belongs to the sibling rail, so this pin's
            # own (lower) rail spec was never extracted. Likely a module/wrong
            # datasheet (Mode-0). Surface as UNRESOLVABLE, not a false WARN.
            if (status == "WARN" and actual_voltage is not None
                    and rated_min is not None and actual_voltage < rated_min):
                hi = rated_max if rated_max is not None else rated_min
                sibling_in_group = any(
                    snet != pin.net and rated_min <= sv <= hi
                    for snet, sv in sibling_rails.items()
                )
                if sibling_in_group:
                    status = "UNRESOLVABLE"
                    confidence = "low"
                    evidence = (
                        f"[rail/group mismatch: core-vs-IO] pin '{pin.pin_name}' on "
                        f"{pin.net} = {actual_voltage}V, but the matched supply group "
                        f"[{rated_min}-{rated_max}]V fits a different sibling rail on "
                        f"this multi-rail part — this pin's dedicated rail spec was not "
                        f"extracted (likely a module/wrong datasheet); cannot assert "
                        f"undervoltage"
                    )
                    unresolvable_reason = SupplyUnresolvableReason.SIBLING_RAIL_MISMATCH

            # Passive-bridge propagation provenance (Step 7b): the voltage was
            # derived across a series passive, not read off a named rail. Grade
            # the verdict by bridge confidence so a lossy bridge can't masquerade
            # as a clean confirmed PASS.
            prov = derived_provenance.get(pin.net) or _norm_prov.get(normalize_net_name(pin.net))
            if prov is not None and status != "UNRESOLVABLE":
                bridge_desc = f"{prov['rail']} via {prov['bridge']} ({prov['bridge_type']})"
                if prov["confidence"] == "high":
                    # 0Ω/ferrite/inductor — voltage-equivalent; trust the verdict.
                    evidence = f"{evidence} — {prov['voltage']}V propagated from {bridge_desc}"
                else:
                    # MEDIUM (diode ~0.3-0.7V drop): not a confident assertion.
                    if status == "PASS":
                        status = "WARN"
                        confidence = "medium"
                        evidence = (f"[assumed: {bridge_desc}, ~0.3-0.7V drop] {evidence} "
                                    f"— treat as approximate")
                    elif status == "FAIL":
                        status = "UNRESOLVABLE"
                        confidence = "low"
                        evidence = (f"[assumed propagation across {bridge_desc} — too weak "
                                    f"to assert damage] {evidence}")
                        unresolvable_reason = SupplyUnresolvableReason.WEAK_BRIDGE_PROPAGATION

            citation = None
            if status in ("PASS", "WARN", "FAIL") and actual_voltage is not None:
                _lo = derived.low if derived is not None else actual_voltage
                _ck = _supply_citation_key(eval_status, _lo, actual_voltage,
                                           rated_min, rated_max, rated_abs_max)
                if _ck is not None:
                    citation = citation_for(group.get("citations"), _ck)

            results.append(SupplyCheckResult(
                refdes=comp.refdes,
                part_number=pn,
                supply_pin_name=pin.pin_name,
                supply_pin_id=pin.pin_id,
                connected_net=pin.net,
                actual_voltage=actual_voltage,
                rated_min=rated_min,
                rated_max=rated_max,
                rated_abs_max=rated_abs_max,
                status=status,
                confidence=confidence,
                evidence_label=evidence,
                explanation=None,
                unresolvable_reason=unresolvable_reason,
                citation=citation,
            ))

    return results
