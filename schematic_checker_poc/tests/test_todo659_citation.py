"""TODO-659 — optional per-row datasheet citation on signal and supply rows.

The citation is {page, section, quote} taken from the resolved group's
`citations.<key>`; it is verdict-inert and only present on PASS/WARN/FAIL rows.
"""
import json
import sys
from pathlib import Path

import jsonschema
import pytest

POC = Path(__file__).resolve().parent.parent
REPO = POC.parent
sys.path.insert(0, str(POC))

from steps import step_08b_supply_checker as sc  # noqa: E402
from steps.step_02_parser import ComponentIR, NetIR, NetlistIR, PinIR  # noqa: E402
from steps.step_05_validator import ValidatedPinSpec, citation_for, validate  # noqa: E402
from steps.step_08_checker import run  # noqa: E402
from steps.step_10_report import build_report  # noqa: E402

SCHEMA = json.loads((REPO / "docs" / "report_schema.json").read_text())
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def _c(page=4, section="5.1 Absolute Maximum Ratings", quote="q", match="verbatim", **extra):
    return {"quote": quote, "page": page, "section": section, "match": match, **extra}


# ── citation_for (R3–R5) ───────────────────────────────────────────────────────

def test_helper_verbatim_entry_keeps_all_three():
    assert citation_for({"VIH_min": _c()}, "VIH_min") == {
        "page": 4, "section": "5.1 Absolute Maximum Ratings", "quote": "q"}


def test_helper_missing_entry_and_missing_object():
    assert citation_for({"VIH_max": _c()}, "VIH_min") is None
    assert citation_for({}, "VIH_min") is None
    assert citation_for(None, "VIH_min") is None


def test_helper_nulled_entry_has_no_citation():
    assert citation_for({"VIH_min": _c(status="nulled:foreign", rejected_value=2.0)},
                        "VIH_min") is None


@pytest.mark.parametrize("match", ["partial", "foreign"])
def test_helper_partial_foreign_nulls_quote_keeps_page_section(match):
    got = citation_for({"VIH_min": _c(match=match)}, "VIH_min")
    assert got == {"page": 4, "section": "5.1 Absolute Maximum Ratings", "quote": None}


def test_helper_null_page_with_section_is_emitted():
    got = citation_for({"VIH_min": _c(page=None, match="no-quote", quote=None)}, "VIH_min")
    assert got == {"page": None, "section": "5.1 Absolute Maximum Ratings", "quote": None}


def test_helper_page_only_is_emitted_and_both_null_is_not():
    assert citation_for({"VIH_min": _c(section=None)}, "VIH_min") == {
        "page": 4, "section": None, "quote": "q"}
    assert citation_for({"VIH_min": _c(page=None, section=None)}, "VIH_min") is None


def test_helper_expr_key_is_used_only_when_asked():
    cits = {"VIH_min": _c(page=1), "VIH_min_expr": _c(page=9)}
    assert citation_for(cits, "VIH_min")["page"] == 1
    assert citation_for(cits, "VIH_min", True)["page"] == 9
    assert citation_for({"VIH_min": _c()}, "VIH_min", True) is None


# ── signal rows ────────────────────────────────────────────────────────────────

def _ic(refdes, part, sig_pins, vcc_net):
    pins = [PinIR(pin_id=str(i + 1), pin_name=n, net=net) for i, (n, net) in enumerate(sig_pins)]
    pins.append(PinIR(pin_id=str(len(pins) + 1), pin_name="VCC", net=vcc_net))
    return ComponentIR(refdes=refdes, part_number=part, value="", pins=pins)


def _signal(spec_kw, driver_v_net, cits, expr_fields=frozenset()):
    drv = _ic("U1", "DRV", [("PA0", "SIG")], driver_v_net)
    rcv = _ic("U2", "RCV", [("IN", "SIG")], "VCC_3V3")
    comps = [drv, rcv]
    nets: dict = {}
    for c in comps:
        for p in c.pins:
            nets.setdefault(p.net, []).append((c.refdes, p.pin_id))
    ir = NetlistIR(source_file="t", components=comps,
                   nets=[NetIR(name=n, pins=ps) for n, ps in nets.items()],
                   power_nets=[n for n in nets if n.startswith("VCC_")], ground_nets=[])
    spec = ValidatedPinSpec(
        part_number="RCV", pin_name="IN", pin_id="1", VIH_max=None,
        VIH_min=spec_kw.get("VIH_min"), absolute_max_voltage=spec_kw.get("abs_max"),
        pin_type="input", source_snippet="snippet", signal_score=75, confidence="high",
        is_verified=True, pin_type_exact=spec_kw.get("exact", True),
        citations=cits, expr_fields=expr_fields)
    drv_spec = ValidatedPinSpec(
        part_number="DRV", pin_name="PA0", pin_id="1", VIH_max=None, VIH_min=None,
        absolute_max_voltage=None, pin_type="output", source_snippet="snippet",
        signal_score=75, confidence="high", is_verified=True, pin_type_exact=True)
    rows = run(ir, {("U2", "IN"): spec, ("U1", "PA0"): drv_spec}, {"VCC_3V3": 3.3, "VCC_5V": 5.0, "VCC_3V0": 3.0})
    return rows[0]


