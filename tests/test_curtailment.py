"""PV curtailment: free in every period (Milp_Photovoltaic), split into forced and voluntary."""

import pandas as pd
import pyomo.environ as pyo
import pytest
from conftest import TOL, make_afrr, make_day_ahead, time_index, values

from powersim import Battery, PerfectOptimizer, Photovoltaic, System
from powersim.optimizers.milp_optimizer.milp_modules import split_curtailment

PERIODS = 4  # hours of data
QUARTERS = 4 * PERIODS  # periods of the (quarter-hourly) model


def make_pv(power) -> Photovoltaic:
    power = power if isinstance(power, list) else [power] * PERIODS
    pv = Photovoltaic(name="pv")
    pv.production = pd.DataFrame({"power": power}, index=time_index(len(power)))
    return pv


def make_system(pv_power, battery: Battery | None = None) -> System:
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1)
    system.add_module(make_pv(pv_power))
    if battery is not None:
        system.add_module(battery)
    return system


def solve(system, markets):
    optimizer = PerfectOptimizer(system, markets).solve()
    return optimizer, optimizer.results.operation_timeseries


def test_split_curtailment_example():
    """20 MW available, connection for 10, all curtailed: 10 forced + 10 voluntary."""
    curtailed, available = pd.Series([20.0, 5.0, 3.0]), pd.Series([20.0, 15.0, 3.0])

    forced, voluntary = split_curtailment(curtailed, available, exportable=10.0)

    assert forced.tolist() == [10.0, 5.0, 0.0]
    assert voluntary.tolist() == [10.0, 0.0, 3.0]


def test_negative_price_below_the_connection_curtails_everything():
    optimizer, ts = solve(make_system(4.0), [make_day_ahead([-50] * PERIODS)])

    assert pyo.value(optimizer.model.objective) == pytest.approx(0, abs=1e-6)
    assert ts["P_excess"].tolist() == pytest.approx([4.0] * QUARTERS)
    assert ts["P_excess_forced"].tolist() == pytest.approx([0.0] * QUARTERS)
    assert ts["P_excess_voluntary"].tolist() == pytest.approx([4.0] * QUARTERS)


def test_negative_price_above_the_connection_is_part_forced_part_voluntary():
    optimizer, ts = solve(make_system(14.0), [make_day_ahead([-50] * PERIODS)])

    assert pyo.value(optimizer.model.objective) == pytest.approx(0, abs=1e-6)
    assert ts["P_excess_forced"].tolist() == pytest.approx([4.0] * QUARTERS)
    assert ts["P_excess_voluntary"].tolist() == pytest.approx([10.0] * QUARTERS)


def test_positive_price_only_curtails_what_does_not_fit():
    _, ts = solve(make_system(14.0), [make_day_ahead([50] * PERIODS)])

    assert ts["P_system_export"].tolist() == pytest.approx([10.0] * QUARTERS)
    assert ts["P_excess_forced"].tolist() == pytest.approx([4.0] * QUARTERS)
    assert ts["P_excess_voluntary"].tolist() == pytest.approx([0.0] * QUARTERS, abs=TOL)


def test_battery_stores_part_of_the_surplus_and_the_rest_is_forced():
    """PV 14, connection 10, empty 2 MW battery: 2 MW stored, 2 MW curtailed (forced)."""
    battery = Battery(capacity=8, rte=1, c_rate=0.25, soc_initial=0.0, name="bat")
    _, ts = solve(make_system(14.0, battery), [make_day_ahead([50] * PERIODS)])

    assert ts["P_storage_charge"].iloc[0] == pytest.approx(-2.0)
    assert ts["P_excess"].iloc[0] == pytest.approx(2.0)
    assert ts["P_excess_forced"].iloc[0] == pytest.approx(2.0)
    assert ts["P_excess_voluntary"].iloc[0] == pytest.approx(0.0, abs=TOL)


def test_downward_band_can_be_backed_by_curtailing_pv():
    """PV 4 MW and a full battery: the downward band no longer needs the battery to charge."""
    battery = Battery(capacity=4, rte=1, c_rate=0.25, soc_initial=1.0, name="bat")
    afrr = make_afrr(time_index(PERIODS), p_down=100, band_down=4, e_act_down=4, act="bin_max")

    optimizer, ts = solve(make_system(4.0, battery), [make_day_ahead([50] * PERIODS), afrr])

    assert values(optimizer.model.Band_down_Milp_AFRR).min() >= 4 - TOL
    assert ts["P_excess_voluntary"].sum() > 0


def test_night_consumption_cannot_be_curtailed():
    """Negative production (plant consumption) stays: curtailment is capped at max(prod, 0)."""
    battery = Battery(capacity=8, rte=1, c_rate=0.25, soc_initial=0.5, name="bat")
    optimizer, ts = solve(
        make_system([-0.1, 2.0, 2.0, -0.1], battery), [make_day_ahead([50] * PERIODS)]
    )

    curtail = values(optimizer.model.P_curtail_pv)
    assert curtail.iloc[0] == pytest.approx(0.0, abs=TOL)
    assert curtail.iloc[3] == pytest.approx(0.0, abs=TOL)


def test_run_stores_the_split():
    optimizer, _ = solve(make_system(14.0), [make_day_ahead([-50] * PERIODS)])

    run = optimizer.results.to_run(label="curtailment")
    variables = set(run.timeseries["variable"])
    assert {"P_excess", "P_excess_forced", "P_excess_voluntary"} <= variables
