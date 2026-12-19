"""TODO-758 (pass-through connectors) + TODO-241 (chip-selected data outputs).

Synthetic parts and net names only. D1: driver pins that are all `power_out`, on
connector-class parts, with the same pin number and name count as one driver. D2:
data-output pins (DO/DOUT/SO/SDO/MISO/CIPO) of parts that each have exactly one
chip select, on distinct usable nets, count as one driver. Both rules apply in the
plain branch and in the TODO-688 branch.
"""
from steps.step_02_parser import ComponentIR, PinIR, NetIR, NetlistIR
from steps.step_05_validator import ValidatedPinSpec
from steps.m2_output_conflict import (
    classify_netlist,
    check_output_conflicts,
    CLASSIFICATION_WOULD_FAIL,
    CLASSIFICATION_CLEAN,
    CLASSIFICATION_SKIPPED_BIDIR_TRISTATE,
    REASON_PASSTHROUGH_CONNECTORS,
    REASON_CHIPSELECT_OUTPUTS,
)


def _spec(part, pin_name, pin_id, pin_type="digital_output", exact=True):
    return ValidatedPinSpec(
        part_number=part, pin_name=pin_name, pin_id=pin_id,
        VIH_max=None, VIH_min=None, absolute_max_voltage=None,
        pin_type=pin_type, source_snippet=None, signal_score=0,
        confidence="high", is_verified=True,
        pin_type_exact=exact, open_drain=False,
    )


def _comp(refdes, pins, part="PART"):
    """pins: list of (pin_id, pin_name, net)."""
    return ComponentIR(
        refdes=refdes, part_number=part, value=part,
        pins=[PinIR(pin_id=i, pin_name=n, net=net) for i, n, net in pins],
    )


def _ir(comps, pintypes, power_nets=(), ground_nets=()):
    nets: dict[str, list] = {}
    for c in comps:
        for p in c.pins:
            if p.net:
                nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    return NetlistIR(
        source_file="t", components=comps,
        nets=[NetIR(name=n, pins=pp) for n, pp in nets.items()],
        power_nets=list(power_nets), ground_nets=list(ground_nets),
        pintypes=pintypes,
    )


def _result(ir, net, specs=None):
    return next(r for r in classify_netlist(ir, specs or {}) if r.net_name == net)


def _fails(ir, specs=None):
    return [f.net for f in check_output_conflicts(ir, specs or {})]


# ── D1: pass-through connectors ────────────────────────────────────────────────

def _conn(refdes, pin_id="14", name="SUPPLY_A", net="PASS"):
    return _comp(refdes, [(pin_id, name, net)], part="CONN")


def test_d1_passthrough_pair_gives_no_row():
    ir = _ir([_conn("J1"), _conn("J2")],
             {("J1", "14"): "power_out", ("J2", "14"): "power_out"})
    assert _fails(ir) == []
    r = _result(ir, "PASS")
    assert r.classification == CLASSIFICATION_CLEAN
    assert r.reason == REASON_PASSTHROUGH_CONNECTORS


def test_d1_name_compare_ignores_case_and_pin_suffix_is_part_of_name():
    ir = _ir([_conn("J1", name="Supply_A_14"), _conn("J2", name="SUPPLY_A_14")],
             {("J1", "14"): "power_out", ("J2", "14"): "power_out"})
    assert _fails(ir) == []


def test_d1_three_connectors_in_a_chain_give_no_row():
    ir = _ir([_conn("J1"), _conn("J2"), _conn("J3")],
             {("J1", "14"): "power_out", ("J2", "14"): "power_out", ("J3", "14"): "power_out"})
    assert _fails(ir) == []
    assert _result(ir, "PASS").reason == REASON_PASSTHROUGH_CONNECTORS


def test_d1_pair_plus_regulator_power_out_still_fails():
    reg = _comp("U1", [("5", "VOUT", "PASS")], part="LDO")
    ir = _ir([_conn("J1"), _conn("J2"), reg],
             {("J1", "14"): "power_out", ("J2", "14"): "power_out", ("U1", "5"): "power_out"})
    assert _fails(ir) == ["PASS"]
    r = _result(ir, "PASS")
    assert r.classification == CLASSIFICATION_WOULD_FAIL
    assert {d.refdes for d in r.drivers} == {"J1", "J2", "U1"}


def test_d1_different_pin_names_still_fail():
    ir = _ir([_conn("J1", name="SUPPLY_A"), _conn("J2", name="SUPPLY_B")],
             {("J1", "14"): "power_out", ("J2", "14"): "power_out"})
    assert _fails(ir) == ["PASS"]


def test_d1_different_pin_numbers_still_fail():
    ir = _ir([_conn("J1", pin_id="14"), _conn("J2", pin_id="15")],
             {("J1", "14"): "power_out", ("J2", "15"): "power_out"})
    assert _fails(ir) == ["PASS"]


