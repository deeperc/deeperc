"""TODO-268: a TestPoint is not a KB-coverage candidate (step_08d Step 2, uart_capability M15).

Rulings 2026-11-29 (after recon r2), decisions 2-7. A test point's value field is often a bus
label ("I2C1", "UART2 RX") that can never match a KB entry, so as a KB-coverage candidate it kept
a net UNRESOLVABLE ("MPN(s) not in KB: ['I2C1']") by itself. _is_kb_coverage_exempt (a part that
part_class.classify_part classes "testpoint") now skips it in step_08d's Step 2 walk and in
uart_capability's per-pin candidate loop. It still counts in the walks that ask whether a net is
in use (uart_capability's two-endpoint gate, step_08g's two-part gate), _is_passive_refdes is
unchanged, and connectors still block (a connector stands for an off-board part).

Uses the real loaded KB (kb/vendor, INA219AIDCNR) and the parser's own IR dataclasses.
"""
import os
import sys

import pytest

_HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(_HERE, ".."))        # schematic_checker_poc -> steps
sys.path.insert(0, os.path.join(_HERE, "..", ".."))  # repo root -> peripheral_detectability

from steps.peripheral_kb import load_peripheral_kb                        # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR     # noqa: E402
from steps.step_08d_peripheral_checker import (                           # noqa: E402
    FindingReason, Severity, _is_kb_coverage_exempt, _is_passive_refdes, check_peripheral_buses,
)
from steps.uart_capability import classify_netlist_uart                   # noqa: E402

_REAL_KB_DIR = os.path.join(_HERE, "..", "..", "kb", "vendor")


def _kb():
    if not os.path.isdir(_REAL_KB_DIR):
        pytest.skip("kb/vendor not present")
    return load_peripheral_kb(_REAL_KB_DIR)


def _comp(refdes, part, pins, value=None, footprint="", lib_part="", lib=""):
    return ComponentIR(refdes=refdes, part_number=part, value=value if value is not None else part,
                       pins=[PinIR(pin_id=i, pin_name=n, net=net) for i, n, net in pins],
                       footprint=footprint, libsource_part=lib_part, libsource_lib=lib)


def _ir(components):
    nets = {}
    for c in components:
        for p in c.pins:
            nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return NetlistIR(source_file="synthetic.net", components=components,
                     nets=[NetIR(name=n, pins=ps) for n, ps in nets.items()])


def _tp(refdes, value, net, **kw):
    kw.setdefault("lib_part", "TestPoint")
    kw.setdefault("footprint", "TestPoint:TestPoint_Pad_D1.0mm")
    return _comp(refdes, value, [("1", "1", net)], value=value, **kw)


def _pullup(refdes, net):
    return _comp(refdes, "10k", [("1", "1", net), ("2", "2", "+3V3")], value="10k")


def _ina219_bus(extra):
    return _ir([
        _comp("U9", "INA219AIDCNR", [("5", "SCL", "I2C1_SCL"), ("6", "SDA", "I2C1_SDA")]),
        _pullup("R1", "I2C1_SCL"), _pullup("R2", "I2C1_SDA"),
    ] + extra)


def _kb_rows(findings):
    return [f for f in findings if f.severity == Severity.UNRESOLVABLE and f.reason in (
        FindingReason.KB_MISSING, FindingReason.PIN_NOT_IN_KB, FindingReason.NO_MPN)]


# ── the helper ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("comp", [
    _tp("TP1", "I2C1", "N"),                                                        # library part TestPoint
    _tp("X1", "probe", "N", lib_part="Pad", footprint="TestPoint:TestPoint_Keystone_5019_Miniature"),
    _tp("TP7", "probe", "N", lib_part="Pad", footprint="Custom:Pad"),               # refdes prefix TP
    _tp("GND1", "TESTPAD", "N", lib_part="TESTPAD", footprint="OLIMEX_Other-FP:TESTPAD_40-ROUND"),
])
def test_testpoints_are_exempt(comp):
    assert _is_kb_coverage_exempt(comp) is True


@pytest.mark.parametrize("comp", [
    _comp("J1", "Conn_01x04_Pin", [("1", "1", "N")], lib_part="Conn_01x04_Pin", footprint="Connector_PinHeader_2.54mm:x"),
    _comp("U9", "INA219AIDCNR", [("5", "SCL", "N")]),
    _comp("U1", "NTS0104BQ", [("1", "A1", "N")]),
])
def test_connectors_and_ics_are_not_exempt(comp):
    assert _is_kb_coverage_exempt(comp) is False


