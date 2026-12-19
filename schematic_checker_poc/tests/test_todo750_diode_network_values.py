"""TODO-750 + 752 (build c) with the TODO-749 value tails.

D1  the supply-path walker crosses, skips or blocks a 2-pin diode (D, or CR with two
    pins) by the NAMES of its pins (A/ANODE, K/C/CATHODE).
D2  step_08d: no pull-up counts and a resistor network on an I2C net: UNRESOLVABLE,
    PULL_PATH_INDETERMINATE, not the "No pull-up resistor found" WARN.
D4  ordinary value texts (unit, tolerance, power, package tails) read the same in
    resistance_ohms and parse_resistor_value.
"""
import json
import sys
from pathlib import Path

import pytest

POC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(POC))
sys.path.insert(0, str(POC / "tests"))

from tests.test_todo748_refdes_values import (  # noqa: E402
    KB, _Comp, _Pin, _i2c, _ir, _od, _part, _pull, _rows, _supply_row, _two_pin,
)
from steps import step_08g_pullup_presence as s08g  # noqa: E402
from steps.component_values import resistance_ohms  # noqa: E402
from steps.passive_traversal import parse_resistor_value  # noqa: E402
from steps.step_10_report import build_report  # noqa: E402


# ── T1: D1 in the walker ───────────────────────────────────────────────────────
# The rail VBUS (5 V) feeds /VSYS (the LDO input) through the diode when the diode
# is crossed from the /VSYS side; pins are (name on VBUS, name on /VSYS).

def _diode(ref, on_vbus, on_vsys, value="B5819W"):
    return _part(ref, value, value, [(1, on_vbus, "VBUS"), (2, on_vsys, "/VSYS")])


def _crossed(r):
    return r.status != "UNRESOLVABLE" and r.actual_voltage is not None


@pytest.mark.parametrize("ref", ["D1", "CR1"])
@pytest.mark.parametrize("on_vbus,on_vsys", [("A", "K"), ("A", "C"), ("ANODE", "CATHODE"),
                                              ("a", "k"),
                                              ("A", "1"), ("1", "K"), ("1", "C")])
def test_t1_a_diode_from_the_rail_to_the_input_is_crossed(ref, on_vbus, on_vsys):
    assert _crossed(_supply_row([_diode(ref, on_vbus, on_vsys)]))


@pytest.mark.parametrize("ref", ["D1", "CR1"])
@pytest.mark.parametrize("on_vbus,on_vsys", [("K", "A"), ("C", "A"), ("CATHODE", "ANODE"),
                                              ("K", "2"), ("2", "A")])
def test_t1_a_backwards_diode_is_a_clamp_and_gives_no_source(ref, on_vbus, on_vsys):
    r = _supply_row([_diode(ref, on_vbus, on_vsys)])
    assert r.actual_voltage is None


@pytest.mark.parametrize("ref", ["D1", "CR1"])
def test_t1_pins_named_1_and_2_block_and_name_the_diode(ref):
    r = _supply_row([_diode(ref, "1", "2")])
    assert r.status == "UNRESOLVABLE" and r.actual_voltage is None
    ev = r.evidence_label
    assert ref in ev and "VBUS" in ev and "direction is unknown" in ev
    assert "'1'" in ev and "'2'" in ev


@pytest.mark.parametrize("on_vbus,on_vsys", [("K", "K"), ("A", "A"), ("C", "K")])
def test_t1_contradicting_names_block(on_vbus, on_vsys):
    r = _supply_row([_diode("D1", on_vbus, on_vsys)])
    assert r.status == "UNRESOLVABLE" and "direction is unknown" in r.evidence_label


def test_t1_a_clamp_to_the_input_net_still_gives_nothing():
    # anode on the net under test (the /VSYS side): a clamp, today's rule
    r = _supply_row([_diode("D1", "K", "A")])
    assert r.actual_voltage is None and "direction is unknown" not in r.evidence_label


def test_t1_an_led_is_still_not_a_bridge():
    r = _supply_row([_two_pin("LED1", "Red", "VBUS", "/VSYS")])
    assert r.status == "UNRESOLVABLE"
    assert "LED1, a 2-pin part (Red) that is not a ruled bridge" in r.evidence_label
    d = _diode("D2", "A", "K", value="LED red")
    r2 = _supply_row([d])
    assert "not a ruled bridge" in r2.evidence_label


# ── T2: D2 in step_08d ─────────────────────────────────────────────────────────

NET_SDA = ("NO_PULLUP_DETECTED", "UNRESOLVABLE", "SDA_A", "PULL_PATH_INDETERMINATE")
WARN_SDA = ("NO_PULLUP_DETECTED", "WARN", "SDA_A", None)
UNR_VAL = ("NO_PULLUP_DETECTED", "UNRESOLVABLE", "SDA_A", "PULL_VALUE_UNREADABLE")


def _rn_row(ref="RN1", npins=8):
    return (ref, "4k7", npins, "+3V3")


def test_t2_an_eight_pin_network_alone_is_pull_path_indeterminate():
    nl = _i2c([_rn_row()], [("R2", "4k7", 2, "+3V3")])
    rows, found = _rows(nl)
    assert rows == [NET_SDA]
    ev = [f for f in found if f.net == "SDA_A"][0].evidence
    assert ev == ("pull path indeterminate: resistor network RN1 on net; "
                  "element pairing not in netlist")


