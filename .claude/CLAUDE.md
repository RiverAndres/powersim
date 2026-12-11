# powersim

Python library to simulate energy assets (batteries, photovoltaics) operating in electricity
markets (for now, the Spanish one) and evaluate how much value they capture. The user writes in
Spanish: reply in Spanish. Code, identifiers and docstrings are in English.

## Environment and commands

- Windows + PowerShell. Always use the venv: `.venv\Scripts\python.exe`
- Python >= 3.12 (required by `esios_request`).
- Install: `.venv\Scripts\python.exe -m pip install -e ".[dev,dashboard]"`
- Version: only in `powersim/__init__.py` (`__version__`, user 2026-12-11: `0.2.0`, bumped as
  the project advances); `pyproject.toml` reads it (`dynamic`) and the dashboard shows it.
  After a bump, reinstall (`pip install -e . --no-deps`) so the runs store the new version.
- Tests: `.venv\Scripts\python.exe -m pytest`
- Lint/format: `.venv\Scripts\python.exe -m ruff check .` / `... -m ruff format .`
- Default solver: HiGHS (`highspy`), no external installation needed.
- Dependencies: declared as ranges in `pyproject.toml` (`esios_request` is pinned to a git tag,
  currently `1.4.0`; bump the tag there to upgrade it). `requirements.txt` is the exact
  `pip freeze` of the environment (UTF-8, not UTF-16); when a dependency is added or changed,
  update both.
- `esios_request` is the user's own library (github.com/RiverAndres/esios_request, local copy in
  `../esios_request`). If a problem comes from there, say so instead of patching it inside powersim.

## Architecture

Strict separation between **what is studied** (domain) and **how it is optimized** (optimizer):

- Domain (knows nothing about optimization):
  - `powersim/assets/modules.py`: `Module`, `Battery`, `Photovoltaic`, `System`.
  - `powersim/markets/markets.py`: `Market` (base class) and `DayAhead`, `IntraDay01..03`, `AFRR`, `MFRR`.
    `get_info(start_date, end_date, *, esios_token=None, use_cache=True, client=None)` downloads
    from ESIOS with `esios_request.EsiosClient` and fills `self.datasets: dict[str, pd.DataFrame]`
    (DataFrames indexed by timestamp with a `value` column, one row per instant). Each market
    declares its datasets in `indicators = {alias: geo_id or None}`: prices need `SPAIN` (they are
    published per country, Portugal first), the other indicators have a single geography
    (Península, 8741) and return nothing if filtered. All downloads go through `_fetch`, which
    raises `MarketDataError` on empty or ambiguous (several values per instant) datasets.
- Optimization:
  - `powersim/optimizers/optimizer.py`: base `Optimizer`. Declares `system_class` and `market_map`
    and in `__init__` converts (deep copy) the system and markets to their child classes.
    **The user's objects are never modified.** The presetup is **specific to each optimizer**
    (user, 2026-11-13: not every optimizer needs the same one): `powersim/optimizers/presetup.py`
    holds reusable functions with no optimization code (`align_markets`, `align_generators`,
    `power_limits`, `market_order`), and each optimizer composes its own in an internal method
    called first in `solve()` (`PerfectOptimizer._presetup()`: datasets on one quarter-hourly
    index, PV aligned to it, plant power limits `PowerLimits`, market clearing order
    `market_sequence`, plus `presetup_report`: a `PresetupReport` printed
    by `solve(print_presetup=True)` (default `False`, user 2026-11-25) in System / Markets /
    Other blocks (clearing order kept in the report, not printed); user 2026-11-25: only the
    optional print, not stored in the run nor shown in the dashboard; only counts of
    quarter-hours set to 0, no dates; PV construction warnings stay out of it). Named "presetup", not "presolve",
    on purpose.
  - `powersim/optimizers/milp_optimizer/`: `PerfectOptimizer` (`milp_model.py`), market `Milp_*`
    classes (`milp_markets.py`) and module classes (`milp_modules.py`, with `Milp_System.module_map`).
