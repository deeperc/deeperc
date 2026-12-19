"""TODO-749 (+ fix 2): a small m is milli, never mega; 4E7 reads the same in both parsers; a glued
tolerance is not guessed.

D1  a small m followed by a unit (omega, ohm sign, "ohm", "ohms", any case) is milli.
    A capital M stays mega.
D2  a small m with no unit is milli too (TODO-749 fix 2, which replaced "unreadable":
    "10m" is 0.01); R or r after a small m is a unit ("10mR" is 0.01); a small m
    between digits is the decimal point and milli ("4m7" is 0.0047); a number that
    starts with a point follows the same rules (".5m" is 0.0005).
D3  digits, E, digits is a decimal point in both parsers (4E7 = 4.7, 0E = 0).
D4  a tolerance is a tail only after a space, "_", "/" or a plus-minus sign;
    glued to the value ("4k75%") the text is unreadable.
"""
import sys
from pathlib import Path

import pytest

POC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(POC))
sys.path.insert(0, str(POC / "tests"))

from tests.test_todo748_refdes_values import (  # noqa: E402
    _i2c, _od, _pull, _rows, _supply_row, _two_pin,
)
from steps import step_08g_pullup_presence as s08g  # noqa: E402
from steps.component_values import resistance_ohms  # noqa: E402
from steps.passive_traversal import parse_resistor_value  # noqa: E402

OMEGA, OHM_SIGN = "Ω", "Ω"
BOTH = [resistance_ohms, parse_resistor_value]


# ── T1: both parsers ───────────────────────────────────────────────────────────

_MILLI = [
    ("10m" + OMEGA, 0.01), ("10m" + OHM_SIGN, 0.01), ("10mOhm", 0.01),
    ("10 mOhm", 0.01), ("10mohm", 0.01), ("0.5mohm 1%", 0.0005),
    ("10mOHMS", 0.01), ("10 m" + OMEGA, 0.01), ("10mOhm 0402", 0.01),
]


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", _MILLI)
def test_d1_a_small_m_with_a_unit_is_milli(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms, rel=1e-12)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    ("1M", 1e6), ("1M" + OMEGA, 1e6), ("1MOhm", 1e6), ("10MOHM", 1e7)])
def test_d1_a_capital_m_stays_mega(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    ("10m", 0.01), ("5m", 0.005), ("0.5m", 0.0005), ("10 m", 0.01), ("3.0m", 0.003),
    ("230m", 0.23), ("5m 1%", 0.005), ("2m 1W", 0.002), ("10m / 1W", 0.01),
    ("10m/0402", 0.01), ("R_10m_0402", 0.01)])
def test_d2_a_small_m_with_no_unit_is_milli(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms, rel=1e-12)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    ("10mR", 0.01), ("5mR", 0.005), ("10 mR", 0.01), ("0.5mR", 0.0005),
    ("10mR 1%", 0.01), ("10mR/2512", 0.01), ("10mr", 0.01)])
def test_fix2_r_after_a_small_m_is_a_unit(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms, rel=1e-12)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    ("4m7", 0.0047), ("2m5", 0.0025), ("1m0", 0.001), ("4m7 1%", 0.0047),
    ("4m7" + OMEGA, 0.0047), ("4m7_0402", 0.0047), ("4m7 ohm", 0.0047)])
def test_fix2_a_small_m_between_digits_is_a_decimal_point(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms, rel=1e-12)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    (".5m", 0.0005), (".5mR", 0.0005), (".5m" + OMEGA, 0.0005), (".5m" + OHM_SIGN, 0.0005),
    (".5mohm", 0.0005)])
def test_fix2_a_number_starting_with_a_point_follows_the_same_rules(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms, rel=1e-12)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text", ["4m75%", "10m5%", "100mW", "10mW", "1.5mm", "10mA"])
def test_fix2_a_small_m_followed_by_more_text_is_not_a_multiplier(fn, text):
    assert fn(text) is None


# capital M, pinned at the answer each parser gave at BASE (1c837b6)
_CAPITAL_BASE = [
    ("4M7", 4700000.0, None), ("10M", 1e7, 1e7), ("10MR", 1e7, None),
    ("1M", 1e6, 1e6), ("1M 1%", 1e6, 1e6)]


