"""TODO-613 — supply-map rules for the push-pull logic outputs of TPS65988 (GPIO and SPI
outputs -> LDO_3V3) and USB7252 (PF2-PF31 -> VDD33), Rulings 2026-11-28 (after recon r1)
decisions 1-5. Pin names are the jetson-agx-thor-baseboard symbols'. Synthetic components
only; no corpus, no caches."""
import os
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from steps import pin_supply_map as psm  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR  # noqa: E402
from steps.step_05_validator import ValidatedPinSpec  # noqa: E402
from steps.step_08_checker import (  # noqa: E402
    RailProvenance,
    SignalUnresolvableReason as R,
    _rank_voltage,
    _resolve_power_domain,
    _unresolved_driver_voltage_reason,
    run,
)

CV = {"P3V3": 3.3, "P5V": 5.0, "P1V8": 1.8, "P1V15": 1.15, "LDO33": 3.3, "LDO18": 1.8}
TPS_GPIO = "TI TPS65988 datasheet SLVSDB5B p. 35"
TPS_SPI = "TI TPS65988 datasheet SLVSDB5B p. 14"
USB_PF = "Microchip USB7252C data sheet DS00003852A p. 48, Table 9-3"

TPS_MAPPED = ("GPIO0", "GPIO1", "GPIO2", "GPIO12", "GPIO13", "GPIO17", "HPD1", "HPD2", "PWM1",
              "PWM2", "PP_EXT1", "PP_EXT2", "SPI_CLK", "SPI_PICO", "~{SPI_CS}")
TPS_SILENT = ("I2C1_SCL", "I2C1_SDA", "~{I2C1_IRQ}", "I2C2_SCL", "~{I2C2_IRQ}", "I2C3_SCL",
              "I2C3_SDA", "~{I2C3_IRQ}", "SPI_POCI", "HRESET", "ADCIN1", "ADCIN2", "GPIO18",
              "C1_CC1", "C2_CC2", "C1_USB_P", "PP_HV1", "PP_HV2", "VBUS1", "LDO_3V3",
              "LDO_1V8", "VIN_3V3", "PP1_CABLE", "DRAIN1", "GND")


def comp(pn, pins):
    """pins: (pin_id, pin_name, net)."""
    return NS(part_number=pn, refdes="U30",
              pins=[NS(pin_id=i, pin_name=n, net=net) for i, n, net in pins])


def tps(ldo33="LDO33", pn="TPS65988DHRSHR "):
    supplies = [("5", "VIN_3V3", "P3V3"), ("25", "PP1_CABLE", "P5V"), ("46", "PP2_CABLE", "P5V"),
                ("9", "LDO_3V3", ldo33), ("35", "LDO_1V8", "LDO18")]
    sig = [(str(100 + i), n, "SIG_%d" % i) for i, n in enumerate(TPS_MAPPED + TPS_SILENT)
           if n not in {"LDO_3V3", "LDO_1V8", "VIN_3V3", "PP1_CABLE"}]
    return comp(pn, supplies + sig)


def usb(vdd33=("P3V3",) * 8, pn="USB7252CT-I/KDX "):
    pins = [(str(200 + i), "VDD33", net) for i, net in enumerate(vdd33)]
    pins += [(str(300 + i), "VCORE", "P1V15") for i in range(9)]
    pins += [(str(400 + n), "PF%d" % n, "PF_%d" % n) for n in range(0, 34)]
    pins += [("68", "SPI_CLK", "S1"), ("69", "SPI_CE_N", "S2"), ("70", "SPI_D0", "S3"),
             ("1", "RESET_N", "S4"), ("21", "CFG_STRAP1", "S5"), ("63", "TEST1", "S6"),
             ("12", "DP1_CC1", "S7"), ("89", "USB2UP_DP", "S8"), ("4", "DP1_VBUS_MON", "S9")]
    return comp(pn, pins)


def volt(c, name, cv=CV):
    m = psm.pin_supply(c, name, cv)
    return m.voltage if m else "SILENT"


# ── the table ─────────────────────────────────────────────────────────────────

def test_families_are_found_whatever_the_spacing():
    for pn in ("TPS65988DHRSHR", "TPS65988DHRSHR ", " tps65988dhrr"):
        assert psm.family_for(pn).prefix == "tps65988"
    for pn in ("USB7252CT-I/KDX", "USB7252CT-I/KDX ", " USB7252CT-I/KDX ", "USB7252C"):
        assert psm.family_for(pn).prefix == "usb7252"
    for pn in ("TPS65987DDH", "TPS6598", "USB7206C", "USB725"):
        assert psm.family_for(pn) is None


