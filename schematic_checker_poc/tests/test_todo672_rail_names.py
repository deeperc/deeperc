"""TODO-672 (v0.7.0 era build 10): rail names keep their sign, voltages come only from
name-boundary tokens, signal tokens veto the rail class, sheet-path names are classed by
their last element, pin-name voltages are guarded. Every REQUIRED OUTCOMES row of the
dispatch; names and data are synthetic and built inline."""
import pytest

from steps import rail_map
from steps import step_06_power as S
from steps.net_name_utils import normalize_net_name
from steps.step_08b_supply_checker import (
    _pin_name_nominal_voltage,
    _rail_name_group_mismatch,
)
import steps.step_08_checker as S08
import steps.step_08g_pullup_presence as S08G
import steps.m2_output_conflict as M2
import steps.step_08c_structural_checker as S08C


def _cls(name):
    """step_06 class, in infer_power_nets order: ground, Tier-1 power, augmented power."""
    if S.is_ground_net_deterministic(name):
        return "ground"
    if S.is_power_net_deterministic(name):
        return "power"
    return "power" if S.classify_power_augmented(name) is not None else "other"


# ── D1: sign ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name,expected", [
    ("-12V", -12.0), ("/-12V", -12.0), ("-12.5V", -12.5), ("+12V", 12.0),
])
def test_d1_voltage_keeps_sign(name, expected):
    assert S.infer_voltage_from_name(name) == expected


def test_d1_normalize_keeps_leading_minus():
    assert normalize_net_name("/-12V") == "-12V"
    assert normalize_net_name("-12V") == "-12V"
    assert normalize_net_name("+12V") == "12V"
    assert normalize_net_name("/+5V_USB") == "5V_USB"
    assert normalize_net_name("+/3V3") == "3V3"


def test_d1_rail_map_keeps_both_signs_apart():
    idx = rail_map.build_index({
        "+12V": {"voltage": 12.0, "is_rail": True, "is_ground": False},
        "-12V": {"voltage": -12.0, "is_rail": True, "is_ground": False},
    })
    assert rail_map.lookup(idx, "+12V")[0]["voltage"] == 12.0
    assert rail_map.lookup(idx, "-12V")[0]["voltage"] == -12.0
    assert rail_map.lookup(idx, "/-12V")[0]["voltage"] == -12.0


# ── D2: voltage only from a token at a name boundary ─────────────────────────
@pytest.mark.parametrize("name,expected", [
    ("12V5", 12.5), ("12.5V", 12.5), ("13V3", 13.3), ("1V25", 1.25),
    ("112V", None), ("+20V", 20.0), ("+17V", 17.0),
    ("+3V3", 3.3), ("3V3_A", 3.3), ("VCC_3V3", 3.3), ("P1V8", 1.8),
    ("VDD_1V8_IO", 1.8), ("5VREG", 5.0), ("P2V5", 2.5),
    ("+3.3VLAN", 3.3), ("+5VUSB", 5.0),
    ("/P1V8AUX_PG", 1.8),
    ("VBUS", 5.0), ("VBUS_DET", None), ("/SoM_IO/USBC2_VBUS_DET_1V8", 1.8),
])
def test_d2_voltage_from_tokens(name, expected):
    assert S.infer_voltage_from_name(name) == expected


def test_d2_vbus_bare_and_digits_only():
    assert S.infer_voltage_from_name("/VBUS") == 5.0
    assert S.infer_voltage_from_name("VBUS2") == 5.0
    assert S.infer_voltage_from_name("USBC2_VBUS_DET") is None


# ── D3 / D4: classes ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("name,expected", [
    # signal tokens veto the rail class
    ("SDA_3V3", "other"), ("SCL_5V", "other"), ("EN_3V3", "other"),
    ("VCC_EN", "other"), ("PWR_EN", "other"), ("POWER_GOOD", "other"),
    ("VSYS_EN", "other"), ("/VSYS_EN", "other"), ("/P1V8AUX_PG", "other"),
    # rails stay rails (CLK is not a veto token)
    ("VCC_3V3", "power"), ("PWR_3V3", "power"), ("P3V3_CLK", "power"),
    ("VBUS", "power"), ("+3V3", "power"),
    # sheet paths are classed by the last element
    ("/Sheet1/VCC", "power"), ("/Sheet1/+5V", "power"), ("/Sheet1/+3V3", "power"),
    ("/Power/GND", "ground"), ("/Sheet1/GND", "ground"),
    # PWR and VREF stay unslashed
    ("/PWR_LED_K", "other"), ("/Vref", "other"),
    # control / sense / monitor / on tokens
    ("/PWR_CTRL", "other"), ("/PWR_SENS", "other"),
    ("/DCDC/VIN_PWR_ON", "other"), ("/USB Hub/VBUS_MON_UP", "other"),
    # Net-( tails are kept whole
    ("Net-(5.0V/3.3V1-Pad2)", "power"), ("/Sub/Net-(BAT/BUT1-Pad3)", "other"),
])
def test_d3_d4_class(name, expected):
    assert _cls(name) == expected


def test_d3_veto_reaches_pattern_importers():
    """step_08, step_08g, m2_output_conflict import POWER_NET_RE by name; step_08c and
    step_08g import GROUND_NET_RE by name. The same objects carry the veto / path rule."""
    assert S08.POWER_NET_RE is S.POWER_NET_RE
    assert S08G.POWER_NET_RE is S.POWER_NET_RE
    assert M2.POWER_NET_RE is S.POWER_NET_RE
    assert S08C.GROUND_NET_RE is S.GROUND_NET_RE
    assert S.POWER_NET_RE.match("SDA_3V3") is None
    assert S.POWER_NET_RE.match("VCC_3V3") is not None
    assert S.GROUND_NET_RE.match("/Power/GND") is not None
    assert S.GROUND_NET_RE.match("/PWR_LED_K") is None


# ── D5: pin-name voltage ──────────────────────────────────────────────────────
@pytest.mark.parametrize("name,expected", [
    ("VDD_L9", None), ("VDD_L10", None),
    ("VDD5", 5.0), ("VCC33", 3.3), ("VDD18", 1.8), ("VDD_1V8", 1.8),
    ("VCC5V0", 5.0), ("VBUS2", 5.0),
])
def test_d5_pin_name_nominal_voltage(name, expected):
    assert _pin_name_nominal_voltage(name) == expected


def test_d5_group_mismatch_ignores_ball_suffix():
    assert _rail_name_group_mismatch("VDD_L9", 1.26, None) is None
