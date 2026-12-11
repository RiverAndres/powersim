"""Dashboard figures and app construction (no server is started)."""

from dataclasses import replace

import pytest
from test_runs import solve_known_case

import powersim

pytest.importorskip("dash")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from powersim.dashboard.app import _run_option_label, create_app, status_row  # noqa: E402
from powersim.dashboard.components import (  # noqa: E402
    EMPTY_FIGURE,
    badge,
    card,
    chart_card,
    check_list,
    check_tile,
    columns,
    data_table,
    field,
    format_compact,
    format_dt,
    hero_strip,
    kpi_grid,
    kpi_group,
    kpi_tile,
    load_timeseries,
    note,
    option_card,
    section,
    side_panel,
    spec_card,
    stack,
    stat_list,
    stat_row,
    status_summary,
)
from powersim.dashboard.figures import (  # noqa: E402
    area_figure,
    binned_histogram_figure,
    hbar_figure,
    heatmap_figure,
    histogram_figure,
    line_figure,
    nice_bound,
    rows_figure,
    sankey_figure,
    scatter_figure,
    series_color,
    stacked_bar_figure,
    stacked_node_positions,
    step_frame,
)
from powersim.dashboard.formatting import axis_scale  # noqa: E402
from powersim.dashboard.tabs import TABS, sandbox  # noqa: E402
from powersim.dashboard.tabs import overview_data as od  # noqa: E402
from powersim.dashboard.tabs import visualization as viz  # noqa: E402
from powersim.dashboard.tabs.base import computation_key, should_compute  # noqa: E402
from powersim.runs import list_runs  # noqa: E402
from powersim.runs.indicators import all_indicators  # noqa: E402
from powersim.visualization.styles import color_for, market_color  # noqa: E402


@pytest.fixture(scope="module")
def afrr_run():
    """Battery only (no PV), 8 hourly periods, DayAhead + aFRR."""
    return solve_known_case(with_afrr=True).results.to_run(label="With aFRR")


@pytest.fixture(scope="module")
def pv_run(afrr_run):
    """``afrr_run`` with synthetic PV generation."""
    data = afrr_run.timeseries.copy()
    times = data["time"].unique()
    pv = pd.DataFrame({"time": times, "variable": "P_generation", "value": 5.0})
    data = data[data["variable"] != "P_generation"]
    inputs = {**afrr_run.inputs, "generators": [{"peak_power": None, "name": "pv"}]}
    return replace(afrr_run, timeseries=pd.concat([data, pv]), inputs=inputs)


@pytest.fixture(scope="module")
def pv_only_run(pv_run):
    """``pv_run`` without battery nor aFRR bands (PV plant selling to the grid)."""
    data = pv_run.timeseries
    data = data[~data["variable"].str.startswith(("Band_", "SOC_", "P_storage_"))]
    return replace(pv_run, timeseries=data, inputs={**pv_run.inputs, "batteries": []})


def indicators_of(run) -> dict:
    return all_indicators(run.inputs, run.kpis, run.timeseries_wide(), run.market_data)


def graph_ids(components) -> set[str]:
    return {c.id for c in _walk(components) if type(c).__name__ == "Graph"}


def trace_names(fig) -> set[str]:
    return {trace.name for trace in fig.data}


def _largest_imbalance(links: list[tuple[str, str, float]], pv: float) -> float:
    """Largest gap (MWh) between inflows and outflows of a Sankey node (PV against its
    generation), to check that the flows close."""
    inflow, outflow = {}, {}
    for source, target, value in links:
        outflow[source] = outflow.get(source, 0.0) + value
        inflow[target] = inflow.get(target, 0.0) + value
    inflow["PV"] = inflow.get("PV", 0.0) + pv
    return max((abs(inflow[n] - outflow[n]) for n in inflow if n in outflow), default=0.0)


# ---------- App and tabs ----------


def test_app_builds_with_runs(afrr_run, tmp_path):
    afrr_run.save(tmp_path)
    app = create_app(tmp_path)

    layout = str(app.layout)
    for component_id in (
        "header-info",
        "tab-selector",
        "run-selector",
        "run-status",
        "tab-visualization",
        "tab-sandbox",
        "visualization-plant",
        "visualization-kpis",
        *viz.OVERVIEW_GRAPHS,
        *viz.FOOTNOTES,
        *[f"{card_id}-title" for card_id in viz.DYNAMIC_HEADS],
        "visualization-battery-charts",
        "visualization-battery-empty",
        "visualization-week",
        "visualization-assets",
        "visualization-markets",
    ):
        assert component_id in layout

    row = list_runs(tmp_path).iloc[0]
    assert "With aFRR" in str(_run_option_label(row))


def test_header_info_text(tmp_path):
    assert "My info" in str(create_app(tmp_path, info="My info").layout)


def test_about_text_at_the_bottom_of_the_left_panel(tmp_path):
    """User, 2026-12-11: a free text (Markdown) below the tools, for the user's own info."""
    layout = create_app(tmp_path, about="**Me** · [web](https://example.com)").layout
    (about,) = [c for c in _walk([layout]) if getattr(c, "id", None) == "sidebar-about"]
    assert about.children == "**Me** · [web](https://example.com)"
    (left,) = [c for c in _walk([layout]) if "sidebar-left" in (getattr(c, "className", "") or "")]
    assert about in left.children and left.children[-1] is about
    no_about = create_app(tmp_path, about="  ").layout
    assert "sidebar-about" not in str(no_about)
    # Default (user, 2026-12-11): author, GitHub account, version and license.
    default = str(create_app(tmp_path).layout)
    assert "Andrés Rivera Fortea" in default and "https://github.com/RiverAndres" in default
    assert f"powersim {powersim.__version__} · MIT License" in default


def test_app_builds_without_runs(tmp_path):
    assert create_app(tmp_path / "missing").layout is not None


def test_callback_ids_exist_in_layout(tmp_path):
    """Every callback Input/Output id must be in the initial layout (Dash fails at runtime)."""
    app = create_app(tmp_path)
    layout_ids = {c.id for c in _walk([app.layout]) if getattr(c, "id", None)}
    for key, callback in app.callback_map.items():
        deps = [*callback["inputs"], *callback.get("state", [])]
        outputs = key.strip(".").split("...")  # "..a.children...b.hidden.." or "a.children"
        ids = {dep["id"] for dep in deps} | {out.rsplit(".", 1)[0] for out in outputs}
        assert ids <= layout_ids, ids - layout_ids


def test_tabs_have_unique_prefixed_ids():
    assert [tab.id for tab in TABS] == ["visualization", "sandbox"]
    for tab in TABS:
        ids = [c.id for c in _walk(tab.layout()) if getattr(c, "id", None)]
        assert all(i.startswith(f"{tab.id}-") for i in ids), ids


def _curtailing_pv_run():
    """PV of 8 MW on a 5 MW connection: 3 MW forced in every period; at -10 EUR/MWh the 5 MW
    that fit are curtailed too (voluntary)."""
    from conftest import make_day_ahead, time_index

    from powersim import PerfectOptimizer, Photovoltaic, System

    system = System(capacity_buy=0, capacity_sell=5, efficiency=1)
    profile = pd.Series([8.0] * 4, index=time_index(4))
    system.add_module(Photovoltaic.from_profile(profile, peak_power=8, name="pv"))
    optimizer = PerfectOptimizer(system, [make_day_ahead([50, -10, 50, 50])])
    return optimizer.solve(tee=False).results.to_run(label="PV curtailment")


def test_energy_flows_split_the_unused_pv(tmp_path):
    """Runs with the split show the unused PV (grid limit / economic) as two Sankey nodes; not
    called "curtailment" (user, 2026-12-02: the grid operator's curtailment is not simulated)."""
    data = load_timeseries(str(_curtailing_pv_run().save(tmp_path)))

    links = {(s, t): v for s, t, v in od.sankey_links(data)[0]}
    assert links[("PV", "Unused PV (grid limit)")] == pytest.approx(12)
    assert links[("PV", "Unused PV (economic)")] == pytest.approx(5)
    assert ("PV", "Unused PV") not in links
    labels = viz.energy_sankey_figure(data).data[0].node.label
    assert any(label.startswith("Unused PV (grid limit)") for label in labels)
    assert not any("urtail" in label for label in labels)


def test_energy_list_splits_what_is_not_delivered(tmp_path):
    """Energy list (user, 2026-12-02): unused PV split into grid limit / economic under "Not
    delivered to the grid", every row in MWh (no GWh mixed in)."""
    run = _curtailing_pv_run()
    data = load_timeseries(str(run.save(tmp_path)))
    rows = {row["label"]: row for row in viz.energy_rows(run, data)}
    assert rows["Unused PV (grid limit)"]["value"] == pytest.approx(12)
    assert rows["Unused PV (economic)"]["value"] == pytest.approx(5)
    assert all(not row.get("compact") for row in rows.values() if not row.get("heading"))


