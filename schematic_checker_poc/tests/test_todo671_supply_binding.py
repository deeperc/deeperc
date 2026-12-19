"""TODO-671 (rulings 2026-12-05): supply check binds listing groups, rated max first,
non-finite values rejected. Synthetic in-memory groups and nets only; no cache, no network.

D1  a pin the groups LIST (example_pins) is compared only against those groups, any-of;
    the listing precedes the rail-name pass; a pin no group lists keeps the old pick.
D2  above rated max is FAIL before the near-abs-max WARN; severity never falls as the
    voltage rises; evaluate_supply_interval agrees with evaluate_supply.
D3  a non-finite rail voltage (rail map or step-07 prompt) is "not confirmed"; a group with a
    non-finite bound is rejected by the step-05 validator.
"""
import json
import math
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from steps import rail_map as rail_map_mod
from steps.step_02_parser import ComponentIR, PinIR
from steps.step_05_validator import validate_supply_group
from steps.step_07_confirm import confirm_voltages
from steps.step_08b_supply_checker import (
    PowerPathResult,
    SupplyUnresolvableReason,
    check_component_supplies,
    evaluate_supply,
    evaluate_supply_interval,
)

REPO = Path(__file__).resolve().parents[2]


def _grp(name, lo, hi, ab, pins, rail=None):
    return {"group_name": name, "pin_type": "power", "example_pins": pins,
            "supply_min": lo, "supply_max": hi, "supply_abs_max": ab,
            "supply_rail_name": rail, "abs_max_source": "Absolute Maximum Ratings"}


def _comp():
    return ComponentIR(refdes="U1", part_number="XPART", value="XPART", pins=[
        PinIR(pin_id="1", pin_name="VDD", net="RAIL"),
        PinIR(pin_id="2", pin_name="GND", net="GND"),
    ])


def _run(groups, volts, comp=None):
    comp = comp or _comp()
    return check_component_supplies([comp], {comp.part_number: {"pin_groups": groups}}, volts, {})


def _one(groups, volts):
    res = _run(groups, volts)
    assert len(res) == 1
    return res[0]


# ── D1 ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("low_first", [True, False])
def test_d1_pin_listed_only_in_1v8_group_fails_on_3v3(low_first):
    g18 = _grp("VDD 1.8", 1.65, 1.95, 2.2, ["VDD"], "VDD18")
    g33 = _grp("VDD 3.3", 3.0, 3.6, 4.1, ["VCCIO"], "VDD33")
    r = _one([g18, g33] if low_first else [g33, g18], {"RAIL": 3.3})
    assert (r.rated_min, r.rated_max) == (1.65, 1.95)
    assert r.status == "FAIL"


@pytest.mark.parametrize("low_first", [True, False])
def test_d1_pin_listed_in_both_groups_passes_on_3v3(low_first):
    g18 = _grp("VDD 1.8", 1.65, 1.95, 2.2, ["VDD"], "VDD18")
    g33 = _grp("VDD 3.3", 3.0, 3.6, 4.1, ["VDD"], "VDD33")
    r = _one([g18, g33] if low_first else [g33, g18], {"RAIL": 3.3})
    assert (r.rated_min, r.rated_max, r.status) == (3.0, 3.6, "PASS")


@pytest.mark.parametrize("low_first", [True, False])
def test_d1_group_named_like_pin_that_does_not_list_it_does_not_rescue(low_first):
    g18 = _grp("VDD 1.8", 1.65, 1.95, 2.2, ["VDD"], "VDD18")
    named = _grp("VDD 3.3", 3.0, 3.6, 4.1, ["VCCIO"], "VDD")   # rail name == pin name, not listed
    r = _one([g18, named] if low_first else [named, g18], {"RAIL": 3.3})
    assert (r.rated_min, r.rated_max) == (1.65, 1.95)
    assert r.status == "FAIL"


@pytest.mark.parametrize("low_first", [True, False])
def test_d1_pin_no_group_lists_selected_as_today(low_first):
    g18 = _grp("VDD 1.8", 1.65, 1.95, 2.2, [], "VDD")
    g33 = _grp("VDD 3.3", 3.0, 3.6, 4.1, [], "VDD")
    r = _one([g18, g33] if low_first else [g33, g18], {"RAIL": 3.3})
    assert (r.rated_min, r.rated_max, r.status) == (3.0, 3.6, "PASS")


# ── D2 ────────────────────────────────────────────────────────────────────────

_RANK = {"PASS": 0, "WARN": 1, "FAIL": 2}


def test_d2_rated_3v6_abs_4v1_boundaries():
    for v in (3.5, 3.6):
        assert evaluate_supply(v, 3.0, 3.6, 4.1)[0] == "PASS"
    for v in (3.7, 3.8, 3.9, 4.0, 4.1, 4.2, 4.3):
        assert evaluate_supply(v, 3.0, 3.6, 4.1)[0] == "FAIL", v


