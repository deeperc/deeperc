"""TODO-689 (Build E): an open solder jumper passes no voltage on the supply power path.

Ruled (Nelson, 2026-12-06 and 2026-12-13): the Open symbol governs unless assembly
evidence confirms a bridge; a resistor footprint alone is not evidence.
  D1  a 2-pin JP / SJ part is open when the word OPEN or OPENED is in its libsource_part,
      value or footprint (words = pieces after splitting on every non-letter/digit
      character, compared without case), or its libsource_part is JUMPER followed
      directly by NO.
  D2  an open part is still bridged when the word BRIDGED or CLOSED is in one of the
      three fields, or its value reads as exactly 0 ohm.
  D3  an open jumper without bridge evidence is neither a source nor a blocker; it is
      disclosed in its own field of the walk result and named in the evidence label.
"""
import sys
from pathlib import Path

import pytest

POC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(POC))

from steps import step_08b_supply_checker as sc  # noqa: E402
from steps.passive_traversal import parse_resistor_value  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, PinIR  # noqa: E402


def _part(refdes, part, value, pins, footprint="", libsource_part=""):
    return ComponentIR(
        refdes=refdes, part_number=part, value=value, footprint=footprint,
        libsource_part=libsource_part,
        pins=[PinIR(pin_id=str(pid), pin_name=name, net=net) for pid, name, net in pins])


def _nets(components):
    nets: dict[str, list] = {}
    for c in components:
        for p in c.pins:
            nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return [NetIR(name=n, pins=pins) for n, pins in nets.items()]


GROUPS = {"MIC5219": {"pin_groups": [{
    "group_name": "Supply (VIN)", "pin_type": "power", "supply_rail_name": "VIN",
    "supply_min": 2.5, "supply_max": 12.0, "supply_abs_max": 20.0}]}}
RAILS = {"VBUS": 5.0, "+5V": 5.0, "+3V3": 3.3, "+12V": 12.0, "/VSYS": None, "/NOV": None}


def _ldo(vin_net):
    return _part("U2", "MIC5219", "MIC5219",
                 [(1, "VIN", vin_net), (2, "GND", "GND"), (5, "VOUT", "+3V3")])


def _diode(ref, anode_net, cathode_net):
    return _part(ref, "B5819W", "B5819W", [(1, "K", cathode_net), (2, "A", anode_net)])


def _jp(ref, net_a, net_b, libsource="Jumper", value="Jumper", footprint=""):
    return _part(ref, libsource, value, [(1, "A", net_a), (2, "B", net_b)],
                 footprint=footprint, libsource_part=libsource)


def _run(components):
    return sc.check_component_supplies(
        components, GROUPS, dict(RAILS), nets=_nets(components), pintypes={},
        ground_nets=["GND"])


def _row(results):
    rows = [r for r in results if r.refdes == "U2"]
    assert len(rows) == 1, rows
    return rows[0]


def _one_hop(**jp):
    ref = jp.pop("ref", "JP1")
    return _row(_run([_ldo("/SUP"), _jp(ref, "+5V", "/SUP", **jp)]))


def _assert_open(r):
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is sc.SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
    assert r.actual_voltage is None
    assert r.evidence_label.startswith("Net voltage not confirmed")
    assert "JP1, an open jumper to +5V, passes no voltage" in r.evidence_label \
        or "SJ1, an open jumper to +5V, passes no voltage" in r.evidence_label


def _assert_bridged(r):
    assert r.status == "PASS" and r.actual_voltage == 5.0
    assert "through JP1, a jumper" in r.evidence_label
    assert "open jumper" not in r.evidence_label


# ── the Mitayi-Pico r0.2 shape ─────────────────────────────────────────────────

def test_mitayi_shape_open_jumper_blocks_the_diode_path():
    comps = [_ldo("Net-(JP1-B)"), _diode("D1", "VBUS", "/VSYS"),
             _jp("JP1", "/VSYS", "Net-(JP1-B)", libsource="SolderJumper_2_Open",
                 value="VR1_IN", footprint="Resistor_SMD:R_0402_1005Metric")]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is sc.SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
    assert r.actual_voltage is None
    assert r.evidence_label == ("Net voltage not confirmed — not derived: "
                                "JP1, an open jumper to /VSYS, passes no voltage")


# ── open by symbol, value, footprint, normally-open symbol, SJ refdes ──────────

def test_open_by_symbol_only():
    _assert_open(_one_hop(libsource="SolderJumper_2_Open", value="JP"))


def test_open_by_value_only():
    _assert_open(_one_hop(libsource="Jumper", value="Open"))


def test_open_by_footprint_only():
    _assert_open(_one_hop(libsource="Jumper", value="Jumper",
                          footprint="Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm"))


def test_open_by_normally_open_symbol():
    _assert_open(_one_hop(libsource="Jumper_NO_Small", value="Jumper_NO_Small"))


def test_open_with_sj_refdes():
    _assert_open(_one_hop(ref="SJ1", libsource="SolderJumper_2_Open", value="SJ"))


# ── bridge evidence keeps an open symbol bridged ───────────────────────────────