@pytest.mark.parametrize("run_name", ["afrr_run", "curtailing"])
def test_energy_list_and_sankey_close_the_balance(run_name, request, tmp_path):
    """What enters (PV + import) = what leaves (export + every "not delivered" row), and the
    Sankey battery losses are the list's (charged − discharged), user 2026-12-02."""
    run = _curtailing_pv_run() if run_name == "curtailing" else request.getfixturevalue(run_name)
    data = load_timeseries(str(run.save(tmp_path)))
    rows = {r["label"]: r["value"] for r in viz.energy_rows(run, data) if not r.get("heading")}
    moved = {"PV generation", "Exported", "Imported", "Battery charged", "Battery discharged"}
    inflow = rows.get("PV generation", 0.0) + rows["Imported"]
    outflow = rows["Exported"] + sum(v for k, v in rows.items() if k not in moved)
    assert inflow == pytest.approx(outflow, abs=1e-6)
    links, pv = od.sankey_links(data, run.inputs)
    by_pair = {(s, t): v for s, t, v in links}
    if "Battery losses" in rows:
        assert by_pair[("Battery", "Battery losses")] == pytest.approx(rows["Battery losses"])
    assert _largest_imbalance(links, pv) < 1e-6


def test_energy_flows_of_runs_without_the_split(pv_run):
    data = pv_run.timeseries_wide().drop(columns=["P_excess_forced", "P_excess_voluntary"])
    targets = {t for _, t, _ in od.sankey_links(data)[0]}
    assert "Unused PV" in targets and "Unused PV (grid limit)" not in targets


def test_energy_flows_with_energy_stored_at_the_start_or_left_at_the_end(afrr_run):
    """Battery losses exclude the energy left in the battery at the end (its own node) and
    include none of the energy it had at the start ("Initial charge" node); balance holds."""
    data = afrr_run.timeseries_wide()
    (battery,) = afrr_run.inputs["batteries"]
    soc_end = float(data[f"SOC_{battery['name']}"].iloc[-1])
    base = {(s, t): v for s, t, v in od.sankey_links(data, afrr_run.inputs)[0]}

    started_full = {"batteries": [{**battery, "soc_initial": soc_end + 0.5}]}
    links, pv = od.sankey_links(data, started_full)
    by_pair = {(s, t): v for s, t, v in links}
    stored_start = 0.5 * battery["capacity"]
    assert by_pair[("Initial charge", "Battery")] == pytest.approx(stored_start)
    assert by_pair[("Battery", "Battery losses")] == pytest.approx(
        base[("Battery", "Battery losses")] + stored_start
    )
    assert _largest_imbalance(links, pv) < 1e-6

    ended_full = {"batteries": [{**battery, "soc_initial": soc_end - 0.1}]}
    by_pair = {(s, t): v for s, t, v in od.sankey_links(data, ended_full)[0]}
    assert by_pair[("Battery", "Left in battery")] == pytest.approx(0.1 * battery["capacity"])


def test_revenue_by_market(afrr_run):
    """Tried in the Sandbox (2026-12-02), replaced Revenue by stream (2026-12-11): streams
    stacked per market (income right, costs left) and the net of each market in its own
    column."""
    data = afrr_run.timeseries_wide()
    fig = viz.market_revenue_figure(data)
    totals, market_of = od.revenue_streams(data)
    net = (
        pd.Series(totals.values, index=[market_of[k] for k in totals.index]).groupby(level=0).sum()
    )
    bars = [t for t in fig.data if t.type == "bar"]
    assert len(bars) == len(totals) and all(t.orientation == "h" for t in bars)
    (ticks,) = [t for t in fig.data if t.type == "scatter"]
    assert dict(zip(ticks.y, ticks.x, strict=True)) == pytest.approx(net.to_dict())
    labels = [a.text for a in fig.layout.annotations]
    assert "NET" in labels and len(labels) == len(net) + 1
    # User, 2026-12-03: the net tick spans the bar thickness whatever the number of markets.
    order = list(fig.layout.yaxis.categoryarray)
    half = (1 - viz.NET_BARGAP) / 2
    for shape in fig.layout.shapes:
        position = order.index(net[net == shape.x0].index[0])
        assert (shape.y0, shape.y1) == pytest.approx((position - half, position + half))
    assert fig.layout.yaxis.range[1] - fig.layout.yaxis.range[0] >= viz.NET_MIN_SLOTS


def test_power_ratios():
    """Plant sizing table (user, 2026-12-11, tried in the Sandbox): every rated power over the
    export capacity, and the battery capacity over the mean daily PV production."""
    inputs = {
        "system": {"capacity_sell": 5.0, "capacity_buy": 8.0},
        "generators": [{"name": "pv", "peak_power": 6.5, "nominal_power": 5.5}],
        "batteries": [{"capacity": 10.0, "c_rate": 0.5}],
    }
    # Two days, 1 MW of PV in 20 hours a day: 20 MWh a day.
    index = pd.date_range("2025-01-01", periods=48, freq="h", tz="UTC")
    data = pd.DataFrame({"P_generation": ([1.0] * 20 + [0.0] * 4) * 2}, index=index)
    rows = {row["label"]: row for row in viz.power_ratios(inputs, data)}
    ratios = {label: row["ratio"] for label, row in rows.items()}
    assert ratios == pytest.approx(
        {
            "Export capacity": 1.0,
            "Import capacity": 1.6,  # the export capacity is the reference even if smaller
            "PV peak (DC)": 1.3,
            "PV inverter (AC)": 1.1,
            "Battery power": 1.0,
            "Battery capacity": 0.5,  # 10 MWh / 20 MWh a day
        }
    )
    assert [label for label, row in rows.items() if row["reference"]] == ["Export capacity"]
    table = str(viz.power_ratios_table(inputs, data))
    assert "Export capacity (reference)" in table and "0.50× daily PV (20.0 MWh)" in table
    assert "Plant ratios" in table and "larger of export and import" not in table
    # No PV data or no battery: no capacity row; no export capacity: no power ratios.
    assert "Battery capacity" not in {r["label"] for r in viz.power_ratios(inputs)}
    rows = viz.power_ratios({"system": {"capacity_buy": 4.0}})
    assert [(r["label"], r["ratio"]) for r in rows] == [("Import capacity", None)]


def test_sandbox_is_empty_without_experiments(tmp_path):
    """Every experiment was moved or discarded (2026-12-11): only a note, no callbacks."""
    assert "No experiments right now" in str(sandbox.layout())
    app = create_app(tmp_path)
    assert not any("sandbox-" in key for key in app.callback_map if "computed" not in key)


def test_operation_detail_is_drawn_as_steps(tmp_path):
    """Assets and markets charts with every trace drawn as steps ("hv", user 2026-11-30), the
    last period kept at its full width."""
    path = str(_curtailing_pv_run().save(tmp_path))
    data = load_timeseries(path)
    week = od.week_options(data.index)[0]["value"]

    assets, markets = viz.detail_outputs(path, week)

    for fig in (assets, markets):
        assert fig.data and all(trace.line.shape == "hv" for trace in fig.data)
    pv_used = next(t for t in assets.data if t.name == "PV used")
    assert len(pv_used.x) == len(data) + 1
    assert pd.Timestamp(pv_used.x[-1]) == data.index[-1] + pd.Timedelta("15min")
    assert viz.detail_outputs(None, None)[0] is EMPTY_FIGURE


def test_storage_row_has_the_soc_on_a_right_axis(afrr_run, tmp_path):
    """SOC (user, 2026-11-30) on a right axis of the storage row: 0 / 50 / 100 % aligned with
    the lowest power tick / 0 MW / the highest one; the POI row (matched) gets the same ticks;
    each SOC value sits at the end of its period."""
    path = str(afrr_run.save(tmp_path))
    data = load_timeseries(path)
    assets, _ = viz.detail_outputs(path, None)
    window = od.time_window(data, None)

    (soc_column,) = [c for c in window.columns if c.startswith("SOC_")]
    soc = next(t for t in assets.data if t.name == f"{soc_column.removeprefix('SOC_')} SOC")
    right = assets.layout[f"yaxis{soc.yaxis.removeprefix('y')}"]
    storage = assets.layout[right.overlaying.replace("y", "yaxis")]
    assert right.side == "right" and right.tickformat == ".0%"
    assert list(right.tickvals) == [0.0, 0.25, 0.5, 0.75, 1.0]
    bound = storage.tickvals[-1]
    assert list(storage.tickvals) == [-bound, -bound / 2, 0.0, bound / 2, bound]
    power = window[["P_storage_charge", "P_storage_discharge", "P_system_export"]]
    assert bound >= power.abs().max().max()
    # Same relative position of the matching ticks on both axes.
    left_lo, left_hi = storage.range
    right_lo, right_hi = right.range
    for left_tick, right_tick in zip(storage.tickvals, right.tickvals, strict=True):
        assert (left_tick - left_lo) / (left_hi - left_lo) == pytest.approx(
            (right_tick - right_lo) / (right_hi - right_lo)
        )
    assert pd.Timestamp(soc.x[0]) == window.index[0] + pd.Timedelta("15min")
    assert list(soc.y) == pytest.approx(window[soc_column].tolist())
    poi = [a for k, a in assets.layout.to_plotly_json().items() if k.startswith("yaxis")]
    assert any(
        a.get("matches") and list(a.get("tickvals", [])) == list(storage.tickvals) for a in poi
    )


def test_nice_bound():
    assert [nice_bound(v) for v in (5, 5.1, 0.3, 12, 0)] == [5, 10, 0.5, 20, 1]


