import copy as _copy
import logging
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple
from steps.step_02_parser import NetIR, NetlistIR
from steps.step_05_validator import ValidatedPinSpec, citation_for
from steps.step_06_power import POWER_NET_RE, GROUND_NET_RE
from steps.part_class import classify_part, refdes_class
from steps import pin_supply_map
from steps import pin_match
from steps import package_key
from trace.writer import write_trace

logger = logging.getLogger(__name__)

PASSIVE_REFDES_RE = re.compile(
    r'^(?:'
    r'R|RN|C|CN|L|FB|D|LED|F|T|TR|Y|XTAL|XT|'   # passives + resistor/cap networks
    r'Q|QN|'                                       # discrete transistors / MOSFETs
    r'J|P|CON|X|'                                  # connectors (CN stays in passives above)
    r'PPTC|FUSE|PTC|NTC|'                          # polyfuses, fuses, thermistors
    r'SW|BTN|KEY|PB|'                              # switches
    r'TP|FID|MH|H'                                 # test points, fiducials, mounting holes
    r')(?:\d+|\?)',                                # "?" = unannotated (TODO-554)
    re.IGNORECASE
)


def _normalize_net_name(name: str) -> str:
    from steps.net_name_utils import normalize_net_name
    return normalize_net_name(name)


def is_passive_component(refdes: str) -> bool:
    """Returns True if refdes belongs to a component that cannot be a voltage driver."""
    return bool(PASSIVE_REFDES_RE.match(refdes))


def _is_resistor_part(comp) -> bool:
    """TODO-764 F4: a resistor or resistor network by the shared rule
    (part_class.refdes_class, TODO-748): RP1, RPU1, RS1, RB1, RM1 as well as R1, RN1."""
    return refdes_class(comp.refdes, len(comp.pins), getattr(comp, "value", None)) == "resistor"


def _is_passive_part(comp) -> bool:
    """A part that cannot drive a net and is never a signal endpoint: the refdes regex
    (its own job) or a resistor by the shared refdes rule (TODO-764 F4)."""
    return is_passive_component(comp.refdes) or _is_resistor_part(comp)


def _is_user_nonrail(net_name: str, ir) -> bool:
    """TODO-764 F3: the user declared this net not a rail (rail map is_rail false,
    carried by step_06 as ir.rail_map_nonrail)."""
    return net_name in (getattr(ir, "rail_map_nonrail", None) or ())


# Fix 3: confidence helpers
CONFIDENCE_RANK = {"high": 2, "medium": 1, "low": 0}


def combined_confidence(
    driver_conf: str | None,
    receiver_conf: str | None,
) -> str:
    """Returns weaker of driver and receiver confidence. None → 'low'."""
    if driver_conf is None or receiver_conf is None:
        return "low"
    return min(
        [driver_conf, receiver_conf],
        key=lambda c: CONFIDENCE_RANK.get(c, 0),
    )


# v2_10.4: provenance-calibrated driver confidence.
# Two provenance dimensions feed drv_conf:
#   - rail-classification provenance (step_06 PowerRail source/confidence),
#     carried past step_07's flatten via a parallel net→RailProvenance dict
#     built at the call sites;
#   - power-domain resolution provenance (which branch of _resolve_power_domain
#     produced the voltage).
# They are combined weakest-link via combined_confidence / CONFIDENCE_RANK.
class RailProvenance(NamedTuple):
    source: str        # "deterministic" | "gemma" | ...
    confidence: str    # "high" | "medium" | "low"


class PowerDomainResolution(NamedTuple):
    voltage: float
    net: str
    resolution: str    # "single_vcc" | "unanimous_rails" | "pin_supply_map"
    # TODO-415: for "pin_supply_map", the supply pin and the datasheet citation
    # the voltage rests on; appended to the row's evidence label.
    detail: "str | None" = None


# A resolution listed here means "we know this voltage is the pin's"; the
# weakest-link combination already catches a flaky (low-confidence) rail.
# pin_supply_map (TODO-415): the pin's supply is named by a datasheet-cited rule.
# unanimous_rails (TODO-415 Rulings decision 19): several confirmed supply pins
# that all show one voltage are as certain as one; the entry was missing, so
# such drivers read low.
# A resolution not listed reads as low.
_RESOLUTION_CONF = {"single_vcc": "high", "unanimous_rails": "high",
                    "pin_supply_map": "high"}


def _driver_confidence(rail_prov: "RailProvenance | None", resolution: str) -> str:
    """Weakest-link of rail-classification confidence and power-domain
    resolution confidence. Missing rail provenance → 'low' (conservative)."""
    rail_conf = rail_prov.confidence if rail_prov else "low"
    res_conf = _RESOLUTION_CONF.get(resolution, "low")
    return combined_confidence(rail_conf, res_conf)


# Fix 4: correct VIH_min/VIH_max/abs_max semantics
def evaluate_compatibility(
    driver_voltage: float,
    receiver_VIH_min: float | None,
    receiver_VIH_max: float | None,
    receiver_abs_max: float | None,
) -> tuple[str, str]:
    """
    Returns (status, evidence_label).

    FAIL: driver_voltage > abs_max, or (no abs_max and > VIH_max)
    WARN: driver_voltage > 0.95 * absolute_max_voltage  (transient overshoot risk)
    WARN: driver_voltage < VIH_min for HIGH signals  (signal won't register)
    PASS: otherwise

    VIH_min is a LOWER bound — never used as an upper limit.

    TODO-673 C5d: UNRESOLVABLE when the bounds are rejected (non-finite or
    conflicting) or when only a minimum applies and it is met (no applicable
    ceiling); the label then states the minimum-test result.
    """
    status, label, _reason = _evaluate_bounds(
        driver_voltage, receiver_VIH_min, receiver_VIH_max, receiver_abs_max)
    return status, label


def _finite(v) -> bool:
    return v is not None and isinstance(v, (int, float)) and math.isfinite(v)


def _bounds_problem(VIH_min, VIH_max, abs_max) -> "str | None":
    """TODO-673 C5d: why a receiver's extracted bounds cannot be used, else None.
    A bound that is present must be finite; a minimum above a ceiling, or VIH_max
    above the absolute maximum, conflicts."""
    bad = [n for n, v in (("VIH_min", VIH_min), ("VIH_max", VIH_max),
                          ("absolute max", abs_max)) if v is not None and not _finite(v)]
    if bad:
        return "non-finite " + ", ".join(bad)
    if VIH_min is not None and VIH_max is not None and VIH_min > VIH_max:
        return f"VIH_min {VIH_min}V above VIH_max {VIH_max}V"
    if VIH_min is not None and abs_max is not None and VIH_min > abs_max:
        return f"VIH_min {VIH_min}V above absolute max {abs_max}V"
    if VIH_max is not None and abs_max is not None and VIH_max > abs_max:
        return f"VIH_max {VIH_max}V above absolute max {abs_max}V"
    return None


def _evaluate_bounds(driver_voltage, receiver_VIH_min, receiver_VIH_max, receiver_abs_max):
    """(status, label, reason) — evaluate_compatibility with the TODO-673 C5d
    reason: None for PASS/WARN/FAIL, RECEIVER_SPECS_UNRESOLVED for rejected bounds,
    RECEIVER_SPECS_NOT_EXTRACTED for a met minimum with no applicable ceiling."""
    problem = _bounds_problem(receiver_VIH_min, receiver_VIH_max, receiver_abs_max)
    if problem is not None:
        return "UNRESOLVABLE", f"receiver bounds rejected: {problem}", \
            SignalUnresolvableReason.RECEIVER_SPECS_UNRESOLVED
    if receiver_abs_max is not None:
        if driver_voltage > receiver_abs_max:
            return "FAIL", (
                f"driver {driver_voltage}V exceeds receiver "
                f"absolute max {receiver_abs_max}V"
            ), None
        if driver_voltage > 0.95 * receiver_abs_max:
            return "WARN", (
                f"driver {driver_voltage}V is within 5% of receiver "
                f"absolute max {receiver_abs_max}V — transient overshoot risk"
            ), None

    if receiver_abs_max is None and receiver_VIH_max is not None:
        if driver_voltage > receiver_VIH_max:
            return "FAIL", (
                f"driver {driver_voltage}V exceeds receiver "
                f"VIH_max {receiver_VIH_max}V"
            ), None
        if driver_voltage > 0.95 * receiver_VIH_max:
            return "WARN", (
                f"driver {driver_voltage}V is within 5% of receiver "
                f"VIH_max {receiver_VIH_max}V"
            ), None

    if receiver_VIH_min is not None:
        if driver_voltage < receiver_VIH_min:
            return "WARN", (
                f"driver {driver_voltage}V is below receiver VIH_min {receiver_VIH_min}V "
                f"— signal may not register as logic HIGH"
            ), None
        if receiver_abs_max is None and receiver_VIH_max is None:
            # TODO-673 C5d: a met minimum with no applicable ceiling proves nothing
            # about overvoltage (24 V meets a 2.0 V minimum too).
            return "UNRESOLVABLE", (
                f"driver {driver_voltage}V: minimum threshold {receiver_VIH_min}V "
                f"met=True; applicable ceiling unknown (no VIH_max or absolute max)"
            ), SignalUnresolvableReason.RECEIVER_SPECS_NOT_EXTRACTED

    return "PASS", f"driver {driver_voltage}V within receiver limits", None


