import copy
import warnings
from typing import Literal

import numpy as np
import pandas as pd
import pvlib

from ..utils.cache import df_cache


class Module:
    """
    Base module, all the common properties in modules are located here.
    """

    @classmethod
    def from_module(cls, other):
        new = cls.__new__(cls)
        new.__dict__.update(copy.deepcopy(other.__dict__))
        return new


# Dates without a time zone are read in this zone, the same convention as esios_request.
LOCAL_TZ = "Europe/Madrid"

# PVGIS request parameters of each tracker type (``Photovoltaic(tracker=...)``).
TRACKERS: dict[str | None, dict] = {
    None: {"trackingtype": 0, "optimal_surface_tilt": True, "surface_azimuth": 180},  # fixed
    "single_axis": {"trackingtype": 1, "surface_tilt": 0},  # horizontal north-south axis
    "dual_axis": {"trackingtype": 2},
}

# Share of the plane-of-array irradiance turned into AC output (temperature, soiling, wiring,
# inverter...). One factor for every tracker type: PVGIS gives the differences between them.
PERFORMANCE_FACTOR: dict[str | None, float] = {
    None: 0.770,
    "single_axis": 0.770,
    "dual_axis": 0.770,
}

# Steps accepted in a production profile: the model is quarter-hourly.
PROFILE_STEPS = (pd.Timedelta("15min"), pd.Timedelta("30min"), pd.Timedelta("1h"))

# Undated profiles: a whole year by its length (values, step, year used to date it).
UNDATED_YEARS = {
    8760: ("1h", 2001),
    8784: ("1h", 2000),
    35040: ("15min", 2001),
    35136: ("15min", 2000),
}

PVGIS_CACHE_SECONDS = 30 * 86400


# Resolution of the PVGIS production: the model's (quarter-hourly).
PVGIS_STEP = pd.Timedelta("15min")

# PVGIS production is 0 while the sun is lower than this (degrees above the horizon, with
# refraction, at the middle of each quarter-hour). User, 2026-11-23: the interpolated PVGIS
# values and its ideal tracker overstate the output with a grazing sun (before sunrise even).
MIN_SUN_ELEVATION = 5.0


@df_cache(ttl_seconds=PVGIS_CACHE_SECONDS)
def pvgis_instants(latitude: float, longitude: float, tracker: str | None) -> pd.DataFrame:
    """Plane-of-array irradiance (W/m2, column ``irradiance``) of every year of PVGIS-SARAH3 at
    the location, on the plane of ``tracker`` (see ``TRACKERS``), as PVGIS gives it: one
    instantaneous value per hour, stamped in UTC at HH:10 (SARAH). Cached on disk."""
    data, _ = pvlib.iotools.get_pvgis_hourly(
        latitude=latitude,
        longitude=longitude,
        raddatabase="PVGIS-SARAH3",
        components=False,
        usehorizon=True,
        outputformat="json",
        **TRACKERS[tracker],
    )
    return data["poa_global"].astype(float).clip(lower=0).to_frame("irradiance")


def pvgis_irradiance(latitude: float, longitude: float, tracker: str | None) -> pd.DataFrame:
    """Quarter-hourly plane-of-array irradiance (W/m2, column ``irradiance``) of every PVGIS
    year, indexed in UTC at the start of each quarter-hour: the instantaneous PVGIS values
    (``pvgis_instants``) interpolated linearly at the middle of each quarter-hour, so sunrise
    and sunset ramp up and down instead of holding the HH:10 value for the whole hour."""
    return quarter_hourly(pvgis_instants(latitude, longitude, tracker)["irradiance"]).to_frame(
        "irradiance"
    )


def quarter_hourly(instants: pd.Series) -> pd.Series:
    """``instants`` (instantaneous values, UTC) interpolated linearly at the middle of every
    quarter-hour between the first and the last instant's hours; indexed at the start of each
    quarter-hour. Beyond the first / last instant the nearest value holds."""
    grid = pd.date_range(
        instants.index[0].floor("h"),
        instants.index[-1].floor("h") + pd.Timedelta("45min"),
        freq=PVGIS_STEP,
    )
    middles = (grid + PVGIS_STEP / 2).asi8
    values = np.interp(middles, instants.index.asi8, instants.to_numpy())
    return pd.Series(values, index=grid)