def test_step_frame_adds_the_end_of_the_last_period():
    index = pd.date_range("2025-01-01", periods=3, freq="1h", tz="UTC")
    frame = pd.DataFrame({"a": [1.0, 2.0, 3.0]}, index=index)

    stepped = step_frame(frame)

    assert stepped["a"].tolist() == [1.0, 2.0, 3.0, 3.0]
    assert stepped.index[-1] == index[-1] + pd.Timedelta("1h")
    assert step_frame(frame.iloc[:1]).equals(frame.iloc[:1])  # nothing to infer the step from
    line = line_figure(frame, step=True).data[0]
    assert line.line.shape == "hv" and len(line.x) == 4
    assert area_figure(frame).data[0].line.shape is None  # default unchanged


def test_generation_row_stacks_pv_used_and_curtailment(tmp_path):
    data = load_timeseries(str(_curtailing_pv_run().save(tmp_path)))

    split = viz.generation_split(data)
    assert list(split.columns) == ["P_generation_used", "P_excess_voluntary", "P_excess_forced"]
    assert split.sum(axis=1).tolist() == pytest.approx([8.0] * len(data))  # production available
    assert split["P_generation_used"].sum() * 0.25 == pytest.approx(15)  # 5 MW x 3 h
    fig = viz.assets_figure_from(
        data, labels=od.series_labels([*data.columns, "P_generation_used"])
    )
    generation = [t for t in fig.data if t.yaxis in (None, "y")]
    assert {t.name for t in generation} == {
        "PV used",
        "Unused PV (grid limit)",
        "Unused PV (economic)",
    }
    assert all(t.stackgroup == "positive" for t in generation)


def test_inverter_clipping_is_stored_and_stacked_on_top(tmp_path):
    """PV of 10 MW before a 7 MW inverter on a 5 MW connection: 3 MW clipped in every period
    (stored in the run as P_clipping) and stacked above the curtailment; P_generation stays
    the production after the inverter."""
    from conftest import make_day_ahead, time_index

    from powersim import PerfectOptimizer, Photovoltaic, System

    system = System(capacity_buy=0, capacity_sell=5, efficiency=1)
    profile = pd.Series([10.0] * 4, index=time_index(4))
    with pytest.warns(UserWarning, match="clipped"):
        system.add_module(Photovoltaic.from_profile(profile, peak_power=10, nominal_power=7))
    optimizer = PerfectOptimizer(system, [make_day_ahead([50, -10, 50, 50])])
    run = optimizer.solve(tee=False).results.to_run(label="clipping")
    data = load_timeseries(str(run.save(tmp_path)))

    assert data["P_generation"].tolist() == pytest.approx([7.0] * len(data))
    assert data["P_clipping"].tolist() == pytest.approx([3.0] * len(data))
    assert run.kpis["clipping_energy_MWh"] == pytest.approx(12)  # 3 MW x 4 h
    split = viz.generation_split(data)
    assert list(split.columns) == [
        "P_generation_used",
        "P_excess_voluntary",
        "P_excess_forced",
        "P_clipping",
    ]
    assert split.sum(axis=1).tolist() == pytest.approx([10.0] * len(data))  # before the inverter
    labels = od.series_labels([*data.columns, "P_generation_used"])
    names = [t.name for t in viz.assets_figure_from(data, labels=labels).data]
    assert "Inverter clipping" in names

    # Sankey: clipping leaves PV, so the PV node is the production before the inverter, and
    # the energy balance still closes.
    links, pv = od.sankey_links(data)
    assert {(s, t): v for s, t, v in links}[("PV", "Inverter clipping")] == pytest.approx(12)
    assert pv == pytest.approx(40)  # 10 MW x 4 h
    assert _largest_imbalance(links, pv) < 1e-6
    labels = viz.energy_sankey_figure(data).data[0].node.label
    assert any(label.startswith("Inverter clipping") for label in labels)
    assert any(label.startswith("PV · 40") for label in labels)


def test_generation_split_of_runs_without_the_split(pv_run):
    data = pv_run.timeseries_wide().drop(columns=["P_excess_forced", "P_excess_voluntary"])
    data["P_excess"] = 1.0
    split = viz.generation_split(data)
    assert list(split.columns) == ["P_generation_used", "P_excess"]
    assert split["P_generation_used"].tolist() == pytest.approx([4.0] * len(data))


def test_flow_charts_without_flows(frame):
    """A run without assets (limit case) has no flows: a message instead of empty axes."""
    zero = frame.assign(**{c: 0.0 for c in frame.columns if c.startswith(("P_", "E_"))})
    for fig in (viz.energy_sankey_figure(zero), viz.period_flows_figure(zero)):
        assert not fig.data and fig.layout.annotations[0].text == viz.NO_FLOWS


def test_status_summary_names():
    text = str(status_summary(["warn", "ok", "ok"], {"warn": ("limiting", "limiting")}))
    assert "1 limiting" in text and "2 ok" in text


def _graph_heights(components) -> dict:
    """Container height (px) of every dcc.Graph in a layout, by id."""
    return {
        c.id: int(c.style["height"].removesuffix("px"))
        for c in _walk(components)
        if type(c).__name__ == "Graph"
    }


def test_figure_heights_match_their_cards(afrr_run, pv_run, tmp_path):
    """The svg must be as tall as its container, or legends and axis titles leak out."""
    # Visualization: static cards, figures from the callbacks.
    heights = _graph_heights(viz.layout())
    path = str(afrr_run.save(tmp_path / "c"))
    overview = viz.overview_outputs(path)
    figures = dict(
        zip(viz.OVERVIEW_GRAPHS, overview[2 : 2 + len(viz.OVERVIEW_GRAPHS)], strict=True)
    )
    figures |= dict(
        zip(
            ["visualization-assets", "visualization-markets"],
            viz.detail_outputs(path, None),
            strict=True,
        )
    )
    assert set(figures) == set(heights)
    for graph_id, figure in figures.items():
        assert figure.layout.height == heights[graph_id], graph_id
    # Cards built in the overview callback (revenue quality, plant sizing) carry their figure.
    built = [
        c
        for c in _walk([*overview[2], *overview[-4], *overview[-2]])
        if type(c).__name__ == "Graph"
    ]
    assert built
    for graph in built:
        assert graph.figure.layout.height == int(graph.style["height"][:-2]), graph.id


def test_new_generic_builders():
    counts = pd.DataFrame({"up": [1.0, 2.0], "down": [0.0, 3.0]}, index=[0.0, 100.0])
    fig = binned_histogram_figure(
        counts, bin_size=10, regions=[(100, 120)], x_suffix="%", x_range=(0, 120), marker=100
    )
    # Two series side by side within each 10 % bin.
    assert [trace.width for trace in fig.data] == [4.5, 4.5]
    assert list(fig.data[0].x) == [2.5, 102.5] and list(fig.data[1].x) == [7.5, 107.5]
    # Series keep their colors; the region beyond the limit is shaded behind the bars.
    assert fig.data[0].marker.color != "#ffa94d" and list(fig.layout.xaxis.range) == [0, 120]
    region, line = fig.layout.shapes
    assert (region.x0, region.x1, region.layer) == (100, 120, "below") and line.x0 == 100
    # Legend (2 series) and x title fit inside the figure: bottom margin reserves their space.
    titled = binned_histogram_figure(counts, bin_size=10, x_title="Band", height=340)
    assert titled.layout.margin.b >= 45 + 20 + 25 and titled.layout.legend.y < 0

    revenue = pd.Series(np.random.default_rng(0).normal(5000, 1000, 300))
    hist = histogram_figure(revenue, y_title="Days")
    assert hist.data[0].xbins.size == 250 and hist.layout.yaxis.dtick >= 1  # nice bins, int ticks
    assert "kpi-unit" not in str(kpi_tile("Missing", None, "%"))

    index = pd.date_range("2025-01-01", periods=3, freq="D")
    scatter = scatter_figure(
        pd.Series([1.0, 2.0, 3.0], index), pd.Series([1.0, 1.5, 4.0], index), diagonal=True
    )
    assert len(scatter.data) == 2 and scatter.data[0].customdata[0] == "01 Jan 2025"

    grouped = stacked_bar_figure(pd.DataFrame({"a": [1.0], "b": [2.0]}, index[:1]), grouped=True)
    assert grouped.layout.barmode == "group"
    card = chart_card("x-graph", "T", figure=grouped, footnote="note")
    assert "note" in str(card) and card.children[1].figure is grouped


def test_tab_callbacks_only_run_for_the_active_tab(tmp_path):
    app = create_app(tmp_path)
    tab_callbacks = [
        callback
        for callback in app.callback_map.values()
        if any(i["id"] == "run-selector" for i in callback["inputs"])
        and "run-status" not in str(callback["output"])
    ]
    assert tab_callbacks
    for callback in tab_callbacks:
        assert {"id": "tab-selector", "property": "value"} in callback["inputs"]

    key = computation_key(["runs/a"])
    assert should_compute("sandbox", "sandbox", key, None)
    assert not should_compute("sandbox", "visualization", key, None)  # hidden tab
    assert not should_compute("sandbox", "sandbox", key, key)  # already computed
    assert should_compute("sandbox", "sandbox", computation_key(["runs/b"]), key)


