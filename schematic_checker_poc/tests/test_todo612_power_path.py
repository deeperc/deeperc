"""TODO-612 (with TODO-608): step_08b voltages for supply nets behind a power path.

Rulings: the TODO-612 Rulings page, round "2026-11-27" (15 decisions, all defaults).
  1-9, 11  step_08b works out a voltage for a supply-admitted pin whose net has no
           voltage: diodes (drop up to 1.0 V assumed), inductors / ferrites, 2-pin
           jumpers and resistors below 100 ohm, at most two hops, never a transistor;
           only when nothing else on the nets walked can source them; connectors are
           disclosed, not blocking; the result is an interval; a net whose name carries
           a voltage gets nothing. Rows the rule blocks keep NET_VOLTAGE_NOT_CONFIRMED
           and say why in the label.
  10       passive_traversal.parse_resistor_value reads 0E, R_0R_0402, R0402_2R2_1%
           and value/footprint spellings.
  12       the CH340 family's V3 pin on a net with no voltage is an own supply pin
           (OWN_SUPPLY_PIN, token V3), no row.
  13       TODO-608: a pin admitted only because a supply group lists it gets no row
           when it sits on a ground net.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

POC = Path(__file__).resolve().parent.parent
REPO = POC.parent
sys.path.insert(0, str(POC))

from steps import checker_registry, step_08b_supply_checker as sc  # noqa: E402
from steps.passive_traversal import parse_resistor_value  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR  # noqa: E402


# ── fixtures ───────────────────────────────────────────────────────────────────

def _part(refdes, part, value, pins, footprint=""):
    return ComponentIR(refdes=refdes, part_number=part, value=value, footprint=footprint,
                       pins=[PinIR(pin_id=str(pid), pin_name=name, net=net,
                                   symbol_name=sym)
                             for pid, name, net, *rest in pins
                             for sym in [rest[0] if rest else ""]])


def _nets(components):
    nets: dict[str, list] = {}
    for c in components:
        for p in c.pins:
            nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return [NetIR(name=n, pins=pins) for n, pins in nets.items()]


def _group(rail, lo, hi, absmax, pins=None):
    g = {"group_name": f"Supply ({rail})", "pin_type": "power", "supply_rail_name": rail,
         "supply_min": lo, "supply_max": hi, "supply_abs_max": absmax}
    if pins is not None:
        g["example_pins"] = pins
    return {"pin_groups": [g]}


def _diode(ref, anode_net, cathode_net, value="B5819W"):
    return _part(ref, value, value, [(1, "K", cathode_net), (2, "A", anode_net)])


def _two_pin(ref, value, net_a, net_b, footprint=""):
    return _part(ref, value, value, [(1, "1", net_a), (2, "2", net_b)], footprint=footprint)


def _ldo(ref="U2", part="MIC5219", vin_net="/VSYS", vin="VIN"):
    return _part(ref, part, part, [(1, vin, vin_net), (2, "GND", "GND"), (5, "VOUT", "+3V3")])


LDO_GROUPS = {"MIC5219": _group("VIN", 2.5, 12.0, 20.0)}
RAILS = {"VBUS": 5.0, "+5V": 5.0, "+3V3": 3.3, "+12V": 12.0, "/VSYS": None}


def _run(components, groups=LDO_GROUPS, rails=RAILS, pintypes=None, with_nets=True,
         ncp=None):
    kw = {}
    if with_nets:
        kw = {"nets": _nets(components), "pintypes": pintypes or {},
              "ground_nets": ["GND"]}
    return sc.check_component_supplies(components, groups, dict(rails),
                                       not_checked_pins_out=ncp, **kw)


def _row(results, refdes="U2"):
    rows = [r for r in results if r.refdes == refdes]
    assert len(rows) == 1, rows
    return rows[0]


# ── decision 10: resistor value spellings ──────────────────────────────────────

@pytest.mark.parametrize("value,ohms", [
    ("0E", 0.0), ("4E7/R0402", 4.7), ("R_0R_0402", 0.0), ("R0402_2R2_1%", 2.2),
    ("10k/R0603", 10000.0), ("10R/R0603", 10.0), ("0.03R/1%/R1206", 0.03),
    ("2k/1%", 2000.0), ("4k7", 4700.0), ("0R", 0.0), ("100", 100.0),
    ("5,1K", 5100.0),   # TODO-748 D4: a decimal comma is a point
])
def test_parse_resistor_value_spellings(value, ohms):
    assert parse_resistor_value(value) == pytest.approx(ohms)


@pytest.mark.parametrize("value", ["NA/R0603", "NA", "FB0805/600R/2A", "R", "",
                                   None, "1%/10k", "unknown"])
def test_parse_resistor_value_unread(value):
    assert parse_resistor_value(value) is None


# ── decisions 1, 2, 6, 7: one diode from a rail ────────────────────────────────

def test_diode_from_vbus_gives_an_interval_and_passes():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS")]
    r = _row(_run(comps))
    assert r.status == "PASS" and r.unresolvable_reason is None
    assert r.actual_voltage == 5.0 and r.confidence == "medium"
    assert r.evidence_label.startswith("Assumed — supply 4.0-5.0V derived from VBUS through D1, a diode")
    assert "drop up to 1.0V assumed" in r.evidence_label
    assert "within rated range 2.5V - 12.0V" in r.evidence_label


def test_without_nets_nothing_is_derived():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS")]
    r = _row(_run(comps, with_nets=False))
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is sc.SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
    assert r.evidence_label == "Net voltage not confirmed"


def test_registry_adapter_passes_the_netlist():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS")]
    ir = NetlistIR(source_file="x.net", components=comps, nets=_nets(comps),
                   ground_nets=["GND"])
    ctx = SimpleNamespace(ir=ir, seen_parts=LDO_GROUPS, confirmed_voltages=dict(RAILS),
                          derived_provenance={}, not_checked_pins=[], not_checked_parts=[])
    spec = next(s for s in checker_registry.REGISTRY if s.name == "supply")
    rows = [r for r in spec.run(ctx) if r.refdes == "U2"]
    assert [r.status for r in rows] == ["PASS"]


def test_diode_interval_straddling_the_minimum_warns():
    comps = [_part("U22", "W25Q80", "W25Q80", [(8, "VCC", "FLASH_PWR"), (4, "GND", "GND")]),
             _diode("D15", "+3V3", "FLASH_PWR")]
    r = _row(_run(comps, groups={"W25Q80": _group("VCC", 2.7, 3.6, 4.0)}), "U22")
    assert r.status == "WARN" and r.actual_voltage == 3.3
    assert "2.3-3.3V" in r.evidence_label
    assert "the low end is below rated supply min 2.7V" in r.evidence_label


def test_low_end_above_max_fails():
    comps = [_ldo(), _diode("D1", "+12V", "/VSYS")]
    r = _row(_run(comps, groups={"MIC5219": _group("VIN", 2.5, 5.5, 6.0)}))
    assert r.status == "FAIL"
    assert "even the low end exceeds" in r.evidence_label


def test_high_end_over_max_with_low_end_inside_warns():
    comps = [_ldo(), _diode("D1", "+12V", "/VSYS")]
    r = _row(_run(comps, groups={"MIC5219": _group("VIN", 2.5, 11.5, 20.0)}))
    assert r.status == "WARN"
    assert "the high end exceeds rated supply max 11.5V" in r.evidence_label


def test_lossless_bridge_gives_a_single_voltage_confirmed_label():
    comps = [_ldo(vin_net="Net-(U2-VI)"), _two_pin("R9", "0E", "+5V", "Net-(U2-VI)")]
    r = _row(_run(comps))
    assert r.status == "PASS" and r.actual_voltage == 5.0 and r.confidence == "medium"
    assert r.evidence_label.startswith("Confirmed — supply 5.0V derived from +5V through R9, a resistor")


def test_ferrite_bridge():
    comps = [_ldo(vin_net="/VDDA"), _two_pin("FB1", "BLM18", "+3V3", "/VDDA")]
    r = _row(_run(comps))
    assert r.status == "PASS" and r.actual_voltage == 3.3
    assert "FB1, an inductor / ferrite" in r.evidence_label


def test_two_sources_widen_the_interval():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS"), _diode("D2", "+3V3", "/VSYS")]
    r = _row(_run(comps))
    assert r.actual_voltage == 5.0 and "2.3-5.0V" in r.evidence_label


def test_connector_on_the_net_is_disclosed_and_does_not_block():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS"),
             _part("J4", "Header", "Conn_01x40", [(39, "39", "/VSYS"), (38, "38", "GND")])]
    r = _row(_run(comps))
    assert r.status == "PASS"
    assert "also on J4 pin 39: a supply fed there is not checked" in r.evidence_label


def test_decoupling_capacitor_and_pullup_do_not_block():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS"), _two_pin("C5", "10u", "/VSYS", "GND"),
             _two_pin("R7", "10k", "/VSYS", "/EN")]
    assert _row(_run(comps)).status == "PASS"


# ── decision 9: two hops, 2-pin parts only ─────────────────────────────────────

def test_two_hops_jumper_then_diode():
    comps = [_ldo(vin_net="Net-(JP1-B)"), _two_pin("JP1", "Jumper", "Net-(JP1-B)", "/VSYS"),
             _diode("D2", "VBUS", "/VSYS")]
    r = _row(_run(comps))
    assert r.status == "PASS" and "4.0-5.0V" in r.evidence_label
    assert "VBUS through D2, a diode, then JP1, a jumper" in r.evidence_label


def test_three_hops_block():
    comps = [_ldo(vin_net="/A"), _two_pin("JP1", "Jumper", "/A", "/B"),
             _two_pin("JP2", "Jumper", "/B", "/C"), _diode("D2", "VBUS", "/C")]
    r = _row(_run(comps, rails={**RAILS, "/A": None}))
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is sc.SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
    assert "beyond two hops" in r.evidence_label


# ── decisions 3 and 4: blockers ────────────────────────────────────────────────

def test_switchover_with_a_transistor_from_the_battery_is_blocked():
    comps = [_ldo(), _diode("D1", "+5V", "/VSYS"),
             _part("FET1", "WPM2015", "WPM2015", [(1, "G", "/CTRL"), (2, "S", "Net-(BAT1-Pad1)"),
                                                  (3, "D", "/VSYS")])]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is sc.SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
    assert r.evidence_label.startswith("Net voltage not confirmed — not derived: ")
    assert "FET1, a transistor to Net-(BAT1-Pad1)" in r.evidence_label
    assert "a path was found (+5V through D1, a diode)" in r.evidence_label


def test_a_transistor_alone_is_not_a_bridge():
    comps = [_ldo(), _part("Q1", "FDN340P", "FDN340P", [(1, "G", "/CTRL"), (2, "S", "+5V"),
                                                         (3, "D", "/VSYS")])]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE" and "Q1, a transistor to +5V" in r.evidence_label


@pytest.mark.parametrize("extra,text", [
    (_two_pin("R3", "470", "/VSYS", "/OTHER"), "R3, a 470 ohm resistor to /OTHER"),
    (_two_pin("R3", "NA/R0603", "/VSYS", "/OTHER"), "R3, a resistor whose value 'NA/R0603' is not read"),
    (_two_pin("C9", "100n", "/VSYS", "/PUMP"), "C9, a capacitor to /PUMP, which has no voltage"),
    (_two_pin("F1", "MF-MSMF050", "/VSYS", "/XVCC"), "F1, a 2-pin part (MF-MSMF050) that is not a ruled bridge"),
    (_diode("D3", "/OTHER", "/VSYS"), "through D3: "),
])
def test_blockers(extra, text):
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS"), extra]
    if text == "through D3: ":
        comps.append(_part("Q2", "AO3401", "AO3401", [(1, "G", "/X"), (2, "S", "+12V"),
                                                        (3, "D", "/OTHER")]))
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE" and text in r.evidence_label


def test_a_power_out_pin_on_the_net_blocks():
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS"),
             _part("U7", "AP22615", "AP22615", [(1, "OUT", "/VSYS"), (2, "IN", "+5V"),
                                                (3, "EN", "/EN")])]
    r = _row(_run(comps, pintypes={("U7", "1"): "power_out", ("U7", "2"): "power_in"}))
    assert r.status == "UNRESOLVABLE" and "U7 has a power_out pin on /VSYS" in r.evidence_label


def test_the_rows_own_output_pin_on_the_net_blocks():
    comps = [_part("U2", "MIC5219", "MIC5219", [(1, "VIN", "/VSYS"), (3, "DRV", "/VSYS"),
                                                (2, "GND", "GND")]),
             _diode("D1", "VBUS", "/VSYS")]
    r = _row(_run(comps, pintypes={("U2", "3"): "output"}))
    assert r.status == "UNRESOLVABLE" and "U2 pin 3 on the net is its own output pin" in r.evidence_label


def test_a_reversed_diode_is_a_clamp_not_a_source():
    comps = [_ldo(), _diode("D1", "/VSYS", "VBUS")]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE" and r.evidence_label == "Net voltage not confirmed"


def test_an_led_is_not_a_bridge():
    comps = [_ldo(), _two_pin("LED1", "Red", "VBUS", "/VSYS")]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE"
    assert "LED1, a 2-pin part (Red) that is not a ruled bridge" in r.evidence_label


# ── decision 11: the name guard ────────────────────────────────────────────────

@pytest.mark.parametrize("net", ["+17V", "/Power/USB 5V in", "/3V3_AUX", "VDD_1.8V"])
def test_a_net_name_with_a_voltage_gets_nothing(net):
    comps = [_ldo(vin_net=net), _diode("D1", "+12V", net)]
    r = _row(_run(comps, rails={**RAILS, net: None}))
    assert r.status == "UNRESOLVABLE"
    assert "not derived: the net name carries a voltage" in r.evidence_label


# ── decision 12: CH340 V3 ──────────────────────────────────────────────────────

def _ch340(v3_net, part="CH340T", pin_name="V3", sym=""):
    return _part("U5", part, part, [(5, pin_name, v3_net, sym), (20, "VCC", "/CH_VCC"),
                                    (19, "GND", "GND")])


CH_GROUPS = {"CH340T": _group("V3", 3.3, 3.8, 6.5, ["5|V3"]),
             "CH340X": _group("V3", 3.3, 3.8, 6.5, ["5|V3"]),
             "XYZ123": _group("V3", 3.3, 3.8, 6.5, ["5|V3"])}


@pytest.mark.parametrize("part,pin_name,sym", [("CH340T", "V3", ""), ("CH340X", "5", "V3"),
                                               ("CH340T", "V3", "V3")])
def test_ch340_v3_on_a_net_with_no_voltage_is_an_own_pin(part, pin_name, sym):
    ncp = []
    comps = [_ch340("Net-(C4-Pad1)", part, pin_name, sym), _two_pin("C4", "100n", "Net-(C4-Pad1)", "GND"),
             _two_pin("R12", "10k", "Net-(C4-Pad1)", "/GPIO3")]
    rows = _run(comps, groups=CH_GROUPS, ncp=ncp)
    assert not [r for r in rows if r.connected_net == "Net-(C4-Pad1)"]
    assert [(e["refdes"], e["reason"], e["token"]) for e in ncp] == [("U5", "OWN_SUPPLY_PIN", "V3")]


def test_ch340_v3_on_a_rail_keeps_its_row():
    ncp = []
    rows = _run([_ch340("+3V3")], groups=CH_GROUPS, ncp=ncp)
    assert [r.status for r in rows if r.connected_net == "+3V3"] == ["PASS"] and ncp == []


def test_v3_on_another_part_is_not_an_own_pin():
    ncp = []
    rows = _run([_ch340("Net-(C4-Pad1)", part="XYZ123")], groups=CH_GROUPS, ncp=ncp)
    assert [r.status for r in rows if r.connected_net == "Net-(C4-Pad1)"] == ["UNRESOLVABLE"]
    assert ncp == []


# ── decision 13: TODO-608 ground pins admitted by listing ──────────────────────

WROOM = {"ESP32-WROOM-32D-4MB": {"pin_groups": [{
    "group_name": "Power Supply (VDD33)", "pin_type": "power", "supply_rail_name": "VDD33",
    "supply_min": 3.0, "supply_max": 3.6, "supply_abs_max": 3.9,
    "example_pins": ["?|3V3", "?|GND"]}]}}


def _wroom(gnd_net="GND"):
    return _part("U3", "ESP32-WROOM-32D-4MB", "ESP32-WROOM-32D-4MB",
                 [(1, "1", gnd_net, "GND"), (2, "2", "+3V3", "3V3"), (15, "15", gnd_net, "GND")])


def test_listed_ground_pin_on_a_ground_net_gets_no_row():
    rows = _run([_wroom()], groups=WROOM)
    assert [(r.supply_pin_id, r.status) for r in rows] == [("2", "PASS")]


def test_listed_ground_pin_without_the_walk_still_gets_no_row():
    rows = _run([_wroom()], groups=WROOM, with_nets=False)
    assert [r.supply_pin_id for r in rows] == ["2"]


def test_listed_pin_on_a_non_ground_net_keeps_its_row():
    rows = _run([_wroom(gnd_net="/SENSE")], groups=WROOM)
    assert sorted(r.supply_pin_id for r in rows) == ["1", "15", "2"]


def test_a_name_admitted_supply_pin_on_ground_keeps_its_row():
    comp = _part("U9", "MIC5219", "MIC5219", [(1, "VIN", "GND")])
    rows = _run([comp])
    assert [r.supply_pin_name for r in rows] == ["VIN"]


# ── decision 7: no schema change; a derived row validates in a report ─────────

def test_report_with_a_derived_row_validates(tmp_path):
    import jsonschema
    from steps.step_10_report import build_report
    comps = [_ldo(), _diode("D1", "VBUS", "/VSYS")]
    rows = _run(comps)
    report = build_report("x.net", [], dict(RAILS), {}, components=comps,
                          supply_results=rows, output_path=str(tmp_path / "report.json"))
    schema = json.loads((REPO / "docs" / "report_schema.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(report)
    row = next(r for r in report["power_supply_results"] if r["refdes"] == "U2")
    assert row["status"] == "PASS" and row["actual_voltage_v"] == 5.0