def sun_elevation(index: pd.DatetimeIndex, latitude: float, longitude: float) -> np.ndarray:
    """Apparent sun elevation (degrees, with refraction) at the middle of each quarter-hour
    starting at ``index`` (UTC)."""
    middles = index + PVGIS_STEP / 2
    position = pvlib.solarposition.get_solarposition(middles, latitude, longitude)
    return position["apparent_elevation"].to_numpy()


def typical_year(irradiance: pd.Series) -> pd.Series:
    """Synthetic P50-type year: for each period of the year (month, day, hour, minute), the mean
    of every year in ``irradiance``. Dated on the leap year 2000 (UTC), so 29 February is
    included (the mean of the leap years)."""
    index = irradiance.index
    mean = irradiance.groupby([index.month, index.day, index.hour, index.minute]).mean()
    month, day, hour, minute = (mean.index.get_level_values(level) for level in range(4))
    dates = pd.to_datetime(
        {"year": 2000, "month": month, "day": day, "hour": hour, "minute": minute}, utc=True
    )
    return pd.Series(mean.to_numpy(), index=pd.DatetimeIndex(dates)).sort_index()


def profile_step(power: pd.Series) -> pd.Timedelta:
    return pd.Timedelta(power.index[1] - power.index[0])


def is_full_year(power: pd.Series) -> bool:
    """``power`` (regular, UTC) spans exactly one year: it can be used as a typical year."""
    step = profile_step(power)
    return power.index[-1] + step == power.index[0] + pd.DateOffset(years=1)


def read_profile(profile) -> pd.Series:
    """User production profile (MW) as a regular UTC series of at most one year.

    ``profile``: a Series, a one-column DataFrame (or one with a ``power`` column) or a
    sequence of numbers. Without dates it must be a whole year (8760 / 8784 hourly or 35040 /
    35136 quarter-hourly values) starting on 1 January 00:00 local time. Dates without a time
    zone are local time (``LOCAL_TZ``, as esios_request): the hours that do not exist or repeat
    at the daylight saving changes are dropped and filled in again from their neighbours (they
    fall at night).
    """
    if isinstance(profile, pd.DataFrame):
        if "power" in profile:
            profile = profile["power"]
        elif profile.shape[1] == 1:
            profile = profile.iloc[:, 0]
        else:
            raise ValueError(
                "A DataFrame profile needs a 'power' column or a single column, "
                f"got {list(profile.columns)}."
            )
    if not isinstance(profile, pd.Series):
        profile = pd.Series(np.asarray(profile, dtype=float))
    power = profile.astype(float)
    if not isinstance(power.index, pd.DatetimeIndex):
        if len(power) not in UNDATED_YEARS:
            raise ValueError(
                "A profile without dates must be a whole year: 8760 or 8784 hourly values, or "
                f"35040 or 35136 quarter-hourly values; got {len(power)}."
            )
        step, year = UNDATED_YEARS[len(power)]
        start = pd.Timestamp(year=year, month=1, day=1)
        power.index = pd.date_range(start, periods=len(power), freq=step)
    if power.isna().any():
        raise ValueError("The production profile has missing values (NaN).")
    if (power < 0).any():
        raise ValueError(
            "PV production must be >= 0: the plant consumption is not part of the generator "
            "(clip the profile at 0 if it is only measuring noise)."
        )
    if power.index.has_duplicates:
        raise ValueError("The production profile has repeated timestamps.")
    return _regular_utc(power.sort_index())


