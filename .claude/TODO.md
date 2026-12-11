# TODO

Pending work that was analysed but deliberately postponed. Known bugs with a reproducing test
are tracked as `xfail(strict=True)` tests in `tests/`, not here.

## Simulation: "presetup" stage (user idea, 2026-11-09; renamed 2026-11-13)

**Idea.** Most errors seen in the saved runs are not about the engine or its constraints (those
follow internal or regulatory criteria). They come from inputs that do not make sense together.
A presetup step (function or class) that runs before the simulation would fix most of them.
It would have two moments:
1. **Before building the model**: on the domain objects (system, modules, markets, data).
2. **Before or after the solver's initial declarations**: on the built model (Params / bounds),
   before solving.

Like the optimizer, it works on the converted copies, so **the user's objects are never
modified**. Every adjustment or rejection is reported (log / list stored in the run), never
silent, so it can be shown what presetup changed (the Developer tab meant for it was
removed on 2026-12-11).

**Status (2026-11-13).** Reusable functions in `powersim/optimizers/presetup.py`, composed by
`PerfectOptimizer._presetup()` at the start of `solve()` (a second stage on the built model is
not needed for now). Done: dataset alignment (always 15 min, unpublished quarter-hours = 0 with
a warning), PV aligned to the model index, plant power limits (`PowerLimits`, used for the
cumulative market position, the import limit and the reserve unit limits), fixed market
clearing order. Module parameter coherence is done in the constructors instead (`Battery`,
`System`, `Photovoltaic`: impossible values and empty / unreachable SOC ranges raise; cycle
limits out of order and `min_power_output` without `rsoc` warn). Reserve caps against the plant
are model constraints (`_add_reserve_limits`); MFRR downloads work. Decided by the user:
`capacity_buy = 0` leaving markets unusable is consistent, no warning; partial-year warning
postponed. Report done (2026-11-25): `PresetupReport` (`presetup_report()`), only printed by
`solve(print_presetup=True)` (default off). It replaced the warning of unpublished
quarter-hours (only counts per dataset, no dates; user). Tried and discarded by the user the
same day: storing it in the run (`presetup.json`, schema 6) and Sandbox KPIs. PV
construction warnings (clipping, repeated timestamps) are not in it (user: fine for now).

**Candidates** (from the limit-case runs and the known bugs):
- **Reserve market caps against the plant.** Limit `max_up` / `max_down` to what the assets can
  back: battery power + PV peak for up, battery power (+ PV output) for down. For a plant
  without assets, drop the reserve market or reject it. Evidence: the "None" run earns 451 k€
  of band with nothing behind it (see the aFRR section below). This complements the
  per-period constraint proposed there: presetup removes the obvious cases, the constraint
  handles the hourly PV availability.
- **Grid access vs markets.** `capacity_buy = 0` disables buying, grid charging and downward
  bands that need import. Warn when a market cannot be used at all.
- **Modules vs access.** Battery power above the access, or a PV peak far above it: warn (it is
  a sizing choice, not an error).
- **Market data coherence.** All datasets on the same index and resolution, no gaps; activation
  shares (`e_act_*`) within 0-1; reject markets that cannot be downloaded yet (`MFRR`) with a clear
  message instead of failing inside the model.
- **Module parameters.** Consistent and actually used: `rsoc` bounds, `dod`, `soc_initial`
  within the usable range, `max_cycles_day` > 0 (several are xfail bugs today).
- **Period.** The cycle budget is computed per calendar year; warn when the run covers a
  partial year (see `max_cycles_day` below).

**Open questions:**
- Where does it live? Decided: reusable functions in `powersim/optimizers/presetup.py`, composed
  by each optimizer in its own internal method (`PerfectOptimizer._presetup()`, called first in
  `solve()`), since not every optimizer needs the same presetup; a second stage after
  `_model_setup()` is not needed for now.
- Adjust or reject? Proposal: adjust and report when the intent is clear (cap a band), reject
  when it is not (incomplete market).
- Does the presetup report go into the run? No for now (user, 2026-11-25): only the optional
  print.

## Optimizers: review `PerfectOptimizer` constraints

`PerfectOptimizer` is likely under-constrained: it can reach solutions that are physically
feasible period by period but not admissible in the market. To be revisited as a whole when
working on the optimizers in detail.

### aFRR band limited by unit capability (done 2026-11-13)

Solved by `PerfectOptimizer._add_reserve_limits` (aFRR band + mFRR offer limited by the grid and
by the plant power limits of the presetup) and the cumulative market position limits. The plant
without assets now earns 0 (2025 batch). Band crossing zero (e.g. 10 MW down while selling 5) is
kept on purpose: band is assigned per provider (P.O. 7.2); the enabled reserve is `max_up` /
`max_down` of the market.

### aFRR band guarantee: more realistic reserve results (closed 2026-11-25)