- Results: `powersim/visualization/results.py` (`SimulationResult`: the operation time series
  of a solved model and `to_run()`; plotting and Excel export were removed by the user on
  2026-12-11, the dashboard reads saved runs). Energy flows (user, 2026-12-11, equations
  derived with the user): `runs._series.energy_flows`, from the netted series only (markets
  are not netted), at the plant's internal node: G = P_generation − P_excess, P_bat = discharge
  + charge (charge < 0), P_grid = G + P_bat (balance of the internal node);
  P_pv→grid = min(max(P_grid, 0), G), P_pv→bat = G − P_pv→grid, P_grid→bat = max(P_pv→grid −
  P_grid, 0). Stored as `P_flow_pv_battery` / `_pv_grid` /
  `_grid_battery` (positive MW, `SCHEMA_VERSION` 7); `run_flows` computes them for older runs. Series colors live in
  `powersim/visualization/styles.py`.
- Runs: `powersim/runs/` (`SimulationRun`, `list_runs`). A run is the standardized,
  optimizer-independent export of one simulation, saved as a folder in `runs/` (git-ignored):
  JSON (manifest, inputs, solver, kpis) + Parquet in long format (timeseries, market_data).
  Changing what a run stores means bumping `SCHEMA_VERSION` in `powersim/runs/run.py`.
  Derived data (indicators...) is computed **after** solving from the run files only, by
  post-solve tasks (`powersim/runs/post_solve.py`, registered `PostSolveTask(name, version)`),
  stored in `<run>/derived/` (`<task>.json` + `<task>__<table>.parquet`). `save()` runs them;
  `update_runs()` / `powersim-post-solve` add or refresh them for old runs without re-simulating.
  When a formula in `powersim/runs/indicators.py` changes, bump the task `version` (not
  `SCHEMA_VERSION`). `powersim/runs` must never import `powersim/dashboard`.
- Dashboard: `powersim/dashboard/` (optional extra `dashboard`; command `powersim-dashboard`).
  It **only reads saved runs**, never runs simulations; figures pick series by variable prefix
  (`p_`, `P_sell_`, `Band_up_`...), not by market name, so keep those prefixes for new markets.
  Layout: tabs (tools) on the left, run selector on the right (shared by all tabs). Each tab is a
  module in `powersim/dashboard/tabs/` exposing `TAB` (registered in `TABS`), with component ids
  prefixed by the tab id, and has working notes in `.claude/dashboard/<tab id>.md` (purpose,
  layout description, right side panel, decisions); the header, left panel and shared style are
  in `.claude/dashboard/app.md`. Read them before changing the dashboard and keep them updated. New views are
  tried in the **Sandbox** tab first and moved to their tab only when the user approves them.
  Checks that validate the simulation/optimizer (balance, model limits) never go to the
  analysis tabs; they belong in tests (the Developer tab that showed them was removed by the
  user on 2026-12-11).
- `powersim/utils/cache.py`: disk cache (`%TEMP%/powersim_cache`) for the PVGIS downloads of
  `Photovoltaic` (`pvgis_instants`, the raw PVGIS instants, keyed only on latitude, longitude and tracker). ESIOS data is cached by `esios_request` itself (`use_cache`), not here.

### Contract of the `Milp_*` classes

Each `Milp_<Market>` inherits from its domain class and implements:
- `components(model)`: adds its Params/Vars/Constraints to `model` with the suffix `_{self.name}`
  (the Milp class name, e.g. `P_sell_Milp_DayAhead`), and **must** define the expressions
  `Market_output_{name}[t]`, `Power_pre_allocated_{name}[t]` and `Revenues_{name}`, which
  `PerfectOptimizer` uses for the balance with the system and for the objective.
- `results(model) -> pd.DataFrame` indexed by time, with columns suffixed with `parent_name`.

After conversion, markets are instances of the `Milp_*` class: to check the market type use
`isinstance(market, AFRR)`, never `market.__class__.__name__ == "AFRR"`. `parent_name` keeps the
domain name (`"AFRR"`).

