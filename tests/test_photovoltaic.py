"""Photovoltaic: production from PVGIS (faked, no network) and from user profiles."""

import typing
import warnings

import numpy as np
import pandas as pd
import pvlib
import pytest

import powersim.assets.modules as modules
import powersim.utils.cache as cache
from powersim import Photovoltaic, System
from powersim.assets.modules import profile_step, quarter_hourly, typical_year
from powersim.optimizers.presetup import align_generators

FIXED_FACTOR = modules.PERFORMANCE_FACTOR[None]


def fake_irradiance(index: pd.DatetimeIndex) -> np.ndarray:
    """Plane-of-array irradiance (W/m2) by calendar hour (minutes ignored): the same every
    year, a bell from 6 to 18 UTC whose peak changes with the date."""
    date = (index.month - 1) * 31 + index.day  # same value for a date in leap and other years
    season = 0.7 + 0.3 * np.sin(np.pi * (date - 80) / 183)
    bell = np.clip(np.sin(np.pi * (index.hour - 6) / 12), 0, None)
    return 1000 * season * bell


@pytest.fixture
def pvgis(monkeypatch, tmp_path):
    """Fake ``pvlib.iotools.get_pvgis_hourly`` (instantaneous SARAH stamps at HH:10, years
    2019-2020) and an empty disk cache. Returns the list of calls (their keyword arguments)."""
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(cache, "LAST_CLEANUP_FILE", tmp_path / ".last_cleanup")
    calls = []

    def get_pvgis_hourly(latitude, longitude, start=None, end=None, **kwargs):
        calls.append({"latitude": latitude, "longitude": longitude, **kwargs})
        index = pd.date_range("2019-01-01 00:10", "2020-12-31 23:10", freq="h", tz="UTC")
        return pd.DataFrame({"poa_global": fake_irradiance(index)}, index=index), {}

    monkeypatch.setattr("pvlib.iotools.get_pvgis_hourly", get_pvgis_hourly)
    return calls


def utc_hours(start: str, periods: int, freq: str = "1h") -> pd.DatetimeIndex:
    return pd.date_range(start, periods=periods, freq=freq, tz="UTC")


def hourly_year(year: int, tz: str | None = "UTC") -> pd.DatetimeIndex:
    return pd.date_range(f"{year}-01-01", f"{year}-12-31 23:00", freq="h", tz=tz)


def elevation(index: pd.DatetimeIndex, latitude: float, longitude: float) -> np.ndarray:
    """Sun elevation (degrees) at the middle of each quarter-hour, computed with pvlib."""
    middle = index + pd.Timedelta("7.5min")
    return pvlib.solarposition.get_solarposition(middle, latitude, longitude)[
        "apparent_elevation"
    ].to_numpy()


def fake_quarters(index: pd.DatetimeIndex) -> np.ndarray:
    """Fake PVGIS irradiance of the quarter-hours starting at ``index``: linear between the
    two HH:10 instants around the middle of each quarter-hour."""
    middle = index + pd.Timedelta("7.5min")
    before = (middle - pd.Timedelta("10min")).floor("h") + pd.Timedelta("10min")
    weight = (middle - before) / pd.Timedelta("1h")
    after = before + pd.Timedelta("1h")
    return (1 - weight) * fake_irradiance(before) + weight * fake_irradiance(after)


# ---------------------------------------------------------------------------- PVGIS


def test_pvgis_production_is_peak_times_irradiance_times_factor(pvgis):
    """Same formula as the former percentile model when every PVGIS year is equal."""
    pv = Photovoltaic(peak_power=2, latitude=40, longitude=-3).get_production()

    quarters = utc_hours("2025-06-01", 96, "15min")
    expected = 2 * fake_quarters(quarters) / 1000 * FIXED_FACTOR
    assert pv.production_on(quarters)["power"].to_numpy() == pytest.approx(expected)
    assert pv.source == "pvgis" and pv.typical_year
    assert profile_step(pv.production["power"]) == pd.Timedelta("15min")


def test_quarter_hours_interpolate_the_instantaneous_values():
    """PVGIS gives instants at HH:10: each quarter-hour takes the line between the two instants
    around its middle (so sunrise and sunset ramp); beyond the ends the nearest value holds."""
    instants = pd.Series([0.0, 60.0], index=pd.DatetimeIndex(["00:10", "01:10"]).tz_localize("UTC"))
    quarters = quarter_hourly(instants)

    assert quarters.index[0] == pd.Timestamp("00:00", tz="UTC")
    assert quarters.index[-1] == pd.Timestamp("01:45", tz="UTC")
    assert quarters.tolist() == pytest.approx([0, 12.5, 27.5, 42.5, 57.5, 60, 60, 60])


