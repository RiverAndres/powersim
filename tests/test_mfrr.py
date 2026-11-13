"""mFRR (tertiary regulation, P.O. 7.3): activations computed before optimizing, like aFRR, and
only the activated energy is paid (no band payment)."""

import pyomo.environ as pyo
import pytest
from conftest import TOL, make_afrr, make_mfrr, time_index, values

from powersim import Battery, PerfectOptimizer, System
from powersim.optimizers.milp_optimizer.milp_markets import Milp_MFRR

PERIODS = 4


def make_system(soc_initial: float = 0.5, c_rate: float = 0.25) -> System:
    """10 MW grid, 10 MWh battery (2.5 MW with c_rate 0.25)."""
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1.0)
    system.add_module(
        Battery(capacity=10, rte=1.0, c_rate=c_rate, soc_initial=soc_initial, name="b")
    )
    return system


def full_activation_up(**kwargs):
    """bin_max, hourly: 100 MWh activated over 100 MW of reference -> activated up always."""
    return make_mfrr(time_index(PERIODS), e_act_up=100, ref_up=100, act="bin_max", **kwargs)


def solve(markets, system=None):
    """Reserve markets only: no energy market where the battery could buy for free (with free
    buying, a charging battery could offer twice its power up, which is physically right)."""
    return PerfectOptimizer(system or make_system(), list(markets)).solve()


def test_mfrr_is_converted_and_solves():
    optimizer = solve([full_activation_up(p_act_up=100)])

    assert isinstance(optimizer.markets[0], Milp_MFRR)
    assert optimizer.markets[0].parent_name == "MFRR"


def test_only_the_activated_energy_is_paid():
    # Activated up in the 4 hours at 100 EUR/MWh; the 2.5 MW battery has 5 MWh: it offers 2.5 MW
    # in 2 hours (or less in more hours) and is paid 5 MWh x 100.
    model = solve([full_activation_up(p_act_up=100)]).model

    p_up = values(model.P_up_Milp_MFRR)
    assert (p_up * values(model.dt)).sum() == pytest.approx(5, abs=1e-6)
    assert pyo.value(model.Revenues_Milp_MFRR) == pytest.approx(500, abs=1e-4)


def test_no_activation_no_revenue():
    model = solve([make_mfrr(time_index(PERIODS), p_act_up=100, act=None)]).model

    assert values(model.P_up_Milp_MFRR).max() == pytest.approx(0, abs=TOL)
    assert pyo.value(model.Revenues_Milp_MFRR) == pytest.approx(0, abs=TOL)


def test_activated_power_is_share_times_offer():
    model = solve([full_activation_up(p_act_up=100)]).model

    offer = values(model.Offer_up_Milp_MFRR)
    share = values(model.e_act_up_Milp_MFRR)
    assert values(model.P_up_Milp_MFRR).tolist() == pytest.approx((share * offer).tolist())


def test_down_activation_charges_the_battery():
    # Paid 50 EUR/MWh to absorb energy (negative down price): the empty battery charges.
    market = make_mfrr(
        time_index(PERIODS), e_act_down=100, ref_down=100, p_act_down=-50, act="bin_max"
    )
    model = solve([market], make_system(soc_initial=0)).model

    absorbed = (values(model.P_down_Milp_MFRR) * values(model.dt)).sum()
    assert absorbed == pytest.approx(10, abs=1e-6)  # 2.5 MW x 4 h fills the 10 MWh battery
    assert pyo.value(model.Revenues_Milp_MFRR) == pytest.approx(500, abs=1e-4)


def test_offer_respects_max_up():
    model = solve([full_activation_up(p_act_up=100, max_up=1.0)]).model

    assert values(model.Offer_up_Milp_MFRR).max() <= 1.0 + TOL


def test_offer_is_limited_by_battery_power():
    model = solve([full_activation_up(p_act_up=100)], make_system(soc_initial=1)).model

    assert values(model.Offer_up_Milp_MFRR).max() <= 2.5 + TOL


def test_afrr_and_mfrr_share_the_reserve_headroom():
    """The same battery power cannot be offered twice: aFRR band + mFRR offer <= 2.5 MW."""
    index = time_index(PERIODS)
    afrr = make_afrr(index, p_up=50)
    mfrr = make_mfrr(index, e_act_up=100, ref_up=100, p_act_up=200, act="bin_max")
    model = solve([afrr, mfrr], make_system(soc_initial=1)).model

    total = values(model.Band_up_Milp_AFRR) + values(model.Offer_up_Milp_MFRR)
    assert total.max() <= 2.5 + TOL


def test_results_and_run_store_mfrr_series():
    optimizer = solve([full_activation_up(p_act_up=100)])
    timeseries = optimizer.results.operation_timeseries

    for column in ("Offer_up_MFRR", "P_up_MFRR", "B_act_up_MFRR", "B_benefit_MFRR"):
        assert column in timeseries.columns
    assert timeseries["B_benefit_MFRR"].sum() == pytest.approx(500, abs=1e-3)

    run = optimizer.results.to_run(label="mfrr")
    assert run.kpis["revenue_by_market"]["MFRR"] == pytest.approx(500, abs=1e-3)
    realized = run.market_data[run.market_data["market"] == "MFRR"]["dataset"].unique()
    assert "e_act_up_realized" in realized


def test_rand_activation_can_be_optimized():
    market = make_mfrr(time_index(PERIODS), e_act_up=10, p_act_up=100, act="rand")

    up, down = market._energy_activation_requirements()
    assert ((up["value"] >= 0) & (up["value"] < 1)).all()
    assert (down["value"] == 0).all()
    solve([market])


@pytest.mark.parametrize(("freq", "energy"), [("15min", 25.0), ("1h", 100.0)])
def test_activation_probability_uses_the_period_length(freq, energy):
    market = make_mfrr(time_index(PERIODS, freq), e_act_up=energy, ref_up=100, act="bin_prop")

    up, down = market._energy_activation_requirements()

    assert up["value"].tolist() == pytest.approx([1.0] * PERIODS)
    assert down["value"].tolist() == pytest.approx([0.0] * PERIODS)
