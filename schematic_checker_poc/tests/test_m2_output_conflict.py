from steps.step_02_parser import ComponentIR, PinIR, NetIR, NetlistIR
from steps.step_05_validator import ValidatedPinSpec
from steps.m2_output_conflict import (
    classify_netlist,
    check_output_conflicts,
    VIOLATION_OUTPUT_CONFLICT,
    CLASSIFICATION_WOULD_FAIL,
    CLASSIFICATION_CLEAN,
    CLASSIFICATION_UNRESOLVABLE,
    CLASSIFICATION_SKIPPED_POWER_GROUND,
    CLASSIFICATION_SKIPPED_BIDIR_TRISTATE,
    REASON_GENUINE_MULTIDRIVER,
    REASON_SAME_REFDES_DEDUP,
    REASON_OPEN_DRAIN_VETO,
    REASON_BIDIR_TRISTATE_PRESENT,
    REASON_POWER_GROUND,
)


def _spec(part_number, pin_name, pin_id, pin_type="output", open_drain=False, exact=True):
    return ValidatedPinSpec(
        part_number=part_number, pin_name=pin_name, pin_id=pin_id,
        VIH_max=None, VIH_min=None, absolute_max_voltage=None,
        pin_type=pin_type, source_snippet=None, signal_score=0,
        confidence="high", is_verified=True,
        pin_type_exact=exact, open_drain=open_drain,
    )


def _comp(refdes, part_number, pins):
    """pins: list of (pin_id, pin_name, net)."""
    return ComponentIR(
        refdes=refdes, part_number=part_number, value=part_number,
        pins=[PinIR(pin_id=pid, pin_name=pname, net=net) for pid, pname, net in pins],
    )


def test_two_pushpull_drivers_would_fail():
    """Two distinct-refdes pins both pintype=output on one net -> WOULD_FAIL."""
    net = NetIR(name="SIGNAL_CONFLICT", pins=[("U1", "1"), ("U2", "1")])
    comp1 = _comp("U1", "74HC595", [("1", "QA", "SIGNAL_CONFLICT")])
    comp2 = _comp("U2", "74HC595", [("1", "QB", "SIGNAL_CONFLICT")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "output"},
    )
    results = classify_netlist(ir, pin_specs={})
    r = next(x for x in results if x.net_name == "SIGNAL_CONFLICT")
    assert r.classification == CLASSIFICATION_WOULD_FAIL
    assert r.reason == REASON_GENUINE_MULTIDRIVER
    assert {d.refdes for d in r.drivers} == {"U1", "U2"}


