"""Intraday markets: optional caps on the power sold / bought per period (max_sell / max_buy)."""

import pytest
from conftest import TOL, make_day_ahead, series, time_index, values

from powersim import Battery, IntraDay01, IntraDay02, IntraDay03, PerfectOptimizer, System
from powersim.runs.serialize import market_inputs

PERIODS = 4


def make_intraday(cls, prices, **kwargs):
    market = cls(**kwargs)
    index = time_index(len(prices))
    number = cls.__name__[-1]
    market.datasets = {
        f"p_pmi{number}": series(index, prices),
        f"e_pmi{number}": series(index, 1e6),
    }
    return market


def solve(intraday, soc_initial):
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1)
    system.add_module(Battery(capacity=40, rte=1, c_rate=0.25, soc_initial=soc_initial, name="b"))
    markets = [make_day_ahead([0] * PERIODS), intraday]
    return PerfectOptimizer(system, markets).solve(tee=False).model


@pytest.mark.parametrize("cls", [IntraDay01, IntraDay02, IntraDay03])
def test_sales_are_capped_by_max_sell(cls):
    """A full 10 MW battery would sell 10 MW at a high intraday price: the cap leaves 3."""
    model = solve(make_intraday(cls, [100] * PERIODS, max_sell=3), soc_initial=1)

    sold = values(getattr(model, f"P_sell_Milp_{cls.__name__}"))
    assert sold.max() == pytest.approx(3, abs=TOL)
    assert sold.min() == pytest.approx(3, abs=TOL)


@pytest.mark.parametrize("cls", [IntraDay01, IntraDay02, IntraDay03])
def test_purchases_are_capped_by_max_buy(cls):
    """An empty battery would buy 10 MW at a negative intraday price: the cap leaves 2."""
    model = solve(make_intraday(cls, [-100] * PERIODS, max_buy=2), soc_initial=0)

    bought = values(getattr(model, f"P_buy_Milp_{cls.__name__}"))
    assert bought.max() == pytest.approx(2, abs=TOL)
    assert bought.min() == pytest.approx(2, abs=TOL)


def test_without_caps_no_constraint_is_added_and_the_plant_limits_apply():
    model = solve(make_intraday(IntraDay01, [100] * PERIODS), soc_initial=1)

    assert not hasattr(model, "sell_max_Milp_IntraDay01")
    assert not hasattr(model, "buy_max_Milp_IntraDay01")
    assert values(model.P_sell_Milp_IntraDay01).max() == pytest.approx(10, abs=TOL)


def test_only_the_given_cap_is_added():
    model = solve(make_intraday(IntraDay02, [100] * PERIODS, max_sell=3), soc_initial=1)

    assert hasattr(model, "sell_max_Milp_IntraDay02")
    assert not hasattr(model, "buy_max_Milp_IntraDay02")


@pytest.mark.parametrize("kwargs", [{"max_sell": -1}, {"max_buy": -0.5}])
def test_negative_caps_are_rejected(kwargs):
    with pytest.raises(ValueError, match="must be >= 0 or None"):
        IntraDay01(**kwargs)


def test_caps_are_stored_in_the_run_inputs():
    params = market_inputs(IntraDay03(max_sell=4, max_buy=1.5))["params"]
    assert params["max_sell"] == 4 and params["max_buy"] == 1.5


@pytest.mark.parametrize("market", ["AFRR", "MFRR"])
@pytest.mark.parametrize("kwargs", [{"max_up": -1}, {"max_down": -2}])
def test_reserve_markets_reject_negative_caps(market, kwargs):
    import powersim

    with pytest.raises(ValueError, match="must be >= 0 or None"):
        getattr(powersim, market)(**kwargs)


@pytest.mark.parametrize("market", ["AFRR", "MFRR"])
def test_reserve_markets_reject_an_unknown_activation_type(market):
    """Before, a typo in act only failed inside solve()."""
    import powersim

    with pytest.raises(ValueError, match="act must be one of"):
        getattr(powersim, market)(act="binprop")
