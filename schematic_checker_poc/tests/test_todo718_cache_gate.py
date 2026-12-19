"""TODO-718 Phase 1: deterministic cache validation gate (steps/cache_gate.py).

Synthetic fixtures only; no shipped stem value is pinned here. Enforcement is
OFF in the shipped module; the enforcement-path tests force it on in-test.
"""
import copy
import hashlib
import json

import pytest

from steps import cache_gate as cg
from steps import step_05_validator as v5
from steps import step_03_resolver as r3
from steps.step_08_checker import CheckResult, SignalUnresolvableReason, _attach_expr_notes
from steps.step_08b_supply_checker import SupplyUnresolvableReason


def _power(name="VDD", smin=1.8, smax=3.6, sabs=4.0, amv=None, **kw):
    g = {"group_name": name, "pin_type": "power", "example_pins": ["1|VDD"],
         "supply_min": smin, "supply_max": smax, "supply_abs_max": sabs,
         "absolute_max_voltage": amv}
    g.update(kw)
    return g


def _sig(name="IN", vih=None, vil=None, amv=None, **kw):
    g = {"group_name": name, "pin_type": "digital_input", "example_pins": ["2|IN"],
         "VIH_min": vih, "VIL_max": vil, "absolute_max_voltage": amv}
    g.update(kw)
    return g


def _cache(*groups, pnc=True):
    d = {"pin_groups": list(groups)}
    if pnc:
        d["extraction_meta"] = {"pin_numbers_checked": {"packages": ["SOT-23"]}}
    return d


def _checks(findings, refusing=None):
    return [(f.check, f.field) for f in findings if refusing is None or f.refusing == refusing]


def test_enforce_is_on_in_phase_2():
    assert cg.ENFORCE is True


# ---------------------------------------------------------------- G1
def test_g1_vih_above_highest_supply_max_refuses():
    f = cg.evaluate(_cache(_power(smax=3.6), _sig(vih=4.0)))
    assert ("G1", "VIH_min") in _checks(f, True)


def test_g1_no_low_floor_sub_volt_thresholds_pass():
    for vih in (0.2, 0.7, 0.85, 0.97):
        f = cg.evaluate(_cache(_power(smax=3.6), _sig(vih=vih)))
        assert "G1" not in [c for c, _ in _checks(f)]


def test_g1_vil_at_or_above_vih_refuses():
    f = cg.evaluate(_cache(_power(), _sig(vih=1.07, vil=1.2)))
    assert ("G1", "VIH_min") in _checks(f, True)
    f = cg.evaluate(_cache(_power(), _sig(vih=1.0, vil=1.0)))
    assert ("G1", "VIH_min") in _checks(f, True)


def test_g1_vil_below_vih_passes():
    f = cg.evaluate(_cache(_power(), _sig(vih=0.85, vil=0.72)))
    assert "G1" not in [c for c, _ in _checks(f)]


def test_g1_ground_group_sets_no_ceiling():
    f = cg.evaluate(_cache(_power("GND", smin=0.0, smax=0.0, sabs=None), _sig(vih=2.0)))
    assert "G1" not in [c for c, _ in _checks(f)]


def test_g1_stem_with_no_numeric_supply_max_is_skipped():
    f = cg.evaluate(_cache(_power(smin=None, smax=None, sabs=None), _sig(vih=2.0)))
    assert "G1" not in [c for c, _ in _checks(f)]
    f = cg.evaluate(_cache(_sig(vih=2.0)))
    assert "G1" not in [c for c, _ in _checks(f)]


# ---------------------------------------------------------------- G2
def test_g2_supply_abs_max_below_supply_max_refuses():
    f = cg.evaluate(_cache(_power(smax=3.6, sabs=3.0)))
    assert ("G2", "supply_abs_max") in _checks(f, True)


def test_g2_absolute_max_voltage_below_supply_max_refuses():
    f = cg.evaluate(_cache(_power(smax=3.6, sabs=None, amv=3.0)))
    assert ("G2", "absolute_max_voltage") in _checks(f, True)


def test_g2_equality_passes():
    f = cg.evaluate(_cache(_power(smax=3.63, sabs=3.63, amv=3.63)))
    assert "G2" not in [c for c, _ in _checks(f)]


def test_g2_negative_rail_skipped():
    f = cg.evaluate(_cache(_power("V-", smin=-36.0, smax=-4.5, sabs=-40.0, amv=-40.0)))
    assert "G2" not in [c for c, _ in _checks(f)]