def test_status_row(afrr_run):
    row = str(status_row(afrr_run))
    assert "With aFRR" in row
    assert "AFRR" in row and "badge" in row


# ---------- Visualization: callbacks ----------


def test_overview_callback(afrr_run, tmp_path):
    path = str(afrr_run.save(tmp_path))
    outputs = viz.overview_outputs(path)
    plant, kpis, *rest = outputs
    figures = rest[: len(viz.OVERVIEW_GRAPHS)]
    rest = rest[len(viz.OVERVIEW_GRAPHS) :]
    notes, rest = rest[: len(viz.FOOTNOTES)], rest[len(viz.FOOTNOTES) :]
    heads, rest = rest[: 2 * len(viz.DYNAMIC_HEADS)], rest[2 * len(viz.DYNAMIC_HEADS) :]
    charts_hidden, empty_hidden, weeks, week, sizing, sizing_hidden = rest
    assert all(hasattr(f, "data") for f in figures) and len(notes) == len(viz.FOOTNOTES)
    assert heads[0] == "Revenue by day" and "per day" in heads[1]  # 8-hour run
    assert (charts_hidden, empty_hidden) == (False, True)  # it has a battery
    titles = [c.children for c in _walk(plant) if getattr(c, "className", None) == "spec-title"]
    assert titles == ["Grid connection", "Battery", "Markets", "Period"]  # no PV
    assert "Total revenue" in str(kpis) and "PV generation" not in str(kpis)
    assert weeks and week == weeks[0]["value"]
    # Revenue quality and the sizing checks were removed (2026-12-11); the sizing charts are
    # under review in the Sandbox (2026-11-30).
    assert "Revenue quality" not in str(outputs) and "Grid access" not in str(outputs)
    assert "Checks" not in str(viz.layout()) and "limits-monthly" not in str(outputs)
    # Plant sizing: the plant ratios table and the duration curves (lists removed, 2026-12-11).
    assert "Plant ratios" in str(sizing) and "Export capacity (reference)" in str(sizing)
    assert "grid-duration" in str(sizing) and "Grid connection" not in str(sizing)
    assert not sizing_hidden

    empty = viz.overview_outputs(None)
    assert empty[-4:] == ([], None, [], True) and len(empty) == len(outputs)


def labels(rows: list[dict]) -> list[str]:
    return [row["label"] for row in rows]


def stat_labels(components) -> list[str]:
    """Labels of the stat rows of a layout, in order."""
    return [c.children for c in _walk(components) if getattr(c, "className", None) == "stat-label"]


def test_curves_differ():
    index = pd.Index(np.linspace(0, 100, 201), name="time_share")
    curve = pd.DataFrame({"net_percent": np.linspace(100, -100, 201)}, index=index)
    assert not od.curves_differ(curve, curve.copy())
    assert not od.curves_differ(curve, curve + 4.9)
    assert od.curves_differ(curve, curve + 5.0)
    assert od.curves_differ(curve, curve.iloc[:0])  # nothing to compare: keep both


def test_battery_duration():
    index = pd.date_range("2025-01-01", periods=4, freq="h")
    data = pd.DataFrame(
        {"P_storage_discharge": [10.0, 5.0, 0.0, 0.0], "P_storage_charge": [0.0, 0.0, 0.0, -10.0]},
        index=index,
    )
    curve = od.battery_duration(data, 10.0)
    assert len(curve) == 201 and curve.index.name == "time_share"
    assert curve["net_percent"].iloc[0] == 100.0 and curve["net_percent"].iloc[-1] == -100.0
    assert curve["net_percent"].is_monotonic_decreasing
    assert od.battery_duration(data, None).empty
    assert od.battery_duration(data[[]], 10.0).empty


def test_plant_sizing_blocks(afrr_run, pv_run, pv_only_run):
    results = indicators_of(afrr_run)
    data = afrr_run.timeseries_wide()
    curve = od.battery_duration(data, 2.5)  # 2.5 MW battery vs 10 MW grid: curves differ
    # User, 2026-12-11: only the duration curves (the grid / battery lists were removed).
    (charts,) = viz.plant_sizing(results, battery_curve=curve)

    # POI curve on the left, battery curve on the right, with the ±100 % lines.
    assert [c.children[1].id for c in charts.children] == [
        "visualization-grid-duration",
        "visualization-battery-duration",
    ]
    for chart in charts.children:
        figure = chart.children[1].figure
        assert sorted(shape.y0 for shape in figure.layout.shapes) == [-1.0, 1.0]

    # Battery curve identical to the POI curve (battery-only run, battery power = grid
    # limit): left out, the POI curve takes the full width.
    same = viz.plant_sizing(results, battery_curve=results["grid"].tables["duration"].copy())
    assert graph_ids(same) == {"visualization-grid-duration"}
    assert len(same) == 1 and len(same[0].children) == 1
    assert "Grid connection" not in str(same)
    # PV run: the battery curve differs from the POI curve, both shown.
    pv_results = indicators_of(pv_run)
    pv_curve = od.battery_duration(pv_run.timeseries_wide(), 2.5)
    assert od.curves_differ(pv_curve, pv_results["grid"].tables["duration"])
    assert len(graph_ids(viz.plant_sizing(pv_results, battery_curve=pv_curve))) == 2

    # No battery nor aFRR: only the POI curve (full width).
    pv_only_results = indicators_of(pv_only_run)
    pv_only = viz.plant_sizing(
        pv_only_results,
        battery_curve=od.battery_duration(pv_only_run.timeseries_wide(), None),
    )
    assert graph_ids(pv_only) == {"visualization-grid-duration"}
    assert len(pv_only) == 1 and len(pv_only[0].children) == 1

    # Nothing available: empty (the section is hidden).
    unavailable = {name: replace(r, available=False) for name, r in results.items()}
    assert viz.plant_sizing(unavailable) == []


def test_line_figure_reference_lines():
    lines = line_figure(pd.DataFrame({"a": [0.5, -0.5]}), unit="%", reference_lines=(1.0, -1.0))
    assert len(lines.layout.shapes) == 2 and lines.layout.shapes[0].line.dash == "dot"


def test_detail_callback(afrr_run, tmp_path):
    path = str(afrr_run.save(tmp_path))
    assets, markets = viz.detail_outputs(path, None)
    window = od.time_window(afrr_run.timeseries_wide(), None)
    # Steps: one extra point closes the last period.
    assert len(assets.data[0].x) == len(window) + 1 and len(window) <= 7 * 24 * 4
    assert "PV generation" not in trace_names(assets)  # empty generation row left out
    assert "Battery charge" in trace_names(assets)
    power = [trace for trace in assets.data if " SOC" not in trace.name]  # SOC: right axis, %
    assert power and all(
        "<i>P_" in trace.hovertemplate and " MW" in trace.hovertemplate for trace in power
    )
    assert "DayAhead price" in trace_names(markets)
    bands = [t for t in markets.data if " band " in t.name and "price" not in t.name]
    assert bands and all(t.fill is None and t.stackgroup is None for t in bands)


def test_assets_rows_share_y_except_generation(pv_run):
    fig = viz.assets_figure_from(pv_run.timeseries_wide())
    assert "P_generation_used" in trace_names(fig)
    assert fig.layout.yaxis.matches is None  # generation keeps its own range
    assert fig.layout.yaxis3.matches == "y2"  # POI matched to storage


def test_markets_figure_includes_every_market(afrr_run):
    fig = viz.markets_figure_from(afrr_run.timeseries_wide())
    names = trace_names(fig)
    assert {"p_DayAhead", "p_up_AFRR", "p_down_AFRR", "p_act_up_AFRR", "p_act_down_AFRR"} <= names
    assert {"P_sell_DayAhead", "P_buy_DayAhead", "Band_up_AFRR", "Band_down_AFRR"} <= names
    groups = {trace.name: trace.stackgroup for trace in fig.data}
    assert groups["P_buy_DayAhead"] == "negative" and groups["Band_up_AFRR"] == "positive"


# ---------- Visualization: content ----------


def test_overview_figures(afrr_run):
    data = afrr_run.timeseries_wide()
    revenue = viz.period_revenue_figure(data)
    assert trace_names(revenue) == {"DayAhead", "AFRR"}
    assert all("€" in text for text in revenue.data[0].customdata)  # compact hover values

    by_market = viz.market_revenue_figure(data)
    assert {t.y[0] for t in by_market.data if t.type == "bar"} == {"DayAhead", "AFRR"}

    by_market, _ = viz.energy_by_market_view(data)
    assert set(by_market.data[0].y) <= {
        "DayAhead · sell",
        "DayAhead · buy",
        "AFRR · up",
        "AFRR · down",
    }

    flows = viz.period_flows_figure(data)
    sides = {trace.name: trace.y for trace in flows.data}
    assert all((sides[name] <= 0).all() for name in sides if name.endswith("→ battery"))
    assert all((sides[name] >= 0).all() for name in sides if name.endswith("→ grid"))

    heatmap = viz.soc_heatmap_figure(data)
    assert heatmap.data[0].type == "heatmap" and heatmap.data[0].colorbar.tickformat == ".0%"
    days = data.index.strftime("%Y-%m-%d").nunique()  # short run: one column per day
    assert len(heatmap.data[0].x) == days + 1  # cell edges
    assert len(heatmap.data[0].customdata[0]) == days

    cycles, _ = viz.daily_cycles_view(data, afrr_run.inputs)
    assert cycles.data[0].type == "histogram"


