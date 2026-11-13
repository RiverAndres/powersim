"""Battery.rsoc with its mandatory minimum power.

``rsoc`` only counts periods in rest mode, so without a minimum power the model could label an
idle period as "charging at 0 MW" and escape it. With ``rsoc`` a minimum power is always applied:
``min_power_output`` in MW, or 5 % of the battery power by default.

Accepted by the user (2026-11-13, checked with real 2025 day-ahead data): rsoc bounds the average
SOC of the rest periods only; the model may trickle at the minimum power instead of resting.
"""

import pyomo.environ as pyo
import pytest
from conftest import TOL, make_day_ahead

from powersim import Battery, PerfectOptimizer, System

# Charging early and keeping a full battery until the expensive hours pays; rsoc asks the
# average SOC while resting to stay within [0, 0.1].
PRICES = [10, 10, 50, 50, 50, 50, 100, 100]


def solve(battery: Battery, prices=PRICES):
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1.0)
    system.add_module(battery)
    return PerfectOptimizer(system, [make_day_ahead(prices)], precision=0).solve().model


def make_battery(**kwargs) -> Battery:
    defaults = {"capacity": 10, "rte": 1, "c_rate": 0.5, "max_cycles_day": 5, "name": "b"}
    return Battery(**{**defaults, **kwargs})


def test_default_minimum_power_is_5_percent_of_battery_power_with_rsoc():
    battery = make_battery(rsoc=(0.0, 0.1, "monthly"))
    assert battery.min_power_output == pytest.approx(0.05 * 5)


def test_minimum_power_can_be_given_in_mw():
    battery = make_battery(rsoc=(0.0, 0.1, "monthly"), min_power_output=1.0)
    assert battery.min_power_output == 1.0


def test_without_rsoc_there_is_no_default_minimum_power():
    assert make_battery().min_power_output is None


@pytest.mark.parametrize("minimum", [0, -1, 6])
def test_invalid_minimum_power_with_rsoc_raises(minimum):
    with pytest.raises(ValueError, match="min_power_output"):
        make_battery(rsoc=(0.0, 0.1, "monthly"), min_power_output=minimum)


def test_idle_periods_are_rest_periods_with_rsoc():
    model = solve(make_battery(rsoc=(0.0, 0.1, "monthly")))

    for t in model.T:
        idle = pyo.value(model.P_charge["b", t]) + pyo.value(model.P_discharge["b", t]) <= TOL
        if idle:
            assert pyo.value(model.rest["b", t]) == pytest.approx(1, abs=TOL)


def test_rsoc_bounds_the_average_soc_of_the_rest_periods():
    """rsoc applies to the periods in rest mode (0 MW). Trickling at the minimum power is not
    rest and does not count: accepted formulation (user, 2026-11-13)."""
    model = solve(make_battery(rsoc=(0.5, 0.7, "monthly")))

    rest = [t for t in model.T if pyo.value(model.rest["b", t]) > 0.5]
    if rest:
        average = sum(pyo.value(model.SOC["b", t]) for t in rest) / len(rest)
        assert 0.5 - TOL <= average <= 0.7 + TOL


def test_operating_power_respects_the_minimum_with_rsoc():
    model = solve(make_battery(rsoc=(0.0, 0.1, "monthly"), min_power_output=1.0))

    for t in model.T:
        for power in (model.P_charge["b", t], model.P_discharge["b", t]):
            value = pyo.value(power)
            assert value <= TOL or value >= 1.0 - TOL
