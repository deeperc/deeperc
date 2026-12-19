"""TODO-585 — supply-map rules for the PS MIO pins of Zynq UltraScale+ parts: PS_MIO0-25 run from
VCCO_PSIO0_500, 26-51 from VCCO_PSIO1_501, 52-77 from VCCO_PSIO2_502 (AMD UG1087 v1.11), Rulings
2026-11-29 (after recon r1) decisions 1-4. PS config pins have no rule. Pin names are the vme-wren
IC14 symbol's (name + ball). Synthetic components only; no corpus, no caches."""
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

CV = {"P3V3": 3.3, "P1V8": 1.8, "P1V2": 1.2, "P0V85": 0.85, "X": None}
UG1087 = "AMD UG1087 v1.11 Zynq UltraScale+ Devices Register Reference"
CITE = {"500": UG1087 + " VCCO_PSIO0 PSSYSMON register",
        "501": UG1087 + " VCCO_PSIO1 PSSYSMON register",
        "502": UG1087 + " VCCO_PSIO2 PSSYSMON register"}
CONFIG = ("PS_DONE_M21", "PS_ERROR_OUT_P17", "PS_ERROR_STATUS_M20", "PS_INIT_B_P21",
          "PS_JTAG_TCK_R19", "PS_JTAG_TDI_R18", "PS_JTAG_TDO_T21", "PS_JTAG_TMS_N21",
          "PS_MODE0_P19", "PS_MODE3_T20", "PS_PADI__N17", "PS_PADO__N18", "PS_POR_B_P16",
          "PS_PROG_B_R17", "PS_REF_CLK_R16", "PS_SRST_B_N19")


def comp(pn, pins):
    """pins: (pin_id, pin_name, net)."""
    return NS(part_number=pn, refdes="IC14",
              pins=[NS(pin_id=i, pin_name=n, net=net) for i, n, net in pins])


def _mio_ball(n):
    return "B%d" % n


def fpga(psio=("P1V8", "P3V3", "P1V8", "P3V3"), pn="XCZU4CG-1SFVC784E"):
    """VCCO_PSIO0-3 with the ball appended (vme-wren's form), every MIO pin as name + ball,
    the config pins, one PL pin and the other rails of the part."""
    pins = [("AB17", "VCCO_PSIO0_500_AB17", psio[0]), ("AE16", "VCCO_PSIO0_500_AE16", psio[0]),
            ("AG17", "VCCO_PSIO0_500_AG17", psio[0]), ("H20", "VCCO_PSIO1_501_H20", psio[1]),
            ("L19", "VCCO_PSIO1_501_L19", psio[1]), ("D18", "VCCO_PSIO2_502_D18", psio[2]),
            ("G17", "VCCO_PSIO2_502_G17", psio[2]), ("M17", "VCCO_PSIO3_503_M17", psio[3]),
            ("P18", "VCCO_PSIO3_503_P18", psio[3]), ("W1", "VCCO_PSDDR_504_W1", "P1V2"),
            ("V1", "VCCINT_V1", "P0V85"), ("Y1", "VCCO_44_Y1", "P3V3"),
            ("Y13", "IO_L1P_AD15P_44_Y13", "PL")]
    pins += [(_mio_ball(n), "PS_MIO%d_%s" % (n, _mio_ball(n)), "MIO%d" % n) for n in range(78)]
    pins += [(c.rsplit("_", 1)[1], c, "CFG_" + c) for c in CONFIG]
    return comp(pn, pins)


def volt(c, name, cv=CV):
    m = psm.pin_supply(c, name, cv)
    return m.voltage if m else "SILENT"


def want_bank(n):
    return "500" if n <= 25 else "501" if n <= 51 else "502"


# ── the table ─────────────────────────────────────────────────────────────────

def test_ps_rules_cite_ug1087_one_quote_per_bank():
    fam = psm.family_for("XCZU4CG-1SFVC784E")
    assert fam.prefix == "xczu" and fam.kind == "bank"
    ps = [r for r in fam.rules if r.rule_id.startswith("PS")]
    assert [(r.rule_id, r.supply, r.pattern, r.document) for r in ps] == [
        ("PS500", "VCCO_PSIO0_500", None, UG1087), ("PS501", "VCCO_PSIO1_501", None, UG1087),
        ("PS502", "VCCO_PSIO2_502", None, UG1087)]
    assert [r.quote for r in ps] == ["IO Bank 500 for PSIO0 voltage node for MIO[0:25] pins.",
                                     "IO Bank 501 for MIO[26:51].", "IO Bank 502 for MIO[52:77]."]
    assert fam.rules[0].rule_id == "BANK" and fam.rules[0].document is None
    for r in ps:
        assert not set("()") & set(r.document + r.page)