def test_d1_connector_pair_typed_output_still_fails():
    ir = _ir([_conn("J1"), _conn("J2")],
             {("J1", "14"): "output", ("J2", "14"): "output"})
    assert _fails(ir) == ["PASS"]


def test_d1_non_connector_parts_still_fail():
    ir = _ir([_comp("U1", [("14", "SUPPLY_A", "PASS")], part="IC"),
              _comp("U2", [("14", "SUPPLY_A", "PASS")], part="IC")],
             {("U1", "14"): "power_out", ("U2", "14"): "power_out"})
    assert _fails(ir) == ["PASS"]


# ── D2: chip-selected data outputs ─────────────────────────────────────────────

def _mem(refdes, data_name="DO_2", cs_name="CS#_1", cs_net="CS_A", data_net="DATA",
         extra_pins=()):
    pins = [("2", data_name, data_net)]
    if cs_name is not None:
        pins.append(("1", cs_name, cs_net))
    pins.extend(extra_pins)
    return _comp(refdes, pins, part="W25Q128JV")  # TODO-764 F5: a memory part number


def _mcu(cs_nets, extra_pins=()):
    """An MCU that drives each listed chip-select net (so each has a second pin)."""
    pins = [(str(i), f"GPIO{i}", n) for i, n in enumerate(cs_nets, start=1)]
    pins.extend(extra_pins)
    return _comp("U9", pins, part="MCU")


def _spec_for(refdes, name, pid, **kw):
    return {(refdes, name): _spec(refdes, name, pid, **kw)}


def test_d2_two_memories_separate_selects_types_from_netlist():
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_B"), _mcu(["CS_A", "CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == []
    r = _result(ir, "DATA")
    assert r.classification == CLASSIFICATION_CLEAN
    assert r.reason == REASON_CHIPSELECT_OUTPUTS


def test_d2_two_memories_separate_selects_types_from_cache_spec():
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_B"), _mcu(["CS_A", "CS_B"])],
             {("U1", "2"): "unspecified", ("U2", "2"): "unspecified"})
    specs = {**_spec_for("U1", "DO_2", "2"), **_spec_for("U2", "DO_2", "2")}
    assert _fails(ir, specs) == []
    assert _result(ir, "DATA", specs).reason == REASON_CHIPSELECT_OUTPUTS


def test_d2_two_memories_separate_selects_mixed_types():
    """The P2 shape: one memory typed by the netlist, the other by its cache spec."""
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", data_name="SO/SIO_2", cs_net="CS_B"),
              _mcu(["CS_A", "CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "unspecified"})
    specs = _spec_for("U2", "SO/SIO_2", "2")
    assert _fails(ir, specs) == []


def test_d2_with_bidirectional_mcu_pin_on_the_net():
    """TODO-688 branch: both memories are confirmed push-pull from their specs."""
    mcu = _mcu(["CS_A", "CS_B"], extra_pins=[("20", "SD1", "DATA")])
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_B"), mcu],
             {("U1", "2"): "unspecified", ("U2", "2"): "unspecified",
              ("U9", "20"): "bidirectional"})
    specs = {**_spec_for("U1", "DO_2", "2"), **_spec_for("U2", "DO_2", "2")}
    assert _fails(ir, specs) == []
    r = _result(ir, "DATA", specs)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert REASON_CHIPSELECT_OUTPUTS in r.reason


def test_d2_bidirectional_branch_without_the_rule_still_fails_for_two_selects_shared():
    mcu = _mcu(["CS_A"], extra_pins=[("20", "SD1", "DATA")])
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_A"), mcu],
             {("U1", "2"): "unspecified", ("U2", "2"): "unspecified",
              ("U9", "20"): "bidirectional"})
    specs = {**_spec_for("U1", "DO_2", "2"), **_spec_for("U2", "DO_2", "2")}
    assert _fails(ir, specs) == ["DATA"]


def test_d2_three_devices_give_no_row():
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_B"),
              _mem("U3", data_name="MISO", cs_net="CS_C"), _mcu(["CS_A", "CS_B", "CS_C"])],
             {("U1", "2"): "output", ("U2", "2"): "output", ("U3", "2"): "output"})
    assert _fails(ir) == []


def test_d2_select_name_forms():
    for cs in ("~{CE}", "CS#", "~{CS}", "~{CE}_1"):
        ir = _ir([_mem("U1", cs_name=cs, cs_net="CS_A"), _mem("U2", cs_name=cs, cs_net="CS_B"),
                  _mcu(["CS_A", "CS_B"])],
                 {("U1", "2"): "output", ("U2", "2"): "output"})
        assert _fails(ir) == [], cs