def test_g2_signal_abs_equal_to_supply_max_is_advisory():
    f = cg.evaluate(_cache(_power(smax=3.6), _sig(amv=3.6)))
    adv = [x for x in f if x.check == "G2_SIGNAL_ABS_EQ_SUPPLY"]
    assert len(adv) == 1 and adv[0].refusing is False
    f = cg.evaluate(_cache(_power(smax=3.6), _sig(amv=4.0)))
    assert not [x for x in f if x.check == "G2_SIGNAL_ABS_EQ_SUPPLY"]


# ---------------------------------------------------------------- G3a (extraction)
def test_g3a_balanced_parenthesised_span_constituents():
    q = "VIH Input high level voltage 0.41*(VDD-2)+1.3 V"
    for v in (0.41, 1.3, 2.0):
        assert cg.balanced_constituent(q, v) == "0.41*(VDD-2)+1.3"
    assert cg.balanced_constituent("VIH min 1.3 V", 1.3) is None
    # a value that also stands free on the line is not a constituent
    assert cg.balanced_constituent("VIH 1.3 V; 0.41*(VDD-2)+1.3", 1.3) is None


def test_g3a_runs_at_extraction_not_load():
    g = _sig(vih=0.41, citations={"VIH_min": {"quote": "VIH 0.41*(VDD-2)+1.3 V"}})
    ext = cg.evaluate(_cache(_power(), g), seam="extraction")
    assert ("G3a", "VIH_min") in _checks(ext, True)
    load = cg.evaluate(_cache(_power(), g), seam="load")
    assert ("G3a", "VIH_min") not in _checks(load)


# ---------------------------------------------------------------- G3b (load)
def test_g3b_coefficient_form_refuses_sub_volt_bare_value():
    for q in ("VOL 0.1*VDDIO V", "VIH 0.7 VDD", "VIH 0.7VDD", "VIL 0.3 x VCC",
              "VOH VCC-0.4", "VIH 0.41*(VDD-2)+1.3"):
        g = _sig(vih=0.7, citations={"VIH_min": {"quote": q}})
        assert cg.rail_coefficient_form(q) is not None, q
        f = cg.evaluate(_cache(_power(), g))
        assert ("G3b", "VIH_min") in _checks(f, True), q


def test_g3b_condition_text_does_not_trip():
    q = "VIH Input high voltage 0.7 V 4.5V < VDD <= 5.5V"
    assert cg.rail_coefficient_form(q) is None
    g = _sig(vih=0.7, citations={"VIH_min": {"quote": q}})
    assert "G3b" not in [c for c, _ in _checks(cg.evaluate(_cache(_power(), g)))]


def test_g3b_vss_is_not_a_rail():
    assert cg.rail_coefficient_form("VIL VSS — 0.8V V") is None


def test_g3b_value_of_one_volt_or_more_not_checked():
    g = _sig(vih=2.0, citations={"VIH_min": {"quote": "VIH 2.0 V 0.7*VDD"}})
    assert "G3b" not in [c for c, _ in _checks(cg.evaluate(_cache(_power(), g)))]


# ---------------------------------------------------------------- Q
def test_q_value_not_in_quote_refuses():
    g = _sig(vih=0.6, citations={"VIH_min": {"quote": "VIH 0.7 V"}})
    assert ("Q", "VIH_min") in _checks(cg.evaluate(_cache(_power(), g)), True)


def test_q_value_in_quote_passes_and_mv_normalised():
    for q in ("VIH 0.6 V", "VIH 600 mV", "VIH 600mV", "VI -0.5 to 0.6 V"):
        g = _sig(vih=0.6, citations={"VIH_min": {"quote": q}})
        assert ("Q", "VIH_min") not in _checks(cg.evaluate(_cache(_power(), g))), q
    assert cg.value_in_quote("D.C.6V max", 6.0)
    assert cg.value_in_quote("VT+ 1.65 V .79 1.16", 0.79)


def test_q_missing_quote_is_advisory():
    g = _sig(vih=0.6, amv=3.6, citations={"absolute_max_voltage": {"quote": "VI 3.6 V"}})
    f = cg.evaluate(_cache(_power(smax=5.0, citations={"supply_max": {"quote": "5.0"}}), g))
    adv = [x for x in f if x.check == "Q_NO_QUOTE" and x.field == "VIH_min"]
    assert len(adv) == 1 and adv[0].refusing is False


# ---- narrowed Q (resume ruling R2)
def _q(v, q, field="supply_min", **pw):
    g = _power(citations={field: {"quote": q}}, **pw)
    g[field] = v
    return cg.evaluate(_cache(g))


