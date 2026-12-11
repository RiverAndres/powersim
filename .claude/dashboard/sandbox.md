# Tab: Sandbox

Code: `powersim/dashboard/tabs/sandbox.py`.

## Purpose

Playground to decide what the dashboard should show. Experiments live here until the user
approves them; then they move to the tab where they belong.

## Layout description

Approximate, as context:

```
+-----------------------------------------------------+--------------------------+
| (no experiments: a note "No experiments right now.  | Simulations    [Refresh] |
|  New views are tried here before moving to their    | ...                      |
|  own tab." and no callbacks)                        |                          |
+-----------------------------------------------------+--------------------------+
```

## Right side panel

- **Simulations**: one run selected at a time; every experiment uses it. Title, Refresh
  button (rescans the runs folder), folder path, one card per run (label; creation date and
  markets), most recent first. Today it is the same component for every tab (`_runs_sidebar` in
  `app.py`). If an experiment needs another selection (several runs, a date range...), describe
  it here first.

## Workflow

1. The user describes a question or a view; it is added here as an experiment card, with its
   figure function inside `sandbox.py` and the hint "Experiment · ...".
2. The user reviews it (ideally with a screenshot) and asks for changes.
3. When approved ("move it to Visualization"): move the figure to `figures.py`, the card to the
   target tab, its tests to the target tab tests, record it in that tab's `.md`, and remove it
   from here (also from "Experiments" below).
4. Rejected experiments are removed; note them under "Discarded" with the reason, so they are
   not proposed again.

## Experiments

None in progress (2026-12-11).

- **Derived indicators**: the computations stay in `powersim/runs/indicators.py` (pure,
  documented formulas/units; also stored by the `indicators` post-solve task in
  `<run>/derived/`) and Visualization uses them. Definitions worth remembering:
  - Battery energy valued at the price of the first energy market (`p_DayAhead` today); a
    footnote appears when the run trades more energy markets (no per-market attribution yet).
  - TBn: n = duration (h); one full cycle per day; also a cycle-limited version.
  - Grid export limit = capacity_sell × system efficiency (export is measured after it).
  - Time at battery power limit: |charge| or |discharge| ≥ 99 % of total battery power
    (`battery_usage.power_limit_share`, indicators task version 2).
- Not yet: the dashboard computes indicators on the fly (same functions as post-solve) instead
  of reading them from `derived/`.

## Moved

- **Plant ratios** → Visualization, Plant sizing, first card (user, 2026-12-11: a very
  simple, informative table, no extra KPIs). Half width, no hint: every rated power over the
  **export capacity** (the reference, marked in its label; user: always the export capacity,
  not the larger of export and import) and the battery capacity over the mean daily PV
  production (e.g. "0.28× daily PV (70.6 MWh)"). `viz.power_ratios(inputs, data)` /
  `viz.power_ratios_table`. Iterations: v1 full width, values far from the labels, reference
  not marked; v2 half width, reference as a sub line (row taller than the rest); v3 reference
  in the label; then export capacity as reference, hint removed, title "Plant ratios",
  battery capacity vs daily PV added.
- **Net revenue per market** → Visualization, Economics, "Revenue by market" in place of
  Revenue by stream (user, 2026-12-11; `viz.market_revenue_figure`). Its notes:
  (user, 2026-12-02: Revenue by stream lacks an easy net per
    market; 3 iterations): one horizontal bar per market, streams stacked (income right, costs
    left, market colour, costs translucent), each segment labelled "sell 1.39 M€" when it fits
    (`uniformtext` hides it otherwise, never rotated), text colour by luminance of the market
    colour (`_text_on`), a white tick at the net, and a right "NET" column with the net and its
    share of the total; markets sorted by net. Iterations: v1 net label over the bars and an
    orange marker (clashed with aFRR), segments not identifiable; v2 named segments, white tick,
    net column; v3 amounts in the segments, net share, readable text colours. Round 2 (user,
    2026-12-03): shown at the size of Revenue by stream (1/3 width, 380 px, beside a copy of
    Revenue by month as in Visualization); the net tick is a shape as tall as the bar (a
    fixed-size marker was short with one market) and the y range keeps at least 3 bar slots
    (`NET_MIN_SLOTS`) so one market does not fill the card.