def test_open_symbol_with_bridged_footprint_is_bridged():
    _assert_bridged(_one_hop(libsource="SolderJumper_2_Open", value="JP",
                             footprint="Jumper:SolderJumper-2_P1.3mm_Bridged_Pad1.0x1.5mm"))


def test_open_symbol_with_value_bridged_is_bridged():
    _assert_bridged(_one_hop(libsource="SolderJumper_2_Open", value="Bridged"))


def test_open_symbol_with_value_closed_is_bridged():
    _assert_bridged(_one_hop(libsource="SolderJumper_2_Open", value="Closed"))


def test_open_symbol_with_zero_ohm_value_is_bridged_whatever_the_footprint():
    _assert_bridged(_one_hop(libsource="SolderJumper_2_Open", value="0R",
                             footprint="Resistor_SMD:R_0402_1005Metric"))


# ── a part with no open word is not touched ────────────────────────────────────

def test_bridged_symbol_passes():
    _assert_bridged(_one_hop(libsource="SolderJumper_2_Bridged", value="JP"))


def test_plain_jumper_passes():
    _assert_bridged(_one_hop(libsource="Jumper", value="Jumper"))


def test_value_opensda_is_not_the_word_open():
    _assert_bridged(_one_hop(libsource="Jumper", value="OpenSDA"))


# ── an open jumper beside another path ─────────────────────────────────────────

def test_open_jumper_beside_a_ferrite_is_named_and_the_ferrite_path_stands():
    comps = [_ldo("/SUP"),
             _part("FB1", "BLM18", "BLM18", [(1, "1", "+3V3"), (2, "2", "/SUP")]),
             _jp("JP1", "/SUP", "/NOV", libsource="SolderJumper_2_Open", value="JP")]
    r = _row(_run(comps))
    assert r.status == "PASS" and r.actual_voltage == 3.3
    assert "+3V3 through FB1, an inductor / ferrite" in r.evidence_label
    assert "JP1, an open jumper to /NOV, passes no voltage" in r.evidence_label


def test_open_jumper_to_a_confirmed_12v_rail_does_not_widen_the_interval():
    comps = [_ldo("/SUP"),
             _part("FB1", "BLM18", "BLM18", [(1, "1", "+3V3"), (2, "2", "/SUP")]),
             _jp("JP1", "/SUP", "+12V", libsource="SolderJumper_2_Open", value="JP")]
    r = _row(_run(comps))
    assert r.status == "PASS" and r.actual_voltage == 3.3
    assert "12" not in r.evidence_label.split("derived from")[1].split(";")[0]
    assert "JP1, an open jumper to +12V, passes no voltage" in r.evidence_label


# ── values that must not read as 0 ohm ─────────────────────────────────────────

@pytest.mark.parametrize("value", ["SolderJumper_2_Open", "VR1_IN", "VR2_OUT", "JUMPER",
                                   "DBG", "AREF_SEL", "DEB_EN"])
def test_jumper_values_do_not_read_as_zero_ohm(value):
    assert parse_resistor_value(value) != 0


# ── Codex review gaps (TODO-689 review F2, F3): tests only ─────────────────────

def test_open_jumper_two_hops_away_is_named():
    comps = [_ldo("/SUP"),
             _part("FB1", "BLM18", "BLM18", [(1, "1", "/MID"), (2, "2", "/SUP")]),
             _jp("JP1", "/MID", "+5V", libsource="SolderJumper_2_Open", value="JP")]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is sc.SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED
    assert r.actual_voltage is None
    assert "JP1, an open jumper to +5V, passes no voltage" in r.evidence_label


def test_open_jumper_label_does_not_leak_into_the_next_supply_part():
    u3 = _part("U3", "MIC5219", "MIC5219",
               [(1, "VIN", "/ISO"), (2, "GND", "GND"), (5, "VOUT", "+3V3")])
    comps = [_ldo("/SUP"), u3,
             _jp("JP1", "/SUP", "+5V", libsource="SolderJumper_2_Open", value="JP")]
    results = _run(comps)
    first = _row(results)
    assert "JP1" in first.evidence_label
    second = [r for r in results if r.refdes == "U3"]
    assert len(second) == 1
    assert second[0].status == "UNRESOLVABLE"
    assert "JP1" not in second[0].evidence_label
    assert "jumper" not in second[0].evidence_label


def test_blocker_and_open_jumper_are_both_named():
    q = _part("Q1", "BSS138", "BSS138", [(1, "G", "/CTL"), (2, "S", "/SUP"), (3, "D", "/OTHER")])
    comps = [_ldo("/SUP"), q,
             _jp("JP1", "/SUP", "+5V", libsource="SolderJumper_2_Open", value="JP")]
    r = _row(_run(comps))
    assert r.status == "UNRESOLVABLE"
    assert r.actual_voltage is None
    assert "JP1, an open jumper to +5V, passes no voltage" in r.evidence_label
    assert "Q1" in r.evidence_label


def test_jumper_symbol_with_normally_open_value_and_no_footprint_passes():
    r = _one_hop(libsource="Jumper", value="Jumper_NO_Small", footprint="")
    assert r.status == "PASS" and r.actual_voltage == 5.0
    assert "open jumper" not in r.evidence_label


def test_jumper_symbol_with_value_opened_is_open():
    _assert_open(_one_hop(libsource="Jumper", value="opened"))
