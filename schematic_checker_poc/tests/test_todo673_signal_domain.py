"""TODO-673 + TODO-582 — signal compatibility rules C5a-C5d and physical receiver pin
identity (v0.7.0 era). Regression controls for the ruled rules; synthetic components
built inline, no corpus, no caches on disk.

C5a supply-domain evidence, C5b pull / released states, C5c every admissible driver
per physical receiver, C5d minimum met with no ceiling -> UNRESOLVABLE; pin ids as
additive top-level report keys; the CLI shows the physical pin number."""
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from steps import m2_output_conflict  # noqa: E402
from steps import step_08_checker as s8  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR  # noqa: E402
from steps.step_05_validator import ValidatedPinSpec  # noqa: E402

R = s8.SignalUnresolvableReason
CV = {"P3V3": 3.3, "P5V": 5.0, "P1V8": 1.8, "P1V15": 1.15, "P24V": 24.0}
PROV = {n: s8.RailProvenance("deterministic", "high") for n in CV}


def _ir(*comps):
    components, by_net = [], {}
    for c in comps:
        refdes, pn, pins = c[:3]
        fp = c[3] if len(c) > 3 else ""
        components.append(ComponentIR(
            refdes=refdes, part_number=pn, value=pn, footprint=fp,
            pins=[PinIR(pin_id=i, pin_name=n, net=net) for i, n, net in pins]))
        for i, _n, net in pins:
            by_net.setdefault(net, []).append((refdes, i))
    nets = [NetIR(name=n, pins=p) for n, p in by_net.items()]
    return NetlistIR(source_file="test", components=components, nets=nets,
                     power_nets=[n for n in by_net if n in CV], ground_nets=[])


def _spec(pin_name, pin_type="digital_input", abs_max=None, VIH_min=None, VIH_max=None,
          exact=True, open_drain=False):
    return ValidatedPinSpec(
        part_number="X", pin_name=pin_name, pin_id="1", VIH_max=VIH_max, VIH_min=VIH_min,
        absolute_max_voltage=abs_max, pin_type=pin_type, source_snippet="snippet",
        signal_score=75, confidence="high", is_verified=True, pin_type_exact=exact,
        open_drain=open_drain, expr_notes=[])


def _out(name):
    return _spec(name, pin_type="output")


def _rows(ir, specs, net, **kw):
    return [r for r in s8.run(ir, specs, CV, PROV, **kw) if r.net_name == net]


# a 3.3 V receiver whose input is rated to 3.6 V
RX = ("U2", "RXPART", [("4", "IN", "SIG"), ("1", "VCC", "P3V3")])
RX_SPEC = {("U2", "IN"): _spec("IN", abs_max=3.6, VIH_min=2.0)}


# ── C5a: supply-domain evidence ───────────────────────────────────────────────

SOIC = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
NUM_DRV = ("U1", "NUMPART", [("1", "1", "P5V"), ("2", "OUT", "SIG"), ("3", "3", "NA"),
                             ("4", "4", "NB"), ("5", "5", "NC"), ("6", "6", "ND"),
                             ("7", "7", "NE"), ("8", "8", "NF")], SOIC)
NUM_CACHE = {"NUMPART": {
    "extraction_meta": {"pin_numbers_checked": {"packages": ["SOIC-8"]}},
    "pin_groups": [{"pin_type": "power", "example_pins_by_package": {"SOIC-8": ["1|VDD"]}}]}}


def test_c5a_numeric_supply_pin_needs_package_specific_evidence():
    ir = _ir(NUM_DRV, RX)
    specs = {**RX_SPEC, ("U1", "OUT"): _out("OUT")}
    # without package-specific validation a bare-numbered rail pin sets no domain
    ev = s8._domain_evidence(ir, None)
    assert ("U1", "1") not in ev
    assert s8._resolve_power_domain("U1", ir, CV, {}, pin_name="OUT", evidence=ev) is None
    [r] = _rows(ir, specs, "SIG")
    assert (r.status, r.driver_voltage) == ("UNRESOLVABLE", None)
    # with the package's one power group listing pin 1, the 5 V domain is evidence
    ev = s8._domain_evidence(ir, NUM_CACHE)
    assert ("U1", "1") in ev
    assert s8._resolve_power_domain("U1", ir, CV, {}, pin_name="OUT",
                                    evidence=ev).voltage == 5.0
    [r] = _rows(ir, specs, "SIG", pin_groups=NUM_CACHE)
    assert (r.status, r.driver_voltage) == ("FAIL", 5.0)


