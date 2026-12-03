"""TODO-596 checker commit (Rulings 2026-11-28, round "after the projection recon"):
decision 2 rails by symbol name (step_05), decision 3 power pins are not signal endpoints
(step_08), decision 4 RECEIVER_IS_OUTPUT (step_08), decision 5 matcher rules (a)-(c)
(pin_match)."""
import json
import os
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from steps import checker_registry  # noqa: E402
from steps.pin_match import (  # noqa: E402
    listing_supply_groups, match_groups, pin_match_meta, resolve_pin_spec_from_groups)
from steps.step_02_parser import ComponentIR, MergedRefdes, NetIR, NetlistIR, PinIR  # noqa: E402
from steps.step_05_validator import (  # noqa: E402
    RAIL_AMBIGUOUS, RAIL_SYMBOL_NOT_ON_PART, ValidatedPinSpec, resolve_rail_voltage, validate)
from steps.step_08_checker import SignalUnresolvableReason as R, _not_endpoint_pins, run  # noqa: E402

CONFIRMED = {"VCC_5V": 5.0, "VCC_3V3": 3.3}


def _g(name, pins, pin_type="digital_input", **kw):
    d = {"group_name": name, "pin_type": pin_type, "example_pins": pins}
    d.update(kw)
    return d


def _names(hits):
    return [h["group_name"] for h in hits]


# ── decision 5: matcher rules ─────────────────────────────────────────────────

SI = [_g("CLKOUT", ["OUT0", "OUT1"], "digital_output"),
      _g("CTRL", ["RSTb", "INTRb", "A0/CSb", "OEb"]),
      _g("I2C", ["SDA", "SCL"], "bidirectional")]


@pytest.mark.parametrize("pname", ["~{RST}", "~RST", "~{INTR}", "A0/~{CS}", "~{OE}"])
def test_rule_a_active_low_forms_bind(pname):
    kind, hits = match_groups("7", pname, SI)
    assert (kind, _names(hits)) == ("rule", ["CTRL"])
    assert pin_match_meta("7", pname, {"pin_groups": SI}) == (True, False)
    assert resolve_pin_spec_from_groups("7", pname, {"pin_groups": SI})["group_name"] == "CTRL"


def test_rule_a_symbol_name_counts():
    assert match_groups("7", "7", SI, symbol_name="~{RST}") == ("rule", [SI[1]])


def test_rule_a_needs_an_active_low_part():
    # "RST" is no active-low form; nothing else matches it
    assert match_groups("7", "RST", SI) == ("none", [])
    assert match_groups("7", "~{CLIM}", [_g("x", ["CLIMb"])])[0] == "rule"
    # "Climb": the letter before the b is lower case, so it is no active-low form
    assert match_groups("7", "~{CLIM}", [_g("x", ["Climb"])]) == ("none", [])


HX = [_g("VDD", ["VDD"], "power", supply_max=5.5),
      _g("GND", ["GND"], "power"),
      _g("OUT Digital Output", ["OUT"], "digital_output")]


@pytest.mark.parametrize("pname, group", [("VOut", "OUT Digital Output"), ("Vout", "OUT Digital Output")])
def test_rule_b_leading_v_optional(pname, group):
    assert (lambda k_h: (k_h[0], _names(k_h[1])))(match_groups("1", pname, HX)) == ("rule", [group])


def test_rule_b_both_directions_and_suffix():
    gs = [_g("Supply", ["VIN1"], "power", supply_max=6.0), _g("O", ["VOUT"], "digital_output")]
    assert _names(match_groups("3", "IN1", gs)[1]) == ["Supply"]
    assert _names(match_groups("4", "OUT", gs)[1]) == ["O"]
    assert match_groups("5", "IN2", gs) == ("none", [])


def test_rule_c_legacy_entry():
    gs = [_g("Input", ["VIN (10, 11, 12)", "EN (3)"], "power", supply_max=36.0),
          _g("FB", ["FB"], "analog")]
    assert match_groups("10", "VIN", gs) == ("rule", [gs[0]])
    assert match_groups("3", "EN", gs) == ("rule", [gs[0]])
    assert _names(listing_supply_groups("10", "VIN", {"pin_groups": gs})) == ["Input"]