class SignalUnresolvableReason(Enum):
    """Why a signal row is UNRESOLVABLE (TODO-557 / TODO-558 section 5). The
    human-readable text for the row is CheckResult.unresolvable_detail."""
    NO_DRIVER_VOLTAGE_NO_RECEIVER_SPECS = "NO_DRIVER_VOLTAGE_NO_RECEIVER_SPECS"
    DRIVER_NO_DATASHEET = "DRIVER_NO_DATASHEET"
    DRIVER_NO_CONFIRMED_RAIL = "DRIVER_NO_CONFIRMED_RAIL"
    DRIVER_DOMAIN_AMBIGUOUS = "DRIVER_DOMAIN_AMBIGUOUS"
    RECEIVER_SPECS_NOT_EXTRACTED = "RECEIVER_SPECS_NOT_EXTRACTED"
    DRIVER_NOT_PUSH_PULL = "DRIVER_NOT_PUSH_PULL"
    RECEIVER_DEFAULT_GROUP = "RECEIVER_DEFAULT_GROUP"
    RECEIVER_SPECS_UNRESOLVED = "RECEIVER_SPECS_UNRESOLVED"
    NO_DRIVER_ON_NET = "NO_DRIVER_ON_NET"
    MERGED_REFDES = "MERGED_REFDES"  # TODO-569: driver or receiver refdes is merged
    RECEIVER_IS_OUTPUT = "RECEIVER_IS_OUTPUT"  # TODO-596: the receiver pin is an output
    CACHE_GATE_REJECTED = "CACHE_GATE_REJECTED"  # TODO-718: the cache gate refused a receiver field


@dataclass
class CheckResult:
    net_name: str
    status: str           # "PASS" | "FAIL" | "WARN" | "UNRESOLVABLE"
    driver_refdes: str | None
    driver_voltage: float | None
    driver_voltage_source: str
    receiver_refdes: str
    receiver_pin_name: str
    receiver_VIH_max: float | None
    receiver_abs_max: float | None
    receiver_confidence: str
    driver_confidence: str
    combined_confidence: str
    evidence_label: str
    unresolvable_reason: SignalUnresolvableReason | None
    receiver_VIH_min: float | None = None   # Fix 4: stored separately from VIH_max
    unresolvable_detail: str | None = None  # TODO-557: the prose for unresolvable_reason
    driver_pin_name: str | None = None      # TODO-557: the driver's pin on this net
    driver_selection: str | None = None     # TODO-557: how the driver was chosen
    receiver_pin_id: str | None = None      # TODO-673/582: receiver physical pin number
    driver_pin_id: str | None = None        # TODO-673/582: driver physical pin number
    citation: dict | None = None            # TODO-659: datasheet {page, section, quote} of the deciding bound


# Pin names that indicate a VCC/power supply pin
_VCC_NAMES = {"vcc", "vdd", "avdd", "dvdd", "vbat", "v+", "pwr"}
_GND_NAMES = {"gnd", "vss", "agnd", "dgnd", "v-", "gnd_ref"}
_OUTPUT_TYPES = {"output", "bidirectional", "digital_output"}
_INPUT_TYPES = {"input", "bidirectional", "digital_input", "analog"}


def _is_power_pin(pin_name: str) -> bool:
    return pin_name.lower() in _VCC_NAMES or pin_name.lower().startswith("vcc") or pin_name.lower().startswith("vdd")


def _is_gnd_pin(pin_name: str) -> bool:
    return pin_name.lower() in _GND_NAMES


def _first_component(ir: NetlistIR, refdes: "str | None"):
    """The first component carrying refdes, or None."""
    return next((c for c in ir.components if c.refdes == refdes), None) if refdes else None


# TODO-673 C5a: name tokens of an enable, sense or other control input. Such a pin
# tied to a rail states the rail's voltage at that pin, not the supply of the
# part's signal pins, so alone it never sets or changes a domain.
_CONTROL_TOKENS = frozenset({
    "EN", "ENA", "ENABLE", "ON", "OFF", "CE", "SHDN", "SHUTDOWN", "SD", "STBY",
    "STANDBY", "SLEEP", "INH", "RUN", "SENSE", "SNS", "FB", "ADJ", "SET", "PG",
    "PGOOD", "PGD", "OK", "DET", "MODE", "SEL", "CFG", "RST", "RESET", "BOOT", "UVLO",
})


def _is_numeric_pin(pin) -> bool:
    """A pin with no name of its own: pin_match.pin_names is empty, or every name
    is a bare number."""
    names = pin_match.pin_names(pin.pin_id, pin.pin_name, getattr(pin, "symbol_name", ""))
    return all(n.strip().isdigit() for n in names)


def _is_control_name(pin) -> bool:
    """A board or symbol name with an enable/sense/control token (KiCad markup
    and an active-low leading N removed, a trailing index ignored): EN, VCC_EN,
    ~{SHDN}, nCE, SENSE+, FB1."""
    for n in pin_match.pin_names(pin.pin_id, pin.pin_name, getattr(pin, "symbol_name", "")):
        for tok in re.split(r"[^A-Z0-9]+", pin_match.norm(n)):
            tok = re.sub(r"\d+$", "", tok)
            if tok in _CONTROL_TOKENS or (tok.startswith("N") and tok[1:] in _CONTROL_TOKENS):
                return True
    return False


def _package_power_pin(pin, cache: dict, package: "str | None") -> bool:
    """TODO-673 C5a: a numeric pin is supply evidence only with package-specific
    validation: the part's resolved package has exactly one power-typed pin group
    that lists this pin number for that package."""
    if not cache or not package:
        return False
    pid = pin_match.norm(pin.pin_id)
    owners = []
    for g in cache.get("pin_groups") or []:
        bp = g.get("example_pins_by_package") if isinstance(g, dict) else None
        pairs = bp.get(package) if isinstance(bp, dict) else None
        for e in pairs or []:
            kind, num, _name = pin_match.split_entry(e)
            if kind == "pair" and pin_match.norm(num) == pid:
                owners.append(g)
                break
    return len(owners) == 1 and owners[0].get("pin_type") == "power"


def _component_evidence(comp, pin_groups: "dict | None") -> "set[str]":
    """TODO-673 C5a: pin_ids of `comp` that may serve as supply-domain evidence in
    the part-level fallback. Excluded: a numeric pin (no name of its own) without
    package-specific validation (_package_power_pin); a pin whose name is an
    enable/sense/control name (_is_control_name); a pin the part's served cache
    positively matches (S1-S3 or the name-related number bind) to a group that is
    not power-typed. Every other pin keeps the pre-TODO-673 membership."""
    cache = pin_groups.get(_metadata_key(comp)) if pin_groups else None
    package = (package_key.component_package(comp, package_key.cache_packages(cache))
               if cache else None)
    part_pins = [(p.pin_id, p.pin_name, getattr(p, "symbol_name", "")) for p in comp.pins]
    out: set[str] = set()
    for pin in comp.pins:
        if _is_numeric_pin(pin):
            if _package_power_pin(pin, cache, package):
                out.add(pin.pin_id)
            continue
        if _is_control_name(pin):
            continue
        if cache:
            kind, hits = pin_match.match_groups(
                pin.pin_id, pin.pin_name, cache.get("pin_groups") or [],
                symbol_name=getattr(pin, "symbol_name", "") or "",
                part_pins=part_pins, package=package)
            if kind in ("exact", "norm", "slash", "number_name") and hits:
                if hits[0].get("pin_type") == "power":
                    out.add(pin.pin_id)
                continue
        # TODO-673 v3 (Codex #1, ruling F4): positive evidence only. A named pin
        # the cache does not place is evidence only when its name is a supply
        # name; a rail-tied signal pin (DATA -> P3V3) never sets the domain.
        if any(_is_power_pin(n) for n in pin_match.pin_names(
                pin.pin_id, pin.pin_name, getattr(pin, "symbol_name", ""))):
            out.add(pin.pin_id)
    return out


def _domain_evidence(ir: NetlistIR, pin_groups: "dict | None") -> "set[tuple[str, str]]":
    """(refdes, pin_id) of every pin that is supply-domain evidence (C5a)."""
    return {(c.refdes, pid) for c in ir.components for pid in _component_evidence(c, pin_groups)}


def _evidence_rail_pins(comp, confirmed_voltages: dict, evidence) -> list:
    """(net, voltage) of comp's domain-evidence pins on a confirmed rail with a
    voltage. evidence: set of (refdes, pin_id), or None for name evidence only."""
    ok = (_component_evidence(comp, None) if evidence is None
          else {pid for ref, pid in evidence if ref == comp.refdes})
    return [(pin.net, confirmed_voltages[pin.net])
            for pin in comp.pins
            if pin.pin_id in ok and pin.net in confirmed_voltages
            and confirmed_voltages[pin.net] is not None]