`PerfectOptimizer.solve()` flow: `_presetup()` → `_model_setup()` → `_objective_maximize_revenues()` → `_solve()`.
`solve(solver_options=None, tee=True)` (user, 2026-11-16): HiGHS options merged over
`DEFAULT_SOLVER_OPTIONS` (includes `mip_heuristic_effort` 0.5, user 2026-11-19: the default 0.05
left long MILP runs stuck above the gap for hours after the root node; HiGHS ignores it for an
LP; and `parallel` "off", user 2026-11-20: "on" forces HiGHS's parallel dual simplex (PAMI, even
over `simplex_strategy`), which got stuck forever near the optimum of a 2025 year with a 4 h aFRR
guarantee, solved by the serial dual simplex in 167 s) + `mip_rel_gap` from `precision`, stored in the run
(`optimizer_params.solver_options`); with `time_limit` the best solution found is kept (warning
with its gap), no solution raises. HiGHS fixes its thread pool per process: `_set_highs_threads`
resets it when `threads` changes (otherwise Pyomo fails with an invalid `iteration_count`; the
same Pyomo 6.9.5 error can appear on tiny models solved without LP iterations). `solver.json`
stores build time, solve time, best bound and gap (`SCHEMA_VERSION` 3; 4 added the cycles).

### Adding a market / asset / optimizer

1. Domain class (subclass of `Market` or `Module`).
2. Child class for each optimizer that should support it (`Milp_X` following the contract above).
3. Register it in the optimizer's `market_map` (or in the child system's `module_map`).
4. Export it in `powersim/__init__.py` (import and `__all__`).
5. Add tests.

## Domain and units

- Power in MW, energy in MWh, energy prices in €/MWh; efficiencies, SOC, DoD as 0-1 fractions.
- In the model, `SOC[b, t]` is a fraction of the battery `capacity`, not MWh.
- `model.dt[t]` is the period length in hours (data may be hourly or quarter-hourly); energy is
  always power × `dt`, never assume 1 h.
- **Exception: aFRR band prices are €/MW** and pay for availability offered in the interval, so
  band revenues are `Band × price` **without** `dt`. Confirmed by the user (2026-11-13) with P.O. 14.4 §16
  (`DCRSS = RSS × PMRSS` in every quarter-hour period, §3.2.g) and real plant settlements: do
  not question it again (a 5 MW battery earning ~0.5 M€/MW·year of band in 2025 is consistent). Activation energy is still priced in €/MWh
  (× `dt`).
- aFRR activations are predefined inputs (computed before optimizing); the realized ones need
  no extra energy reserve. But the **band** must be deliverable if fully activated during
  `AFRR(hours_up=1.5, hours_down=1.5)` hours (user, 2026-11-14; `0` or `None` disables a direction),
  `PerfectOptimizer._add_afrr_guarantee`: the band is split by who backs it
  (`Band = Band_<dir>_batteries + sum of Band_<dir>_<generator>`). Batteries: in every period
  `tau` of the window of `t` (`presetup.guarantee_windows`), the energy left at the end of `tau`
  (SOC trajectory, so it includes what they committed in the energy markets, "option B") covers
  the band activated since the start of `t`, at the meter (`sqrt(rte)` and the system
  efficiency). Each generator creates its own band (`Milp_Photovoltaic.reserve_band`, only with
  aFRR): in every period of the window it can move down by what it produces and up by what it
  curtails, measured before the activation (the activated power of that direction is given
  back). mFRR has no guarantee on purpose (user, 2026-11-25): its offer is only limited in
  power; only the activated share goes through the SOC.
- Simultaneous charge and discharge of a battery is **intentionally allowed** in the base model
  (avoids extra binaries). Do not add exclusivity constraints unless the user asks. Note: a
  battery with `rsoc` or `resting_period` gets mode binaries with exclusivity
  (`Milp_Battery._mode_components`), so there it cannot charge and discharge at once.