def test_rule_ambiguous_binds_nothing():
    # S2 binds "~RST" (norm RST) before any rule runs
    gs = [_g("A", ["RSTb"]), _g("C", ["~RST"])]
    assert match_groups("1", "~{RST}", gs) == ("norm", [gs[1]])
    # two groups hold an active-low RST: the rules do not pick
    amb = [_g("A", ["RSTb"]), _g("B", ["xb/RSTb"]), _g("dflt", ["X"])]
    assert match_groups("1", "~{RST}", amb) == ("none", [])
    res = {"pin_groups": amb, "default_group": "dflt"}
    assert resolve_pin_spec_from_groups("1", "~{RST}", res)["group_name"] == "dflt"
    assert pin_match_meta("1", "~{RST}", res) == (False, False)


def test_rules_do_not_override_a_stage_hit():
    gs = [_g("IN", ["IN"], "digital_input"), _g("Power", ["VIN"], "power", supply_max=6.0)]
    assert match_groups("1", "IN", gs) == ("exact", [gs[0]])
    assert match_groups("1", "VIN", gs) == ("exact", [gs[1]])


def test_listing_rule_admits_one_power_group_with_ceiling_only():
    with_ceiling = [_g("Input supply", ["IN"], "power", supply_abs_max=7.0), _g("O", ["OUT"], "digital_output")]
    assert _names(listing_supply_groups("1", "VIN", {"pin_groups": with_ceiling})) == ["Input supply"]
    no_ceiling = [_g("Input supply", ["IN"], "power"), _g("O", ["OUT"], "digital_output")]
    assert listing_supply_groups("1", "VIN", {"pin_groups": no_ceiling}) == []
    not_power = [_g("Input", ["IN"], "digital_input", supply_max=7.0)]
    assert listing_supply_groups("1", "VIN", {"pin_groups": not_power}) == []
    two = [_g("P1", ["IN"], "power", supply_max=7.0), _g("P2", ["VIN (4)"], "power", supply_max=7.0)]
    assert listing_supply_groups("1", "VIN", {"pin_groups": two}) == []


def test_listing_rule_not_used_when_a_stage_hits():
    gs = [_g("Logic", ["VIN"], "digital_input"), _g("Supply", ["IN"], "power", supply_max=6.0)]
    # S1 hits Logic (not power): the listing is empty and the rules do not run
    assert listing_supply_groups("1", "VIN", {"pin_groups": gs}) == []


def test_rules_run_on_the_package_view():
    g = _g("CTRL", ["?|RSTb"], example_pins_by_package={"QFN-24": ["5|RSTb"]})
    gs = [g, _g("dflt", ["X"])]
    kind, hits = match_groups("5", "~{RST}", gs, package="QFN-24")
    assert kind == "rule" and hits[0] is g


# ── decision 2: rails by symbol name ──────────────────────────────────────────

def test_rail_by_symbol_name_union():
    rails = [("5", 3.3, "VIO"), ("4", None, "GND"), ("8", 5.0, "VDD")]
    assert resolve_rail_voltage("VIO", rails) == (3.3, None)
    assert resolve_rail_voltage("VDD", rails) == (5.0, None)
    assert resolve_rail_voltage("VIO", [(n, v) for n, v, _s in rails]) == (None, RAIL_SYMBOL_NOT_ON_PART)


def test_rail_union_two_voltages_is_ambiguous():
    rails = [("VDDIO", 3.3, ""), ("6", 1.8, "VDDIO")]
    assert resolve_rail_voltage("VDDIO", rails) == (None, RAIL_AMBIGUOUS)


def test_rail_same_symbol_and_pin_name_counts_once():
    assert resolve_rail_voltage("VDD", [("VDD", 3.3, "VDD")]) == (3.3, None)


def test_rail_footnote_fallback_reaches_symbol_names():
    notes = []
    assert resolve_rail_voltage("VDDIO1", [("6", 1.8, "VDDIO")], notes) == (1.8, None)
    assert notes == ["footnote fallback VDDIO1→VDDIO"]


def test_validate_with_symbol_rails():
    spec = validate(part_number="MCP2562", pin_name="1", pin_id="1", VIH_max=None,
                    absolute_max_voltage=None, pin_type="digital_input", source_snippet="",
                    VIH_min_expr="0.7*VIO", absolute_max_voltage_expr="VIO+0.3",
                    rails=[("1", None, "TXD"), ("5", 3.3, "VIO")])
    assert (spec.VIH_min, spec.absolute_max_voltage) == (2.31, 3.6)