**Done 2026-11-14: energy / sustained power.** `AFRR(hours_up, hours_down)` (default
1.5 h): batteries keep the band energy on top of their program (SOC trajectory in the
window), generators back per period what they produce / curtail (see `CLAUDE.md`).
**Closed (user, 2026-11-25): nothing else will be implemented.** Neither the battery **mode**
part (A below: no band in rest mode or inside the resting window) nor the same guarantee for
**mFRR** (its offer is only limited in power: the full offer is not backed by energy, only the
activated share goes through the SOC; offers would be somewhat lower with it, accepted as is for
an LP / MILP benchmark). The proposal below is kept only as context.

**Problem (user, 2026-11-13).** With perfect foresight of the activations the model offers band
in periods it knows will not be activated, even when the battery could not deliver it: in rest
mode, inside a `resting_period` window (delivering it would need a direction change), or without
the energy (SOC) to sustain it. The 2025 batch earns 60-88 % of the revenue from aFRR.

**Proposal** (rule: the band offered must be deliverable if fully activated, whether or not it
is activated), per battery `b` and period `t`:

```
# A. compatible with the battery mode (needs the mode binaries charge / discharge / rest)
Band_up_b[t]   <= P_charge_b[t]    + Pmax_b * discharge_b[t]
Band_down_b[t] <= P_discharge_b[t] + Pmax_b * charge_b[t]
# B. energy to sustain the full band during the period (linear)
(P_discharge_b[t] + Band_up_b[t]) * dt / sqrt(rte) <= (SOC_b[t-1] - SOC_min_b) * Cap_b
(P_charge_b[t] + Band_down_b[t]) * dt * sqrt(rte)  <= (SOC_max_b - SOC_b[t-1]) * Cap_b
# C. split the system band per battery (sum_b = reserve of aFRR + mFRR); PV backs down band by
#    curtailing, up band only with the PV curtailed in that period
```

A in rest mode gives 0 band; the existing `resting_period` constraints then forbid band that
would need a direction change. Open questions: A only when the battery already has mode binaries
(cycle limits, `rsoc`, `resting_period`) and B always?; include mFRR (same problem). B replaces
the current rule "do not reserve energy for activations" in `CLAUDE.md`: update it then.

**First step when implementing:** a test with a battery in rest mode and an aFRR market with no
activation that shows band offered today.

### `max_cycles_day` exceeded in long runs (low priority)

Found by the dashboard "Daily cycle limit" check (2026-11-08):
- `y2_0001 - bess_pv - DA` (real data, 701 d, limit 1.5/day): 65 days above, max 1.87/day.
- Synthetic "PV 30 MW + BESS 20 MW / 2 h - DA + aFRR - 2 years": 30 days above, max 1.66/day.

The dashboard defines daily cycles as daily discharged energy / total battery capacity
(`daily_cycles` in `powersim/dashboard/tabs/overview_data.py`). Either the model counts cycles
differently (charged energy, RTE, SOC-based, a window not aligned to calendar days in UTC...)
or the `max_cycles_day` constraint does not bind as intended.

**Finding (2026-11-13, code read only, not checked against the saved runs):** the definitions
differ. `Milp_Battery` counts cycles from the SOC change between periods
(`cycles[t] >= |SOC[t] - SOC[t-1]| / 2`, `milp_modules.py`): half of the SOC moved when charging
plus half when discharging, after the `sqrt(rte)` losses, and `cycles` is 0 in the first period.
The dashboard counts the whole discharged energy over the capacity. Those differ by day
(e.g. a day that discharges energy charged the day before counts more in the dashboard).

Correction (same day; describes the model before 2026-11-19): simultaneous charge and
discharge is **not** the cause in these runs.
`_additional_components` always adds the mode exclusivity (`mode_of_operation_check`,
`charge_mode`, `discharge_mode`) whenever the battery has a cycle limit, `rsoc` or
`resting_period`, so a battery with `max_cycles_day` (every saved run) cannot charge and
discharge at the same time. Simultaneity is only possible for batteries without any of those
parameters (where there is no cycle limit anyway).

**Model side done (2026-11-19):** the model now counts cycles from the energy through the cells
(`(sqrt(rte) P_charge + P_discharge / sqrt(rte)) dt / (2 capacity)`, first period included) and
cycle limits no longer add mode binaries (see `CLAUDE.md`, "Cycles").

**Dashboard side done (2026-11-19):** runs store `cycles_<battery>` (schema 4) and the KPI,
the `sizing` indicators (task version 7) and the dashboard daily cycles / limit check all use
`runs._series.plant_cycles`, the model definition.

**Histogram fixed (2026-12-02):** no day exceeds the limit in the 2025 run (UTC days, 145 days
at exactly 2.0); the days at the limit only looked above it because of [a, b) bins and float
noise (2.0000000000000013). Bins are now (a, b] with a tolerance.

### Simultaneous import and export at the meter (found 2026-12-02, not fixed)