- **Operation detail as steps** → Visualization, Operation detail (user, 2026-11-30: tried
  here, approved the same day). Each value constant over its period, since the data are period
  averages / prices and sloped lines between periods drew "spikes" that do not exist. Step
  areas and lines (`line.shape = "hv"`) chosen over bars: lighter with 672 quarter-hours a
  week, same stacking and hover.
- **Sizing checks** → Visualization, Checks section (removed 2026-12-11, see Discarded; approved by the user 2026-11-09; code moved
  to `tabs/sizing_checks.py`). Origin (2026-11-09, user request: Checks should not validate the optimizer, that
  is internal and only raises doubts in the UI; they should be questions that confirm the
  plant is well sized, plus informative rows with figures already shown elsewhere).
  Computation: `sizing` indicator in `powersim/runs/indicators.py` (indicators task v3; v4 keeps a 0 MW import capacity instead of None);
  verdicts and thresholds in `tabs/sizing_checks.py`.
  **Round 2 (user, 2026-11-09)**: the plant is sized on its **grid access** (export / import
  capacity), a given condition, not a lever. Key questions: is the battery power coherent
  with the PV and with the access? is the PV peak coherent with the access? do the battery
  hours make sense? Rows: Grid access (first, no status, "given condition"), battery MW vs
  access, battery MW vs PV, PV peak vs access, battery hours; then informative rows (battery
  use, reserve band at its market cap, PV capture). Status warn = to review, ok = coherent,
  info = note (room for more PV, battery above access). Charts: value of each storage hour
  (marginal arbitrage curve) and share of time at each limit per month. Decisions:
  - Battery MW vs access: matched (≥ 95 %) → more MW could not reach the grid (no "+1 MW"
    shown); above → extra MW only charge from PV; below → worth filling only if +1 MW earns
    ≥ 50 % of an installed MW (arbitrage curve: value(P, E) ≈ P × Σ_{k≤E/P} m_k).
  - Battery MW vs PV: must cover the PV excess over the access (largest generation −
    capacity_sell); "PV lost" if ≥ 2 % of PV is sold at ≤ 0 or curtailed with the battery full.
  - PV vs access: too much PV when ≥ 2 % is lost; room for more PV when the PV never reaches
    the access, or exceeds it by < 1 % of its energy and the battery covers that excess (a
    higher DC/AC would be stored). Saved runs: DC/AC 1.20, peak 5.7 MW on 5 MW, 0.4 % above
    the access → room for more PV.
  - Battery hours: short when ≥ 50 % of days use the full SOC range and +1 h earns ≥ 50 % of
    an installed hour, or when the cycle limit binds; long when the last installed hour earns
    < 30 % of the average or the mean SOC range is < 50 % of the usable range.
  - Round 1 (replaced): "is the grid connection limiting?" (meaningless with a fixed access),
    "battery MW / MWh limiting?", cycle limit and aFRR band as questions. The operational
    signal alone (time at full power) flagged MW wrongly: arbitrage always runs at full power.
  - Validation: the curve predicts ≈ 304 k€ (305 days) for 2 h → 4 h at 5 MW; the real DA-only
    runs differ by 318 k€.
  - Cycles: the model's yearly budget is limit × days of the calendar year (whatever the run
    covers); so a 305-day run at 1.68/day uses 98 % of a 1.5/day budget (not a violation).
    Since 2026-11-19 cycles are counted as in the model (cell energy in + out over twice the
    capacity, `runs._series.plant_cycles`); before, Σ|ΔSOC|/2 here and discharged / capacity
    for the daily figures.
  - aFRR: band at the `max_up`/`max_down` market cap (input) 97 % of the time, half of the
    battery power: the cap limits, not the plant.
  - Pending ideas: compare marginal values with user-supplied costs (€/MW, €/MWh) to answer
    "is it worth growing?"; include reserves in the marginal value.
- Candidate overview page → Visualization (approved by the user after 3 design + 3 polish
  rounds).