def test_open_drain_veto_clears_to_clean():
    """AP22615A/SIC431AED shape: 2 pins pintype=output but both datasheet-flagged
    open_drain -> CLEAN, not WOULD_FAIL."""
    net = NetIR(name="CSIA_FLG", pins=[("U44", "3"), ("U45", "3")])
    comp1 = _comp("U44", "AP22615A", [("3", "FLG", "CSIA_FLG")])
    comp2 = _comp("U45", "AP22615A", [("3", "FLG", "CSIA_FLG")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U44", "3"): "output", ("U45", "3"): "output"},
    )
    pin_specs = {
        ("U44", "FLG"): _spec("AP22615A", "FLG", "3", open_drain=True),
        ("U45", "FLG"): _spec("AP22615A", "FLG", "3", open_drain=True),
    }
    results = classify_netlist(ir, pin_specs=pin_specs)
    r = next(x for x in results if x.net_name == "CSIA_FLG")
    assert r.classification == CLASSIFICATION_CLEAN
    assert r.reason == REASON_OPEN_DRAIN_VETO
    assert len(r.vetoed_pins) == 2


def test_tristate_pin_does_not_hide_two_outputs():
    """TODO-688 (R1): a tri_state pin is set aside and no longer silences the net:
    two CONFIRMED push-pull outputs (exact, non-open-drain specs) plus it -> WOULD_FAIL."""
    net = NetIR(name="SHARED_BUS", pins=[("U1", "1"), ("U2", "1"), ("U3", "1")])
    comp1 = _comp("U1", "IC1", [("1", "D0", "SHARED_BUS")])
    comp2 = _comp("U2", "IC2", [("1", "D0", "SHARED_BUS")])
    comp3 = _comp("U3", "IC3", [("1", "D0", "SHARED_BUS")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2, comp3], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"},
    )
    specs = {("U1", "D0"): _spec("IC1", "D0", "1"), ("U2", "D0"): _spec("IC2", "D0", "1")}
    results = classify_netlist(ir, pin_specs=specs)
    r = next(x for x in results if x.net_name == "SHARED_BUS")
    assert r.classification == CLASSIFICATION_WOULD_FAIL
    assert r.reason == REASON_GENUINE_MULTIDRIVER
    assert {d.refdes for d in r.drivers} == {"U1", "U2"}


def test_same_refdes_multipin_dedupes_to_one_driver():
    """N pins of the SAME refdes bonded on one net (e.g. multi-phase SW nodes)
    is one driver, not N -> CLEAN even though raw pin count is 2."""
    net = NetIR(name="SW_BONDED", pins=[("U1", "1"), ("U1", "2")])
    comp1 = _comp("U1", "DCDC1", [("1", "SW1", "SW_BONDED"), ("2", "SW2", "SW_BONDED")])
    ir = NetlistIR(
        source_file="t", components=[comp1], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U1", "2"): "output"},
    )
    results = classify_netlist(ir, pin_specs={})
    r = next(x for x in results if x.net_name == "SW_BONDED")
    assert r.classification == CLASSIFICATION_CLEAN
    assert r.reason == REASON_SAME_REFDES_DEDUP
    assert len(r.drivers) == 1


def test_power_net_skipped():
    net = NetIR(name="VCC_3V3", pins=[("U1", "1"), ("U2", "1")])
    comp1 = _comp("U1", "IC1", [("1", "VOUT", "VCC_3V3")])
    comp2 = _comp("U2", "IC2", [("1", "VOUT", "VCC_3V3")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "output"},
    )
    results = classify_netlist(ir, pin_specs={})
    r = next(x for x in results if x.net_name == "VCC_3V3")
    assert r.classification == CLASSIFICATION_SKIPPED_POWER_GROUND
    assert r.reason == REASON_POWER_GROUND


def test_ambiguous_pintype_crosses_threshold_is_unresolvable():
    """One definite output driver + one pin with unresolvable (no pintype, no
    pin_specs) pintype that COULD be a second driver -> UNRESOLVABLE, not a
    silent CLEAN or WOULD_FAIL."""
    net = NetIR(name="MAYBE_CONFLICT", pins=[("U1", "1"), ("U2", "1")])
    comp1 = _comp("U1", "IC1", [("1", "OUT", "MAYBE_CONFLICT")])
    comp2 = _comp("U2", "IC2", [("1", "UNK", "MAYBE_CONFLICT")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output"},  # U2 pin 1 has no pintype entry at all
    )
    results = classify_netlist(ir, pin_specs={})
    r = next(x for x in results if x.net_name == "MAYBE_CONFLICT")
    assert r.classification == CLASSIFICATION_UNRESOLVABLE


def test_single_driver_net_is_clean():
    net = NetIR(name="SIGNAL_A", pins=[("U1", "1"), ("U2", "1")])
    comp1 = _comp("U1", "IC1", [("1", "OUT", "SIGNAL_A")])
    comp2 = _comp("U2", "IC2", [("1", "IN", "SIGNAL_A")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "input"},
    )
    results = classify_netlist(ir, pin_specs={})
    r = next(x for x in results if x.net_name == "SIGNAL_A")
    assert r.classification == CLASSIFICATION_CLEAN


# ── step_08f VERDICT-MOVING emit path (M2 v1, cross-component, FAIL-only) ──────

def test_emit_cross_component_short_fails_with_evidence():
    """A 2-distinct-refdes push-pull short emits exactly one OUTPUT_CONFLICT FAIL
    whose evidence names both driver pins."""
    net = NetIR(name="SIGNAL_CONFLICT", pins=[("U1", "1"), ("U2", "1")])
    comp1 = _comp("U1", "74HC595", [("1", "QA", "SIGNAL_CONFLICT")])
    comp2 = _comp("U2", "74HC595", [("1", "QB", "SIGNAL_CONFLICT")])
    ir = NetlistIR(
        source_file="t", components=[comp1, comp2], nets=[net],
        power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "output"},
    )
    findings = check_output_conflicts(ir, pin_specs={})
    assert len(findings) == 1
    f = findings[0]
    assert f.net == "SIGNAL_CONFLICT"
    assert f.status == "FAIL"
    assert f.violation == VIOLATION_OUTPUT_CONFLICT
    assert f.severity == "critical"
    assert {d["refdes"] for d in f.drivers} == {"U1", "U2"}
    assert "U1.1" in f.evidence_label and "U2.1" in f.evidence_label


def test_emit_is_fail_only_excluded_nets_emit_nothing():
    """Every non-WOULD_FAIL net (open-drain veto, bidir skip, same-refdes dedup,
    power/ground, single driver) emits NO finding."""
    # open-drain veto
    net_od = NetIR(name="CSIA_FLG", pins=[("U44", "3"), ("U45", "3")])
    od1 = _comp("U44", "AP22615A", [("3", "FLG", "CSIA_FLG")])
    od2 = _comp("U45", "AP22615A", [("3", "FLG", "CSIA_FLG")])
    ir_od = NetlistIR(
        source_file="t", components=[od1, od2], nets=[net_od],
        power_nets=[], ground_nets=[],
        pintypes={("U44", "3"): "output", ("U45", "3"): "output"},
    )
    pin_specs = {
        ("U44", "FLG"): _spec("AP22615A", "FLG", "3", open_drain=True),
        ("U45", "FLG"): _spec("AP22615A", "FLG", "3", open_drain=True),
    }
    assert check_output_conflicts(ir_od, pin_specs) == []

    # tri_state present with two outputs -> TODO-688: now a finding (see
    # test_emit_tristate_pin_does_not_hide_two_outputs); skipped here is the
    # one-output case
    net_b = NetIR(name="SHARED_BUS", pins=[("U1", "1"), ("U2", "1"), ("U3", "1")])
    ir_b = NetlistIR(
        source_file="t",
        components=[_comp("U1", "IC1", [("1", "D0", "SHARED_BUS")]),
                    _comp("U2", "IC2", [("1", "D0", "SHARED_BUS")]),
                    _comp("U3", "IC3", [("1", "D0", "SHARED_BUS")])],
        nets=[net_b], power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "input", ("U3", "1"): "tri_state"},
    )
    assert check_output_conflicts(ir_b, pin_specs={}) == []

    # same-refdes (same-component v2 scope) -> no finding
    net_s = NetIR(name="SW_BONDED", pins=[("U1", "1"), ("U1", "2")])
    ir_s = NetlistIR(
        source_file="t",
        components=[_comp("U1", "DCDC1", [("1", "SW1", "SW_BONDED"), ("2", "SW2", "SW_BONDED")])],
        nets=[net_s], power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U1", "2"): "output"},
    )
    assert check_output_conflicts(ir_s, pin_specs={}) == []

    # power net -> skipped
    net_p = NetIR(name="VCC_3V3", pins=[("U1", "1"), ("U2", "1")])
    ir_p = NetlistIR(
        source_file="t",
        components=[_comp("U1", "IC1", [("1", "VOUT", "VCC_3V3")]),
                    _comp("U2", "IC2", [("1", "VOUT", "VCC_3V3")])],
        nets=[net_p], power_nets=[], ground_nets=[],
        pintypes={("U1", "1"): "output", ("U2", "1"): "output"},
    )
    assert check_output_conflicts(ir_p, pin_specs={}) == []