def _regular_utc(power: pd.Series) -> pd.Series:
    """``power`` on a regular UTC grid of at most one year (see ``read_profile``)."""
    local = power.index.tz is None
    if local:
        index = power.index.tz_localize(LOCAL_TZ, ambiguous="NaT", nonexistent="NaT")
        power = pd.Series(power.to_numpy(), index=index)[index.notna()]
    power.index = power.index.tz_convert("UTC")
    if len(power) < 2:
        raise ValueError("The production profile needs at least two values.")

    step = power.index.to_series().diff().mode().iloc[0]
    if step not in PROFILE_STEPS:
        raise ValueError(
            f"The production profile must be quarter-hourly, half-hourly or hourly; got {step}."
        )
    grid = pd.date_range(power.index[0], power.index[-1], freq=step)
    if not power.index.isin(grid).all():
        raise ValueError(f"The production profile is not on a regular {step} step.")
    if grid[-1] + step > grid[0] + pd.DateOffset(years=1):
        raise ValueError(
            "The production profile spans more than one year "
            f"({grid[0]} to {grid[-1]} UTC). Give at most one year: a whole year is used as "
            "the typical year of every simulated year."
        )
    missing = len(grid) - len(power)
    if missing:
        # Only the hours lost at the daylight saving changes of a local-time profile.
        offset = grid.tz_convert(LOCAL_TZ).tz_localize(None) - grid.tz_localize(None)
        changes = int((np.diff(offset.to_numpy()) != np.timedelta64(0)).sum())
        allowed = changes * int(pd.Timedelta("2h") / step) if local else 0
        if missing > allowed:
            raise ValueError(
                f"The production profile has {missing} missing timestamps on its {step} step."
            )
        power = power.reindex(grid).interpolate(method="time")
    return power


