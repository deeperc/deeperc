"""TODO-615 - part_class.classify_part rules N and O (Rulings 2026-11-28, decisions 1-4).

  N  protection_diode, evidence "part": libsource_part starts with an ESD / TVS family that
     occurs on the 67-board gate or in recall (tpd<digit>, prtr<digit>, pesd<digit>, sm712,
     smbj).
  O  connector: libsource_part, libsource_lib or the footprint library starts with harwin,
     samtec or molex; the evidence is the first of those fields that fires.
Both are appended after rule M, so a part that rules A-M class keeps its class (decision 4).
The field values below are the ones recon r1 (rec615 v1) read from the corpus netlists.
"""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from steps import part_class  # noqa: E402
from steps.part_class import NON_IC_CLASSES, classify_part, pseudo_part_provenance  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR  # noqa: E402
from steps.step_05_validator import ValidatedPinSpec  # noqa: E402
from steps.step_08_checker import run  # noqa: E402


def _c(refdes="U9", footprint="", lib="", part="", desc=""):
    return SimpleNamespace(refdes=refdes, footprint=footprint, libsource_lib=lib,
                           libsource_part=part, libsource_description=desc)


# ── rule N: ESD / TVS part numbers ────────────────────────────────────────────

@pytest.mark.parametrize("comp", [
    # SH-ESP32 U204 (the card's part)
    _c("U204", "Package_TO_SOT_SMD:SOT-323_SC-70", "SH-ESP32", "TPD2E007"),
    # recall U3: rule J misses "esd-protection" (hyphen)
    _c("U3", "Package_TO_SOT_SMD:SOT-553", "Power_Protection", "TPD3E001DRLR",
       "TPD3E001 Low-Capacitance 3-Channel ESD-Protection for High-Speed Data Interfaces"),
    # vme-wren IC4: library "Diodes" does not end with "_diodes" (rule J)
    _c("IC4", "ICs And Semiconductors SMD:SOT190P230X110-4N", "Diodes", "PRTR5V0U2X"),
    _c("D4", "Package_TO_SOT_SMD:SOT-143", "Arduino UNO R4 Minima", "PRTR5V0U2X,215"),
    _c("D100", "ICs And Semiconductors SMD:SODFL1608X65N", "Diodes", "PESD3V3S1UB"),
    _c("D29", "ICs And Semiconductors SMD:SOT95P237X112-3N", "Diodes", "SM712.TCT", "SM712.TCT"),
    _c("D3", "easyeda2kicad:SMB_L4.4-W3.6-LS5.3-RD", "easyeda2kicad", "SMBJ24A_C908801"),
])
def test_rule_n_classes_measured_esd_parts(comp):
    assert classify_part(comp) == ("protection_diode", "part")


@pytest.mark.parametrize("part", ["TPDA", "TPD", "PRTR", "PESD", "SM711", "SMAJ5.0A", "USBLC6-2SC6",
                                  "RCLAMP0524P", "XTPD2E007"])
def test_rule_n_does_not_fire_outside_the_measured_families(part):
    assert classify_part(_c("U9", "Package_SO:SOIC-8", "Custom", part)) is None


def test_rule_n_is_casefolded():
    assert classify_part(_c("U9", "", "", "tpd2e007")) == ("protection_diode", "part")


# ── rule O: interconnect vendor names ─────────────────────────────────────────

@pytest.mark.parametrize("comp", [
    # vme-wren JFP1-JFP5 (the card's part); description "Socket 10" is not what fires
    _c("JFP1", "HARWIN SMD:HARWIN_M22-6541042R", "HARWIN", "HARWIN_M22-6541042R", "Socket 10"),
    # vme-wren W1, a SAMTEC header with no library
    _c("W1", "SAMTEC THD:SAMTEC_MTLW-102-07-L-S-250", "", "SAMTEC_MTLW-102-07-L-S-250_1"),
    # vme-wren Cage3, a Molex SFP+ cage
    _c("Cage3", "MOLEX THD:MOLEX_74737-0009", "MOLEX", "MOLEX_74737-0009", "SFP+"),
])
def test_rule_o_classes_measured_vendor_parts(comp):
    assert classify_part(comp) == ("connector", "part")


def test_rule_o_library_then_footprint_evidence():
    assert classify_part(_c("U9", "", "Harwin", "M22-6541042R")) == ("connector", "library")
    assert classify_part(_c("U9", "Samtec_THD:X", "Custom", "MTLW-102")) == ("connector", "footprint")


