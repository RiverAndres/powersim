"""
Presetup: values computed from the (converted copies of the) domain objects before the model is
built, shared by every optimizer. It knows nothing about the optimization technique.

- Puts every market dataset on one quarter-hourly index (``align_markets``), the model index.
- Aligns the PV production to the model index.
- Power limits of the plant at the market side, so no market schedule can rely on more power
  than the grid connection **and** the modules can deliver.
- Order in which the markets are cleared, for the cumulative position limits.
- A report of what was done (``presetup_report``), printed by ``solve(print_presetup=True)``.
"""

from dataclasses import asdict, dataclass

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


@dataclass(frozen=True)
class MarketAlignment:
    """
    Result of ``align_markets``.

    :ivar index: The model index (quarter-hourly, time-zone aware).
    :ivar datasets: Market name -> dataset name -> what was done to it: ``resolution_min``
        (lengths of its original periods, minutes), ``kind`` (``"price"``, ``"power"`` or
        ``"energy"``), ``conversion`` (``"repeated"``, ``"spread"`` or ``None`` if already
        quarter-hourly) and ``zero_filled`` (quarter-hours of the index it does not cover, set to
        0).
    """

    index: pd.DatetimeIndex
    datasets: dict[str, dict[str, dict]]


def align_generators(system: System, index: pd.DatetimeIndex) -> dict[str, dict]:
    """
    Lay the production of every generator on ``index`` (``Photovoltaic.production_on``: a
    typical year repeated by calendar date, a shorter profile checked to cover ``index``).

    :returns: Generator name -> ``source``, ``typical_year``, ``years`` (UTC years the typical
        year was laid on, empty for a shorter profile) and ``feb29_from_feb28`` (29 February
        simulated with a typical year that has none).
    """
    times = index.tz_convert("UTC")
    feb29 = bool(((times.month == 2) & (times.day == 29)).any())
    info = {}
    for generator in system.generators:
        own = generator.production.index
        typical = bool(generator.typical_year)
        info[generator.name] = {
            "source": generator.source,
            "typical_year": typical,
            "years": sorted({int(y) for y in times.year}) if typical else [],
            "feb29_from_feb28": typical
            and feb29
            and not ((own.month == 2) & (own.day == 29)).any(),
        }
        generator.production = generator.production_on(index)
    return info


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