def _resolve_power_domain(
    refdes: str,
    ir: NetlistIR,
    confirmed_voltages: dict[str, float],
    pin_specs: dict[tuple[str, str], "ValidatedPinSpec"],
    pin_name: "str | None" = None,
    *,
    evidence: "set[tuple[str, str]] | None" = None,
) -> "PowerDomainResolution | None":
    """Resolve the voltage a pin of a component runs from, with resolution
    provenance, else None.

    Per-pin supply map first (TODO-415), when pin_name is given and
    steps/pin_supply_map.py has a rule for (part, pin) whose supply pin is on the
    component: the voltage is that supply pin's confirmed rail voltage, tagged
    "pin_supply_map". If that supply is on no confirmed rail, or on rails of more
    than one voltage, the result is None: a mapped pin never falls back to another
    supply of the part. Where the map is silent, the part-level logic below runs.

    Part-level logic (U1 power-domain fix, Options 1+2 — see the U1 power-domain
    recon and its projection):
    - 0 confirmed-rail pins → None (no domain to determine). Membership
      excludes rails whose confirmed voltage is None (Option 2) — a net that
      rail inference tracked but never assigned a voltage is not a domain
      member, and must never yield a resolution object with voltage=None.
    - 1 confirmed-rail pin → (voltage, net, "single_vcc") (unambiguous).
    - >1 confirmed-rail pin, all agreeing on ONE voltage → resolves, tagged
      "unanimous_rails" (Option 1: ambiguity is DISTINCT-VOLTAGE disagreement,
      not pin/rail COUNT — a part with several same-voltage supply pins, e.g.
      +3V3 and VDDA both at 3.3V, or two pins on the same net, is not
      ambiguous just because it has more than one pin).
    - >1 confirmed-rail pin, genuinely disagreeing on voltage → None. Which rail
      a given pin runs from is not known at part level; only a supply-map rule
      resolves such a pin.

    Pre-Fix-α logic returned the first-iterated VCC pin's voltage in all
    cases, which produced wrong attributions on multi-VCC parts (FPGAs,
    connectors, modules). See
    `corpus_results/cross_board_confident_wrong_analysis.md` for the cases that
    motivated the guard. The guard itself (pre-Options-1+2) then over-rejected:
    it counted PINS, not DISTINCT VOLTAGES, so a same-voltage multi-rail MCU
    (the common case) was misclassified as ambiguous.

    pin_specs is unused (kept for the callers' signature).

    TODO-673 C5a: the part-level fallback counts only domain-evidence pins
    (_component_evidence): a logic-supply-named pin, a pin positively matched to a
    power group, or a numeric pin with package-specific validation. evidence: the
    run's (refdes, pin_id) evidence set; None judges this part by pin names only.

    Returns the matched net name so callers can look up rail-classification
    provenance (v2_10.4 drv_conf calibration).
    """
    comp = _first_component(ir, refdes)
    if comp is None:
        return None
    if pin_name is not None:
        mapped = pin_supply_map.pin_supply(comp, pin_name, confirmed_voltages)
        if mapped is not None:
            if mapped.voltage is None:
                return None
            return PowerDomainResolution(
                voltage=mapped.voltage, net=mapped.net, resolution="pin_supply_map",
                detail=(f"driver pin {pin_name} runs from {mapped.supply} per the "
                        f"supply map: {mapped.citation}"))
    vcc_pins = _evidence_rail_pins(comp, confirmed_voltages, evidence)
    if not vcc_pins:
        return None
    if len(vcc_pins) == 1:
        net, v = vcc_pins[0]
        return PowerDomainResolution(voltage=v, net=net, resolution="single_vcc")
    # >1 confirmed-rail pin: ambiguous only if the rails DISAGREE on voltage.
    distinct_voltages = {v for _, v in vcc_pins}
    if len(distinct_voltages) == 1:
        net, v = vcc_pins[0]
        return PowerDomainResolution(voltage=v, net=net, resolution="unanimous_rails")
    # Genuine multi-voltage ambiguity and no supply-map rule for this pin.
    return None


def _unresolved_driver_voltage_reason(
    refdes: str | None,
    ir: NetlistIR,
    confirmed_voltages: dict[str, float],
    pin_name: "str | None" = None,
    *,
    evidence: "set[tuple[str, str]] | None" = None,
) -> tuple[SignalUnresolvableReason, str]:
    """(code, prose) — classify why _resolve_power_domain returned no voltage, for the
    UNRESOLVABLE message (Option 3: the message used to conflate two different
    conditions — "no resolved datasheet" and "power domain ambiguous" — into
    one string, even when the driver's part_number was known; see the recon's
    §2(d) finding). Read-only re-derivation of _resolve_power_domain's own
    membership test; never changes PowerDomainResolution's contract.

    The "no resolved datasheet" branch (comp not found in ir.components) is
    currently unreachable from run()'s call site — driver_ref always comes
    from a component already found via comp_by_ref — but is kept as the
    honest classification for a refdes with no component of record, and to
    keep this function correct if ever called on an unvalidated refdes.

    TODO-415: when pin_name is given and the supply map has a rule for the pin,
    the reason is about that rule's supply pin: on no confirmed rail
    (DRIVER_NO_CONFIRMED_RAIL), or on rails of more than one voltage
    (DRIVER_DOMAIN_AMBIGUOUS). No new reason code.
    """
    comp = _first_component(ir, refdes)
    if comp is None:
        return (SignalUnresolvableReason.DRIVER_NO_DATASHEET,
                f"Driver voltage unknown — {refdes or 'unknown'} has no resolved datasheet")
    if pin_name is not None:
        mapped = pin_supply_map.pin_supply(comp, pin_name, confirmed_voltages)
        if mapped is not None and mapped.state == "SUPPLY_MIXED":
            return (SignalUnresolvableReason.DRIVER_DOMAIN_AMBIGUOUS,
                    f"Driver voltage unknown — {refdes} pin {pin_name} runs from "
                    f"{mapped.supply} (supply map), whose pins are on rails of more "
                    f"than one voltage: {list(mapped.voltages)}")
        if mapped is not None and mapped.state == "SUPPLY_UNCONFIRMED":
            return (SignalUnresolvableReason.DRIVER_NO_CONFIRMED_RAIL,
                    f"Driver voltage unknown — {refdes} pin {pin_name} runs from "
                    f"{mapped.supply} (supply map), which is on no confirmed rail")
    vcc_pins = _evidence_rail_pins(comp, confirmed_voltages, evidence)
    if not vcc_pins:
        tied = sorted(pin.pin_name or pin.pin_id for pin in comp.pins
                      if confirmed_voltages.get(pin.net) is not None)
        if tied:
            # TODO-673 C5a: rail-tied pins exist, none is supply-domain evidence.
            return (SignalUnresolvableReason.DRIVER_NO_CONFIRMED_RAIL,
                    f"Driver voltage unknown — {refdes} has no supply pin serving this "
                    f"signal's domain on a confirmed rail (rail-tied pin(s) {tied} are "
                    f"not domain evidence)")
        return (SignalUnresolvableReason.DRIVER_NO_CONFIRMED_RAIL,
                f"Driver voltage unknown — {refdes} has no confirmed rail on any pin")
    distinct_voltages = sorted({v for _, v in vcc_pins})
    return SignalUnresolvableReason.DRIVER_DOMAIN_AMBIGUOUS, (
        f"Driver voltage unknown — {refdes} power domain ambiguous "
        f"({len(vcc_pins)} rail pin(s), {len(distinct_voltages)} distinct voltage(s): "
        f"{distinct_voltages})"
    )


def _component_power_domain(
    refdes: str,
    ir: NetlistIR,
    confirmed_voltages: dict[str, float],
    pin_specs: dict[tuple[str, str], "ValidatedPinSpec"],
) -> float | None:
    """Backward-compatible wrapper over `_resolve_power_domain` returning just
    the voltage. Preserved for existing callers/tests that assert on `float|None`."""
    r = _resolve_power_domain(refdes, ir, confirmed_voltages, pin_specs)
    return r.voltage if r else None


def _get_component_vcc_voltage(
    refdes: str,
    components: list,
    confirmed_voltages: dict[str, float],
) -> float | None:
    """Return the highest confirmed VCC rail voltage for a component.
    Using max() handles split-rail transceivers (VCCA/VCCB) correctly.
    Accepts both named pins and synthesized numeric pins.
    """
    comp = next((c for c in components if c.refdes == refdes), None)
    if not comp:
        return None
    voltages = [
        confirmed_voltages[pin.net]
        for pin in comp.pins
        if pin.net in confirmed_voltages and confirmed_voltages[pin.net] is not None
    ]
    return max(voltages) if voltages else None


def _rank_voltage(
    refdes: str,
    pin_name: str,
    ir: NetlistIR,
    confirmed_voltages: dict[str, float],
) -> float | None:
    """The voltage an endpoint pin is ranked at for the highest-rail driver choice
    (TODO-415): the pin's supply-map voltage when a rule applies to it (None when
    that supply has no single confirmed voltage), else the part's highest
    confirmed rail as before."""
    mapped = pin_supply_map.pin_supply(
        _first_component(ir, refdes), pin_name, confirmed_voltages)
    if mapped is not None:
        return mapped.voltage
    return _get_component_vcc_voltage(refdes, ir.components, confirmed_voltages)


@dataclass
class _NetPulls:
    """TODO-673 C5b: the DC pull facts of one net. rails: (voltage, resistor refdes,
    rail net) for each two-pin resistor from the net to a confirmed rail. unknown:
    (resistor refdes, net) for each two-pin resistor to a power net of no confirmed
    voltage. loading: refdes of every other non-capacitor passive on the net (a
    resistor network, a diode, a ferrite, a connector...) and of every two-pin
    resistor to a non-power node (TODO-673 v3, Codex #2/#4), whose effect on a
    released node is not modelled. ground: refdes of each two-pin resistor to
    ground (a pull-down: a defined low, but it loads a released high)."""
    rails: list
    unknown: list
    loading: list
    ground: list = field(default_factory=list)


def _net_pulls(net, comp_by_ref: dict, confirmed_voltages: dict, ir: NetlistIR) -> _NetPulls:
    rails, unknown, loading, pulldown = [], [], [], []
    ground = set(ir.ground_nets)
    for refdes, _pin_id in net.pins:
        comp = comp_by_ref.get(refdes)
        if comp is None or not _is_passive_part(comp):
            continue
        # TODO-748 D1: the class comes from the refdes letters (part_class.refdes_class).
        cls = refdes_class(refdes, len(comp.pins), getattr(comp, "value", None))
        if cls == "capacitor":
            continue
        if not (cls == "resistor" and len(comp.pins) == 2):
            loading.append(refdes)
            continue
        for pin in comp.pins:
            other = pin.net
            if not other or other == net.name:
                continue
            if other in ground or GROUND_NET_RE.match(other):
                pulldown.append(refdes)  # a pull-down: no high state from it
                continue
            v = confirmed_voltages.get(other)
            if v is not None:
                rails.append((v, refdes, other))
            elif other in ir.power_nets or (POWER_NET_RE.match(other)
                                            and not _is_user_nonrail(other, ir)):
                unknown.append((refdes, other))
            else:
                loading.append(refdes)  # TODO-673 v3: to an unknown node
    return _NetPulls(sorted(rails), sorted(unknown), sorted(set(loading)),
                     sorted(set(pulldown)))


