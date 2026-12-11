"""Visualization tab: overview of one saved run.

Sections: configuration, headline numbers, economics, energy flows, plant sizing, battery and a
7-day operation detail. Derived indicators come from ``powersim.runs.indicators`` (computed
once per run in the overview callback). Only aggregated data (totals, per month/week/day,
month x hour) is sent to the browser, except in the detail. Computations live in ``overview_data.py``; this module turns
them into generic components and figures. Notes: ``.claude/dashboard/visualization.md``.
"""

import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, dcc, html

from ...runs._series import battery_power
from ...runs.indicators import Indicator, all_indicators
from ...visualization.styles import FLOW_COLORS, NODE_COLORS, STATUS_COLORS, market_color, to_rgb
from ..components import (
    EMPTY_FIGURE,
    chart_card,
    columns,
    data_table,
    field,
    hero_strip,
    load_run,
    load_timeseries,
    note,
    section,
    spec_card,
    stack,
    stat_heading,
    stat_list,
    stat_row,
    table_line,
)
from ..figures import (
    HOVER_LABEL,
    add_right_axis,
    apply_theme,
    area_figure,
    hbar_figure,
    heatmap_figure,
    histogram_figure,
    line_figure,
    message_figure,
    nice_bound,
    rows_figure,
    sankey_figure,
    stacked_bar_figure,
)
from ..formatting import compact_text
from . import overview_data as od
from .base import Tab

BAND_PREFIX = "Band_"
MARKET_OPERATION_PREFIXES = ("P_sell_", "P_buy_", "P_up_", "P_down_", "Band_up_", "Band_down_")

# Sankey nodes: label -> (color key, column). Sources on the left (PV above Grid import),
# Battery in the middle, Grid export on the right. Loss and unused-PV nodes get their own x
# (0.72, room for labels such as "Unused PV (economic) · 3,955 MWh") so they are not pushed
# under the tall Grid export node, but are stacked with it ("out"), below it. y is computed from the flows (``sankey_figure(columns=...)``) so every column fits
# whatever the node sizes (a standalone battery has one tall Grid import node), with a 30 px gap
# that keeps the labels of small nodes apart. Labels of the right-hand nodes are drawn on their
# left (plotly does so for the last layer).
NODES = {
    "PV": ("pv", 0.01),
    "Grid import": ("grid", 0.01),
    "Initial charge": ("battery", 0.01),  # energy in the batteries at the start
    "Battery": ("battery", 0.5),
    "Grid export": ("grid", (0.97, "out")),
    "System losses": ("losses", (0.72, "out")),
    od.UNUSED_PV: ("curtailment", (0.72, "out")),  # runs without the grid / economic split
    od.UNUSED_GRID: ("curtailment_forced", (0.72, "out")),
    od.UNUSED_ECONOMIC: ("curtailment_voluntary", (0.72, "out")),
    "Inverter clipping": ("clipping", (0.72, "out")),  # runs of schema 6+
    "Battery losses": ("losses", (0.72, "out")),
    "Left in battery": ("battery", (0.72, "out")),  # energy in the batteries at the end
}
# Generation row of the operation detail: PV used, then the unused PV and the inverter
# clipping stacked on top.
GENERATION_COLORS = {
    "P_generation_used": NODE_COLORS["pv"],
    "P_excess": NODE_COLORS["curtailment"],
    "P_excess_forced": NODE_COLORS["curtailment_forced"],
    "P_excess_voluntary": NODE_COLORS["curtailment_voluntary"],
    "P_clipping": NODE_COLORS["clipping"],
}
SINKS = {
    od.UNUSED_PV,
    od.UNUSED_GRID,
    od.UNUSED_ECONOMIC,
    "Inverter clipping",
    "Battery losses",
    "System losses",
    "Left in battery",
}
# SOC line on the right axis of the storage row (one battery; several get palette colors).
SOC_COLOR = "#e599f7"
SANKEY_HEIGHT = 520
INDICATOR_CHART_HEIGHT = 340
# Readable names of market parameters.
MARKET_PARAM_LABELS = {
    "act": "activation",
    "max_sell": "max sell (MW)",
    "max_buy": "max buy (MW)",
    "max_up": "max up (MW)",
    "max_down": "max down (MW)",
}
HIDDEN_MARKET_PARAMS = {"seed"}
DAYS_PER_YEAR = 365.25  # revenue per year = total / (days simulated / 365.25), user 2026-11-30
NO_FLOWS = "No energy flows between the assets and the grid in this run"

OVERVIEW_GRAPHS = [
    "visualization-revenue",
    "visualization-revenue-markets",
    "visualization-energy-sankey",
    "visualization-energy-markets",
    "visualization-flows",
    "visualization-soc-heatmap",
    "visualization-daily-cycles",
]
FOOTNOTES = [
    "visualization-energy-markets-note",
    "visualization-daily-cycles-note",
]
# Cards whose title and hint follow the run (aggregation period).
DYNAMIC_HEADS = ["visualization-revenue", "visualization-flows", "visualization-soc-heatmap"]


def layout() -> list:
    week = dcc.Dropdown(id="visualization-week", options=[], value=None, clearable=False)
    return [
        section("Configuration", stack(id="visualization-plant")),
        section("Headline numbers", stack(id="visualization-kpis")),
        section(
            "Economics",
            columns(
                [
                    chart_card(
                        "visualization-revenue",
                        "Revenue by month",
                        "€ per month, by market",
                        380,
                        dynamic_head=True,
                    ),
                    chart_card(
                        "visualization-revenue-markets",
                        "Revenue by market",
                        "€ over the period · streams per market · net: white tick",
                        MARKET_REVENUE_HEIGHT,
                    ),
                ],
                widths=[2, 1],
            ),
        ),
        section(
            "Energy flows",
            [
                columns(
                    [
                        chart_card(
                            "visualization-energy-sankey",
                            "Energy flows",
                            "MWh over the period",
                            SANKEY_HEIGHT,
                        ),
                        chart_card(
                            "visualization-energy-markets",
                            "Energy by market",
                            "MWh over the period · sold +, bought −",
                            SANKEY_HEIGHT,
                            footnote_id="visualization-energy-markets-note",
                        ),
                    ]
                ),
                chart_card(
                    "visualization-flows",
                    "Energy flows by month",
                    "MWh per month · export ↑ by source, battery charge ↓ by source",
                    340,
                    dynamic_head=True,
                ),
            ],
        ),
        section(
            "Plant sizing",
            stack(id="visualization-sizing"),
            id="visualization-sizing-section",
        ),
        section(
            "Battery",
            [
                columns(
                    [
                        chart_card(
                            "visualization-soc-heatmap",
                            "Battery state of charge",
                            "mean SOC by month and hour",
                            340,
                            dynamic_head=True,
                        ),
                        chart_card(
                            "visualization-daily-cycles",
                            "Daily cycles distribution",
                            "days per cycles/day bin",
                            340,
                            footnote_id="visualization-daily-cycles-note",
                        ),
                    ],
                    id="visualization-battery-charts",
                ),
                note("No battery in this run.", id="visualization-battery-empty", hidden=True),
            ],
        ),
        section(
            "Operation detail",
            [
                field("Week", week),
                chart_card(
                    "visualization-assets",
                    "Assets",
                    "Generation, storage and power at the POI · MW",
                    720,
                ),
                chart_card(
                    "visualization-markets",
                    "Markets",
                    "Prices and operation per market · bands as dashed lines",
                    620,
                ),
            ],
        ),
    ]


