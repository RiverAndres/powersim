"""aFRR market: band limits shared with energy markets, activation and revenues."""

import pandas as pd
import pyomo.environ as pyo
import pytest
from conftest import TOL, make_afrr, make_day_ahead, make_mfrr, series, time_index, values

from powersim import Battery, PerfectOptimizer, System

CAPACITY_SELL = 10.0
CAPACITY_BUY = 10.0


def make_system(soc_initial: float = 1.0) -> System:
    system = System(capacity_buy=CAPACITY_BUY, capacity_sell=CAPACITY_SELL, efficiency=1.0)
    # 40 MWh, 10 MW: can sell at full grid capacity during the 4 hours.
    system.add_module(Battery(capacity=40, rte=1.0, c_rate=0.25, soc_initial=soc_initial, name="b"))
    return system


def test_band_up_and_day_ahead_share_export_capacity():
    """Selling 10 MW in day-ahead leaves no room for upward band (capacity_sell = 10 MW).

    Day-ahead pays 100 €/MWh and band only 50 €/MW, so the optimum is to sell everything in
    day-ahead and offer no band. Without the operational limit, the band is offered on top.
    """
    day_ahead = make_day_ahead([100] * 4)
    afrr = make_afrr(time_index(4), p_up=50)
    model = PerfectOptimizer(make_system(), [day_ahead, afrr]).solve().model

    pre_allocated = values(model.Total_power_pre_allocated)
    band_up = values(model.Band_up_Milp_AFRR)

    assert (band_up + pre_allocated).max() <= CAPACITY_SELL + TOL
    assert pyo.value(model.objective) == pytest.approx(100 * 40, abs=1e-4)


def test_band_down_and_day_ahead_share_import_capacity():
    """Buying 10 MW in day-ahead (negative price) leaves no room for downward band."""
    day_ahead = make_day_ahead([-100] * 4)
    afrr = make_afrr(time_index(4), p_down=50)
    model = PerfectOptimizer(make_system(soc_initial=0), [day_ahead, afrr]).solve().model

    pre_allocated = values(model.Total_power_pre_allocated)
    band_down = values(model.Band_down_Milp_AFRR)

    assert (band_down - pre_allocated).max() <= CAPACITY_BUY + TOL


def test_operational_band_limits_are_in_the_model():
    afrr = make_afrr(time_index(4))
    optimizer = PerfectOptimizer(make_system(), [make_day_ahead([0] * 4), afrr])
    model = optimizer._model_setup()

    assert hasattr(model, "reserve_up_operational_limit")
    assert hasattr(model, "reserve_down_operational_limit")


def test_band_revenue_is_not_multiplied_by_dt():
    """Band price is €/MW for availability in the interval: no dt factor (quarter-hourly data)."""
    index = time_index(4, "15min")
    afrr = make_afrr(index, p_up=50)
    system = make_system()
    model = PerfectOptimizer(system, [make_day_ahead([0] * 4, "15min"), afrr]).solve().model

    # The band may be spread unevenly (charging at 10 MW backs 20 MW up): check the total.
    band_up = values(model.Band_up_Milp_AFRR)
    revenue = pyo.value(model.Revenues_Milp_AFRR)
    assert revenue == pytest.approx(50 * band_up.sum(), abs=1e-4)
    assert revenue == pytest.approx(50 * CAPACITY_SELL * 4, abs=1e-4)


def _deterministic_down_activation():
    """bin_max, hourly data: 100 MWh activated over 100 MW of band -> probability 1 down."""
    return make_afrr(
        time_index(4),
        p_down=50,
        band_up=100,
        band_down=100,
        e_act_up=0,
        e_act_down=100,
        act="bin_max",
    )


def test_activation_requirement_parameters_are_loaded():
    optimizer = PerfectOptimizer(
        make_system(), [make_day_ahead([0] * 4), _deterministic_down_activation()]
    )
    model = optimizer._model_setup()

    assert (values(model.e_act_down_Milp_AFRR) == 1).all()
    assert (values(model.e_act_up_Milp_AFRR) == 0).all()


def test_down_activation_follows_band_down():
    system = make_system(soc_initial=0)
    model = (
        PerfectOptimizer(system, [make_day_ahead([0] * 4), _deterministic_down_activation()])
        .solve()
        .model
    )

    band_down = values(model.Band_down_Milp_AFRR)
    assert band_down.max() > TOL
    assert values(model.P_down_Milp_AFRR).tolist() == pytest.approx(band_down.tolist(), abs=TOL)


def test_rand_activation_runs():
    afrr = make_afrr(time_index(4), act="rand")
    up, down = afrr._energy_activation_requirements()
    assert len(up) == len(down) == 4


# ------------------------------------------------- 'rand': uniform share when the system activates

RAND_PERIODS = 2000


def _rand_shares(e_up, e_down):
    """aFRR 'rand' over many periods; e_up / e_down are lists repeated to RAND_PERIODS."""
    index = time_index(RAND_PERIODS, "15min")
    afrr = make_afrr(index, act="rand")
    repeat = RAND_PERIODS // len(e_up)
    afrr.datasets["e_afrr_act_up"] = series(index, e_up * repeat)
    afrr.datasets["e_afrr_act_down"] = series(index, e_down * repeat)
    up, down = afrr._energy_activation_requirements()
    return up["value"], down["value"]


