"""TODO-297: a connector-class pin typed open_collector/open_emitter is not an
on-board open-drain driver in step_08g (ruling D1). Synthetic data only."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from steps.step_02_parser import ComponentIR, PinIR, NetIR, NetlistIR
from steps.step_08g_pullup_presence import (
    _family_generic_od, _build_comps_on_net, VIOLATION_OD_NO_PULLUP,
    VIOLATION_OD_NO_PULLDOWN,
)


def C(refdes, pins, lib="", part="", value=""):
    return ComponentIR(
        refdes=refdes, part_number="", value=value, footprint="",
        libsource_lib=lib, libsource_part=part,
        pins=[PinIR(pid, pname, net) for pid, pname, net in pins])


def build(components, pintypes):
    netmap = {}
    for c in components:
        for p in c.pins:
            netmap.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return NetlistIR(
        source_file="t", components=components,
        nets=[NetIR(name=n, pins=p) for n, p in netmap.items()],
        power_nets=["+3V3"], ground_nets=["GND"], pintypes=pintypes)


def run(ir):
    cbr = {c.refdes: c for c in ir.components}
    return _family_generic_od(ir, {}, {}, None, cbr, _build_comps_on_net(ir))


def conn(refdes="J1", pin="3"):
    return C(refdes, [(pin, "~RESET", "SIG")], lib="Connector", part="Conn_01x03")


def ic(refdes="U1", pin="5"):
    return C(refdes, [(pin, "OUT", "SIG")], lib="Device", part="SomeIC")


def sink():
    return C("U9", [("1", "IN", "SIG")], lib="Device", part="SomeIC")


def pullup():
    return C("R1", [("1", "1", "SIG"), ("2", "2", "+3V3")], value="10k")


@pytest.mark.parametrize("pt", ["open_collector", "open_emitter"])
def test_connector_only_od_driver_gets_no_row(pt):
    ir = build([conn(), sink()], {("J1", "3"): pt})
    assert run(ir) == []


def test_ic_od_driver_still_warns_open_collector():
    f = run(build([ic(), sink()], {("U1", "5"): "open_collector"}))
    assert [x.violation for x in f] == [VIOLATION_OD_NO_PULLUP]


def test_ic_od_driver_still_warns_open_emitter():
    f = run(build([ic(), sink()], {("U1", "5"): "open_emitter"}))
    assert [x.violation for x in f] == [VIOLATION_OD_NO_PULLDOWN]


def test_mixed_connector_and_ic_od_pins_row_as_today():
    ir = build([conn(), ic(), sink()],
               {("J1", "3"): "open_collector", ("U1", "5"): "open_collector"})
    f = run(ir)
    assert len(f) == 1 and f[0].violation == VIOLATION_OD_NO_PULLUP
    assert sorted(f[0].pins) == ["J1.3", "U1.5"]


def test_connector_od_pin_with_pullup_no_row():
    ir = build([conn(), sink(), pullup()], {("J1", "3"): "open_collector"})
    assert run(ir) == []


def test_ic_od_pin_with_pullup_no_row():
    ir = build([ic(), sink(), pullup()], {("U1", "5"): "open_collector"})
    assert run(ir) == []


def test_non_connector_class_part_is_still_counted():
    # A header-like part the classifier does not class as a connector (non-connector
    # library, neutral part/description, U refdes) is still counted as a driver.
    odd = C("U3", [("3", "OUT", "SIG")], lib="Device", part="PinHeaderLike")
    assert __import__("steps.part_class", fromlist=["x"]).classify_part(odd) is None
    f = run(build([odd, sink()], {("U3", "3"): "open_collector"}))
    assert [x.violation for x in f] == [VIOLATION_OD_NO_PULLUP]