def _natural(s) -> tuple:
    """Natural sort key: U2 < U10, pin 3 < pin 12."""
    return tuple((0, int(t), "") if t.isdigit() else (1, 0, t)
                 for t in re.findall(r"\d+|\D+", str(s or "")))


def _pin_order(p: dict) -> tuple:
    """TODO-673 C5c: deterministic driver order, by refdes then physical pin id."""
    return (_natural(p["refdes"]), _natural(p.get("pin_id")), p.get("pin_name") or "")


def _driver_ineligible(p: dict) -> bool:
    """TODO-557: a signal endpoint that may never be picked as a net's driver —
    an open-drain pin (any match, default group included), or a pin whose
    extracted group positively types it as an input. It stays a receiver."""
    return bool(p.get("open_drain")) or (
        p.get("pin_type") in ("digital_input", "input") and bool(p.get("pin_type_exact")))


# TODO-557: report value of CheckResult.driver_selection per driver_priority path.
_DRIVER_SELECTION = {
    "driver_explicit_output": "explicit_output",
    "driver_highest_vcc_bidirectional": "highest_rail",
    "driver_first_pin": "first_pin",
}

_NO_DRIVER_DETAIL = ("No driver on this net in the netlist: every endpoint is an input "
                     "pin, an open-drain pin or a non-IC part")


# TODO-596 decision 4: a receiver pin that POSITIVELY matches a group of one of these
# types (open-drain or not) is an output, and its row is UNRESOLVABLE RECEIVER_IS_OUTPUT.
_RECEIVER_OUTPUT_TYPES = ("output", "digital_output", "power_output")


def _metadata_key(comp) -> str:
    """TODO-666: the seen_parts / extraction_metadata key of `comp` (its
    ComponentIR.metadata_key(); part_number for any object without one)."""
    f = getattr(comp, "metadata_key", None)
    return f() if callable(f) else comp.part_number


def _not_endpoint_pins(ir: NetlistIR, pin_groups: dict) -> dict[tuple[str, str], str]:
    """TODO-596 decision 3: (refdes, pin_id) -> why, for every pin that is a power pin
    and so not a signal endpoint. A pin is one when its first positive match
    (pin_match.match_groups, with the part's pins and the package view, as the spec
    lookup uses) is a power group ("POWER_GROUP"), or when its symbol name passes
    step_08b's supply-name test, also with KiCad subscript braces deleted
    ("SUPPLY_NAME_SYM"). pin_groups: part_number -> the served pin-groups cache (the
    pipeline's seen_parts); a part with no cache is judged by its symbol names only.
    Its supply row, if any, stays with step_08b."""
    # local import: step_08b_supply_checker imports this module
    from steps import step_08b_supply_checker as s8b
    out: dict[tuple[str, str], str] = {}
    for comp in ir.components:
        cache = pin_groups.get(_metadata_key(comp))  # TODO-666
        part_pins = [(p.pin_id, p.pin_name, getattr(p, "symbol_name", "")) for p in comp.pins]
        package = (package_key.component_package(comp, package_key.cache_packages(cache))
                   if cache else None)
        for pin in comp.pins:
            sym = getattr(pin, "symbol_name", "") or ""
            why = None
            if cache:
                _kind, hits = pin_match.match_groups(
                    pin.pin_id, pin.pin_name, cache.get("pin_groups") or [],
                    symbol_name=sym, part_pins=part_pins, package=package)
                if hits and hits[0].get("pin_type") == "power":
                    why = "POWER_GROUP"
            if why is None and sym and (s8b._is_supply_pin(sym)
                                        or s8b._is_supply_pin(s8b._unbraced(sym))):
                why = "SUPPLY_NAME_SYM"
            if why:
                out[(comp.refdes, pin.pin_id)] = why
    return out


_REGEX_ONLY_SKIP_LOGGED = False


def _note_regex_only_skip(net_name: str) -> None:
    """TODO-196 tripwire: log once per process when a net is skipped by the
    POWER_NET_RE / GROUND_NET_RE arm alone."""
    global _REGEX_ONLY_SKIP_LOGGED
    if not _REGEX_ONLY_SKIP_LOGGED:
        _REGEX_ONLY_SKIP_LOGGED = True
        logger.warning(
            "[STEP 08] TODO-196 tripwire: net %r was skipped by the POWER_NET_RE / "
            "GROUND_NET_RE name pattern alone (not in confirmed_voltages, ground_nets "
            "or power_nets). This arm was believed unreachable; further occurrences "
            "in this run are not logged.", net_name)


def _signal_citation(spec, status, driver_voltage):
    """TODO-659 R1: the citation of the receiver bound that decided a PASS/WARN/FAIL
    row. FAIL, WARN near the absolute max and PASS cite absolute_max_voltage; WARN
    below the threshold cites VIH_min. Verdict-inert; None when nothing applies."""
    if spec is None or status not in ("PASS", "WARN", "FAIL"):
        return None
    abs_max = spec.absolute_max_voltage
    field_name = None
    if abs_max is not None and (
            status != "WARN" or (driver_voltage is not None and driver_voltage > 0.95 * abs_max)):
        field_name = "absolute_max_voltage"
    elif status == "WARN" and spec.VIH_min is not None and (
            driver_voltage is not None and driver_voltage < spec.VIH_min):
        field_name = "VIH_min"
    if field_name is None:
        return None
    return citation_for(spec.citations, field_name, field_name in spec.expr_fields)


def _row(net_name, status, d, rp, **kw) -> CheckResult:
    """A CheckResult for driver pin d (or None) and receiver pin rp, carrying
    both physical pin ids (TODO-673/582)."""
    return CheckResult(
        net_name=net_name, status=status,
        driver_refdes=d["refdes"] if d else None,
        receiver_refdes=rp["refdes"], receiver_pin_name=rp["pin_name"],
        receiver_pin_id=rp.get("pin_id"),
        driver_pin_name=d["pin_name"] if d else None,
        driver_pin_id=d.get("pin_id") if d else None,
        **kw)


