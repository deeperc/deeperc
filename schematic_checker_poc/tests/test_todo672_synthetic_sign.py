"""Synthetic negative rails must not pass as their positive counterparts."""
import pytest

from steps.step_02_parser import ComponentIR, PinIR
from steps.step_06_power import classify_power_augmented
from steps.step_07_confirm import confirm_voltages
from steps.step_08b_supply_checker import check_component_supplies


@pytest.mark.parametrize("name, expected", [
    ("Net-(U1--12V)", -12.0),
    ("Net-(-12V-Pad1)", -12.0),
    ("Net-(U1--5V)", -5.0),
    ("Net-(U1--3V3)", -3.3),
    ("Net-(U1_-12V)", -12.0),
    ("Net-(U1-12V)", 12.0),
    ("Net-(U1-+12V)", 12.0),
    ("Net-(U1--12V/+12V)", None),
])
def test_synthetic_voltage_sign_and_ambiguity(name, expected):
    assert classify_power_augmented(name) == (True, expected)


def test_negative_synthetic_rail_does_not_pass_positive_supply():
    net = "Net-(U1--12V)"
    voltage = classify_power_augmented(net)[1]
    confirmed = confirm_voltages([
        {"net_name": net, "voltage_v": voltage, "source": "deterministic"}
    ], skip=True)
    comp = ComponentIR("U2", "XPART", "XPART", [
        PinIR("1", "VDD", net), PinIR("2", "GND", "GND")])
    group = {"group_name": "positive supply", "pin_type": "power",
             "example_pins": ["VDD"], "supply_rail_name": "VDD",
             "supply_min": 11.5, "supply_max": 12.2, "supply_abs_max": 13.0}
    rows = check_component_supplies(
        [comp], {"XPART": {"pin_groups": [group]}}, confirmed, {})
    assert len(rows) == 1
    assert rows[0].status == "WARN"
    assert rows[0].actual_voltage == -12.0