def test_rules_cite_the_ruled_pages():
    fams = {f.prefix: f for f in psm.FAMILIES}
    t, u = fams["tps65988"], fams["usb7252"]
    assert [(r.rule_id, r.supply) for r in t.rules] == [("GPIO", "LDO_3V3"), ("SPI", "LDO_3V3")]
    assert [(r.rule_id, r.supply) for r in u.rules] == [("PF", "VDD33")]
    assert t.rules[0].quote == ("The supply voltage to the output buffer is LDO_3V3 and LDO_1V8 "
                                "to the input buffer")
    assert t.rules[1].quote == "SPI_VOH SPI output high voltage IO = –2 mA, LDO_3V3 = 3.3 V"
    assert u.rules[0].quote == "High Output Level VOH VDD33-0.4 V (row O12 Type Output Buffer)"


# ── TPS65988 ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", TPS_MAPPED)
def test_tps65988_logic_outputs_run_from_ldo_3v3(name):
    m = psm.pin_supply(tps(), name, CV)
    assert (m.state, m.supply, m.voltage, m.net, m.n_supply_pins, m.n_confirmed) == (
        "MAPPED", "LDO_3V3", 3.3, "LDO33", 1, 1)
    assert m.citation == (TPS_SPI if "SPI" in name else TPS_GPIO)
    assert m.rule == ("tps65988.SPI" if "SPI" in name else "tps65988.GPIO")


@pytest.mark.parametrize("name", TPS_SILENT)
def test_tps65988_open_drain_input_and_power_pins_have_no_rule(name):
    assert psm.pin_supply(tps(), name, CV) is None


def test_tps65988_gpio_never_takes_another_supplys_voltage():
    # LDO_3V3 on no confirmed rail: no voltage, though VIN_3V3 (3.3) and PP_CABLE (5.0)
    # are confirmed.
    m = psm.pin_supply(tps(ldo33="NOT_A_RAIL"), "GPIO1", CV)
    assert (m.state, m.voltage, m.voltages) == ("SUPPLY_UNCONFIRMED", None, ())
    # LDO_3V3 on a 1.8 V rail (a wrong board): the pin follows its own supply.
    assert volt(tps(ldo33="P1V8"), "GPIO1") == 1.8


def test_tps65988_module_without_ldo_pin_is_silent():
    c = comp("TPS65988DHRSHR", [("16", "GPIO0", "S"), ("5", "VIN_3V3", "P3V3")])
    assert psm.rule_for(c, "GPIO0") is not None
    assert psm.pin_supply(c, "GPIO0", CV) is None


# ── USB7252 ──────────────────────────────────────────────────────────────────

def test_usb7252_pf_pins_run_from_vdd33():
    u = usb()
    got = {n: volt(u, "PF%d" % n) for n in range(0, 34)}
    assert got == {n: (3.3 if 2 <= n <= 31 else "SILENT") for n in range(0, 34)}
    m = psm.pin_supply(u, "PF17", CV)
    assert (m.rule, m.supply, m.n_supply_pins, m.n_confirmed, m.citation) == (
        "usb7252.PF", "VDD33", 8, 8, USB_PF)


@pytest.mark.parametrize("name", ["SPI_CLK", "SPI_CE_N", "SPI_D0", "RESET_N", "CFG_STRAP1",
                                  "TEST1", "DP1_CC1", "USB2UP_DP", "DP1_VBUS_MON", "VCORE",
                                  "VDD33"])
def test_usb7252_other_pins_have_no_rule(name):
    assert psm.pin_supply(usb(), name, CV) is None


def test_usb7252_vdd33_on_two_voltages_is_mixed():
    m = psm.pin_supply(usb(vdd33=("P3V3",) * 7 + ("P5V",)), "PF15", CV)
    assert (m.state, m.voltage, m.voltages) == ("SUPPLY_MIXED", None, (3.3, 5.0))
    m = psm.pin_supply(usb(vdd33=("P3V3",) * 7 + ("NOT_A_RAIL",)), "PF15", CV)
    assert (m.state, m.voltage, m.n_supply_pins, m.n_confirmed) == ("MAPPED", 3.3, 8, 7)


# ── step_08_checker ──────────────────────────────────────────────────────────

def _ir(*comps):
    components, by_net = [], {}
    for refdes, pn, pins in comps:
        components.append(ComponentIR(
            refdes=refdes, part_number=pn, value=pn,
            pins=[PinIR(pin_id=i, pin_name=n, net=net) for i, n, net in pins]))
        for i, _n, net in pins:
            by_net.setdefault(net, []).append((refdes, i))
    nets = [NetIR(name=n, pins=p) for n, p in by_net.items()]
    return NetlistIR(source_file="test", components=components, nets=nets,
                     power_nets=[n for n in by_net if n in CV], ground_nets=[])


