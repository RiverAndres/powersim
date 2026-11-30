"""Presetup (plant power limits, market order) and the limits it feeds into the model.

Reference case: battery 5 MW, grid access 10 MW. The markets may not sell more than the modules
can deliver and buy it back in a later session.
"""

import pandas as pd
import pyomo.environ as pyo
import pytest
from conftest import TOL, make_afrr, make_day_ahead, make_mfrr, series, time_index, values

from powersim import (
    AFRR,
    MFRR,
    Battery,
    DayAhead,
    IntraDay01,
    IntraDay02,
    PerfectOptimizer,
    Photovoltaic,
    System,
)
from powersim.markets.markets import MarketDataError
from powersim.optimizers.presetup import align_markets, market_order, power_limits

PERIODS = 4


def make_system(soc_initial: float = 0.5, efficiency: float = 1.0) -> System:
    system = System(capacity_buy=10, capacity_sell=10, efficiency=efficiency)
    # 20 MWh, 5 MW: half the grid access.
    system.add_module(Battery(capacity=20, rte=1, c_rate=0.25, soc_initial=soc_initial, name="bat"))
    return system


def make_pv(power: list[float]) -> Photovoltaic:
    pv = Photovoltaic.from_profile(
        pd.DataFrame({"power": power}, index=time_index(len(power))),
        peak_power=max(max(power), 1),
        name="pv",
    )
    return pv


def make_intraday(cls, prices, energy=1e6, freq="1h"):
    number = {IntraDay01: 1, IntraDay02: 2}[cls]
    index = time_index(PERIODS, freq)
    market = cls()
    market.datasets = {
        f"p_pmi{number}": series(index, prices),
        f"e_pmi{number}": series(index, energy),
    }
    return market


# ------------------------------------------------------------------ power limits


def test_power_limits_are_the_smaller_of_grid_and_modules():
    system = make_system(efficiency=0.9)
    system.add_module(make_pv([0.0, 3.0, 8.0, 0.0]))

    limits = power_limits(system, time_index(PERIODS))

    # Meter limits: sell = min(access, efficiency x (battery + PV)); buy = min(access,
    # battery / efficiency): the battery gets efficiency x what the meter reads.
    assert limits.sell.tolist() == pytest.approx([0.9 * 5, 0.9 * 8, min(10, 0.9 * 13), 0.9 * 5])
    assert limits.buy == pytest.approx(5 / 0.9)


def test_power_limits_without_batteries_cannot_buy():
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1)
    system.add_module(make_pv([1.0, 2.0, 3.0, 4.0]))

    limits = power_limits(system, time_index(PERIODS))

    assert limits.buy == 0
    assert limits.sell.tolist() == pytest.approx([1.0, 2.0, 3.0, 4.0])


# ------------------------------------------------------------------ market order


def test_market_order_does_not_depend_on_the_list_order():
    index = time_index(PERIODS)
    mfrr, afrr = make_mfrr(index), make_afrr(index)
    id2, id1 = make_intraday(IntraDay02, 0), make_intraday(IntraDay01, 0)
    day_ahead = make_day_ahead([0] * PERIODS)

    ordered = market_order([mfrr, id2, afrr, day_ahead, id1])

    assert [type(m) for m in ordered] == [DayAhead, IntraDay01, IntraDay02, AFRR, MFRR]


def test_market_order_rejects_unknown_markets():
    class Unknown:
        pass

    with pytest.raises(TypeError, match="MARKET_ORDER"):
        market_order([Unknown()])


# ------------------------------------------------------------------ position limits


@pytest.mark.parametrize("day_ahead_first", [True, False])
def test_day_ahead_cannot_oversell_and_buy_back_in_intraday(day_ahead_first):
    """DA 100, ID1 50 EUR/MWh: before, DA sold 10 MW and ID1 bought 10 back, battery idle."""
    day_ahead = make_day_ahead([100] * PERIODS)
    intraday = make_intraday(IntraDay01, 50)
    markets = [day_ahead, intraday] if day_ahead_first else [intraday, day_ahead]

    model = PerfectOptimizer(make_system(), markets).solve().model

    assert values(model.P_sell_Milp_DayAhead).max() <= 5 + TOL
    # 5 MW sold in DA and bought back in ID1 every hour (legitimate program adjustment) plus
    # the 10 MWh stored, which save 50 EUR/MWh of buy-back: 4 x 5 x 50 + 10 x 50.
    assert pyo.value(model.objective) == pytest.approx(1500, rel=1e-6)