# ── TODO-688: excluded-type pins are set aside, not net-silencing ──────────────

def _net_ir(pins, pintypes):
    """pins: list of (refdes, pin_name); one pin per call-site refdes, pin_id '1'
    (a second pin on the same refdes gets the next id). Returns (ir, net_name)."""
    comps, net_pins, ids = {}, [], {}
    for refdes, pname in pins:
        ids[refdes] = ids.get(refdes, 0) + 1
        pid = str(ids[refdes])
        comps.setdefault(refdes, []).append((pid, pname, "N1"))
        net_pins.append((refdes, pid))
    ir = NetlistIR(
        source_file="t",
        components=[_comp(r, "IC_" + r, ps) for r, ps in comps.items()],
        nets=[NetIR(name="N1", pins=net_pins)],
        power_nets=[], ground_nets=[],
        pintypes=pintypes,
    )
    return ir


def _confirmed(*refs_pins):
    """pin_specs marking each (refdes, pin_name) pair a confirmed push-pull output."""
    it = iter(refs_pins)
    return {(r, n): _spec("IC_" + r, n, "1") for r, n in zip(it, it)}


def _classify_n1(ir, pin_specs=None):
    return next(x for x in classify_netlist(ir, pin_specs=pin_specs or {}) if x.net_name == "N1")