@pytest.mark.parametrize(
    ("start", "end", "noun", "bins"),
    [
        ("2025-01-01", "2025-12-31 23:45", "half-month", 24),
        ("2025-05-01", "2025-08-31 23:45", "half-month", 8),
        ("2024-01-01", "2025-12-31 23:45", "half-month", 48),  # two years: still 48
        ("2023-01-01", "2025-12-31 23:45", "month", 36),  # three years: 72 half-months
        ("2015-01-01", "2025-12-31 23:45", "quarter", 44),
        ("2025-01-01", "2025-01-31 23:45", "day", 31),
        ("2025-01-01", "2025-03-15 23:45", "week", 11),
    ],
)
def test_soc_bins_half_months_at_most_48(start, end, noun, bins):
    """User, 2026-12-03: SOC heatmap by half-month, never more than 48 columns; month labels
    only (one tick per month, at its centre)."""
    index = pd.date_range(start, end, freq="15min", tz="UTC")
    result = od.soc_bins(index)
    assert (result.noun, len(result.starts)) == (noun, bins)
    assert result.edges[0] <= index[0] and result.edges[-1] > index[-1]
    if noun == "half-month":
        assert {e.day for e in result.edges} == {1, 16}
        positions, labels = result.ticks()
        assert len(labels) == bins // 2 and labels[0] == index[0].strftime("%b<br>%Y")
        assert all(p.day in (15, 16) for p in positions)  # centre of each month
        assert result.labels()[:2] == [
            f"1–15 {index[0]:%b %Y}",
            f"16–{(index[0] + pd.offsets.MonthEnd(0)).day} {index[0]:%b %Y}",
        ]


def test_soc_grid_by_half_month():
    index = pd.date_range("2025-01-01", "2025-04-30 23:00", freq="h", tz="UTC")  # > 90 days
    soc = pd.Series(0.2, index=index).where(index.day < 16, 0.8)
    grid = od.soc_grid(pd.DataFrame({"SOC_b": soc}))
    assert list(grid.columns.day) == [1, 16] * 4 and grid.shape == (24, 8)
    assert grid.iloc[0].tolist() == pytest.approx([0.2, 0.8] * 4)


def test_sankey_balances_and_hovers(afrr_run):
    sankey = viz.energy_sankey_figure(afrr_run.timeseries_wide()).data[0]
    labels = [label.split(" · ")[0] for label in sankey.node.label]
    assert "Battery" in labels and "PV" not in labels  # no PV node without PV
    assert all(value > 0 for value in sankey.link.value)
    inflow = dict.fromkeys(labels, 0.0)
    outflow = dict.fromkeys(labels, 0.0)
    for source, target, value in zip(
        sankey.link.source, sankey.link.target, sankey.link.value, strict=True
    ):
        outflow[labels[source]] += value
        inflow[labels[target]] += value
    assert inflow["Battery"] == pytest.approx(outflow["Battery"], rel=1e-6)
    assert sankey.hoverlabel.bgcolor == "#232322"
    assert all("→" in text and " of " in text for text in sankey.link.customdata)
    assert all("in " in text or "out " in text for text in sankey.node.customdata)
    assert not any(" 0 " in text or text.endswith(" 0") for text in sankey.node.customdata)
    # Links and nodes need their own hoverlabel (plotly ignores the trace-level one for them).
    assert sankey.link.hoverlabel.bgcolor == sankey.node.hoverlabel.bgcolor == "#232322"
    assert sankey.link.hoverlabel.font.color == "#f0efec"


def test_sankey_nodes_fit_and_do_not_overlap():
    pad = 0.06
    # Standalone battery: one tall Grid import node must stay inside the plot.
    totals = {"Grid import": 100.0, "Battery": 100.0, "Grid export": 90.0, "Losses": 10.0}
    columns = {"Grid import": 0.0, "Battery": 0.5, "Grid export": (1.0, "out")}
    columns["Losses"] = (0.8, "out")
    positions = stacked_node_positions(totals, columns, pad)
    scale = (1 - pad) / 100  # the "out" stack (2 nodes) needs the most room
    for node, (_, y) in positions.items():
        half = totals[node] * scale / 2
        assert y - half >= -1e-9 and y + half <= 1 + 1e-9, node
    assert positions["Grid import"] == (0.0, pytest.approx(0.5))
    # Stacked nodes keep their own x, one below the other with the gap between them.
    export, losses = positions["Grid export"], positions["Losses"]
    assert losses[0] == 0.8 and losses[1] - export[1] == pytest.approx((100 * scale) / 2 + pad)
    assert stacked_node_positions({"A": 1.0}, {}, pad) == {}


def test_energy_sankey_positions_follow_the_flows(afrr_run, pv_run):
    for run in (afrr_run, pv_run):
        sankey = viz.energy_sankey_figure(run.timeseries_wide()).data[0]
        assert all(0 < y < 1 for y in sankey.node.y)
        labels = [label.split(" · ")[0] for label in sankey.node.label]
        ys = dict(zip(labels, sankey.node.y, strict=True))
        losses = sorted(ys[n] for n in viz.SINKS if n in ys)
        assert all(b - a >= 0.06 for a, b in zip(losses, losses[1:], strict=False))


def test_headline_numbers(afrr_run, pv_run):
    data = afrr_run.timeseries_wide()
    (row,) = viz.headline_blocks(afrr_run, data)
    left, energy_card = row.children
    hero, markets_card = left.children
    assert "columns-start" in row.className and row.style["--columns"].endswith("1fr)")
    assert "Energy" in str(energy_card)
    items = viz.hero_items(afrr_run)
    assert [i["label"] for i in items] == ["Total revenue", "Revenue per year", "Equivalent cycles"]
    assert items[0]["primary"] and "extrapolated" in items[1]["sub"]
    assert items[1]["title"] == "Revenue per year (365.25 days)"
    assert "per day" in items[2]["sub"]
    total = format_compact(afrr_run.kpis["revenue_total"], "€", 0)[0]  # 3 digits, as the rest
    assert f"children=['{total}'" in str(hero)

    # Markets table (user, 2026-12-02): volume and captured price as multi-line cells.
    assert viz.market_columns(data) == ["Market", "Revenue", "Share", "Volume", "Captured price"]
    rows = {r["label"]: r for r in viz.market_rows(afrr_run.kpis, data, afrr_run.market_data)}
    assert set(rows) == {"DayAhead", "AFRR"}
    volume, price = rows["DayAhead"]["cells"][2:]
    lines = {line["label"]: line for line in price["lines"]}
    expected = data["B_sell_DayAhead"].sum() / data["E_sell_DayAhead"].sum()
    assert lines["sell"]["value"] == f"{expected:,.1f} €/MWh"
    # User, 2026-12-03: the market average beside each price, not on a line of its own; no net.
    assert lines["sell"]["status"] in {"ok", "warn"} and lines["sell"]["ref"].startswith("avg ")
    assert set(lines) <= {"sell", "buy"}
    assert [line["label"] for line in volume["lines"]] == ["sold", "bought"]
    reserve_volume, reserve_price = rows["AFRR"]["cells"][2:]
    assert [line["label"] for line in reserve_volume["lines"]][0] == "avg band"
    assert {line["label"] for line in reserve_price["lines"]} >= {"band"}
    assert "↑" in reserve_volume["lines"][0]["value"]
    assert rows["DayAhead"]["color"] == market_color("DayAhead")
    assert "data-table" in str(markets_card) and "table-line" in str(markets_card)

    energy = labels(viz.energy_rows(afrr_run, data))
    assert "Battery losses" in energy and "PV generation" not in energy
    assert "Equivalent cycles" not in energy  # in the hero strip
    pv_energy = labels(viz.energy_rows(pv_run, pv_run.timeseries_wide()))
    # No PV left unused in this run: a single "Unused PV" row (0), not the empty split.
    assert "PV generation" in pv_energy and "Unused PV" in pv_energy
    assert "Unused PV (grid limit)" not in pv_energy and "Not delivered to the grid" in pv_energy
    # Everything not delivered comes after the heading.
    heading = pv_energy.index("Not delivered to the grid")
    assert pv_energy.index("Battery losses") > heading and pv_energy.index("Exported") < heading

    no_battery = replace(afrr_run, inputs={**afrr_run.inputs, "batteries": []})
    assert len(viz.hero_items(no_battery)) == 2
    assert "Battery losses" not in labels(viz.energy_rows(no_battery, data))


