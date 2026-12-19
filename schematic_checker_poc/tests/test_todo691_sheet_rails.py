"""TODO-691: a sheet-path rail name gets the augmented power class. The three
_GAMMA_* regexes see the last '/'-path element (like the signal-token veto and
infer_voltage_from_name already do); the synthetic-net check keeps the full name."""
import pytest

from steps import step_06_power as S
from steps.step_02_parser import NetIR, NetlistIR
from steps.step_06_power import classify_power_augmented, infer_power_nets


@pytest.mark.parametrize("name,expected", [
    ("/Sheet/+5V_USB", (True, 5.0)),
    ("/Sheet/AVCC", (True, None)),
    ("/A/B/+3V3_AUX", (True, 3.3)),
    ("/Expansion connector/+3V3_AUX", (True, 3.3)),
    ("/Sheet/P1V8AUX_PG", None),
    ("/Sheet/VBUS_EN", None),
    ("/Sheet/Net-(U1-VCC)", None),
    ("/Sub/Net-(BAT/BUT1-Pad3)", None),
    ("/+3V3/Foo", None),
    ("+3V3_FMC", (True, 3.3)),
])
def test_classify_power_augmented_sheet_path_names(name, expected):
    assert classify_power_augmented(name) == expected


def _ir(*names):
    return NetlistIR(
        source_file="synthetic", components=[],
        nets=[NetIR(name=n, pins=[("U1", str(i)) for i in range(5)]) for n in names],
    )


def test_infer_power_nets_sheet_path_rail_is_power_at_5v():
    rails, grounds = infer_power_nets(_ir("/Sheet/+5V_USB"))
    hit = [r for r in rails if r.net_name == "/Sheet/+5V_USB"]
    assert hit and hit[0].voltage_v == 5.0
    assert "/Sheet/+5V_USB" not in grounds


def test_infer_power_nets_rail_map_wins_for_sheet_path_name():
    from steps.rail_map import build_index  # noqa: F401  (import check: map API exists)
    ir = _ir("/Sheet/+5V_USB")
    rm = {"/Sheet/+5V_USB": {"voltage": 3.3, "is_rail": True, "is_ground": False}}
    rails, _ = infer_power_nets(ir, rail_map=rm)
    hit = [r for r in rails if r.net_name == "/Sheet/+5V_USB"]
    assert hit and hit[0].voltage_v == 3.3 and hit[0].source == "user_confirmed"
    assert any(c["net"] == "/Sheet/+5V_USB" and c["kind"] == "conflict"
               for c in ir.rail_map_conflicts)


@pytest.mark.parametrize("name,expected", [
    ("/Sheet/+BATT", (True, None)),            # Codex F2
    ("Net-(U1-3V3)", (True, 3.3)),             # Codex F3
    ("/Sheet/+5V_RESET", None),                # Codex F4: signal-token veto on the last element
    ("Sheet/+5V_USB", None),                   # Codex F5: no leading "/", not a sheet path
])
def test_classify_power_augmented_codex_review_gaps(name, expected):
    assert classify_power_augmented(name) == expected