def _evaluate_pair(net, d: dict, rp: dict, driver_priority: str, *, ir, pin_specs,
                   confirmed_voltages, rail_provenance, comp_by_ref, evidence,
                   pulls: _NetPulls) -> CheckResult:
    """One (driver pin, receiver pin) evaluation: the pre-TODO-673 per-receiver
    logic for one driver, with C5a evidence (via _resolve_power_domain), C5b
    reachable pull states and C5d bounds (via _evaluate_bounds)."""
    recv_ref, recv_pin_name = rp["refdes"], rp["pin_name"]
    driver_ref, driver_pin = d["refdes"], d["pin_name"]
    spec = pin_specs.get((recv_ref, recv_pin_name))
    VIH_max        = spec.VIH_max if spec else None
    VIH_min        = spec.VIH_min if spec else None
    abs_max        = spec.absolute_max_voltage if spec else None
    recv_conf      = spec.confidence if spec else "low"
    source_snippet = spec.source_snippet if spec else None

    source_evidence = (
        f"Confirmed — {source_snippet[:80]}"
        if source_snippet and recv_conf != "low"
        else "Assumed/low-confidence"
    )
    resolution = _resolve_power_domain(
        driver_ref, ir, confirmed_voltages, pin_specs, pin_name=driver_pin, evidence=evidence)

    # Driver-type guard: only a genuine push-pull output (the priority-1 explicit-
    # output path) is confirmed to actively drive its VCC rail onto the net; a
    # fallback driver cannot assert an OVERVOLTAGE (FAIL/WARN -> UNRESOLVABLE). A
    # PASS from it is kept only when no reachable released state (C5b) is worse.
    driver_is_pushpull = (driver_priority == "driver_explicit_output")
    driver_voltage = resolution.voltage if resolution else None
    has_driver_voltage = driver_voltage is not None
    has_receiver_specs = (VIH_min is not None or VIH_max is not None or abs_max is not None)

    if rail_provenance is None:
        drv_conf = "high" if has_driver_voltage else "low"
        driver_voltage_source = "power_domain" if has_driver_voltage else "unknown"
    elif resolution is not None:
        prov = rail_provenance.get(resolution.net)
        drv_conf = _driver_confidence(prov, resolution.resolution)
        driver_voltage_source = prov.source if prov else "power_domain"
    else:
        drv_conf = "low"
        driver_voltage_source = "unknown"
    combined_conf = combined_confidence(drv_conf, recv_conf)  # Fix 3
    trace_in = {"driver_refdes": driver_ref, "driver_voltage": driver_voltage,
                "receiver_refdes": recv_ref, "receiver_pin": recv_pin_name,
                "driver_priority": driver_priority}

    if not has_driver_voltage and not has_receiver_specs:
        write_trace(net_name=net.name, step_id="step_08_checker",
                    step_display_name="Net compatibility checker", step_type="deterministic",
                    decision_path="unresolvable_missing_data", inputs=trace_in,
                    outputs={"status": "UNRESOLVABLE",
                             "reason": "no driver voltage or receiver specs"})
        return _row(net.name, "UNRESOLVABLE", d, rp,
                    driver_voltage=None, driver_voltage_source="unknown",
                    receiver_VIH_max=None, receiver_abs_max=None, receiver_confidence="low",
                    driver_confidence="low", combined_confidence="low",
                    evidence_label="Unresolvable — no driver voltage or receiver specs available",
                    unresolvable_reason=SignalUnresolvableReason.NO_DRIVER_VOLTAGE_NO_RECEIVER_SPECS,
                    receiver_VIH_min=None,
                    unresolvable_detail="Neither driver voltage nor receiver pin specs could be determined")

    if not has_driver_voltage:
        _code, _detail = _unresolved_driver_voltage_reason(
            driver_ref, ir, confirmed_voltages, pin_name=driver_pin, evidence=evidence)
        write_trace(net_name=net.name, step_id="step_08_checker",
                    step_display_name="Net compatibility checker", step_type="deterministic",
                    decision_path="unresolvable_no_driver_voltage", inputs=trace_in,
                    outputs={"status": "UNRESOLVABLE", "abs_max": abs_max, "VIH_max": VIH_max})
        return _row(net.name, "UNRESOLVABLE", d, rp,
                    driver_voltage=None, driver_voltage_source="unknown",
                    receiver_VIH_max=VIH_max, receiver_abs_max=abs_max,
                    receiver_confidence=recv_conf, driver_confidence="low",
                    combined_confidence="low", evidence_label=source_evidence,
                    unresolvable_reason=_code, receiver_VIH_min=VIH_min,
                    unresolvable_detail=_detail)

    if not has_receiver_specs:
        write_trace(net_name=net.name, step_id="step_08_checker",
                    step_display_name="Net compatibility checker", step_type="deterministic",
                    decision_path="unresolvable_no_receiver_specs", inputs=trace_in,
                    outputs={"status": "UNRESOLVABLE", "driver_voltage": driver_voltage})
        return _row(net.name, "UNRESOLVABLE", d, rp,
                    driver_voltage=driver_voltage, driver_voltage_source=driver_voltage_source,
                    receiver_VIH_max=None, receiver_abs_max=None, receiver_confidence="low",
                    driver_confidence=drv_conf, combined_confidence="low",
                    evidence_label="Assumed/low-confidence",
                    unresolvable_reason=SignalUnresolvableReason.RECEIVER_SPECS_NOT_EXTRACTED,
                    receiver_VIH_min=None,
                    unresolvable_detail=f"Receiver specs unknown — {recv_ref} pin specs not extracted (signal_score too low or datasheet section not found)")

    status, compat_evidence, c5d_reason = _evaluate_bounds(driver_voltage, VIH_min, VIH_max, abs_max)
    if resolution is not None and resolution.detail:
        compat_evidence += f" ({resolution.detail})"

    if status == "UNRESOLVABLE":
        # TODO-673 C5d: rejected bounds, or a met minimum with no applicable ceiling.
        if c5d_reason is SignalUnresolvableReason.RECEIVER_SPECS_UNRESOLVED:
            detail = (f"Receiver specs unresolved — {recv_ref} pin {recv_pin_name}: "
                      f"{compat_evidence}")
        else:
            detail = (f"Receiver ceiling unknown — {recv_ref} pin {recv_pin_name}: minimum "
                      f"threshold {VIH_min}V met by driver {driver_voltage}V, but no "
                      f"applicable ceiling (VIH_max or absolute max) was extracted")
        write_trace(net_name=net.name, step_id="step_08_checker",
                    step_display_name="Net compatibility checker", step_type="deterministic",
                    decision_path="unresolvable_receiver_bounds", inputs=trace_in,
                    outputs={"status": "UNRESOLVABLE", "reason": c5d_reason.value})
        return _row(net.name, "UNRESOLVABLE", d, rp,
                    driver_voltage=driver_voltage, driver_voltage_source=driver_voltage_source,
                    receiver_VIH_max=VIH_max, receiver_abs_max=abs_max,
                    receiver_confidence=recv_conf, driver_confidence=drv_conf,
                    combined_confidence="low", evidence_label=compat_evidence,
                    unresolvable_reason=c5d_reason, receiver_VIH_min=VIH_min,
                    unresolvable_detail=detail)

    if not driver_is_pushpull and status in ("FAIL", "WARN"):
        write_trace(net_name=net.name, step_id="step_08_checker",
                    step_display_name="Net compatibility checker", step_type="deterministic",
                    decision_path="unresolvable_driver_not_pushpull",
                    inputs={**trace_in, "would_be_status": status},
                    outputs={"status": "UNRESOLVABLE", "downgraded_from": status})
        return _row(net.name, "UNRESOLVABLE", d, rp,
                    driver_voltage=driver_voltage, driver_voltage_source=driver_voltage_source,
                    receiver_VIH_max=VIH_max, receiver_abs_max=abs_max,
                    receiver_confidence=recv_conf, driver_confidence=drv_conf,
                    combined_confidence="low",
                    evidence_label=(
                        f"Driver {driver_ref} pin is not a confirmed push-pull output "
                        f"(bidirectional/passive/open-drain/fallback) — its VCC is not "
                        f"asserted onto the net, so the would-be {status} "
                        f"({compat_evidence}) is not established"),
                    unresolvable_reason=SignalUnresolvableReason.DRIVER_NOT_PUSH_PULL,
                    receiver_VIH_min=VIH_min,
                    unresolvable_detail=(
                        f"Driver {driver_ref} is not a push-pull output; over-voltage "
                        f"verdict from a non-driving pin's VCC is not trustworthy"))

    if spec is not None and not spec.pin_type_exact and status in ("FAIL", "WARN"):
        write_trace(net_name=net.name, step_id="step_08_checker",
                    step_display_name="Net compatibility checker", step_type="deterministic",
                    decision_path="unresolvable_receiver_fallback_spec",
                    inputs={**trace_in, "would_be_status": status},
                    outputs={"status": "UNRESOLVABLE", "downgraded_from": status})
        return _row(net.name, "UNRESOLVABLE", d, rp,
                    driver_voltage=driver_voltage, driver_voltage_source=driver_voltage_source,
                    receiver_VIH_max=VIH_max, receiver_abs_max=abs_max,
                    receiver_confidence=recv_conf, driver_confidence=drv_conf,
                    combined_confidence="low",
                    evidence_label=(
                        f"Receiver {recv_ref} pin {recv_pin_name} is not listed in any extracted "
                        f"pin group; its limits come from the part's default group, so the "
                        f"would-be {status} ({compat_evidence}) is not established"),
                    unresolvable_reason=SignalUnresolvableReason.RECEIVER_DEFAULT_GROUP,
                    receiver_VIH_min=VIH_min,
                    unresolvable_detail=(
                        f"Receiver {recv_ref} pin {recv_pin_name} matched no "
                        f"pin group; default-group limits are not evidence for this pin"))

    if status == "PASS" and not driver_is_pushpull:
        # TODO-673 C5b: a driver not confirmed push-pull may release the node; then
        # every pull rail above the driver's voltage is a reachable state. A
        # reachable over-limit pull state, or a pull to a rail of unknown voltage,
        # is material uncertainty: the PASS is not established.
        # TODO-673 v3 (Codex #2, ruling F2): a pull to a LOWER rail is a reachable
        # state too, and loading to an unknown node leaves the released voltage
        # unknown. A pull-down to ground is a defined low, not a released high (R2).
        worse = []
        for v, rref, rnet in pulls.rails:
            if v == driver_voltage:
                continue
            st, ev, _ = _evaluate_bounds(v, VIH_min, VIH_max, abs_max)
            if st != "PASS":
                worse.append(f"{rref} pulls the released node to {rnet} {v}V ({st}: {ev})")
        worse += [f"{rref} pulls the released node to {rnet}, voltage unknown"
                  for rref, rnet in pulls.unknown]
        worse += [f"{lref} loads the released node, effect unknown"
                  for lref in pulls.loading]
        if worse:
            write_trace(net_name=net.name, step_id="step_08_checker",
                        step_display_name="Net compatibility checker", step_type="deterministic",
                        decision_path="unresolvable_release_state",
                        inputs={**trace_in, "pull_states": worse},
                        outputs={"status": "UNRESOLVABLE", "downgraded_from": "PASS"})
            return _row(net.name, "UNRESOLVABLE", d, rp,
                        driver_voltage=driver_voltage, driver_voltage_source=driver_voltage_source,
                        receiver_VIH_max=VIH_max, receiver_abs_max=abs_max,
                        receiver_confidence=recv_conf, driver_confidence=drv_conf,
                        combined_confidence="low",
                        evidence_label=(
                            f"Driver {driver_ref} pin is not a confirmed push-pull output; "
                            f"driven at {driver_voltage}V it would PASS ({compat_evidence}), "
                            f"but if it releases: " + "; ".join(worse)),
                        unresolvable_reason=SignalUnresolvableReason.DRIVER_NOT_PUSH_PULL,
                        receiver_VIH_min=VIH_min,
                        unresolvable_detail=(
                            f"Driver {driver_ref} is not a confirmed push-pull output and the "
                            f"net's pull resistors make a released state reachable whose "
                            f"voltage is over the receiver limit or unknown"))

    if spec is not None and not spec.pin_type_exact and status == "PASS":
        compat_evidence += (" (receiver limits from the part's default pin group;"
                            " pin not listed)")
    write_trace(net_name=net.name, step_id="step_08_checker",
                step_display_name="Net compatibility checker", step_type="deterministic",
                decision_path=driver_priority,
                inputs={**trace_in, "abs_max": abs_max, "VIH_min": VIH_min, "VIH_max": VIH_max},
                outputs={"status": status, "evidence": compat_evidence,
                         "combined_confidence": combined_conf})
    return _row(net.name, status, d, rp,
                driver_voltage=driver_voltage, driver_voltage_source=driver_voltage_source,
                receiver_VIH_max=VIH_max, receiver_abs_max=abs_max,
                receiver_confidence=recv_conf, driver_confidence=drv_conf,
                combined_confidence=combined_conf, evidence_label=compat_evidence,
                unresolvable_reason=None, receiver_VIH_min=VIH_min,
                citation=_signal_citation(spec, status, driver_voltage))