def test_position_after_each_session_is_feasible():
    """DA and ID1 pay 100, ID2 is free: selling 10 + 10 and buying 20 back in ID2 was allowed."""
    day_ahead = make_day_ahead([100] * PERIODS)
    id1 = make_intraday(IntraDay01, 100)
    id2 = make_intraday(IntraDay02, 0)

    model = PerfectOptimizer(make_system(soc_initial=0.0), [id2, id1, day_ahead]).solve().model

    after_da = values(model.Market_output_Milp_DayAhead)
    after_id1 = after_da + values(model.Market_output_Milp_IntraDay01)
    after_id2 = after_id1 + values(model.Market_output_Milp_IntraDay02)
    assert after_da.max() <= 5 + TOL
    assert after_id1.max() <= 5 + TOL
    assert after_id2.min() >= -5 - TOL


def test_selling_capacity_follows_the_pv_output():
    system = make_system(soc_initial=0.0)
    system.add_module(make_pv([0.0, 3.0, 8.0, 0.0]))

    model = PerfectOptimizer(system, [make_day_ahead([100] * PERIODS)]).solve().model

    sold = values(model.Market_output_Milp_DayAhead).tolist()
    limits = [lim for lim in (5.0, 8.0, 10.0, 5.0) for _ in range(4)]  # hourly PV, 15 min model
    assert all(s <= lim + TOL for s, lim in zip(sold, limits, strict=True))


def test_plant_without_batteries_does_not_import():
    """Negative prices pay for buying, but without batteries nothing can absorb the energy."""
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1)
    system.add_module(make_pv([0.0, 2.0, 2.0, 0.0]))

    model = PerfectOptimizer(system, [make_day_ahead([-50] * PERIODS)]).solve().model

    assert values(model.P_import).max() <= TOL
    assert values(model.P_buy_Milp_DayAhead).max() <= TOL


# ------------------------------------------------------------------ intraday liquidity


def test_intraday_liquidity_is_energy_per_period():
    """Quarter-hourly data, 1 MWh traded per quarter: up to 4 MW can be sold (1 MWh / 0.25 h)."""
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1)
    system.add_module(Battery(capacity=40, rte=1, c_rate=0.25, soc_initial=1.0, name="bat"))
    intraday = make_intraday(IntraDay01, 100, energy=1.0, freq="15min")

    model = PerfectOptimizer(system, [intraday]).solve().model

    assert values(model.P_sell_Milp_IntraDay01).tolist() == pytest.approx([4.0] * PERIODS)


# ------------------------------------------------------------------ aFRR band caps


def test_afrr_max_up_zero_offers_no_band():
    afrr = make_afrr(time_index(PERIODS), p_up=50, max_up=0)

    model = PerfectOptimizer(make_system(), [afrr]).solve().model

    assert values(model.Band_up_Milp_AFRR).max() <= TOL


def test_afrr_band_is_limited_by_the_plant_not_only_the_grid():
    afrr = make_afrr(time_index(PERIODS), p_up=50)

    model = PerfectOptimizer(make_system(), [afrr]).solve().model

    assert values(model.Band_up_Milp_AFRR).max() <= 5 + TOL


# ------------------------------------------------------------------ dataset alignment (15 min)


def _frame(index, values):
    return pd.DataFrame({"value": values}, index=index)


def _market(**datasets):
    market = DayAhead()
    market.datasets = dict(datasets)
    return market