def register(app, run_input) -> None:
    @app.callback(
        Output("visualization-plant", "children"),
        Output("visualization-kpis", "children"),
        *[Output(graph_id, "figure") for graph_id in OVERVIEW_GRAPHS],
        *[Output(note_id, "children") for note_id in FOOTNOTES],
        *[
            Output(f"{card_id}-{part}", "children")
            for card_id in DYNAMIC_HEADS
            for part in ("title", "hint")
        ],
        Output("visualization-battery-charts", "hidden"),
        Output("visualization-battery-empty", "hidden"),
        Output("visualization-week", "options"),
        Output("visualization-week", "value"),
        Output("visualization-sizing", "children"),
        Output("visualization-sizing-section", "hidden"),
        run_input,
    )
    def show_overview(path):
        return overview_outputs(path)

    @app.callback(
        Output("visualization-assets", "figure"),
        Output("visualization-markets", "figure"),
        run_input,
        Input("visualization-week", "value"),
    )
    def show_detail(path, week):
        return detail_outputs(path, week)


def overview_outputs(path) -> tuple:
    """Outputs of the overview callback, in the order of its ``Output`` list."""
    if not path:
        return (
            *([], []),
            *[EMPTY_FIGURE] * len(OVERVIEW_GRAPHS),
            *[""] * len(FOOTNOTES),
            *[no_head for _ in DYNAMIC_HEADS for no_head in ("", "")],
            False,
            True,
            [],
            None,
            [],
            True,
        )
    run = load_run(path)
    data = load_timeseries(path)
    rule = od.period_rule(data.index)
    soc_bins = od.soc_bins(data.index)
    battery = od.has_battery(run.inputs)
    weeks = od.week_options(data.index)
    by_market, by_market_note = energy_by_market_view(data)
    cycles, cycles_note = daily_cycles_view(data, run.inputs)
    results = all_indicators(run.inputs, run.kpis, data, run.market_data)
    power = od.plant_ratings(run.inputs)["battery_power"]
    sizing = [
        power_ratios_table(run.inputs, data),
        *plant_sizing(results, od.battery_duration(data, power)),
    ]
    heads = [
        f"Revenue by {rule.noun}",
        f"€ per {rule.noun}, by market",
        f"Energy flows by {rule.noun}",
        f"MWh per {rule.noun} · export ↑ by source, battery charge ↓ by source",
        "Battery state of charge",
        f"mean SOC by {soc_bins.noun} and hour",
    ]
    return (
        [spec_card(plant_groups(run.inputs, data))],
        headline_blocks(run, data),
        period_revenue_figure(data, rule),
        market_revenue_figure(data),
        energy_sankey_figure(data, run.inputs),
        by_market,
        period_flows_figure(data, rule),
        soc_heatmap_figure(data, soc_bins),
        cycles,
        by_market_note,
        cycles_note,
        *heads,
        not battery,
        battery,
        weeks,
        weeks[0]["value"] if weeks else None,
        sizing,
        not sizing,
    )


def detail_outputs(path, week) -> tuple:
    """Outputs of the detail callback: assets and markets charts of the chosen 7-day window,
    drawn as steps (each value constant over its period; user, 2026-11-30)."""
    if not path:
        return EMPTY_FIGURE, EMPTY_FIGURE
    window = od.time_window(load_timeseries(path), week)
    labels = od.series_labels([*window.columns, "P_generation_used"])
    return (
        assets_figure_from(window, labels=labels, step=True),
        markets_figure_from(window, bands_as_lines=True, labels=labels, step=True),
    )


# ---------- Plant, headline numbers, checks ----------


def plant_groups(inputs: dict, data: pd.DataFrame | None = None) -> list[dict]:
    """``spec_card`` groups of the simulated plant, physical first: grid connection, one group
    per PV generator and per battery, then markets and period. PV / battery groups only when
    the run has them; a missing rating falls back to the observed maximum in ``data``."""
    data = data if data is not None else pd.DataFrame()
    groups = [grid_group(inputs, data)]
    if od.has_pv(inputs, data):
        groups += pv_groups(inputs, data)
    if od.has_battery(inputs):
        groups += battery_groups(inputs, data)
    markets = market_group(inputs)
    if markets["rows"]:
        groups.append(markets)
    groups.append(period_group(inputs))
    return groups


def grid_group(inputs: dict, data: pd.DataFrame) -> dict:
    """Grid connection: export / import capacity (MW) and system efficiency."""
    system = inputs.get("system", {})
    efficiency = system.get("efficiency")
    rows = [
        _rated_or_observed(
            "Export capacity", system.get("capacity_sell"), data, "P_system_export", "Max export"
        ),
        _rated_or_observed(
            "Import capacity", system.get("capacity_buy"), data, "P_system_import", "Max import"
        ),
    ]
    if efficiency is not None:
        rows.append(stat_row("Efficiency", f"{efficiency:.0%}"))
    return {"title": "Grid connection", "color": NODE_COLORS["grid"], "rows": rows}


PV_SOURCES = {"pvgis": "PVGIS typical year (P50)", "profile": "User profile"}
# Labels of Photovoltaic(tracker=...); other values (runs saved before the names were fixed,
# e.g. "single_axis") are shown with spaces instead of underscores.
PV_TRACKERS = {None: "fixed", "single_N_S": "single axis N-S", "dual": "dual axis"}


