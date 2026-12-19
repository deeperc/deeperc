"""TODO-748 + 749 (build b): one rule for part names, resistor values read right or not at all.

Rulings: TODO-670 Rulings 2026-12-16 (D1-D7) and the resume rulings R1-R5.
  D1  a part's class comes from the letters at the start of its refdes, up to the first
      non-letter, ignoring case; the letters must equal a listed name.
  R1  letters that start with R and are not a listed name make an ordinary resistor only
      with exactly two pins AND a value that reads as a resistance.
  D4  one rule for resistor values in resistance_ohms and parse_resistor_value.
  D5/R3  an unreadable (or blank) value gives no PASS and no FAIL: UNRESOLVABLE,
      PULL_VALUE_UNREADABLE.
"""
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

POC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(POC))

from steps import step_08b_supply_checker as sc  # noqa: E402
from steps import step_08g_pullup_presence as s08g  # noqa: E402
from steps.component_values import resistance_ohms  # noqa: E402
from steps.part_class import refdes_class, is_passive_class  # noqa: E402
from steps.passive_traversal import parse_resistor_value, classify_component, BridgeType  # noqa: E402
from steps.peripheral_kb import Signal, KBSource, Peripheral, PinRole, PinFunctionEntry  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR  # noqa: E402
from steps.step_08d_peripheral_checker import (  # noqa: E402
    FindingReason, PeripheralViolation, Severity, _has_pullup, _is_passive_refdes,
    check_peripheral_buses,
)
from steps.step_10_report import build_report  # noqa: E402


# ── T1: the helper ─────────────────────────────────────────────────────────────

_LISTED = {
    "R": "resistor", "RN": "resistor", "RP": "resistor", "RA": "resistor",
    "RM": "resistor", "RR": "resistor", "RV": "variable", "C": "capacitor",
    "L": "inductor", "FB": "bead", "D": "diode", "LED": "led", "LD": "led",
    "DL": "led",
}
_NETWORK = {"R", "RN", "RP", "RA", "RM", "RR"}


@pytest.mark.parametrize("name,cls", sorted(_LISTED.items()))
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_t1_every_listed_name_with_2_and_8_pins(name, cls, case):
    n = name if case == "upper" else name.lower()
    assert refdes_class(f"{n}1", 2) == cls
    expect8 = "network" if name in _NETWORK else cls
    assert refdes_class(f"{n}1", 8) == expect8


def test_t1_cr_is_a_diode_only_with_exactly_two_pins():
    assert refdes_class("CR1", 2) == "diode"
    for pins in (1, 3, 4, 8, None):
        assert refdes_class("CR1", pins) is None


def test_t1_unannotated_and_underscored_refdes():
    assert refdes_class("R?", 2) == "resistor"
    assert refdes_class("R_1", 2) == "resistor"
    assert refdes_class("C?", 2) == "capacitor"


@pytest.mark.parametrize("ref", ["RF1", "CPU1", "CAN1", "LAN1", "RST1", "CN1", "REL1",
                                 "5.0V/3.3V1", "", "#PWR01", "U1", "TP1", "SW1"])
def test_t1_names_that_are_no_class(ref):
    assert refdes_class(ref, 2) is None
    assert refdes_class(ref, 8) is None
    assert not is_passive_class(refdes_class(ref, 2))


def test_t1_led1_is_an_led_not_a_passive():
    assert refdes_class("LED1", 2) == "led"
    assert not is_passive_class("led") and not is_passive_class("diode")
    assert all(is_passive_class(c) for c in
               ("resistor", "network", "variable", "capacitor", "inductor", "bead"))


# ── fixtures ───────────────────────────────────────────────────────────────────

def _part(refdes, part, value, pins, footprint=""):
    return ComponentIR(refdes=refdes, part_number=part, value=value, footprint=footprint,
                       pins=[PinIR(pin_id=str(pid), pin_name=name, net=net)
                             for pid, name, net in pins])