def test_hourly_prices_are_repeated_and_energy_is_split():
    hours = time_index(2)
    market = _market(p_pmd=_frame(hours, [10.0, 20.0]), e_pmd=_frame(hours, [4.0, 8.0]))

    alignment = align_markets([market])
    grid = alignment.index

    assert len(grid) == 8 and (grid[1] - grid[0]) == pd.Timedelta("15min")
    assert market.datasets["p_pmd"]["value"].tolist() == [10.0] * 4 + [20.0] * 4
    assert market.datasets["e_pmd"]["value"].tolist() == [1.0] * 4 + [2.0] * 4
    info = alignment.datasets["DayAhead"]
    assert info["p_pmd"] == {
        "resolution_min": [60],
        "kind": "price",
        "conversion": "repeated",
        "zero_filled": 0,
    }
    assert info["e_pmd"]["conversion"] == "spread"


def test_hourly_afrr_band_price_is_split_not_repeated():
    """Band price is EUR/MW per period (no dt): an hour at 40 pays 10 per quarter."""
    afrr = make_afrr(time_index(2), p_up=40, p_down=8, p_act_up=100, band_up=50, e_act_up=20)

    align_markets([afrr])

    assert set(afrr.datasets["p_afrr_up"]["value"]) == {10.0}
    assert set(afrr.datasets["p_afrr_down"]["value"]) == {2.0}
    assert set(afrr.datasets["p_afrr_act_up"]["value"]) == {100.0}  # EUR/MWh: repeated
    assert set(afrr.datasets["band_afrr_up"]["value"]) == {50.0}  # MW: repeated
    assert set(afrr.datasets["e_afrr_act_up"]["value"]) == {5.0}  # MWh: split


def test_series_that_changes_resolution():
    """Day-ahead 2025: hourly until October, quarter-hourly afterwards."""
    hourly = pd.date_range("2025-09-30T22:00Z", periods=2, freq="1h")
    quarters = pd.date_range("2025-10-01T00:00Z", periods=4, freq="15min")
    index = hourly.append(quarters)
    market = _market(p_pmd=_frame(index, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]))

    alignment = align_markets([market])

    assert len(alignment.index) == 12
    assert market.datasets["p_pmd"]["value"].tolist() == [1.0] * 4 + [2.0] * 4 + [3, 4, 5, 6]
    assert alignment.datasets["DayAhead"]["p_pmd"]["resolution_min"] == [15, 60]


def test_a_market_that_covers_fewer_hours_is_zero_outside_them():
    """E.g. the third intraday session only covers 12-24 h: the rest of the day is 0 (closed)."""
    day_ahead = _market(p_pmd=_frame(time_index(4), [1.0] * 4))
    intraday = IntraDay01()
    intraday.datasets = {
        "p_pmi1": _frame(time_index(4)[1:3], [2.0, 2.0]),
        "e_pmi1": _frame(time_index(4)[1:3], [1.0, 1.0]),
    }

    alignment = align_markets([day_ahead, intraday])

    assert len(alignment.index) == 16
    assert alignment.datasets["IntraDay01"]["e_pmi1"]["zero_filled"] == 8
    assert alignment.datasets["DayAhead"]["p_pmd"]["zero_filled"] == 0
    assert intraday.datasets["e_pmi1"]["value"].tolist() == [0.0] * 4 + [0.25] * 8 + [0.0] * 4


def test_a_gap_is_zero_and_counted():
    index = time_index(4).delete(2)  # one hour not published
    market = _market(p_pmd=_frame(index, [1.0, 1.0, 1.0]))

    alignment = align_markets([market])

    assert alignment.datasets["DayAhead"]["p_pmd"]["zero_filled"] == 4

    assert market.datasets["p_pmd"]["value"].tolist() == [1.0] * 8 + [0.0] * 4 + [1.0] * 4


def test_unknown_dataset_prefix_raises():
    market = _market(x_unknown=_frame(time_index(2), [1.0, 1.0]))

    with pytest.raises(ValueError, match="unknown prefix"):
        align_markets([market])


def test_data_finer_than_15_minutes_raises():
    index = pd.date_range("2025-01-01", periods=4, freq="5min", tz="UTC")
    market = _market(p_pmd=_frame(index, [1.0] * 4))

    with pytest.raises(MarketDataError, match="multiples"):
        align_markets([market])


def test_the_users_markets_are_not_modified():
    day_ahead = make_day_ahead([10.0] * PERIODS)

    PerfectOptimizer(make_system(), [day_ahead]).solve()

    assert len(day_ahead.datasets["p_pmd"]) == PERIODS