def pv_groups(inputs: dict, data: pd.DataFrame) -> list[dict]:
    """One group per PV generator: peak and nominal power (DC/AC ratio), location, tracker,
    production source and equivalent hours (a typical year only). Runs before schema 5 show
    their orientation and performance factor (``losses``) instead. Missing values are skipped."""
    generators = inputs.get("generators") or [{}]
    groups = []
    for generator in generators:
        rows = []
        if generator.get("peak_power") is not None:
            rows.append(stat_row("Peak power", _fmt(generator["peak_power"], "MW")))
        elif len(generators) == 1:
            rows.append(_rated_or_observed("Peak power", None, data, "P_generation", "Max output"))
        peak, nominal = generator.get("peak_power"), generator.get("nominal_power")
        if nominal is not None:
            ratio = f" · DC/AC {peak / nominal:.2f}" if peak else ""
            rows.append(stat_row("Nominal power", _fmt(nominal, "MW") + ratio))
        lat, lon = generator.get("latitude"), generator.get("longitude")
        if lat is not None and lon is not None:
            rows.append(
                stat_row(
                    "Location",
                    f"{abs(lat):.1f}° {'N' if lat >= 0 else 'S'} · "
                    f"{abs(lon):.1f}° {'E' if lon >= 0 else 'W'}",
                )
            )
        orientation = " · ".join(
            f"{name} {generator[key]:g}°"
            for name, key in (("tilt", "tilt"), ("azimuth", "azimuth"))
            if generator.get(key) is not None
        )
        if orientation:
            rows.append(stat_row("Orientation", orientation))
        if "tracker" in generator and generator.get("source") != "profile":  # PVGIS only
            tracker = generator["tracker"]
            tracker = PV_TRACKERS.get(tracker) or str(tracker).replace("_", " ")
            rows.append(stat_row("Tracker", tracker))
        source = PV_SOURCES.get(generator.get("source"))
        if source:
            rows.append(stat_row("Production", source))
        if generator.get("equivalent_hours") is not None:
            rows.append(
                stat_row(
                    "Equivalent hours",
                    f"{generator['equivalent_hours']:,.0f} h",
                    title="Annual energy / peak power (MWh/MWp) of the typical year",
                )
            )
        if generator.get("losses") is not None:
            rows.append(
                stat_row(
                    "Performance factor",
                    f"{generator['losses']:.0%}",
                    title=f"PV output × {generator['losses']:g} (input 'losses')",
                )
            )
        groups.append(
            {
                "title": "PV",
                "color": NODE_COLORS["pv"],
                "subtitle": generator.get("name"),
                "rows": rows,
            }
        )
    return groups


def battery_groups(inputs: dict, data: pd.DataFrame) -> list[dict]:
    """One group per battery: power (and minimum), capacity, duration, RTE, usable and initial
    SOC and cycle limits. Missing values are skipped."""
    batteries = inputs.get("batteries", [])
    groups = []
    for battery in batteries:
        power = battery_power(battery)
        capacity = battery.get("capacity")
        rows = []
        if power is not None:
            minimum = battery.get("min_power_output")
            rows.append(
                stat_row(
                    "Power",
                    _fmt(power, "MW") + (f" · min {minimum:g}" if minimum else ""),
                    title=f"max {power:g} MW" + (f" · min {minimum:g} MW" if minimum else ""),
                )
            )
        elif len(batteries) == 1:
            rows.append(
                _rated_or_observed("Power", None, data, "P_storage_discharge", "Max output")
            )
        if capacity is not None:
            rows.append(stat_row("Capacity", _fmt(capacity, "MWh")))
        if capacity and power:
            rows.append(stat_row("Duration", _fmt(capacity / power, "h")))
        if battery.get("rte") is not None:
            rows.append(stat_row("RTE", f"{battery['rte']:.0%}"))
        dod, soc_max = battery.get("dod"), battery.get("soc_max")
        if dod is not None or soc_max is not None:
            low = 1 - (dod if dod is not None else 1.0)
            high = soc_max if soc_max is not None else 1.0
            rows.append(stat_row("Usable SOC", f"{low * 100:.0f}–{high * 100:.0f} %"))
        if battery.get("soc_initial") is not None:
            rows.append(stat_row("Initial SOC", f"{battery['soc_initial']:.0%}"))
        rows += [
            stat_row(label, f"{battery[key]:g} /day")
            for key, label in (
                ("max_cycles_day", "Max cycles"),
                ("max_cycles_day_monthly_avg", "Monthly avg limit"),
                ("max_cycles_day_yearly_avg", "Yearly avg limit"),
            )
            if battery.get(key) is not None
        ]
        groups.append(
            {
                "title": "Battery",
                "color": NODE_COLORS["battery"],
                "subtitle": battery.get("name"),
                "rows": rows,
            }
        )
    return groups


def market_group(inputs: dict) -> dict:
    """One row per market with only its name (no value), and each of its parameters as an
    indented dim row below it (e.g. "activation  bin_max", "max up (MW)  2"). Parameters not
    worth showing (``HIDDEN_MARKET_PARAMS``, e.g. the activation seed) and empty ones are
    skipped."""
    rows = []
    for market in inputs.get("markets", []):
        rows.append(
            stat_row(market["type"], "", title=market["type"])
            | {"color": market_color(market["type"])}
        )
        rows += [
            stat_row(MARKET_PARAM_LABELS.get(key, key), _param_text(param)) | {"indent": True}
            for key, param in (market.get("params") or {}).items()
            if param is not None and key not in HIDDEN_MARKET_PARAMS
        ]
    return {"title": "Markets", "rows": rows}


def _param_text(param) -> str:
    """A market parameter as text: numbers without trailing zeros (2.0 -> "2")."""
    if isinstance(param, float):
        return f"{param:g}"
    return str(param)


def period_group(inputs: dict) -> dict:
    """Simulated period: dates and length in days (the resolution is in the status row)."""
    period = inputs.get("period", {})
    days = od.period_days(period)
    rows = []
    if period.get("start") and period.get("end"):
        rows.append(stat_row("Dates", f"{period['start'][:10]} → {period['end'][:10]}"))
    if days:
        rows.append(stat_row("Days", f"{days:,.0f} d"))
    return {"title": "Period", "rows": rows}


def headline_blocks(run, data: pd.DataFrame) -> list:
    """Left (2/3): hero strip (total, per year, cycles) above the markets table; right (1/3):
    the energy list. Columns keep their natural height. PV / battery rows only when the run has
    them."""
    markets = data_table(
        market_columns(data),
        market_rows(run.kpis, data, run.market_data),
        title="Markets",
        hint="whole period",
    )
    energy = stat_list("Energy", energy_rows(run, data), hint="MWh over the period")
    left = stack([hero_strip(hero_items(run)), markets])
    return [columns([left, energy], widths=[2, 1], align_start=True)]