def test_c5a_mapped_supply_unresolved_never_falls_back():
    # USB7252 PF pins run from VDD33 (supply map); VDD33 on an unconfirmed net
    u21 = ("U21", "USB7252CT-I/KDX", [("26", "VDD33", "VX"), ("18", "VCORE", "P1V15"),
                                      ("60", "PF17", "SIG")])
    ir = _ir(u21, RX)
    ev = s8._domain_evidence(ir, None)
    assert s8._resolve_power_domain("U21", ir, CV, {}, pin_name="PF17", evidence=ev) is None
    [r] = _rows(ir, RX_SPEC, "SIG")
    assert r.status == "UNRESOLVABLE" and r.driver_voltage is None


def test_c5a_rail_tied_enable_or_sense_never_sets_a_domain():
    en_only = ("U1", "ENPART", [("1", "EN", "P5V"), ("2", "OUT", "SIG")])
    ir = _ir(en_only, RX)
    ev = s8._domain_evidence(ir, None)
    assert ("U1", "1") not in ev
    assert s8._resolve_power_domain("U1", ir, CV, {}, pin_name="OUT", evidence=ev) is None
    # an enable or sense pin tied to 5 V does not change a 3.3 V domain either
    both = ("U1", "ENPART", [("1", "EN", "P5V"), ("5", "SENSE", "P5V"), ("3", "VCC", "P3V3"),
                             ("2", "OUT", "SIG")])
    ir = _ir(both, RX)
    ev = s8._domain_evidence(ir, None)
    assert s8._resolve_power_domain("U1", ir, CV, {}, pin_name="OUT",
                                    evidence=ev).voltage == 3.3
    [r] = _rows(ir, {**RX_SPEC, ("U1", "OUT"): _out("OUT")}, "SIG")
    assert (r.status, r.driver_voltage) == ("PASS", 3.3)


# ── C5b: pulls and released states ────────────────────────────────────────────

PULL5 = ("R1", "10k", [("1", "~", "SIG"), ("2", "~", "P5V")])
DRV33 = ("U1", "DRVPART", [("1", "VCC", "P3V3"), ("2", "OUT", "SIG")])


def test_c5b_active_push_pull_ignores_the_pull_rail():
    ir = _ir(DRV33, RX, PULL5)
    [r] = _rows(ir, {**RX_SPEC, ("U1", "OUT"): _out("OUT")}, "SIG")
    assert (r.status, r.driver_voltage) == ("PASS", 3.3)


def test_c5b_released_open_drain_under_a_5v_pull_fails():
    ir = _ir(DRV33, RX, PULL5)
    specs = {**RX_SPEC, ("U1", "OUT"): _spec("OUT", pin_type="output", open_drain=True)}
    [r] = [r for r in _rows(ir, specs, "SIG") if r.receiver_refdes == "U2"]
    assert (r.status, r.driver_voltage, r.driver_voltage_source) == ("FAIL", 5.0, "pull_up")
    assert (r.driver_refdes, r.driver_pin_id) == ("U1", "2")
    assert "can only sink" in r.evidence_label


def test_c5b_released_high_unproven_stays_no_driver():
    # a second, non-resistor load on the node: the released voltage is not proven
    tvs = ("FB1", "ferrite", [("1", "~", "SIG"), ("2", "~", "NX")])
    ir = _ir(DRV33, RX, PULL5, tvs)
    specs = {**RX_SPEC, ("U1", "OUT"): _spec("OUT", pin_type="output", open_drain=True)}
    [r] = [r for r in _rows(ir, specs, "SIG") if r.receiver_refdes == "U2"]
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.NO_DRIVER_ON_NET)


def test_c5b_non_push_pull_pass_with_reachable_over_limit_pull_is_unresolvable():
    ir = _ir(DRV33, RX, PULL5)
    [r] = _rows(ir, RX_SPEC, "SIG")   # U1 OUT has no spec: a fallback driver
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.DRIVER_NOT_PUSH_PULL)
    assert "if it releases" in r.evidence_label and "P5V 5.0V" in r.evidence_label


