# Tab: Visualization

Code: `powersim/dashboard/tabs/visualization.py` (UI and figures), pure computations in
`powersim/dashboard/tabs/overview_data.py` (no Dash), generic builders in `components.py` /
`figures.py`.

## Purpose

Overview of one saved run for companies that want to judge whether the simulation makes sense
and is worth exporting into their own models (see "Audience and goals" in `app.md`). It is the
"stable" tab: it only gets views the user has approved in the Sandbox. Designed in 3 rounds +
3 polish rounds (approved by the user: "the elements convince me perfectly").

## Questions it answers

- What plant and period was simulated, with which markets?
- How much does it earn in total, per year, per market and per revenue stream? At what prices?
- How does revenue evolve over time?
- How big is each component next to the export capacity? Which component limits the plant (grid connection, battery MW,
  battery MWh)?
- Where does the energy go: PV → grid / battery, grid → battery, battery → grid, losses,
  unused PV? How is energy split among markets?
- How is the battery used (SOC pattern, cycles per day)?
- What happened in a given week (detail on demand)?

## Layout description

Approximate, as context:

```
+-----------------------------------------------------+--------------------------+
| Configuration: [Grid|PV|Battery|Markets|Period]     | Simulations    [Refresh] |
| Headline numbers                                    | runs folder path         |
|   [hero: total | per year | cycles]  [Energy list ] | [Run label             ] |
|   [Markets table: revenue, share,    [ PV, export, ] | [date · markets        ] |
|    volume, captured price]           [ not deliv.  ] | ...                      |
| Economics: [revenue by period 2/3] [by market 1/3]  |                          |
| Energy flows: [Sankey 1/2] [energy by market 1/2]   |                          |
|   [flows by period: export by source ↑ / charge ↓]  |                          |
| Plant sizing: [Plant ratios 1/2]                    |                          |
|   [POI duration] [battery duration]                 |                          |
| Battery: [SOC half-month x hour] [daily cycles]     |                          |
| Operation detail: [week ▾] assets / markets (7 days)|                          |
+-----------------------------------------------------+--------------------------+
```

## Right side panel

- **Simulations**: one run selected at a time. Title, Refresh button (rescans the runs folder),
  folder path, one card per run (label; creation date and markets), most recent first; the
  most recent is selected on start. Same component for every tab (`side_panel` in `app.py`).

## Current content