# ── decision 3 and 4: step_08 ─────────────────────────────────────────────────

def _ir(comps, merged=None):
    """comps: (refdes, part, [(pin_id, pin_name, net, symbol_name)])."""
    components, by_net = [], {}
    for refdes, part, pins in comps:
        components.append(ComponentIR(refdes=refdes, part_number=part, value=part, pins=[
            PinIR(pin_id=i, pin_name=n, net=net, symbol_name=s) for i, n, net, s in pins]))
        for i, _n, net, _s in pins:
            by_net.setdefault(net, []).append((refdes, i))
    ir = NetlistIR(source_file="t", components=components,
                   nets=[NetIR(name=n, pins=p) for n, p in by_net.items()],
                   power_nets=[n for n in by_net if n in CONFIRMED], ground_nets=[])
    if merged:
        ir.merged_refdes = merged
    return ir


def _spec(pin_name, pin_type, exact=True, open_drain=False, abs_max=3.6):
    return ValidatedPinSpec(part_number="X", pin_name=pin_name, pin_id="1", VIH_max=None,
                            VIH_min=None, absolute_max_voltage=abs_max, pin_type=pin_type,
                            source_snippet="snippet", signal_score=75, confidence="high",
                            is_verified=True, pin_type_exact=exact, open_drain=open_drain)


MCU = ("U1", "MCU", [("10", "IO", "EN", "IO"), ("1", "VCC", "VCC_3V3", "VCC")])
SUPERVISOR = ("U8", "DET", [("2", "2", "EN", "VDD"), ("5", "5", "VCC_3V3", "VOUT")])
DET_CACHE = {"pin_groups": [_g("Power Supply (VDD)", ["VDD"], "power", supply_max=7.0)]}


def test_power_pin_by_symbol_name_is_not_an_endpoint():
    ir = _ir([MCU, SUPERVISOR])
    specs = {("U1", "IO"): _spec("IO", "bidirectional")}
    before = [r for r in run(ir, specs, CONFIRMED) if r.net_name == "EN"]
    assert [r.receiver_refdes for r in before] == ["U8"]
    assert [r for r in run(ir, specs, CONFIRMED, pin_groups={}) if r.net_name == "EN"] == []
    assert _not_endpoint_pins(ir, {}) == {("U8", "2"): "SUPPLY_NAME_SYM", ("U1", "1"): "SUPPLY_NAME_SYM"}


def test_power_pin_by_power_group_match_is_not_an_endpoint():
    sup = ("U8", "DET", [("2", "SENSE", "EN", "")])
    cache = {"pin_groups": [_g("Sense", ["SENSE"], "power", supply_max=7.0)]}
    ir = _ir([MCU, sup])
    specs = {("U1", "IO"): _spec("IO", "bidirectional")}
    assert [r for r in run(ir, specs, CONFIRMED, pin_groups={"DET": cache}) if r.net_name == "EN"] == []
    assert _not_endpoint_pins(ir, {"DET": cache})[("U8", "2")] == "POWER_GROUP"
    # a fallback to a power group is not a positive match; a signal group match keeps the pin
    cache2 = {"pin_groups": [_g("Sense", ["SENSE"], "analog")]}
    assert ("U8", "2") not in _not_endpoint_pins(ir, {"DET": cache2})


def test_braced_symbol_supply_name():
    ir = _ir([("U3", "FLASH", [("8", "8", "N", "V_{DD}")])])
    assert _not_endpoint_pins(ir, {}) == {("U3", "8"): "SUPPLY_NAME_SYM"}


def test_receiver_is_output_replaces_any_status():
    drv = ("U1", "MCU", [("10", "IO", "FLG", "IO"), ("1", "VCC", "VCC_3V3", "VCC")])
    sw = ("U2", "SW", [("3", "FLG", "FLG", "FLG"), ("1", "VCC", "VCC_5V", "VCC")])
    ir = _ir([drv, sw])
    for st in ({"exact": True, "open_drain": True}, {"exact": True, "open_drain": False}):
        specs = {("U1", "IO"): _spec("IO", "digital_input"),
                 ("U2", "FLG"): _spec("FLG", "digital_output", **st)}
        rows = [r for r in run(ir, specs, CONFIRMED) if r.receiver_refdes == "U2"]
        if not st["open_drain"]:
            assert rows == []  # a push-pull exact output is the driver, never a receiver
            continue
        [r] = rows
        assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.RECEIVER_IS_OUTPUT)
        assert r.combined_confidence == "low"
        assert r.evidence_label.startswith("Unresolvable — receiver U2 pin FLG positively matches")
        assert "is an output" in r.unresolvable_detail