def test_market_average_only_over_cleared_periods():
    """User, 2026-12-02: IntraDay03 only clears from noon; the quarter-hours before are stored
    as price 0 and pulled its "market average" down to about half."""
    index = pd.date_range("2025-01-01", periods=4, freq="6h", tz="UTC")
    data = pd.DataFrame(
        {
            "p_IntraDay03": [0.0, 0.0, 60.0, 40.0],
            "E_sell_IntraDay03": [0.0, 0.0, 1.0, 0.0],
            "B_sell_IntraDay03": [0.0, 0.0, 60.0, 0.0],
            "E_buy_IntraDay03": [0.0, 0.0, 0.0, -2.0],
            "B_buy_IntraDay03": [0.0, 0.0, 0.0, -80.0],
            "B_benefit_IntraDay03": [0.0, 0.0, 60.0, -80.0],
        },
        index=index,
    )
    market_data = pd.DataFrame(
        {
            "time": list(index) * 2,
            "market": "IntraDay03",
            "dataset": ["e_pmi3"] * 4 + ["p_pmi3"] * 4,
            "value": [0.0, 0.0, 500.0, 300.0, 0.0, 0.0, 60.0, 40.0],
        }
    )

    assert od.market_average_price(data, "IntraDay03") == pytest.approx(25)  # all periods
    assert od.market_average_price(data, "IntraDay03", market_data) == pytest.approx(50)
    item = od.market_activity(data, market_data)["IntraDay03"]
    assert (item["sold"], item["bought"], item["net"]) == (1.0, 2.0, -1.0)
    assert (item["sell_price"], item["buy_price"], item["market_avg"]) == (60.0, 40.0, 50.0)
    price = viz._energy_price(item)
    sell, buy = price["lines"]
    assert (sell["note"], sell["status"], sell["ref"]) == ("+10.0", "ok", "avg 50.0")
    assert (buy["note"], buy["status"]) == ("-10.0", "ok")  # buying below the average


def test_activation_price_is_the_market_price():
    """User, 2026-12-03: the activation price is shown as published, whatever its sign; the
    sign of the revenue comes from the energy (up +, down −). Down at −10 €/MWh earns."""
    index = pd.date_range("2025-01-01", periods=2, freq="15min", tz="UTC")
    data = pd.DataFrame(
        {
            "Band_down_AFRR": [2.0, 2.0],
            "P_down_AFRR": [-1.0, -2.0],
            "p_act_down_AFRR": [-10.0, 40.0],
            "E_down_AFRR": [-0.25, -0.5],
            "B_act_down_AFRR": [2.5, -20.0],  # −energy × price
            "E_up_AFRR": [0.25, 0.0],
            "B_act_up_AFRR": [25.0, 0.0],
            "B_band_down_AFRR": [1.0, 1.0],
            "B_benefit_AFRR": [3.5, -19.0],
        },
        index=index,
    )
    item = od.market_activity(data)["AFRR"]
    weighted = (-0.25 * -10.0 + -0.5 * 40.0) / -0.75  # energy-weighted published price
    assert item["down"]["activation_price"] == pytest.approx(-(2.5 - 20.0) / 0.75)
    assert item["down"]["activation_price"] == pytest.approx(weighted)
    assert item["up"]["activation_price"] == pytest.approx(100.0)


def test_compact_components():
    hero = hero_strip(
        [
            {
                "label": "A",
                "value": 12_345_678,
                "unit": "€",
                "decimals": 0,
                "compact": True,
                "primary": True,
            },
            {"label": "B", "value": None, "unit": "€", "sub": "note", "title": "B (tip)"},
        ]
    )
    assert "hero-strip" in hero.className and len(hero.children) == 2
    assert hero.children[0].children[0].title == "A"  # label tooltip: the label by default
    assert hero.children[1].children[0].title == "B (tip)"
    assert "hero-primary" in hero.children[0].className
    assert hero.children[0].children[1].title == "12,345,678 €"  # full value in the tooltip
    assert "M€" in str(hero) and "note" in str(hero)

    rows = [
        stat_row("Exported", 1234.0, "MWh", 0, sub="sub text", primary=True),
        stat_row("Ratio", None, "%"),
        stat_row("Status", "3 days", status="warn"),
    ]
    stats = stat_list("Energy", rows, hint="h", columns=2, footnote="foot")
    rendered = [c for c in _walk([stats]) if "stat-row" in str(getattr(c, "className", ""))]
    assert [r.className for r in rendered] == [
        "stat-row stat-primary",
        "stat-row",
        "stat-row stat-warn",
    ]
    assert "1,234" in str(stats) and "foot" in str(stats) and "-" in str(rendered[1])
    assert stats.children[1].style["--stat-columns"] == 2
    # Two columns are filled column by column: ceil(3 / 2) = 2 rows per column.
    assert "stat-list-flow" in stats.children[1].className
    assert stats.children[1].style["--stat-rows"] == 2
    single = stat_list("One", rows)
    assert single.children[1].className == "stat-list"

    checks = check_list(
        [
            {"label": "A", "value": "fine", "status": "ok", "detail": "d"},
            {"label": "B", "value": None, "status": "warn"},
        ]
    )
    assert stat_labels([checks]) == ["B", "A"]  # warnings first
    summary = checks.children[0]
    assert summary.className == "status-summary"
    counts = [c for c in summary.children if "status-count" in c.className]
    assert [(c.children, c.className) for c in counts] == [
        ("1 warning", "status-count status-warn"),
        ("1 ok", "status-count status-ok"),
    ]
    plural = status_summary(["warn", "warn", "info", "ok", "ok", "ok"])
    assert [c.children for c in plural.children if "status-count" in c.className] == [
        "2 warnings",
        "3 ok",
        "1 info",
    ]
    assert "status-summary" not in str(check_list([], summary=False))

    table = data_table(
        ["Market", "Revenue", "Price"],
        [
            {
                "label": "X",
                "color": "#fff",
                "cells": ["1 M€", {"value": "50.0", "sub": "+2", "status": "ok"}],
            },
            {"label": "Y", "cells": [None, None]},
        ],
        title="Markets",
    )
    text = str(table)
    assert "table-swatch" in text and "table-sub table-ok" in text
    cells = [c for c in _walk([table]) if getattr(c, "className", None) == "table-value"]
    assert [c.children for c in cells] == ["1 M€", "50.0", "-", "-"]


def test_grid_columns_avoid_orphans():
    assert [viz.grid_columns(n) for n in (3, 4, 6, 8, 9, 12)] == [3, 4, 3, 4, 3, 4]


def rows_of(group: dict) -> dict[str, str]:
    return {row["label"]: row["value"] for row in group["rows"]}


def test_plant_groups(pv_run):
    inputs = {
        "system": {"capacity_sell": 5, "capacity_buy": 5, "efficiency": 0.98},
        "batteries": [
            {
                "capacity": 20,
                "rte": 0.91,
                "c_rate": 0.25,
                "dod": 1,
                "soc_max": 1,
                "soc_initial": 0,
                "max_cycles_day": 2,
                "max_cycles_day_monthly_avg": None,
                "max_cycles_day_yearly_avg": 1.5,
                "max_power_output": 5.0,
                "min_power_output": 0.1,
                "name": "bess001",
            }
        ],
        "generators": [
            {
                "peak_power": 6,
                "latitude": 41,
                "longitude": -0.5,
                "tracker": None,
                "tilt": 41,
                "azimuth": 180,
                "losses": 0.85,
                "name": "PV6",
            }
        ],
        "markets": [
            {"type": "DayAhead", "params": {}},
            {
                "type": "AFRR",
                "params": {"act": "bin_max", "seed": 42, "max_up": 2.5, "max_down": 2.0},
            },
        ],
        "period": {
            "start": "2026-01-01T00:00:00+00:00",
            "end": "2026-11-01T23:45:00+00:00",
            "n_periods": 29280,
            "dt_hours": [0.25],
        },
    }
    groups = viz.plant_groups(inputs)
    assert [g["title"] for g in groups] == ["Grid connection", "PV", "Battery", "Markets", "Period"]
    grid, pv, battery, markets, period = map(rows_of, groups)
    assert grid == {"Export capacity": "5 MW", "Import capacity": "5 MW", "Efficiency": "98%"}
    assert pv == {
        "Peak power": "6 MW",
        "Location": "41.0° N · 0.5° W",
        "Orientation": "tilt 41° · azimuth 180°",
        "Tracker": "fixed",
        "Performance factor": "85%",
    }
    assert groups[1]["subtitle"] == "PV6" and groups[2]["subtitle"] == "bess001"
    assert battery == {
        "Power": "5 MW · min 0.1",
        "Capacity": "20 MWh",
        "Duration": "4 h",
        "RTE": "91%",
        "Usable SOC": "0–100 %",
        "Initial SOC": "0%",
        "Max cycles": "2 /day",
        "Yearly avg limit": "1.5 /day",
    }
    # Market rows carry only the name; every parameter is a row below it, the seed is hidden.
    assert markets == {
        "DayAhead": "",
        "AFRR": "",
        "activation": "bin_max",
        "max up (MW)": "2.5",
        "max down (MW)": "2",
    }
    market_rows = groups[3]["rows"]
    assert market_rows[1]["color"] == market_color("AFRR") and market_rows[2]["indent"]
    assert all(row["indent"] for row in market_rows[2:])
    assert period == {"Dates": "2026-01-01 → 2026-11-01", "Days": "305 d"}
    assert "Resolution" not in str(groups)

    # Several batteries: one group each; no PV / battery: groups absent; missing values skipped.
    two = viz.plant_groups({**inputs, "batteries": inputs["batteries"] * 2, "generators": []})
    assert [g["title"] for g in two].count("Battery") == 2 and "PV" not in str(two)
    bare = viz.plant_groups({"batteries": [{"capacity": 4, "c_rate": 0.5}]})
    assert [g["title"] for g in bare] == ["Grid connection", "Battery", "Period"]
    assert rows_of(bare[1]) == {"Power": "2 MW", "Capacity": "4 MWh", "Duration": "2 h"}
    assert rows_of(bare[0])["Export capacity"] is None  # shown as "-"

    # Missing rating: observed maximum from the data.
    data = pd.DataFrame({"P_generation": [0.0, 12.34, 3.0]})
    observed = viz.plant_groups({"generators": [{"peak_power": None}]}, data)
    assert rows_of(observed[1]) == {"Max output (observed)": "12.3 MW"}

    card = spec_card(viz.plant_groups(pv_run.inputs, pv_run.timeseries_wide()))
    assert "spec-card" in card.className


