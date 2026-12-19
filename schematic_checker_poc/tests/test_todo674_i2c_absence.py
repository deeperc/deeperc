"""TODO-674: I2C MISSING_PERIPHERAL absence predicate (P1) and NO_PULLUP_DETECTED
suppression scope (P2) in step_08d.

P1: an I2C SDA/SCL net that is present in the netlist (by classification, or by the
name hint on the matrix-only route) counts as PRESENT for the MISSING_PERIPHERAL
predicate even when it is excluded from direction tracking by its own FAIL or
UNRESOLVABLE row. Uncertainty never proves absence.
P2: a justified MISSING_PERIPHERAL removes NO_PULLUP_DETECTED only from the nets it
names (its orphan nets), never netlist-wide.

Synthetic cases follow the TODO-674 recon controls matrix (cases a-g plus the
historical last-fixture shape). Synthetic KB; not evidence about any real part.
"""
import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from steps.peripheral_kb import Signal, KBSource, Peripheral, PinRole, PinFunctionEntry, PeripheralRouting
from steps.step_08d_peripheral_checker import (
    PeripheralViolation, Severity, FindingReason, check_peripheral_buses,
)


@dataclass
class PinRef:
    pin_id: str
    net: str
    pin_name: str = ""


@dataclass
class Component:
    refdes: str
    mpn: str
    pins: list
    value: str = ""

    @property
    def effective_mpn(self):
        return self.mpn


@dataclass
class Net:
    name: str
    pins: list


@dataclass
class Netlist:
    components: list
    nets: list


KB = {
    ("SENS", "1"): PinFunctionEntry("SENS", "1", [
        PinRole(Peripheral.I2C, "I2C1", Signal.I2C_SDA, KBSource.VENDOR_HEADER)]),
    ("SENS", "2"): PinFunctionEntry("SENS", "2", [
        PinRole(Peripheral.I2C, "I2C1", Signal.I2C_SCL, KBSource.VENDOR_HEADER)]),
}
ROUTING = {"esp32": {Peripheral.I2C: PeripheralRouting.MATRIX}}

MISSING_SCL_FMT = ("I2C SCL net(s) {} found but no I2C SDA net present in the netlist. "
                   "A complete I2C bus requires both SDA and SCL.")
MISSING_SDA_FMT = ("I2C SDA net(s) {} found but no I2C SCL net present in the netlist. "
                   "A complete I2C bus requires both SDA and SCL.")


class Board:
    """Builder: nets keyed by name, components appended in order."""

    def __init__(self):
        self.comps = []
        self.nets = {}

    def _pin(self, ref, pin_id, net):
        self.nets.setdefault(net, []).append((ref, pin_id))

    def sensor(self, ref, sda=None, scl=None):
        pins = []
        if sda:
            pins.append(PinRef("1", sda, "SDA"))
            self._pin(ref, "1", sda)
        if scl:
            pins.append(PinRef("2", scl, "SCL"))
            self._pin(ref, "2", scl)
        self.comps.append(Component(ref, "SENS", pins))

    def pullup(self, ref, net):
        self.comps.append(Component(ref, "R", [PinRef("1", net), PinRef("2", "+3V3")], "4k7"))
        self._pin(ref, "1", net)
        self._pin(ref, "2", "+3V3")

    def connector(self, ref, nets):
        pins = []
        for i, net in enumerate(nets, 1):
            pins.append(PinRef(str(i), net, f"Pin_{i}"))
            self._pin(ref, str(i), net)
        self.comps.append(Component(ref, "Conn_01x04", pins))

    def esp32(self, ref, net):
        self.comps.append(Component(ref, "esp32", [PinRef("21", net, "GPIO21")]))
        self._pin(ref, "21", net)

    def netlist(self, reverse=False):
        nets = [Net(n, p) for n, p in self.nets.items()]
        if reverse:
            nets.reverse()
        return Netlist(self.comps, nets)