def test_two_outputs_plus_each_excluded_type_would_fail():
    for ex in ("bidirectional", "tri_state", "open_collector", "open_emitter"):
        ir = _net_ir(
            [("U1", "A"), ("U2", "B"), ("U3", "C")],
            {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): ex},
        )
        r = _classify_n1(ir, _confirmed("U1", "A", "U2", "B"))
        assert r.classification == CLASSIFICATION_WOULD_FAIL, ex
        assert {d.refdes for d in r.drivers} == {"U1", "U2"}, ex


def test_emit_tristate_pin_does_not_hide_two_outputs():
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"},
    )
    findings = check_output_conflicts(ir, pin_specs=_confirmed("U1", "A", "U2", "B"))
    assert len(findings) == 1
    assert findings[0].net == "N1"
    assert {d["refdes"] for d in findings[0].drivers} == {"U1", "U2"}


def test_one_output_plus_excluded_pin_is_skipped():
    for ex in ("bidirectional", "tri_state", "open_collector", "open_emitter"):
        ir = _net_ir([("U1", "A"), ("U3", "C")],
                     {("U1", "1"): "output", ("U3", "1"): ex})
        r = _classify_n1(ir)
        assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE, ex
        assert r.reason == REASON_BIDIR_TRISTATE_PRESENT, ex


def test_open_drain_output_plus_excluded_pin_is_skipped():
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "bidirectional"},
    )
    r = _classify_n1(ir, {("U2", "B"): _spec("IC_U2", "B", "1", open_drain=True)})
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT
    assert check_output_conflicts(ir, {("U2", "B"): _spec("IC_U2", "B", "1", open_drain=True)}) == []


def test_two_outputs_one_refdes_plus_open_collector_is_skipped():
    ir = _net_ir(
        [("U1", "A"), ("U1", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U1", "2"): "output", ("U3", "1"): "open_collector"},
    )
    r = _classify_n1(ir)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT


def test_unarbitrated_ambiguous_pin_plus_excluded_pin_is_skipped():
    """One output, one unspecified pin with no pin spec, one bidirectional pin: the
    ambiguous pin could have been a second driver, but the net stays SKIPPED."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "unspecified", ("U3", "1"): "bidirectional"},
    )
    r = _classify_n1(ir)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT


def test_two_kicad_outputs_no_spec_plus_bidirectional_is_skipped():
    """The vme-wren shape (IRPS5401 I2C CLK/DATA typed output, bidirectional SoC
    and connector pins, no confirming pin spec): KiCad output alone does not count
    on a net with an excluded-type pin -> SKIPPED, no finding."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C"), ("U4", "D")],
        {("U1", "1"): "output", ("U2", "1"): "output",
         ("U3", "1"): "bidirectional", ("U4", "1"): "bidirectional"},
    )
    r = _classify_n1(ir)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT
    assert check_output_conflicts(ir, pin_specs={}) == []