def align_markets(markets: list[Market]) -> MarketAlignment:
    """
    Put every dataset of ``markets`` (converted copies) on one quarter-hourly index.

    The index spans every dataset (from the earliest start to the latest end). Quarter-hours a
    dataset does not cover are 0 (counted in ``MarketAlignment.datasets``): in ESIOS a value that
    is not published means no market (an intraday session that does not cover those hours), no
    activation or no volume (e.g. 2025-04-28, the blackout).

    :returns: The model index and what was done to each dataset.
    :raises MarketDataError: If a market has no datasets, a dataset is empty or its periods are
        not whole multiples of 15 min.
    :raises ValueError: If a dataset name has an unknown prefix.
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

    datasets: dict[str, dict[str, dict]] = {}
    for market in markets:
        info = datasets.setdefault(market.parent_name, {})
        for name, frame in list(market.datasets.items()):
            kind = dataset_kind(name)
            values = to_resolution(frame, kind, grid)
            minutes = sorted(
                {int(length / pd.Timedelta("1min")) for length in set(period_lengths(frame.index))}
            )
            quarter = minutes == [int(RESOLUTION / pd.Timedelta("1min"))]
            info[name] = {
                "resolution_min": minutes,
                "kind": kind,
                "conversion": None if quarter else ("spread" if kind == "energy" else "repeated"),
                "zero_filled": int(values.isna().sum()),
            }
            market.datasets[name] = pd.DataFrame({"value": values.fillna(0.0)})
    return MarketAlignment(index=grid, datasets=datasets)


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


# ---------------------------------------------------------------------- report


@dataclass(frozen=True)
class PresetupReport:
    """
    What the presetup did, in plain values (powers in MW, energies in MWh).

    ``str(report)`` is the text ``PerfectOptimizer.solve(print_presetup=True)`` prints;
    ``to_dict()`` gives it as a dict.

    :ivar system: Grid connection (``capacity_sell``, ``capacity_buy``, ``efficiency``) and plant
        limits at the meter: ``max_sell_min`` / ``max_sell_max``, ``sell_at_connection``
        (quarter-hours where the connection is the sell limit), ``max_buy`` and
        ``buy_limited_by`` (``"connection"``, ``"batteries"`` or ``"no batteries"``).
    :ivar modules: Module name -> ``type`` and its figures: batteries ``power`` and
        ``capacity``; generators ``source``, ``typical_year``, ``years``, ``feb29_from_feb28``,
        ``energy`` (in the simulated period) and ``max_power``.
    :ivar markets: Market name (in clearing order) -> dataset name -> its alignment (see
        ``MarketAlignment``).
    :ivar other: Model index (``start``, ``end`` exclusive, ISO 8601 UTC; ``periods``,
        ``days``) and ``clearing_order`` (market names), ``reordered`` if it differs from the
        order of the user's list.
    """

    system: dict
    modules: dict[str, dict]
    markets: dict[str, dict[str, dict]]
    other: dict

    def to_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        return format_report(self.to_dict())


def presetup_report(
    system: System,
    markets: list[Market],
    alignment: MarketAlignment,
    generators: dict[str, dict],
    limits: PowerLimits,
    sequence: list[Market],
) -> PresetupReport:
    """
    Report of the presetup steps (call it after them).

    :param system: The converted system, generators already aligned.
    :param markets: The converted markets, in the order of the user's list.
    :param alignment: Result of ``align_markets``.
    :param generators: Result of ``align_generators``.
    :param limits: Result of ``power_limits``.
    :param sequence: Result of ``market_order``.
    :returns: The report.
    """
    index = alignment.index
    hours = RESOLUTION / pd.Timedelta("1h")
    battery_power = sum(b.max_power_output for b in system.batteries)
    if not system.batteries:
        buy_limited_by = "no batteries"
    elif system.capacity_buy <= battery_power / system.efficiency:
        buy_limited_by = "connection"
    else:
        buy_limited_by = "batteries"

    modules: dict[str, dict] = {}
    for battery in system.batteries:
        modules[battery.name] = {
            "type": "Battery",
            "power": float(battery.max_power_output),
            "capacity": float(battery.capacity),
        }
    for generator in system.generators:
        power = generator.production["power"].astype(float)
        modules[generator.name] = {
            "type": "Photovoltaic",
            **generators.get(generator.name, {}),
            "energy": float(power.sum() * hours),
            "max_power": float(power.max()) if len(power) else 0.0,
        }

    order = [m.parent_name for m in sequence]
    return PresetupReport(
        system={
            "capacity_sell": float(system.capacity_sell),
            "capacity_buy": float(system.capacity_buy),
            "efficiency": float(system.efficiency),
            "max_sell_min": float(limits.sell.min()),
            "max_sell_max": float(limits.sell.max()),
            "sell_at_connection": int((limits.sell >= system.capacity_sell - 1e-9).sum()),
            "max_buy": float(limits.buy),
            "buy_limited_by": buy_limited_by,
        },
        modules=modules,
        markets={name: alignment.datasets[name] for name in order},
        other={
            "start": index[0].isoformat(),
            "end": (index[-1] + RESOLUTION).isoformat(),
            "periods": len(index),
            "days": len(index) * hours / 24,
            "clearing_order": order,
            "reordered": order != [m.parent_name for m in markets],
        },
    )


def format_report(report: dict) -> str:
    """The text of a report (``PresetupReport.to_dict()``), in three blocks: System (grid
    connection, plant limits, one line per module), Markets (datasets with the same treatment
    share a line, in clearing order) and Other (model index). The clearing order itself is
    stored in the report but not printed."""
    s, o = report["system"], report["other"]
    periods = o["periods"]
    buy = (
        "0 MW (no batteries)"
        if s["buy_limited_by"] == "no batteries"
        else f"{_num(s['max_buy'])} MW (limited by the {s['buy_limited_by']})"
    )
    lines = [
        "Presetup",
        "System:",
        f"  Grid connection: sell {_num(s['capacity_sell'])} MW, buy {_num(s['capacity_buy'])} MW,"
        f" efficiency {_num(s['efficiency'], 3)}",
        f"  Plant sell limit at the meter: {_num(s['max_sell_min'])}-{_num(s['max_sell_max'])} MW"
        f" (the connection in {s['sell_at_connection']:,} of {periods:,} quarter-hours)",
        f"  Plant buy limit at the meter: {buy}",
    ]
    for name, module in report["modules"].items():
        lines.append(f"  {name} ({module['type']}): {_module_text(module)}")

    lines.append("Markets:")
    for market, datasets in report["markets"].items():
        lines.append(f"  {market}:")
        groups: dict[str, list[str]] = {}
        for name, dataset in datasets.items():
            text = _resolution_text(dataset)
            if dataset["zero_filled"]:
                text += f"; {dataset['zero_filled']:,} quarter-hours not published, set to 0"
            groups.setdefault(text, []).append(name)
        lines += [f"    {', '.join(names)}: {text}" for text, names in groups.items()]

    lines += [
        "Other:",
        f"  Model index: {_time_text(o['start'])} to {_time_text(o['end'])} UTC, "
        f"{periods:,} quarter-hours ({_num(o['days'])} days)",
    ]
    return "\n".join(lines)


def _module_text(module: dict) -> str:
    if module["type"] == "Battery":
        return f"{_num(module['power'])} MW, {_num(module['capacity'])} MWh"
    source = {"pvgis": "PVGIS", "profile": "own profile"}.get(module.get("source"), "unknown")
    if module.get("typical_year"):
        years = ", ".join(str(year) for year in module["years"])
        text = f"{source} typical year laid on {years}"
        if module.get("feb29_from_feb28"):
            text += " (29 February takes 28 February)"
    else:
        text = f"{source}, covers the simulated period"
    return f"{text}; {_num(module['energy'], 1)} MWh, max {_num(module['max_power'])} MW"


def _resolution_text(dataset: dict) -> str:
    resolution = " / ".join(
        f"{m // 60} h" if m % 60 == 0 else f"{m} min" for m in dataset["resolution_min"]
    )
    if dataset["conversion"] is None:
        return f"{resolution}, as is"
    return f"{resolution} -> 15 min, {dataset['conversion']}"


def _time_text(iso: str) -> str:
    return pd.Timestamp(iso).tz_convert("UTC").strftime("%Y-%m-%d %H:%M")


def _num(value: float, decimals: int = 2) -> str:
    """``1,234.5``: thousands separator, at most ``decimals`` decimals, no trailing zeros."""
    text = f"{value:,.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text