# ── C5c: every admissible driver per physical receiver ────────────────────────

DRV5 = ("U3", "DRVPART", [("1", "VCC", "P5V"), ("2", "OUT", "SIG")])
DRVX = ("U3", "DRVPART", [("1", "VCC", "VX"), ("2", "OUT", "SIG")])   # unknown rail


def _both_orders(a, b, *rest):
    return [_ir(a, b, *rest), _ir(b, a, *rest)]


def test_c5c_selectable_3v3_and_5v_drivers_fail_a_3v6_ceiling_in_both_orders():
    specs = {**RX_SPEC, ("U1", "OUT"): _out("OUT"), ("U3", "OUT"): _out("OUT")}
    for ir in _both_orders(DRV33, DRV5, RX):
        [r] = _rows(ir, specs, "SIG")
        assert (r.status, r.driver_refdes, r.driver_voltage, r.driver_pin_id) == (
            "FAIL", "U3", 5.0, "2")
        assert "2 admissible drivers" in r.evidence_label
        # the independent output-conflict finding (step_08f) is kept
        ir.pintypes = {("U1", "2"): "output", ("U3", "2"): "output", ("U2", "4"): "input"}
        conflicts = m2_output_conflict.check_output_conflicts(ir, specs)
        assert [(c.net, c.status, sorted(d["refdes"] for d in c.drivers))
                for c in conflicts] == [("SIG", "FAIL", ["U1", "U3"])]


def test_c5c_mixed_and_unknown_drivers_reach_the_same_outcome_in_reversed_order():
    specs = {**RX_SPEC, ("U1", "OUT"): _out("OUT"), ("U3", "OUT"): _out("OUT")}
    got = []
    for ir in _both_orders(DRV33, DRVX, RX):
        rows = _rows(ir, specs, "SIG")
        # the drivers get no receiver rows; only U2 is a receiver
        assert [(r.receiver_refdes, r.receiver_pin_id) for r in rows] == [("U2", "4")]
        r = rows[0]
        got.append((r.status, r.unresolvable_reason, r.driver_refdes, r.evidence_label))
    assert got[0] == got[1]
    assert got[0][0] == "UNRESOLVABLE"   # a material unknown precludes PASS


def test_c5c_primary_driver_gets_no_receiver_row():
    # bidirectional endpoints (no explicit output): the highest-rail one is primary
    specs = {("U2", "IN"): _spec("IN", pin_type="bidirectional", abs_max=5.5, VIH_min=2.0)}
    for ir in _both_orders(DRV5, RX):
        rows = _rows(ir, specs, "SIG")
        assert "U3" not in [r.receiver_refdes for r in rows]


def test_c5c_two_bounded_safe_drivers_pass():
    rx = ("U2", "RXPART", [("4", "IN", "SIG"), ("1", "VCC", "P5V")])
    specs = {("U2", "IN"): _spec("IN", abs_max=5.5, VIH_max=5.5, VIH_min=2.0),
             ("U1", "OUT"): _out("OUT"), ("U3", "OUT"): _out("OUT")}
    d2 = ("U3", "DRVPART", [("1", "VCC", "P3V3"), ("2", "OUT", "SIG")])
    for ir in _both_orders(DRV33, d2, rx):
        [r] = _rows(ir, specs, "SIG")
        assert (r.status, r.driver_refdes, r.driver_voltage) == ("PASS", "U1", 3.3)


# ── C5d: thresholds ───────────────────────────────────────────────────────────

def test_c5d_minimum_only_24v_is_unresolvable():
    d24 = ("U1", "DRVPART", [("1", "VCC", "P24V"), ("2", "OUT", "SIG")])
    ir = _ir(d24, RX)
    specs = {("U2", "IN"): _spec("IN", VIH_min=2.0), ("U1", "OUT"): _out("OUT")}
    [r] = _rows(ir, specs, "SIG")
    assert (r.status, r.unresolvable_reason, r.driver_voltage) == (
        "UNRESOLVABLE", R.RECEIVER_SPECS_NOT_EXTRACTED, 24.0)
    assert "minimum threshold 2.0V met=True" in r.evidence_label
    assert "applicable ceiling unknown" in r.evidence_label