def test_one_confirmed_one_inexact_output_plus_tristate_is_skipped():
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"},
    )
    specs = {("U1", "A"): _spec("IC_U1", "A", "1"),
             ("U2", "B"): _spec("IC_U2", "B", "1", exact=False)}
    r = _classify_n1(ir, specs)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert check_output_conflicts(ir, specs) == []


def test_two_kicad_outputs_no_spec_no_excluded_pin_would_fail_as_at_base():
    ir = _net_ir([("U1", "A"), ("U2", "B")],
                 {("U1", "1"): "output", ("U2", "1"): "output"})
    r = _classify_n1(ir)
    assert r.classification == CLASSIFICATION_WOULD_FAIL
    assert {d.refdes for d in r.drivers} == {"U1", "U2"}


# ── TODO-688 Codex review follow-up (F1-F4): excluded-pin path test gaps ───────

def test_open_drain_vetoed_output_does_not_count_with_one_confirmed_driver():
    """F1: one confirmed output, one exact output spec marked open_drain, one
    bidirectional pin -> the veto matters (one confirmed driver left) -> SKIPPED."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "bidirectional"},
    )
    specs = {("U1", "A"): _spec("IC_U1", "A", "1"),
             ("U2", "B"): _spec("IC_U2", "B", "1", open_drain=True)}
    r = _classify_n1(ir, specs)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT
    assert check_output_conflicts(ir, specs) == []


def test_two_confirmed_outputs_on_one_refdes_plus_open_collector_is_skipped():
    """F2: two confirmed output pins on ONE refdes count as one driver -> SKIPPED."""
    ir = _net_ir(
        [("U1", "A"), ("U1", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U1", "2"): "output", ("U3", "1"): "open_collector"},
    )
    specs = _confirmed("U1", "A", "U1", "B")
    r = _classify_n1(ir, specs)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT
    assert check_output_conflicts(ir, specs) == []


def test_excluded_pin_never_counts_even_with_a_confirming_spec():
    """F3: the tri_state pin has an exact output spec; it is still set aside. One
    confirmed output plus one output with no spec -> SKIPPED."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"},
    )
    specs = _confirmed("U1", "A", "U3", "C")
    r = _classify_n1(ir, specs)
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT
    assert check_output_conflicts(ir, specs) == []


def test_kicad_unspecified_pin_with_confirmed_spec_counts_as_driver():
    """F4/M4: a KiCad-unspecified pin whose spec confirms push-pull is a driver."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "unspecified", ("U3", "1"): "tri_state"},
    )
    r = _classify_n1(ir, _confirmed("U1", "A", "U2", "B"))
    assert r.classification == CLASSIFICATION_WOULD_FAIL
    assert r.reason == REASON_GENUINE_MULTIDRIVER
    assert {d.refdes for d in r.drivers} == {"U1", "U2"}


def test_digital_output_and_power_output_specs_count_as_confirmed_drivers():
    """F4/M5: exact output + exact digital_output (and, separately, power_output)
    on distinct refdes, plus a tri_state pin -> WOULD_FAIL."""
    for spec_type in ("digital_output", "power_output"):
        ir = _net_ir(
            [("U1", "A"), ("U2", "B"), ("U3", "C")],
            {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"},
        )
        specs = {("U1", "A"): _spec("IC_U1", "A", "1", pin_type="output"),
                 ("U2", "B"): _spec("IC_U2", "B", "1", pin_type=spec_type)}
        r = _classify_n1(ir, specs)
        assert r.classification == CLASSIFICATION_WOULD_FAIL, spec_type
        assert {d.refdes for d in r.drivers} == {"U1", "U2"}, spec_type


def test_classify_net_ignores_pins_of_refdes_outside_component_set():
    """F4/M6: classify_net called directly; U2 is not in comp_refdes_set, so its
    confirmed spec never counts -> one confirmed driver -> SKIPPED."""
    net = NetIR(name="N1", pins=[("U1", "1"), ("U2", "1"), ("U3", "1")])
    pintypes = {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"}
    names = {("U1", "1"): "A", ("U2", "1"): "B", ("U3", "1"): "C"}
    specs = _confirmed("U1", "A", "U2", "B")
    from steps.m2_output_conflict import classify_net
    r = classify_net(net, {"U1", "U3"}, names, pintypes, specs, [], [])
    assert r.classification == CLASSIFICATION_SKIPPED_BIDIR_TRISTATE
    assert r.reason == REASON_BIDIR_TRISTATE_PRESENT


def test_emit_with_tristate_pin_names_real_pin_ids():
    """F4/M7: the finding carries the drivers' real pin ids, not only refdes."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "tri_state"},
    )
    findings = check_output_conflicts(ir, pin_specs=_confirmed("U1", "A", "U2", "B"))
    assert len(findings) == 1
    f = findings[0]
    assert {(d["refdes"], d["pin_id"]) for d in f.drivers} == {("U1", "1"), ("U2", "1")}
    assert "U1.1" in f.evidence_label and "U2.1" in f.evidence_label