- Cycles (user, 2026-11-19): `cycles[t] = (sqrt(rte) x P_charge + P_discharge / sqrt(rte)) x dt
  / (2 x capacity)`, the energy through the cells (what enters after the charging losses plus
  what leaves before the discharging losses; `P_charge` / `P_discharge` are outside the
  battery), every period including the first. Cycle limits add **no** mode binaries (a battery
  with only cycle limits is an LP); simultaneous charge and discharge counts both ways, so it
  spends cycles and cannot dodge the limits. Monthly / yearly average limits are prorated (user,
  2026-11-25): budget = limit x days simulated in that month / year (`_simulated_days`; the
  `yearly_budget_used` indicator too). Replaced the `|ΔSOC| / 2` count, which needed the
  exclusivity (3 months of 2025, DA + aFRR with guarantee: 194 s -> 21 s, exact optimum).
  The formula lives once in `Battery.equivalent_cycles` (used by the model and the results);
  runs store `cycles_<battery>` per period at full precision (`SCHEMA_VERSION` 4) and every
  cycle figure outside the model (KPI `equivalent_cycles`, `sizing` indicators, dashboard daily
  cycles and limit check) comes from `runs._series.plant_cycles` (capacity-weighted; older runs
  fall back to `|ΔSOC| / 2`). Note: the run stores battery flows netted per battery
  (`P_storage_charge` / `_discharge`), so simultaneous charge and discharge is not visible there.
- `rsoc` (resting state of charge, a manufacturer warranty condition): the average SOC of the
  periods in rest mode (0 MW), monthly or yearly, must stay within the given range. With `rsoc`
  a minimum power is mandatory (`min_power_output` in MW, default 5 % of the battery power), so
  an idle period is always a rest period. The model may trickle at the minimum power instead of
  resting; that formulation is accepted by the user (2026-11-13, verified on 2025 data).
- `resting_period`: minimum rest (hours) between charging and discharging, both ways; the power
  may change freely within a charge or a discharge. Rounded up to whole periods.
- `PerfectOptimizer` assumes *perfect foresight*: it is a **benchmark** (upper bound), not a
  realistic operation. The project goal (see the README Roadmap) is to reach algorithms without
  perfect foresight, price forecasting, more assets and European markets.
- When touching MILP constraints, check: units, signs (buy vs sell), linking between consecutive
  periods (SOC at t-1, first period), and that everything stays linear.

## Known state

- `MFRR` (tertiary, P.O. 7.3) is modelled like the aFRR activations (user, 2026-11-13): shares
  computed before optimizing (`activation_shares`, also used by `AFRR`), the model decides the
  offer (`Offer_up/down`), only activated energy is paid (no band). ESIOS ids (no aliases in
  `esios_request`, so `Market.indicator_ids` maps dataset -> numeric id): activated energy 675 up /
  674 down (scheduled activation, only published when there is activation), reserve requirement
  1788 / 1789 (MW, reference for the activation probability), price 677 up / 676 down until
  `MFRR_MARI_START` (2024-12-09 23:00 UTC) and the single MARI price 2197 from it.
- Activation types of the reserve markets (`activation_shares`, user definitions 2026-11-13):
  probability = system activated energy / (reference volume x `dt`); `bin_prop` share = that
  probability when drawn, `bin_max` share = 1 when drawn; `rand` share = uniform [0, 1) in every
  period with system activation in that direction (reference not used). Never both directions in
  one period: ties drawn 50/50 (`rand`) or towards the higher probability (`bin_*`).
  Draws are reproducible (user, 2026-11-13): `AFRR(seed=...)` / `MFRR(seed=...)` default to
  `DEFAULT_ACTIVATION_SEED` (42), each market on its own stream (`_activation_rng(seed, stream)`)
  so aFRR and mFRR do not draw the same numbers; `seed=None` draws differently every time. The
  seed is stored in the run inputs.
