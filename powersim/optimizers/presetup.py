"""
Presetup: values computed from the (converted copies of the) domain objects before the model is
built, shared by every optimizer. It knows nothing about the optimization technique.

- Puts every market dataset on one quarter-hourly index (``align_markets``), the model index.
- Aligns the PV production to the model index.
- Power limits of the plant at the market side, so no market schedule can rely on more power
  than the grid connection **and** the modules can deliver.
- Order in which the markets are cleared, for the cumulative position limits.
"""

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..assets.modules import System
from ..markets.markets import (
    AFRR,
    MFRR,
    DayAhead,
    IntraDay01,
    IntraDay02,
    IntraDay03,
    Market,
    MarketDataError,
)

# Resolution of the model: every dataset is converted to it (user decision, 2026-11-13).
RESOLUTION = pd.Timedelta("15min")

# How a dataset is converted to the model resolution: by exact name first, then by prefix.
# "energy" means an amount per period (spread evenly over its quarters); aFRR band prices are
# EUR/MW paid per period without dt, so an hourly band price is split too, never repeated.
DATASET_KINDS_BY_NAME: dict[str, str] = {
    "p_afrr_up": "energy",
    "p_afrr_down": "energy",
}
DATASET_KINDS: dict[str, str] = {
    "p_": "price",  # EUR/MWh or EUR/MW: repeated in every quarter
    "band_": "power",  # MW: repeated
    "ref_": "power",  # MW: repeated
    "e_": "energy",  # MWh in the period: spread evenly over its quarters
}

# Order in which the markets are cleared. The position accumulated after each one must be
# feasible for the plant. Fixed by market type, not by the order of the user's list.
# Simplification: aFRR and mFRR operate in real time; they go after the last intraday session.
MARKET_ORDER: tuple[type[Market], ...] = (
    DayAhead,
    IntraDay01,
    IntraDay02,
    IntraDay03,
    AFRR,
    MFRR,
)


@dataclass(frozen=True)
class PowerLimits:
    """Largest power the plant can sell / buy, read at the meter (MW), which is what the
    markets trade. ``capacity_sell`` / ``capacity_buy`` are meter limits (no efficiency);
    ``System.efficiency`` lies between the meter and the modules, both ways.

    - ``sell[t] = min(capacity_sell, efficiency x (battery power + PV output[t]))``.
    - ``buy = min(capacity_buy, battery power / efficiency)``: only the batteries can absorb
      energy, and they get ``efficiency`` x what the meter reads (0 without batteries).
    """

    sell: pd.Series
    buy: float


def align_generators(system: System, index: pd.DatetimeIndex) -> None:
    """Lay the production of every generator on ``index`` (``Photovoltaic.production_on``: a
    typical year repeated by calendar date, a shorter profile checked to cover ``index``)."""
    for generator in system.generators:
        generator.production = generator.production_on(index)


def power_limits(system: System, index: pd.DatetimeIndex) -> PowerLimits:
    """Power limits of ``system`` in every instant of ``index`` (generators already aligned)."""
    battery_power = sum(b.max_power_output for b in system.batteries)
    generation = pd.Series(0.0, index=index)
    for generator in system.generators:
        generation = generation + generator.production["power"].astype(float)
    module_power = battery_power + generation
    sell = (system.efficiency * module_power).clip(upper=system.capacity_sell)
    buy = float(min(system.capacity_buy, battery_power / system.efficiency))
    return PowerLimits(sell=sell, buy=buy)


def market_order(markets: list[Market]) -> list[Market]:
    """``markets`` sorted by ``MARKET_ORDER`` (by type, so converted copies are recognised)."""

    def rank(market: Market) -> int:
        for position, market_type in enumerate(MARKET_ORDER):
            if isinstance(market, market_type):
                return position
        raise TypeError(
            f"{type(market).__name__} has no position in presetup.MARKET_ORDER: add it there."
        )

    return sorted(markets, key=rank)


# ---------------------------------------------------------------------- dataset alignment


def dataset_kind(name: str) -> str:
    """``"price"``, ``"power"`` or ``"energy"`` (amount per period), from the dataset name."""
    if name in DATASET_KINDS_BY_NAME:
        return DATASET_KINDS_BY_NAME[name]
    for prefix, kind in DATASET_KINDS.items():
        if name.startswith(prefix):
            return kind
    raise ValueError(
        f"Dataset {name!r}: unknown prefix, cannot convert it to {RESOLUTION}. Name it with one "
        f"of {sorted(DATASET_KINDS)} or add its prefix to presetup.DATASET_KINDS."
    )