def bus(b, x, pulled=True, sda_pull=None, scl_pull=None, ref=None):
    b.sensor(ref or f"U{x}", sda=f"SDA_{x}", scl=f"SCL_{x}")
    if sda_pull if sda_pull is not None else pulled:
        b.pullup(f"R{x}1", f"SDA_{x}")
    if scl_pull if scl_pull is not None else pulled:
        b.pullup(f"R{x}2", f"SCL_{x}")


def run(b, reverse=False):
    return check_peripheral_buses(b.netlist(reverse), KB, peripheral_routing=ROUTING)


def rows(findings):
    return sorted((f.violation.value, f.severity.value, f.net, tuple(f.pins),
                   f.reason.value if f.reason else None) for f in findings)


def W(net):
    return ("NO_PULLUP_DETECTED", Severity.WARN.value, net, (), None)


def U_kb(net, pin):
    return ("ROLE_MISMATCH", Severity.UNRESOLVABLE.value, net, (pin,), FindingReason.KB_MISSING.value)


def U_matrix(net, pin):
    return ("ROLE_MISMATCH", Severity.UNRESOLVABLE.value, net, (pin,),
            FindingReason.PERIPHERAL_UNCONSTRAINED.value)


def F_missing(net):
    return ("MISSING_PERIPHERAL", Severity.FAIL.value, net, (), None)


def missing(findings):
    return [f for f in findings if f.violation == PeripheralViolation.MISSING_PERIPHERAL]


# ── case a: both SDA nets KB_MISSING (connector), A pulled, B unpulled ────────

def _case_a(sda_pull_b=False, scl_pull_b=False):
    b = Board()
    bus(b, "A", ref="U1")
    bus(b, "B", sda_pull=sda_pull_b, scl_pull=scl_pull_b, ref="U2")
    b.connector("J1", ["SDA_A", "SDA_B"])
    return b


def test_a_both_sda_kb_missing_no_false_absence():
    f = run(_case_a())
    assert missing(f) == []
    assert rows(f) == sorted([U_kb("SDA_A", "J1.1"), U_kb("SDA_B", "J1.2"),
                              W("SDA_B"), W("SCL_B")])


def test_a_reverse_net_order():
    f = run(_case_a(), reverse=True)
    assert missing(f) == []
    assert rows(f) == sorted([U_kb("SDA_A", "J1.1"), U_kb("SDA_B", "J1.2"),
                              W("SDA_B"), W("SCL_B")])


def test_a_b_lacks_sda_pullup_only():
    f = run(_case_a(sda_pull_b=False, scl_pull_b=True))
    assert missing(f) == []
    assert rows(f) == sorted([U_kb("SDA_A", "J1.1"), U_kb("SDA_B", "J1.2"), W("SDA_B")])


def test_a_b_lacks_scl_pullup_only():
    f = run(_case_a(sda_pull_b=True, scl_pull_b=False))
    assert missing(f) == []
    assert rows(f) == sorted([U_kb("SDA_A", "J1.1"), U_kb("SDA_B", "J1.2"), W("SCL_B")])


# ── case b: matrix SDA ───────────────────────────────────────────────────────

def test_b_mixed_matrix_sda():
    b = Board()
    bus(b, "A", ref="U1")
    b.esp32("U9", "SDA_A")
    f = run(b)
    assert missing(f) == []
    assert rows(f) == [U_matrix("SDA_A", "U9.21")]


def test_b_matrix_only_sda():
    b = Board()
    b.sensor("U1", scl="SCL_A")
    b.esp32("U9", "SDA_A")
    b.pullup("RA1", "SDA_A")
    b.pullup("RA2", "SCL_A")
    f = run(b)
    assert missing(f) == []
    assert rows(f) == [U_matrix("SDA_A", "U9.21")]


# ── case c: genuinely absent counterpart (guards: FAIL with today's text) ─────