def _nets(components):
    nets: dict[str, list] = {}
    for c in components:
        for p in c.pins:
            nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return [NetIR(name=n, pins=pins) for n, pins in nets.items()]


def _ir(components, pintypes=None):
    return NetlistIR(source_file="t", components=components, nets=_nets(components),
                     power_nets=[], ground_nets=[], pintypes=pintypes or {})


def _net(ir, name):
    return next(n for n in ir.nets if n.name == name)


def _two_pin(ref, value, net_a, net_b):
    return _part(ref, value, value, [(1, "1", net_a), (2, "2", net_b)])


def _pull(ref, value, net="SIG", rail="+3V3"):
    return _two_pin(ref, value, net, rail)


# ── T2: through the checks ─────────────────────────────────────────────────────

def _group(rail, lo, hi, absmax):
    return {"pin_groups": [{"group_name": f"Supply ({rail})", "pin_type": "power",
                            "supply_rail_name": rail, "supply_min": lo,
                            "supply_max": hi, "supply_abs_max": absmax}]}


LDO_GROUPS = {"MIC5219": _group("VIN", 2.5, 12.0, 20.0)}
RAILS = {"VBUS": 5.0, "+5V": 5.0, "+3V3": 3.3, "/VSYS": None}


def _ldo():
    return _part("U2", "MIC5219", "MIC5219",
                 [(1, "VIN", "/VSYS"), (2, "GND", "GND"), (5, "VOUT", "+3V3")])


def _supply_row(extra, rails=RAILS):
    comps = [_ldo()] + extra
    res = sc.check_component_supplies(comps, LDO_GROUPS, dict(rails), nets=_nets(comps),
                                      pintypes={}, ground_nets=["GND"])
    rows = [r for r in res if r.refdes == "U2"]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize("ref", ["LED1", "LD1", "DL1"])
def test_t2_an_led_part_is_not_a_supply_bridge(ref):
    """+5V through an LED-named part to a net with a VCC pin: not merged, row not PASS."""
    r = _supply_row([_two_pin(ref, "Red", "VBUS", "/VSYS")])
    assert r.status == "UNRESOLVABLE"
    assert r.actual_voltage is None
    assert f"{ref}, a 2-pin part (Red) that is not a ruled bridge" in r.evidence_label


def test_t2_a_d_part_still_crosses_as_a_diode():
    d = _part("D1", "B5819W", "B5819W", [(1, "K", "/VSYS"), (2, "A", "VBUS")])
    r = _supply_row([d])
    assert r.status != "UNRESOLVABLE" and r.actual_voltage is not None


def test_t2_a_two_pin_cr_with_k_and_a_pins_is_crossed_in_the_walker():
    cr = _part("CR1", "B5819W", "B5819W", [(1, "K", "/VSYS"), (2, "A", "VBUS")])
    r = _supply_row([cr])
    assert r.status != "UNRESOLVABLE" and r.actual_voltage is not None


def test_t2_a_four_pin_cr_is_not_a_capacitor_and_not_a_diode():
    assert refdes_class("CR1", 4) is None
    cr = _part("CR1", "X", "X", [(1, "1", "/VSYS"), (2, "2", "/Z1"), (3, "3", "/Z2"),
                                 (4, "4", "/Z3")])
    r = _supply_row([cr, _part("D1", "B5819W", "B5819W", [(1, "A", "VBUS"), (2, "K", "/Z1")])])
    assert "a capacitor" not in r.evidence_label
    assert "CR1" not in r.evidence_label or "a diode" not in r.evidence_label
    assert classify_component(cr) is None


def test_t2_cpu1_is_not_a_capacitor_in_the_walker():
    """CPU1 on the net used to read as a capacitor to a no-voltage net."""
    cpu = _part("CPU1", "X", "X", [(1, "1", "/VSYS"), (2, "2", "/NOVOLT")])
    r = _supply_row([cpu, _part("D1", "B5819W", "B5819W", [(1, "A", "VBUS"), (2, "K", "/VSYS")])])
    assert "a capacitor" not in r.evidence_label