def test_is_passive_refdes_is_unchanged():
    assert _is_passive_refdes("TP1") is False
    assert _is_passive_refdes("R1") and _is_passive_refdes("C3") and _is_passive_refdes("FB2")


# ── step_08d Step 2 / Step 7 ─────────────────────────────────────────────────

def test_labelled_testpoints_no_longer_block_a_kbd_bus():
    """dumpling's shape with the INA219 KB'd: TP1 "I2C1" on SDA and TP2 "I2C1" on SCL. Before
    TODO-268 each net was UNRESOLVABLE "MPN(s) not in KB: ['I2C1']"; now nothing blocks."""
    kb, routing = _kb()
    ir = _ina219_bus([_tp("TP1", "I2C1", "I2C1_SDA"), _tp("TP2", "I2C1", "I2C1_SCL")])
    findings = check_peripheral_buses(ir, kb, routing)
    assert _kb_rows(findings) == []
    assert not any("I2C1'" in f.evidence for f in findings)


def test_a_real_blocker_is_still_named_without_the_testpoint():
    kb, routing = _kb()
    ir = _ina219_bus([_tp("TP1", "I2C1", "I2C1_SDA"),
                      _comp("U80", "NTS0104BQ", [("12", "B1", "I2C1_SDA")])])
    rows = _kb_rows(check_peripheral_buses(ir, kb, routing))
    assert len(rows) == 1
    assert rows[0].net == "I2C1_SDA" and rows[0].reason == FindingReason.KB_MISSING
    assert rows[0].pins == ["U80.12"]
    assert "MPN(s) not in KB: ['NTS0104BQ']" in rows[0].evidence


def test_a_connector_still_blocks():
    kb, routing = _kb()
    ir = _ina219_bus([_comp("J18", "ASP-218650-01", [("D20", "D20", "I2C1_SDA")],
                            lib_part="ASP-218650-01", footprint="Connector_Samtec:ASP")])
    rows = _kb_rows(check_peripheral_buses(ir, kb, routing))
    assert [r.pins for r in rows] == [["J18.D20"]]


# ── uart_capability (M15) ────────────────────────────────────────────────────

def test_uart_candidate_walk_skips_the_testpoint():
    """flight-computer's shape: a confirmed-USART net (U2's own pin function reads TXD) with a
    labelled TestPoint and a KB-absent part. The TestPoint is no longer a cleared candidate."""
    ir = _ir([
        _comp("U2", "FT232RL", [("1", "TXD", "/UART2 RX")]),
        _tp("TP11", "UART2 RX", "/UART2 RX"),
        _comp("U1", "STM32L476VETx", [("87", "PD6", "/UART2 RX")]),
    ])
    result = classify_netlist_uart(ir, {}, {}, board="synthetic")
    assert result.confirmed_usart_nets == 1
    assert sorted(c["refdes"] for c in result.cleared) == ["U1"]


def test_uart_two_endpoint_gate_still_counts_the_testpoint():
    """A probe on a net is evidence the net is used: U2 plus TP11 still passes the two-endpoint
    gate (the net is evaluated and confirmed), and with the TestPoint skipped nothing is left
    to clear. U2 alone is below the gate."""
    with_tp = classify_netlist_uart(_ir([_comp("U2", "FT232RL", [("1", "TXD", "N1")]),
                                         _tp("TP11", "UART2 RX", "N1")]), {}, {}, board="synthetic")
    assert with_tp.confirmed_usart_nets == 1 and with_tp.cleared == [] and with_tp.findings == []
    alone = classify_netlist_uart(_ir([_comp("U2", "FT232RL", [("1", "TXD", "N1")])]), {}, {},
                                  board="synthetic")
    assert alone.confirmed_usart_nets == 0


def test_m15_unresolvable_row_drops_the_testpoint():
    kb, routing = _kb()
    ir = _ir([
        _comp("U2", "FT232RL", [("1", "TXD", "/UART2 RX")]),
        _tp("TP11", "UART2 RX", "/UART2 RX"),
        _comp("U1", "STM32L476VETx", [("87", "PD6", "/UART2 RX")]),
    ])
    rows = [f for f in check_peripheral_buses(ir, kb, routing)
            if f.reason == FindingReason.UART_CLEARED_UNRESOLVABLE]
    assert len(rows) == 1
    assert rows[0].pins == ["U1.87"]
    assert "UART2 RX'" not in rows[0].evidence.split("candidate pin(s)")[1]