def test_market_group_shows_the_intraday_caps():
    inputs = {"markets": [{"type": "IntraDay01", "params": {"max_sell": 3, "max_buy": None}}]}
    rows = rows_of(viz.market_group(inputs))
    assert rows == {"IntraDay01": "", "max sell (MW)": "3"}


def test_pv_group_of_schema_5_inputs():
    """PV inputs since run schema 5: nominal power, tracker, source and equivalent hours."""
    generator = {
        "peak_power": 6,
        "nominal_power": 5,
        "latitude": 37.4,
        "longitude": -5.9,
        "tracker": "single_N_S",
        "name": "PV6N5",
        "source": "pvgis",
        "typical_year": True,
        "equivalent_hours": 2104.6,
    }
    (pv,) = viz.pv_groups({"generators": [generator]}, pd.DataFrame())
    assert rows_of(pv) == {
        "Peak power": "6 MW",
        "Nominal power": "5 MW · DC/AC 1.20",
        "Location": "37.4° N · 5.9° W",
        "Tracker": "single axis N-S",
        "Production": "PVGIS typical year (P50)",
        "Equivalent hours": "2,105 h",
    }

    profile = {**generator, "source": "profile", "typical_year": False, "equivalent_hours": None}
    profile_rows = rows_of(viz.pv_groups({"generators": [profile]}, None)[0])
    assert "Equivalent hours" not in profile_rows and "Tracker" not in profile_rows


def test_spec_card():
    card = spec_card(
        [
            {
                "title": "A",
                "color": "#fff",
                "subtitle": "name",
                "rows": [
                    stat_row("Power", 12_345_678, "€", 0, compact=True),
                    stat_row("Missing", None),
                    stat_row("Market", "energy", title="tip") | {"color": "#000"},
                ],
            },
            {"title": "B", "rows": []},
        ],
        id="x-spec",
    )
    assert card.id == "x-spec" and len(card.children) == 2
    group = card.children[0]
    head, *rows = group.children
    assert [c.className for c in head.children if c is not None] == [
        "spec-swatch",
        "spec-title",
        "spec-subtitle",
    ]
    values = [row.children[1].children for row in rows]
    assert values == ["12.3 M€", "-", "energy"]
    assert rows[0].title == "Power: 12,345,678 €" and rows[2].title == "tip"
    indented = spec_card([{"title": "M", "rows": [stat_row("act", "x") | {"indent": True}]}])
    assert "spec-row-indent" in indented.children[0].children[1].className
    assert "spec-swatch" in str(rows[2]) and "spec-swatch" not in str(rows[0])


# ---------- Overview data ----------


def test_partial_periods():
    index = pd.date_range("2025-01-01", "2025-03-01 23:00", freq="h")  # Jan, Feb, 1 day of Mar
    notes = od.partial_periods(index, od.MONTHLY)
    assert list(notes) == ["", "", "partial · 1 of 31 days"]
    daily = od.partial_periods(pd.date_range("2025-01-01 12:00", periods=36, freq="h"), od.DAILY)
    assert list(daily) == ["partial · 12 of 24 h", ""]


def test_period_rule():
    def index(days):
        return pd.date_range("2025-01-01", periods=days * 24, freq="h")

    assert od.period_rule(index(2)) is od.DAILY
    assert od.period_rule(index(30)) is od.WEEKLY
    assert od.period_rule(index(200)) is od.MONTHLY
    frame = pd.DataFrame({"x": 1.0}, index=index(30))
    weekly = od.aggregate(frame, od.WEEKLY)
    assert weekly["x"].sum() == len(frame) and (weekly.index.dayofweek == 0).all()


def test_daily_cycles_highlight_days_above_limit():
    index = pd.date_range("2025-01-01", periods=3 * 24, freq="h")
    # Cycles as stored by the run (cell energy / 2 capacity): 0, 1.8 and 0.6 per day.
    data = pd.DataFrame({"cycles_b": [0.0] * 24 + [0.075] * 24 + [0.025] * 24}, index=index)
    inputs = {"batteries": [{"name": "b", "capacity": 40, "max_cycles_day": 1.5}]}
    figure, footnote = viz.daily_cycles_view(data, inputs)
    assert footnote == "1 days above the limit"
    assert len(figure.data) == 2 and figure.data[1].marker.color == "#ffa94d"
    assert figure.layout.annotations[0].text == "max 1.5/day"


def test_days_exactly_at_the_cycle_limit_are_not_above_it():
    """User, 2026-12-02: days using exactly the limit (2.0, or 2.0000000000000013 from float
    sums) were drawn right of the marker and partly in amber. Now they are in the (1.9, 2.0]
    bin, left of the marker, and not highlighted."""
    index = pd.date_range("2025-01-01", periods=3 * 96, freq="15min", tz="UTC")
    per_period = [2.0 / 96] * 96 + [(2.0 + 1.3e-15) / 96] * 96 + [1.0 / 96] * 96
    data = pd.DataFrame({"cycles_b": per_period}, index=index)
    inputs = {"batteries": [{"name": "b", "capacity": 10, "max_cycles_day": 2}]}

    figure, footnote = viz.daily_cycles_view(data, inputs)

    assert footnote == "0 days above the limit"
    assert len(figure.data) == 1  # no amber trace
    bins = figure.data[0].xbins
    edge = bins.start + round((2.0 - bins.start) / bins.size) * bins.size
    assert edge > 2.0 and edge - 2.0 < 1e-5  # 2.0 falls in the bin that ends at the marker
    assert histogram_figure(pd.Series([2.0]), bin_size=0.1).data[0].xbins.start == 0.0


def test_series_labels():
    labels = od.series_labels(
        ["P_generation", "p_DayAhead", "p_act_up_AFRR", "Band_down_AFRR", "P_sell_X", "SOC_b"]
    )
    assert labels == {
        "P_generation": "PV generation",
        "p_DayAhead": "DayAhead price",
        "p_act_up_AFRR": "AFRR activation up price",
        "Band_down_AFRR": "AFRR band down",
        "P_sell_X": "X sell",
        "SOC_b": "b SOC",  # SOC line of the storage row (2026-11-30)
    }


def test_format_dt():
    assert format_dt([1.0]) == "1 h"
    assert format_dt([0.25]) == "15 min"
    assert format_dt([]) == "-"


# ---------- Generic components and figure builders ----------


@pytest.fixture
def frame():
    index = pd.date_range("2025-01-01", periods=48, freq="h")
    return pd.DataFrame(
        {"P_sell_X": [1.0] * 48, "P_buy_X": [-1.0] * 48, "p_X": range(48)}, index=index
    )


def test_line_and_area_figures(frame):
    lines = line_figure(frame, y_title="MW", height=300)
    assert trace_names(lines) == set(frame.columns)
    assert lines.layout.height == 300 and lines.layout.yaxis.title.text == "MW"
    assert lines.data[0].line.color == series_color("P_sell_X")

    overlapping = area_figure(frame[["P_sell_X"]], colors={"P_sell_X": "#123456"})
    assert overlapping.data[0].fill == "tozeroy" and overlapping.data[0].line.color == "#123456"

    stacked = area_figure(frame, stacked=True)
    groups = {trace.name: trace.stackgroup for trace in stacked.data}
    assert groups == {"P_sell_X": "positive", "P_buy_X": "negative", "p_X": "positive"}


def test_stacked_bar_figure(frame):
    fig = stacked_bar_figure(frame.resample("D").sum(), y_title="€")
    assert fig.layout.barmode == "relative"
    assert all(trace.type == "bar" for trace in fig.data) and len(fig.data) == 3


def test_heatmap_figure(frame):
    grid = frame[["p_X"]].T
    fig = heatmap_figure(grid, zmin=0, zmax=47, y_dtick=1)
    assert fig.data[0].type == "heatmap" and fig.layout.hovermode == "closest"
    assert len(heatmap_figure(pd.DataFrame()).data) == 0


def test_rows_figure(frame):
    fig = rows_figure(
        [line_figure(frame[["p_X"]], y_title="EUR/MWh"), area_figure(frame[["P_sell_X"]])],
        subplot_titles=["Prices", "Operation"],
        shared_y=True,
        height=500,
    )
    assert [trace.yaxis for trace in fig.data] == ["y", "y2"]
    assert fig.layout.yaxis.title.text == "EUR/MWh"
    assert fig.layout.yaxis2.matches == "y" and fig.layout.height == 500
    # No rows (e.g. a run whose assets never produce): a message instead of an error.
    empty = rows_figure([], height=300)
    assert not empty.data and empty.layout.annotations and empty.layout.height == 300