def test_c5d_below_minimum_keeps_warn():
    d18 = ("U1", "DRVPART", [("1", "VCC", "P1V8"), ("2", "OUT", "SIG")])
    ir = _ir(d18, RX)
    [r] = _rows(ir, {**RX_SPEC, ("U1", "OUT"): _out("OUT")}, "SIG")
    assert r.status == "WARN" and "below receiver VIH_min 2.0V" in r.evidence_label
    # minimum only, not met: still WARN
    assert s8.evaluate_compatibility(1.8, 2.0, None, None)[0] == "WARN"


def test_c5d_finite_bounds_keep_the_margin_policy():
    ev = s8.evaluate_compatibility
    assert ev(3.3, 2.0, None, 3.6)[0] == "PASS"
    assert ev(3.5, 2.0, None, 3.6)[0] == "WARN"     # within 5% of the absolute max
    assert ev(4.0, 2.0, None, 3.6)[0] == "FAIL"
    assert ev(3.3, 2.0, 3.6, None)[0] == "PASS"
    assert ev(3.7, 2.0, 3.6, None)[0] == "FAIL"


def test_c5d_invalid_bounds_are_rejected():
    ev = s8.evaluate_compatibility
    for args in ((3.3, None, None, math.nan), (3.3, math.inf, None, 5.0),
                 (3.3, 2.0, -math.inf, None),
                 (3.3, 3.0, None, 2.5),        # minimum above the absolute max
                 (3.3, 3.0, 2.0, None),        # minimum above VIH_max
                 (3.3, None, 6.0, 5.0)):       # VIH_max above the absolute max
        status, label = ev(*args)
        assert status == "UNRESOLVABLE" and "receiver bounds rejected" in label, args


# ── physical pin identity (TODO-582) and the CLI ──────────────────────────────

OPAMP = ("IC2", "OPAMP", [("3", "IN+", "VB"), ("5", "IN+", "VB"), ("8", "V+", "P5V")])
VB1 = ("U1", "DRVPART", [("1", "VCC", "P3V3"), ("2", "OUT", "VB")])
VB2 = ("U3", "DRVPART", [("1", "VCC", "P3V3"), ("2", "OUT", "VB")])
OPAMP_SPECS = {("IC2", "IN+"): _spec("IN+", pin_type="analog_input", abs_max=5.5, VIH_max=5.5),
               ("U1", "OUT"): _out("OUT"), ("U3", "OUT"): _out("OUT")}


def test_582_same_named_pins_get_one_row_each_under_either_driver_order():
    seen = []
    for ir in _both_orders(VB1, VB2, OPAMP):
        rows = sorted(_rows(ir, OPAMP_SPECS, "VB"), key=lambda r: r.receiver_pin_id)
        assert [(r.receiver_refdes, r.receiver_pin_name, r.receiver_pin_id) for r in rows] == [
            ("IC2", "IN+", "3"), ("IC2", "IN+", "5")]
        assert rows[0].status == rows[1].status == "PASS"
        assert rows[0].evidence_label == rows[1].evidence_label
        seen.append([(r.receiver_pin_id, r.status, r.evidence_label, r.driver_pin_id)
                     for r in rows])
    assert seen[0] == seen[1]


def _report_rows(tmp_path, ir, rows):
    from steps.step_10_report import build_report
    rep = build_report(source_netlist="", results=rows, confirmed_voltages=CV,
                       extraction_metadata={}, output_path=str(tmp_path / "r.json"),
                       components=ir.components)
    return rep["results"]


def test_582_report_rows_carry_pin_ids_as_top_level_keys(tmp_path):
    ir = _ir(VB1, OPAMP)
    rows = _report_rows(tmp_path, ir, _rows(ir, OPAMP_SPECS, "VB"))
    assert sorted((e["receiver_pin_id"], e["driver_pin_id"]) for e in rows) == [
        ("3", "2"), ("5", "2")]
    for e in rows:   # the nested driver / receiver objects are unchanged
        assert "pin_id" not in e["driver"] and "pin_id" not in e["receiver"]