def _released_high_fail(net, rp: dict, signal_pins: list, pulls: _NetPulls, pin_specs,
                        rail_provenance) -> "CheckResult | None":
    """TODO-673 C5b: on a net with no admissible driver, the released state is
    reachable when an open-drain output of another part is on it (it can only
    sink). It is PROVEN, with its voltage, only when every pull resistor goes to
    one confirmed rail voltage, none to a rail of unknown voltage, and no other
    passive loads or clamps the node. A proven released high over the receiver's
    positively matched ceiling is FAIL; anything else returns None (the caller
    keeps its NO_DRIVER_ON_NET row)."""
    ods = sorted((p for p in signal_pins
                  if p["open_drain"] and p.get("pin_type_exact") and not p["gap"]
                  and p["refdes"] != rp["refdes"]), key=_pin_order)
    volts = {v for v, _r, _n in pulls.rails}
    # TODO-673 v3 (Codex #4, ruling F1): a pull-down or a resistor to an unknown
    # node loads the released high; its level is then not proven.
    if (not ods or pulls.unknown or pulls.loading or pulls.ground
            or len(volts) != 1):
        return None
    spec = pin_specs.get((rp["refdes"], rp["pin_name"]))
    if spec is None or not spec.pin_type_exact:
        return None
    vp = volts.pop()
    status, ev, _ = _evaluate_bounds(vp, spec.VIH_min, spec.VIH_max, spec.absolute_max_voltage)
    if status != "FAIL":
        return None
    od = ods[0]
    pull_list = ", ".join(f"{r} to {n}" for _v, r, n in pulls.rails)
    prov = rail_provenance.get(pulls.rails[0][2]) if rail_provenance else None
    drv_conf = prov.confidence if prov else ("high" if rail_provenance is None else "low")
    write_trace(net_name=net.name, step_id="step_08_checker",
                step_display_name="Net compatibility checker", step_type="deterministic",
                decision_path="fail_released_open_drain_high",
                inputs={"open_drain": [f"{p['refdes']}.{p.get('pin_id')}" for p in ods],
                        "pulls": pull_list, "receiver_refdes": rp["refdes"],
                        "receiver_pin": rp["pin_name"]},
                outputs={"status": "FAIL", "released_voltage": vp})
    return _row(net.name, "FAIL", od, rp,
                driver_voltage=vp, driver_voltage_source="pull_up",
                citation=_signal_citation(spec, "FAIL", vp),
                receiver_VIH_max=spec.VIH_max, receiver_abs_max=spec.absolute_max_voltage,
                receiver_confidence=spec.confidence, driver_confidence=drv_conf,
                combined_confidence=combined_confidence(drv_conf, spec.confidence),
                evidence_label=(
                    f"released open-drain node: {od['refdes']} pin {od['pin_name']} can only "
                    f"sink, and {pull_list} pull the net to {vp}V; {ev}"),
                unresolvable_reason=None, receiver_VIH_min=spec.VIH_min,
                driver_selection="explicit_output")


_STATUS_RANK = {"FAIL": 0, "WARN": 1, "UNRESOLVABLE": 2, "PASS": 3}


def _aggregate(pairs: list) -> CheckResult:
    """TODO-673 C5c: one row per physical receiver from its (driver pin, row)
    evaluations, drivers in _pin_order. A proven violation wins (FAIL, then WARN:
    the highest driver voltage, then driver order); otherwise any UNRESOLVABLE
    precludes PASS (the first in driver order); otherwise PASS from the highest
    bounded driver. With more than one driver the label lists every evaluation."""
    best_rank = min(_STATUS_RANK[r.status] for _, r in pairs)
    cands = [(d, r) for d, r in pairs if _STATUS_RANK[r.status] == best_rank]
    if best_rank == _STATUS_RANK["UNRESOLVABLE"]:
        _d, chosen = cands[0]
    else:
        vmax = max(r.driver_voltage or 0.0 for _, r in cands)
        _d, chosen = next((d, r) for d, r in cands if (r.driver_voltage or 0.0) == vmax)
    if len(pairs) > 1:
        listing = "; ".join(
            f"{d['refdes']}.{d.get('pin_id')} ({d['pin_name']}) "
            f"{'%sV' % r.driver_voltage if r.driver_voltage is not None else 'voltage unknown'} "
            f"{r.status}" for d, r in pairs)
        chosen.evidence_label += f" [{len(pairs)} admissible drivers: {listing}]"
    return chosen