class Photovoltaic(Module):
    """
    Photovoltaic plant. Its production (MW, always >= 0) comes from one of two sources:

    - ``get_production()``: looked up in PVGIS from the location and the tracker type, as a
      synthetic P50-type year (mean of every PVGIS year, hour by hour) times a performance
      factor. A simple estimate on purpose.
    - ``Photovoltaic.from_profile(...)``: the user's own curve, for real plants or more precise
      estimates.

    A whole-year production is a typical year, repeated in every simulated year by calendar
    date (UTC, so the daylight saving changes do not move it; 29 February takes the values of
    28 February when the typical year has none). A shorter one must cover the simulated
    period.

    :param peak_power: Peak power of the modules (MWp, DC).
    :param latitude: Latitude in degrees (north positive). Needed by ``get_production``.
    :param longitude: Longitude in degrees (east positive). Needed by ``get_production``.
    :param nominal_power: Nominal power of the inverters (MW, AC); the production never exceeds
        it. Defaults to ``peak_power``.
    :param tracker: ``None`` (fixed, facing south at the PVGIS optimum tilt), ``"single_axis"``
        (horizontal north-south axis) or ``"dual_axis"``.
    :param name: Name of the plant; built from the parameters when not given.

    After the production is set:

    - ``production``: DataFrame with a ``power`` column (MW), indexed in UTC.
    - ``source``: ``"pvgis"`` or ``"profile"``.
    - ``typical_year``: the production is a whole year (repeated in every simulated year).
    - ``equivalent_hours``: annual energy over the peak power (MWh/MWp, a 365-day year), only
      for a typical year.
    """

    def __init__(
        self,
        peak_power: float,
        latitude: float | None = None,
        longitude: float | None = None,
        nominal_power: float | None = None,
        tracker: str | None = None,
        name: str | None = None,
    ):
        _positive("peak_power", peak_power)
        _positive("nominal_power", nominal_power)
        if (latitude is None) != (longitude is None):
            raise ValueError("Give both latitude and longitude, or neither.")
        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError(f"latitude must be in [-90, 90], got {latitude}.")
        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError(f"longitude must be in [-180, 180], got {longitude}.")
        if tracker not in TRACKERS:
            raise ValueError(f"tracker must be one of {list(TRACKERS)}, got {tracker!r}.")

        self.peak_power = peak_power
        self.nominal_power = nominal_power if nominal_power is not None else peak_power
        self.latitude = latitude
        self.longitude = longitude
        self.tracker = tracker
        self.name = name or self._default_name()

        self.production = None
        self.source = None
        self.typical_year = None
        self.equivalent_hours = None

    def _default_name(self) -> str:
        name = f"PV{self.peak_power}N{self.nominal_power}"
        if self.latitude is not None:
            name += f"T{self.tracker or 'fixed'}LAT{self.latitude}LON{self.longitude}"
        return name

    def __str__(self):
        return f"""\
Photovoltaic; Name {self.name} ; Peak power {self.peak_power} MWp ; Nominal power {self.nominal_power} MW ; Lat {self.latitude}º ; Lon {self.longitude}º ; Tracker {self.tracker} ; Source {self.source} ; Equivalent hours {self.equivalent_hours}\
"""

    def __repr__(self):
        return f"""\
Photovoltaic(name={self.name}, peak_power={self.peak_power}, nominal_power={self.nominal_power}, latitude={self.latitude}, longitude={self.longitude}, tracker={self.tracker}, source={self.source}, typical_year={self.typical_year}, equivalent_hours={self.equivalent_hours})\
"""

    # ------------------------------------------------------------------ production sources

    def get_production(self) -> "Photovoltaic":
        """Production from PVGIS: a quarter-hourly typical year, ``peak x irradiance / 1000 x
        factor`` limited to the nominal power, and 0 while the sun is lower than
        ``MIN_SUN_ELEVATION``. The download is cached on disk. Returns ``self``."""
        if self.latitude is None:
            raise ValueError(
                f"{self.name}: latitude and longitude are needed to look up the production in "
                "PVGIS (or use Photovoltaic.from_profile)."
            )
        irradiance = pvgis_irradiance(self.latitude, self.longitude, self.tracker)["irradiance"]
        year = typical_year(irradiance)
        year[sun_elevation(year.index, self.latitude, self.longitude) < MIN_SUN_ELEVATION] = 0.0
        power = self.peak_power * year / 1000 * PERFORMANCE_FACTOR[self.tracker]
        self.source = "pvgis"
        self._set_production(power, warn_clipping=False)
        return self

    @classmethod
    def from_profile(
        cls,
        profile,
        peak_power: float,
        nominal_power: float | None = None,
        name: str | None = None,
    ) -> "Photovoltaic":
        """Plant with the user's production profile (MW, >= 0), at most one year long (see
        ``read_profile`` for the accepted formats; dates without time zone are local time). A
        whole year is the typical year of every simulated year; a shorter profile must cover
        the simulated period. Values above the nominal power are clipped with a warning. The
        user's profile is not modified."""
        pv = cls(peak_power=peak_power, nominal_power=nominal_power, name=name)
        pv.source = "profile"
        pv._set_production(read_profile(profile), warn_clipping=True)
        return pv

    def _set_production(self, power: pd.Series, *, warn_clipping: bool) -> None:
        excess = power - self.nominal_power
        if warn_clipping and (excess > 1e-9).any():
            energy = float(excess.clip(lower=0).sum()) * profile_step(power) / pd.Timedelta("1h")
            warnings.warn(
                f"{self.name}: production above the nominal power ({self.nominal_power} MW) "
                f"clipped ({energy:.3f} MWh).",
                stacklevel=3,
            )
        power = power.clip(lower=0, upper=self.nominal_power)
        self.production = power.to_frame("power")
        self.typical_year = is_full_year(power)
        self.equivalent_hours = None
        if self.typical_year:
            feb29 = (power.index.month == 2) & (power.index.day == 29)
            hours = profile_step(power) / pd.Timedelta("1h")
            self.equivalent_hours = float(power[~feb29].sum()) * hours / self.peak_power

    # ------------------------------------------------------------------ use in the model

    def production_on(self, index: pd.DatetimeIndex) -> pd.DataFrame:
        """Production (``power`` column, MW) on the model ``index`` (time-zone aware). A typical
        year is laid by calendar date and time in UTC; a shorter profile must cover ``index``.
        Each value holds until the next one (an hourly value fills its four quarter-hours)."""
        if self.production is None:
            raise ValueError(
                f"{self.name} has no production: call get_production() or build it with "
                "Photovoltaic.from_profile()."
            )
        if index.tz is None:
            raise ValueError("The model index must be time-zone aware.")
        power = self.production["power"]
        step = profile_step(power)
        times = index.tz_convert("UTC")
        if is_full_year(power):
            values = _lay_typical_year(power, times.floor(step))
        else:
            first, end = power.index[0], power.index[-1] + step
            if len(times) and (times.min() < first or times.max() >= end):
                raise ValueError(
                    f"{self.name}: the production profile covers {first} to {end} UTC but the "
                    f"simulation runs from {times.min()} to {times.max()} UTC. A profile shorter "
                    "than a year must cover the simulated period."
                )
            values = power.reindex(times, method="ffill").to_numpy()
        return pd.DataFrame({"power": values}, index=index)


def _calendar_keys(times: pd.DatetimeIndex, month=None, day=None) -> np.ndarray:
    month = times.month if month is None else month
    day = times.day if day is None else day
    return month * 1_000_000 + day * 10_000 + times.hour * 100 + times.minute