@pytest.mark.parametrize(
    ("tracker", "expected"),
    [
        (None, {"trackingtype": 0, "optimal_surface_tilt": True, "surface_azimuth": 180}),
        ("single_N_S", {"trackingtype": 1, "surface_tilt": 0}),
        ("dual", {"trackingtype": 2}),
    ],
)
def test_pvgis_request_follows_the_tracker(pvgis, tracker, expected):
    Photovoltaic(peak_power=1, latitude=37.5, longitude=-5, tracker=tracker).get_production()

    (call,) = pvgis
    assert call["latitude"] == 37.5 and call["longitude"] == -5
    assert call["raddatabase"] == "PVGIS-SARAH3"
    assert {key: call[key] for key in expected} == expected


def test_pvgis_download_is_cached_by_location_and_tracker(pvgis):
    Photovoltaic(peak_power=1, latitude=40, longitude=-3).get_production()
    Photovoltaic(peak_power=5, latitude=40, longitude=-3, name="other").get_production()
    assert len(pvgis) == 1  # peak power and name do not matter

    Photovoltaic(peak_power=1, latitude=40, longitude=-3, tracker="dual").get_production()
    assert len(pvgis) == 2


def test_performance_factor_depends_on_the_tracker(pvgis, monkeypatch):
    monkeypatch.setitem(modules.PERFORMANCE_FACTOR, "dual", 0.5)
    pv = Photovoltaic(peak_power=2, latitude=40, longitude=-3, tracker="dual")
    pv.get_production()

    quarters = utc_hours("2025-06-01", 96, "15min")
    expected = 2 * fake_quarters(quarters) / 1000 * 0.5
    assert pv.production_on(quarters)["power"].to_numpy() == pytest.approx(expected)


def test_pvgis_production_is_limited_by_the_nominal_power(pvgis):
    pv = Photovoltaic(peak_power=2, nominal_power=1, latitude=40, longitude=-3)
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # the inverter limit is expected: no warning
        pv.get_production()
    assert pv.production["power"].max() == pytest.approx(1.0)
    # What the inverter clips is kept: power + clipping = production before the limit.
    unlimited = Photovoltaic(peak_power=2, latitude=40, longitude=-3).get_production()
    assert unlimited.production["clipping"].eq(0).all()
    total = pv.production["power"] + pv.production["clipping"]
    np.testing.assert_allclose(total, unlimited.production["power"])
    assert pv.production["clipping"].max() > 0 and pv.production["clipping"].min() >= 0


def test_equivalent_hours_count_a_365_day_year(pvgis):
    pv = Photovoltaic(peak_power=2, latitude=40, longitude=-3).get_production()

    # The typical year is dated 2000 (leap): its 29 February is left out of the 365 days.
    year = pd.date_range("2000-01-01", "2000-12-31 23:45", freq="15min", tz="UTC")
    year = year[~((year.month == 2) & (year.day == 29))]
    sun_up = elevation(year, 40, -3) >= modules.MIN_SUN_ELEVATION
    expected = np.sum(2 * fake_quarters(year) * sun_up / 1000 * FIXED_FACTOR) * 0.25 / 2
    assert pv.equivalent_hours == pytest.approx(expected)


def test_no_production_with_the_sun_below_the_minimum_elevation(pvgis):
    """21 December at 40 N: the fake irradiance starts at 06:10 UTC but the sun rises about
    07:35 UTC; every quarter-hour with the sun lower than 5 degrees gives 0, the rest keep
    the interpolated PVGIS value."""
    pv = Photovoltaic(peak_power=2, latitude=40, longitude=-3).get_production()

    quarters = utc_hours("2025-12-21", 96, "15min")
    power = pv.production_on(quarters)["power"].to_numpy()
    low = elevation(quarters, 40, -3) < modules.MIN_SUN_ELEVATION
    assert low.any() and (fake_quarters(quarters)[low] > 0).any()  # the mask is exercised
    assert (power[low] == 0).all()
    unmasked = 2 * fake_quarters(quarters) / 1000 * FIXED_FACTOR
    assert power[~low] == pytest.approx(unmasked[~low], rel=1e-6)


def test_tracker_type_lists_every_tracker():
    """The ``Tracker`` Literal (editor autocompletion) offers exactly the trackers of TRACKERS."""
    assert set(typing.get_args(modules.Tracker)) | {None} == set(modules.TRACKERS)


def test_one_performance_factor_for_every_tracker():
    """One factor: the differences between trackers come from PVGIS."""
    assert len(set(modules.PERFORMANCE_FACTOR.values())) == 1
    assert set(modules.PERFORMANCE_FACTOR) == set(modules.TRACKERS)


def test_get_production_needs_the_location():
    with pytest.raises(ValueError, match="latitude and longitude are needed"):
        Photovoltaic(peak_power=1).get_production()