def test_t2_a_network_with_a_readable_discrete_pull_up_gives_no_row():
    nl = _i2c([_rn_row(), ("R1", "4k7", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")])
    assert _rows(nl)[0] == []


def test_t2_a_network_wins_over_an_unreadable_value():
    nl = _i2c([_rn_row(), ("R1", "1206", 2, "+3V3")], [("R2", "4k7", 2, "+3V3")])
    assert _rows(nl)[0] == [NET_SDA]


def test_t2_no_resistor_at_all_is_still_the_warn():
    assert _rows(_i2c([], [("R2", "4k7", 2, "+3V3")]))[0] == [WARN_SDA]


def test_t2_the_reason_is_in_the_written_report_json(tmp_path):
    _, f08d = _rows(_i2c([_rn_row()], [("R2", "4k7", 2, "+3V3")]))
    out = tmp_path / "report.json"
    build_report(source_netlist="t.net", results=[], confirmed_voltages={},
                 extraction_metadata={}, output_path=str(out), components=[],
                 peripheral_results=f08d, pullup_presence_results=[])
    rep = json.loads(out.read_text())
    row = rep["peripheral_integrity_results"][0]
    assert row["severity"] == "UNRESOLVABLE" and row["reason"] == "PULL_PATH_INDETERMINATE"


def test_t2_step_9_treats_the_network_net_as_the_warn_net_did():
    """An SDA net with no counterpart: MISSING_PERIPHERAL rows are the same whether the
    SDA net has no resistor (the WARN) or only a network (the UNRESOLVABLE)."""
    from tests.test_todo748_refdes_values import _Net, _Netlist

    def build(parts):
        comps = [_Comp("U1", "SENS", [_Pin("1", "SDA_A", "SDA")])]
        nets = {"SDA_A": [("U1", "1")]}
        for ref, value, npins, other in parts:
            pins = [_Pin("1", "SDA_A"), _Pin("2", other)]
            pins += [_Pin(str(i), f"/X{ref}{i}") for i in range(3, npins + 1)]
            comps.append(_Comp(ref, "R", pins, value))
            nets["SDA_A"].append((ref, "1"))
            nets.setdefault(other, []).append((ref, "2"))
        return _Netlist(comps, [_Net(n, p) for n, p in nets.items()])

    with_network, _ = _rows(build([_rn_row()]))
    without, _ = _rows(build([]))
    miss = lambda rows: [r for r in rows if r[0] == "MISSING_PERIPHERAL"]   # noqa: E731
    assert miss(with_network) == miss(without) and miss(without)
    # the orphan fires the same FAIL and removes the pull-up row on the net in both
    assert with_network == without


# ── T3: D4 ─────────────────────────────────────────────────────────────────────

OMEGA, OHM_SIGN = "Ω", "Ω"
_READ = [
    ("10k 1%", 10000.0), ("4k7 1%", 4700.0), ("5K1 1%", 5100.0), ("10k ohm", 10000.0),
    ("10kohm", 10000.0), ("10 kOhm", 10000.0), ("10K 0402 1%", 10000.0),
    ("10k 1% 0402", 10000.0), ("10k 0.1W", 10000.0), ("10k 1/16W", 10000.0),
    ("10 k 1%", 10000.0), ("5.1k" + OMEGA, 5100.0), ("5.1k" + OHM_SIGN, 5100.0),
    ("5.1k " + OMEGA, 5100.0), ("100" + OMEGA, 100.0), ("100 " + OHM_SIGN, 100.0),
    ("0E", 0.0), ("10k ±1%", 10000.0), ("10k +/-1%", 10000.0),
    ("10k 0.5%", 10000.0), ("10k 1/4 W", 10000.0), ("10k 100mW", 10000.0),
    ("10k 1%_R0402", 10000.0), ("10KOHMS", 10000.0), ("2R2 5%", 2.2), ("0R 1%", 0.0),
]


@pytest.mark.parametrize("fn", [resistance_ohms, parse_resistor_value])
@pytest.mark.parametrize("text,ohms", _READ)
def test_t3_ordinary_texts_read_in_both_parsers(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms)


# The texts with any other word read, or do not, as they did at BASE (measured per parser
# before the change: resistance_ohms, parse_resistor_value).
_AT_BASE = [
    ("10k NTC", None, 10000.0), ("10k DNP", None, 10000.0), ("10k*", None, None),
    ("DNP", None, None), ("R", None, None), ("~", None, None), ("10k,1%", None, None),
    ("10,000 1%", None, None), ("1206", None, None), ("0402/DNP", None, None),
]


@pytest.mark.parametrize("text,old_res,old_rv", _AT_BASE)
def test_t3_other_words_read_as_at_base(text, old_res, old_rv):
    assert resistance_ohms(text) == old_res
    assert parse_resistor_value(text) == old_rv


@pytest.mark.parametrize("text,ohms", [("10k", 10000.0), ("4k7", 4700.0), ("4,7K", 4700.0),
                                       ("0R", 0.0), ("2R2", 2.2), ("10 k", 10000.0),
                                       ("R_2k2_0402", 2200.0), ("2.2k/R0402", 2200.0)])
def test_t3_plain_texts_keep_their_numbers(text, ohms):
    assert resistance_ohms(text) == pytest.approx(ohms)
    assert parse_resistor_value(text) == pytest.approx(ohms)


def test_t3_a_5k1_omega_pull_up_gives_no_step_08g_row():
    ir = _od([_pull("R1", "5.1k" + OMEGA)])
    assert s08g.check_pullup_presence(ir, {}, {}) == []


@pytest.mark.parametrize("fn", [resistance_ohms, parse_resistor_value])
@pytest.mark.parametrize("text", ["1%/10k", "+/-1% 10k"])
def test_t3_a_tail_before_the_value_is_not_read(fn, text):
    assert fn(text) is None