- Derived indicators → Visualization (2026-11-09; revenue quality came back on 2026-12-03,
  see Experiments; chosen by Claude at the user's request, 3
  review rounds): realized spread, value per cycle, PV capture, top 10 % days, spread by period
  (Economics · Revenue quality); grid / battery sizing tiles and POI / battery duration curves
  (new Plant sizing section); aFRR band and exports at price ≤ 0 (Checks). The user still has
  to review the result.

## Discarded

- Removed on 2026-12-11 (user: "no necesitaré nada de eso"), code and tests deleted (with
  `tabs/sizing_checks.py`):
  - **Plant sizing lists**: "Grid connection" (time at export / import limit, POI capacity
    factor) and "Battery" (time at power limit, mean daily DoD, time at min / max SOC, idle
    time, avg aFRR bands) lists, taken out of Visualization's Plant sizing.
  - **Sizing charts** (from 2026-11-30): "Value of each storage hour" (per UTC day, hourly
    mean prices of the first energy market sorted; hour k earns max(0, RTE x k-th highest -
    k-th lowest); mean over days x 365, €/MW·year; ignores the order in time, one cycle a
    day, arbitrage only) and "When does each limit bind?" (share of time per month at >= 99 %
    of export / import capacity, battery power, aFRR band cap; days using >= 95 % of the SOC
    range). The `sizing` indicator (tables `marginal_duration`, `monthly`) stays in
    `powersim/runs/indicators.py`.
- Removed on 2026-12-11 (user: "no me convencen"), code and tests deleted:
  - **Operation detail without outlines**: copy of Visualization's assets and markets charts
    with only the coloured areas (fill line width 0; an earlier variant drew an outline only
    over each area's non-zero periods). Visualization keeps its 0.5 px outlines.
  - **Market indicators** table (per market: margin, energy-weighted price percentile of the
    periods traded, time active, revenue per MWh traded and per MW of battery and year).
  - **Typical day** (mean per quarter-hour of the day, whole run or one month: prices, net
    position per energy market, PV + battery with the SOC).
  - **Revenue quality** (battery realized spread and break-even, value per cycle, PV capture
    rate, top 10 % days) and the "Spread by period: available vs realized" chart (mean daily
    TBn vs realized spread). The `spread`, `per_cycle`, `pv_capture` and `concentration`
    indicators stay in `powersim/runs/indicators.py`.
  - **Checks** (sizing questions: grid access, battery MW vs access and vs PV, PV peak vs
    access, battery hours, aFRR band; rules under "Sizing checks" in Moved). The `sizing`
    indicator stays (it feeds the sizing charts).
- Presetup KPIs (user, 2026-11-25: "descarto todos"): one card with the model periods,
  markets, plant sell / buy limits, quarter-hours not published per market and PV
  production. The presetup report stays only as the optional print of `solve()`, not stored
  in the run.
- Curtailment forced vs voluntary card (user, 2026-11-25): tiles (PV available, forced,
  voluntary, voluntary at price ≤ 0) and bars per month. Replaced by the split in
  Visualization: Energy flows Sankey nodes and the stacked generation row of the operation
  detail.
- Sandbox leftovers (user, 2026-11-09: "everything in the Sandbox can be discarded"; their
  useful parts were already in Visualization): summary tiles, daily TBn vs realized spread
  scatter, revenue concentration tiles + daily revenue histogram, net POI power histogram,
  temporal stability (monthly CV, year-on-year), prices ≤ 0 tiles, battery usage tiles + SOC
  histogram. The indicators behind them stay in `powersim/runs/indicators.py`.
- TBn capture % tile: ≈ 100 % by construction with perfect foresight (revisit with realistic
  optimizers).
- Cumulative revenue by best days: repeats the top 10 % days tile.
- aFRR band vs battery power histogram: bands sit at a constant level; tiles + check say it.

## Discarded (earlier)

- Daily revenue by market: replaced by monthly revenue (daily bars unreadable over 2 years).
- SOC heatmap day × hour: replaced by month × hour (731 columns were noise).