@pytest.mark.parametrize("text,a,b", _CAPITAL_BASE)
def test_fix2_capital_m_reads_as_at_base_in_each_parser(text, a, b):
    assert resistance_ohms(text) == a
    assert parse_resistor_value(text) == b


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    ("4E7", 4.7), ("4e7", 4.7), ("4E7 1%", 4.7), ("4e7_0402", 4.7), ("4E7" + OMEGA, 4.7),
    ("0E", 0.0), ("0e", 0.0)])
def test_d3_e_is_a_decimal_point(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms)


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text", ["4k75%", "1k5%", "10k5%"])
def test_d4_a_glued_tolerance_is_unreadable(fn, text):
    assert fn(text) is None


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text", ["10k 5%", "10k/5%", "10k_5%", "10k±5%", "10k +/-1%"])
def test_d4_a_separated_tolerance_is_a_tail(fn, text):
    assert fn(text) == 10000.0


@pytest.mark.parametrize("fn", BOTH)
@pytest.mark.parametrize("text,ohms", [
    ("10k 100mW", 10000.0), ("4k7", 4700.0), ("4k7 1%", 4700.0), ("2R2", 2.2),
    ("10k", 10000.0), ("1M 1%", 1e6)])
def test_other_texts_read_as_at_base(fn, text, ohms):
    assert fn(text) == pytest.approx(ohms)


@pytest.mark.parametrize("text,old", [("R010", 0.01), ("R0402", 0.0402)])
def test_r010_and_r0402_read_as_at_base(text, old):
    assert resistance_ohms(text) == pytest.approx(old)
    assert parse_resistor_value(text) is None


# ── T2: through the checks ─────────────────────────────────────────────────────

def _walker(ref, value):
    r = _supply_row([_two_pin(ref, value, "VBUS", "/VSYS")])
    return r.status, r.actual_voltage, r.evidence_label.replace(ref, "REF")


def test_t2_a_10_milliohm_series_r_is_crossed_as_a_001_ohm_r_is():
    assert _walker("R1", "10m" + OHM_SIGN) == _walker("R1", "0.01")
    status, volts, _ = _walker("R1", "10m" + OHM_SIGN)
    assert status == "PASS" and volts == 5.0


@pytest.mark.parametrize("value", ["10m", "10mR", "4m7"])
def test_t2_the_same_part_written_10m_is_crossed_as_a_milliohm_r_is(value):
    ref = {"10m": "0.01", "10mR": "0.01", "4m7": "0.0047"}[value]
    assert _walker("R1", value) == _walker("R1", ref)
    status, volts, _ = _walker("R1", value)
    assert status == "PASS" and volts == 5.0


@pytest.mark.parametrize("value", ["10m" + OMEGA, "10mOhm"])
def test_t2_08g_a_10_milliohm_part_to_a_rail_is_not_a_pull_up(value):
    f = s08g.check_pullup_presence(_od([_pull("R1", value)]), {}, {})
    assert [(x.severity, x.reason) for x in f] == [("WARN", None)]


@pytest.mark.parametrize("value", ["10m" + OMEGA, "10mOhm"])
def test_t2_08d_a_10_milliohm_part_to_a_rail_is_not_a_pull_up(value):
    rows, _ = _rows(_i2c([("R1", value, 2, "+3V3")], [("R2", "4k7", 2, "+3V3")]))
    assert rows == [("NO_PULLUP_DETECTED", "WARN", "SDA_A", None)]


@pytest.mark.parametrize("value", ["10m", "10mR", "4m7"])
def test_t2_a_small_m_part_to_a_rail_is_a_milliohm_one_not_a_pull_up(value):
    f = s08g.check_pullup_presence(_od([_pull("R1", value)]), {}, {})
    assert [(x.severity, x.reason) for x in f] == [("WARN", None)]
    rows, _ = _rows(_i2c([("R1", value, 2, "+3V3")], [("R2", "4k7", 2, "+3V3")]))
    assert rows == [("NO_PULLUP_DETECTED", "WARN", "SDA_A", None)]