def run(
    ir: NetlistIR,
    pin_specs: dict[tuple[str, str], ValidatedPinSpec],  # (refdes, pin_name) → spec
    confirmed_voltages: dict[str, float],
    rail_provenance: "dict[str, RailProvenance] | None" = None,
    *,
    not_checked_out: list | None = None,
    pin_groups: dict | None = None,
    rail_pin_specs: dict | None = None,
    not_checked_pins_out: list | None = None,
) -> list[CheckResult]:
    """rail_provenance: optional net name → RailProvenance (source+confidence)
    from step_06. When provided, drv_conf is provenance-calibrated; when omitted,
    falls back to the legacy presence-based labeling (backward compatible).

    TODO-554: a part recognised as non-IC by part_class.classify_part whose refdes
    the passive regex misses (a GAP part) is never a driver, and is a receiver only
    on a pin with extracted limits. not_checked_out, when given, is extended with one
    NON_IC_PART dict per recognised part that has a signal pin on a net with an IC
    endpoint and is not the receiver of a row there.

    TODO-556 decision 17: a GAP part classed protection_diode (a TVS / ESD array) is
    never a signal endpoint, with or without limits; it is disclosed as NON_IC_PART.
    TODO-556 decision 16 (TODO-567): a receiver that is the same part instance as the
    net's driver gets no row; each such part is disclosed once, after the NON_IC_PART
    entries, as a SAME_INSTANCE dict (nets, pins, pins_with_rows).

    TODO-596 decision 3: when pin_groups (part_number -> served pin-groups cache) is
    given, a power pin (_not_endpoint_pins) is taken off every net before endpoints
    are chosen, so it is neither a driver nor a receiver. Without pin_groups nothing
    is taken off. TODO-596 decision 4: a row whose receiver pin positively matches an
    output-typed group becomes UNRESOLVABLE RECEIVER_IS_OUTPUT, whatever its status
    and reason were; merged_refdes.relabel_signal runs after this and MERGED_REFDES
    still wins.

    TODO-764 F1: when rail_pin_specs (the pin specs of pins on rail nets, which
    pin_specs never holds) is given, every non-supply pin of an IC on a rail net with a
    confirmed voltage is checked against its absolute maximum (FAIL above, PASS not
    above); a pin with no usable absolute maximum, or on a rail with no confirmed
    voltage, is disclosed in not_checked_pins_out. Without rail_pin_specs nothing is
    checked there (callers that do not pass it are unchanged)."""
    results: list[CheckResult] = []

    # Index components by refdes
    comp_by_ref = {c.refdes: c for c in ir.components}

    # TODO-554: classify each component once; a refdes is RECOGNISED only if every
    # component carrying it is, with the first such component's class/evidence.
    positions_by_ref: dict[str, list[int]] = {}
    for i, c in enumerate(ir.components):
        positions_by_ref.setdefault(c.refdes, []).append(i)
    classes = [classify_part(c) for c in ir.components]
    recognised: dict[str, tuple[str, str]] = {}
    for ref, idxs in positions_by_ref.items():
        if all(classes[i] is not None for i in idxs):
            recognised[ref] = classes[idxs[0]]
    # TODO-764 F4: passive by the refdes regex or by the shared resistor rule.
    passive_refs = {ref for ref, c in comp_by_ref.items() if _is_passive_part(c)}
    gap_refs = {ref for ref in recognised if ref not in passive_refs}
    # (refdes) -> set of (net, pin_name) qualifying disclosure pins (step 4g)
    disclosure_pins: dict[str, set[tuple[str, str]]] = {}
    # TODO-556 decision 16: (refdes) -> set of (net, pin_name) whose row was dropped
    # because the receiver is the driver's own part instance.
    same_instance: dict[str, set[tuple[str, str]]] = {}
    # Build (refdes, pin_id) → pin_name map
    pin_name_map: dict[tuple[str, str], str] = {}
    for comp in ir.components:
        for pin in comp.pins:
            pin_name_map[(comp.refdes, pin.pin_id)] = pin.pin_name

    # Build normalized power/ground sets once for normalized net-name comparison.
    # This lets +3.3V match a confirmed_voltages entry keyed as 3.3V (or VCC_3V3).
    norm_power  = {_normalize_net_name(n) for n in confirmed_voltages}
    norm_ground = {_normalize_net_name(n) for n in ir.ground_nets}

    # TODO-596 decision 3: power pins are not signal endpoints.
    not_endpoint = _not_endpoint_pins(ir, pin_groups) if pin_groups is not None else {}
    # TODO-673 C5a: the pins that may serve as supply-domain evidence.
    evidence = _domain_evidence(ir, pin_groups)

    for net in ir.nets:
        if not_endpoint:
            kept = [(r, p) for r, p in net.pins if (r, p) not in not_endpoint]
            if len(kept) != len(net.pins):
                net = NetIR(name=net.name, pins=kept)
        # Skip power rail and ground nets — voltage already known, no driver/receiver to check.
        net_norm = _normalize_net_name(net.name)
        if net_norm in norm_power or net_norm in norm_ground:
            continue
        if net.name in ir.power_nets:
            continue
        # The two skips above are expected to cover every net this pattern matches;
        # the tripwire reports the first one they do not (TODO-196).
        # TODO-764 F3: a net the user declared not a rail is not skipped by its name.
        if ((POWER_NET_RE.match(net.name) and not _is_user_nonrail(net.name, ir))
                or GROUND_NET_RE.match(net.name)):
            _note_regex_only_skip(net.name)
            continue

        # Identify drivers and receivers on this net via priority-ordered inference
        signal_pins: list[dict] = []
        for refdes, pin_id in net.pins:
            pin_name = pin_name_map.get((refdes, pin_id), "")
            if _is_power_pin(pin_name) or _is_gnd_pin(pin_name):
                continue
            if comp_by_ref.get(refdes) is None:
                continue
            if refdes in passive_refs:
                continue
            spec     = pin_specs.get((refdes, pin_name))
            is_gap = refdes in gap_refs
            if is_gap and recognised[refdes][0] == "protection_diode":
                continue  # TODO-556 decision 17: a protection diode is never an endpoint
            if is_gap and not (spec is not None and (
                    spec.VIH_min is not None or spec.VIH_max is not None
                    or spec.absolute_max_voltage is not None)):
                continue  # TODO-554: GAP pin without extracted limits is not an endpoint
            pin_type = spec.pin_type if spec else None
            vcc      = _rank_voltage(refdes, pin_name, ir, confirmed_voltages)
            signal_pins.append({"refdes": refdes, "pin_name": pin_name, "pin_id": pin_id,
                                 "pin_type": pin_type, "vcc": vcc,
                                 "pin_type_exact": spec.pin_type_exact if spec else False,
                                 "open_drain": spec.open_drain if spec else False,
                                 "gap": is_gap})

        # TODO-554 step 4g: candidate disclosure pins — recognised parts' signal
        # pins on a net that has at least one IC (non-GAP) endpoint.
        if not_checked_out is not None and any(not p["gap"] for p in signal_pins):
            for refdes, pin_id in net.pins:
                if refdes not in recognised or comp_by_ref.get(refdes) is None:
                    continue
                pin_name = pin_name_map.get((refdes, pin_id), "")
                if _is_power_pin(pin_name) or _is_gnd_pin(pin_name):
                    continue
                disclosure_pins.setdefault(refdes, set()).add((net.name, pin_name))

        # If all pins on this net are passive, skip without generating a result
        all_pins_on_net = [
            refdes for refdes, _ in net.pins
            if comp_by_ref.get(refdes) is not None
        ]
        if not signal_pins and all_pins_on_net and all(
            r in passive_refs for r in all_pins_on_net
        ):
            continue

        # Priority 1: explicit output pin drives; everything else receives.
        # A pin only counts as a genuine push-pull driver (trusted to assert its
        # VCC as an overvoltage) when its output type came from a POSITIVE
        # example_pins match AND the group is not documented open-drain. This
        # excludes two false-positive classes surfaced by the Haiku re-extraction:
        #   • a control/logic INPUT mis-typed as output via the default_group
        #     fallback (ULN2003 base input → collector-output default), and
        #   • a documented open-drain output that sinks-only (AP22615 FLG).
        # Both then fall to the priority-2/3 path and are downgraded (non-push-pull
        # FAIL/WARN → UNRESOLVABLE) by the driver-type guard below. A genuine,
        # positively-matched push-pull output (74HC595 QA → STM32) is untouched.
        # TODO-554 / TODO-557: a non-IC (GAP) part, an open-drain pin and a pin
        # typed as an input by its own extracted group are never drivers under any
        # priority. Driver choice runs over the remaining endpoints only; every
        # other endpoint, ineligible ones included, is a receiver.
        # TODO-673 C5c: every admissible driver is evaluated for each physical
        # receiver. With explicit push-pull outputs on the net those are the
        # admissible drivers and every other endpoint receives. Otherwise every
        # eligible endpoint may drive; the receivers are as before, every endpoint
        # but the net's primary driver (the highest-rail endpoint, else the first
        # eligible one), and each is evaluated against all the others.
        drv_candidates = [p for p in signal_pins
                          if not p["gap"] and not _driver_ineligible(p)]
        explicit_out = [p for p in drv_candidates
                        if p["pin_type"] in {"output", "digital_output", "power_output"}
                        and p.get("pin_type_exact")
                        and not p.get("open_drain")]
        if explicit_out:
            drv_pins = sorted(explicit_out, key=_pin_order)
            recv_pins = [p for p in signal_pins if not any(p is e for e in explicit_out)]
        else:
            # TODO-673 v3 (Codex #6, ruling F3): ties break by _pin_order, never
            # by endpoint input order.
            with_vcc = sorted([p for p in drv_candidates if p["vcc"] is not None],
                              key=lambda p: (-p["vcc"], _pin_order(p)))
            primary = with_vcc[:1] or sorted(drv_candidates, key=_pin_order)[:1]
            drv_pins = sorted(drv_candidates, key=_pin_order)
            recv_pins = [p for p in signal_pins if not any(p is q for q in primary)]
        recv_pins = sorted(recv_pins, key=_pin_order)

        def _priority(p: dict) -> str:
            if explicit_out:
                return "driver_explicit_output"
            return ("driver_highest_vcc_bidirectional" if p["vcc"] is not None
                    else "driver_first_pin")

        if not recv_pins:
            continue
        pulls = _net_pulls(net, comp_by_ref, confirmed_voltages, ir)
        # TODO-557: no eligible driver. When the net has an IC endpoint and at
        # least two signal endpoints, every receiver gets an UNRESOLVABLE
        # NO_DRIVER_ON_NET row; otherwise the net stays silent. TODO-673 C5b: a
        # proven released high (an open-drain output, one pull rail, no other
        # loading) over the receiver's ceiling is FAIL instead.
        if not drv_pins:
            if any(not p["gap"] for p in signal_pins) and len(signal_pins) >= 2:
                for p in recv_pins:
                    released = _released_high_fail(net, p, signal_pins, pulls, pin_specs,
                                                   rail_provenance)
                    if released is not None:
                        results.append(released)
                        continue
                    _s = pin_specs.get((p["refdes"], p["pin_name"]))
                    results.append(_row(
                        net.name, "UNRESOLVABLE", None, p,
                        driver_voltage=None,
                        driver_voltage_source="unknown",
                        receiver_VIH_max=_s.VIH_max if _s else None,
                        receiver_abs_max=_s.absolute_max_voltage if _s else None,
                        receiver_confidence=_s.confidence if _s else "low",
                        driver_confidence="low",
                        combined_confidence="low",
                        evidence_label="Unresolvable — no driver on this net in the netlist",
                        unresolvable_reason=SignalUnresolvableReason.NO_DRIVER_ON_NET,
                        receiver_VIH_min=_s.VIH_min if _s else None,
                        unresolvable_detail=_NO_DRIVER_DETAIL,
                        driver_selection="none",
                    ))
                    write_trace(
                        net_name=net.name, step_id="step_08_checker",
                        step_display_name="Net compatibility checker", step_type="deterministic",
                        decision_path="unresolvable_no_driver_on_net",
                        inputs={"driver_refdes": None, "receiver_refdes": p["refdes"],
                                "receiver_pin": p["pin_name"]},
                        outputs={"status": "UNRESOLVABLE", "reason": "NO_DRIVER_ON_NET"},
                    )
            continue

        for rp in recv_pins:
            ds = [d for d in drv_pins if d is not rp and d["refdes"] != rp["refdes"]]
            if not ds:
                if any(d is not rp and d["refdes"] == rp["refdes"] for d in drv_pins):
                    # TODO-556 decision 16 (TODO-567): every admissible driver is the
                    # receiver's own part instance; no row, disclosed below.
                    same_instance.setdefault(rp["refdes"], set()).add(
                        (net.name, rp["pin_name"]))
                continue
            pairs = []
            for d in ds:
                prio = _priority(d)
                row = _evaluate_pair(
                    net, d, rp, prio, ir=ir, pin_specs=pin_specs,
                    confirmed_voltages=confirmed_voltages, rail_provenance=rail_provenance,
                    comp_by_ref=comp_by_ref, evidence=evidence, pulls=pulls)
                row.driver_selection = _DRIVER_SELECTION[prio]
                pairs.append((d, row))
            results.append(_aggregate(pairs))

    for r in results:
        _attach_expr_notes(r, pin_specs.get((r.receiver_refdes, r.receiver_pin_name)))

    # TODO-596 decision 4: an output pin taken as a receiver. No role swap and no
    # invented driver: the row stays, UNRESOLVABLE with its own reason.
    for r in results:
        _spec = pin_specs.get((r.receiver_refdes, r.receiver_pin_name))
        if (_spec is None or not _spec.pin_type_exact
                or _spec.pin_type not in _RECEIVER_OUTPUT_TYPES):
            continue
        r.status = "UNRESOLVABLE"
        r.unresolvable_reason = SignalUnresolvableReason.RECEIVER_IS_OUTPUT
        r.combined_confidence = "low"
        r.evidence_label = (
            f"Unresolvable — receiver {r.receiver_refdes} pin {r.receiver_pin_name} "
            f"positively matches an output pin group ({_spec.pin_type}); an output "
            f"is not checked as a receiver")
        r.unresolvable_detail = (
            f"Receiver {r.receiver_refdes} pin {r.receiver_pin_name} is an output: it "
            f"matches a {_spec.pin_type} group of the part's extracted pin groups, so no "
            f"input limit applies to it and no driver role is inferred")
        write_trace(
            net_name=r.net_name, step_id="step_08_checker",
            step_display_name="Net compatibility checker", step_type="deterministic",
            decision_path="unresolvable_receiver_is_output",
            inputs={"driver_refdes": r.driver_refdes, "receiver_refdes": r.receiver_refdes,
                    "receiver_pin": r.receiver_pin_name, "pin_type": _spec.pin_type},
            outputs={"status": "UNRESOLVABLE", "reason": "RECEIVER_IS_OUTPUT"},
        )

    if rail_pin_specs is not None:
        _rail_pin_rows(ir, results, rail_pin_specs, pin_specs, confirmed_voltages, rail_provenance,
                       pin_groups, comp_by_ref, passive_refs, not_checked_pins_out)

    if not_checked_out is not None:
        receiver_of_row = {(r.net_name, r.receiver_refdes, r.receiver_pin_name)
                           for r in results}
        entries: list[tuple[tuple[str, int], dict]] = []
        for ref, pins in disclosure_pins.items():
            qualifying = {(n, pn) for n, pn in pins if (n, ref, pn) not in receiver_of_row}
            if not qualifying:
                continue
            part_class, class_evidence = recognised[ref]
            nets = sorted({n for n, _ in qualifying})
            pins_with_rows = len({(r.net_name, r.receiver_pin_name)
                                  for r in results if r.receiver_refdes == ref})
            for i in positions_by_ref[ref]:
                entries.append(((ref, i), {
                    "refdes": ref,
                    "part_number": ir.components[i].part_number,
                    "part_class": part_class,
                    "class_evidence": class_evidence,
                    "checker": "signal",
                    "reason": "NON_IC_PART",
                    "nets": nets,
                    "pins_with_rows": pins_with_rows,
                }))
        entries.sort(key=lambda e: e[0])
        not_checked_out.extend(e for _, e in entries)
        # TODO-556 decision 16: one SAME_INSTANCE entry per part, sorted by refdes.
        for ref in sorted(same_instance):
            dropped = same_instance[ref]
            not_checked_out.append({
                "refdes": ref,
                "part_number": ir.components[positions_by_ref[ref][0]].part_number,
                "checker": "signal",
                "reason": "SAME_INSTANCE",
                "nets": sorted({n for n, _ in dropped}),
                "pins": sorted({pn for _, pn in dropped}),
                "pins_with_rows": len({(r.net_name, r.receiver_pin_name)
                                       for r in results if r.receiver_refdes == ref}),
            })
    return results