def _qf(findings, field="supply_min"):
    return [(x.check, x.refusing) for x in findings if x.field == field and x.check.startswith("Q")]


# Pre-fix content of 5272_ams1117-3.3 at a16c591^ (power group), as a fixture, not the live cache.
AMS1117_PREFIX = {"group_name": "Input Supply Voltage (VIN)", "pin_type": "power",
                  "example_pins": ["3|VIN"], "supply_min": 2.0, "supply_max": 12.0,
                  "supply_abs_max": 18.0, "absolute_max_voltage": None,
                  "citations": {"supply_min": {"quote": "Inputvoltage VIN 12 V", "page": 3,
                                               "section": None, "match": "verbatim"}}}


def test_q_ams1117_contradiction_still_refuses():
    f = cg.evaluate(_cache(copy.deepcopy(AMS1117_PREFIX)))
    assert ("Q", True) in _qf(f)


def test_q_no_volts_number_is_advisory():
    assert _qf(_q(4.75, "VCC supply voltage range for recommended operating conditions")) == [("Q_NO_NUMBER", False)]
    assert _qf(_q(7.0, "VDD ......")) == [("Q_NO_NUMBER", False)]


def test_q_number_in_another_unit_only_is_no_number():
    assert _qf(_q(3.0, "IQ 10 mA at 25 °C")) == [("Q_NO_NUMBER", False)]


def test_q_derived_rail_offset_at_stem_supply():
    f = _q(6.0, "VI -0.5 VDD +0.5 V", field="absolute_max_voltage", smin=1.8, smax=5.5)
    assert _qf(f, "absolute_max_voltage") == [("Q_DERIVED", False)]


def test_q_derived_rail_coefficient_at_quoted_nominal():
    f = _q(2.31, "VIH 0.7*VDD, VDD = 3.3 V", field="supply_min", smin=1.0, smax=1.2)
    assert _qf(f) == [("Q_DERIVED", False)]


def test_q_derived_paren_rail_form():
    v, how = cg.q_verdict("0.5*(VDD-1.0) V", 2.0, [5.0])
    assert v == "derived" and "5 V" in how


def test_q_derived_percent_tolerance_both_sides():
    assert _qf(_q(2.97, "VCC= +3.3V ±10%")) == [("Q_DERIVED", False)]
    f = _q(3.63, "VCC= +3.3V ±10%", field="supply_max")
    assert _qf(f, "supply_max") == [("Q_DERIVED", False)]


def test_q_minus_x_for_stated_plus_minus_x():
    assert cg.q_verdict("supply ±18 V", -18.0)[0] in ("in", "derived")


def test_q_two_x_span_for_stated_plus_minus_x():
    v, how = cg.q_verdict("Dual supply ±18 V", 36.0)
    assert v == "derived" and "2X" in how


def test_q_tolerance_half_percent_or_ten_mv():
    assert cg.q_verdict("VDD 3.3 V", 3.305)[0] == "in"
    assert cg.q_verdict("VDD 3.3 V", 3.33)[0] == "contradicts"
    assert cg.q_verdict("VDD 0.5 V", 0.509)[0] == "in"


def test_q_footnote_marker_is_not_a_number():
    assert cg.q_verdict("Input voltage pin(2)", 2.0)[0] == "no_number"


def test_q_alts_narrowed_too():
    g = _sig(vih=None, VIH_min_alts=[{"value": 2.97}],
             citations={"VIH_min_alts[0]": {"quote": "VCC= +3.3V ±10%"}})
    f = cg.evaluate(_cache(_power(), g))
    assert [(x.check, x.refusing) for x in f if x.field == "VIH_min_alts[0]"] == [("ALTS:Q_DERIVED", False)]


def test_q_extraction_seam_same_verdicts():
    f = cg.gate_extracted(_cache(copy.deepcopy(AMS1117_PREFIX)), "ams", enforce=True)
    assert ("Q", True) in _qf(f)
    raw = _cache(_power(citations={"supply_min": {"quote": "VCC= +3.3V ±10%"}}, smin=2.97))
    cg.gate_extracted(raw, "x", enforce=True)
    assert raw["pin_groups"][0]["supply_min"] == 2.97


def test_stem_without_citations_is_one_advisory():
    f = cg.evaluate(_cache(_power(), _sig(vih=0.3)))
    assert [x.check for x in f if x.check == "NO_CITATIONS"] == ["NO_CITATIONS"]
    assert not [x for x in f if x.check in ("G3b", "Q", "Q_NO_QUOTE")]