def test_rand_share_is_zero_without_system_activation():
    up, down = _rand_shares([0.0], [0.0])
    assert (up == 0).all() and (down == 0).all()


def test_rand_share_is_uniform_when_the_system_activates():
    up, down = _rand_shares([10.0], [0.0])

    assert (down == 0).all()
    assert ((up >= 0) & (up < 1)).all()
    assert 0.45 < up.mean() < 0.55  # uniform in [0, 1)
    assert up.std() > 0.25  # spread, not a constant


def test_rand_does_not_use_the_reference_volume():
    # A tiny activated energy over a huge band still gives a uniform share.
    up, _ = _rand_shares([1e-3], [0.0])
    assert 0.45 < up.mean() < 0.55


def test_rand_activates_one_direction_when_the_system_activates_both():
    up, down = _rand_shares([10.0], [10.0])

    assert not ((up > 0) & (down > 0)).any()
    assert 0.4 < (up > 0).mean() < 0.6  # 50/50 between directions
    assert ((up > 0) | (down > 0)).mean() > 0.99


def test_rand_follows_the_system_period_by_period():
    up, down = _rand_shares([10.0, 0.0, 0.0, 0.0], [0.0, 0.0, 10.0, 0.0])

    positions = pd.Series(range(RAND_PERIODS)) % 4
    assert (up[(positions != 0).to_numpy()] == 0).all()
    assert (down[(positions != 2).to_numpy()] == 0).all()


# ------------------------------------------------- band backed by the unit, not only the grid
# Market rule: the band offered cannot exceed what the unit could deliver if fully activated.


def _small_battery_system(efficiency: float = 1.0, soc_initial: float = 0.5) -> System:
    """10 MW grid, 10 MWh / 2.5 MW battery (TODO.md example)."""
    system = System(capacity_buy=10, capacity_sell=10, efficiency=efficiency)
    system.add_module(Battery(capacity=10, rte=1.0, c_rate=0.25, soc_initial=soc_initial, name="b"))
    return system


def test_band_up_is_limited_by_battery_power():
    # aFRR only: no energy schedule, so the band is the battery power (the grid allows 10 MW).
    afrr = make_afrr(time_index(4), p_up=50)
    model = PerfectOptimizer(_small_battery_system(), [afrr]).solve().model

    band = values(model.Band_up_Milp_AFRR)
    assert band.tolist() == pytest.approx([2.5] * len(band), abs=TOL)


def test_band_down_is_limited_by_battery_power():
    afrr = make_afrr(time_index(4), p_down=50)
    model = PerfectOptimizer(_small_battery_system(), [afrr]).solve().model

    band = values(model.Band_down_Milp_AFRR)
    assert band.tolist() == pytest.approx([2.5] * len(band), abs=TOL)


def test_band_up_can_swing_a_charging_battery():
    """A battery scheduled to charge at 2.5 MW can deliver 5 MW up: stop charging and discharge.

    Buying in day-ahead is free here, so the optimum charges and offers twice the battery power.
    """
    afrr = make_afrr(time_index(4), p_up=50)
    model = PerfectOptimizer(_small_battery_system(), [make_day_ahead([0] * 4), afrr]).solve().model

    pre_allocated = values(model.Total_power_pre_allocated)
    band_up = values(model.Band_up_Milp_AFRR)
    assert (band_up + pre_allocated).max() <= 2.5 + TOL
    assert band_up.max() <= 5 + TOL


def test_band_up_counts_the_energy_already_sold():
    # Selling 1 MW in day-ahead leaves 1.5 MW of battery power for the upward band.
    afrr = make_afrr(time_index(4), p_up=50)
    day_ahead = make_day_ahead([100] * 4)
    system = _small_battery_system()
    model = PerfectOptimizer(system, [day_ahead, afrr]).solve().model

    pre_allocated = values(model.Total_power_pre_allocated)
    band_up = values(model.Band_up_Milp_AFRR)
    assert (band_up + pre_allocated).max() <= 2.5 + TOL


def test_band_up_includes_pv_output_and_efficiency():
    from powersim import Photovoltaic

    system = _small_battery_system(efficiency=0.9)
    pv = Photovoltaic.from_profile(
        pd.DataFrame({"power": [0.0, 2.0, 4.0, 0.0]}, index=time_index(4)),
        peak_power=max(max([0.0, 2.0, 4.0, 0.0]), 1),
        name="pv",
    )
    system.add_module(pv)
    afrr = make_afrr(time_index(4), p_up=50)

    model = PerfectOptimizer(system, [make_day_ahead([0] * 4), afrr]).solve().model

    capability = pd.Series([0.9 * (2.5 + g) for g in (0.0, 2.0, 4.0, 0.0)], index=time_index(4))
    band_up = values(model.Band_up_Milp_AFRR)
    used = band_up + values(model.Total_power_pre_allocated)
    assert (used - capability).max() <= 1e-6
    assert (used - capability).abs().min() <= 1e-6  # binding: band is worth more than energy


