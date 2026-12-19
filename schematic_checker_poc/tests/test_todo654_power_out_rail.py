"""TODO-654: step_08c counts a net driven by a power_out pin (or one fuse / ferrite /
0-ohm part away from one) as a rail for the branch-6 power-pin WARN. Synthetic data only.
"""
import pytest

from steps.step_02_parser import ComponentIR, NetIR, PinIR
from steps.step_08c_structural_checker import check_structural_integrity

LOAD_NET = "Spare1"       # not a rail name; "Net-X" style names are equally unrecognised
SRC_NET = "Spare0"


def _comp(ref, pins, value="", lib="", part="", fp=""):
    return ComponentIR(refdes=ref, part_number=part or ref, value=value, pins=pins,
                       libsource_lib=lib, libsource_part=part, footprint=fp)


def _run(source_pin="VOUT", source_type="power_out", load_pin="VDD", extra=None,
         extra_nets=None, source_on_load_net=True):
    """U1.<load_pin> on LOAD_NET; U2.<source_pin> (type source_type) on LOAD_NET."""
    comps = [_comp("U1", [PinIR("1", load_pin, LOAD_NET)])]
    nets = {LOAD_NET: [("U1", "1")]}
    pintypes = {}
    if source_on_load_net:
        comps.append(_comp("U2", [PinIR("1", source_pin, LOAD_NET)]))
        nets[LOAD_NET].append(("U2", "1"))
        pintypes[("U2", "1")] = source_type
    for c in extra or []:
        comps.append(c)
    for n, pins in (extra_nets or {}).items():
        nets.setdefault(n, []).extend(pins)
    ir_nets = [NetIR(name=n, pins=p) for n, p in nets.items()]
    res = check_structural_integrity(comps, {}, ["GND"], ir_nets, pintypes=pintypes)
    return {(r.refdes, r.pin_name): r for r in res}


def _u1(res, pin="VDD"):
    return res[("U1", pin)]


def test_power_out_pin_on_net_clears_power_pin_warn():
    r = _u1(_run())
    assert r.status == "PASS"
    assert "recognized rail name" in r.evidence_label


def test_same_net_without_power_out_still_warns():
    assert _u1(_run(source_type="passive")).status == "WARN"
    assert _u1(_run(source_type="power_in")).status == "WARN"
    assert _u1(_run(source_type="output")).status == "WARN"


def test_power_out_with_no_connect_token_does_not_rail():
    assert _u1(_run(source_type="power_out+no_connect")).status == "WARN"


def _bridge_case(bridge, kind_pins=("1", "2")):
    """source U2.VOUT(power_out) on SRC_NET; bridge between SRC_NET and LOAD_NET."""
    comps = [
        _comp("U1", [PinIR("1", "VDD", LOAD_NET)]),
        _comp("U2", [PinIR("1", "VOUT", SRC_NET)]),
        bridge,
    ]
    nets = [NetIR(LOAD_NET, [("U1", "1"), (bridge.refdes, "2")]),
            NetIR(SRC_NET, [("U2", "1"), (bridge.refdes, "1")])]
    res = check_structural_integrity(comps, {}, ["GND"], nets,
                                     pintypes={("U2", "1"): "power_out"})
    return {(r.refdes, r.pin_name): r for r in res}[("U1", "VDD")]


def _two_pin(ref, value="", lib="", part="", fp=""):
    return _comp(ref, [PinIR("1", "~", SRC_NET), PinIR("2", "~", LOAD_NET)],
                 value=value, lib=lib, part=part, fp=fp)


@pytest.mark.parametrize("bridge", [
    _two_pin("F1", "1A", lib="Device", part="Fuse"),
    _two_pin("F401", "500mA"),
    _two_pin("FB1", "600R@100MHz", lib="Device", part="FerriteBead"),
    _two_pin("L9", "BLM18", lib="Device", part="Ferrite_Bead"),
    _two_pin("R9", "0"),
    _two_pin("R10", "0R"),
    _two_pin("R11", "0R0"),
], ids=lambda b: b.refdes)
def test_one_fuse_ferrite_zero_ohm_away_clears(bridge):
    assert _bridge_case(bridge).status == "PASS"


@pytest.mark.parametrize("bridge", [
    _two_pin("R1", "10k"),
    _two_pin("R2", "100"),
    _two_pin("L1", "10uH", lib="Device", part="L"),
    _two_pin("D1", "1N4148", lib="Device", part="D"),
    _two_pin("C1", "0", lib="Device", part="C"),
], ids=lambda b: b.refdes)
def test_one_other_part_away_warns(bridge):
    assert _bridge_case(bridge).status == "WARN"


def test_two_parts_away_warns():
    f1 = _comp("F1", [PinIR("1", "~", SRC_NET), PinIR("2", "~", "Mid")], value="1A")
    r1 = _comp("R1", [PinIR("1", "~", "Mid"), PinIR("2", "~", LOAD_NET)], value="0")
    comps = [_comp("U1", [PinIR("1", "VDD", LOAD_NET)]),
             _comp("U2", [PinIR("1", "VOUT", SRC_NET)]), f1, r1]
    nets = [NetIR(LOAD_NET, [("U1", "1"), ("R1", "2")]),
            NetIR(SRC_NET, [("U2", "1"), ("F1", "1")]),
            NetIR("Mid", [("F1", "2"), ("R1", "1")])]
    res = check_structural_integrity(comps, {}, ["GND"], nets,
                                     pintypes={("U2", "1"): "power_out"})
    assert {(r.refdes, r.pin_name): r for r in res}[("U1", "VDD")].status == "WARN"


@pytest.mark.parametrize("name", ["SW", "LX", "LX2", "VCAP1", "VCAP_1", "VCAP_2", "FB",
                                  "COMP", "BST", "BOOT", "CAP", "sw", "PW-", "V-", "GND",
                                  "AGND", "VSS"])
def test_excluded_power_out_pin_names_do_not_rail(name):
    assert _u1(_run(source_pin=name)).status == "WARN"


@pytest.mark.parametrize("name", ["VOUT", "OUT", "PW+", "VO", "V3", "V+"])
def test_other_power_out_pin_names_rail(name):
    assert _u1(_run(source_pin=name)).status == "PASS"


def test_ground_pin_on_power_out_net_is_unchanged():
    # a ground pin on a power_out-driven, non-ground net stays a WARN exactly as before
    r = _run(load_pin="GND")
    assert _u1(r, "GND").status == "WARN"
    assert _u1(r, "GND").pin_kind == "ground"


def test_prefix_only_power_pin_still_emits_nothing():
    # decorated power pin (prefix tier) on a multi-pin unrecognised net emits no row, unchanged
    assert ("U1", "VDD2A") not in _run(load_pin="VDD2A")


def test_single_pin_net_with_power_out_still_fails():
    # a power_out pin cannot rescue a single-pin floating net: the single-pin FAIL branch is first
    comps = [_comp("U1", [PinIR("1", "VDD", "Lonely")])]
    res = check_structural_integrity(comps, {}, ["GND"], [NetIR("Lonely", [("U1", "1")])],
                                     pintypes={("U1", "1"): "power_out"})
    assert res[0].status == "FAIL"