def test_typical_year_is_the_mean_of_every_year():
    index = pd.date_range("2019-01-01", "2020-12-31 23:00", freq="h", tz="UTC")
    irradiance = pd.Series(np.where(index.year == 2019, 100.0, 300.0), index=index)

    year = typical_year(irradiance)
    assert len(year) == 366 * 24  # 29 February from the leap year
    assert year[~((year.index.month == 2) & (year.index.day == 29))].eq(200.0).all()
    assert year[(year.index.month == 2) & (year.index.day == 29)].eq(300.0).all()


# ------------------------------------------------------------------------- profiles


def test_undated_year_starts_on_1_january_local_time():
    values = np.arange(8760, dtype=float)
    pv = Photovoltaic.from_profile(values, peak_power=10_000)

    assert pv.typical_year and pv.source == "profile"
    # 2025-01-01 00:00 UTC is 01:00 CET: the second value of the year.
    laid = pv.production_on(utc_hours("2025-01-01", 3))["power"]
    assert laid.tolist() == [1.0, 2.0, 3.0]


def test_undated_profile_needs_a_whole_year():
    with pytest.raises(ValueError, match="must be a whole year"):
        Photovoltaic.from_profile([1.0] * 100, peak_power=1)


def test_whole_year_is_the_typical_year_of_any_simulated_year():
    index = hourly_year(2023)
    power = pd.Series(index.dayofyear + index.hour / 100, index=index, dtype=float)
    pv = Photovoltaic.from_profile(power, peak_power=1000)

    laid = pv.production_on(utc_hours("2030-07-04 12:00", 1))["power"]
    assert laid.iloc[0] == pytest.approx(power[pd.Timestamp("2023-07-04 12:00", tz="UTC")])


def test_simulated_leap_day_takes_28_february_of_a_common_year():
    index = hourly_year(2023)
    power = pd.Series(index.dayofyear.astype(float), index=index)
    pv = Photovoltaic.from_profile(power, peak_power=1000)

    laid = pv.production_on(utc_hours("2024-02-28", 72))["power"]
    assert laid.tolist() == [59.0] * 48 + [60.0] * 24  # 28 Feb, 29 Feb (= 28 Feb), 1 Mar


def test_leap_year_profile_in_a_common_year_skips_29_february():
    index = hourly_year(2024)
    power = pd.Series(index.dayofyear.astype(float), index=index)
    pv = Photovoltaic.from_profile(power, peak_power=1000)

    laid = pv.production_on(utc_hours("2025-02-28", 48))["power"]
    assert laid.tolist() == [59.0] * 24 + [61.0] * 24  # 28 Feb, then 1 Mar of 2024
    leap = pv.production_on(utc_hours("2028-02-29", 24))["power"]
    assert leap.eq(60.0).all()


def test_naive_dates_are_cet_all_year():
    """Without time zone the profile is CET (UTC+1, no daylight saving, as PVsyst exports):
    12:00 is 11:00 UTC in winter and in summer."""
    index = hourly_year(2024, tz=None)
    power = pd.Series(np.where(index.hour == 12, 5.0, 0.0), index=index)
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # a clean CET year gives no warning
        pv = Photovoltaic.from_profile(power, peak_power=10)

    assert pv.typical_year
    winter = pv.production_on(utc_hours("2025-01-15", 24))["power"]
    summer = pv.production_on(utc_hours("2025-07-15", 24))["power"]
    assert winter.idxmax().hour == 11
    assert summer.idxmax().hour == 11


def test_repeated_timestamps_warn_and_keep_the_first_value():
    index = utc_hours("2025-03-01", 4).insert(2, pd.Timestamp("2025-03-01 01:00", tz="UTC"))
    power = pd.Series([1.0, 2.0, 9.0, 3.0, 4.0], index=index)

    with pytest.warns(UserWarning, match=r"1 repeated timestamp"):
        pv = Photovoltaic.from_profile(power, peak_power=10)
    assert pv.production["power"].tolist() == [1.0, 2.0, 3.0, 4.0]


def test_a_local_time_export_with_daylight_saving_warns_and_is_read():
    """A year exported in Madrid local time: the March hour is missing and the October one
    repeated. Read as CET, it warns twice (repeated, missing) and becomes a whole year."""
    clock = hourly_year(2024, tz="Europe/Madrid").tz_localize(None)
    power = pd.Series(1.0, index=clock)

    with pytest.warns(UserWarning) as record:
        pv = Photovoltaic.from_profile(power, peak_power=10)
    messages = " ".join(str(w.message) for w in record)
    assert "repeated timestamp" in messages and "misses 1 timestamp" in messages
    assert pv.typical_year