_DUP_PIN_SUFFIX_RE = re.compile(r"__\d+$")
_MIN_PLAUSIBLE_ABS_MAX = 1.0


def _rail_pin_rows(ir, results, rail_pin_specs, pin_specs, confirmed_voltages, rail_provenance,
                   pin_groups, comp_by_ref, passive_refs, not_checked_pins_out) -> None:
    """TODO-764 F1: the non-supply pins of ICs on rail nets. The rail net itself is
    skipped by the net loop above (its voltage is known, there is no driver to find),
    which left such a pin (the NRST of a 3.3 V MCU strapped to a 5 V rail) with no row
    and no disclosure. An IC is a part part_class.classify_part gives no class and the
    passive test does not take; a supply pin is one step_08b's _admit_supply_pin admits
    (imported here, not copied); a pin on a ground net is not enrolled.

    A rail with a confirmed voltage and a pin with a finite absolute maximum: one row,
    FAIL when the rail is above the maximum, else PASS (the existing statuses; the
    row's driver label is the rail net name, TODO-764 R3). Any other pin is one not_checked_pins entry (RAIL_PIN_NO_ABS_MAX,
    RAIL_PIN_UNCONFIRMED_RAIL or RAIL_PIN_IMPLAUSIBLE_ABS_MAX); a pin is never silently dropped."""
    from steps.step_08b_supply_checker import _admit_supply_pin  # 08b imports this module
    norm_cv = {_normalize_net_name(n): v for n, v in confirmed_voltages.items()
               if v is not None}
    norm_ground = {_normalize_net_name(n) for n in ir.ground_nets}
    for net in ir.nets:
        nn = _normalize_net_name(net.name)
        if nn in norm_ground:
            continue
        v = confirmed_voltages.get(net.name)
        if v is None:
            v = norm_cv.get(nn)
        if v is None and net.name not in ir.power_nets and nn not in norm_cv:
            continue  # not a rail net
        for refdes, pin_id in net.pins:
            comp = comp_by_ref.get(refdes)
            if comp is None or refdes in passive_refs or classify_part(comp) is not None:
                continue
            pin = next((p for p in comp.pins if p.pin_id == pin_id), None)
            if pin is None:
                continue
            groups = (pin_groups or {}).get(_metadata_key(comp))
            # TODO-764 G1: the supply-pin rule is asked about the name without a duplicate-pin
            # suffix (PVIN__1 is PVIN); a pin that then counts as supply is not enrolled here.
            bare = _DUP_PIN_SUFFIX_RE.sub("", pin.pin_name or "")
            probe = pin if bare == (pin.pin_name or "") else _copy.copy(pin)
            if probe is not pin:
                probe.pin_name = bare
            if _admit_supply_pin(comp, probe, groups):
                continue
            # a pin of a confirmed rail that is not in ir.power_nets keeps its spec in pin_specs
            spec = rail_pin_specs.get((refdes, pin.pin_name)) or pin_specs.get((refdes, pin.pin_name))
            abs_max = spec.absolute_max_voltage if spec is not None else None
            reason = None
            if v is None:
                reason = "RAIL_PIN_UNCONFIRMED_RAIL"
            elif not _finite(abs_max):
                reason = "RAIL_PIN_NO_ABS_MAX"
            elif abs_max < _MIN_PLAUSIBLE_ABS_MAX:
                # TODO-764 G2: a cached limit under 1 V is a mis-assigned group row, not a limit
                reason = "RAIL_PIN_IMPLAUSIBLE_ABS_MAX"
            if reason is not None:
                if not_checked_pins_out is not None:
                    not_checked_pins_out.append({
                        "refdes": refdes, "part_number": comp.part_number,
                        "pin_name": pin.pin_name, "pin_id": pin_id, "net": net.name,
                        "checker": "signal", "reason": reason})
                continue
            status = "FAIL" if v > abs_max else "PASS"
            prov = rail_provenance.get(net.name) if rail_provenance else None
            if rail_provenance is None:
                drv_conf, src = "high", "power_domain"
            else:
                drv_conf = prov.confidence if prov else "low"
                src = prov.source if prov else "power_domain"
            recv_conf = spec.confidence
            label = (f"RAIL_PIN_OVER_ABS_MAX: rail {net.name} {v}V exceeds {refdes} pin {pin.pin_name} absolute max {abs_max}V"
                     if status == "FAIL" else
                     f"rail {net.name} {v}V is within {refdes} pin {pin.pin_name} absolute max {abs_max}V")
            if not spec.pin_type_exact:
                label += " (receiver limits from the part's default pin group; pin not listed)"
            row = _row(net.name, status, {"refdes": net.name, "pin_name": None, "pin_id": None},
                       {"refdes": refdes, "pin_name": pin.pin_name, "pin_id": pin_id},
                       driver_voltage=v, driver_voltage_source=src,
                       receiver_VIH_max=spec.VIH_max, receiver_abs_max=abs_max,
                       receiver_confidence=recv_conf, driver_confidence=drv_conf,
                       combined_confidence=combined_confidence(drv_conf, recv_conf),
                       evidence_label=label, unresolvable_reason=None,
                       receiver_VIH_min=spec.VIH_min,
                       citation=_signal_citation(spec, status, v),
                       driver_selection="rail_net")
            _attach_expr_notes(row, spec)
            results.append(row)
            write_trace(net_name=net.name, step_id="step_08_checker",
                        step_display_name="Net compatibility checker", step_type="deterministic",
                        decision_path="rail_pin_abs_max",
                        inputs={"receiver_refdes": refdes, "receiver_pin": pin.pin_name,
                                "rail_voltage": v, "abs_max": abs_max},
                        outputs={"status": status, "evidence": label})


def _attach_expr_notes(result: CheckResult, spec: ValidatedPinSpec | None) -> None:
    """TODO-336: surface step_05's rail-expression notes on every result for a
    receiver whose spec carries them. The evidence label gains a " [note; note]"
    suffix. A "no receiver specs" UNRESOLVABLE (the only rows emitted with all
    three receiver limits None) names the notes as its reason, because an
    unresolved expression field is exactly why the spec is missing. Status is
    never touched here."""
    notes = getattr(spec, "expr_notes", None) if spec is not None else None
    if not notes:
        return
    joined = "; ".join(notes)
    result.evidence_label = f"{result.evidence_label} [{joined}]"
    if (result.status == "UNRESOLVABLE" and result.receiver_VIH_min is None
            and result.receiver_VIH_max is None and result.receiver_abs_max is None):
        # TODO-557 R7: a no-driver row keeps its own reason and detail.
        if result.unresolvable_reason is SignalUnresolvableReason.NO_DRIVER_ON_NET:
            return
        if result.driver_voltage is None:
            result.unresolvable_reason = SignalUnresolvableReason.NO_DRIVER_VOLTAGE_NO_RECEIVER_SPECS
            result.unresolvable_detail = (
                f"Neither driver voltage nor receiver pin specs could be determined — "
                f"receiver specs unresolved: {joined}")
        else:
            # TODO-718: a cache-gate refusal names itself (only while cache_gate.ENFORCE).
            result.unresolvable_reason = (
                SignalUnresolvableReason.CACHE_GATE_REJECTED
                if any("CACHE_GATE_REJECTED" in n for n in notes)
                else SignalUnresolvableReason.RECEIVER_SPECS_UNRESOLVED)
            result.unresolvable_detail = (
                f"Receiver specs unresolved — {result.receiver_refdes}: {joined}")