class _Pin:
    def __init__(self, pin_id, net, pin_name=""):
        self.pin_id, self.net, self.pin_name = pin_id, net, pin_name


@dataclass
class _Comp:
    refdes: str
    mpn: str
    pins: list
    value: str = ""

    @property
    def effective_mpn(self):
        return self.mpn


@dataclass
class _Net:
    name: str
    pins: list


@dataclass
class _Netlist:
    components: list
    nets: list


KB = {
    ("SENS", "1"): PinFunctionEntry("SENS", "1", [
        PinRole(Peripheral.I2C, "I2C1", Signal.I2C_SDA, KBSource.VENDOR_HEADER)]),
    ("SENS", "2"): PinFunctionEntry("SENS", "2", [
        PinRole(Peripheral.I2C, "I2C1", Signal.I2C_SCL, KBSource.VENDOR_HEADER)]),
}


def _i2c(sda_parts=(), scl_parts=(), extra=()):
    """A sensor on SDA_A / SCL_A; each part is (refdes, value, pin count, other net)."""
    comps = [_Comp("U1", "SENS", [_Pin("1", "SDA_A", "SDA"), _Pin("2", "SCL_A", "SCL")])]
    nets = {"SDA_A": [("U1", "1")], "SCL_A": [("U1", "2")]}
    for net_name, parts in (("SDA_A", sda_parts), ("SCL_A", scl_parts)):
        for ref, value, npins, other in parts:
            pins = [_Pin("1", net_name), _Pin("2", other)]
            pins += [_Pin(str(i), f"/X{ref}{i}") for i in range(3, npins + 1)]
            comps.append(_Comp(ref, "R", pins, value))
            nets[net_name].append((ref, "1"))
            nets.setdefault(other, []).append((ref, "2"))
    comps += list(extra)
    return _Netlist(comps, [_Net(n, p) for n, p in nets.items()])


def _rows(nl):
    f = check_peripheral_buses(nl, KB)
    return sorted((x.violation.value, x.severity.value, x.net,
                   x.reason.value if x.reason else None) for x in f), f


WARN_SDA = ("NO_PULLUP_DETECTED", "WARN", "SDA_A", None)
WARN_SCL = ("NO_PULLUP_DETECTED", "WARN", "SCL_A", None)
UNR_SDA = ("NO_PULLUP_DETECTED", "UNRESOLVABLE", "SDA_A", "PULL_VALUE_UNREADABLE")
UNR_SCL = ("NO_PULLUP_DETECTED", "UNRESOLVABLE", "SCL_A", "PULL_VALUE_UNREADABLE")