def hero_items(run) -> list[dict]:
    """Headline numbers: total revenue, revenue per year and, with a battery, equivalent
    cycles (the battery wear behind the revenue)."""
    kpis = run.kpis
    total = kpis.get("revenue_total")
    days = od.period_days(run.inputs.get("period", {}))
    years = days / DAYS_PER_YEAR if days else None
    per_year = total / years if total is not None and years else None
    power = od.plant_ratings(run.inputs)["battery_power"]
    per_year_sub = []
    if per_year is not None and power:
        per_year_sub.append(f"{per_year / power / 1000:,.0f} k€/MW·year of battery")
    if days and days < 365:
        per_year_sub.append(f"extrapolated from {days:,.0f} d")
    items = [
        {
            "label": "Total revenue",
            "value": total,
            "unit": "€",
            "decimals": 0,
            "compact": True,
            "primary": True,
        },
        {
            "label": "Revenue per year",
            "title": f"Revenue per year ({DAYS_PER_YEAR} days)",
            "value": per_year,
            "unit": "€",
            "decimals": 0,
            "compact": True,
            "sub": " · ".join(per_year_sub) or None,
        },
    ]
    if od.has_battery(run.inputs):
        cycles = kpis.get("equivalent_cycles")
        items.append(
            {
                "label": "Equivalent cycles",
                "value": cycles,
                "unit": "",
                "decimals": 0 if cycles is not None and cycles >= 100 else 1,
                "sub": f"{cycles / days:.2f} per day" if cycles is not None and days else None,
            }
        )
    return items


MARKET_COLUMNS = ["Market", "Revenue", "Share", "Volume", "Captured price"]
VOLUME_TITLE = (
    "Energy markets: energy sold / bought (MWh). Reserves: average band (aFRR) or offer "
    "(mFRR) per direction (MW) and activated energy (MWh)."
)
PRICE_TITLE = (
    "Energy markets: captured price = revenue / energy (€/MWh); the note is the difference "
    "with the market average price over the periods the market cleared, and that average "
    "(green when favourable). "
    "Reserves: band price = band revenue / band MW·h; activation = energy-weighted activation "
    "price, as the market publishes it (revenue / energy, with the energy up + and down −: a "
    "negative down price means the plant is paid to reduce its output or consume)."
)


def market_columns(data: pd.DataFrame | None = None) -> list[str]:
    """Headers of the markets table (user, 2026-12-02): market, revenue, share, volume (how
    much and in which direction the plant trades there) and captured price (at what price)."""
    return list(MARKET_COLUMNS)


def market_rows(
    kpis: dict, data: pd.DataFrame, market_data: pd.DataFrame | None = None
) -> list[dict]:
    """One row per market: revenue, share of the total, volume and captured price as
    multi-line cells (``od.market_activity``). Energy markets: sold / bought / net and sell /
    buy price vs the market average over cleared periods (``market_data``; green when
    favourable, amber otherwise). Reserves: average band or offer and activated energy, band
    and activation prices."""
    total = kpis.get("revenue_total")
    revenue = kpis.get("revenue_by_market", {})
    activity = od.market_activity(data, market_data)
    names = list(dict.fromkeys([*revenue, *activity]))
    rows = []
    for market in names:
        value = revenue.get(market)
        item = activity.get(market)
        volume, price = _activity_cells(item) if item else (None, None)
        cells = [
            {
                "value": compact_text(value, "€") if value is not None else None,
                "title": f"{value:,.0f} €" if value is not None else None,
            },
            f"{value / total:.0%}" if value is not None and total else None,
            volume,
            price,
        ]
        rows.append({"label": market, "color": market_color(market), "cells": cells})
    return rows


def _activity_cells(item: dict) -> tuple[dict | None, dict | None]:
    """Volume and captured price cells of one market (``od.market_activity`` item)."""
    if item["kind"] == "energy":
        return _energy_volume(item), _energy_price(item)
    return _reserve_volume(item), _reserve_price(item)


def _energy_volume(item: dict) -> dict | None:
    """Sold and bought, always in MWh (one unit in the whole column; no net, user
    2026-12-03)."""
    lines = [
        table_line(label, f"{item[key]:,.0f} MWh")
        for label, key in (("sold", "sold"), ("bought", "bought"))
        if item[key] > 1e-6
    ]
    return {"lines": lines, "title": VOLUME_TITLE} if lines else None


def _energy_price(item: dict) -> dict | None:
    """Sell / buy captured price, each followed by "+3.1  avg 62.1": the difference with the
    market average (coloured) and that average (faint), on the same line, not a line of its
    own (user 2026-12-03)."""
    average = item["market_avg"]
    lines = []
    for label, key, better in (("sell", "sell_price", 1), ("buy", "buy_price", -1)):
        price = item[key]
        if price is None:
            continue
        note = status = ref = None
        if average is not None:
            delta = price - average
            note = f"{delta:+,.1f}"
            status = "ok" if better * delta >= 0 else "warn"
            ref = f"avg {average:,.1f}"
        lines.append(table_line(label, f"{price:,.1f} €/MWh", note, status, ref=ref))
    return {"lines": lines, "title": PRICE_TITLE} if lines else None


def _up_down(values: dict, unit: str, decimals: int = 1) -> str | None:
    """ "↑ 2.1 / ↓ 1.8 MW" from {"up": .., "down": ..}; None when both are missing."""
    if all(values.get(d) is None for d in ("up", "down")):
        return None
    parts = [
        f"{arrow} {values[d]:,.{decimals}f}" if values.get(d) is not None else f"{arrow} –"
        for arrow, d in (("↑", "up"), ("↓", "down"))
    ]
    return f"{' / '.join(parts)} {unit}"


def _reserve_volume(item: dict) -> dict | None:
    lines = []
    for key, label in (("band", "avg band"), ("offer", "avg offer")):
        text = _up_down({d: item[d][key] for d in ("up", "down")}, "MW")
        if text:
            lines.append(table_line(label, text))
    activated = {d: item[d]["activated"] for d in ("up", "down")}
    if any(v > 1e-6 for v in activated.values()):
        lines.append(table_line("activated", _up_down(activated, "MWh", 0)))
    return {"lines": lines, "title": VOLUME_TITLE} if lines else None


