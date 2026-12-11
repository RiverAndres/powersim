"""Parameter checks of the modules: impossible values and incoherent combinations fail in the
constructor (instead of an infeasible model); ignored or never-binding parameters warn."""

import warnings

import pytest

from powersim import Battery, Photovoltaic, System


def battery(**kwargs) -> Battery:
    params = {"capacity": 10, "rte": 0.9, "c_rate": 0.5} | kwargs
    return Battery(**params)


# ------------------------------------------------------------------ impossible single values


@pytest.mark.parametrize(
    ("param", "value", "message"),
    [
        ("capacity", 0, "capacity must be > 0"),
        ("capacity", -5, "capacity must be > 0"),
        ("c_rate", 0, "c_rate must be > 0"),
        ("rte", 0, r"rte must be in \(0, 1\]"),
        ("rte", 1.1, r"rte must be in \(0, 1\]"),
        ("dod", 0, r"dod must be in \(0, 1\]"),
        ("soc_max", 1.2, r"soc_max must be in \(0, 1\]"),
        ("soc_initial", -0.1, r"soc_initial must be in \[0, 1\]"),
        ("max_cycles_day", 0, "max_cycles_day must be > 0"),
        ("max_cycles_day_yearly_avg", -1, "max_cycles_day_yearly_avg must be > 0"),
        ("resting_period", -0.5, "resting_period must be >= 0"),
        ("min_power_output", -1, "min_power_output must be >= 0"),
    ],
)
def test_battery_rejects_impossible_values(param, value, message):
    with pytest.raises(ValueError, match=message):
        battery(**{param: value})


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"efficiency": 0}, r"efficiency must be in \(0, 1\]"),
        ({"efficiency": 1.5}, r"efficiency must be in \(0, 1\]"),
        ({"capacity_buy": -1}, "capacity_buy must be >= 0"),
        ({"capacity_sell": -1}, "capacity_sell must be >= 0"),
    ],
)
def test_system_rejects_impossible_values(kwargs, message):
    params = {"capacity_buy": 5, "capacity_sell": 5, "efficiency": 0.98} | kwargs
    with pytest.raises(ValueError, match=message):
        System(**params)


def test_system_accepts_no_grid_purchases():
    """capacity_buy = 0 is allowed: the markets that need buying are simply unusable."""
    assert System(capacity_buy=0, capacity_sell=5, efficiency=1).capacity_buy == 0


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"peak_power": 0}, "peak_power must be > 0"),
        ({"nominal_power": -1}, "nominal_power must be > 0"),
        ({"latitude": 95}, r"latitude must be in \[-90, 90\]"),
        ({"longitude": 200}, r"longitude must be in \[-180, 180\]"),
        ({"longitude": None}, "both latitude and longitude"),
        ({"tracker": "N-S"}, "tracker must be one of"),
    ],
)
def test_photovoltaic_rejects_impossible_values(kwargs, message):
    params = {"peak_power": 6, "latitude": 41, "longitude": -0.5} | kwargs
    with pytest.raises(ValueError, match=message):
        Photovoltaic(**params)


# ------------------------------------------------------------------ incoherent SOC ranges


def test_initial_soc_below_the_minimum_soc_is_rejected():
    """dod = 0.9 leaves a 0.1 minimum SOC: starting at the default 0 is infeasible."""
    with pytest.raises(ValueError, match=r"soc_initial = 0 must be within .*\[0.1, 1\]"):
        battery(dod=0.9)


def test_initial_soc_above_soc_max_is_rejected():
    with pytest.raises(ValueError, match="soc_initial = 0.9 must be within"):
        battery(soc_max=0.8, soc_initial=0.9)


def test_initial_soc_within_the_range_is_accepted():
    assert battery(dod=0.9, soc_initial=0.1).soc_initial == 0.1


def test_empty_soc_range_is_rejected():
    with pytest.raises(ValueError, match="Empty SOC range"):
        battery(dod=0.3, soc_max=0.6, soc_initial=0.65)


@pytest.mark.parametrize("rsoc", [(0.02, 0.05, "yearly"), (0.95, 0.99, "monthly")])
def test_rsoc_outside_the_usable_soc_range_is_rejected(rsoc):
    with pytest.raises(ValueError, match="does not overlap the usable SOC range"):
        battery(dod=0.9, soc_max=0.9, soc_initial=0.5, rsoc=rsoc)


def test_rsoc_overlapping_the_usable_range_is_accepted():
    assert battery(dod=0.9, soc_initial=0.5, rsoc=(0.05, 0.3, "yearly")).rsoc is not None


def test_rsoc_bounds_must_be_fractions():
    with pytest.raises(ValueError, match="rsoc bound must be in"):
        battery(rsoc=(0.3, 1.5, "yearly"))


# ------------------------------------------------------------------ warnings


@pytest.mark.parametrize(
    "cycles",
    [
        {"max_cycles_day": 1, "max_cycles_day_yearly_avg": 1.5},
        {"max_cycles_day": 2, "max_cycles_day_monthly_avg": 2.5},
        {"max_cycles_day_monthly_avg": 1, "max_cycles_day_yearly_avg": 1.2},
    ],
)
def test_cycle_limits_out_of_order_warn(cycles):
    with pytest.warns(UserWarning, match="daily >= monthly average >= yearly average"):
        battery(**cycles)


def test_cycle_limits_in_order_do_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        battery(max_cycles_day=2, max_cycles_day_monthly_avg=1.8, max_cycles_day_yearly_avg=1.5)


def test_min_power_output_without_rsoc_warns():
    with pytest.warns(UserWarning, match="min_power_output is only applied with rsoc"):
        battery(min_power_output=0.5)


def test_add_module_rejects_other_objects():
    """Before it silently ignored them: a typo or a wrong object left the plant without it."""
    with pytest.raises(TypeError, match="Battery or a Photovoltaic"):
        System(capacity_buy=1, capacity_sell=1, efficiency=1).add_module("battery")


@pytest.mark.parametrize(
    "rsoc", [(0.2, None, "monthly"), (0.2, 0.6, "weekly"), (0.2, 0.6, None), (0.2, 0.6)]
)
def test_malformed_rsoc_is_rejected(rsoc):
    """Before, a missing bound failed later inside the model and any other period was monthly."""
    with pytest.raises(ValueError, match="rsoc must be"):
        battery(rsoc=rsoc)


def test_add_module_rejects_a_repeated_name():
    """Two modules with the same name: the model would fail later."""
    system = System(capacity_buy=1, capacity_sell=1, efficiency=1).add_module(battery(name="a"))
    pv = {"peak_power": 6, "latitude": 41, "longitude": -0.5}
    with pytest.raises(ValueError, match="already has a module named"):
        system.add_module(Photovoltaic(**pv, name="a"))
    system.add_module(Photovoltaic(**pv, name="b"))
    assert len(system.generators) == 1


def test_add_module_rejects_a_second_battery():
    """Only one battery per system in version 0.2.0 (user, 2026-12-11)."""
    system = System(capacity_buy=1, capacity_sell=1, efficiency=1).add_module(battery())
    with pytest.raises(ValueError, match="supports only 1 battery per system"):
        system.add_module(battery(name="second"))
    assert len(system.batteries) == 1