def test_c_scl_only_still_fails():
    b = Board()
    b.sensor("U1", scl="SCL_A")
    b.pullup("RA2", "SCL_A")
    f = run(b)
    assert rows(f) == [F_missing("SCL_A")]
    assert missing(f)[0].evidence == MISSING_SCL_FMT.format(["SCL_A"])


def test_c_sda_only_still_fails():
    b = Board()
    b.sensor("U1", sda="SDA_A")
    b.pullup("RA1", "SDA_A")
    f = run(b)
    assert rows(f) == [F_missing("SDA_A")]
    assert missing(f)[0].evidence == MISSING_SDA_FMT.format(["SDA_A"])


def test_c_scl_only_unpulled_orphan_warn_suppressed():
    b = Board()
    b.sensor("U1", scl="SCL_A")
    f = run(b)
    assert rows(f) == [F_missing("SCL_A")]


# ── case d: complete valid bus ───────────────────────────────────────────────

def test_d_complete_valid_bus():
    b = Board()
    bus(b, "A", ref="U1")
    assert run(b) == []


# ── cases e/f/g: rows unchanged (guards) ─────────────────────────────────────

def _case_e(b_pulled=False, matrix=False):
    b = Board()
    bus(b, "A", ref="U1")
    if matrix:
        b.esp32("U9", "SDA_A")
    else:
        b.connector("J1", ["SDA_A"])
    bus(b, "B", pulled=b_pulled, ref="U2")
    return b


def test_e_ambiguous_a_valid_b():
    assert rows(run(_case_e())) == sorted([U_kb("SDA_A", "J1.1"), W("SDA_B"), W("SCL_B")])


def test_e_matrix_a_valid_b():
    assert rows(run(_case_e(matrix=True))) == sorted(
        [U_matrix("SDA_A", "U9.21"), W("SDA_B"), W("SCL_B")])


def test_f_b_pulled():
    assert rows(run(_case_e(b_pulled=True))) == [U_kb("SDA_A", "J1.1")]


def test_f_reverse_order():
    assert rows(run(_case_e(), reverse=True)) == sorted(
        [U_kb("SDA_A", "J1.1"), W("SDA_B"), W("SCL_B")])


def test_g_b_alone_unpulled():
    b = Board()
    bus(b, "B", pulled=False, ref="U2")
    assert rows(run(b)) == sorted([W("SDA_B"), W("SCL_B")])


def test_g_b_alone_pulled():
    b = Board()
    bus(b, "B", ref="U2")
    assert run(b) == []


def test_g_a_alone_ambiguous_no_false_absence():
    b = Board()
    bus(b, "A", ref="U1")
    b.connector("J1", ["SDA_A"])
    f = run(b)
    assert missing(f) == []
    assert rows(f) == [U_kb("SDA_A", "J1.1")]


# ── historical last-fixture shape: A + J1, C has SCL_C only ──────────────────

def test_historical_last_fixture_no_absence_fail_v2():
    # v2 F2 (ruled): SDA_A is present, so no SDA counterpart is absent; an
    # uncertain bus assignment never proves absence. No MISSING_PERIPHERAL, and
    # every NO_PULLUP row survives.
    b = Board()
    bus(b, "A", pulled=False, ref="U1")
    b.connector("J1", ["SDA_A"])
    b.sensor("U3", scl="SCL_C")
    f = run(b)
    assert missing(f) == []
    assert rows(f) == sorted([U_kb("SDA_A", "J1.1"), W("SDA_A"), W("SCL_A"),
                              W("SCL_C")])


# ── TODO-674 v2: Codex review #1-#5 regressions ──────────────────────────────

def full(findings):
    """Every finding field that reaches the report, in emission order (no sort)."""
    return [(f.violation.value, f.severity.value, f.net, tuple(f.pins),
             f.reason.value if f.reason else None, f.evidence) for f in findings]