# ---------------------------------------------------------------- ALTS
def test_alts_entries_run_g3b_and_q():
    g = _sig(VIH_min_alts=[{"value": 0.3}, {"value": 1.5}, {"value": 2.16}],
             citations={"VIH_min_alts[0]": {"quote": "VIH 0.3VDD"},
                        "VIH_min_alts[1]": {"quote": "VT+ 3 V 1.5 1.87"},
                        "VIH_min_alts[2]": {"quote": "VT+ 4.5 V 2.74"}})
    f = _checks(cg.evaluate(_cache(_power(), g)), True)
    assert ("ALTS:G3b", "VIH_min_alts[0]") in f
    assert ("ALTS:Q", "VIH_min_alts[2]") in f
    assert not [c for c in f if c[1] == "VIH_min_alts[1]"]


def test_alts_g3a_at_extraction():
    g = _sig(VIH_min_alts=[{"value": 0.41}],
             citations={"VIH_min_alts[0]": {"quote": "VIH 0.41*(VDD-2)+1.3"}})
    f = _checks(cg.evaluate(_cache(_power(), g), seam="extraction"), True)
    assert ("ALTS:G3a", "VIH_min_alts[0]") in f


def test_alts_rule_a_on_model_input():
    doc = "Electrical characteristics\nVIH Input high voltage 0.7*VDD V\nVIL 0.3 V\n"
    g = _sig(VIH_min_alts=[{"value": 0.7}],
             citations={"VIH_min_alts[0]": {"quote": "VIH Input high voltage 0.7*VDD V"}})
    f = _checks(cg.evaluate(_cache(_power(), g), seam="extraction", doc_text=doc), True)
    assert ("ALTS:a", "VIH_min_alts[0]") in f
    g = _sig(VIH_min_alts=[{"value": 0.3}],
             citations={"VIH_min_alts[0]": {"quote": "VIL 0.3 V"}})
    f = _checks(cg.evaluate(_cache(_power(), g), seam="extraction", doc_text=doc), True)
    assert ("ALTS:a", "VIH_min_alts[0]") not in f


# ---------------------------------------------------------------- advisories
def test_placeholder_pins_advisory():
    f = cg.evaluate(_cache(_sig(example_pins=["?|A", "?|B", "3|C"])))
    adv = [x for x in f if x.check == "PIN_PLACEHOLDER"]
    assert len(adv) == 1 and adv[0].value == 2 and not adv[0].refusing
    f = cg.evaluate(_cache(_sig(example_pins=["?|A"], example_pins_by_package={"SOT-23": ["1|A"]})))
    assert not [x for x in f if x.check == "PIN_PLACEHOLDER"]


def test_pin_number_coverage_advisory():
    f = cg.evaluate(_cache(_sig(), pnc=False))
    assert [x.refusing for x in f if x.check == "PIN_NUMBERS_UNCHECKED"] == [False]
    f = cg.evaluate(_cache(_sig()))
    assert not [x for x in f if x.check == "PIN_NUMBERS_UNCHECKED"]


def test_other_package_advisory():
    g = _sig(example_pins_by_package={"SOT-23": ["1|A"], "QFN-16": ["5|A"]})
    f = cg.evaluate(_cache(g))
    adv = [x for x in f if x.check == "PIN_OTHER_PACKAGE"]
    assert [x.value for x in adv] == ["QFN-16"] and not adv[0].refusing


# ---------------------------------------------------------------- off: log only, no mutation
def test_gate_loaded_off_does_not_mutate():
    c = _cache(_power(smax=3.6, sabs=3.0), _sig(vih=4.0))
    before = copy.deepcopy(c)
    f = cg.gate_loaded(c, "widget", enforce=False)
    assert [x for x in f if x.refusing]
    assert c == before


def test_gate_extracted_off_does_not_mutate():
    c = _cache(_power(), _sig(vih=0.41, citations={"VIH_min": {"quote": "0.41*(VDD-2)+1.3"}}))
    before = copy.deepcopy(c)
    cg.gate_extracted(c, "widget", "0.41*(VDD-2)+1.3", enforce=False)
    assert c == before