def test_would_fail_on_excluded_net_keeps_vetoed_and_ambiguous_evidence():
    """F4/M9: two confirmed drivers, one excluded pin, one open-drain-vetoed output
    and one unresolved unspecified pin -> WOULD_FAIL; vetoed_pins and ambiguous_pins
    carry the vetoed and the unspecified pins."""
    ir = _net_ir(
        [("U1", "A"), ("U2", "B"), ("U3", "C"), ("U4", "D"), ("U5", "E")],
        {("U1", "1"): "output", ("U2", "1"): "output", ("U3", "1"): "bidirectional",
         ("U4", "1"): "output", ("U5", "1"): "unspecified"},
    )
    specs = _confirmed("U1", "A", "U2", "B")
    specs[("U4", "D")] = _spec("IC_U4", "D", "1", open_drain=True)
    r = _classify_n1(ir, specs)
    assert r.classification == CLASSIFICATION_WOULD_FAIL
    assert r.reason == REASON_GENUINE_MULTIDRIVER
    assert {d.refdes for d in r.drivers} == {"U1", "U2"}
    assert [(p.refdes, p.pin_id) for p in r.vetoed_pins] == [("U4", "1")]
    assert [(p.refdes, p.pin_id) for p in r.ambiguous_pins] == [("U5", "1")]


def test_emit_with_tristate_pin_names_distinct_nonconstant_pin_ids():
    """Codex F1 (TODO-691 review): drivers on pins 7 and 8, tri_state on pin 9. The
    finding carries those pin ids (a constant "1" would not pass) and the label names
    U1.7 and U2.8."""
    net = NetIR(name="N1", pins=[("U1", "7"), ("U2", "8"), ("U3", "9")])
    ir = NetlistIR(
        source_file="t",
        components=[_comp("U1", "IC_U1", [("7", "A", "N1")]),
                    _comp("U2", "IC_U2", [("8", "B", "N1")]),
                    _comp("U3", "IC_U3", [("9", "C", "N1")])],
        nets=[net], power_nets=[], ground_nets=[],
        pintypes={("U1", "7"): "output", ("U2", "8"): "output", ("U3", "9"): "tri_state"},
    )
    specs = {("U1", "A"): _spec("IC_U1", "A", "7"), ("U2", "B"): _spec("IC_U2", "B", "8")}
    findings = check_output_conflicts(ir, pin_specs=specs)
    assert len(findings) == 1
    f = findings[0]
    assert {(d["refdes"], d["pin_id"]) for d in f.drivers} == {("U1", "7"), ("U2", "8")}
    assert "U1.7" in f.evidence_label and "U2.8" in f.evidence_label
