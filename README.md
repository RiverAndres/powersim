# powersim

**powersim** is a Python library to study energy assets in different electricity markets, applying different strategies and algorithms.

It lets you describe a system (for now, batteries and/or photovoltaic plants), choose the markets where it operates, and run an optimizer to evaluate how much value the system can capture.

> **Status:** early development. The API may change.

## Table of contents

- [Current scope](#current-scope)
- [Roadmap](#roadmap)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Saving and viewing runs](#saving-and-viewing-runs)
- [Core concepts](#core-concepts)
- [Architecture and extending the library](#architecture-and-extending-the-library)
- [License](#license)

## Current scope

**Assets**

- Batteries
- Photovoltaic plants

Assets are grouped in a `System` that also defines the grid access capacity (buy and sell) and the system efficiency (in addition to the modules' efficiencies).

**Markets** (Spanish electricity market)

| Market | Description |
|---|---|
| Day-ahead | Day-ahead wholesale auction market |
| Intraday 1, 2 and 3 | Intraday auctions |
| aFRR | Secondary regulation |
| mFRR | Tertiary regulation (only the activated energy is paid) |

Market data is retrieved from ESIOS (Red Eléctrica de España) with a personal ESIOS token, through the [esios_request](https://github.com/RiverAndres/esios_request) library.

**Algorithms**

- **LP / MILP solver** (`PerfectOptimizer`). For now it acts as a **benchmark**: it assumes the market prices for the whole simulation are known from the start (perfect foresight), so it gives an upper reference rather than a realistic operation.

## Roadmap

powersim aims to simulate a possible *real* operation of a *real* asset. Planned work:

- More generation assets.
- Better parametrization of the assets, including the usage restrictions typically imposed by manufacturers.
- Other European electricity markets.
- Market price forecasting algorithms.
- Operation algorithms that do not rely on perfect foresight.

## Requirements

- Python 3.12 or newer
- [Pyomo](https://www.pyomo.org/) and [pandas](https://pandas.pydata.org/)
- A solver supported by Pyomo (HiGHS is the default)
- An ESIOS token to download market data (<https://www.esios.ree.es/es/token>), passed to `get_info` or set in the `ESIOS_API_KEY` environment variable

## Installation

powersim is not published on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/RiverAndres/powersim.git
```

Or, for development, from a local clone:

```bash
git clone https://github.com/RiverAndres/powersim.git
cd powersim
pip install -e ".[dev]"
pytest
```

## Quick start

```python
from powersim import System, Battery, DayAhead, PerfectOptimizer

# 1. Describe the system
system = System(capacity_buy=50.0, capacity_sell=50.0, efficiency=0.95)  # MW, MW, -
system.add_module(Battery(capacity=100, rte=0.85, c_rate=0.5, name="bat001"))
# Photovoltaic plants are added the same way with system.add_module(...)

# 2. Get the market data
day_ahead = DayAhead().get_info(
    start_date="2025-01-01",
    end_date="2025-01-31T23:59",
    esios_token="YOUR_ESIOS_TOKEN",  # or set the ESIOS_API_KEY environment variable
)

# 3. Create the optimizer (your system and markets are copied, not modified)
optimizer = PerfectOptimizer(system, [day_ahead], solver_name="highs")

# 4. Build and solve the model, then inspect the results
optimizer.solve()
results = optimizer.results  # SimulationResult

print(results.operation_timeseries)  # time series of the whole operation
```

To plot or export the results, save them as a run and open it in the dashboard (below).

`add_module` returns the system, so calls can be chained.

## Saving and viewing runs

A simulation can be saved as a **run**: a self-contained folder with everything needed to inspect
or reproduce it.

```python
run = optimizer.results.to_run(label="BESS 50 MW / 2 h", tags=["day-ahead"])
run.save()  # -> runs/<date>_<label>_<id>/ (never overwrites a previous run)
```

```
runs/2026-11-06T15-30-00_bess-50-mw-2-h_a1b2c3/
  manifest.json        id, date, label, tags, powersim version and git commit
  inputs.json          system, modules, markets, period and optimizer parameters
  solver.json          status, objective, solve time, model size
  kpis.json            revenues (total and per market), energies, equivalent cycles...
  timeseries.parquet   operation, long format (time, variable, value)
  market_data.parquet  market input data used (time, market, dataset, value)
  derived/             post-solve data: indicators.json + indicators__<table>.parquet
```

Saved runs can be loaded and listed:

```python
from powersim import SimulationRun, list_runs

catalog = list_runs("runs")  # one row per run, with its KPIs
run = SimulationRun.load(catalog.loc[0, "path"])
run.timeseries_wide()  # one column per variable
```

### Derived indicators (post-solve)

After saving, `run.save()` computes **derived indicators** from the run files only (TBn spread
capture, realized spread, value per cycle, revenue concentration, grid connection use, aFRR
commitment, PV capture rate, price ≤ 0 exposure, battery usage...) and stores them in
`derived/`. They can be added or refreshed for runs saved earlier, without re-simulating:

```python
from powersim import update_runs, load_derived

update_runs("runs")  # only runs missing or outdated
load_derived(run.path, "indicators").kpis["spread"]  # {"tbn_capture": 0.97, ...}
```

```bash
powersim-post-solve --runs runs [--force]
```

Custom post-solve tasks can be registered with `powersim.runs.register(PostSolveTask(...))`.

### Dashboard

The results of saved runs can be viewed in a local [Dash](https://dash.plotly.com/) app. It only
reads the runs folder; it never runs simulations.

1. Install the optional `dashboard` extra:

   ```bash
   pip install "powersim[dashboard] @ git+https://github.com/RiverAndres/powersim.git"
   # or, from a local clone:
   pip install -e ".[dashboard]"
   ```

2. Start it, pointing to the folder where the runs were saved (`runs` by default):

   ```bash
   powersim-dashboard --runs runs
   ```

3. Open http://127.0.0.1:8050 in a browser and pick a run in the right-hand panel. Runs saved
   while the app is open appear after pressing **Refresh**.

Options: `--port` (default 8050), `--host` (default 127.0.0.1, local only), `--debug` (Dash
debug mode with auto-reload), `--info` (text of the header) and `--about` (Markdown text at the
bottom of the left panel). Stop it with `Ctrl+C`.

## Core concepts

### System

`System(capacity_buy, capacity_sell, efficiency)`

| Parameter | Description |
|---|---|
| `capacity_buy` | Access capacity to buy from the grid, at the meter (MW) |
| `capacity_sell` | Access capacity to sell to the grid, at the meter (MW) |
| `efficiency` | Efficiency between the meter and the modules (transformer, cells), applied when exporting and when importing, in (0, 1] |

Modules are added with `system.add_module(module)`. Batteries are stored in `system.batteries` and photovoltaic plants in `system.generators`. For now a system holds **one battery** at most (adding a second one raises `ValueError`; model a larger storage as one battery with the total capacity and power) and any number of photovoltaic plants.

### Battery

| Parameter | Description |
|---|---|
| `capacity` | Total energy that can be stored (MWh) |
| `rte` | Round-trip efficiency (charge and discharge) |
| `c_rate` | Inverse of hours of storage: max power output (of the battery, not of the interconnection) over capacity |
| `dod` | Depth of discharge, as a fraction (default `1`) |
| `soc_max` | Maximum state of charge, as a fraction (default `1`) |
| `soc_initial` | Initial state of charge (default `0`) |
| `max_cycles_day` | Maximum number of cycles per day |
| `max_cycles_day_monthly_avg` | Maximum cycles per day, monthly average. Prorated: the budget of a month is the limit × the days simulated in it |
| `max_cycles_day_yearly_avg` | Maximum cycles per day, yearly average. Prorated: the budget of a year is the limit × the days simulated in it |
| `rsoc` | Allowed range for the average SOC during rest periods, computed monthly or yearly |
| `resting_period` | Minimum rest period (hours) between charging and discharging periods |
| `min_power_output` | Minimum power (MW) while charging or discharging. Only applied, and then mandatory, with `rsoc`; default 5 % of the battery power |
| `name` | Battery name (generated from its parameters if omitted) |

The maximum power output is derived as `capacity * c_rate`.

Parameters are checked when the battery is created: impossible values (negative capacity, fractions outside 0-1...) and incoherent SOC settings (`soc_initial` outside `[1 - dod, soc_max]`, an empty SOC range, an `rsoc` range outside it) raise `ValueError`. Cycle limits out of order (daily ≥ monthly average ≥ yearly average) and `min_power_output` without `rsoc` give a warning.

### Photovoltaic

A simple model on purpose: for a real plant or a more precise estimate, give your own
production curve.

```python
from powersim import Photovoltaic

# Looked up in PVGIS (cached on disk): a synthetic P50-type year at the location
pv = Photovoltaic(
    peak_power=6, nominal_power=5, latitude=37.4, longitude=-5.99, tracker="single_N_S"
).get_production()
pv.equivalent_hours  # annual energy / peak power (MWh/MWp)

# Your own curve (MW, >= 0)
pv = Photovoltaic.from_profile(production, peak_power=6, nominal_power=5, name="pv001")
```

| Parameter | Description |
|---|---|
| `peak_power` | Peak power of the modules (MWp, DC) |
| `nominal_power` | Nominal power of the inverters (MW, AC); the production never exceeds it. Default: `peak_power` |
| `latitude`, `longitude` | Location in degrees, needed by `get_production()` |
| `tracker` | `None` (fixed, facing south at the PVGIS optimum tilt, default), `"single_N_S"` (single horizontal north-south axis) or `"dual"` (two axes) |
| `name` | Plant name (generated from its parameters if omitted) |

- `get_production()`: irradiance on the panel plane of every PVGIS-SARAH3 year (PVGIS gives one
  instantaneous value per hour, interpolated to every quarter-hour so sunrise and sunset ramp
  smoothly), averaged quarter-hour by quarter-hour into one typical year, times
  `peak_power / 1000` and a performance factor per tracker type, limited to `nominal_power`,
  and 0 while the sun is less than 5° above the horizon.
- `Photovoltaic.from_profile(profile, peak_power, nominal_power=None, name=None)`: a Series (or a
  one-column / `power` column DataFrame) of at most **one year**, hourly, half-hourly or
  quarter-hourly. Dates without time zone are **CET** (UTC+1 all year, no daylight saving: the
  default of PVsyst exports). Repeated timestamps give a warning and keep their first value;
  without time zone, up to one missing hour (an export in local time with daylight saving) is
  interpolated with a warning. Values without dates must be a whole year (8760 / 8784 hourly or
  35040 / 35136 quarter-hourly values) starting on 1 January 00:00 CET. Negative or missing values raise; values above `nominal_power` are clipped with a
  warning. Your data is not modified.
- A **whole year** is the typical year of every simulated year, whatever its own year: it is
  laid by calendar date and time (in UTC, so the daylight saving changes do not shift it), and
  29 February takes the values of 28 February when the profile year is not a leap year. A
  **shorter** profile must cover the simulated period.

### Markets

A market (`Market`) holds the datasets needed to model it. `get_info` downloads them from ESIOS and returns the market itself:

```python
market.get_info(start_date, end_date, *, esios_token=None, use_cache=True, client=None)
```

- `start_date` / `end_date` (both inclusive): `str` (ISO 8601 or `"2025/01/01T00:00:00Z"`), `datetime`, `date` or `pd.Timestamp`. Dates **without a time zone are Madrid time**; add `Z` to mean UTC.
- `esios_token`: your ESIOS token. If omitted, the `ESIOS_API_KEY` environment variable is used.
- `use_cache` (default `True`): downloaded data is kept on disk by `esios_request` and reused. Months that are already over are never downloaded again, so data that ESIOS publishes or corrects later is not picked up until you call `esios_request.clear_cache()`.
- `client`: an `esios_request.EsiosClient` to reuse when downloading several markets (`esios_token` and `use_cache` are then ignored):

```python
from esios_request import EsiosClient

with EsiosClient(use_cache=True) as client:
    markets = [
        m.get_info("2025-01-01", "2025-12-31T23:59", client=client) for m in (DayAhead(), AFRR())
    ]
```

Each dataset is a DataFrame indexed by time (UTC) with a `value` column and one row per instant. Prices are the ones of the Spanish zone. If ESIOS returns no data for a dataset, or several values per instant, `get_info` raises `MarketDataError` instead of continuing with unusable data. Before 2024-11-19 23:00 UTC the aFRR band had a single price, which `AFRR` uses for both directions.

#### Intraday markets

`IntraDay01(max_sell=None, max_buy=None)` (and `IntraDay02`, `IntraDay03`):

| Parameter | Description |
|---|---|
| `max_sell` / `max_buy` | Optional cap on the power sold / bought in that market in every period (MW). Only applied when given; otherwise the market liquidity and the plant limits apply |

#### Reserve markets (aFRR, mFRR)

`AFRR(max_up=None, max_down=None, act=None, seed=42, hours_up=1.5, hours_down=1.5)` and `MFRR(max_up, max_down, act, seed)` take these parameters:

| Parameter | Description |
|---|---|
| `max_up` / `max_down` | Cap on the band (aFRR) or offer (mFRR) in each direction (MW), e.g. the reserve enabled for the plant |
| `act` | How the activations are computed before optimizing: `None` (no activation), `"bin_prop"`, `"bin_max"` or `"rand"` (see below) |
| `seed` | Seed of the random draws (default `42`): the same simulation always draws the same activations. `None` draws differently every time |
| `hours_up` / `hours_down` | aFRR only. Hours the band must be deliverable if fully activated (default `1.5`; `0` or `None` disables it). Batteries must keep that energy on top of what they already sold or bought in the energy markets; a generator (PV) can back, in every quarter of those hours, down band up to what it produces and up band up to what it curtails |

The activation probability in a period is the system activated energy over the reference volume × the period length (band for aFRR, reserve requirement for mFRR). With `"bin_prop"` the share of the offer activated is that probability when the draw activates it; with `"bin_max"` it is 1. With `"rand"` the share is uniform in [0, 1) in every period where the system was activated in that direction. Only one direction is activated per period. aFRR pays the band (€/MW per period) and the activated energy; mFRR only the activated energy (from 2024-12-09 23:00 UTC at the single MARI price).

The model always works on quarter-hour periods: hourly data is converted (prices and powers repeated, energies spread over the four quarters) and quarter-hours a market does not publish count as 0 (counted in the presetup report, see `print_presetup` below).

### Optimizers

An optimizer receives a system and a **list of markets** and builds the optimization model on top of them.

```python
optimizer = PerfectOptimizer(system, markets, solver_name="highs", precision=1)
optimizer.solve(solver_options=None, tee=True, print_presetup=False)
```

- `precision`: relative optimality gap in % (`mip_rel_gap`), default 1 %.
- `solver_options`: HiGHS options that override the defaults (`{"parallel": "off", "threads": 12, "mip_heuristic_effort": 0.5}` plus the gap; `"parallel": "on"` makes HiGHS use its parallel dual simplex for LPs, which can get stuck near the optimum on large models), e.g. `{"threads": 4, "time_limit": 1800}`. They are stored in the run. With `time_limit`, if the limit is reached the best solution found is used, with a warning that gives its gap.
- `tee`: print the solver log; turn it off when running several simulations at once.
- `print_presetup` (default off): print what was done to the inputs before building the model, in three blocks: **System** (grid connection, plant sell / buy limits at the meter, one line per module), **Markets** (resolution of each dataset, how it was converted to 15 min and the quarter-hours not published, set to 0) and **Other** (model index). It is always kept in `optimizer.presetup_report` (not stored in the run).

The solver metadata of the run (`solver.json`) includes the model build time, the solve time, the best bound and the final gap.

To use all the CPU, run several simulations at the same time in separate processes (for example with `concurrent.futures.ProcessPoolExecutor`), each one with fewer threads (`solver_options={"threads": 4}`). The limit is usually memory: a full year with all markets can take several GB per simulation.

## Architecture and extending the library

The library separates **what is being studied** from **how it is optimized**:

- **Domain classes**: `System`, `Battery`, `Photovoltaic`, `Market` (and `DayAhead`...). They describe assets and markets and know nothing about optimization.
- **Optimization classes**: `Milp_System`, `Milp_Battery`, `Milp_DayAhead`... They *inherit* from the domain classes and add what the algorithm needs (Pyomo components, constraints, results).

Each optimizer converts the objects it receives into its own optimization classes. The conversion copies the full state (data and parameters) into an instance of the child class, so the original objects are never modified. It is implemented once in the parent classes:

| Object | Conversion method | Child class declared in |
|---|---|---|
| System | `from_system` | the optimizer (`system_class`) |
| Module (battery, PV) | `from_module` | the child system (`module_map`) |
| Market | `from_market` | the optimizer (`market_map`) |

### Adding a new optimizer

Subclass `Optimizer` (`powersim.optimizers.optimizer`), declare which classes it uses, and add its own parameters if it needs any. This is how `PerfectOptimizer` does it (`powersim/optimizers/milp_optimizer/milp_model.py`):

```python
class PerfectOptimizer(Optimizer):
    system_class = Milp_System
    market_map = {
        DayAhead: Milp_DayAhead,
        IntraDay01: Milp_IntraDay01,
        # ...
        AFRR: Milp_AFRR,
    }

    def __init__(self, system, markets, *, solver_name="highs", precision=1):
        super().__init__(system, markets)  # converts (copies) the system and the markets
        self.solver_name = solver_name
        self.precision = precision
```

A new optimizer follows the same pattern with its own child classes (its system class with a `module_map`, and one child class per supported market) and its own `solve()`.

If a market has no entry in `market_map`, the optimizer raises a `TypeError` that names the missing market.

### Adding a new market or asset

1. Create the domain class (a subclass of `Market`, or a new module type).
2. Create the child class of each optimizer that should support it, with the model components.
3. Register it in that optimizer's `market_map` (or in the child system's `module_map`).

## License

powersim is released under the [MIT License](LICENSE).