def _reserve_price(item: dict) -> dict | None:
    lines = []
    band = _up_down({d: item[d]["band_price"] for d in ("up", "down")}, "€/MW·h")
    if band:
        lines.append(table_line("band", band))
    activation = _up_down({d: item[d]["activation_price"] for d in ("up", "down")}, "€/MWh")
    if activation:
        lines.append(table_line("activation", activation))
    return {"lines": lines, "title": PRICE_TITLE} if lines else None


def energy_rows(run, data: pd.DataFrame) -> list[dict]:
    """Energy totals (MWh). First what is produced and moved (PV after the inverter, export,
    import, battery charge and discharge), then, under "Not delivered to the grid", every
    energy that never reaches the meter: battery losses, system losses (transformer and cables,
    ``System.efficiency``), unused PV split into grid limit / economic (one row for runs
    without the split) and the inverter clipping. PV and battery rows only when the run has
    them; loss rows only when not zero.

    Battery losses = charged − discharged − energy left in the batteries at the end (or + the
    energy they had at the start), so they are not mistaken for stored energy."""
    kpis = run.kpis
    has_pv = od.has_pv(run.inputs, data)
    pv = od.energy(data, "P_generation") if has_pv else None
    clipping = od.energy(data, "P_clipping") if has_pv else 0.0
    charged = kpis.get("energy_charged_MWh")
    discharged = kpis.get("energy_discharged_MWh")
    stored = od.battery_stored_change(data, run.inputs)
    losses = (
        charged - discharged - stored if charged is not None and discharged is not None else None
    )
    links, _ = od.sankey_links(data, run.inputs)
    system_losses = sum(value for _, target, value in links if target == "System losses")

    def mwh(label, value, sub=None, title=None):
        # Not compact: every row in MWh, so the values compare at a glance.
        return stat_row(label, value, "MWh", 0, sub=sub, title=title)

    def share_of_pv(value):
        return f"{value / pv:.1%} of PV generation" if value is not None and pv else None

    rows = []
    if pv is not None:
        rows.append(mwh("PV generation", pv, sub="after the inverter" if clipping else None))
    rows += [
        mwh("Exported", kpis.get("energy_exported_MWh")),
        mwh("Imported", kpis.get("energy_imported_MWh")),
    ]
    battery = od.has_battery(run.inputs)
    if battery:
        rows += [mwh("Battery charged", charged), mwh("Battery discharged", discharged)]

    lost = []
    if battery:
        notes = [f"{losses / charged:.1%} of charged"] if losses is not None and charged else []
        if stored > 0.5:
            notes.append(f"{stored:,.0f} MWh left stored at the end")
        elif stored < -0.5:
            notes.append(f"{-stored:,.0f} MWh stored at the start")
        lost.append(mwh("Battery losses", losses, sub=" · ".join(notes) or None))
    if system_losses > 0.5:
        lost.append(
            mwh(
                "System losses",
                system_losses,
                sub="transformer and cables",
                title="Between the modules and the meter (system efficiency), including the "
                "energy the model imports and exports in the same period (only the net reaches "
                "the run)",
            )
        )
    if pv is not None:
        unused = []
        if "P_excess_forced" in data:
            for label, column in (
                (od.UNUSED_GRID, "P_excess_forced"),
                (od.UNUSED_ECONOMIC, "P_excess_voluntary"),
            ):
                value = od.energy(data, column)
                if value > 0.5:
                    unused.append(mwh(label, value, sub=share_of_pv(value)))
        if not unused:  # runs without the split, or nothing unused: one row (maybe 0)
            value = kpis.get("excess_energy_MWh")
            unused.append(mwh(od.UNUSED_PV, value, sub=share_of_pv(value)))
        lost += unused
        if clipping > 0.5:
            lost.append(
                mwh(
                    "Inverter clipping",
                    clipping,
                    sub=f"{clipping / (pv + clipping):.1%} of PV before the inverter",
                )
            )
    if lost:
        rows += [stat_heading("Not delivered to the grid"), *lost]
    return rows


def grid_columns(n: int) -> int:
    """Columns for ``n`` tiles without an orphan tile on the last row when possible."""
    for candidate in (4, 3):
        if n % candidate == 0:
            return candidate
    return n if n <= 5 else 4


# ---------- Economics ----------


def period_revenue_figure(data: pd.DataFrame, rule: od.PeriodRule | None = None) -> go.Figure:
    """Revenue per period (month/week/day) and market (sum of B_benefit_*), stacked bars."""
    rule = rule or od.period_rule(data.index)
    revenue = od.aggregate(od.by_market(data, od.REVENUE_PREFIX), rule)
    colors = {market: market_color(market) for market in revenue.columns}
    return stacked_bar_figure(
        revenue,
        colors=colors,
        unit="€",
        x_format=rule.x_format,
        partial=od.partial_periods(data.index, rule),
        height=380,
    )


# ---------- Revenue by market ----------


STREAM_SHORT = {
    "sell": "sell",
    "buy": "buy",
    "band up": "band ↑",
    "band down": "band ↓",
    "act up": "act ↑",
    "act down": "act ↓",
}
NET_COLOR = "#f0efec"
NET_LABEL_MARGIN = 130  # px at the right for the "net" column (value and share)
NET_BARGAP = 0.35
NET_MIN_SLOTS = 3
MARKET_REVENUE_HEIGHT = 380


def _text_on(color: str, solid: bool) -> str:
    """Readable text colour on a bar of ``color`` (hex or CSS name): dark on light solid bars,
    light on dark or translucent ones (relative luminance)."""
    rgb = to_rgb(color) if solid else None
    if rgb is None:
        return NET_COLOR
    red, green, blue = rgb
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return "#1a1a19" if luminance > 0.45 else NET_COLOR