- Reserve offered by all reserve markets together (aFRR band + mFRR offer) is limited by the grid
  and by the assets (`PerfectOptimizer._add_reserve_limits`); each reserve `Milp_*` class names
  its variables in `reserve_up` / `reserve_down`. The aFRR band has no grid cap of its own
  (only the user's `max_up` / `max_down`): charging at 10 MW can back 20 MW of upward band.
  Kept on purpose (user, 2026-11-13, checked against P.O. 7.2): band is assigned per provider,
  not per programming unit, so a battery may cross zero (e.g. 10 MW down while selling 5) if
  its consumption unit is enabled; the provider's enabled reserve ("reserva habilitada") is
  modelled with the market's `max_up` / `max_down`, not with a plant parameter.
- Grid connection (user, 2026-11-13): `P_export` / `P_import` are what the meter reads; they
  are what the markets trade (`Σ Market_output = P_export - P_import`) and what `capacity_sell`
  / `capacity_buy` limit (no efficiency on those limits). `System.efficiency` (transformer and
  cells before the meter) lies between the meter and the modules, **both ways**: the meter reads
  `efficiency x` what leaves the modules, and the modules get `efficiency x` what is imported.
- Plant power limits at the meter (presetup, user 2026-11-13): `plant_max_sell[t] =
  min(capacity_sell, efficiency x (battery power + PV[t]))`, `plant_max_buy = min(capacity_buy,
  battery power / efficiency)` (0 without batteries, which replaced forcing `capacity_buy = 0`).
  `P_import <= plant_max_buy`; the reserve unit limits use both; and the position accumulated
  after each market in the fixed order `MARKET_ORDER` (day-ahead, intraday 1-3, aFRR, mFRR; not
  the order of the user's list) stays within `[-plant_max_buy, plant_max_sell]`
  (`_add_market_position_limits`): no selling more than the modules can deliver and buying it
  back later. Simultaneous buy and sell inside one market is still allowed (postponed by the
  user).
- Curtailment (user, 2026-11-13): free in every period, owned by each generator
  (`Milp_Photovoltaic.components`: `P_curtail_<name>[t]` in `[0, production]`,
  `P_gen_<name>[t]` = production - curtailment enters the balance; no system-level excess
  variable). The run stores `P_excess` (total) split in the results (`split_curtailment`, not a
  model decision) into `P_excess_forced` = min(curtailed, available - capacity_sell /
  efficiency): what does not fit through the connection, a sizing matter; and
  `P_excess_voluntary` = the rest (negative prices, backing a downward band...). E.g. 20 MW
  available, connection 10, all curtailed: 10 forced + 10 voluntary. The forced part ignores the
  battery on purpose (its free room depends on the model's own decisions). Inverter clipping
  (user, 2026-11-30) is a third, separate loss: production above `nominal_power`, lost before
  the model (an input, not a decision): `Photovoltaic.production["clipping"]` -> run series
  `P_clipping` + KPI `clipping_energy_MWh` (`SCHEMA_VERSION` 6); `P_generation` stays the
  production after the inverter. In the UI the curtailed PV is called **"Unused PV"** (grid
  limit / economic), never "curtailment" (user, 2026-12-02): the grid operator's curtailment
  is not simulated; code names (`P_excess*`, `split_curtailment`) are unchanged.
- Simultaneous `P_export` and `P_import` in one period are possible today and burn energy in
  `System.efficiency` (found 2026-12-02, see `.claude/TODO.md`); the run only keeps the net.
- `Photovoltaic` (user, 2026-11-20): a simple model on purpose (real plants: the user's own
  curve). Two sources: `get_production()` (PVGIS-SARAH3 plane-of-array irradiance of every
  year; PVGIS gives instantaneous values at HH:10 UTC, interpolated linearly at the middle of
  each quarter-hour (user, 2026-11-23: holding the HH:10 value for the whole hour cut sunset
  hours short and pushed the profile ~20 min late; annual energy unchanged); mean per calendar
  quarter-hour = synthetic P50 year, 0 while the sun is below `MIN_SUN_ELEVATION` = 5 degrees
  (user, 2026-11-23), x `peak_power / 1000` x
  `PERFORMANCE_FACTOR[tracker]`, clipped at `nominal_power` (the clipped MW kept in the
  `clipping` column of `production`, next to `power`); fixed plants at the PVGIS optimum
  tilt facing south) and `Photovoltaic.from_profile()`. Production is always >= 0 (plant
  consumption goes to the future consumption classes, see TODO). User profiles: at most one
  year; naive dates are CET (UTC+1 all year, `PROFILE_TZ`, user 2026-11-25: PVsyst default;
  repeated timestamps warn and keep the first, up to one missing hour is interpolated with a
  warning); a whole year is the typical year of
  every simulated year whatever its own year, laid by calendar date and time **in UTC**
  (29 February = 28 February when the profile has none); a shorter profile must cover the
  simulation. `presetup.align_generators` calls `production_on(index)`. `equivalent_hours` =
  energy of a 365-day typical year (AC, after the nominal clipping) / peak power.
- Intraday liquidity: `(P_sell + P_buy) x dt <= e_pmi` (traded energy in MWh). Optional user
  caps per period (user, 2026-11-25): `IntraDay0X(max_sell, max_buy)` (MW, base class `IntraDay`)
  add `P_sell <= max_sell` / `P_buy <= max_buy` only when given (`milp_markets.add_trade_caps`).
- The model is always quarter-hourly (user, 2026-11-13): `presetup.align_markets` puts every
  dataset of the copies on one 15 min index spanning all datasets. Conversion by dataset kind
  (`DATASET_KINDS`, by prefix): `p_` prices and `band_` / `ref_` powers are repeated, `e_`
  energies are spread evenly; aFRR band prices (`p_afrr_up/down`, EUR/MW per period, no dt)
  are spread too (`DATASET_KINDS_BY_NAME`). New datasets must follow those prefixes. Quarter-hours
  a dataset does not publish are 0, counted in the presetup report (no market: ID3 only covers 12-24 h; no
  activation; no volume; the 2025-04-28 blackout). Activation probabilities are clipped to
  [0, 1] (0 without reference).
- Known bugs are covered by tests marked `xfail(strict=True)`; when fixing one, remove its marker.
- **One battery per system** (user, 2026-12-11, for version 0.2.0): `System.add_module` raises
  `ValueError` on a second battery (`MAX_BATTERIES` in `assets/modules.py`). The model and
  results code still handle several batteries (per-battery variables), but `energy_flows`
  assumes one (no battery -> battery flow): revisit it when lifting the limit.
- `.claude/ROADMAP.md` holds the user's work order (dashboard → TODO/esios_request → tests →
  optimizers + price forecasting → UI) and the later SaaS plan: read it when planning work.
  It also holds the **phase 4 design** (estimators, simulation loop with feedbacks, settlement;
  current vs target diagrams). That structure is not to be implemented before phase 4: current
  work is phases 1-3, then a first release (probably `0.2.0`), after which the repository goes private.
- `.claude/TODO.md` holds analysed-but-postponed work (e.g. the aFRR band guarantee: band
  offered in rest mode or without SOC to deliver it). Read it before working on the optimizers.

## Tests

- Tests must not call ESIOS or require a token. For now market data is synthetic, built in
  `tests/conftest.py`; `get_info` is tested with the `FakeClient` of
  `tests/test_markets_download.py`, passed as `client=`; real data snapshots may be added later
  as fixtures under `tests/data/`.

## Rules

- **Never** read or display `env/` or `.env`: they contain the user's secrets (ESIOS token).
  Enforced by `.claude/settings.json` (Read deny) and the PreToolUse hook
  `.claude/hooks/guard_secrets.py`, which also blocks any shell command that mentions those
  paths, even inside a string: keep them out of commands (e.g. put test data in a file).
- A PostToolUse hook (`.claude/hooks/ruff_format.py`) runs `ruff format` on every edited `.py`
  file, so edited regions may be reformatted: re-read before a follow-up edit there.
- A Stop hook (`.claude/hooks/tests_on_stop.py`) runs pytest at the end of a turn if any `.py`
  under `powersim/` or `tests/` changed since its last run, and warns the user on failures. It is
  informative on purpose (it never blocks), so tests can be left failing across turns when the
  user asks (e.g. test first, fix later). Still run the tests yourself after each change.
- `main.py` is a personal test script (ignored by git); do not treat it as part of the library.
- Keep `README.md` consistent when the public API changes.