def test_receiver_is_output_from_pass():
    drv = ("U1", "MCU", [("10", "IO", "N", "IO"), ("1", "VCC", "VCC_3V3", "VCC")])
    phy = ("U2", "PHY", [("16", "MDIO", "N", "MDIO"), ("1", "VCC", "VCC_3V3", "VCC")])
    ir = _ir([drv, phy])
    pas = run(ir, {("U1", "IO"): _spec("IO", "output"),
                   ("U2", "MDIO"): _spec("MDIO", "bidirectional", abs_max=3.6)}, CONFIRMED)
    assert [(r.receiver_refdes, r.status) for r in pas] == [("U2", "PASS")]
    # the same pin bound to an open-drain output group (the LAN8710A MDIO case before f9c0a69)
    out = run(ir, {("U1", "IO"): _spec("IO", "output"),
                   ("U2", "MDIO"): _spec("MDIO", "output", open_drain=True)}, CONFIRMED)
    [r] = [r for r in out if r.receiver_refdes == "U2"]
    assert (r.status, r.unresolvable_reason) == ("UNRESOLVABLE", R.RECEIVER_IS_OUTPUT)


@pytest.mark.parametrize("pin_type, exact, open_drain", [
    ("digital_output", False, True),     # fallback group: not a positive match
    ("bidirectional", True, True),       # I2C-type open-drain bidirectional pin
    ("digital_input", True, False),
])
def test_receiver_is_output_not_taken(pin_type, exact, open_drain):
    drv = ("U1", "MCU", [("10", "IO", "N", "IO"), ("1", "VCC", "VCC_3V3", "VCC")])
    rcv = ("U2", "P", [("3", "X", "N", "X"), ("1", "VCC", "VCC_3V3", "VCC")])
    ir = _ir([drv, rcv])
    rows = run(ir, {("U1", "IO"): _spec("IO", "bidirectional"),
                    ("U2", "X"): _spec("X", pin_type, exact=exact, open_drain=open_drain)}, CONFIRMED)
    assert all(r.unresolvable_reason is not R.RECEIVER_IS_OUTPUT for r in rows)


def test_merged_refdes_still_wins_over_receiver_is_output():
    drv = ("U1", "MCU", [("10", "IO", "FLG", "IO"), ("1", "VCC", "VCC_3V3", "VCC")])
    sw = ("U2", "SW", [("3", "FLG", "FLG", "FLG"), ("1", "VCC", "VCC_5V", "VCC")])
    merged = {"U2": MergedRefdes(records=2, sheet_paths=["/a/", "/b/"], part_numbers=["SW"],
                                 collided_pins={}, test="records")}
    ir = _ir([drv, sw], merged=merged)
    ctx = types.SimpleNamespace(
        ir=ir, pin_specs={("U1", "IO"): _spec("IO", "digital_input"),
                          ("U2", "FLG"): _spec("FLG", "digital_output", open_drain=True)},
        confirmed_voltages=dict(CONFIRMED), rail_provenance=None, not_checked_parts=[],
        seen_parts={})
    [r] = [r for r in checker_registry._run_signal(ctx) if r.receiver_refdes == "U2"]
    assert r.unresolvable_reason is R.MERGED_REFDES


def test_registry_passes_the_served_caches():
    ir = _ir([MCU, SUPERVISOR])
    ctx = types.SimpleNamespace(ir=ir, pin_specs={("U1", "IO"): _spec("IO", "bidirectional")},
                                confirmed_voltages=dict(CONFIRMED), rail_provenance=None,
                                not_checked_parts=[], seen_parts={"DET": DET_CACHE})
    assert [r for r in checker_registry._run_signal(ctx) if r.net_name == "EN"] == []


def test_schema_knows_the_new_code():
    text = (REPO / "docs" / "report_schema.json").read_text()
    assert json.loads(text) and text.count("RECEIVER_IS_OUTPUT") == 2