def test_more_than_one_missing_hour_without_time_zone_is_rejected():
    index = hourly_year(2024, tz=None).delete([100, 101])
    with pytest.raises(ValueError, match="2 missing timestamps"):
        Photovoltaic.from_profile(pd.Series(1.0, index=index), peak_power=10)


def test_profile_shorter_than_a_year_must_cover_the_simulation():
    power = pd.Series([1.0, 2.0, 3.0, 4.0], index=utc_hours("2025-03-01", 4))
    pv = Photovoltaic.from_profile(power, peak_power=5)
    assert not pv.typical_year and pv.equivalent_hours is None

    laid = pv.production_on(utc_hours("2025-03-01 01:00", 8, "15min"))["power"]
    assert laid.tolist() == [2.0] * 4 + [3.0] * 4

    with pytest.raises(ValueError, match="must cover the simulated period"):
        pv.production_on(utc_hours("2025-03-01 02:00", 3))


def test_profile_longer_than_a_year_is_rejected():
    index = pd.date_range("2024-01-01", "2025-01-01", freq="h", tz="UTC")
    with pytest.raises(ValueError, match="more than one year"):
        Photovoltaic.from_profile(pd.Series(1.0, index=index), peak_power=1)


@pytest.mark.parametrize(
    ("power", "message"),
    [
        (pd.Series([1.0, -0.1], index=utc_hours("2025-01-01", 2)), "must be >= 0"),
        (pd.Series([1.0, np.nan], index=utc_hours("2025-01-01", 2)), "missing values"),
        (pd.Series([1.0, 2.0, 3.0], index=utc_hours("2025-01-01", 3, "10min")), "hourly"),
        (pd.Series(1.0, index=utc_hours("2025-01-01", 4).delete(2)), "missing timestamps"),
        (pd.DataFrame({"a": [1.0, 2.0], "b": [1.0, 2.0]}), "'power' column"),
    ],
)
def test_invalid_profiles_are_rejected(power, message):
    with pytest.raises(ValueError, match=message):
        Photovoltaic.from_profile(power, peak_power=5)


def test_profile_is_clipped_at_the_nominal_power_without_changing_the_user_data():
    power = pd.DataFrame({"power": [1.0, 6.0, 2.0]}, index=utc_hours("2025-01-01", 3))
    original = power.copy()

    with pytest.warns(UserWarning, match=r"clipped \(1\.000 MWh\)"):
        pv = Photovoltaic.from_profile(power, peak_power=6, nominal_power=5)

    assert pv.production["power"].tolist() == [1.0, 5.0, 2.0]
    assert pv.production["clipping"].tolist() == [0.0, 1.0, 0.0]
    pd.testing.assert_frame_equal(power, original)


def test_alignment_lays_the_production_on_the_model_index():
    year = hourly_year(2023)
    pv = Photovoltaic.from_profile(pd.Series(year.hour.astype(float), index=year), peak_power=30)
    system = System(capacity_buy=0, capacity_sell=10, efficiency=1).add_module(pv)

    index = utc_hours("2025-05-05 10:00", 8, "15min")
    align_generators(system, index)

    assert pv.production.index.equals(index)
    assert pv.production["power"].tolist() == [10.0] * 4 + [11.0] * 4
    assert pv.production["clipping"].tolist() == [0.0] * 8


def test_clipping_is_laid_on_the_model_index_with_the_power():
    """Typical year (hour of the day as MW) through a 10 MW inverter: from 11:00 the clipped
    MW are laid with the power, by calendar date and time."""
    year = hourly_year(2023)
    profile = pd.Series(year.hour.astype(float), index=year)
    with pytest.warns(UserWarning, match="clipped"):
        pv = Photovoltaic.from_profile(profile, peak_power=30, nominal_power=10)

    laid = pv.production_on(utc_hours("2025-05-05 10:00", 3))

    assert laid.columns.tolist() == ["power", "clipping"]
    assert laid["power"].tolist() == [10.0, 10.0, 10.0]
    assert laid["clipping"].tolist() == [0.0, 1.0, 2.0]


def test_production_on_needs_a_production():
    with pytest.raises(ValueError, match="has no production"):
        Photovoltaic(peak_power=1).production_on(utc_hours("2025-01-01", 2))


# --------------------------------------------------------------------------- names


def test_default_names():
    assert Photovoltaic(peak_power=6).name == "PV6N6"
    located = Photovoltaic(peak_power=6, nominal_power=5, latitude=40, longitude=-3)
    assert located.name == "PV6N5TfixedLAT40LON-3"
    tracked = Photovoltaic(peak_power=6, latitude=40, longitude=-3, tracker="single_N_S")
    assert tracked.name == "PV6N6Tsingle_N_SLAT40LON-3"
    profile = pd.Series(1.0, index=utc_hours("2025-01-01", 2))
    assert Photovoltaic.from_profile(profile, peak_power=2, name="plant").name == "plant"