def test_t2_cpu1_on_an_i2c_net_is_examined_by_step_08d():
    cpu = _Comp("CPU1", "NOTINKB", [_Pin("1", "SDA_A", "SDA")])
    nl = _i2c([("R1", "4k7", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")], extra=[cpu])
    nl.nets[0].pins.append(("CPU1", "1"))
    rows, _ = _rows(nl)
    assert any(r[0] == "ROLE_MISMATCH" and r[3] == "KB_MISSING" for r in rows), rows


@pytest.mark.parametrize("ref,npins", [("RF1", 2), ("RV1", 2)])
def test_t2_rf1_and_a_two_pin_rv1_are_not_a_pull_up(ref, npins):
    value = "SAW-433" if ref == "RF1" else "10k"
    ir = _ir([_part("U1", "X", "X", [(1, "S", "SIG")]), _pull(ref, value)])
    assert _has_pullup(_net(ir, "SIG"), ir) is False
    ir2 = _ir([_part("U1", "X", "X", [(1, "O", "SIG")]), _part("U2", "Y", "Y", [(1, "I", "SIG")]),
               _pull(ref, value)], pintypes={("U1", "1"): "open_collector"})
    assert s08g.has_pull_path(_net(ir2, "SIG"), ir2, s08g.Direction.UP) is False


def _rn(ref, npins):
    pins = [(1, "1", "+3V3"), (2, "2", "SIG")] + [(i, str(i), f"/E{i}") for i in range(3, npins + 1)]
    return _part(ref, "4K7", "4K7", pins)


@pytest.mark.parametrize("ref,npins", [("RM1", 8), ("RR1", 10)])
def test_t2_an_eight_or_ten_pin_network_gives_pull_path_indeterminate(ref, npins):
    ir = _ir([_part("U1", "X", "X", [(13, "O4", "SIG")]), _part("U2", "Y", "Y", [(6, "IN", "SIG")]),
              _rn(ref, npins)], pintypes={("U1", "13"): "open_collector"})
    f = s08g.check_pullup_presence(ir, {}, {})
    assert len(f) == 1
    assert f[0].severity == "UNRESOLVABLE" and f[0].reason == "PULL_PATH_INDETERMINATE"
    assert ref in f[0].evidence


# ── T3: D4 on both parsers ─────────────────────────────────────────────────────

_D4_READ = [
    ("4,7K", 4700.0), ("5,1K", 5100.0), ("2,2K", 2200.0), ("0402/10k", 10000.0),
    ("10k/0402", 10000.0), ("0402 10k", 10000.0), ("0402_10k", 10000.0),
    ("1210R", 1210.0), ("R_4,7K_0402", 4700.0), ("2512/4k7", 4700.0),
]
_D4_UNREADABLE = ["10,000", "4,700", "0,005", "1206", "0402", "0603", "0805", "0201",
                  "1210", "1812", "2010", "2512", "0402/DNP", "1206/NA"]


@pytest.mark.parametrize("fn", [resistance_ohms, parse_resistor_value])
@pytest.mark.parametrize("value,ohms", _D4_READ)
def test_t3_d4_values_that_read(fn, value, ohms):
    assert fn(value) == pytest.approx(ohms)


@pytest.mark.parametrize("fn", [resistance_ohms, parse_resistor_value])
@pytest.mark.parametrize("value", _D4_UNREADABLE)
def test_t3_d4_values_that_do_not_read(fn, value):
    assert fn(value) is None


def test_t3_r0402_still_reads_in_resistance_ohms():
    assert resistance_ohms("R0402") == pytest.approx(0.0402)


# ── T4: D5 in step_08d and in two step_08g checks ──────────────────────────────

def test_t4_08d_unreadable_alone_is_unresolvable_naming_the_part_and_value():
    nl = _i2c([("R1", "1206", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")])
    rows, found = _rows(nl)
    assert rows == [UNR_SDA]
    ev = [f for f in found if f.net == "SDA_A"][0].evidence
    assert "R1" in ev and "'1206'" in ev


def test_t4_08d_unreadable_with_a_readable_one_gives_no_row():
    nl = _i2c([("R1", "1206", 2, "+3V3"), ("R3", "4k7", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")])
    assert _rows(nl)[0] == []


def test_t4_08d_no_resistor_at_all_is_still_the_warn():
    nl = _i2c([], [("R2", "4k7", 2, "+3V3")])
    assert _rows(nl)[0] == [WARN_SDA]


def _od(pull_parts):
    comps = [_part("U1", "X", "X", [(13, "O4", "SIG")]), _part("U2", "Y", "Y", [(6, "IN", "SIG")])]
    comps += pull_parts
    return _ir(comps, pintypes={("U1", "13"): "open_collector"})


def _flash(pull_parts):
    comps = [_part("U1", "W25Q128JVS", "W25Q128JVS", [(6, "~{CS}", "/FLASH_CS")]),
             _part("U2", "STM32F405", "STM32F405", [(50, "PA4", "/FLASH_CS")])]
    return _ir(comps + pull_parts)


@pytest.mark.parametrize("build", [_od, _flash])
def test_t4_08g_unreadable_alone_together_and_none(build):
    net = "SIG" if build is _od else "/FLASH_CS"
    alone = s08g.check_pullup_presence(build([_pull("R1", "10,000", net)]), {}, {})
    assert [(f.severity, f.reason) for f in alone] == [("UNRESOLVABLE", "PULL_VALUE_UNREADABLE")]
    assert "R1" in alone[0].evidence and "'10,000'" in alone[0].evidence
    both = s08g.check_pullup_presence(
        build([_pull("R1", "10,000", net), _pull("R2", "4k7", net)]), {}, {})
    assert both == []
    none = s08g.check_pullup_presence(build([]), {}, {})
    assert [(f.severity, f.reason) for f in none] == [("WARN", None)]


def test_t4_08g_sd_site_unreadable_is_unresolvable():
    sd = _part("J1", "SDSOCK", "SDSOCK", [(1, "CMD", "/SD_CMD"), (2, "DAT0", "/SD_D0")])
    ir = _ir([sd, _pull("R1", "0402/DNP", "/SD_CMD"), _pull("R2", "4k7", "/SD_D0")])
    f = s08g.check_pullup_presence(ir, {}, {})
    assert [(x.net, x.severity, x.reason) for x in f] == [
        ("/SD_CMD", "UNRESOLVABLE", "PULL_VALUE_UNREADABLE")]


def test_t4_the_reason_is_in_the_written_report_json(tmp_path):
    f08g = s08g.check_pullup_presence(_od([_pull("R1", "1206")]), {}, {})
    _, f08d = _rows(_i2c([("R1", "1206", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")]))
    out = tmp_path / "report.json"
    build_report(source_netlist="t.net", results=[], confirmed_voltages={},
                 extraction_metadata={}, output_path=str(out), components=[],
                 peripheral_results=f08d, pullup_presence_results=f08g)
    rep = json.loads(out.read_text())
    assert [r["reason"] for r in rep["pullup_presence_results"]] == ["PULL_VALUE_UNREADABLE"]
    assert [r["reason"] for r in rep["peripheral_integrity_results"]] == ["PULL_VALUE_UNREADABLE"]
    assert rep["peripheral_integrity_results"][0]["severity"] == "UNRESOLVABLE"


# ── T7: R1 through the helper, step_08d, one step_08g check and the walker ─────

@pytest.mark.parametrize("ref,value,cls", [
    ("RB1", "4k7", "resistor"), ("RPU1", "10k", "resistor"), ("RS1", "0.1", "resistor"),
    ("RLOAD1", "100", "resistor"),
])
def test_t7_r1_names_with_a_readable_value_are_resistors(ref, value, cls):
    assert refdes_class(ref, 2, value) == cls
    assert is_passive_class(refdes_class(ref, 2, value))
    assert refdes_class(ref, 3, value) is None          # more than two pins: no class
    assert refdes_class(ref, 2, "TS-1187") is None      # not a resistance
    assert refdes_class(ref, 2, "") is None             # blank: never a resistor


@pytest.mark.parametrize("ref,npins,value", [
    ("RST1", 2, "TS-1187"), ("REL1", 8, "4k7"), ("RF1", 2, "SAW-433"),
])
def test_t7_r1_non_resistors(ref, npins, value):
    assert refdes_class(ref, npins, value) is None


def test_t7_rv1_with_a_readable_value_stays_variable_not_a_resistor():
    assert refdes_class("RV1", 2, "10k") == "variable"


@pytest.mark.parametrize("ref,value", [("RB1", "4k7"), ("RPU1", "10k")])
def test_t7_r1_pull_ups_count_in_step_08d_and_step_08g(ref, value):
    ir = _ir([_part("U1", "X", "X", [(1, "S", "SIG")]), _pull(ref, value)])
    assert _has_pullup(_net(ir, "SIG"), ir) is True
    ir2 = _od([_pull(ref, value)])
    assert s08g.check_pullup_presence(ir2, {}, {}) == []


@pytest.mark.parametrize("ref,npins,value", [
    ("RST1", 2, "TS-1187"), ("REL1", 8, "4k7"), ("RV1", 2, "10k")])
def test_t7_non_resistors_are_not_pull_ups(ref, npins, value):
    pins = [(1, "1", "SIG"), (2, "2", "+3V3")] + [(i, str(i), f"/E{i}") for i in range(3, npins + 1)]
    ir = _ir([_part("U1", "X", "X", [(1, "S", "SIG")]), _part(ref, value, value, pins)])
    assert _has_pullup(_net(ir, "SIG"), ir) is False
    f = s08g.check_pullup_presence(
        _ir([_part("U1", "X", "X", [(13, "O4", "SIG")]), _part("U2", "Y", "Y", [(6, "IN", "SIG")]),
             _part(ref, value, value, pins)], pintypes={("U1", "13"): "open_collector"}), {}, {})
    # an 8-pin REL1 is not a network either (R1: no class), so it is the plain WARN
    assert [(x.severity, x.reason) for x in f] == [("WARN", None)]


def _walker(ref, value, mid="/VSYS"):
    r = _supply_row([_two_pin(ref, value, "VBUS", mid)])
    return r.status, r.actual_voltage, r.evidence_label.replace(ref, "REF")


@pytest.mark.parametrize("ref,value", [("RB1", "4k7"), ("RPU1", "10k"), ("RS1", "0.1"),
                                       ("RLOAD1", "47")])
def test_t7_walker_treats_an_r1_part_as_an_r1_of_that_value(ref, value):
    assert _walker(ref, value) == _walker("R1", value)


def test_t7_walker_rst1_with_a_part_number_value_blocks_as_an_unknown_part():
    r = _supply_row([_two_pin("RST1", "TS-1187", "VBUS", "/VSYS")])
    assert r.status == "UNRESOLVABLE"
    assert "RST1, a 2-pin part (TS-1187) that is not a ruled bridge" in r.evidence_label


# ── T8: R2 ─────────────────────────────────────────────────────────────────────

def test_t8_rb1_on_an_i2c_net_gives_no_row_of_its_own():
    with_r1 = _rows(_i2c([("R1", "4k7", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")]))[0]
    with_rb1 = _rows(_i2c([("RB1", "4k7", 2, "+3V3")], [("RB2", "4k7", 2, "+3V3")]))[0]
    assert with_r1 == [] and with_rb1 == []


def test_t8_every_passive_test_agrees_on_an_r1_part():
    comp = _two_pin("RB1", "4k7", "SIG", "+3V3")
    assert _is_passive_refdes("RB1", comp) is True
    assert _is_passive_refdes("RB1") is False       # refdes alone cannot say
    from steps.peripheral_coherence import _is_passive
    assert _is_passive("RB1", comp) is True and _is_passive("RB1") is False
    assert _is_passive_refdes("RST1", _two_pin("RST1", "TS-1187", "A", "B")) is False


# ── T9: R3, a blank value is unreadable ────────────────────────────────────────

@pytest.mark.parametrize("blank", ["", "   ", None])
def test_t9_08d_a_lone_pull_up_with_a_blank_value_is_unresolvable(blank):
    nl = _i2c([("R1", blank, 2, "+3V3")], [("R2", "4k7", 2, "+3V3")])
    assert _rows(nl)[0] == [UNR_SDA]


@pytest.mark.parametrize("blank", ["", "  "])
def test_t9_08g_a_lone_pull_up_with_a_blank_value_is_unresolvable(blank):
    f = s08g.check_pullup_presence(_od([_pull("R1", blank)]), {}, {})
    assert [(x.severity, x.reason) for x in f] == [("UNRESOLVABLE", "PULL_VALUE_UNREADABLE")]


def test_t9_a_component_shape_with_no_value_attribute_counts_as_today():
    class NoValue:
        refdes = "R1"
        pins = [_Pin("1", "SIG"), _Pin("2", "+3V3")]

    nl = _Netlist([NoValue()], [_Net("SIG", [("R1", "1")])])
    assert _has_pullup(nl.nets[0], nl) is True