def _lay_typical_year(power: pd.Series, times: pd.DatetimeIndex) -> np.ndarray:
    """Values of the typical year ``power`` at ``times`` (UTC, on its step) by calendar date
    and time; 29 February takes 28 February when the typical year has none."""
    table = pd.Series(power.to_numpy(), index=_calendar_keys(power.index))
    day = np.asarray(times.day)
    if not ((power.index.month == 2) & (power.index.day == 29)).any():
        day = np.where((times.month == 2) & (day == 29), 28, day)
    return table.reindex(_calendar_keys(times, day=day)).to_numpy()


# Default minimum power with rsoc, as a share of the battery power.
DEFAULT_MIN_POWER_SHARE = 0.05


class Battery(Module):
    """
    Class that represents a standalone - battery.

    :vartype capacity: float
    :var capacity: Total amount of energy that can be storaged in the battery in MWh.
    :vartype rte: float
    :var rte: Roundtrip efficiency (both charge and discharge).
    :vartype c_rate: float
    :var c_rate: Inverse of hours of storage: max power output (of the battery, not the interconnection capacity) over capacity.
    :vartype dod: float = 1
    :var dod: Dept of discharge. Amount of the energy that can be discharged (percentual): (1 - minimal amount of energy that needs to remain always in the battery) / capacity.
    :vartype soc_max: float = 1
    :var soc_max: Max state of charge. Max amount of energy that can be stored (percentual).
    :vartype soc_initial: float = 0
    :var soc_initial: Initial state of charge of the battery.
    :vartype max_cycles_day: float | None = None
    :var max_cycles_day: Maximum amount of cycles allowed per day.
    :vartype max_cycles_day_avg: float | None = None
    :var max_cycles_day_avg: Maximum amount of cycles allowed per day, yearly average.
    :vartype rsoc: tuple[int | None, int | None, Literal["monthly", "yearly"] | None] | None = None
    :var rsoc: Allowed range of values for the average soc during rest periods. The average is calculated monthly or yearly.
    :vartype resting_period: float | None = None
    :var resting_period: Minimum rest period in hours between battery charging and discharging periods.
    :vartype min_power_output: float | None = None
    :var min_power_output: Minimum power (MW) while charging or discharging. Only applied, and
        then mandatory, with ``rsoc``: if not given it is 5 % of the battery power.
    :vartype name: str | None = None
    :var name: Name of the battery.

    """

    def __init__(
        self,
        capacity: float,
        rte: float,
        c_rate: float,
        dod: float = 1,
        soc_max: float = 1,
        soc_initial: float = 0,
        max_cycles_day: float | None = None,
        max_cycles_day_monthly_avg: float | None = None,
        max_cycles_day_yearly_avg: float | None = None,
        rsoc: tuple[int | None, int | None, Literal["monthly", "yearly"] | None] | None = None,
        resting_period: float | None = None,
        min_power_output: float | None = None,
        name: str | None = None,
    ):
        _check_battery(
            capacity=capacity,
            rte=rte,
            c_rate=c_rate,
            dod=dod,
            soc_max=soc_max,
            soc_initial=soc_initial,
            max_cycles_day=max_cycles_day,
            max_cycles_day_monthly_avg=max_cycles_day_monthly_avg,
            max_cycles_day_yearly_avg=max_cycles_day_yearly_avg,
            rsoc=rsoc,
            resting_period=resting_period,
            min_power_output=min_power_output,
        )
        self.capacity = capacity
        self.rte = rte
        self.c_rate = c_rate
        self.dod = dod
        self.soc_max = soc_max
        self.soc_initial = soc_initial
        self.max_cycles_day = max_cycles_day
        self.max_cycles_day_monthly_avg = max_cycles_day_monthly_avg
        self.max_cycles_day_yearly_avg = max_cycles_day_yearly_avg
        self.max_power_output = capacity * c_rate
        if rsoc and min_power_output is None:
            min_power_output = DEFAULT_MIN_POWER_SHARE * self.max_power_output
        if rsoc and not 0 < min_power_output <= self.max_power_output:
            raise ValueError(
                f"min_power_output must be > 0 and <= the battery power ({self.max_power_output} MW) "
                f"when rsoc is given; got {min_power_output}."
            )
        self.min_power_output = min_power_output
        self.rsoc = rsoc
        self.resting_period = resting_period
        self.name = name or f"B{str(self.capacity)}C{str(self.c_rate)}RTE{str(self.rte)}"

    def equivalent_cycles(self, p_charge, p_discharge, dt):
        """Equivalent full cycles of a period: the energy through the cells over twice the
        capacity. ``p_charge`` / ``p_discharge`` (MW) are measured outside the battery: what
        enters the cells is ``sqrt(rte) x p_charge x dt`` and what leaves them is
        ``p_discharge x dt / sqrt(rte)``. Works on numbers, pandas Series or model expressions,
        so the model and the results use the same definition."""
        eta = self.rte ** (1 / 2)
        return (eta * p_charge + p_discharge / eta) * dt / (2 * self.capacity)

    def __str__(self):
        return f"""\
Battery; Name {self.name} ; Capacity {self.capacity:.2f} MW ; RTE {self.rte:.2f} ; C_rate {self.c_rate:.2f} 1/h ; DOD {self.dod:.2f} ; SOC_max {self.soc_max:.2f} ; SOC_initial {self.soc_initial:.2f} ; Max cycles per day {self.max_cycles_day} cycles ; Max cycles per day monthly average {self.max_cycles_day_monthly_avg} ; Max cycles per day yearly average {self.max_cycles_day_yearly_avg} cycles ; RSOC {self.rsoc} ; Resting period {self.resting_period} h\
"""

    def __repr__(self):
        return f"""\
Battery(name={self.name}, capacity={self.capacity}, rte={self.rte}, c_rate={self.c_rate}, dod={self.dod}, soc_max={self.soc_max}, soc_initial={self.soc_initial}, max_cycles_day={self.max_cycles_day}, max_cycles_day_monthly_avg={self.max_cycles_day_monthly_avg}, max_cycles_day_yearly_avg={self.max_cycles_day_yearly_avg}, max_power_output={self.max_power_output}, min_power_output={self.min_power_output}, rsoc={self.rsoc}, resting_period={self.resting_period})\
"""


