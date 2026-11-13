"""Battery.resting_period: minimum rest (hours) between charging and discharging, both ways.

Only a change of direction needs the rest: the power may change freely while charging or
discharging (e.g. 25 % then 100 %), and stopping and charging again needs no rest.
"""

import pandas as pd
import pyomo.environ as pyo
import pytest
from conftest import TOL, make_day_ahead, values

from powersim import Battery, PerfectOptimizer, System


def make_system(resting_period, c_rate=0.25, soc_initial=0.0) -> System:
    system = System(capacity_buy=100, capacity_sell=100, efficiency=1.0)
    system.add_module(
        Battery(
            capacity=10,
            rte=1.0,
            c_rate=c_rate,
            soc_initial=soc_initial,
            resting_period=resting_period,
            name="b",
        )
    )
    return system


def solve(prices, resting_period, freq="1h", **kwargs):
    system = make_system(resting_period, **kwargs)
    return PerfectOptimizer(system, [make_day_ahead(prices, freq)]).solve().model


def gaps_between_directions(model) -> list[float]:
    """Hours between the end of every charging period and the start of every later discharging
    period, and the other way round."""
    dt = values(model.dt)
    charging = [t for t in model.T if pyo.value(model.P_charge["b", t]) > TOL]
    discharging = [t for t in model.T if pyo.value(model.P_discharge["b", t]) > TOL]
    gaps = []
    for first, second in ((charging, discharging), (discharging, charging)):
        for a in first:
            end = a + pd.Timedelta(hours=dt[a])
            gaps += [(b - end).total_seconds() / 3600 for b in second if b > a]
    return gaps


def test_without_resting_period_the_battery_switches_at_once():
    # 4 h at 10 €/MWh then 4 h at 100 €/MWh: charge 2 h at 2.5 MW, discharge right after.
    model = solve([10, 10, 100, 100], resting_period=None)
    assert pyo.value(model.objective) == pytest.approx(90 * 5, abs=TOL)


@pytest.mark.parametrize(("resting_period", "stored"), [(1, 3.75), (0.5, 4.375)])
def test_rest_between_charge_and_discharge(resting_period, stored):
    # Hourly prices, quarter-hourly model at 2.5 MW. 1 h: charge until 01:30, rest, discharge
    # from 02:30 (3.75 MWh). 0.5 h: charge until 01:45, discharge from 02:15 (4.375 MWh).
    model = solve([10, 10, 100, 100], resting_period=resting_period)

    assert pyo.value(model.objective) == pytest.approx(90 * stored, abs=TOL)
    assert min(gaps_between_directions(model)) >= resting_period - TOL


def test_rest_is_respected_with_alternating_prices():
    model = solve([10, 100] * 6, resting_period=2, c_rate=1, soc_initial=0.5)

    gaps = gaps_between_directions(model)
    assert gaps
    assert min(gaps) >= 2 - TOL


def test_rest_counts_hours_with_quarter_hourly_data():
    # 30 min rest = 2 quarter hours between charging and discharging.
    prices = [10] * 4 + [100] * 4
    model = solve(prices, resting_period=0.5, freq="15min")

    assert min(gaps_between_directions(model)) >= 0.5 - TOL
    # Charge 3 quarters (0.75 h at 2.5 MW), rest 2, discharge 3: (100 - 10) x 1.875 MWh.
    assert pyo.value(model.objective) == pytest.approx(90 * 2.5 * 0.75, abs=1e-6)


def test_power_may_change_while_charging():
    """Charging at 25 % and then at 100 % needs no rest."""
    optimizer = PerfectOptimizer(make_system(resting_period=3), [make_day_ahead([10] * 4)])
    model = optimizer._model_setup()
    optimizer._objective_maximize_revenues()
    model.P_charge["b", model.T.at(1)].fix(0.25 * 2.5)
    model.P_charge["b", model.T.at(2)].fix(2.5)

    result = pyo.SolverFactory("highs").solve(model)

    assert result.solver.termination_condition == pyo.TerminationCondition.optimal


def test_stopping_and_charging_again_needs_no_rest():
    """Charge, stop for one hour and charge again, with a 3 h resting period."""
    optimizer = PerfectOptimizer(make_system(resting_period=3), [make_day_ahead([10] * 4)])
    model = optimizer._model_setup()
    optimizer._objective_maximize_revenues()
    for position, power in ((1, 2.5), (2, 0.0), (3, 2.5)):
        model.P_charge["b", model.T.at(position)].fix(power)

    result = pyo.SolverFactory("highs").solve(model)

    assert result.solver.termination_condition == pyo.TerminationCondition.optimal


def test_discharging_soon_after_charging_is_infeasible():
    """Charge in h0 and discharge in h2 with a 2 h resting period: not allowed."""
    optimizer = PerfectOptimizer(make_system(resting_period=2), [make_day_ahead([10] * 4)])
    model = optimizer._model_setup()
    optimizer._objective_maximize_revenues()
    model.P_charge["b", model.T.at(1)].fix(2.5)
    model.P_discharge["b", model.T.at(3)].fix(1.0)

    result = pyo.SolverFactory("highs").solve(model, load_solutions=False)

    assert result.solver.termination_condition == pyo.TerminationCondition.infeasible