def market_revenue_figure(data: pd.DataFrame) -> go.Figure:
    """One horizontal bar per market: its revenue streams stacked (income to the right,
    costs to the left; market colour, translucent for costs), each segment named inside when
    it fits; a white tick at the net and the net in its own column at the right. Markets
    sorted by net, largest on top. Tried in the Sandbox (user, 2026-12-02), replaced Revenue by
    stream on 2026-12-11."""
    totals, market_of = od.revenue_streams(data)
    if totals.empty:
        return EMPTY_FIGURE
    frame = pd.DataFrame({"value": totals, "market": pd.Series(market_of)})
    frame["stream"] = [label.split(" · ", 1)[1] for label in frame.index]
    net = frame.groupby("market")["value"].sum().sort_values()
    fig = go.Figure()
    for label, row in frame.iterrows():
        income = row["value"] >= 0
        fig.add_trace(
            go.Bar(
                y=[row["market"]],
                x=[row["value"]],
                orientation="h",
                marker={
                    "color": market_color(row["market"]),
                    "opacity": 1.0 if income else 0.45,
                    "line": {"color": "#1f1f1e", "width": 1},
                },
                text=[
                    f"{STREAM_SHORT.get(row['stream'], row['stream'])} "
                    f"{compact_text(abs(row['value']), '€')}"
                ],
                textposition="inside",
                insidetextanchor="middle",
                textangle=0,  # hidden (uniformtext) when it does not fit, never rotated
                textfont={"color": _text_on(market_color(row["market"]), income), "size": 11},
                showlegend=False,
                hovertemplate=f"{label}: {compact_text(row['value'], '€')}<extra></extra>",
            )
        )
    # Net tick: a line as tall as the bar (shape in category units, so it follows the bar
    # thickness whatever the number of markets; user 2026-12-03: a fixed-size marker was
    # short with one market) and an invisible marker for its hover.
    half = (1 - NET_BARGAP) / 2
    for position, value in enumerate(net.values):
        fig.add_shape(
            type="line",
            xref="x",
            yref="y",
            x0=value,
            x1=value,
            y0=position - half,
            y1=position + half,
            line={"color": NET_COLOR, "width": 3},
        )
    fig.add_trace(
        go.Scatter(
            y=list(net.index),
            x=list(net.values),
            mode="markers",
            marker={"size": 14, "color": NET_COLOR, "opacity": 0},
            showlegend=False,
            hovertemplate="%{y} net: %{x:,.0f} €<extra></extra>",
            hoverlabel=HOVER_LABEL,
        )
    )
    fig.update_layout(
        barmode="relative", bargap=NET_BARGAP, uniformtext={"minsize": 9, "mode": "hide"}
    )
    # At least NET_MIN_SLOTS bar slots, so one or two markets do not fill the whole height.
    pad = max(NET_MIN_SLOTS - len(net), 0) / 2
    fig.update_yaxes(
        categoryorder="array",
        categoryarray=list(net.index),
        range=[-0.5 - pad, len(net) - 0.5 + pad],
    )
    fig.update_xaxes(title_text="€", zeroline=True)
    fig = apply_theme(fig, MARKET_REVENUE_HEIGHT)
    fig.update_layout(
        hovermode="closest", margin={**fig.layout.margin.to_plotly_json(), "r": NET_LABEL_MARGIN}
    )
    total = float(net.sum())
    for market, value in net.items():
        share = f" <span style='color:#a3a29a;font-size:11px'>{value / total:.0%}</span>"
        fig.add_annotation(
            x=1.0,
            xref="paper",
            xanchor="left",
            xshift=12,
            y=market,
            text=f"<b>{compact_text(value, '€')}</b>{share if total else ''}",
            showarrow=False,
            font={"color": NET_COLOR, "size": 13},
        )
    fig.add_annotation(
        x=1.0,
        xref="paper",
        xanchor="left",
        xshift=12,
        y=1.0,
        yref="paper",
        yanchor="bottom",
        text="NET",
        showarrow=False,
        font={"color": "#a3a29a", "size": 11},
    )
    return fig


# ---------- Plant sizing ----------


# ---------- Plant ratios ----------


def power_ratios(inputs: dict, data: pd.DataFrame | None = None) -> list[dict]:
    """Rows of the plant ratios table: every rated power over the export capacity (the
    reference, user 2026-12-11) and the battery capacity over the mean daily PV production
    (``P_generation`` of ``data`` per simulated day). Each row: ``label``, ``value`` (text),
    ``ratio``, ``of`` (what the ratio is relative to), ``reference`` and ``color``. Ratings
    missing from the inputs, and ratios without their reference, are skipped."""
    system = inputs.get("system", {})
    export = system.get("capacity_sell") or None
    powers = [
        ("Export capacity", export, NODE_COLORS["grid"]),
        ("Import capacity", system.get("capacity_buy"), NODE_COLORS["grid"]),
    ]
    generators = inputs.get("generators", [])
    for generator in generators:
        name = f" · {generator.get('name')}" if len(generators) > 1 else ""
        powers.append((f"PV peak (DC){name}", generator.get("peak_power"), NODE_COLORS["pv"]))
        powers.append(
            (f"PV inverter (AC){name}", generator.get("nominal_power"), NODE_COLORS["pv"])
        )
    batteries = inputs.get("batteries", [])
    for battery in batteries:
        powers.append(("Battery power", battery_power(battery), NODE_COLORS["battery"]))
    rows = [
        {
            "label": label,
            "value": f"{power:,.4g} MW",
            "ratio": power / export if export else None,
            "of": "export",
            "reference": label == "Export capacity",
            "color": color,
        }
        for label, power, color in powers
        if power is not None
    ]
    capacity = sum(b.get("capacity") or 0 for b in batteries)
    if capacity and data is not None and len(data) and "P_generation" in data:
        days = float(od.period_hours(data.index).sum()) / 24
        daily_pv = od.energy(data, "P_generation") / days if days else 0.0
        if daily_pv > 0:
            rows.append(
                {
                    "label": "Battery capacity",
                    "value": f"{capacity:,.4g} MWh",
                    "ratio": capacity / daily_pv,
                    "of": f"daily PV ({daily_pv:,.1f} MWh)",
                    "reference": False,
                    "color": NODE_COLORS["battery"],
                }
            )
    return rows


def power_ratios_table(inputs: dict, data: pd.DataFrame | None = None):
    """Table of ``power_ratios`` (half width): element, rating and its ratio, which says what
    it is relative to; the reference is marked in its label. Tried in the Sandbox, moved to
    Plant sizing on 2026-12-11 (user)."""
    table = data_table(
        ["Element", "Rating", "Ratio"],
        [
            {
                "label": f"{row['label']} (reference)" if row["reference"] else row["label"],
                "color": row["color"],
                "cells": [
                    row["value"],
                    f"{row['ratio']:.2f}× {row['of']}" if row["ratio"] is not None else None,
                ],
            }
            for row in power_ratios(inputs, data)
        ],
        title="Plant ratios",
    )
    return columns([table, html.Div()])