def _spec(pin_name, pin_type="bidirectional", abs_max=None, VIH_min=None):
    return ValidatedPinSpec(
        part_number="X", pin_name=pin_name, pin_id="1", VIH_max=None, VIH_min=VIH_min,
        absolute_max_voltage=abs_max, pin_type=pin_type, source_snippet="snippet",
        signal_score=75, confidence="high", is_verified=True, pin_type_exact=True,
        open_drain=False, expr_notes=[])


PROV = {n: RailProvenance("deterministic", "high") for n in CV}
U30 = ("U30", "TPS65988DHRSHR ", [("5", "VIN_3V3", "P3V3"), ("25", "PP1_CABLE", "P5V"),
                                  ("9", "LDO_3V3", "LDO33"), ("35", "LDO_1V8", "LDO18"),
                                  ("17", "GPIO1", "CTL0"), ("27", "I2C1_SCL", "SCL")])
U33 = ("U33", "TUSB1046-DCIRNQT", [("22", "CTL0/SDA", "CTL0"), ("9", "VCC", "P3V3")])
U31 = ("U31", "NTS0102GT", [("1", "B_{2}", "SCL"), ("6", "VCCB", "P3V3")])


def test_resolve_and_rank_the_tps_gpio_at_ldo_3v3():
    ir = _ir(U30, U33, U31)
    r = _resolve_power_domain("U30", ir, CV, {}, pin_name="GPIO1")
    assert (r.voltage, r.net, r.resolution) == (3.3, "LDO33", "pin_supply_map")
    assert r.detail == f"driver pin GPIO1 runs from LDO_3V3 per the supply map: {TPS_GPIO}"
    assert _rank_voltage("U30", "GPIO1", ir, CV) == 3.3
    # I2C1_SCL has no rule: the part level answer (three voltages) is unchanged
    assert _resolve_power_domain("U30", ir, CV, {}, pin_name="I2C1_SCL") is None
    assert _rank_voltage("U30", "I2C1_SCL", ir, CV) == 5.0
    code, text = _unresolved_driver_voltage_reason("U30", ir, CV, pin_name="I2C1_SCL")
    assert code is R.DRIVER_NO_CONFIRMED_RAIL and "on a confirmed rail" in text  # TODO-673 v3 R1


def test_run_tps_gpio_into_tusb1046_passes_at_3v3():
    ir = _ir(U30, U33, U31)
    specs = {("U33", "CTL0/SDA"): _spec("CTL0/SDA", abs_max=3.6, VIH_min=2.0),
             ("U31", "B_{2}"): _spec("B_{2}", abs_max=6.5, VIH_min=0.65)}
    rows = {r.net_name: r for r in run(ir, specs, CV, PROV)}
    r = rows["CTL0"]
    assert (r.status, r.unresolvable_reason, r.driver_refdes, r.driver_pin_name,
            r.driver_voltage, r.driver_selection) == ("PASS", None, "U30", "GPIO1", 3.3,
                                                       "highest_rail")
    assert r.driver_confidence == "high"
    assert f"runs from LDO_3V3 per the supply map: {TPS_GPIO}" in r.evidence_label
    s = rows["SCL"]   # no I2C rule: still ambiguous
    assert (s.status, s.unresolvable_reason, s.driver_refdes) == (
        "UNRESOLVABLE", R.DRIVER_NO_CONFIRMED_RAIL, "U30")  # TODO-673 v3 R1


def test_run_usb7252_pf_into_an_enable_input_passes_at_3v3():
    u21 = ("U21", "USB7252CT-I/KDX ", [("26", "VDD33", "P3V3"), ("42", "VDD33", "P3V3"),
                                       ("18", "VCORE", "P1V15"), ("60", "PF17", "PRT_CTL1")])
    u20 = ("U20", "AP22615AWU-7", [("4", "EN", "PRT_CTL1"), ("1", "IN", "P5V")])
    ir = _ir(u21, u20)
    specs = {("U20", "EN"): _spec("EN", pin_type="digital_input", VIH_min=1.2)}
    rows = [r for r in run(ir, specs, CV, PROV) if r.net_name == "PRT_CTL1"]
    assert [(r.status, r.driver_refdes, r.driver_pin_name, r.driver_voltage,
             r.driver_selection) for r in rows] == [("UNRESOLVABLE", "U21", "PF17", 3.3,
                                                     "highest_rail")]
    # TODO-673 C5d (E1): the minimum is met but no ceiling is known
    en_text = f"{rows[0].unresolvable_detail or ''} {rows[0].evidence_label}"
    assert "minimum threshold 1.2V met=True" in en_text
    assert "applicable ceiling unknown" in en_text
    assert f"runs from VDD33 per the supply map: {USB_PF}" in rows[0].evidence_label