def _positive(name: str, value) -> None:
    if value is not None and not value > 0:
        raise ValueError(f"{name} must be > 0, got {value}.")


def _non_negative(name: str, value) -> None:
    if value is not None and not value >= 0:
        raise ValueError(f"{name} must be >= 0, got {value}.")


def _fraction(name: str, value, *, allow_zero: bool = True) -> None:
    low_ok = value >= 0 if allow_zero else value > 0
    if value is not None and not (low_ok and value <= 1):
        interval = "[0, 1]" if allow_zero else "(0, 1]"
        raise ValueError(f"{name} must be in {interval}, got {value}.")


def _check_battery(
    *,
    capacity,
    rte,
    c_rate,
    dod,
    soc_max,
    soc_initial,
    max_cycles_day,
    max_cycles_day_monthly_avg,
    max_cycles_day_yearly_avg,
    rsoc,
    resting_period,
    min_power_output,
) -> None:
    """Battery parameters: errors for impossible values or an empty / unreachable SOC range,
    warnings for parameters that are ignored or never bind."""
    # Single values: signs and 0-1 fractions.
    _positive("capacity", capacity)
    _positive("c_rate", c_rate)
    _fraction("rte", rte, allow_zero=False)
    _fraction("dod", dod, allow_zero=False)
    _fraction("soc_max", soc_max, allow_zero=False)
    _fraction("soc_initial", soc_initial)
    for name, value in (
        ("max_cycles_day", max_cycles_day),
        ("max_cycles_day_monthly_avg", max_cycles_day_monthly_avg),
        ("max_cycles_day_yearly_avg", max_cycles_day_yearly_avg),
    ):
        _positive(name, value)
    _non_negative("resting_period", resting_period)
    _non_negative("min_power_output", min_power_output)

    # Usable SOC range [1 - dod, soc_max].
    soc_min = 1 - dod
    if soc_min > soc_max:
        raise ValueError(
            f"Empty SOC range: the minimum SOC 1 - dod = {soc_min:g} is above "
            f"soc_max = {soc_max:g}."
        )
    if not soc_min <= soc_initial <= soc_max:
        raise ValueError(
            f"soc_initial = {soc_initial:g} must be within the usable SOC range "
            f"[1 - dod, soc_max] = [{soc_min:g}, {soc_max:g}]."
        )
    if rsoc:
        bounds = [b for b in rsoc[:2] if b is not None]
        for bound in bounds:
            _fraction("rsoc bound", bound)
        if bounds and (min(bounds) > soc_max or max(bounds) < soc_min):
            raise ValueError(
                f"rsoc range {tuple(rsoc[:2])} does not overlap the usable SOC range "
                f"[1 - dod, soc_max] = [{soc_min:g}, {soc_max:g}]."
            )

    # Warnings: limits that never bind, parameters that are ignored.
    cycles = [
        (name, value)
        for name, value in (
            ("max_cycles_day", max_cycles_day),
            ("max_cycles_day_monthly_avg", max_cycles_day_monthly_avg),
            ("max_cycles_day_yearly_avg", max_cycles_day_yearly_avg),
        )
        if value is not None
    ]
    for (name_a, a), (name_b, b) in zip(cycles, cycles[1:], strict=False):
        if a < b:
            warnings.warn(
                "Cycle limits should be daily >= monthly average >= yearly average (those "
                f"given): {name_a} = {a:g} < {name_b} = {b:g}, so {name_b} never binds.",
                stacklevel=3,
            )
    if min_power_output is not None and not rsoc:
        warnings.warn(
            "min_power_output is only applied with rsoc: it is ignored for this battery.",
            stacklevel=3,
        )