def plant_sizing(results: dict[str, Indicator], battery_curve: pd.DataFrame | None = None) -> list:
    """Which component limits the plant: a row with the net POI (left) and battery (right)
    duration curves. The battery curve (``od.battery_duration``) is left out when it does not
    differ from the POI curve (``od.curves_differ``), e.g. battery-only runs; the POI curve
    then takes the full width. Empty list when there is nothing to show. The grid connection and
    battery lists that were above them were removed (user, 2026-12-11)."""
    grid = _kpis(results["grid"])
    body = []
    charts = []
    grid_curve = results["grid"].tables["duration"] if grid is not None else None
    if grid is not None:
        charts.append(
            chart_card(
                "visualization-grid-duration",
                "Net POI power duration curve",
                "% of export / import limit, sorted from highest · dotted: ±100 %",
                INDICATOR_CHART_HEIGHT,
                figure=duration_figure(grid_curve, "Net POI power", NODE_COLORS["grid"]),
            )
        )
    if (
        battery_curve is not None
        and len(battery_curve)
        and (grid_curve is None or od.curves_differ(battery_curve, grid_curve))
    ):
        charts.append(
            chart_card(
                "visualization-battery-duration",
                "Battery power duration curve",
                "% of battery power, sorted from highest · + discharge, − charge · dotted: ±100 %",
                INDICATOR_CHART_HEIGHT,
                figure=duration_figure(battery_curve, "Battery net power", NODE_COLORS["battery"]),
            )
        )
    if charts:
        body.append(columns(charts))
    return body


def duration_figure(duration: pd.DataFrame, label: str, color: str) -> go.Figure:
    """Duration curve (``net_percent``, % of a limit, sorted from highest over the share of
    time) with dotted lines at the ±100 % limits."""
    frame = (duration[["net_percent"]] / 100).rename(columns={"net_percent": label})
    return line_figure(
        frame,
        colors={label: color},
        unit="%",
        x_title="Share of time (%)",
        reference_lines=(1.0, -1.0),
        height=INDICATOR_CHART_HEIGHT,
    )


# ---------- Energy flows ----------


def energy_sankey_figure(data: pd.DataFrame, inputs: dict | None = None) -> go.Figure:
    """Total energy (MWh) between PV, grid and battery, balanced at every node (``inputs``
    adds the energy stored in the batteries at the start / left at the end)."""
    links, _ = od.sankey_links(data, inputs)
    if not any(value > 1e-9 for _, _, value in links):  # e.g. a run without assets
        return message_figure(NO_FLOWS, SANKEY_HEIGHT)
    node_colors = {label: NODE_COLORS[key] for label, (key, _) in NODES.items()}
    # Links take their source color, except those into loss/unused-PV nodes (target color).
    link_colors = [node_colors[t] if t in SINKS else node_colors[s] for s, t, _ in links]
    return sankey_figure(
        list(NODES),
        links,
        node_colors=node_colors,
        link_colors=link_colors,
        unit="MWh",
        show_totals=True,
        columns={label: x for label, (_, x) in NODES.items()},
        height=SANKEY_HEIGHT,
    )


def energy_by_market_view(data: pd.DataFrame) -> tuple[go.Figure, str]:
    """Total energy per market and direction, signed; entries below 0.5% of the largest one
    are hidden and listed in the returned footnote."""
    totals, market_of = od.market_energy(data)
    largest = float(totals.abs().max()) if len(totals) else 0.0
    shown, footnote = od.hide_small(totals, largest, "of the largest")
    colors = {label: market_color(market) for label, market in market_of.items()}
    figure = hbar_figure(shown, colors=colors, unit="MWh", value_labels=True, height=SANKEY_HEIGHT)
    return figure, footnote


def period_flows_figure(data: pd.DataFrame, rule: od.PeriodRule | None = None) -> go.Figure:
    """Energy per period at the plant's internal node: sent to the grid by source (up), charged
    into the battery by source (down)."""
    rule = rule or od.period_rule(data.index)
    flows = od.aggregate(od.flows_frame(data), rule)
    flows = flows.loc[:, (flows.abs() > 1e-9).any()]  # e.g. no PV flows without PV
    if flows.empty:
        return message_figure(NO_FLOWS, 340)
    colors = {label: FLOW_COLORS[key] for label, _, key, _ in od.FLOWS}
    return stacked_bar_figure(
        flows,
        colors=colors,
        unit="MWh",
        x_format=rule.x_format,
        partial=od.partial_periods(data.index, rule),
        height=340,
    )


# ---------- Battery ----------


def soc_heatmap_figure(data: pd.DataFrame, bins: od.TimeBins | None = None) -> go.Figure:
    """Mean SOC of all batteries (0-1) as a heatmap: time bins on x (``od.soc_bins``:
    half-months for runs over 90 days, coarser when there would be more than 48 columns, days
    or weeks for short runs; user 2026-12-03), hour of day on y. Each column spans its bin;
    labels stay one per month with half-months."""
    bins = bins or od.soc_bins(data.index)
    return heatmap_figure(
        od.soc_grid(data, bins),
        zmin=0,
        zmax=1,
        colorbar_title="SOC",
        colorbar_format=".0%",
        hovertemplate="%{customdata} · %{y}:00<br>SOC %{z:.0%}<extra></extra>",
        y_title="Hour of day",
        y_dtick=3,
        x_edges=bins.edges,
        column_labels=bins.labels(),
        x_ticks=bins.ticks(),
        height=340,
    )


def daily_cycles_view(data: pd.DataFrame, inputs: dict) -> tuple[go.Figure, str]:
    """Histogram of equivalent cycles per day, and a footnote with the days above the limit.

    The battery ``max_cycles_day`` limit, when set, is drawn as a vertical marker and the days
    above it in the warning color. Bins are (a, b] so the days that use exactly the limit sit
    left of the marker (user, 2026-12-02: they looked above it with [a, b) bins).
    """
    cycles = od.daily_cycles(data, inputs)
    limit = od.cycle_limit(inputs)
    figure = histogram_figure(
        cycles,
        bin_size=0.1,
        x_title="Equivalent cycles per day",
        y_title="Days",
        color=NODE_COLORS["battery"],
        marker=limit,
        marker_label=f"max {limit:g}/day" if limit else None,
        highlight_above=limit,
        highlight_color=STATUS_COLORS["warn"],
        height=340,
        right_closed=True,
    )
    footnote = ""
    if limit is not None and len(cycles):
        footnote = f"{int((cycles > limit + 1e-9).sum())} days above the limit"
    return figure, footnote


# ---------- Operation detail ----------