def period_lengths(index: pd.DatetimeIndex) -> pd.TimedeltaIndex:
    """Length of the period that starts at each instant of ``index``.

    The distance to the next instant, unless a gap makes it longer than the previous one: an
    hourly series with a missing hour keeps 1 h periods (the gap stays a gap). The first and the
    last instants take the length of their neighbour. Works for series that change resolution
    (day-ahead volume goes from hourly to quarter-hourly on 2025-10-01).
    """
    n = len(index)
    if n < 2:
        return pd.TimedeltaIndex([RESOLUTION] * n)
    to_next = (index[1:] - index[:-1]).to_numpy()
    if n == 2:
        return pd.TimedeltaIndex([to_next[0]] * 2)
    lengths = np.empty(n, dtype=to_next.dtype)
    lengths[1:-1] = np.minimum(to_next[1:], to_next[:-1])
    lengths[0] = min(to_next[0], lengths[1])
    lengths[-1] = lengths[-2]
    return pd.TimedeltaIndex(lengths)


def to_resolution(frame: pd.DataFrame, kind: str, grid: pd.DatetimeIndex) -> pd.Series:
    """``frame["value"]`` on ``grid`` (instants every ``RESOLUTION``); NaN where not covered."""
    index = frame.index
    lengths = period_lengths(index)
    if (lengths < RESOLUTION).any() or (lengths % RESOLUTION != pd.Timedelta(0)).any():
        raise MarketDataError(
            f"Periods must be whole multiples of {RESOLUTION}; found {sorted(set(lengths))}."
        )
    values = frame["value"].astype(float).to_numpy()
    if kind == "energy":
        values = values * (RESOLUTION / lengths).to_numpy(dtype=float)

    row = index.searchsorted(grid, side="right") - 1  # period that contains each instant
    inside = row >= 0
    row = row.clip(min=0)
    inside &= grid < (index + lengths)[row]
    return pd.Series(np.where(inside, values[row], np.nan), index=grid)


def align_markets(markets: list[Market]) -> pd.DatetimeIndex:
    """Put every dataset of ``markets`` (converted copies) on one quarter-hourly index.

    The index spans every dataset (from the earliest start to the latest end). Quarter-hours a
    dataset does not cover are 0, with one warning that counts them per dataset: in ESIOS a
    value that is not published means no market (an intraday session that does not cover those
    hours), no activation or no volume (e.g. 2025-04-28, the blackout). Returns the index.
    """
    frames = {
        (market.parent_name, name): frame
        for market in markets
        for name, frame in market.datasets.items()
    }
    empty_markets = [market.parent_name for market in markets if not market.datasets]
    if empty_markets:
        raise MarketDataError(
            f"No data for {', '.join(empty_markets)}: call get_info() or fill the datasets first."
        )
    for (market, name), frame in frames.items():
        if frame.empty:
            raise MarketDataError(f"{market}.{name} is empty.")

    start = min(frame.index[0] for frame in frames.values())
    end = max(frame.index[-1] + period_lengths(frame.index)[-1] for frame in frames.values())
    grid = pd.date_range(start, end - RESOLUTION, freq=RESOLUTION)

    missing: dict[str, int] = {}
    for market in markets:
        for name, frame in list(market.datasets.items()):
            values = to_resolution(frame, dataset_kind(name), grid)
            count = int(values.isna().sum())
            if count:
                missing[f"{market.parent_name}.{name}"] = count
            market.datasets[name] = pd.DataFrame({"value": values.fillna(0.0)})
    if missing:
        detail = ", ".join(f"{key}: {count}" for key, count in sorted(missing.items()))
        warnings.warn(
            f"Market data not published in some of the {len(grid)} quarter-hours, set to 0 "
            f"(no market, activation or volume): {detail}.",
            stacklevel=3,
        )
    return grid


# ---------------------------------------------------------------- guarantee windows


def guarantee_windows(
    index: pd.DatetimeIndex, hours: float
) -> list[tuple[pd.Timestamp, pd.Timestamp, float]]:
    """Pairs ``(t, tau, elapsed)`` of every period ``tau`` that starts within ``[t, t + hours)``,
    with ``elapsed`` the hours from the start of ``t`` to the end of ``tau``. Windows are cut at
    the end of the horizon."""
    starts = list(index)
    lengths = period_lengths(index).total_seconds().to_numpy() / 3600
    window = pd.Timedelta(hours=hours)
    pairs = []
    for i, t in enumerate(starts):
        j = i
        while j < len(starts) and starts[j] - t < window:
            elapsed = (starts[j] - t).total_seconds() / 3600 + lengths[j]
            pairs.append((t, starts[j], float(elapsed)))
            j += 1
    return pairs
