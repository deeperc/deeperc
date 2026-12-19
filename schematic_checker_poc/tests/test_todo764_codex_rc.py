"""TODO-764: Codex release-candidate fixes F1-F6 (+ resume rulings R2, R3).

Synthetic parts and net names only.
"""
import pytest

from steps import step_08_checker as s8
from steps import m2_output_conflict as m2
from steps.step_02_parser import ComponentIR, PinIR, NetIR, NetlistIR
from steps.step_05_validator import ValidatedPinSpec
from steps.step_06_power import classify_power_augmented
from steps.step_08b_supply_checker import check_component_supplies
import pipeline

# fixtures / helpers of the TODO-690 test module (stand-in cache layer for T6)
from tests.test_todo690_power_only_supply import world, _run, _po  # noqa: F401


def _spec(part, pin, pid, abs_max=None, vih_min=None, vih_max=None, pin_type="input",
          exact=True, open_drain=False):
    return ValidatedPinSpec(
        part_number=part, pin_name=pin, pin_id=pid, VIH_max=vih_max, VIH_min=vih_min,
        absolute_max_voltage=abs_max, pin_type=pin_type, source_snippet=None,
        signal_score=0, confidence="high", is_verified=True,
        pin_type_exact=exact, open_drain=open_drain)


def _comp(refdes, pins, part="PART", value=None):
    return ComponentIR(refdes=refdes, part_number=part, value=value or part,
                       pins=[PinIR(pin_id=i, pin_name=n, net=net) for i, n, net in pins])


def _ir(comps, pintypes=None, power_nets=(), ground_nets=(), nonrail=None):
    nets: dict = {}
    for c in comps:
        for p in c.pins:
            if p.net:
                nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    ir = NetlistIR(source_file="t", components=comps,
                   nets=[NetIR(name=n, pins=pp) for n, pp in nets.items()],
                   power_nets=list(power_nets), ground_nets=list(ground_nets),
                   pintypes=pintypes or {})
    if nonrail is not None:
        ir.rail_map_nonrail = list(nonrail)
    return ir


# ── T1 (F1) ───────────────────────────────────────────────────────────────────

def _t1(abs_max, rail_confirmed=True, extra=()):
    u1 = _comp("U1", [("1", "VCC", "P3V3"), ("2", "NRST", "P5V"), ("3", "GND", "GND")],
               part="MCU1")
    comps = [u1, *extra]
    ir = _ir(comps, power_nets=["P3V3", "P5V"], ground_nets=["GND"])
    cv = {"P3V3": 3.3, "P5V": 5.0 if rail_confirmed else None}
    rps = {} if abs_max is None else {("U1", "NRST"): _spec("MCU1", "NRST", "2", abs_max)}
    nc: list = []
    rows = s8.run(ir, {}, cv, rail_pin_specs=rps, not_checked_pins_out=nc, pin_groups={})
    return rows, nc


def test_t1_fail_above_abs_max():
    rows, nc = _t1(4.0)
    assert [(r.status, r.receiver_refdes, r.receiver_pin_name) for r in rows] == [
        ("FAIL", "U1", "NRST")]
    assert rows[0].driver_refdes == "P5V" and rows[0].driver_voltage == 5.0  # R3
    assert rows[0].evidence_label.startswith("RAIL_PIN_OVER_ABS_MAX")  # G3
    assert nc == []


def test_t1_pass_below_abs_max():
    rows, nc = _t1(6.0)
    assert [r.status for r in rows] == ["PASS"] and nc == []


def test_t1_no_limit_is_not_checked():
    rows, nc = _t1(None)
    assert rows == []
    assert [(e["refdes"], e["pin_name"], e["reason"]) for e in nc] == [
        ("U1", "NRST", "RAIL_PIN_NO_ABS_MAX")]


def test_t1_unconfirmed_rail_is_not_checked():
    rows, nc = _t1(4.0, rail_confirmed=False)
    assert rows == []
    assert [(e["refdes"], e["reason"]) for e in nc] == [("U1", "RAIL_PIN_UNCONFIRMED_RAIL")]


def test_t1_passives_and_connectors_not_enrolled():
    r1 = _comp("R1", [("1", "1", "P5V"), ("2", "2", "SIG")], part="4k7")
    j1 = _comp("J1", [("1", "PIN1", "P5V")], part="CONN")
    rows, nc = _t1(6.0, extra=[r1, j1])
    assert [r.receiver_refdes for r in rows] == ["U1"]
    assert all(e["refdes"] == "U1" for e in nc)


def test_t1_assembled_report_not_all_pass():
    rows, _ = _t1(4.0)
    report = {"results": [{"status": r.status} for r in rows]}
    assert pipeline.classify_report(report) == "has_fail"


# ── T2 (F2) ───────────────────────────────────────────────────────────────────