def assets_figure_from(
    data: pd.DataFrame,
    labels: dict[str, str] | None = None,
    step: bool = False,
) -> go.Figure:
    """Generation, storage and point-of-interconnection power (rows sharing the x axis).
    ``step=True`` draws every value constant over its period (no slopes between periods).

    The generation row stacks the PV used, the PV curtailed (forced and voluntary) and the
    inverter clipping (see ``generation_split``), so its top is the production before the
    inverter limit. Storage and POI rows share
    their y range; generation (≥ 0) keeps its own. Rows without data (e.g. no PV) are left out.
    ``labels`` renames the series in legends.
    """
    rows = [
        ("Generation modules power production", generation_split(data), False, True),
        (
            "Storage modules power",
            _present(data, ["P_storage_charge", "P_storage_discharge"]),
            True,
            False,
        ),
        (
            "Power output at POI",
            _present(data, ["P_system_export", "P_system_import"]),
            True,
            False,
        ),
    ]
    kept = [row for row in rows if not row[1].empty and (row[1].abs() > 1e-9).any().any()]
    shared_rows = [i for i, (_, _, shared, _) in enumerate(kept, start=1) if shared]
    fig = rows_figure(
        [
            area_figure(
                frame,
                stacked=stacked,
                y_title="MW",
                colors=GENERATION_COLORS,
                labels=labels,
                unit="MW",
                step=step,
            )
            for _, frame, _, stacked in kept
        ],
        subplot_titles=[title for title, *_ in kept],
        shared_y=shared_rows if len(shared_rows) > 1 else False,
        height=720,
    )
    storage_row = next(
        (i for i, (title, *_) in enumerate(kept, start=1) if title == "Storage modules power"),
        None,
    )
    soc = soc_trajectory(data)
    if storage_row and not soc.empty:
        # SOC on the right of the storage row (user, 2026-11-30): 50 % at 0 MW, 0 % / 100 % at
        # the lowest / highest power tick (the power axis is made symmetric around 0).
        power = pd.concat([frame for _, frame, shared, _ in kept if shared], axis=1)
        bound = nice_bound(float(power.abs().max().max()))
        fig = add_right_axis(
            fig,
            storage_row,
            soc,
            left_ticks=[-bound, -bound / 2, 0.0, bound / 2, bound],
            right_ticks=[0.0, 0.25, 0.5, 0.75, 1.0],
            title="SOC",
            colors={column: SOC_COLOR for column in soc.columns} if soc.shape[1] == 1 else None,
            labels=labels,
            unit="%",
        )
    return fig


def soc_trajectory(data: pd.DataFrame) -> pd.DataFrame:
    """State of charge of every battery (``SOC_<name>``, fraction 0-1) at the end of each
    period: the run stores the SOC reached at the end of period ``t``, so it is placed at
    ``t + period``; lines between those points are the real trajectory (constant power within
    a period)."""
    columns = [c for c in data.columns if c.startswith(od.SOC_PREFIX)]
    if not columns or len(data) < 2:
        return pd.DataFrame()
    period = pd.Series(data.index[1:] - data.index[:-1]).mode().iloc[0]
    soc = data[columns]
    return soc.set_axis(soc.index + period)


def generation_split(data: pd.DataFrame) -> pd.DataFrame:
    """PV production split into what is used (``P_generation_used`` = ``P_generation``, the
    production available, minus ``P_excess``) and what is curtailed: ``P_excess_voluntary``
    then ``P_excess_forced`` when the run stores the split, ``P_excess`` otherwise (MW, ≥ 0).
    Above them ``P_clipping``: production lost at the inverter limit, before ``P_generation``
    (runs since schema 6). The column order is the stacking order, bottom to top (user,
    2026-11-25 / 2026-11-30: PV used, voluntary, forced, clipping on top). Loss series that are
    0 in the whole window are left out."""
    if "P_generation" not in data:
        return pd.DataFrame(index=data.index)
    curtailed = data["P_excess"].abs() if "P_excess" in data else 0.0
    split = pd.DataFrame(
        {"P_generation_used": (data["P_generation"].abs() - curtailed).clip(lower=0)},
        index=data.index,
    )
    parts = ["P_excess_voluntary", "P_excess_forced"] if "P_excess_forced" in data else ["P_excess"]
    for part in [*parts, "P_clipping"]:
        if part in data and (data[part].abs() > 1e-9).any():
            split[part] = data[part].abs()
    return split


def markets_figure_from(
    data: pd.DataFrame,
    bands_as_lines: bool = False,
    labels: dict[str, str] | None = None,
    step: bool = False,
) -> go.Figure:
    """Market prices and stacked market operation (2 rows, shared x axis).

    ``bands_as_lines=True`` draws the offered bands (``Band_*``) as dashed lines instead of
    stacked areas, so they do not hide the energy traded in the markets. ``labels`` renames the
    series in legends. ``step=True`` draws every value constant over its period.
    """
    prices = line_figure(
        _with_prefix(data, (od.PRICE_PREFIX,)),
        y_title="€/MWh",
        labels=labels,
        unit="€/MWh",
        step=step,
    )
    operation_data = _with_prefix(data, MARKET_OPERATION_PREFIXES)
    bands = (
        [c for c in operation_data.columns if c.startswith(BAND_PREFIX)] if bands_as_lines else []
    )
    operation = area_figure(
        operation_data,
        stacked=True,
        y_title="MW",
        line_columns=bands,
        labels=labels,
        unit="MW",
        step=step,
    )
    return rows_figure(
        [prices, operation],
        subplot_titles=["Market prices", "Market operation"],
        vertical_spacing=0.1,
        height=620,
    )


# ---------- Helpers ----------


def _rated_or_observed(label, rated, data, variable, observed_label):
    """Row with a rating (MW); without one, the observed maximum of ``variable`` in ``data``
    labelled "<observed_label> (observed)"."""
    if rated is not None or data is None or variable not in data:
        return stat_row(label, _fmt(rated, "MW"))
    observed = float(data[variable].abs().max())
    return stat_row(
        f"{observed_label} (observed)",
        _fmt(round(observed, 1), "MW"),
        title=f"no {label.lower()} rating: maximum observed in the run",
    )


def _present(data: pd.DataFrame, variables: list[str]) -> pd.DataFrame:
    return data[[variable for variable in variables if variable in data]]


def _with_prefix(data: pd.DataFrame, prefixes: tuple[str, ...]) -> pd.DataFrame:
    return data[[column for column in data.columns if column.startswith(prefixes)]]


def _kpis(indicator: Indicator) -> dict | None:
    """KPIs of an available indicator, ``None`` otherwise."""
    return indicator.kpis if indicator.available else None


def _fmt(value, unit: str) -> str | None:
    return None if value is None else f"{value:,.4g} {unit}"


TAB = Tab(
    id="visualization",
    label="Visualization",
    description="Overview of a run",
    layout=layout,
    register=register,
)
