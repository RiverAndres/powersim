# Roadmap (short to medium term)

Set by the user on 2026-11-08. Not in the README on purpose. Work in this order:

1. **Dashboard**: improve the current Dash dashboard until it is decent
   (`.claude/dashboard/*.md`, `dashboard-builder` agent).
2. **Simulators and data**: pending optimizer work (`.claude/TODO.md`) and the user's own
   `esios_request` library (done 2026-11-11: powersim uses `EsiosClient` from v1.4.0, which
   fixed the cache). Status on 2026-11-13 (details in `CLAUDE.md` "Known state"):

   Done:
   - Batteries: `resting_period` (only between charging and discharging), `rsoc` with a
     mandatory minimum power, bug fixes (`soc_min`, `rsoc[:2]`, mode names), parameter checks
     in the constructors (impossible values and empty / unreachable SOC ranges fail; cycle
     limits out of order and `min_power_output` without `rsoc` warn).
   - Markets: `MFRR` (download with numeric ids, MARI switch, `Milp_MFRR`), `rand`
     activation, activation probability with `dt` and clipped to [0, 1], reproducible draws
     (`seed`, default 42), intraday liquidity with `dt`, aFRR band settlement without `dt`
     confirmed (P.O. 14.4), band per provider allowed to cross zero (P.O. 7.2).
   - Model: reserve limits shared by aFRR and mFRR, meter-side grid connection with the
     system efficiency both ways, plant power limits, cumulative market position in a fixed
     clearing order, free PV curtailment split into forced and voluntary.
   - Presetup (`PerfectOptimizer._presetup()` + `presetup.py`): always quarter-hourly, datasets
     converted by kind, range = union of datasets, unpublished quarter-hours = 0 (counted in
     the presetup report).
   - Runs: `SCHEMA_VERSION` 6 (6: PV inverter clipping `P_clipping`, 2026-11-30),
     indicators task version 8; 2025 batch of 12 cases
     (`batch-2026-11-13`).

   Pending:
   - **Keep restricting aFRR for more realistic results** (user, 2026-11-13). Done
     2026-11-14: guarantee hours (`hours_up` / `hours_down`, default 1.5 h; batteries on their
     SOC trajectory, generators per period). Closed 2026-11-25: no band-in-rest-mode rule and
     no mFRR guarantee (user: not needed for an LP / MILP benchmark).
   - Presetup: report of what it adjusted done 2026-11-25 (optional print of `solve()` only);
     grid-access and partial-year warnings (partial year: postponed by the user).
   - Cycles: same definition in the model and the dashboard (done 2026-11-19, runs store
     `cycles_<battery>`).
   - Dashboard: show forced vs voluntary curtailment: done 2026-11-25 in Visualization
     (Energy flows Sankey nodes, stacked generation row of the operation detail).
   - Not in this phase (user, 2026-11-25): check of simultaneous charge and
     discharge (the Developer tab was removed on 2026-12-11) (the run stores netted flows per battery), warm start from the LP relaxation
     (M6). `dc_ac_ratio` stays PV peak / capacity_sell for now.
   - Simultaneous buy and sell inside one market (postponed by the user).
   - mFRR aliases in `esios_request` (user), then drop `MFRR.indicator_ids`.
3. **Tests**: improve coverage and fixtures (real data snapshots under `tests/data/`).

   **Milestone: first release, probably `0.2.0`** (user decision, 2026-11-13;
   `pyproject.toml` already declares `0.1.0` for the current state). It is made when
   1-3 are done and before the structural change of phase 4. After the release the repository
   becomes **private** and development continues there. Scope (user, 2026-12-11): one battery
   per system (`System.add_module` rejects a second one); several batteries come later.
4. **Scale**: more optimizers (beyond the perfect-foresight benchmark) and future-price
   estimation strategies. Together with the current structure this is the basic skeleton of the
   whole application. Detailed plan in "Phase 4 plan" below.
5. **UI again**: iterate the UI, add client-side analysis tools, keep iterating to debug.

