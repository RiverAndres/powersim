"""Pure computations behind the Visualization tab (no Dash): plant ratings, energy flows,
captured prices, daily cycles, sanity checks, series labels and time windows.

Inputs are a run's ``inputs`` / ``kpis`` dicts and its wide time series (one column per
variable). Series are selected by variable prefix, never by market name.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ...runs._series import (
    energy,
    period_hours,
    plant_cycles,
    plant_ratings,  # noqa: F401 - used by visualization as od.plant_ratings
    run_flows,
    system_efficiency,
)

REVENUE_PREFIX = "B_benefit_"
REVENUE_STREAM_PREFIX = "B_"
ENERGY_PREFIX = "E_"
PRICE_PREFIX = "p_"
SOC_PREFIX = "SOC_"
MARKET_ENERGY_PREFIXES = ("E_sell_", "E_buy_", "E_up_", "E_down_")
DETAIL_DAYS = 7
SMALL_SHARE = 0.005  # bars below 0.5% of the reference are hidden (listed in a footnote)

# Energy flows between PV, battery and grid at the plant's internal node: (label, column, color
# key, side). Side: +1 to the grid, -1 into the battery. Battery -> grid is the discharge.
FLOWS = [
    ("PV → grid", "P_flow_pv_grid", "pv_to_grid", 1),
    ("Battery → grid", "P_storage_discharge", "battery_to_grid", 1),
    ("PV → battery", "P_flow_pv_battery", "pv_to_battery", -1),
    ("Grid → battery", "P_flow_grid_battery", "grid_to_battery", -1),
]

# PV the plant leaves unused (P_excess, split into P_excess_forced / _voluntary). Not called
# "curtailment" in the UI (user, 2026-12-02): the grid operator's curtailment is not simulated,
# so that word would suggest it is. Grid limit = does not fit through the connection; economic
# = left by choice (prices <= 0, backing a downward band...).
UNUSED_PV = "Unused PV"
UNUSED_GRID = "Unused PV (grid limit)"
UNUSED_ECONOMIC = "Unused PV (economic)"

# Human labels of operation series in the detail charts: fixed names, then "<market> <what>"
# by prefix (longest prefixes first).
SERIES_LABELS = {
    "P_generation": "PV generation",
    "P_storage_charge": "Battery charge",
    "P_storage_discharge": "Battery discharge",
    "P_system_export": "Grid export",
    "P_system_import": "Grid import",
    "P_excess": UNUSED_PV,
    "P_generation_used": "PV used",
    "P_excess_forced": UNUSED_GRID,
    "P_excess_voluntary": UNUSED_ECONOMIC,
    "P_clipping": "Inverter clipping",
}
SERIES_PREFIX_LABELS = [
    ("p_act_up_", "activation up price"),
    ("p_act_down_", "activation down price"),
    ("p_up_", "band up price"),
    ("p_down_", "band down price"),
    ("p_", "price"),
    ("P_sell_", "sell"),
    ("P_buy_", "buy"),
    ("P_up_", "activation up"),
    ("P_down_", "activation down"),
    ("Band_up_", "band up"),
    ("Band_down_", "band down"),
    ("SOC_", "SOC"),
]


# ---------- Period ----------


@dataclass(frozen=True)
class PeriodRule:
    """How to aggregate a run over time: pandas rule, noun, time format and the length of one
    period (``offset``)."""

    rule: str
    noun: str
    x_format: str
    offset: pd.DateOffset


MONTHLY = PeriodRule("MS", "month", "%b %Y", pd.DateOffset(months=1))
WEEKLY = PeriodRule("W-MON", "week", "%d %b %Y", pd.DateOffset(days=7))
DAILY = PeriodRule("D", "day", "%d %b", pd.DateOffset(days=1))


def period_rule(index: pd.DatetimeIndex) -> PeriodRule:
    """Monthly for runs longer than 90 days, weekly above 21 days, daily otherwise."""
    days = (index.max() - index.min()).days + 1 if len(index) else 0
    if days > 90:
        return MONTHLY
    if days > 21:
        return WEEKLY
    return DAILY


def aggregate(frame: pd.DataFrame, rule: PeriodRule) -> pd.DataFrame:
    """Sum of ``frame`` per period (weeks labelled by their Monday)."""
    if rule is WEEKLY:
        return frame.resample(rule.rule, label="left", closed="left").sum()
    return frame.resample(rule.rule).sum()


def partial_periods(index: pd.DatetimeIndex, rule: PeriodRule) -> pd.Series:
    """Per aggregated period, a note for periods the run does not fully cover (usually the
    first and last), e.g. "partial · 1 of 30 days"; "" for complete periods."""
    if len(index) == 0:
        return pd.Series(dtype=str)
    covered = aggregate(period_hours(index).to_frame("hours"), rule)["hours"]
    notes = {}
    for start, hours in covered.items():
        length = ((start + rule.offset) - start).total_seconds() / 3600
        if hours >= length - 0.5:
            notes[start] = ""
        elif rule is DAILY:
            notes[start] = f"partial · {hours:.0f} of {length:.0f} h"
        else:
            notes[start] = f"partial · {hours / 24:.0f} of {length / 24:.0f} days"
    return pd.Series(notes, dtype=str)


def period_days(period: dict) -> float | None:
    """Length of the simulated period in days (from ``run.inputs['period']``)."""
    dt_hours = period.get("dt_hours") or []
    n_periods = period.get("n_periods")
    if len(dt_hours) == 1 and n_periods:
        return n_periods * dt_hours[0] / 24
    if period.get("start") and period.get("end"):
        span = pd.Timestamp(period["end"]) - pd.Timestamp(period["start"])
        return span.total_seconds() / 86400 + (min(dt_hours) / 24 if dt_hours else 0)
    return None


# ---------- Plant ----------


def has_pv(inputs: dict, data: pd.DataFrame) -> bool:
    """The run has generation: a generator in the inputs or any non-zero ``P_generation``."""
    generating = "P_generation" in data and bool((data["P_generation"].abs() > 1e-9).any())
    return bool(inputs.get("generators")) or generating


def has_battery(inputs: dict) -> bool:
    return bool(inputs.get("batteries"))


# ---------- Prices and revenues ----------


def markets(data: pd.DataFrame) -> list[str]:
    """Markets of the run (suffixes of the ``B_benefit_*`` columns)."""
    return [c.removeprefix(REVENUE_PREFIX) for c in data.columns if c.startswith(REVENUE_PREFIX)]


def by_market(data: pd.DataFrame, prefix: str) -> pd.DataFrame:
    """Columns starting with ``prefix``, renamed to their market."""
    selected = [c for c in data.columns if c.startswith(prefix)]
    return data[selected].rename(columns=lambda c: c.removeprefix(prefix))


def cleared_periods(market_data: pd.DataFrame | None, market: str) -> pd.Series | None:
    """Periods in which ``market`` cleared: any of its stored volumes (``e_*`` datasets, not
    the ``*_realized`` activations) is not 0. The run stores the market data on the model index
    with 0 where the market published nothing (e.g. IntraDay03 before noon, the 2025-04-28
    blackout). None without volumes for that market."""
    if market_data is None or market_data.empty:
        return None
    dataset = market_data["dataset"]
    rows = market_data[
        (market_data["market"] == market)
        & dataset.str.startswith("e_")
        & ~dataset.str.endswith("_realized")
    ]
    if rows.empty:
        return None
    volumes = rows.pivot_table(index="time", columns="dataset", values="value", aggfunc="first")
    return (volumes.abs() > 0).any(axis=1)


def market_average_price(
    data: pd.DataFrame, market: str, market_data: pd.DataFrame | None = None
) -> float | None:
    """Time-average price ``p_<market>`` (€/MWh) over the periods in which the market cleared
    (``cleared_periods``; all periods without market data). None without a price."""
    column = f"{PRICE_PREFIX}{market}"
    if column not in data:
        return None
    price = data[column]
    cleared = cleared_periods(market_data, market)
    if cleared is not None:
        mask = cleared.reindex(price.index, fill_value=False).to_numpy()
        if mask.any():
            price = price[mask]
    return float(price.mean())


def market_activity(data: pd.DataFrame, market_data: pd.DataFrame | None = None) -> dict:
    """What the plant did in each market over the run (market name -> dict).

    Energy markets (``E_sell_`` / ``E_buy_`` columns), ``kind="energy"``: ``sold``,
    ``bought`` and ``net`` = sold − bought (MWh); ``sell_price`` / ``buy_price``: captured
    prices = revenue / energy (€/MWh, None without energy); ``market_avg``: market price
    averaged over the periods it cleared (``market_average_price``).

    Reserve markets, ``kind="reserve"``, per direction ("up", "down"): ``band`` (aFRR
    ``Band_*``) or ``offer`` (mFRR ``Offer_*``) average power (MW, time-weighted, absolute;
    None when the market has none), ``activated`` energy (MWh, absolute), ``band_price``:
    band revenue / Σ band × dt (€/MW·h, availability paid per hour of band) and
    ``activation_price``: energy-weighted activation price = activation revenue / activated
    energy with its sign (up +, down −, as export / import; user 2026-12-03): the price is
    the market's, whatever its sign. A down activation at −10 €/MWh shows −10 and earns
    (−energy × −10 > 0); at +19 it shows +19 and pays, like buying energy.
    """
    dt = period_hours(data.index)
    hours = float(dt.sum()) or 1.0

    def total(column):
        return float(data[column].sum()) if column in data else 0.0

    def ratio(numerator, denominator):
        return numerator / denominator if abs(denominator) > 1e-6 else None

    def mean_power(column):
        return float((data[column].abs() * dt).sum()) / hours if column in data else None

    activity = {}
    for market in markets(data):
        if f"E_sell_{market}" in data or f"E_buy_{market}" in data:
            sold, bought = total(f"E_sell_{market}"), -total(f"E_buy_{market}")
            activity[market] = {
                "kind": "energy",
                "sold": sold,
                "bought": bought,
                "net": sold - bought,
                "sell_price": ratio(total(f"B_sell_{market}"), sold),
                "buy_price": ratio(-total(f"B_buy_{market}"), bought),
                "market_avg": market_average_price(data, market, market_data),
            }
            continue
        entry = {"kind": "reserve"}
        for direction, sign in (("up", 1.0), ("down", -1.0)):
            band = f"Band_{direction}_{market}"
            band_hours = float((data[band].abs() * dt).sum()) if band in data else 0.0
            activated = abs(total(f"E_{direction}_{market}"))
            entry[direction] = {
                "band": mean_power(band),
                "offer": mean_power(f"Offer_{direction}_{market}"),
                "activated": activated,
                "band_price": ratio(total(f"B_band_{direction}_{market}"), band_hours)
                if band in data
                else None,
                "activation_price": ratio(total(f"B_act_{direction}_{market}"), sign * activated),
            }
        activity[market] = entry
    return activity


def revenue_streams(data: pd.DataFrame) -> tuple[pd.Series, dict[str, str]]:
    """Total per revenue component ``B_<component>_<market>`` (except ``B_benefit_*``),
    labelled "<market> · <component>", and the market of each label."""
    market_list = markets(data)
    totals, market_of = {}, {}
    for column in data.columns:
        if not column.startswith(REVENUE_STREAM_PREFIX) or column.startswith(REVENUE_PREFIX):
            continue
        market = next((m for m in market_list if column.endswith(f"_{m}")), None)
        if market is None:
            continue
        component = column.removeprefix(REVENUE_STREAM_PREFIX).removesuffix(f"_{market}")
        label = f"{market} · {component.replace('_', ' ')}"
        totals[label] = float(data[column].sum())
        market_of[label] = market
    return pd.Series(totals, dtype=float), market_of


def market_energy(data: pd.DataFrame) -> tuple[pd.Series, dict[str, str]]:
    """Total energy per market and direction (``E_sell_/E_buy_/E_up_/E_down_``), signed,
    labelled "<market> · <direction>", and the market of each label."""
    totals, market_of = {}, {}
    for column in data.columns:
        prefix = next((p for p in MARKET_ENERGY_PREFIXES if column.startswith(p)), None)
        if prefix is None:
            continue
        market = column.removeprefix(prefix)
        label = f"{market} · {prefix.removeprefix(ENERGY_PREFIX).rstrip('_')}"
        totals[label] = float(data[column].sum())
        market_of[label] = market
    return pd.Series(totals, dtype=float), market_of


def hide_small(values: pd.Series, reference: float, what: str) -> tuple[pd.Series, str]:
    """Drop entries below ``SMALL_SHARE`` of ``reference``; footnote listing them."""
    if not reference:
        return values, ""
    small = values.abs() < SMALL_SHARE * reference
    if not small.any():
        return values, ""
    hidden = ", ".join(values.index[small])
    return values[~small], f"Hidden (<{SMALL_SHARE:.1%} {what}): {hidden}"


# ---------- Energy flows ----------


def flows_frame(data: pd.DataFrame) -> pd.DataFrame:
    """The PV/battery/grid flows per period (MWh) at the internal node, before the system
    efficiency: to the grid positive, into the battery negative. Stored in runs of schema 7+,
    computed for older runs (``run_flows``)."""
    split = run_flows(data)
    discharge = (
        data["P_storage_discharge"] if "P_storage_discharge" in data else 0.0 * split.iloc[:, 0]
    )
    split = split.assign(P_storage_discharge=discharge)
    hours = period_hours(data.index)
    return pd.DataFrame(
        {label: side * split[column].abs() * hours for label, column, _, side in FLOWS},
        index=data.index,
    )


def sankey_links(
    data: pd.DataFrame, inputs: dict | None = None
) -> tuple[list[tuple[str, str, float]], float]:
    """Energy flows (source, target, MWh) and the PV generation (MWh).

    Battery losses are what enters the battery and is neither discharged nor left in it at the
    end (``battery_stored_change``, needs ``inputs``): energy left at the end goes to "Left in
    battery", energy stored at the start comes from "Initial charge". System losses are the
    residual between what PV generates / the battery discharges and what reaches the grid or
    the battery (system efficiency). The PV the plant leaves unused is split into the part that
    does not fit through the grid connection and the part left by choice (economic) when the run
    stores the split. The inverter clipping (``P_clipping``, runs of schema 6+) leaves PV too,
    so the PV node and the returned generation are the production before the inverter limit.
    Zero flows are kept (the figure drops them).
    """
    # Built from the exact run totals (user, 2026-12-02), not from the per-period flow split
    # (E_system_sell_* / E_storage_charge_*): with the meter netted per period that split put
    # more energy into the battery than it charged. Only the batteries take from the grid and
    # only the grid takes from the batteries, so: grid -> battery = import x efficiency, battery
    # -> grid = discharge x efficiency (at the meter), PV gets the rest of each; every flow at
    # the meter, losses in between.
    pv = energy(data, "P_generation")
    clipping = energy(data, "P_clipping")
    unused = energy(data, "P_excess")
    charged = energy(data, "P_storage_charge")
    discharged = energy(data, "P_storage_discharge")
    exported = energy(data, "P_system_export")
    imported = energy(data, "P_system_import")
    stored = battery_stored_change(data, inputs or {})
    efficiency = system_efficiency(inputs)
    grid_to_battery = min(imported * efficiency, charged)
    pv_to_battery = max(charged - grid_to_battery, 0.0)
    battery_to_grid = min(discharged * efficiency, exported)
    pv_to_grid = min(max(exported - battery_to_grid, 0.0), max(pv - unused - pv_to_battery, 0.0))
    battery_losses = max(charged - discharged - stored, 0.0)
    # PV-side residual: transformer losses plus energy the model imports and exports in the
    # same period (only the netted meter is in the run), so the PV node balances exactly.
    system_from_pv = max(pv - unused - pv_to_battery - pv_to_grid, 0.0)
    system_from_battery = max(discharged - battery_to_grid, 0.0)
    links = [
        ("PV", "Grid export", pv_to_grid),
        ("PV", "Battery", pv_to_battery),
        ("Grid import", "Battery", grid_to_battery),
        ("Grid import", "System losses", max(imported - grid_to_battery, 0.0)),
        ("Initial charge", "Battery", max(0.0, -stored)),
        ("Battery", "Grid export", battery_to_grid),
        *(
            [
                ("PV", UNUSED_GRID, energy(data, "P_excess_forced")),
                ("PV", UNUSED_ECONOMIC, energy(data, "P_excess_voluntary")),
            ]
            if "P_excess_forced" in data
            else [("PV", UNUSED_PV, unused)]
        ),
        ("PV", "Inverter clipping", clipping),
        ("PV", "System losses", _negligible(system_from_pv, pv)),
        ("Battery", "System losses", _negligible(system_from_battery, charged)),
        ("Battery", "Battery losses", battery_losses),
        ("Battery", "Left in battery", max(stored, 0.0)),
    ]
    return links, pv + clipping


def battery_stored_change(data: pd.DataFrame, inputs: dict) -> float:
    """Energy in the batteries at the end minus at the start (MWh, in the cells): last
    ``SOC_<name>`` minus ``soc_initial``, times the capacity. 0 without batteries or SOC."""
    total = 0.0
    for battery in inputs.get("batteries", []):
        column = f"{SOC_PREFIX}{battery.get('name')}"
        if column in data and len(data) and battery.get("capacity"):
            start = battery.get("soc_initial") or 0.0
            total += (float(data[column].iloc[-1]) - start) * battery["capacity"]
    return total if abs(total) > 1e-6 else 0.0


# ---------- Battery ----------


def daily_cycles(data: pd.DataFrame, inputs: dict) -> pd.Series:
    """Equivalent cycles per day, counted as in the model (``plant_cycles``: energy through the
    cells over twice the capacity), so the daily limit check matches the constraint."""
    cycles = plant_cycles(data, inputs)
    if cycles.empty:
        return pd.Series(dtype=float)
    return cycles.resample("D").sum()


def cycle_limit(inputs: dict) -> float | None:
    """Strictest ``max_cycles_day`` of the batteries (None if none is set)."""
    limits = [b["max_cycles_day"] for b in inputs.get("batteries", []) if b.get("max_cycles_day")]
    return min(limits) if limits else None


SOC_MAX_BINS = 48  # columns of the SOC heatmap at most (user, 2026-12-03)


@dataclass(frozen=True)
class TimeBins:
    """Consecutive time bins: ``edges`` are the n + 1 boundaries (UTC), ``noun`` names one bin
    ("half-month") and ``tick_unit`` the period that gets one axis label: the bin itself, or
    the month for half-months (labels stay one per month)."""

    edges: pd.DatetimeIndex
    noun: str
    tick_unit: str  # "bin" or "month"
    tick_format: str

    @property
    def starts(self) -> pd.DatetimeIndex:
        return self.edges[:-1]

    def labels(self) -> list[str]:
        """Hover label of each bin: "16–31 Jan 2025", "Jan 2025", "Jan–Mar 2025"..."""
        return [_bin_label(a, b) for a, b in zip(self.edges[:-1], self.edges[1:], strict=True)]

    def ticks(self) -> tuple[pd.DatetimeIndex, list[str]]:
        """Centre and label of every tick unit (whole months for half-month bins)."""
        if self.tick_unit == "month":
            bounds = [e for e in self.edges if e.day == 1]
            bounds = sorted({self.edges[0], *bounds, self.edges[-1]})
        else:
            bounds = list(self.edges)
        starts, ends = pd.DatetimeIndex(bounds[:-1]), pd.DatetimeIndex(bounds[1:])
        centres = starts + (ends - starts) / 2
        return centres, [s.strftime(self.tick_format) for s in starts]


# Bin candidates, finest first: (noun, pandas frequency, tick unit, tick label format).
_SHORT_RUN_BINS = [("day", "D", "bin", "%d %b"), ("week", "W-MON", "bin", "%d %b<br>%Y")]
_LONG_RUN_BINS = [
    ("half-month", "SMS-16", "month", "%b<br>%Y"),
    ("month", "MS", "bin", "%b<br>%Y"),
    ("2 months", "2MS", "bin", "%b<br>%Y"),
    ("quarter", "3MS", "bin", "%b<br>%Y"),
    ("half-year", "6MS", "bin", "%b<br>%Y"),
    ("year", "12MS", "bin", "%Y"),
]


def soc_bins(index: pd.DatetimeIndex, max_bins: int = SOC_MAX_BINS) -> TimeBins:
    """Columns of the SOC heatmap: the finest bins with at most ``max_bins`` columns. Runs
    longer than 90 days (monthly charts) start at half-months (1st-15th, 16th-end; user,
    2026-12-03), shorter runs at days, then weeks; above, months, 2 months, quarters..."""
    candidates = _LONG_RUN_BINS if period_rule(index) is MONTHLY else _SHORT_RUN_BINS
    candidates = candidates + [c for c in _LONG_RUN_BINS if c not in candidates]
    for candidate in candidates:
        edges = _bin_edges(index, candidate[1])
        if len(edges) - 1 <= max_bins:
            break
    noun, _, tick_unit, tick_format = candidate
    return TimeBins(edges, noun, tick_unit, tick_format)


def _bin_edges(index: pd.DatetimeIndex, freq: str) -> pd.DatetimeIndex:
    """Boundaries of the ``freq`` bins covering ``index`` (first <= index.min(), last > max)."""
    first, last = index.min(), index.max()
    day = first.normalize()
    if freq == "D":
        start = day
    elif freq == "W-MON":
        start = day - pd.Timedelta(days=day.dayofweek)
    elif freq == "SMS-16":
        start = day.replace(day=1 if day.day < 16 else 16)
    else:  # k months, aligned on January
        months = int(freq.removesuffix("MS") or 1)
        start = day.replace(day=1, month=(day.month - 1) // months * months + 1)
    edges = pd.date_range(start, last + pd.DateOffset(years=1, days=1), freq=freq)
    return edges[: edges.searchsorted(last, side="right") + 1]


def _bin_label(start: pd.Timestamp, end: pd.Timestamp) -> str:
    last = end - pd.Timedelta(days=1)
    if end - start <= pd.Timedelta(days=1):
        return start.strftime("%d %b %Y")
    if start.day == 1 and end.day == 1:  # whole months
        if (start.year, start.month) == (last.year, last.month):
            return start.strftime("%b %Y")
        if start.year == last.year:
            return f"{start:%b}–{last:%b %Y}"
        return f"{start:%b %Y} – {last:%b %Y}"
    if (start.year, start.month) == (last.year, last.month):
        return f"{start.day}–{last.day} {start:%b %Y}"
    return f"{start.day} {start:%b} – {last.day} {last:%b %Y}"


def soc_grid(data: pd.DataFrame, bins: TimeBins | None = None) -> pd.DataFrame:
    """Mean SOC of all batteries (0-1): hour of day (rows) × time bin (columns, one per bin
    of ``bins``, labelled by its start; NaN where a bin has no data). ``bins`` defaults to
    ``soc_bins(data.index)``."""
    soc_columns = [c for c in data.columns if c.startswith(SOC_PREFIX)]
    if not soc_columns:
        return pd.DataFrame()
    bins = bins or soc_bins(data.index)
    soc = data[soc_columns].mean(axis=1)
    position = bins.edges.searchsorted(soc.index, side="right") - 1
    grid = soc.groupby([position, soc.index.hour]).mean().unstack(level=0).sort_index()
    grid = grid.reindex(columns=range(len(bins.starts)))
    grid.columns = bins.starts
    return grid


# ---------- Plant sizing ----------


def battery_duration(data: pd.DataFrame, power: float | None, points: int = 201) -> pd.DataFrame:
    """Battery net power duration curve: net = |discharge| − |charge| as % of the total
    battery ``power`` (MW; discharge +, charge −), sorted from highest, time-weighted by the
    period length. ``points`` values over the share of time (index ``time_share``, 0-100 %),
    column ``net_percent``. Empty without a power rating or storage series."""
    if not power or not {"P_storage_charge", "P_storage_discharge"} & set(data.columns):
        return pd.DataFrame(columns=["net_percent"])
    zero = pd.Series(0.0, index=data.index)
    net = data.get("P_storage_discharge", zero).abs() - data.get("P_storage_charge", zero).abs()
    percent = (net / power * 100).to_numpy()
    dt = period_hours(data.index).to_numpy()
    order = np.argsort(-percent)
    cumulative = np.cumsum(dt[order]) / dt.sum()
    share = np.linspace(0, 1, points)
    return pd.DataFrame(
        {"net_percent": np.interp(share, cumulative, percent[order])},
        index=pd.Index(share * 100, name="time_share"),
    )


def curves_differ(a: pd.DataFrame, b: pd.DataFrame, tolerance: float = 5.0) -> bool:
    """Whether two duration curves (``net_percent`` over ``time_share``, both in %) differ by
    at least ``tolerance`` percentage points somewhere (compared on the points of ``a``)."""
    if a.empty or b.empty:
        return True
    other = np.interp(a.index.to_numpy(float), b.index.to_numpy(float), b["net_percent"].to_numpy())
    return bool(np.max(np.abs(a["net_percent"].to_numpy() - other)) >= tolerance)


# ---------- Detail ----------


def series_labels(variables) -> dict[str, str]:
    """Human labels of operation series ("PV generation", "AFRR band up"...) by name/prefix."""
    labels = {}
    for variable in variables:
        if variable in SERIES_LABELS:
            labels[variable] = SERIES_LABELS[variable]
            continue
        for prefix, what in SERIES_PREFIX_LABELS:
            if variable.startswith(prefix):
                labels[variable] = f"{variable.removeprefix(prefix)} {what}"
                break
    return labels


def week_options(index: pd.DatetimeIndex) -> list[dict]:
    """Consecutive 7-day windows from the first period: dropdown options (value = start date)."""
    if len(index) == 0:
        return []
    starts = pd.date_range(index.min().normalize(), index.max(), freq=f"{DETAIL_DAYS}D")
    return [
        {
            "label": f"Week {i} · {start:%Y-%m-%d} → "
            f"{min(start + pd.Timedelta(days=DETAIL_DAYS - 1), index.max()):%Y-%m-%d}",
            "value": start.isoformat(),
        }
        for i, start in enumerate(starts, start=1)
    ]


def time_window(data: pd.DataFrame, start, days: int = DETAIL_DAYS) -> pd.DataFrame:
    """Rows of ``data`` in ``[start, start + days)``; from the first period if ``start`` is None."""
    if data.empty:
        return data
    begin = data.index.min() if start is None else pd.Timestamp(start)
    if begin.tzinfo is None and data.index.tz is not None:
        begin = begin.tz_localize(data.index.tz)
    window = data[(data.index >= begin) & (data.index < begin + pd.Timedelta(days=days))]
    if window.empty:  # stale value from another run
        return time_window(data, None, days)
    return window


# ---------- Helpers ----------


def _negligible(value: float, reference: float) -> float:
    """``value``, or 0 when it is a rounding residual (< 0.01% of ``reference``)."""
    return value if value > 1e-4 * max(reference, 1.0) else 0.0