def test_582_cli_shows_the_physical_pin_number(tmp_path):
    import run_checks as rct
    ir = _ir(VB1, OPAMP)
    rows = _report_rows(tmp_path, ir, _rows(ir, OPAMP_SPECS, "VB"))
    lines = sorted(rct._signal_detail(e)[0] for e in rows)
    assert lines == ["driver=U1  receiver=IC2 pin=IN+ (pin 3)",
                     "driver=U1  receiver=IC2 pin=IN+ (pin 5)"]


# ── v3 fix: Codex review repros (#1 #2 #4 #6) and wrong-change guards ─────────

def test_v3_c5a_rail_tied_signal_pin_is_not_supply_evidence():
    # Codex #1: DATA tied to P3V3 says nothing about OUT's supply domain
    drv = ("U1", "DATAPART", [("1", "DATA", "P3V3"), ("2", "OUT", "SIG")])
    ir = _ir(drv, RX)
    ev = s8._domain_evidence(ir, None)
    assert ("U1", "1") not in ev
    [r] = _rows(ir, {**RX_SPEC, ("U1", "OUT"): _out("OUT")}, "SIG")
    assert (r.status, r.driver_voltage) == ("UNRESOLVABLE", None)


def test_v3_c5b_non_push_pull_pass_with_lower_rail_pull_is_not_pass():
    # Codex #2 input A: a released state pulled to 1.8 V is below VIH_min 2.0 V
    pull18 = ("R1", "10k", [("1", "~", "SIG"), ("2", "~", "P1V8")])
    ir = _ir(DRV33, RX, pull18)
    [r] = _rows(ir, RX_SPEC, "SIG")   # U1 OUT has no spec: a fallback driver
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.DRIVER_NOT_PUSH_PULL)
    assert "P1V8 1.8V" in r.evidence_label


def test_v3_c5b_non_push_pull_pass_with_loading_to_unknown_node_is_not_pass():
    # Codex #2 input B: a ferrite to an unknown node leaves the released voltage unknown
    fb = ("FB1", "ferrite", [("1", "~", "SIG"), ("2", "~", "NX")])
    ir = _ir(DRV33, RX, fb)
    [r] = _rows(ir, RX_SPEC, "SIG")
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.DRIVER_NOT_PUSH_PULL)
    assert "FB1" in r.evidence_label


OD_SPECS = {**RX_SPEC, ("U1", "OUT"): _spec("OUT", pin_type="output", open_drain=True)}


def test_v3_c5b_released_high_with_pull_down_is_not_fail():
    # Codex #4 input A: R2 1k to GND makes a divider; 5 V is not the released level
    r2 = ("R2", "1k", [("1", "~", "SIG"), ("2", "~", "GND")])
    ir = _ir(DRV33, RX, PULL5, r2)
    [r] = [r for r in _rows(ir, OD_SPECS, "SIG") if r.receiver_refdes == "U2"]
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.NO_DRIVER_ON_NET)


def test_v3_c5b_released_high_with_resistor_to_unknown_node_is_not_fail():
    # Codex #4 input B: R2 to an unknown signal node; its effect is unknown
    r2 = ("R2", "1k", [("1", "~", "SIG"), ("2", "~", "NX")])
    ir = _ir(DRV33, RX, PULL5, r2)
    [r] = [r for r in _rows(ir, OD_SPECS, "SIG") if r.receiver_refdes == "U2"]
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.NO_DRIVER_ON_NET)


def test_v3_r2_non_push_pull_pass_with_pull_down_to_gnd_stays_pass():
    # ruling R2: a pull-down to GND is a defined low, not an unknown released state
    r2 = ("R2", "10k", [("1", "~", "SIG"), ("2", "~", "GND")])
    ir = _ir(DRV33, RX, r2)
    [r] = _rows(ir, RX_SPEC, "SIG")   # U1 OUT has no spec: a fallback driver
    assert (r.status, r.unresolvable_reason) == ("PASS", None)


def _view(rows):
    return [(r.receiver_refdes, r.receiver_pin_id, r.status, r.driver_refdes,
             r.driver_pin_id, r.evidence_label) for r in rows]


