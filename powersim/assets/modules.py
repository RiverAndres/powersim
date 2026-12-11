"""
Plant modules (domain classes, no optimization code): ``Battery`` and ``Photovoltaic``, and the
``System`` that connects them to the grid.
"""

import copy
import warnings
from typing import Literal

import numpy as np
import pandas as pd
import pvlib

from ..utils.cache import df_cache


class Module:
    """Base class of the plant modules (``Battery``, ``Photovoltaic``)."""

    @classmethod
    def from_module(cls, other):
        """
        Deep copy of a module as an instance of this class, without running ``__init__``.

        Used by the optimizers to convert the user's module into their own subclass.

        :param other: The module to copy.
        :returns: The copy.
        """
        new = cls.__new__(cls)
        new.__dict__.update(copy.deepcopy(other.__dict__))
        return new


# Production profiles without time zone are read in CET: UTC+1 all year, no daylight saving
# (user, 2026-11-25: the default of PVsyst exports). "Etc/GMT-1" is UTC+1 (POSIX inverts the
# sign). Market dates without time zone are Madrid time instead (esios_request).
PROFILE_TZ = "Etc/GMT-1"

# PVGIS request parameters of each tracker type (``Photovoltaic(tracker=...)``).
# Tracker types accepted by ``Photovoltaic(tracker=...)`` (``None`` = fixed): typed so editors
# offer the options. Must match the keys of ``TRACKERS``.
Tracker = Literal["single_N_S", "dual"]

TRACKERS: dict[Tracker | None, dict] = {
    None: {"trackingtype": 0, "optimal_surface_tilt": True, "surface_azimuth": 180},  # fixed
    "single_N_S": {"trackingtype": 1, "surface_tilt": 0},  # single horizontal north-south axis
    "dual": {"trackingtype": 2},  # two axes
}

# Share of the plane-of-array irradiance turned into AC output (temperature, soiling, wiring,
# inverter...). One factor for every tracker type: PVGIS gives the differences between them.
PERFORMANCE_FACTOR: dict[Tracker | None, float] = {
    None: 0.770,
    "single_N_S": 0.770,
    "dual": 0.770,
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
def pvgis_instants(latitude: float, longitude: float, tracker: Tracker | None) -> pd.DataFrame:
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


def pvgis_irradiance(latitude: float, longitude: float, tracker: Tracker | None) -> pd.DataFrame:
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
    35136 quarter-hourly values) starting on 1 January 00:00 CET. Dates without a time zone are
    CET (``PROFILE_TZ``, UTC+1 all year, no daylight saving: the default of PVsyst exports).
    Repeated timestamps warn and keep their first value; in a profile without time zone, up to
    one hour of missing timestamps (e.g. an export in local time with daylight saving) is
    interpolated with a warning.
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
        repeated = power.index[power.index.duplicated()].unique()
        warnings.warn(
            f"The production profile has {len(repeated)} repeated timestamp(s) (first "
            f"{repeated[0]}): the first value of each is kept. Profiles without time zone are "
            "read as CET (UTC+1, no daylight saving).",
            stacklevel=3,
        )
        power = power[~power.index.duplicated()]
    return _regular_utc(power.sort_index())


def _regular_utc(power: pd.Series) -> pd.Series:
    """``power`` on a regular UTC grid of at most one year (see ``read_profile``)."""
    naive = power.index.tz is None
    if naive:
        power.index = power.index.tz_localize(PROFILE_TZ)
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
        # A profile without time zone exported in local time skips the hour lost when the
        # daylight saving starts: up to one hour is interpolated, with a warning.
        allowed = int(pd.Timedelta("1h") / step) if naive else 0
        if missing > allowed:
            raise ValueError(
                f"The production profile has {missing} missing timestamps on its {step} step."
            )
        warnings.warn(
            f"The production profile misses {missing} timestamp(s) on its {step} step: "
            "interpolated. Profiles without time zone are read as CET (UTC+1, no daylight "
            "saving); this is usual in exports in local time with daylight saving.",
            stacklevel=3,
        )
        power = power.reindex(grid).interpolate(method="time")
    return power