class System:
    """
    Module container. All modules in the system are connected via
    a single module, which in turn connects to the grid; the system's
    import and export power values are limited by capacity_buy and
    capacity_sell.

    :var modules: Description
    :vartype modules: float
    :var efficiency: Description
    :vartype efficiency: float
    :var capacity_buy: Description
    :vartype capacity_buy: float
    :var capacity_sell: Description
    :vartype capacity_sell: float
    """

    module_map = {}

    def __init__(
        self,
        capacity_buy: float,
        capacity_sell: float,
        efficiency: float,
    ):
        # capacity_sell / capacity_buy: limits at the meter (MW). efficiency: losses between the
        # meter and the modules (transformer, cells), applied both ways.
        _fraction("efficiency", efficiency, allow_zero=False)
        _non_negative("capacity_buy", capacity_buy)
        _non_negative("capacity_sell", capacity_sell)
        self.capacity_buy = capacity_buy
        self.capacity_sell = capacity_sell
        self.efficiency = efficiency
        self.batteries = []
        self.generators = []

    def __str__(self):

        batteries_str = ""
        generators_str = ""

        for battery in self.batteries:
            batteries_str += f"{battery}"
        for generator in self.generators:
            generators_str += f"{generator}"

        return f"""\
System; Access capacity buy{self.capacity_buy:.2f} MW ; Access capacity sell {self.capacity_sell:.2f} MW ; Efficiency {self.efficiency:.2f}
Modules:
{generators_str}
{batteries_str}\
"""

    def __repr__(self):

        batteries_repr = "["
        generators_repr = "["

        for battery in self.batteries:
            batteries_repr += f"{repr(battery)},"
        for generator in self.generators:
            generators_repr += f"{repr(generator)},"

        batteries_repr += "]"
        generators_repr += "]"

        return f"""\
System(capacity_buy={self.capacity_buy}, capacity_sell={self.capacity_sell}, efficiency={self.efficiency})
Modules=[{batteries_repr}, {generators_repr}]\
"""

    def add_module(self, module):
        """
        Add a generation/storage module to the system.

        :param module: Description
        """
        match module:
            case Battery():
                self.batteries.append(module)
            case Photovoltaic():
                self.generators.append(module)

        return self

    @classmethod
    def from_system(cls, other):
        new = cls.__new__(cls)
        for key, value in other.__dict__.items():
            if key not in ("batteries", "generators"):
                setattr(new, key, copy.deepcopy(value))
        new.batteries = []
        new.generators = []
        for module in other.batteries + other.generators:
            new.add_module(cls._migrate_module(module))
        return new

    @classmethod
    def _migrate_module(cls, module):
        for parent_cls, child_cls in cls.module_map.items():
            if isinstance(module, parent_cls):
                return child_cls.from_module(module)
        return copy.deepcopy(module)