def test_t2_whole_token_voltages():
    assert classify_power_augmented("Net-(U1-VDD_13V3)") == (True, 13.3)
    assert classify_power_augmented("Net-(U1-VDD_1V25)") == (True, 1.25)
    assert classify_power_augmented("Net-(U1-VDD_12V5)") == (True, 12.5)
    assert classify_power_augmented("Net-(5V0-Pad1)") == (True, 5.0)
    assert classify_power_augmented("Net-(U1--12V)") == (True, -12.0)


def test_t2_13v3_net_does_not_pass_a_3v3_supply():
    net = "Net-(U1-VDD_13V3)"
    v = classify_power_augmented(net)[1]
    grp = {"group_name": "Supply", "pin_type": "power", "supply_rail_name": "VCC",
           "supply_min": 2.7, "supply_max": 3.6, "absolute_max_voltage": 4.0,
           "applies_to": "VCC", "example_pins": ["VCC"]}
    u1 = _comp("U1", [("1", "VCC", net), ("2", "GND", "GND")], part="TDX764")
    res = check_component_supplies([u1], {"TDX764": {"pin_groups": [grp]}}, {net: v})
    assert res and all(r.status != "PASS" for r in res)


def test_t2b_selector_part_pad_stays_undecided():
    assert classify_power_augmented("Net-(5.0V/3.3V1-Pad2)") == (True, None)


# ── T3 (F3) ───────────────────────────────────────────────────────────────────

def _t3(nonrail):
    u1 = _comp("U1", [("1", "VCC", "P5V"), ("2", "OUT", "VREF"), ("3", "GND", "GND")],
               part="DRV1")
    u2 = _comp("U2", [("1", "IN", "VREF"), ("2", "GND", "GND")], part="RCV1")
    ir = _ir([u1, u2], power_nets=["P5V"], ground_nets=["GND"], nonrail=nonrail)
    specs = {("U1", "OUT"): _spec("DRV1", "OUT", "2", pin_type="output"),
             ("U2", "IN"): _spec("RCV1", "IN", "1", abs_max=3.6)}
    return s8.run(ir, specs, {"P5V": 5.0})


def test_t3_declared_nonrail_is_checked():
    rows = _t3(["VREF"])
    assert [(r.status, r.receiver_refdes, r.receiver_pin_name) for r in rows] == [
        ("FAIL", "U2", "IN")]


def test_t3_without_declaration_as_at_base():
    assert _t3(None) == []


def test_t3_m2_two_outputs_on_declared_nonrail_5v():
    a = _comp("U1", [("1", "O", "+5V")], part="A")
    b = _comp("U2", [("1", "O", "+5V")], part="B")
    pt = {("U1", "1"): "output", ("U2", "1"): "output"}
    assert [f.net for f in m2.check_output_conflicts(_ir([a, b], pt, nonrail=["+5V"]), {})] == ["+5V"]
    assert m2.check_output_conflicts(_ir([a, b], pt), {}) == []


# ── T4 (F4) ───────────────────────────────────────────────────────────────────

def _t4(name, value="4k7"):
    u1 = _comp("U1", [("1", "VCC", "P3V3"), ("2", "OUT", "SIG")], part="DRV1")
    u2 = _comp("U2", [("1", "VCC", "P3V3"), ("2", "IN", "SIG")], part="RCV1")
    r = _comp(name, [("1", "1", "SIG"), ("2", "2", "P5V")], part=value, value=value)
    ir = _ir([u1, u2, r], power_nets=["P3V3", "P5V"])
    specs = {("U1", "OUT"): _spec("DRV1", "OUT", "2", pin_type="bidirectional"),
             ("U2", "IN"): _spec("RCV1", "IN", "2", abs_max=3.6)}
    rows = s8.run(ir, specs, {"P3V3": 3.3, "P5V": 5.0})
    return [(x.net_name, x.status, x.receiver_refdes, x.receiver_pin_name,
             x.unresolvable_reason, x.evidence_label.replace(name, "RX")) for x in rows]


def test_t4_resistor_names_give_identical_results():
    ref = _t4("R1")
    assert ref  # a row exists
    for n in ("RP1", "RPU1", "RS1", "RB1", "RM1"):
        assert _t4(n) == ref, n


@pytest.mark.parametrize("name,value", [("REG1", "LDO"), ("RST1", "RESET")])
def test_t4_non_resistors_unchanged(name, value):
    comp = _comp(name, [("1", "1", "SIG"), ("2", "2", "P5V")], part=value, value=value)
    assert not s8._is_passive_part(comp)


def test_g4_network_part_handled_as_at_base():
    rm = _comp("RM1", [(str(i), str(i), "SIG" if i < 3 else "P5V") for i in range(1, 5)],
               part="4k7", value="4k7")
    assert s8.refdes_class("RM1", 4, "4k7") == "network"
    assert not s8._is_passive_part(rm)
    # an RM array is not seen by the pull search (as at BASE): its pins stay signal endpoints
    ir = _ir([rm], power_nets=["P5V"])
    pulls = s8._net_pulls(ir.nets[0] if ir.nets[0].name == "SIG" else ir.nets[1], {"RM1": rm},
                          {"P5V": 5.0}, ir)
    assert pulls.rails == [] and pulls.loading == []
    # the regex still takes RN
    assert s8._is_passive_part(_comp("RN1", [("1", "1", "SIG"), ("2", "2", "P5V")], part="4k7"))


