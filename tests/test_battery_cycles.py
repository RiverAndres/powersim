"""Cycle limits: cycles counted from the energy through the cells, no mode binaries needed."""

import pandas as pd
import pyomo.environ as pyo
import pytest
from conftest import TOL, make_day_ahead, values

from powersim import Battery, PerfectOptimizer, System


def solve(prices, battery: Battery, freq: str = "1h"):
    system = System(capacity_buy=100, capacity_sell=100, efficiency=1.0)
    system.add_module(battery)
    return PerfectOptimizer(system, [make_day_ahead(prices, freq)]).solve().model


def cell_cycles(model, battery: Battery) -> pd.Series:
    eta = battery.rte**0.5
    dt = values(model.dt)
    energy = (eta * values(model.P_charge, "b") + values(model.P_discharge, "b") / eta) * dt
    return energy / (2 * battery.capacity)


def test_cycles_count_cell_energy_in_every_period_including_the_first():
    # rte 0.81 -> 0.9 each way. First hour: 10 MW at the meter, 9 MWh reach the cells (SOC 0.9).
    # Second hour: the 9 MWh leave the cells, 8.1 MWh reach the meter. The model is
    # quarter-hourly: the first quarter-hour moves 10 MW x 0.25 h x 0.9 = 2.25 MWh in the cells.
    battery = Battery(capacity=10, rte=0.81, c_rate=1, max_cycles_day=5, name="b")

    model = solve([0, 1000], battery)

    cycles = values(model.cycles, "b")
    assert cycles.iloc[0] == pytest.approx(2.25 / 20, abs=1e-6)  # first period counted
    assert cycles.tolist() == pytest.approx(cell_cycles(model, battery).tolist(), abs=1e-6)
    assert cycles.sum() == pytest.approx((9 + 9) / 20, abs=1e-6)
    assert pyo.value(model.objective) == pytest.approx(8.1 * 1000, abs=1e-4)


def test_daily_cycle_limit_binds_on_the_cell_energy():
    # Lossless 10 MWh / 10 MW battery, two spreads in one day: without limit it does 2 cycles.
    # With 0.5 cycles/day only 10 MWh may go through the cells: 5 in + 5 out.
    battery = Battery(capacity=10, rte=1, c_rate=1, max_cycles_day=0.5, name="b")

    model = solve([0, 100, 0, 100], battery)

    assert values(model.cycles, "b").sum() == pytest.approx(0.5, abs=TOL)
    assert pyo.value(model.objective) == pytest.approx(5 * 100, abs=1e-5)


def test_cycle_limits_add_no_mode_binaries():
    battery = Battery(
        capacity=10, rte=0.9, c_rate=0.5, max_cycles_day=2, max_cycles_day_monthly_avg=1.5, name="b"
    )

    model = solve([10, 100, 10, 100], battery)

    assert not hasattr(model, "mode_of_operation_check_b")
    assert not hasattr(model, "charge_mode_b")


@pytest.mark.parametrize(
    "extra", [{"resting_period": 0.5}, {"rsoc": (0.3, 0.5, "monthly")}], ids=["resting", "rsoc"]
)
def test_rest_constraints_still_add_mode_binaries(extra):
    battery = Battery(capacity=10, rte=0.9, c_rate=0.5, max_cycles_day=2, name="b", **extra)

    model = solve([10, 100, 10, 100], battery)

    assert hasattr(model, "mode_of_operation_check_b")


def test_simultaneous_charge_and_discharge_spends_cycles():
    # Negative prices pay for burning energy through the losses (charging and discharging at
    # once, allowed without mode binaries). The cell energy of doing so counts as cycles, so the
    # daily limit caps it.
    battery = Battery(
        capacity=10, rte=0.81, c_rate=1, soc_initial=0.5, max_cycles_day=0.2, name="b"
    )

    model = solve([-100] * 4, battery)

    assert values(model.cycles, "b").sum() <= 0.2 + TOL
    assert cell_cycles(model, battery).sum() <= 0.2 + TOL


@pytest.mark.parametrize("limit", ["max_cycles_day_monthly_avg", "max_cycles_day_yearly_avg"])
def test_average_cycle_limits_are_prorated_to_the_simulated_days(limit):
    """Two days with 0.5 cycles/day on average allow 1 cycle in total, not 0.5 x the days of the
    whole month / year (user, 2026-11-25). Prices give room for many cycles."""
    battery = Battery(capacity=10, rte=1, c_rate=1, name="b", **{limit: 0.5})

    model = solve([0, 100] * 24, battery)  # 48 hours

    assert values(model.cycles, "b").sum() == pytest.approx(1.0, abs=1e-6)