def test_codex1_connector_only_name_hinted_counterpart_is_present():
    b = Board()
    b.sensor("U1", scl="SCL_A")
    b.connector("J1", ["SDA_A"])
    f = run(b)
    assert missing(f) == []
    assert rows(f) == [W("SCL_A")]


def test_codex2_differing_stem_counterpart_never_proves_absence():
    b = Board()
    b.sensor("U1", sda="SDA1", scl="SCL0")
    b.connector("J1", ["SDA1"])
    b.sensor("U2", scl="SCL1")
    f = run(b)
    assert missing(f) == []
    assert W("SCL0") in rows(f)
    assert W("SCL1") in rows(f)


def _codex3(reverse_pins):
    b = Board()
    b.sensor("U1", sda="BUS_X", scl="BUS_X")
    b.esp32("U9", "BUS_X")
    b.sensor("U2", scl="SCL_A")
    nl = b.netlist()
    if reverse_pins:
        for n in nl.nets:
            if n.name == "BUS_X":
                n.pins = list(reversed(n.pins))
    return check_peripheral_buses(nl, KB, peripheral_routing=ROUTING)


def test_codex3_anchor_order_never_changes_presence():
    fwd, rev = _codex3(False), _codex3(True)
    assert missing(fwd) == []
    assert missing(rev) == []
    assert full(fwd) == full(rev)
    assert W("SCL_A") in rows(fwd)
    assert any(r[0] == "ROLE_MISMATCH" and r[2] == "BUS_X"
               and r[4] == FindingReason.PERIPHERAL_UNCONSTRAINED.value for r in rows(fwd))


def _codex4(sda_pin_names=False):
    b = Board()
    b.sensor("U1", scl="SCL_A")
    b.sensor("U2", scl="SCL_B")
    if sda_pin_names:
        for c in b.comps:
            for p in c.pins:
                p.pin_name = "SDA"
    return b


def test_codex4_multi_orphan_fail_net_and_evidence_order_independent():
    fwd, rev = run(_codex4()), run(_codex4(), reverse=True)
    assert full(fwd) == full(rev)
    m = missing(fwd)
    assert len(m) == 1
    assert m[0].net == "SCL_A"
    assert m[0].evidence == MISSING_SCL_FMT.format(["SCL_A", "SCL_B"])
    assert rows(fwd) == [F_missing("SCL_A")]


def test_codex4_m6_contradiction_order_independent():
    fwd, rev = run(_codex4(True)), run(_codex4(True), reverse=True)
    assert full(fwd) == full(rev)
    m = missing(fwd)
    assert len(m) == 1
    assert m[0].net == "SCL_A"
    assert m[0].evidence == MISSING_SCL_FMT.format(["SCL_A", "SCL_B"])
    m6 = [f for f in fwd if f.violation != PeripheralViolation.MISSING_PERIPHERAL]
    assert [(f.net, tuple(f.pins)) for f in m6] == [("SCL_B", ("U2.2",))]


def test_multi_orphan_natural_sort():
    b = Board()
    b.sensor("U1", scl="SCL_10")
    b.sensor("U2", scl="SCL_2")
    for rev in (False, True):
        m = missing(run(b, reverse=rev))
        assert len(m) == 1
        assert m[0].net == "SCL_2"
        assert m[0].evidence == MISSING_SCL_FMT.format(["SCL_2", "SCL_10"])


def test_unclaimed_differing_stem_counterpart_no_fail():
    b = Board()
    b.sensor("U1", scl="SCL_A")
    b.connector("J1", ["SDA_B"])
    f = run(b)
    assert missing(f) == []
    assert rows(f) == [W("SCL_A")]


def test_sda_tracked_with_name_only_scl_no_fail():
    b = Board()
    b.sensor("U1", sda="SDA_A")
    b.connector("J1", ["SCL_A"])
    f = run(b)
    assert missing(f) == []
    assert rows(f) == [W("SDA_A")]