def test_every_other_rule_keeps_its_family_document():
    for fam in psm.FAMILIES:
        for r in fam.rules:
            assert r.document is None or (fam.prefix, r.rule_id[:2]) == ("xczu", "PS")


# ── ps_bank_of ────────────────────────────────────────────────────────────────

def test_ps_bank_of_ranges_and_ends():
    fp = fpga()
    got = {n: psm.ps_bank_of(fp, "PS_MIO%d_%s" % (n, _mio_ball(n))) for n in range(78)}
    assert got == {n: want_bank(n) for n in range(78)}
    assert [got[n] for n in (0, 25, 26, 51, 52, 77)] == ["500", "500", "501", "501", "502", "502"]


def test_ps_bank_of_name_forms():
    c = comp("XCZU9EG-2FFVB1156E", [
        ("A1", "PS_MIO31", "n"), ("A2", "PS_MIO31_501", "n"), ("A3", "PS_MIO31_501_A3", "n"),
        ("A4", "PS_MIO31_500", "n"), ("A5", "PS_MIO31_ZZ9", "n"), ("A6", "PS_MIO78_A6", "n"),
        ("A7", "ps_mio7_a7", "n"), ("A8", "PS_MIO_A8", "n"), ("A9", "PS_DDR_DQ0_A9", "n"),
        ("B1", "PS_POR_B_B1", "n"), ("B2", "IO_L1P_44_B2", "n"), ("B3", "MIO31_B3", "n")])
    want = {"PS_MIO31": "501", "PS_MIO31_501": "501", "PS_MIO31_501_A3": "501",
            "PS_MIO31_500": None,     # bank suffix disagrees with the range: silent
            "PS_MIO31_ZZ9": None,     # last segment is not this pin's ball
            "PS_MIO78_A6": None, "ps_mio7_a7": "500", "PS_MIO_A8": None,
            "PS_DDR_DQ0_A9": None, "PS_POR_B_B1": None, "IO_L1P_44_B2": None,
            "MIO31_B3": None, None: None, "": None}
    assert {n: psm.ps_bank_of(c, n) for n in want} == want


# ── pin_supply ────────────────────────────────────────────────────────────────

def test_every_mio_pin_runs_from_its_bank_supply():
    fp = fpga()
    for n in range(78):
        name = "PS_MIO%d_%s" % (n, _mio_ball(n))
        m = psm.pin_supply(fp, name, CV)
        b = want_bank(n)
        assert (m.family, m.rule, m.supply, m.state, m.citation) == (
            "xczu", "xczu.PS" + b, "VCCO_PSIO%d_%s" % (int(b) - 500, b), "MAPPED", CITE[b]), name
        assert (m.voltage, m.n_supply_pins, m.n_confirmed) == (
            {"500": 1.8, "501": 3.3, "502": 1.8}[b], 3 if b == "500" else 2,
            3 if b == "500" else 2), name


@pytest.mark.parametrize("name", CONFIG)
def test_ps_config_pins_have_no_rule(name):
    assert psm.rule_for(fpga(), name) is None
    assert psm.pin_supply(fpga(), name, CV) is None


def test_pl_rule_is_unchanged():
    m = psm.pin_supply(fpga(), "IO_L1P_AD15P_44_Y13", CV)
    assert (m.rule, m.supply, m.voltage, m.n_supply_pins) == ("xczu.BANK", "VCCO_44", 3.3, 1)
    assert m.citation == "AMD UG1075 v1.13 Zynq UltraScale+ Packaging and Pinouts Table 1-4"


def test_supply_pin_forms():
    c = comp("XCZU4CG-1SFVC784E", [
        ("H16", "PS_MIO31_H16", "n"), ("H20", "VCCO_PSIO1_501", "P3V3"),
        ("L19", "VCCO_PSIO1_501_L19", "P3V3"), ("L20", "VCCO_PSIO1_501_ZZ9", "P1V8"),
        ("L21", "VCCO_PSIO1_50", "P1V8"), ("F16", "PS_MIO30_F16", "n")])
    assert [p.pin_id for p in psm.supply_pins(c, "VCCO_PSIO1_501", "501")] == ["H20", "L19"]
    assert volt(c, "PS_MIO31_H16") == 3.3
    assert volt(c, "PS_MIO30_F16") == 3.3
    # no VCCO_PSIO0_500 pin on the component: the map is silent
    assert volt(comp("XCZU4CG-1SFVC784E", [("A1", "PS_MIO0_A1", "n"),
                                           ("H20", "VCCO_PSIO1_501_H20", "P3V3")]),
                "PS_MIO0_A1") == "SILENT"