@pytest.mark.parametrize("comp", [
    # DIP-socket ICs (recon r1's rejected header/socket candidate)
    _c("U4", "Package_DIP:DIP-28_W7.62mm_Socket", "Arduino Uno", "ATmega328P-PU"),
    _c("U1", "Package_DIP:DIP-8_W7.62mm_Socket_LongPads", "pic_programmer", "24C16"),
    # "connor" is not "conn" or a vendor prefix
    _c("OSC4", "ICs And Semiconductors SMD:OSC_CONNOR-WINFIELD_DOT050V", "Crystals & Oscillators",
       "OSC_10MHz_Connor-Winfield_DOT050V-010.0M"),
    # decision 5: left out of TODO-615 (carded separately)
    _c("U2", "cdog:CD_USB_EDGE", "cdog_symbols", "usb_edge_conn"),
    # a vendor name inside, not at the start
    _c("U9", "Custom:X_HARWIN", "Custom", "X_SAMTEC_MOLEX"),
    _c("U1", "Package_QFP:LQFP-48", "MCU_ST_STM32F1", "STM32F103C8Tx"),
])
def test_rule_o_and_n_leave_these_unclassified(comp):
    assert classify_part(comp) is None


# ── append-only: rules A-M keep their results (decision 4) ────────────────────

def test_earlier_rules_still_win():
    assert classify_part(_c("U9", "", "Connector_Generic", "TPD2E007")) == ("connector", "library")
    assert classify_part(_c("U9", "", "Diode_TVS", "HARWIN_X")) == ("protection_diode", "library")
    assert classify_part(_c("J1", "", "", "SAMTEC_X")) == ("connector", "provenance")
    assert classify_part(_c("U9", "", "", "PESD5V0", "TVS diode")) == ("protection_diode", "description")


def test_rule_table_has_n_and_o_last():
    rules = part_class._non_ic_rules("", "", "", "", "")
    assert len(rules) == 14
    assert [r[0] for r in rules[-2:]] == ["protection_diode", "connector"]
    assert len(NON_IC_CLASSES) == 13


def test_eligibility_recognizer_is_unchanged():
    # rules N and O live only in classify_part; the eligibility gate's rule A is untouched
    assert pseudo_part_provenance("JFP1", "HARWIN SMD:HARWIN_M22-6541042R", "HARWIN_M22-6541042R") is None
    assert pseudo_part_provenance("U204", "Package_TO_SOT_SMD:SOT-323_SC-70", "TPD2E007") is None


# ── step_08: the classes reach the signal check ───────────────────────────────

CONFIRMED = {"VCC_3V3": 3.3}


def _spec(part, pin, *, pin_type="input", abs_max=3.6):
    return ValidatedPinSpec(
        part_number=part, pin_name=pin, pin_id="1", VIH_max=None, VIH_min=2.0,
        absolute_max_voltage=abs_max, pin_type=pin_type, source_snippet="snippet",
        signal_score=75, confidence="high", is_verified=True, pin_type_exact=True)


def _ic(refdes, part, pin, net):
    return ComponentIR(refdes=refdes, part_number=part, value="",
                       pins=[PinIR(pin_id="1", pin_name=pin, net=net),
                             PinIR(pin_id="2", pin_name="VCC", net="VCC_3V3")])


def _ir(comps):
    nets = {}
    for c in comps:
        for p in c.pins:
            nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return NetlistIR(source_file="t.net", components=comps,
                     nets=[NetIR(name=n, pins=ps) for n, ps in nets.items()],
                     power_nets=["VCC_3V3"], ground_nets=["GND"])


def test_tpd2e007_is_no_longer_a_driver():
    rx = _ic("U203", "ISO1050DUB", "CANL", "CAN_L")
    tvs = ComponentIR(refdes="U204", part_number="TPD2E007", value="TPD2E007",
                      pins=[PinIR(pin_id="2", pin_name="IO2", net="CAN_L")],
                      footprint="Package_TO_SOT_SMD:SOT-323_SC-70", libsource_lib="SH-ESP32",
                      libsource_part="TPD2E007")
    out = []
    rows = run(_ir([rx, tvs]), {("U203", "CANL"): _spec("ISO1050DUB", "CANL")}, CONFIRMED,
               not_checked_out=out)
    assert not any("U204" in (r.driver_refdes, r.receiver_refdes) for r in rows)
    (e,) = [e for e in out if e["refdes"] == "U204"]
    assert (e["reason"], e["part_class"], e["class_evidence"]) == ("NON_IC_PART", "protection_diode", "part")


def test_harwin_socket_is_no_longer_a_driver():
    rx = _ic("IC56", "SN74LV166ANS", "A", "FP_ID0")
    hdr = ComponentIR(refdes="JFP1", part_number="HARWIN_M22-6541042R", value="HARWIN_M22-6541042R",
                      pins=[PinIR(pin_id="4", pin_name="4", net="FP_ID0")],
                      footprint="HARWIN SMD:HARWIN_M22-6541042R", libsource_lib="HARWIN",
                      libsource_part="HARWIN_M22-6541042R", libsource_description="Socket 10")
    out = []
    rows = run(_ir([rx, hdr]), {("IC56", "A"): _spec("SN74LV166ANS", "A")}, CONFIRMED,
               not_checked_out=out)
    assert not any(r.driver_refdes == "JFP1" for r in rows)
    (e,) = [e for e in out if e["refdes"] == "JFP1"]
    assert (e["reason"], e["part_class"], e["class_evidence"]) == ("NON_IC_PART", "connector", "part")