CITS = {"absolute_max_voltage": _c(page=7, section="Abs Max"),
        "VIH_min": _c(page=8, section="DC Char"),
        "absolute_max_voltage_expr": _c(page=70, section="Abs Max expr")}


def test_signal_fail_cites_absolute_max():
    r = _signal({"abs_max": 3.6, "VIH_min": 2.0}, "VCC_5V", CITS)
    assert r.status == "FAIL" and r.citation["page"] == 7


def test_signal_warn_near_abs_max_cites_absolute_max():
    r = _signal({"abs_max": 3.4, "VIH_min": 2.0}, "VCC_3V3", CITS)
    assert r.status == "WARN" and r.citation["page"] == 7


def test_signal_warn_below_threshold_cites_vih_min():
    r = _signal({"abs_max": 6.0, "VIH_min": 3.2}, "VCC_3V0", CITS)
    assert r.status == "WARN" and r.citation["page"] == 8


def test_signal_pass_cites_absolute_max():
    r = _signal({"abs_max": 6.0, "VIH_min": 2.0}, "VCC_3V3", CITS)
    assert r.status == "PASS" and r.citation["page"] == 7


def test_signal_expr_key_when_value_came_from_expr():
    r = _signal({"abs_max": 6.0}, "VCC_3V3", CITS, frozenset({"absolute_max_voltage"}))
    assert r.citation["page"] == 70


def test_signal_missing_or_nulled_entry_gives_none():
    assert _signal({"abs_max": 6.0}, "VCC_3V3", {}).citation is None
    nulled = {"absolute_max_voltage": _c(status="nulled:foreign")}
    assert _signal({"abs_max": 6.0}, "VCC_3V3", nulled).citation is None


def test_signal_partial_quote_nulled():
    cits = {"absolute_max_voltage": _c(match="partial", quote="stitched")}
    r = _signal({"abs_max": 6.0}, "VCC_3V3", cits)
    assert r.citation == {"page": 4, "section": "5.1 Absolute Maximum Ratings", "quote": None}


def test_signal_default_group_pass_is_cited_but_unresolvable_downgrade_is_not():
    # R6: a fallback-group PASS is cited like any other.
    r = _signal({"abs_max": 6.0, "exact": False}, "VCC_3V3", CITS)
    assert r.status == "PASS" and r.citation["page"] == 7
    # A would-be FAIL from a fallback group is downgraded to UNRESOLVABLE: no citation.
    r = _signal({"abs_max": 3.6, "exact": False}, "VCC_5V", CITS)
    assert r.status == "UNRESOLVABLE" and r.citation is None


def test_signal_unresolvable_no_specs_has_no_citation():
    r = _signal({}, "VCC_3V3", CITS)
    assert r.status == "UNRESOLVABLE" and r.citation is None


def test_validate_leaves_citations_empty_by_default():
    s = validate("P", "IN", "1", None, 6.0, "input", "snip", 2.0)
    assert s.citations == {} and s.expr_fields == frozenset()


# ── supply rows ────────────────────────────────────────────────────────────────

def _supply(lo, hi, amax, volts, cits, prov=None):
    comp = ComponentIR(refdes="U1", part_number="PX", value="PX",
                       pins=[PinIR(pin_id="1", pin_name="VCC", net="+V")])
    grp = {"group_name": "VCC", "pin_type": "power", "example_pins": ["VCC"],
           "supply_rail_name": "VCC", "supply_min": lo, "supply_max": hi,
           "supply_abs_max": amax}
    if cits is not None:
        grp["citations"] = cits
    return sc.check_component_supplies(
        [comp], {"PX": {"pin_groups": [grp]}}, {"+V": volts}, derived_provenance=prov)[0]