def test_load_path_adds_no_write_and_keeps_body_sha(tmp_path, monkeypatch):
    monkeypatch.setattr(cg, "ENFORCE", False)
    stem = "widget_718"
    cache = _cache(_power(smax=3.6, sabs=3.0), _sig(vih=4.0))
    cache["provenance"] = {"source_hash": "x" * 64}
    p = tmp_path / stem / "auto" / f"{stem}_pin_groups.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(cache))
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    listing = sorted(x.name for x in p.parent.iterdir())
    got, outcome = r3._load_pin_groups_from_root(tmp_path, stem, None)
    assert outcome == "ok"
    assert hashlib.sha256(p.read_bytes()).hexdigest() == sha
    assert sorted(x.name for x in p.parent.iterdir()) == listing
    assert got["cache_body_sha256"] == sha
    assert all(cg.REFUSED_KEY not in g for g in got["pin_groups"])


# ---------------------------------------------------------------- enforcement path (forced on in-test)
def test_enforced_load_marks_refused_fields(monkeypatch):
    monkeypatch.setattr(cg, "ENFORCE", True)
    c = _cache(_power(smax=3.6, sabs=3.0), _sig(vih=4.0))
    cg.gate_loaded(c, "widget")
    assert "supply_abs_max" in c["pin_groups"][0][cg.REFUSED_KEY]
    assert cg.refused_reason(c["pin_groups"][1], "VIH_min").startswith("G1:")


def test_enforced_signal_field_serves_as_unresolved():
    c = _cache(_power(smax=3.6), _sig(vih=4.0, amv=5.0))
    cg.gate_loaded(c, "widget", enforce=True)
    g = c["pin_groups"][1]
    spec = v5.validate(part_number="W", pin_name="IN", pin_id="2", VIH_max=None,
                       VIH_min=g["VIH_min"], absolute_max_voltage=g["absolute_max_voltage"],
                       pin_type="digital_input", source_snippet="",
                       gate_refused=g.get(cg.REFUSED_KEY))
    assert spec.VIH_min is None
    assert spec.absolute_max_voltage == 5.0
    assert any(v5.CACHE_GATE_REJECTED in n for n in spec.expr_notes)
    val, note = v5.resolve_field("VIH_min", 4.0, refused="G1: x")
    assert val is None and "CACHE_GATE_REJECTED" in note


def test_unenforced_validate_is_unchanged():
    g = _sig(vih=4.0, amv=5.0)
    spec = v5.validate(part_number="W", pin_name="IN", pin_id="2", VIH_max=None,
                       VIH_min=4.0, absolute_max_voltage=5.0, pin_type="digital_input",
                       source_snippet="", gate_refused=g.get(cg.REFUSED_KEY))
    assert spec.VIH_min == 4.0 and spec.expr_notes == []


def test_enforced_supply_group_refused_with_gate_reason():
    c = _cache(_power(smax=3.6, sabs=None, amv=3.0))
    assert v5.validate_supply_group(c["pin_groups"][0]).ok
    cg.gate_loaded(c, "widget", enforce=True)
    res = v5.validate_supply_group(c["pin_groups"][0])
    assert not res.ok and res.reason == "cache_gate_rejected"
    assert SupplyUnresolvableReason.CACHE_GATE_REJECTED.value == "CACHE_GATE_REJECTED"


def test_enforced_signal_row_names_cache_gate_rejected():
    spec = v5.validate(part_number="W", pin_name="IN", pin_id="2", VIH_max=None,
                       VIH_min=4.0, absolute_max_voltage=None, pin_type="digital_input",
                       source_snippet="", gate_refused={"VIH_min": "G1: x"})
    row = CheckResult(net_name="N", status="UNRESOLVABLE", driver_refdes="U1", driver_voltage=3.3,
                      driver_voltage_source="x", receiver_refdes="U2", receiver_pin_name="IN",
                      receiver_VIH_max=None, receiver_abs_max=None, receiver_confidence="low",
                      driver_confidence="low", combined_confidence="low", evidence_label="e",
                      unresolvable_reason=SignalUnresolvableReason.RECEIVER_SPECS_NOT_EXTRACTED)
    _attach_expr_notes(row, spec)
    assert row.unresolvable_reason is SignalUnresolvableReason.CACHE_GATE_REJECTED


def test_enforced_extraction_nulls_refused_values():
    g = _sig(vih=0.41, VIL_max_alts=[{"value": 0.3}],
             citations={"VIH_min": {"quote": "VIH 0.41*(VDD-2)+1.3"},
                        "VIL_max_alts[0]": {"quote": "VIL 0.3VDD"}})
    c = _cache(_power(), g)
    cg.gate_extracted(c, "widget", None, enforce=True)
    assert c["pin_groups"][1]["VIH_min"] is None
    assert c["pin_groups"][1]["VIL_max_alts"][0]["value"] is None