**Current work (2026-11-13): the steps before phase 4 (1-3).** The structure described in the
phase 4 plan is **not** to be implemented, not even partially, until that phase starts: no
`forecasting` / `simulation` packages, no optimizer split, no run schema change for it. Until
then the plan is only context for decisions (avoid choices that would block it).

Only after 1-5 (minimum viable product) the user will decide how to go web:

- Phase 1: private Dash deploy (Docker + gunicorn + HTTPS + auth proxy).
- Phase 2: product, typical **SaaS** (companies, users, per-company runs; FastAPI, job queue for
  simulations, PostgreSQL catalog, object storage + DuckDB for Parquet).
- Phase 3: separate React/Next.js frontend, only if needed.

Do not push deployment/infra work before that. When touching related code, prefer low-cost
choices that ease the SaaS move and propose them (run ids instead of filesystem paths in the
dashboard, a `RunStore` abstraction, config via env vars, dashboard reading `derived/`, no
assumption that every run belongs to everyone).

## Phase 4 plan: price estimators, simulation loop and settlement

Designed with the user on 2026-11-12 / 13 (design only, nothing implemented; starts after the
first release). Items marked *(Claude's proposal)* were not explicitly confirmed by the user:
review them with the user when the phase starts.

**Why.** In a real operation prices are forecast first and the plan is then adjusted as market
information arrives. A MILP is a good approach once there are estimated prices; the later
adjustments to real changes are the job of additional optimizers. The skeleton exists except
for price forecasting, which the user wants structured like the optimizers: interchangeable
"estimators".

### Current structure (single pass)

```
 DATA                               DOMAIN
+------------------+   get_info    +--------------------------+
| ESIOS            |-------------->| Markets (real prices)    |
| (esios_request)  |               | DayAhead, IntraDay, AFRR |
+------------------+               +------------+-------------+
+------------------+               +------------+-------------+
| PVGIS            |-------------->| System                   |
+------------------+               | Battery, Photovoltaic    |
                                   +------------+-------------+
                                                | deep copy
                                                v
                         +-------------------------------------+
                         | PerfectOptimizer                    |
                         |  Milp_System + Milp_<Market>        |
                         |  _model_setup -> objective -> _solve|
                         |  (one MILP, whole period)           |
                         +------------------+------------------+
                                            v
                         +-------------------------------------+
                         | SimulationResult                    |
                         |  schedule + revenues (same prices)  |
                         +------------------+------------------+
                                            | to_run() / save()
                                            v
                         +-------------------------------------+
                         | Run (JSON + Parquet)                |
                         |  + post-solve -> derived/           |
                         +------------------+------------------+
                                            v
                                Dashboard (only reads runs)
```

Linear and single pass: markets hold real prices, the optimizer solves one MILP for the whole
period knowing every price in advance, and schedule and revenues come from the same model and
the same prices (planned = earned). That is why the result is a theoretical ceiling (benchmark).

### Target structure (estimators + simulation loop + settlement)

```
 DATA                            DOMAIN
+----------------+  get_info    +-----------------------------+
| ESIOS / PVGIS  |------------->| System + Markets            |
| User curve     |              | (real history or curve)     |
+----------------+              +------+---------------+------+
                                       |               |
                     earlier history   |               |
                                       v               |
            +---------------------------------+        |
            | 0. TRAIN (optional)             |        |
            |    Estimator.fit(history)       |        |
            |    - do not train               |        |
            |    - train before the loop      |        |
            |    - use an already trained one |        |
            +----------------+----------------+        |
                             | estimator ready         |
                             v                         v
+------------------------------------------------------------------+
| Simulation (loop, one step per decision instant)                 |
|                                                                  |
|   +----------------------------------------------------+         |
|   | 1. ESTIMATE  predict(issue_time, horizon)          |<--(B)-- |
|   |    -> Markets with estimated prices                |<--(D)-- |
|   +-------------------------+--------------------------+<--(E)-- |
|                             v                                    |
|   +----------------------------------------------------+         |
|   | 2. OPTIMIZE  solve(window, state, commitments)     |<--(A)-- |
|   +-------------------------+--------------------------+         |
|                             v                                    |
|   +----------------------------------------------------+         |
|   | 3. COMMIT the first block of the plan              |         |
|   +-------------------------+--------------------------+         |
|                             v                                    |
|   +----------------------------------------------------+         |
|   | 4. EXECUTE with what really happens                |--(C)--> |
|   |    (real PV, real activations, cleared prices)     |   new   |
|   +-------------------------+--------------------------+  state  |
|                             |                                    |
|          advance one step --+  and go back to 1                  |
+--------------------------------+---------------------------------+
                                 | full schedule
                                 v
              +----------------------------------------+
              | settle(schedule, settlement curve)     |
              +--------------------+-------------------+
                                   v
              +----------------------------------------+
              | Run + post-solve (error, revenues)     |
              +--------------------+-------------------+
                                   v
                       Dashboard --(F)--> the user adjusts
                                          estimator / optimizer
                                          and runs again
```

- The optimizer of the current structure **is box 2** (user's reading, confirmed): the same MILP
  engine with more options (time window, initial state, committed positions). With the defaults
  (whole period, battery initial state, nothing committed) it behaves as today.
- Data and domain stay the same, except the new `Market` metadata (see "Preparation").

### Uses: one library in layers (user decision, not separate tools)

```
+--------------------------------------------------------------+
| 3. Simulation: loop + settle (settlement)                    |
+-------------------------------+------------------------------+
| 2a. Optimizers                | 2b. Estimators               |
|     one solve, with whatever  |     return Markets with      |
|     prices they receive       |     estimated prices         |
+-------------------------------+------------------------------+
| 1. Domain: System, Markets            Data: ESIOS, PVGIS     |
+--------------------------------------------------------------+
        every layer writes the same Run -> Dashboard
```

Each layer is usable on its own; the loop is never mandatory. It must serve both simulations
that can be settled with real prices and fully estimated / long-term ones (user requirement):

| Use | Layers | How |
|---|---|---|
| Theoretical study (today's) | 1 + 2a | `PerfectOptimizer(system, markets).solve()`, as today |
| Forward / long term | 1 + 2a + 2b (+ 3) | `CurveEstimator` or other; settled with an estimated curve |
| Backtest (past dates) | 1 + 2a + 2b + 3 | loop with any estimator / optimizer; settled with real prices |

- The theoretical study is also the loop with `PerfectEstimator`, one step and the full horizon:
  it must give the same result as the direct call (test that the loop alters nothing), and it
  stays the benchmark every estimator + optimizer pair is measured against.
- Splitting into packages was discarded: domain, optimizers, run format and dashboard are
  shared, and the theoretical vs backtest comparison would be lost. Only heavy ML estimators
  may go to an optional extra, like the dashboard.
- **No `cook_book` recipes** (user decision, 2026-11-13): the old package was removed as
  obsolete (it built long-term studies by hand, shifting indices and injecting 2026-2055
  curves). Do not add recipes unless the user asks.
- The kind of simulation (theoretical, backtest, forward) is stored in the run manifest so the
  dashboard can pick its views (e.g. forecast error only makes sense in a backtest).

### Pieces

1. **Estimators** (`powersim/forecasting/`), structured like the optimizers: a base `Estimator`
   and interchangeable children.
   - `fit(market, until)` and `predict(market, issue_time, start, end) -> Market`: returns a
     **copy of the market, same class, with forecast datasets**. `Milp_*` classes only read
     `self.datasets`, so optimizers do not know whether a price is real or estimated.
   - The user's objects are never modified. `issue_time` is mandatory: only data known at that
     instant may be used (test: changing later data must not change the prediction).
   - First estimators: `PerfectEstimator` (real prices: today's behaviour, the benchmark),
     `NaiveEstimator` (persistence D-1 / D-7), `ProfileEstimator` (mean by hour and day type),
     `CurveEstimator` (price curve supplied by the user; covers the long-term case).
     Statistical / ML models later, in an optional extra.
   - **Training is optional and decided per estimator and per run** (user requirement): each
     estimator declares whether it needs `fit` (Perfect / Curve: no; Naive: no, it only looks at
     recent history; Profile: yes, light; statistical / ML: yes). The user chooses: do not
     train, train on a history window before the simulation start, or pass an already trained
     estimator (avoids repeating an expensive training and lets optimizers be compared with the
     same estimator); and whether it is refitted during the loop (never / every N steps).
2. **Simulation loop** (`powersim/simulation/`, `Simulation(system, markets, estimator,
   optimizer_cls, step, horizon)`): the four steps of the diagram. Step 4 separates what is
   decided from what ends up happening.
   - Name: `Simulation` *(Claude's proposal)*, not `Backtest`: a backtest is one configuration of
     it (past dates settled with real prices), like the theoretical and forward cases, and it
     matches `SimulationResult` / `SimulationRun`. `RollingSimulation` was discarded (the
     theoretical case is a single step).
   - Feedbacks (the user asked for them in the diagram; the list is *Claude's proposal*):
     - **(A) State**: SOC, cycles used and committed positions of one step are the starting
       point of the next.
     - **(B) Information**: data published up to the new `issue_time` (cleared prices,
       activations) joins the history the estimator may use.
     - **(C) Realized vs planned**: the state advances with what really happened (real PV
       output, real activations), not with what was predicted; the gap is what the next step
       must correct.
     - **(D) Refit**: optional retraining (never / every N steps) with the history grown by (B).
     - **(E) Forecast error**: optional; the estimator receives its past errors (bias
       correction).
     - **(F) Outer loop**: outside the simulation; with the run indicators the user changes
       estimator, optimizer or parameters and simulates again.
     - In a forward study there is no real data: (B) and (C) are fed by the chosen settlement
       curve. In the theoretical study none acts (single step).
3. **Settlement** (`settle(schedule, settlement_markets)`, outside the MILP): the schedule
   decided with estimated prices is valued with the **price curve chosen by the user, real or
   estimated** (user decision). Backtests normally settle with real prices; forward studies with
   an estimated curve, possibly different from the one used to decide (measures what is lost if
   the price departs from the estimate). Imbalance prices are not modelled at first: the
   schedule is required to be executable instead *(Claude's proposal)*.

### Preparation in the current library (part of phase 4, not before)

- `Market`: declare which datasets are uncertain (prices, aFRR activations) and when they become
  known (gate closure / publication); a method to slice or replace datasets returning a copy.
- Optimizers: split the MILP engine (`MilpOptimizer`, any prices) from `PerfectOptimizer` (same
  engine with real prices).
- `Optimizer` base contract: `solve()` over a time window, with an initial state (SOC, cycles
  already used) and positions already committed in earlier markets (e.g. day-ahead fixed when
  optimizing intraday).
- Runs: store decision prices and settlement prices in `market_data`, and the estimator with its
  parameters and the kind of simulation in the manifest (bump `SCHEMA_VERSION`).
- Post-solve: new task with forecast error (MAE, bias, spread error) and planned vs settled vs
  perfect-foresight revenue (the "TBn capture %" discarded in the dashboard becomes meaningful).

Already needed by phases 2-3, so done **before** the release: the xfail bugs (among them
`PerfectOptimizer` forwarding `**kwargs`) and the presetup stage with datasets aligned to one
index and resolution (`TODO.md`); estimators need regular series.

### Order inside phase 4

1. `Market` metadata; `MilpOptimizer` split and `Optimizer` contract (window, initial state,
   commitments).
2. `Estimator` with `PerfectEstimator`, `NaiveEstimator`, `CurveEstimator`; `settle`.
3. `Simulation` with rolling horizon and feedbacks (A)-(C); run schema and post-solve changes.
4. Training options, refit (D) and error feedback (E); better estimators.
5. Non-MILP optimizers (rules, intraday adjustment).

Out of scope for now: probabilistic forecasts (scenarios) and stochastic optimization; the
interface leaves room for a later `scenarios(n)`.
