"""aFRR band guarantee (hours_up / hours_down): the band must be deliverable if fully activated.

Batteries keep the energy of the band on top of their program (SOC trajectory in the window);
each generator backs, in every period of the window, what it produces (down) or curtails (up).
"""

import pandas as pd
import pytest
from conftest import TOL, make_afrr, make_day_ahead, time_index, values

from powersim import AFRR, Battery, PerfectOptimizer, Photovoltaic, System
from powersim.optimizers.presetup import guarantee_windows


def make_pv(power: list[float]) -> Photovoltaic:
    pv = Photovoltaic.from_profile(
        pd.DataFrame({"power": power}, index=time_index(len(power))),
        peak_power=max(max(power), 1),
        name="pv",
    )
    return pv


def solve(system, markets):
    return PerfectOptimizer(system, markets).solve().model


# ------------------------------------------------------------------ windows


def test_guarantee_windows_cover_the_hours_and_are_cut_at_the_end():
    index = pd.date_range("2025-01-01", periods=8, freq="15min", tz="UTC")

    pairs = guarantee_windows(index, 1.5)

    first = [p for p in pairs if p[0] == index[0]]
    assert [tau for _, tau, _ in first] == list(index[:6])
    assert first[-1][2] == pytest.approx(1.5)  # from the start of t to the end of tau
    last = [p for p in pairs if p[0] == index[-1]]
    assert len(last) == 1 and last[0][2] == pytest.approx(0.25)


@pytest.mark.parametrize("param", ["hours_up", "hours_down"])
def test_guarantee_hours_must_not_be_negative(param):
    with pytest.raises(ValueError, match=f"{param} must be >= 0 or None"):
        AFRR(**{param: -1})


@pytest.mark.parametrize("param", ["hours_up", "hours_down"])
def test_zero_guarantee_hours_disable_the_guarantee(param):
    assert getattr(AFRR(**{param: 0}), f"_{param}") is None


def test_guarantee_hours_default_to_one_and_a_half():
    market = AFRR()
    assert market._hours_up == market._hours_down == 1.5


# ------------------------------------------------------------------ generators


def test_pv_selling_3_mw_backs_3_mw_down_and_nothing_up():
    """PV producing and selling 3 MW, access 5/5: 3 MW of down band (curtailing), 0 up."""
    system = System(capacity_buy=5, capacity_sell=5, efficiency=1)
    system.add_module(make_pv([3.0] * 4))
    afrr = make_afrr(time_index(4), p_up=10, p_down=10)

    model = solve(system, [make_day_ahead([50] * 4), afrr])

    assert values(model.Band_down_Milp_AFRR).tolist() == pytest.approx([3.0] * 16, abs=TOL)
    assert values(model.Band_up_Milp_AFRR).max() <= TOL
    assert values(model.Band_down_pv_Milp_AFRR).tolist() == pytest.approx([3.0] * 16, abs=TOL)


def test_pv_band_down_is_the_lowest_production_of_the_window():
    """PV stops after 2 h: from 01:45 the 1.5 h window reaches the hour without production."""
    system = System(capacity_buy=5, capacity_sell=5, efficiency=1)
    system.add_module(make_pv([3.0, 3.0, 0.0, 0.0]))
    afrr = make_afrr(time_index(4), p_down=10)

    model = solve(system, [make_day_ahead([50] * 4), afrr])

    band = values(model.Band_down_Milp_AFRR).tolist()
    assert band[:3] == pytest.approx([3.0] * 3, abs=TOL)  # 00:00-00:30: window ends by 02:00
    assert max(band[3:]) <= TOL  # 00:45 on: the window reaches 02:00, no production


def test_pv_down_activation_does_not_cancel_its_own_band():
    """A down activation delivered by curtailing keeps the band that caused it."""
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1)
    system.add_module(make_pv([4.0] * 4))
    afrr = make_afrr(time_index(4), p_down=100, band_down=4, e_act_down=4, act="bin_max")

    model = solve(system, [make_day_ahead([50] * 4), afrr])

    assert values(model.Band_down_Milp_AFRR).min() >= 4 - TOL


def test_generator_bands_exist_only_with_afrr():
    def system():
        s = System(capacity_buy=5, capacity_sell=5, efficiency=1)
        s.add_module(make_pv([3.0] * 4))
        return s

    without = solve(system(), [make_day_ahead([50] * 4)])
    with_afrr = solve(system(), [make_day_ahead([50] * 4), make_afrr(time_index(4))])

    assert not hasattr(without, "Band_down_pv_Milp_AFRR")
    assert hasattr(with_afrr, "Band_down_pv_Milp_AFRR")


# ------------------------------------------------------------------ batteries


def battery_system(capacity_buy: float = 10) -> System:
    system = System(capacity_buy=capacity_buy, capacity_sell=10, efficiency=1)
    # 10 MWh / 5 MW at half charge: 5 MWh available each way.
    system.add_module(Battery(capacity=10, rte=1, c_rate=0.5, soc_initial=0.5, name="bat"))
    return system


@pytest.mark.parametrize(("hours", "expected"), [(1.5, 5 / 1.5), (1.0, 5.0), (None, 5.0), (0, 5.0)])
def test_battery_band_up_needs_the_energy_for_the_hours(hours, expected):
    afrr = make_afrr(time_index(4), p_up=10, hours_up=hours)

    model = solve(battery_system(), [afrr])

    assert values(model.Band_up_Milp_AFRR).iloc[0] == pytest.approx(expected, abs=1e-5)


def test_battery_band_down_needs_room_for_the_hours():
    afrr = make_afrr(time_index(4), p_down=10, hours_down=2.0)

    model = solve(battery_system(), [afrr])

    assert values(model.Band_down_Milp_AFRR).iloc[0] == pytest.approx(5 / 2.0, abs=1e-5)


@pytest.mark.parametrize(("hours", "expected"), [(1.5, 2.5 / 1.5), (None, 5.0), (0, 5.0)])
def test_battery_band_up_keeps_the_energy_committed_in_the_energy_markets(hours, expected):
    """It sells 5 MW in day-ahead from 01:00 (can't charge: no grid purchases). At 00:00 the
    1.5 h window ends at 01:30, when only 2.5 MWh are left: band up 2.5 / 1.5, not 5 / 1.5."""
    afrr = make_afrr(time_index(4), p_up=1, hours_up=hours)

    model = solve(battery_system(capacity_buy=0), [make_day_ahead([0, 1000, 0, 0]), afrr])

    assert values(model.Band_up_Milp_AFRR).iloc[0] == pytest.approx(expected, abs=1e-5)


def test_plant_without_assets_offers_no_band():
    system = System(capacity_buy=5, capacity_sell=5, efficiency=1)

    model = solve(system, [make_afrr(time_index(4), p_up=10, p_down=10)])

    assert values(model.Band_up_Milp_AFRR).max() <= TOL
    assert values(model.Band_down_Milp_AFRR).max() <= TOL