Section headings carry no hint text next to them (user, 2026-12-11: removed "Simulation
inputs", "Whole period", "Which component limits the plant?", "Full resolution, 7 days").

- **Configuration** (named "Plant" until 2026-12-11, user): one `spec_card` with groups ordered physical → markets → time (user request,
  2026-11-09): Grid connection (export / import capacity, efficiency), one PV group per
  generator (peak power, nominal power + DC/AC, location, tracker (PVGIS only), production source,
  equivalent hours of a typical year; runs before schema 5 show orientation and `losses` instead),
  one Battery group per battery (power with min, capacity, duration, RTE, usable / initial SOC,
  cycle limits), Markets (a row per market with only its name, nothing on the right; below it
  every parameter as an indented row, the same for all markets: activation, max up / down (MW)
  of aFRR / mFRR, intraday max sell / buy, guarantee hours...; the activation `seed` is hidden,
  user 2026-11-30), Period
  (dates, days). Resolution removed (the status row shows it). Observed maximum when a rating
  is missing ("Max output (observed)").
- **Headline numbers**: hero strip (total revenue, per year with k€/MW·year and "extrapolated"
  note on short runs, equivalent cycles per day). Per year = total / (days simulated / 365.25):
  kept simple on purpose (user 2026-11-30), so a 365-day year shows ~0.07 % above its total;
  the label tooltip says "Revenue per year (365.25 days)".
  **Markets table** (user, 2026-12-02: at a glance, how the plant behaves in each market; the
  detail lives in the other sections): Market, Revenue, Share, **Volume**, **Captured price**,
  the last two as multi-line cells (`table_line`, `od.market_activity`). Energy markets:
  sold / bought (always MWh, one unit in the column; no net line, user 2026-12-03) and sell /
  buy price (€/MWh), each followed on the same line by the difference to the market average
  (green when favourable: selling above, buying below) and that average, faint ("+9.8  avg
  65.4", `table_line(ref=...)`; user 2026-12-03: no third line per market). The market
  average only counts the periods the market cleared
  (`od.cleared_periods`: its `e_*` volume in `market_data` is not 0); before, the zero-filled
  quarter-hours halved it for IntraDay03 (12-24 h only) and made its deltas look huge.
  Reserves: average band (aFRR) or offer (mFRR) ↑ / ↓ (MW) and activated energy (MWh); band
  price (€/MW·h = band revenue / band MW·h) and activation = energy-weighted activation price
  as published, whatever its sign (revenue / energy with the energy up +, down −, as export /
  import; user 2026-12-03: "the price is what it is", the sign of the energy sets the
  convention). E.g. 2025 run: aFRR ↓ −33.5 (paid to go down), mFRR ↓ +19.3 (pays, like
  buying). Replaced "€ earned per MWh", which flipped the sign of the down prices. Other candidate indicators (margin, price percentile, time active,
  revenue per MWh traded / per MW·year) were tried in the Sandbox and discarded (2026-12-11).
  **Energy list**: PV generation (after the inverter), exported, imported, battery charged /
  discharged, then a "Not delivered to the grid" group (`stat_heading`): battery losses
  (charged − discharged − energy left in the batteries at the end; a sub notes energy left /
  stored at the start), system losses, unused PV (grid limit) / (economic) (one "Unused PV" row
  for old runs or when nothing is unused), inverter clipping (% of PV before the inverter).
  Every row in MWh (not compact). The list closes: PV + imported = exported + every row of the
  group (system losses are the residual, see Energy flows).
- **Checks**: removed on 2026-12-11 (user), with revenue quality (see Discarded in
  `sandbox.md`); its two charts (value of each storage hour, when each limit binds) were
  discarded too. Checks of the simulation itself never go here (user request: validating
  the optimizer is internal and raises doubts in the UI); the Developer tab that held them
  was removed on 2026-12-11.
- **Economics**: revenue by period and market; "Revenue by market" (user, 2026-12-11, from
  the Sandbox, replaced Revenue by stream): one bar per market, streams stacked (income right,
  costs left), each named when it fits, a white tick at the net and a NET column with its
  share (`market_revenue_figure`). Revenue quality and the spread by period chart were removed
  (user, 2026-12-11).
- **Plant sizing** (moved from the Sandbox, 2026-11-09): "which component limits the plant?".
  Placed after Energy flows (user, 2026-12-11; before, it came right after Economics).
  First the "Plant ratios" table (user, 2026-12-11, from the Sandbox; half width, no hint;
  `power_ratios_table`): export / import capacity, PV peak (DC) and inverter (AC), battery
  power, each over the **export capacity** (the reference, marked in its label), and the
  battery capacity over the mean daily PV production ("0.28× daily PV (70.6 MWh)"); missing
  ratings are skipped. Then the duration curves; the Grid connection and
  Battery lists that were above them were removed (user, 2026-12-11, after review in the
  Sandbox). Duration curves of net POI power and battery power (% of their limits, dotted ±100 %);
  the battery curve is hidden when it matches the POI curve (battery-only runs).
- **Energy flows**: balanced Sankey built from the exact run totals (user, 2026-12-02;
  `od.sankey_links`): grid → battery = import × efficiency, battery → grid = discharge ×
  efficiency, PV gets the rest of the charge and of the export; battery losses = charged −
  discharged − energy left at the end ("Left in battery" / "Initial charge" nodes when the
  SOC differs); system losses: import side, battery side and the PV-side residual. Before,
  the per-period flow split (`E_system_sell_*`, `E_storage_charge_*`) put ~116 MWh more into
  the battery than it charged in the 2025 run (battery losses 573 vs 457 MWh). The residual
  also holds the energy the model imports and exports in the same period (the run only keeps
  the netted meter; 127 MWh in that run, see `.claude/TODO.md`). Node y from the flows
  (`sankey_figure(columns=...)`); the unused PV split into "Unused PV (grid limit)" (gray
  `#868e96`) and "Unused PV (economic)" (light gray `#c1c2c5`), one "Unused PV" node for old
  runs; loss nodes at x = 0.72 so their labels fit; energy by market; flows by period (export
  by source up, battery charge by source down; still the per-period split).
- **Naming** (user, 2026-12-02): the PV the plant leaves unused (`P_excess*`) is "Unused PV",
  never "curtailment" in the UI: the grid operator's curtailment is not simulated and the word
  would suggest it is. Labels live in `od.UNUSED_PV` / `UNUSED_GRID` / `UNUSED_ECONOMIC`.
- **Battery**: SOC by time bin × hour (`od.soc_bins`, user 2026-12-03): half-months (1-15,
  16-end) for runs over 90 days, at most 48 columns (`SOC_MAX_BINS`; coarser bins beyond:
  months, 2 months, quarters...), days then weeks for short runs. Each column spans its bin
  (`heatmap_figure(x_edges=...)`, half-months differ in length), one label per month at its
  centre (no more labels than with monthly columns), the bin in the hover ("16–28 Feb 2025").
  Histogram of daily cycles, days above the limit in amber.
  Bins are (a, b] (`histogram_figure(right_closed=True)`) and the highlight has a float
  tolerance (user, 2026-12-02): days using exactly the limit (2.0, or 2.0000000000000013) were
  drawn right of the marker and partly amber although no day exceeds it (UTC days, as the
  model).
- **Operation detail**: week selector; assets and markets at full resolution with readable
  names, aFRR bands as dashed lines. Every trace is drawn as steps (user, 2026-11-30, tried in
  Sandbox first): each value constant over its period, areas bounded by horizontal and
  vertical lines only (`step=True` of `figures.area_figure` / `line_figure`; `step_frame`
  adds the end of the last period), because sloped lines between periods drew spikes that
  are not in the data. The storage row has the battery SOC on a right axis (user,
  2026-11-30; `figures.add_right_axis`): 0 / 25 / 50 / 75 / 100 % aligned with the power ticks
  -B, -B/2, 0, B/2, B (B = `nice_bound` of the largest |MW| of the storage and POI rows, which
  share the range and the ticks), so 50 % is at 0 MW. One violet line per battery (`SOC_COLOR`
  for a single one), each value at the end of its period (`soc_trajectory`: the run stores
  the SOC reached at the end of `t`), straight lines between them (the real trajectory, not
  steps). The generation row stacks "PV used" (`P_generation_used`
  = `P_generation` − `P_excess`, derived in `generation_split`: `P_generation` is the
  production available), then the unused PV economic, grid limit (user, 2026-11-25;
  `P_excess` for runs without the split) and, on top of all, the inverter clipping
  "Inverter clipping" (`P_clipping`, runs of schema 6+, color `NODE_COLORS["clipping"]`, user
  2026-11-30), so the top of the stack is the production before the inverter limit. Series
  that are 0 in the week are left out. The Sankey shows it too (user 2026-11-30): node
  "Inverter clipping" fed by PV, so the PV node is the production before the inverter; the
  unused PV check still divides by `P_generation` (after the inverter).

## Decisions

- Data that is not a chart is condensed (user request, 2026-11-09, 3 rounds): one card per
  topic with compact rows (`hero_strip`, `data_table`, `stat_list`, `check_list` in
  `components.py`) instead of one tile per number (~40 boxes → 7 cards). Side-by-side cards use
  `columns(..., align_start=True)` so a short card never stretches half empty. Secondary
  formulas live in row tooltips. `kpi_tile` / `check_tile` remain as generic components (unused today).

- Only aggregated data is sent except the 7-day detail: ~100 KB per run, < 1 s for 2 years
  quarter-hourly.
- Adaptive period: monthly > 90 days, weekly > 21 days, daily otherwise; titles follow.
  Partial first/last periods are translucent with "partial · N of M days" in the hover.
- Graceful states: no PV (no PV node/tiles/checks), no battery (note instead of charts), no
  assets (Sankey, flows by period and assets detail show a message: `message_figure`),
  tile grids sized to avoid orphans (`grid_columns`).
- Series chosen by variable prefix, never by market name.
- Indicators computed on the fly with `all_indicators` (same functions as the `indicators`
  post-solve task); reading them from `<run>/derived/` is pending.
- Not shown on purpose: TBn capture % (≈ 100 % by construction with perfect foresight; worth
  revisiting with realistic optimizers), cumulative revenue by best days (repeats the top 10 %
  tile), aFRR band histogram (repeats tiles + check), export capture as its own tile (same as
  the headline captured price).

## Pending / ideas

- Energy flows by period (user, 2026-12-11): the `P_flow_*` columns of the run
  (`runs._series.energy_flows`, see CLAUDE.md; computed for runs older than schema 7 by
  `run_flows`), plus battery → grid = the discharge, via `od.flows_frame(data)`. All at the
  internal node, before the system efficiency: charges add up to the charge, PV flows to the
  PV used. The
  sizing indicators (`battery_charge_from_pv_share`, `pv_spilled_battery_full_mwh`, task
  version 9) use the flows too. The Sankey keeps its own split of the run totals. The user wants a new chart from these
  flows (to be tried in Sandbox).