Found while closing the dashboard Energy list balance on the 2025 run
`bess-pv6-5-ns-daid123-2mw-afrr-3h-mfrr-2` (efficiency 0.98, 5 MW both ways): in 3,700
quarter-hours (low prices, e.g. 0.65 €/MWh) the modules send up to 0.2 MW more than the meter
reads, 127 MWh over the year. That matches `P_export` and `P_import` > 0 in the same period:
importing and exporting 5 MW at once burns ~0.2 MW in `System.efficiency` (both ways). The run
only stores the netted meter (`P_system_export` / `_import` from `P_export - P_import`), so
the circulation is invisible there; the dashboard counts it in "System losses" (PV-side
residual of the Sankey). Physically one meter reads one net flow. Same family as the
simultaneous buy and sell inside one market (postponed) and the intended simultaneous charge
and discharge: a free way to dump energy (or to buy in one market and sell in another).
Options when the optimizers are reviewed: an import / export exclusivity binary, or
efficiency applied to the net flow; or at least a check (needs the run to store
`P_export` / `P_import` before netting; the Developer tab was removed on 2026-12-11).

## Domain: `Photovoltaic` class (user, 2026-11-19) — done 2026-11-20

**Goal (user):** the user either gives their own production curve or has it looked up from
coordinates and a few parameters.

**Done (2026-11-20):** new class as designed with the user (see CLAUDE.md "Photovoltaic"):
`Photovoltaic(peak_power, latitude, longitude, nominal_power, tracker, name)`,
`get_production()` (PVGIS-SARAH3 instants interpolated to quarter-hours (2026-11-23), all years
averaged per quarter-hour, 0 below 5 degrees of sun elevation, `PERFORMANCE_FACTOR` per
tracker, clipped at nominal), `from_profile()` (at most one year, naive = CET (UTC+1, no DST), whole
year = typical year of any simulated year, laid in UTC, 29 Feb from 28 Feb; shorter = must
cover the simulation), `production_on()` used by the presetup, `equivalent_hours`. Removed:
tilt / azimuth / losses / percentile / dates, `set_production`, dead code, negative production,
`Battery.__post_init__`. Cache keyed on (latitude, longitude, tracker), 30 days. Run inputs
changed (`SCHEMA_VERSION` 5), dashboard Plant card updated. Tests: `tests/test_photovoltaic.py`
(fake PVGIS, no network).

`PERFORMANCE_FACTOR`: one value for every tracker type (set by the user, 2026-11-20).

Ideas left out on purpose (simple model, user 2026-11-19): PVGIS own PV calculation
(temperature), P90 / other percentiles, energy-preserving 15 min shape, degradation.

## Domain: consumption and plant auxiliary services classes (user, 2026-11-19)

**Not in phase 2 (user, 2026-11-25):** to be done in phase 4, together with the new optimizers
and the market price forecasting, when the operation is made more realistic and these loads
become necessary.

Two new domain modules (with their `Milp_*` child classes, `module_map`, exports, tests and
README), so that no generator carries consumption as negative production:

- **Consumption** (a load behind the meter: e.g. an industrial consumer next to the plant):
  a power profile (MW, >= 0) that the plant must supply from its modules or the grid.
- **Auxiliary services** of the plant (transformer no-load losses, BESS HVAC, PV night
  consumption, control...): consumption caused by the plant itself, fixed or depending on its
  operation (to define with the user: fixed profile, share of the power, per asset).

To decide / check when starting:
- Today, without batteries the balance is `generation == P_export / efficiency` and
  `plant_max_buy = 0` (presetup), so the plant cannot import: any consumption makes a
  battery-less model infeasible. The balance, `P_import`,
  `plant_max_buy` / `plant_max_sell` and the reserve unit limits must include the loads.
- Where the loads sit with respect to `System.efficiency` (modules side or meter side) and
  whether consumption may be curtailed / is flexible (first version: fixed, not curtailable).
- Run storage (new `P_consumption` / `P_auxiliary` series, `SCHEMA_VERSION` bump), indicators
  and dashboard flows (Sankey, energy list) must show them.

## Simulation batch (user spec, 2026-11-13; done: 12 runs tagged `batch-2026-11-13`)

Delete every saved run in `runs/` first, then simulate the whole of 2025 with:

- System: capacity_buy 5, capacity_sell 5, efficiency 0.98.
- Battery: 5 MW, 2 h (10 MWh) or 4 h (20 MWh), rte 0.9, max_cycles_day 2,
  max_cycles_day_yearly_avg 1.5.
- PV: 6 MW, lat 41, lon -0.5.

| # | System | Markets |
|---|---|---|
| 1-5 | empty / BESS 2 h / BESS 4 h / PV + BESS 2 h / PV + BESS 4 h | DA |
| 6-10 | same five systems | DA + ID1 + aFRR |
| 11 | PV + BESS 2 h | all current markets (DA, ID1-3, aFRR, mFRR) |
| 12 | BESS 4 h, rsoc 0.3-0.5, resting_period 0.5 h | DA + aFRR |

aFRR / mFRR with `act="bin_prop"`, no `max_up` / `max_down`. Case 12: DA + aFRR.