class Photovoltaic(Module):
    """
    Photovoltaic (PV) plant.

    Its production (MW, always >= 0) must be set before solving, from one of two sources:

    - ``get_production()``: looked up in PVGIS (the European Commission's solar radiation
      database) from the location and the tracker type. A simple estimate on purpose: the mean
      year over all PVGIS years (a P50-type estimate), interpolated to quarter-hours, times a
      performance factor, and 0 while the sun is less than 5 degrees above the horizon.
    - ``Photovoltaic.from_profile(...)``: the user's own curve, for real plants or more precise
      estimates.

    A whole-year production is a typical year, repeated in every simulated year by calendar date
    (UTC, so the daylight saving changes do not move it; 29 February takes the values of 28
    February when the typical year has none). A shorter one must cover the simulated period.

    Example::

        pv = Photovoltaic(peak_power=6, nominal_power=5, latitude=41.7, longitude=-4.8,
                          tracker="single_N_S").get_production()

    :param peak_power: Peak power of the modules (MWp, DC).
    :param latitude: Latitude in degrees, north positive (default ``None``; needed by
        ``get_production``).
    :param longitude: Longitude in degrees, east positive (default ``None``; needed by
        ``get_production``).
    :param nominal_power: Nominal power of the inverters (MW, AC); the production never exceeds
        it (default ``peak_power``).
    :param tracker: Mounting type (default ``None``: fixed, facing south, even in the southern
        hemisphere, at the PVGIS optimum tilt), ``"single_N_S"`` (single horizontal north-south
        axis) or ``"dual"`` (two axes).
    :param name: Name of the plant, unique within its system (default built from the
        parameters).
    :raises ValueError: If a power is not positive, a coordinate is out of range, only one of
        latitude / longitude is given or the tracker is unknown.
    :ivar production: DataFrame indexed in UTC (``None`` until set) with the columns ``power``
        (MW, AC output, at most ``nominal_power``) and ``clipping`` (MW lost because the
        production before the inverter limit was above ``nominal_power``, >= 0).
    :ivar source: ``"pvgis"`` or ``"profile"`` (``None`` until set).
    :ivar typical_year: ``True`` if the production is a whole year, repeated in every simulated
        year (``None`` until set).
    :ivar equivalent_hours: Annual energy over the peak power (MWh/MWp, a 365-day year); only for
        a typical year, ``None`` otherwise.
    """

    def __init__(
        self,
        peak_power: float,
        latitude: float | None = None,
        longitude: float | None = None,
        nominal_power: float | None = None,
        tracker: Tracker | None = None,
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
        """
        Set the production from PVGIS.

        A quarter-hourly typical year: ``peak_power x irradiance / 1000 x PERFORMANCE_FACTOR``
        (0.77, the share of the irradiance on the panels that reaches the AC output after the
        losses), limited to the nominal power, and 0 while the sun is less than 5 degrees above the
        horizon. Needs internet access the first time for each location and tracker; the PVGIS
        download is then cached on disk for 30 days. Network errors from ``pvlib`` propagate.

        :returns: The plant itself, so it can be chained after the constructor.
        :raises ValueError: If the plant has no latitude / longitude.
        """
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
        """
        Build a plant from the user's own production profile.

        The profile is at most one year long. A whole year is the typical year of every simulated
        year; a shorter profile must cover the simulated period. Values above the nominal power are
        clipped with a warning. The user's profile is not modified.

        :param profile: Production (MW, >= 0): a Series, a one-column DataFrame (or one with a
            ``power`` column) or a sequence of numbers. With dates, a regular step of 15 min, 30 min
            or 1 h; dates without a time zone are CET (UTC+1 all year, no daylight saving, the
            default of PVsyst exports). Repeated timestamps warn and keep their first value;
            without time zone, up to one missing hour (an export in local time with daylight
            saving) is interpolated with a warning. Without dates, a whole year starting on 1
            January 00:00 CET: 8760 / 8784 hourly or 35040 / 35136 quarter-hourly values.
        :param peak_power: Peak power of the modules (MWp). Used for ``equivalent_hours`` and the
            default name.
        :param nominal_power: Nominal power of the inverters (MW; default ``peak_power``).
        :param name: Name of the plant, unique within its system (default built from the powers).
        :returns: The new plant, with its production set.
        :raises ValueError: If a power is not positive, or the profile has negative or missing
            values, repeated or irregular dates, a step other than 15 / 30 / 60 min, more than one
            year, fewer than two values, several columns without a ``power`` one, or (without dates)
            a length that is not a whole year.
        """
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
        power = power.clip(lower=0)
        clipped = power.clip(upper=self.nominal_power)
        self.production = pd.DataFrame({"power": clipped, "clipping": power - clipped})
        power = clipped
        self.typical_year = is_full_year(power)
        self.equivalent_hours = None
        if self.typical_year:
            feb29 = (power.index.month == 2) & (power.index.day == 29)
            hours = profile_step(power) / pd.Timedelta("1h")
            self.equivalent_hours = float(power[~feb29].sum()) * hours / self.peak_power

    # ------------------------------------------------------------------ use in the model

    def production_on(self, index: pd.DatetimeIndex) -> pd.DataFrame:
        """
        Production on a model time index.

        A typical year is laid by calendar date and time in UTC; a shorter profile must cover the
        index. Each value holds until the next one (an hourly value fills its four quarter-hours).

        :param index: Time-zone aware index of the model periods.
        :returns: DataFrame with the ``power`` and ``clipping`` columns (MW) on ``index``.
        :raises ValueError: If the production is not set, the index has no time zone, or a profile
            shorter than a year does not cover the index.
        """
        if self.production is None:
            raise ValueError(
                f"{self.name} has no production: call get_production() or build it with "
                "Photovoltaic.from_profile()."
            )
        if index.tz is None:
            raise ValueError("The model index must be time-zone aware.")
        production = self.production
        if "clipping" not in production:  # production set by hand, without the clipping
            production = production.assign(clipping=0.0)
        production = production[["power", "clipping"]]
        power = production["power"]
        step = profile_step(power)
        times = index.tz_convert("UTC")
        if is_full_year(power):
            values = _lay_typical_year(production, times.floor(step))
        else:
            first, end = power.index[0], power.index[-1] + step
            if len(times) and (times.min() < first or times.max() >= end):
                raise ValueError(
                    f"{self.name}: the production profile covers {first} to {end} UTC but the "
                    f"simulation runs from {times.min()} to {times.max()} UTC. A profile shorter "
                    "than a year must cover the simulated period."
                )
            values = production.reindex(times, method="ffill").to_numpy()
        return pd.DataFrame(values, index=index, columns=["power", "clipping"])


def _calendar_keys(times: pd.DatetimeIndex, month=None, day=None) -> np.ndarray:
    month = times.month if month is None else month
    day = times.day if day is None else day
    return month * 1_000_000 + day * 10_000 + times.hour * 100 + times.minute


def _lay_typical_year(year: pd.DataFrame, times: pd.DatetimeIndex) -> np.ndarray:
    """Values of the typical year ``year`` (one row per instant) at ``times`` (UTC, on its
    step) by calendar date and time; 29 February takes 28 February when the typical year has
    none."""
    table = pd.DataFrame(year.to_numpy(), index=_calendar_keys(year.index))
    day = np.asarray(times.day)
    if not ((year.index.month == 2) & (year.index.day == 29)).any():
        day = np.where((times.month == 2) & (day == 29), 28, day)
    return table.reindex(_calendar_keys(times, day=day)).to_numpy()


# Default minimum power with rsoc, as a share of the battery power.
DEFAULT_MIN_POWER_SHARE = 0.05


class Battery(Module):
    """
    Battery energy storage system (BESS).

    Powers are measured outside the battery: what it takes from or gives to the plant (MW). The
    state of charge (SOC) is a fraction of ``capacity``. There is no condition on the final SOC:
    energy left at the end of the simulation has no value.

    Equivalent cycles count the energy through the cells (``equivalent_cycles``). Cycle limits
    add no binary variables. ``rsoc`` and ``resting_period`` add binary variables (charge /
    discharge / rest modes), which make the model a MILP, slower to solve. Days, months and years
    of the cycle limits and of ``rsoc`` are calendar periods in UTC. The monthly / yearly cycle
    budget is prorated: the limit x the days the simulation covers in that month / year (e.g.
    a yearly average of 1 allows 92 cycles in a 92-day simulation).

    Warns when the given cycle limits do not satisfy daily >= monthly average >= yearly average,
    or when ``min_power_output`` is given without ``rsoc`` (it is then ignored).

    :param capacity: Energy capacity (MWh).
    :param rte: Round-trip efficiency, in (0, 1]; split evenly between charge and discharge
        (``sqrt(rte)`` each way).
    :param c_rate: Power over capacity (1/h): the battery power is ``capacity x c_rate`` (MW),
        e.g. 0.25 for a 4-hour battery.
    :param dod: Depth of discharge, in (0, 1] (default 1): the SOC never goes below
        ``1 - dod``.
    :param soc_max: Maximum SOC, in (0, 1] (default 1).
    :param soc_initial: SOC at the start of the simulation, within ``[1 - dod, soc_max]``
        (default 0, so a ``dod`` below 1 needs a higher ``soc_initial``).
    :param max_cycles_day: Maximum equivalent cycles in each day (default ``None``, no limit).
    :param max_cycles_day_monthly_avg: Maximum equivalent cycles per day on average over each
        month (default ``None``, no limit).
    :param max_cycles_day_yearly_avg: Maximum equivalent cycles per day on average over each year
        (default ``None``, no limit).
    :param rsoc: Resting state of charge range of the manufacturer's warranty, as
        ``(min, max, "monthly" | "yearly")``: the average SOC of the periods at rest (0 MW) over
        each month or year must stay within ``[min, max]`` (fractions; default ``None``, no
        condition).
    :param resting_period: Minimum rest (hours) between charging and discharging, both ways,
        rounded up to whole periods (default ``None``, no rest).
    :param min_power_output: Minimum power (MW) whenever the battery charges or discharges.
        Applied only with ``rsoc`` (otherwise ignored, with a warning), so every idle period
        counts as rest (default with ``rsoc``: 5 % of the battery power).
    :param name: Name of the battery, unique within its system (default built from the
        parameters, so two identical batteries need a name).
    :raises ValueError: If a value is impossible (non-positive capacity, fractions out of
        range...), ``rsoc`` is malformed, or the SOC range is empty or unreachable.
    :ivar max_power_output: Battery power, ``capacity x c_rate`` (MW).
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
        rsoc: tuple[float, float, Literal["monthly", "yearly"]] | None = None,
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
        """
        Equivalent full cycles of a period: the energy through the cells over twice the capacity.

        What enters the cells is ``sqrt(rte) x p_charge x dt`` and what leaves them is
        ``p_discharge x dt / sqrt(rte)``. Works on numbers, pandas Series or model expressions, so
        the model and the results use the same definition.

        :param p_charge: Charging power, measured outside the battery (MW).
        :param p_discharge: Discharging power, measured outside the battery (MW).
        :param dt: Period length (h).
        :returns: Equivalent full cycles in the period (dimensionless).
        """
        eta = self.rte ** (1 / 2)
        return (eta * p_charge + p_discharge / eta) * dt / (2 * self.capacity)

    def __str__(self):
        return f"""\
Battery; Name {self.name} ; Capacity {self.capacity:.2f} MWh ; RTE {self.rte:.2f} ; C_rate {self.c_rate:.2f} 1/h ; DOD {self.dod:.2f} ; SOC_max {self.soc_max:.2f} ; SOC_initial {self.soc_initial:.2f} ; Max cycles per day {self.max_cycles_day} cycles ; Max cycles per day monthly average {self.max_cycles_day_monthly_avg} ; Max cycles per day yearly average {self.max_cycles_day_yearly_avg} cycles ; RSOC {self.rsoc} ; Resting period {self.resting_period} h\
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
        if len(rsoc) != 3 or rsoc[2] not in ("monthly", "yearly") or None in rsoc[:2]:
            raise ValueError(
                f'rsoc must be (min, max, "monthly" | "yearly") with both bounds given, got {rsoc}.'
            )
        bounds = list(rsoc[:2])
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


MAX_BATTERIES = 1  # batteries per system supported (user, 2026-12-11, version 0.2.0)


class System:
    """
    The plant: its modules and their connection to the grid.

    Every module connects to one internal node, linked to the grid through the meter (at most
    ``MAX_BATTERIES`` battery, any number of PV plants). The
    markets trade what the meter reads, so ``capacity_sell`` / ``capacity_buy`` limit the power
    at the meter. ``efficiency`` (transformer, cables) lies between the meter and the modules,
    both ways: the meter reads ``efficiency x`` what leaves the modules, and the modules receive
    ``efficiency x`` what is imported. Add the modules with ``add_module``.

    :param capacity_buy: Grid connection capacity to import, at the meter (MW, >= 0).
    :param capacity_sell: Grid connection capacity to export, at the meter (MW, >= 0).
    :param efficiency: Efficiency between the meter and the modules, in (0, 1].
    :raises ValueError: If a capacity is negative or the efficiency is out of range.
    :ivar batteries: The ``Battery`` modules added.
    :ivar generators: The ``Photovoltaic`` modules added.
    """

    module_map = {}

    def __init__(
        self,
        capacity_buy: float,
        capacity_sell: float,
        efficiency: float,
    ):
        # capacity_sell / capacity_buy: limits at the meter (MW). efficiency: losses between the
        # meter and the modules (transformer, cables), applied both ways.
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
        Add a module to the system: a ``Battery`` to ``batteries``, a ``Photovoltaic`` to
        ``generators``.

        The module is not copied here; the optimizers copy it when they start.

        :param module: The ``Battery`` or ``Photovoltaic`` to add.
        :returns: The system itself, so calls can be chained.
        Only one ``Battery`` per system for now (user, 2026-12-11, version 0.2.0).

        :raises TypeError: If ``module`` is neither a ``Battery`` nor a ``Photovoltaic``.
        :raises ValueError: If the system already has a battery and ``module`` is another one,
            or if it already has a module with the same name.
        """
        if isinstance(module, Battery) and len(self.batteries) >= MAX_BATTERIES:
            raise ValueError(
                f"The system already has a battery ({self.batteries[0].name!r}): this version of "
                f"powersim supports only {MAX_BATTERIES} battery per system. To study a larger "
                "storage, use one battery with the total capacity and power."
            )
        names = [m.name for m in self.batteries + self.generators]
        if getattr(module, "name", None) in names:
            raise ValueError(
                f"The system already has a module named {module.name!r}: give each module a "
                "unique name (e.g. two identical batteries get the same default name)."
            )
        match module:
            case Battery():
                self.batteries.append(module)
            case Photovoltaic():
                self.generators.append(module)
            case _:
                raise TypeError(
                    f"add_module takes a Battery or a Photovoltaic, got {type(module).__name__}."
                )

        return self

    @classmethod
    def from_system(cls, other):
        """
        Deep copy of a system as an instance of this class, its modules converted with
        ``module_map``.

        Used by the optimizers; the user's system is not modified.

        :param other: The system to copy.
        :returns: The copy.
        """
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