def test_mio_pin_never_takes_another_supplys_voltage():
    m = psm.pin_supply(fpga(psio=("X", "P3V3", "P1V8", "P3V3")), "PS_MIO5_B5", CV)
    assert (m.state, m.voltage, m.voltages) == ("SUPPLY_UNCONFIRMED", None, ())
    assert volt(fpga(psio=("P3V3", "P3V3", "P3V3", "P3V3")), "PS_MIO5_B5") == 3.3
    mixed = fpga()
    mixed.pins[0].net = "P3V3"     # one VCCO_PSIO0_500 pin on another rail
    m = psm.pin_supply(mixed, "PS_MIO5_B5", CV)
    assert (m.state, m.voltage, m.voltages) == ("SUPPLY_MIXED", None, (1.8, 3.3))


def test_part_outside_the_family_is_silent():
    c = comp("XCK26-SFVC784-2LV-C", [("A1", "PS_MIO0_A1", "n"),
                                     ("AB17", "VCCO_PSIO0_500_AB17", "P1V8")])
    assert psm.family_for(c.part_number) is None
    assert psm.pin_supply(c, "PS_MIO0_A1", CV) is None


# ── step_08_checker ───────────────────────────────────────────────────────────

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
IC14 = ("IC14", "XCZU4CG-1SFVC784E", [
    ("AB17", "VCCO_PSIO0_500_AB17", "P1V8"), ("H20", "VCCO_PSIO1_501_H20", "P3V3"),
    ("V1", "VCCINT_V1", "P0V85"), ("W1", "VCCO_PSDDR_504_W1", "P1V2"),
    ("AG15", "PS_MIO0_AG15", "LWR_CLK"), ("H16", "PS_MIO31_H16", "UART_RXD"),
    ("P16", "PS_POR_B_P16", "POR_B")])
IC19 = ("IC19", "MT25QU512ABB8ESF-0SIT", [("16", "C", "LWR_CLK"), ("2", "VCC", "P1V8")])
IC3 = ("IC3", "CP2105-F01-GM", [("10", "RXD_SCI", "UART_RXD"), ("7", "VIO", "P3V3")])


def test_resolve_and_rank_mio_pins_at_their_bank_voltage():
    ir = _ir(IC14, IC19, IC3)
    r = _resolve_power_domain("IC14", ir, CV, {}, pin_name="PS_MIO0_AG15")
    assert (r.voltage, r.net, r.resolution) == (1.8, "P1V8", "pin_supply_map")
    assert r.detail == ("driver pin PS_MIO0_AG15 runs from VCCO_PSIO0_500 per the supply map: "
                        + CITE["500"])
    assert _rank_voltage("IC14", "PS_MIO0_AG15", ir, CV) == 1.8
    assert _resolve_power_domain("IC14", ir, CV, {}, pin_name="PS_MIO31_H16").voltage == 3.3
    # PS_POR_B has no rule: the part-level answer (four voltages) is unchanged
    assert _resolve_power_domain("IC14", ir, CV, {}, pin_name="PS_POR_B_P16") is None
    assert _rank_voltage("IC14", "PS_POR_B_P16", ir, CV) == 3.3
    code, text = _unresolved_driver_voltage_reason("IC14", ir, CV, pin_name="PS_POR_B_P16")
    assert code is R.DRIVER_DOMAIN_AMBIGUOUS and "power domain ambiguous" in text


def test_run_mio_rows_pass_at_the_bank_voltage():
    ir = _ir(IC14, IC19, IC3)
    specs = {("IC19", "C"): _spec("C", pin_type="digital_input", VIH_min=1.26),
             ("IC3", "RXD_SCI"): _spec("RXD_SCI", pin_type="digital_input", abs_max=5.8)}
    rows = {r.net_name: r for r in run(ir, specs, CV, PROV)}
    q, u = rows["LWR_CLK"], rows["UART_RXD"]
    assert (q.status, q.unresolvable_reason, q.driver_refdes, q.driver_pin_name,
            q.driver_voltage) == ("UNRESOLVABLE", R.RECEIVER_SPECS_NOT_EXTRACTED, "IC14",
                                  "PS_MIO0_AG15", 1.8)
    # TODO-673 C5d (E1): the minimum is met but no ceiling is known
    q_text = f"{q.unresolvable_detail or ''} {q.evidence_label}"
    assert "minimum threshold 1.26V met=True" in q_text
    assert "applicable ceiling unknown" in q_text
    assert (u.status, u.driver_pin_name, u.driver_voltage) == ("PASS", "PS_MIO31_H16", 3.3)
    assert "runs from VCCO_PSIO0_500 per the supply map: " + CITE["500"] in q.evidence_label
    assert "runs from VCCO_PSIO1_501 per the supply map: " + CITE["501"] in u.evidence_label