def test_generic_components():
    tile = str(kpi_tile("Revenue", 1234.6, "€", decimals=0, primary=True, sub="50%"))
    assert "1,235" in tile and "kpi-primary" in tile and "50%" in tile
    assert "-" in str(kpi_tile("Missing", None, "MWh"))
    assert kpi_grid([], id="x-kpis").id == "x-kpis"

    graph_card = chart_card("x-graph", "Title", "hint", height=250)
    assert "x-graph" in str(graph_card) and "250px" in str(graph_card)
    assert "Body" in str(card("Plain", children="Body"))
    assert "Group" in str(section("Group", [card("A")]))
    assert badge("AFRR").className == "badge"
    assert note("Hello").className == "note"
    assert "meta" in str(option_card("label", "meta"))
    panel = side_panel("Panel", [note("x")], actions=badge("a"), class_name="sidebar-left")
    assert panel.className == "sidebar sidebar-left"


def test_format_compact():
    assert format_compact(37241389.49, "€", digits=4) == ("37.24", "M€")
    assert format_compact(5782826, "€") == ("5.78", "M€")
    assert format_compact(83581.3, "MWh") == ("83.6", "GWh")
    assert format_compact(9876.5, "MWh", decimals=0) == ("9,876", "MWh")
    assert format_compact(-25000, "€") == ("-25.0", "k€")
    assert format_compact(123456, "") == ("123k", "")
    assert format_compact(None, "€") == ("-", "€")
    assert format_compact(-1e-12, "MWh", decimals=0) == ("0", "MWh")  # solver noise, no "-0"
    assert format_compact(-0.4, "MWh", decimals=1) == ("-0.4", "MWh")


def test_compact_kpi_tile_keeps_full_value_in_tooltip():
    tile = kpi_tile("Revenue", 37241389.49, "€", decimals=0, compact=True, digits=4)
    assert tile.title == "37,241,389 €"
    assert "37.24" in str(tile) and "M€" in str(tile)


def test_layout_components():
    grid = kpi_grid([kpi_tile("A", 1, "")], columns=4)
    assert "kpi-grid-fixed" in grid.className and grid.style["--kpi-columns"] == 4
    assert "Group" in str(kpi_group("Group", [], columns=2))
    assert columns([note("a"), note("b")], widths=[2, 1]).style["--columns"] == (
        "minmax(0, 2fr) minmax(0, 1fr)"
    )
    assert stack(id="x-stack").id == "x-stack"
    assert "Week" in str(field("Week", note("control")))


def test_hbar_and_sankey_figures():
    bars = hbar_figure(pd.Series({"a": 1.0, "b": -3.0, "c": 2.0}), colors={"a": "#111111"})
    assert list(bars.data[0].y) == ["b", "a", "c"] and bars.data[0].orientation == "h"
    assert bars.data[0].marker.color[1] == "#111111"

    fig = sankey_figure(
        ["A", "B", "C", "Unused"],
        [("A", "B", 5.0), ("A", "C", 0.0), ("B", "C", -2.0)],
        node_colors={"A": "#ff0000"},
    )
    sankey = fig.data[0]
    assert list(sankey.node.label) == ["A", "B", "C"]
    assert list(sankey.link.value) == [5.0, 2.0]
    assert sankey.link.color[0] == "rgba(255, 64, 64, 0.4)"  # lighter, translucent


def test_generic_builders_options():
    index = pd.date_range("2025-01-01", periods=4, freq="h")
    frame = pd.DataFrame({"Band_up_X": [5.0] * 4, "P_up_X": [1.0] * 4}, index=index)
    fig = area_figure(frame, stacked=True, line_columns=["Band_up_X"])
    band, power = fig.data
    assert band.line.dash == "dash" and band.stackgroup is None and band.fill is None
    assert power.stackgroup == "positive"

    sankey = sankey_figure(
        ["A", "B"], [("A", "B", 12000.0)], unit="MWh", show_totals=True, positions={"A": (0, 0.5)}
    ).data[0]
    assert list(sankey.node.label) == ["A · 12.0 GWh", "B · 12.0 GWh"]
    assert sankey.node.x[0] == 0

    hist = histogram_figure(
        pd.Series([0.5, 1.0, 1.2]), bin_size=0.1, marker=1.5, marker_label="max"
    )
    assert hist.data[0].type == "histogram" and hist.layout.shapes[0].x0 == 1.5


def test_check_tile_and_labels_option():
    tile = check_tile("Energy balance", "0.000%", "ok", "detail")
    assert tile.className == "check check-ok" and "detail" in str(tile)
    assert check_tile("X", None).className == "check check-info"

    frame = pd.DataFrame({"P_x": [1.0, 2.0]})
    fig = line_figure(frame, labels={"P_x": "Nice name"})
    assert fig.data[0].name == "Nice name" and "P_x" in fig.data[0].hovertemplate
    assert area_figure(frame).data[0].name == "P_x"  # default keeps raw names


def test_market_base_colors():
    assert market_color("AFRR") == color_for("B_benefit_AFRR") == color_for("E_up_AFRR")
    assert color_for("p_act_up_AFRR") == "red"  # fixed colors keep priority


def test_every_named_color_has_rgb():
    """User, 2026-12-11: matplotlib is no longer a dependency; ``styles.to_rgb`` turns the CSS
    names of the palette into RGB, so every name used there must be in ``CSS_NAMES``."""
    from powersim.visualization import styles

    names = [
        color
        for palette in (
            styles.MARKET_COLORS,
            styles.ASSET_COLORS,
            styles.MARKET_BASE_COLORS,
            dict(enumerate(styles._FALLBACK_PALETTE)),
        )
        for color in palette.values()
        if not color.startswith("#")
    ]
    assert all(styles.to_rgb(name) is not None for name in names), names
    assert styles.to_rgb("turquoise") == pytest.approx((64 / 255, 224 / 255, 208 / 255))
    assert styles.to_rgb("#ff0000") == (1.0, 0.0, 0.0)
    assert styles.to_rgb("rgba(1,2,3,0.5)") is None


def test_units_hover_and_axes():
    index = pd.date_range("2025-01-01", periods=3, freq="MS")
    revenue = pd.DataFrame({"A": [1.5e6, 2.0e6, -0.2e6]}, index=index)
    bars = stacked_bar_figure(revenue, unit="€", x_format="%b %Y")
    assert bars.layout.yaxis.title.text == "M€" and bars.data[0].y[0] == 1.5
    assert bars.data[0].customdata[0] == "1.50 M€"
    # One horizontal tick per bar, year on a second line.
    assert list(bars.layout.xaxis.ticktext) == ["Jan<br>2025", "Feb<br>2025", "Mar<br>2025"]
    assert bars.layout.xaxis.tickangle == 0

    many = pd.DataFrame({"A": range(24)}, index=pd.date_range("2025-01-01", periods=24, freq="MS"))
    ticks = stacked_bar_figure(many, x_format="%b %Y").layout.xaxis
    assert len(ticks.tickvals) == 8 and ticks.ticktext[1] == "Apr<br>2025"  # every 3 months

    partial = pd.Series(["", "", "partial · 1 of 31 days"], index=index)
    marked = stacked_bar_figure(revenue, unit="€", partial=partial).data[0]
    assert list(marked.marker.opacity) == [1.0, 1.0, 0.45]
    assert marked.customdata[2] == "-200 k€ · partial · 1 of 31 days"

    energy = hbar_figure(pd.Series({"a": 83000.0}), unit="MWh", value_labels=True)
    assert energy.layout.xaxis.title.text == "GWh" and energy.data[0].text[0] == "83.0 GWh"

    lines = line_figure(pd.DataFrame({"p_X": [1.0]}), unit="€/MWh")
    assert lines.data[0].hovertemplate == "%{y:,.1f} €/MWh"
    assert lines.layout.hoverlabel.font.color == "#f0efec"
    assert lines.layout.legend.yanchor == "top" and lines.layout.legend.y < 0  # below the plot

    assert axis_scale(1.5e6, "€") == (1e6, "M€")
    assert axis_scale(5000, "€") == (1.0, "€")
    assert axis_scale(83000, "MWh") == (1e3, "GWh")


def test_histogram_integer_ticks_and_marker_inside():
    fig = histogram_figure(
        pd.Series([1.0, 1.05, 2.0]), bin_size=0.1, marker=1.5, marker_label="max"
    )
    assert fig.layout.yaxis.dtick == 1 and fig.layout.yaxis.tick0 == 0
    label = fig.layout.annotations[0]
    assert label.text == "max" and label.yref == "paper" and label.y < 1 and label.xanchor == "left"


def test_rows_figure_partial_shared_y(frame):
    fig = rows_figure(
        [area_figure(frame[["P_sell_X"]]) for _ in range(3)], shared_y=[2, 3], height=600
    )
    assert fig.layout.yaxis.matches is None and fig.layout.yaxis3.matches == "y2"


def _walk(components):
    for component in components:
        yield component
        children = getattr(component, "children", None)
        if isinstance(children, list):
            yield from _walk(children)
        elif children is not None and not isinstance(children, str):
            yield from _walk([children])