def test_d2_every_data_output_name_counts():
    for nm in ("DO", "DOUT", "SO", "SDO", "MISO", "CIPO", "do_2", "SO/SIO_2", "SIO1/DO"):
        ir = _ir([_mem("U1", data_name=nm, cs_net="CS_A"), _mem("U2", data_name=nm, cs_net="CS_B"),
                  _mcu(["CS_A", "CS_B"])],
                 {("U1", "2"): "output", ("U2", "2"): "output"})
        assert _fails(ir) == [], nm


def test_d2_one_select_net_for_both_still_fails():
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_A"), _mcu(["CS_A"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_select_on_ground_still_fails():
    ir = _ir([_mem("U1", cs_net="GND"), _mem("U2", cs_net="CS_B"), _mcu(["CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"}, ground_nets=["GND"])
    assert _fails(ir) == ["DATA"]


def test_d2_select_on_power_net_still_fails():
    ir = _ir([_mem("U1", cs_net="+3V3"), _mem("U2", cs_net="CS_B"), _mcu(["CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"}, power_nets=["+3V3"])
    assert _fails(ir) == ["DATA"]


def test_d2_select_unconnected_still_fails():
    ir = _ir([_mem("U1", cs_net="unconnected-(U1-CS#-Pad1)"), _mem("U2", cs_net="CS_B"),
              _mcu(["CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_part_without_select_pin_still_fails():
    ir = _ir([_mem("U1", cs_name=None), _mem("U2", cs_net="CS_B"), _mcu(["CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_part_with_two_select_pins_still_fails():
    two = _mem("U1", cs_net="CS_A", extra_pins=[("3", "~{CE}_3", "CS_X")])
    ir = _ir([two, _mem("U2", cs_net="CS_B"), _mcu(["CS_A", "CS_B", "CS_X"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_data_output_beside_push_pull_output_still_fails():
    drv = _comp("U3", [("7", "Q0", "DATA")], part="BUF")
    ir = _ir([_mem("U1", cs_net="CS_A"), drv, _mcu(["CS_A"])],
             {("U1", "2"): "output", ("U3", "7"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_two_memories_plus_push_pull_output_still_fails():
    drv = _comp("U3", [("7", "Q0", "DATA")], part="BUF")
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_B"), drv, _mcu(["CS_A", "CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output", ("U3", "7"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_two_pins_named_io1_still_fail():
    ir = _ir([_mem("U1", data_name="IO1_3", cs_net="CS_A"),
              _mem("U2", data_name="IO1_3", cs_net="CS_B"), _mcu(["CS_A", "CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == ["DATA"]


def test_d2_two_pins_named_sio_still_fail():
    ir = _ir([_mem("U1", data_name="SIO1_3", cs_net="CS_A"),
              _mem("U2", data_name="SIO1_3", cs_net="CS_B"), _mcu(["CS_A", "CS_B"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    assert _fails(ir) == ["DATA"]


# ── T3: a FAIL that stays is written exactly as before ─────────────────────────

def test_t3_surviving_fail_keeps_drivers_pin_names_and_text():
    reg = _comp("U1", [("5", "VOUT", "PASS")], part="LDO")
    ir = _ir([_conn("J1"), _conn("J2"), reg],
             {("J1", "14"): "power_out", ("J2", "14"): "power_out", ("U1", "5"): "power_out"})
    (f,) = check_output_conflicts(ir, {})
    assert f.net == "PASS"
    assert f.violation == "OUTPUT_CONFLICT" and f.status == "FAIL" and f.severity == "critical"
    assert f.drivers == [
        {"refdes": "J1", "pin_id": "14", "pin_name": "SUPPLY_A", "pintype": "power_out"},
        {"refdes": "J2", "pin_id": "14", "pin_name": "SUPPLY_A", "pintype": "power_out"},
        {"refdes": "U1", "pin_id": "5", "pin_name": "VOUT", "pintype": "power_out"},
    ]
    assert f.evidence_label == (
        "Confirmed — ≥2 push-pull output drivers on net PASS: J1.14, J2.14, U1.5")


def test_t3_surviving_memory_fail_keeps_drivers_and_text():
    ir = _ir([_mem("U1", cs_net="CS_A"), _mem("U2", cs_net="CS_A"), _mcu(["CS_A"])],
             {("U1", "2"): "output", ("U2", "2"): "output"})
    (f,) = check_output_conflicts(ir, {})
    assert f.drivers == [
        {"refdes": "U1", "pin_id": "2", "pin_name": "DO_2", "pintype": "output"},
        {"refdes": "U2", "pin_id": "2", "pin_name": "DO_2", "pintype": "output"},
    ]
    assert f.evidence_label == (
        "Confirmed — ≥2 push-pull output drivers on net DATA: U1.2, U2.2")