SC = {"supply_min": _c(page=1, section="min"), "supply_max": _c(page=2, section="max"),
      "supply_abs_max": _c(page=3, section="abs")}


def test_supply_fail_over_abs_max_cites_supply_abs_max():
    r = _supply(2.7, 3.6, 4.0, 4.5, SC)
    assert r.status == "FAIL" and r.citation["page"] == 3


def test_supply_fail_over_rated_max_cites_supply_max():
    r = _supply(2.7, 3.6, 6.0, 4.5, SC)
    assert r.status == "FAIL" and r.citation["page"] == 2


def test_supply_warn_near_abs_max_cites_supply_abs_max():
    r = _supply(2.7, 5.9, 6.0, 5.8, SC)
    assert r.status == "WARN" and r.citation["page"] == 3


def test_supply_warn_under_minimum_cites_supply_min():
    r = _supply(3.135, 3.465, 4.0, 3.0, SC)
    assert r.status == "WARN" and r.citation["page"] == 1


def test_supply_pass_cites_supply_max_else_abs_max():
    assert _supply(2.7, 3.6, 4.0, 3.3, SC).citation["page"] == 2
    r = _supply(None, None, 6.0, 3.3, SC)
    assert r.status == "PASS" and r.citation["page"] == 3


def test_supply_missing_object_or_entry_gives_none():
    assert _supply(2.7, 3.6, 4.0, 3.3, None).citation is None
    assert _supply(2.7, 3.6, 4.0, 3.3, {"supply_min": SC["supply_min"]}).citation is None


def test_supply_bridge_warn_keeps_the_pass_key():
    prov = {"+V": {"confidence": "medium", "rail": "+3V3", "voltage": 3.3,
                   "bridge": "D1", "bridge_type": "diode"}}
    r = _supply(2.7, 3.6, 4.0, 3.3, SC, prov)
    assert r.status == "WARN" and r.citation["page"] == 2


def test_supply_unresolvable_has_no_citation():
    r = _supply(2.7, 3.6, 4.0, None, SC)
    assert r.status == "UNRESOLVABLE" and r.citation is None


# ── report ─────────────────────────────────────────────────────────────────────

def test_report_writes_citation_only_on_pass_warn_fail_and_validates(tmp_path):
    ok = _supply(2.7, 3.6, 4.0, 3.3, SC)
    unres = _supply(2.7, 3.6, 4.0, None, SC)
    relabelled = _supply(2.7, 3.6, 4.0, 3.3, SC)
    relabelled.status = "UNRESOLVABLE"          # e.g. the MERGED_REFDES relabel
    sig = _signal({"abs_max": 6.0}, "VCC_3V3", CITS)
    comps = [ComponentIR(refdes="U1", part_number="PX", value="PX", pins=[]),
             ComponentIR(refdes="U2", part_number="RCV", value="", pins=[])]
    rep = build_report(
        source_netlist="t.net", results=[sig], confirmed_voltages={},
        extraction_metadata={}, output_path=str(tmp_path / "r.json"), components=comps,
        supply_results=[ok, unres, relabelled], structural_results=[],
        peripheral_results=[], pullup_results=[], output_conflict_results=[],
        pullup_presence_results=[], rail_candidates=[], not_checked_parts=[])
    assert rep["results"][0]["citation"] == {"page": 7, "section": "Abs Max", "quote": "q"}
    s = rep["power_supply_results"]
    assert s[0]["citation"]["page"] == 2
    assert "citation" not in s[1] and "citation" not in s[2]
    assert not list(VALIDATOR.iter_errors(rep))


def test_schema_rejects_a_citation_missing_a_key(tmp_path):
    ok = _supply(2.7, 3.6, 4.0, 3.3, SC)
    comps = [ComponentIR(refdes="U1", part_number="PX", value="PX", pins=[])]
    rep = build_report(
        source_netlist="t.net", results=[], confirmed_voltages={}, extraction_metadata={},
        output_path=str(tmp_path / "r.json"), components=comps, supply_results=[ok],
        structural_results=[], peripheral_results=[], pullup_results=[],
        output_conflict_results=[], pullup_presence_results=[], rail_candidates=[],
        not_checked_parts=[])
    del rep["power_supply_results"][0]["citation"]["quote"]
    assert list(VALIDATOR.iter_errors(rep))