def test_plant_without_assets_offers_no_band():
    system = System(capacity_buy=0, capacity_sell=5, efficiency=0.98)
    afrr = make_afrr(time_index(4), p_up=50, p_down=50)

    model = PerfectOptimizer(system, [make_day_ahead([100] * 4), afrr]).solve().model

    assert values(model.Band_up_Milp_AFRR).max() == pytest.approx(0, abs=TOL)
    assert values(model.Band_down_Milp_AFRR).max() == pytest.approx(0, abs=TOL)
    assert pyo.value(model.objective) == pytest.approx(0, abs=TOL)


# ------------------------------------------------- activation probability = energy / (band x dt)


@pytest.mark.parametrize(("freq", "energy"), [("15min", 25.0), ("1h", 100.0)])
def test_full_activation_probability_depends_on_period_length(freq, energy):
    """100 MW of band delivers 25 MWh in a quarter hour and 100 MWh in an hour: probability 1."""
    afrr = make_afrr(time_index(4, freq), band_up=100, e_act_up=energy, act="bin_prop")

    up, down = afrr._energy_activation_requirements()

    assert up["value"].tolist() == pytest.approx([1.0] * 4)
    assert down["value"].tolist() == pytest.approx([0.0] * 4)


def test_hourly_partial_activation_is_not_multiplied_by_four():
    # 25 MWh in an hour over 100 MW = 0.25 (the old formula 4 * e / band gave 1).
    afrr = make_afrr(time_index(400, "1h"), band_up=100, e_act_up=25, act="bin_prop")

    up, _ = afrr._energy_activation_requirements()

    shares = up["value"]
    assert set(shares.round(9).unique()) <= {0.0, 0.25}
    assert 0.15 < (shares > 0).mean() < 0.35  # activated with probability 0.25


def test_unknown_activation_type_raises():
    """Checked when the market is created, not later when the optimizer solves."""
    with pytest.raises(ValueError, match="act must be one of"):
        make_afrr(time_index(4), act="always")


# ------------------------------------------------- reproducible activations (seed)


def _shares(market):
    up, down = market._energy_activation_requirements()
    return up["value"].tolist(), down["value"].tolist()


@pytest.mark.parametrize("act", ["bin_prop", "bin_max", "rand"])
def test_default_seed_gives_the_same_activations(act):
    index = time_index(500, "15min")
    first = make_afrr(index, band_up=100, e_act_up=10, band_down=100, e_act_down=10, act=act)
    second = make_afrr(index, band_up=100, e_act_up=10, band_down=100, e_act_down=10, act=act)

    assert _shares(first) == _shares(second)
    assert _shares(first) == _shares(first)  # also when drawn twice on the same market


def test_different_seeds_give_different_activations():
    index = time_index(500, "15min")
    kwargs = {"band_up": 100, "e_act_up": 10, "act": "rand"}

    assert _shares(make_afrr(index, seed=1, **kwargs)) != _shares(
        make_afrr(index, seed=2, **kwargs)
    )


def test_seed_none_draws_differently_every_time():
    index = time_index(500, "15min")
    market = make_afrr(index, band_up=100, e_act_up=10, act="rand", seed=None)

    assert _shares(market) != _shares(market)


def test_afrr_and_mfrr_with_the_same_seed_draw_independently():
    index = time_index(500, "15min")
    afrr = make_afrr(index, band_up=100, e_act_up=10, act="rand")
    mfrr = make_mfrr(index, ref_up=100, e_act_up=10, act="rand")

    assert _shares(afrr)[0] != _shares(mfrr)[0]


def test_the_seed_is_stored_in_the_run():
    afrr = make_afrr(time_index(4), p_up=5, act="bin_max", seed=7)
    optimizer = PerfectOptimizer(make_system(), [make_day_ahead([0] * 4), afrr]).solve()

    run = optimizer.results.to_run(label="seed")
    params = next(m["params"] for m in run.inputs["markets"] if m["type"] == "AFRR")
    assert params["seed"] == 7


def test_same_seed_gives_the_same_simulation():
    def objective():
        afrr = make_afrr(
            time_index(24),
            p_up=5,
            p_act_up=120,
            band_up=100,
            e_act_up=40,
            band_down=100,
            e_act_down=40,
            act="bin_prop",
        )
        model = PerfectOptimizer(make_system(), [make_day_ahead([50] * 24), afrr]).solve().model
        return pyo.value(model.objective)

    assert objective() == pytest.approx(objective(), abs=1e-9)


def test_activation_probability_without_reference_is_zero_and_capped_at_one():
    """No published band (0) with activated energy, and energy above the band: shares in [0, 1]."""
    index = time_index(2)
    afrr = make_afrr(index, act="bin_prop")
    afrr.datasets["band_afrr_up"] = series(index, [0.0, 10.0])
    afrr.datasets["e_afrr_act_up"] = series(index, [5.0, 50.0])

    up, _ = afrr._energy_activation_requirements()

    assert up["value"].tolist() == [0.0, 1.0]
