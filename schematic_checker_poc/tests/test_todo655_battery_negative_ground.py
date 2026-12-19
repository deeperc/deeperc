"""TODO-655: step_08c does not warn on a ground pin sitting on a battery-negative net
(ruled name list, TODO-651 batch 2 decision 4). Synthetic data only.
"""
import pytest

from steps.step_02_parser import ComponentIR, NetIR, PinIR
from steps.step_08c_structural_checker import check_structural_integrity

MATCHED = ["B-", "/B-", "BAT-", "BATT1-", "/Power/PACK-", "CELL2-", "Main BAT-",
           "bat-", "VBAT-", "BATTERY-", "BAT_N", "BATT_NEG", "CELL1_MINUS",
           "B_NEG", "B_MINUS", "/b_minus"]
NOT_MATCHED = ["P-", "p-", "PW-", "V-", "BAT+", "NB-", "B-X"]


def _comp(ref, pins):
    return ComponentIR(refdes=ref, part_number=ref, value="", pins=pins,
                       libsource_lib="", libsource_part="", footprint="")


def _run(net, pin_name="GND"):
    comps = [_comp("U1", [PinIR("1", pin_name, net)]),
             _comp("R1", [PinIR("1", "~", net)])]
    nets = [NetIR(name=net, pins=[("U1", "1"), ("R1", "1")])]
    res = check_structural_integrity(comps, {}, ["GND"], nets)
    return {(r.refdes, r.pin_name): r for r in res}[("U1", pin_name)]


@pytest.mark.parametrize("net", MATCHED)
def test_ground_pin_on_battery_negative_net_not_warned(net):
    r = _run(net)
    assert r.status == "PASS"
    assert r.evidence_label == f"Ground pin GND on U1 connected to ground net {net}"


@pytest.mark.parametrize("net", NOT_MATCHED)
def test_ground_pin_on_other_net_still_warns(net):
    r = _run(net)
    assert r.status == "WARN"
    assert "not classified as a ground net" in r.evidence_label


def test_ground_pin_on_gnd_unchanged():
    r = _run("GND")
    assert r.status == "PASS"
    assert r.evidence_label == "Ground pin GND on U1 connected to ground net GND"


def test_power_pin_on_battery_negative_net_unchanged():
    r = _run("B-", pin_name="VDD")
    assert r.status == "WARN"
    assert "not classified as a power rail" in r.evidence_label


def test_single_pin_battery_negative_net_still_fails():
    comps = [_comp("U1", [PinIR("1", "GND", "B-")])]
    res = check_structural_integrity(comps, {}, ["GND"], [NetIR("B-", [("U1", "1")])])
    assert res[0].status == "FAIL"


def test_todo654_power_out_rail_unchanged():
    comps = [_comp("U1", [PinIR("1", "VDD", "Spare1")]),
             _comp("U2", [PinIR("1", "VOUT", "Spare1")])]
    nets = [NetIR("Spare1", [("U1", "1"), ("U2", "1")])]
    res = check_structural_integrity(comps, {}, ["GND"], nets,
                                     pintypes={("U2", "1"): "power_out"})
    r = {(x.refdes, x.pin_name): x for x in res}[("U1", "VDD")]
    assert r.status == "PASS"