def test_v3_c5c_tied_fallback_primary_does_not_depend_on_input_order():
    # Codex #6: two bidirectional endpoints tied at 3.3 V; U1 (refdes order) is primary
    u1 = ("U1", "BIDIR", [("1", "VCC", "P3V3"), ("2", "OUT", "SIG")])
    u3 = ("U3", "BIDIR", [("1", "VCC", "P3V3"), ("2", "IO", "SIG")])
    specs = {**RX_SPEC,
             ("U1", "OUT"): _spec("OUT", pin_type="bidirectional", abs_max=3.6, VIH_min=2.0),
             ("U3", "IO"): _spec("IO", pin_type="bidirectional", abs_max=3.6, VIH_min=2.0)}
    seen = [_view(_rows(ir, specs, "SIG")) for ir in _both_orders(u1, u3, RX)]
    assert seen[0] == seen[1]
    assert [(v[0], v[1]) for v in seen[0]] == [("U2", "4"), ("U3", "2")]


def test_v3_c5c_tied_fallback_primary_without_rail_in_both_orders():
    # guard: tied primaries with no rail (the first-eligible fallback)
    u1 = ("U1", "BIDIR", [("2", "OUT", "SIG")])
    u3 = ("U3", "BIDIR", [("2", "IO", "SIG")])
    specs = {**RX_SPEC,
             ("U1", "OUT"): _spec("OUT", pin_type="bidirectional", abs_max=3.6, VIH_min=2.0),
             ("U3", "IO"): _spec("IO", pin_type="bidirectional", abs_max=3.6, VIH_min=2.0)}
    seen = [_view(_rows(ir, specs, "SIG")) for ir in _both_orders(u1, u3, RX)]
    assert seen[0] == seen[1]
    assert "U1" not in [v[0] for v in seen[0]]


def test_v3_row_order_does_not_depend_on_endpoint_order():
    # Codex #6 second input: OPAMP's endpoints reversed
    rev = ("IC2", "OPAMP", [("5", "IN+", "VB"), ("3", "IN+", "VB"), ("8", "V+", "P5V")])
    a = _view(_rows(_ir(VB1, OPAMP), OPAMP_SPECS, "VB"))
    b = _view(_rows(_ir(VB1, rev), OPAMP_SPECS, "VB"))
    assert a == b
    assert [v[1] for v in a] == ["3", "5"]


def test_v3_guard_warn_outranks_unknown_driver():
    # guard: a proven WARN (1.8 V below VIH_min) beats an unknown-voltage driver
    d18 = ("U1", "DRVPART", [("1", "VCC", "P1V8"), ("2", "OUT", "SIG")])
    specs = {**RX_SPEC, ("U1", "OUT"): _out("OUT"), ("U3", "OUT"): _out("OUT")}
    for ir in _both_orders(d18, DRVX, RX):
        [r] = _rows(ir, specs, "SIG")
        assert (r.status, r.driver_refdes) == ("WARN", "U1")


def test_v3_guard_drivers_on_one_refdes_sort_by_physical_pin():
    # guard: two OUT pins of one part, ids 9 and 10 (natural order 9 < 10)
    a = ("U1", "DUAL", [("1", "VCC", "P3V3"), ("9", "OUT", "SIG"), ("10", "OUT", "SIG")])
    b = ("U1", "DUAL", [("1", "VCC", "P3V3"), ("10", "OUT", "SIG"), ("9", "OUT", "SIG")])
    specs = {**RX_SPEC, ("U1", "OUT"): _out("OUT")}
    la = _view(_rows(_ir(a, RX), specs, "SIG"))
    lb = _view(_rows(_ir(b, RX), specs, "SIG"))
    assert la == lb
    label = la[0][5]
    assert label.index("U1.9 ") < label.index("U1.10 ")


def test_582_old_report_without_ids_renders_unchanged():
    import run_checks as rct
    old = {"driver": {"refdes": "U1"}, "receiver": {"refdes": "IC2", "pin_name": "IN+"},
           "evidence_label": "e", "confidence": "high"}
    assert rct._signal_detail(old) == ["driver=U1  receiver=IC2 pin=IN+", "evidence: e",
                                       "confidence: high"]