def test_d2_severity_never_lower_at_higher_voltage():
    volts = [3.0 + i * 0.05 for i in range(0, 30)]
    ranks = [_RANK[evaluate_supply(round(v, 2), 3.0, 3.6, 4.1)[0]] for v in volts]
    assert ranks == sorted(ranks)
    ranks = [_RANK[evaluate_supply(round(v, 2), None, None, 4.1)[0]] for v in volts]
    assert ranks == sorted(ranks)


def test_d2_abs_max_without_rated_max_behaves_as_today():
    assert evaluate_supply(3.8, None, None, 4.1)[0] == "PASS"
    assert evaluate_supply(4.0, None, None, 4.1)[0] == "WARN"
    assert evaluate_supply(4.2, None, None, 4.1)[0] == "FAIL"


def test_d2_interval_agrees_with_point_evaluation():
    for rmin, rmax, rabs in ((3.0, 3.6, 4.1), (None, 3.6, 4.1), (3.0, 3.6, None), (None, None, 4.1)):
        for i in range(0, 40):
            v = round(2.9 + i * 0.05, 2)
            pp = PowerPathResult("DERIVED", low=v, high=v, paths=("p",))
            assert (evaluate_supply_interval(pp, rmin, rmax, rabs)[0]
                    == evaluate_supply(v, rmin, rmax, rabs)[0]), (rmin, rmax, rabs, v)


# ── D3 ────────────────────────────────────────────────────────────────────────

_GOOD = [_grp("VDD 3.3", 3.0, 3.6, 4.1, ["VDD"], "VDD")]
_NONFINITE = [float("nan"), float("inf"), float("-inf")]


@pytest.mark.parametrize("bad", _NONFINITE)
def test_d3_rail_map_nonfinite_voltage_is_not_confirmed(bad):
    text = json.dumps({"RAIL": {"voltage": bad}})          # NaN / Infinity literal
    with pytest.raises(rail_map_mod.RailMapError, match="voltage must be finite"):
        rail_map_mod._validate(json.loads(text), "x")


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "Infinity"])
def test_d3_step07_prompt_nonfinite_voltage_is_not_confirmed(bad, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: f"1={bad}")
    rails = [{"net_name": "RAIL", "voltage_v": 3.3, "source": "deterministic"}]
    confirmed = confirm_voltages(rails, skip=False)
    assert confirmed == {"RAIL": None}
    r = _one(_GOOD, confirmed)
    assert r.unresolvable_reason is SupplyUnresolvableReason.NET_VOLTAGE_NOT_CONFIRMED


@pytest.mark.parametrize("bad", _NONFINITE + ["nan", "inf"])
def test_d3_step07_nonfinite_proposed_voltage_is_not_confirmed(bad):
    rails = [{"net_name": "RAIL", "voltage_v": bad, "source": "gemma"}]
    assert confirm_voltages(rails, skip=True) == {"RAIL": None}


@pytest.mark.parametrize("field", ["supply_min", "supply_max", "supply_abs_max"])
@pytest.mark.parametrize("bad", _NONFINITE + ["nan", "inf"])
def test_d3_group_with_nonfinite_bound_is_validator_rejected(field, bad):
    g = _grp("VDD 3.3", 3.0, 3.6, 4.1, ["VDD"], "VDD")
    g[field] = bad
    assert validate_supply_group(g).ok is False
    r = _one([g], {"RAIL": 3.3})
    assert r.status == "UNRESOLVABLE"
    assert r.unresolvable_reason is SupplyUnresolvableReason.VALIDATOR_REJECTED


def test_d3_group_of_nan_strings_is_validator_rejected():
    r = _one([_grp("VDD", "nan", "nan", "nan", ["VDD"], "VDD")], {"RAIL": 3.3})
    assert r.unresolvable_reason is SupplyUnresolvableReason.VALIDATOR_REJECTED


def test_d3_report_serialises_without_nan(tmp_path):
    from steps.step_10_report import build_report
    comp = _comp()
    confirmed = confirm_voltages(
        [{"net_name": "RAIL", "voltage_v": float("nan"), "source": "user_confirmed"}], skip=True)
    rows = _run(_GOOD, confirmed, comp)
    bad_group = _grp("VDD", float("nan"), float("inf"), float("-inf"), ["VDD"], "VDD")
    rows += _run([bad_group], {"RAIL": 3.3}, comp)
    report = build_report("x.net", [], dict(confirmed), {}, components=[comp],
                          supply_results=rows, output_path=str(tmp_path / "report.json"))
    text = json.dumps(report, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text
    assert not any(math.isnan(v) for v in confirmed.values() if v is not None)