# ── G1 / G2 (resume 2 rulings) ─────────────────────────────────────────────────

def test_g1_duplicate_suffix_supply_pin_not_enrolled():
    u1 = _comp("U1", [("1", "PVIN__1", "P12V"), ("2", "GND", "GND")], part="REG1")
    ir = _ir([u1], power_nets=["P12V"], ground_nets=["GND"])
    rps = {("U1", "PVIN__1"): _spec("REG1", "PVIN__1", "1", 7.0)}
    # the part's power group lists PVIN; the netlist names the pin PVIN__1 (duplicate-pin suffix)
    groups = {s8._metadata_key(u1): {"pin_groups": [
        {"pin_type": "power", "supply_abs_max": 20.0, "supply_max": 17.0,
         "example_pins": ["PVIN"]}]}}
    nc: list = []
    rows = s8.run(ir, {}, {"P12V": 12.0}, rail_pin_specs=rps, not_checked_pins_out=nc,
                  pin_groups=groups)
    assert rows == [] and nc == []


def test_g1_non_supply_name_with_suffix_still_enrolled():
    u1 = _comp("U1", [("1", "NRST__1", "P5V"), ("2", "GND", "GND")], part="MCU1")
    ir = _ir([u1], power_nets=["P5V"], ground_nets=["GND"])
    rps = {("U1", "NRST__1"): _spec("MCU1", "NRST__1", "1", 4.0)}
    rows = s8.run(ir, {}, {"P5V": 5.0}, rail_pin_specs=rps, not_checked_pins_out=[], pin_groups={})
    assert [r.status for r in rows] == ["FAIL"]


def test_g2_implausible_abs_max_is_not_checked():
    rows, nc = _t1(0.3)
    assert rows == []
    assert [(e["refdes"], e["pin_name"], e["reason"]) for e in nc] == [
        ("U1", "NRST", "RAIL_PIN_IMPLAUSIBLE_ABS_MAX")]


# ── T5 (F5) ───────────────────────────────────────────────────────────────────

def _chip(refdes, part, cs_net):
    return _comp(refdes, [("1", "CS#_1", cs_net), ("2", "DOUT_2", "DATA")], part=part)


def _t5(parts):
    comps = [_chip(f"U{i}", p, f"CS{i}") for i, p in enumerate(parts, 1)]
    comps.append(_comp("U9", [(str(i), f"GPIO{i}", f"CS{i}") for i in range(1, len(parts) + 1)],
                       part="MCU"))
    pt = {(f"U{i}", "2"): "output" for i in range(1, len(parts) + 1)}
    ir = _ir(comps, pt)
    return ir, [f.net for f in m2.check_output_conflicts(ir, {})]


def test_t5_max7221_like_parts_conflict():
    assert _t5(["MAX7221CNG", "MAX7221CNG"])[1] == ["DATA"]


@pytest.mark.parametrize("part", ["W25Q128JVSIQ", "ESP-PSRAM32", "23LC1024", "24LC256",
                                  "FM25V10", "IS66WV1M16"])
def test_t5_memory_parts_group(part):
    ir, fails = _t5([part, part])
    assert fails == []
    res = next(r for r in m2.classify_netlist(ir, {}) if r.net_name == "DATA")
    assert m2.REASON_CHIPSELECT_OUTPUTS in res.reason


def test_t5_mixed_memory_and_non_memory_fails():
    assert _t5(["W25Q128JVSIQ", "MAX7221CNG"])[1] == ["DATA"]


def test_t5_empty_part_number_reads_the_value():
    a = _chip("U1", "~", "CS1"); a.value = "W25Q128JV"
    b = _chip("U2", "", "CS2"); b.value = "ESP-PSRAM32"
    assert m2._is_memory_part(a) and m2._is_memory_part(b)


# ── T6 (F6) ───────────────────────────────────────────────────────────────────

def test_t6_kept_fallback_sets_resolved_mpn(tmp_path, world):
    world.served["STM32F103C8T6"] = "stm32f103c8t6"
    comps = [("U1", "~", [("Manufacturer Part Number", "STM32F103C8T6")],
              [("1", "VCC", "+5V"), ("2", "GND", "GND"), ("3", "IO1", "SIG")])]
    ctx, _ = _run(tmp_path, comps)
    c = next(x for x in ctx.ir.components if x.refdes == "U1")
    assert c.part_number == "~" and c.effective_mpn == "STM32F103C8T6"


def test_t6_power_only_fallback_sets_resolved_mpn(tmp_path, world):
    world.served["STM32F103C8T6"] = "stm32f103c8t6"
    ctx, _ = _run(tmp_path, [_po(value="~", fields=[("Manufacturer Part Number",
                                                     "STM32F103C8T6")])])
    c = next(x for x in ctx.ir.components if x.refdes == "U1")
    assert c.part_number == "~" and c.effective_mpn == "STM32F103C8T6"
