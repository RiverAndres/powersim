import math
import time
import warnings

import pandas as pd
import pyomo.environ as pyo
from pyomo.opt import SolverStatus, TerminationCondition

from ...assets.modules import System
from ...markets.markets import AFRR, MFRR, DayAhead, IntraDay01, IntraDay02, IntraDay03, Market
from ...utils.helpers import calculate_time_deltas
from ...visualization.results import SimulationResult
from ..optimizer import Optimizer
from ..presetup import (
    PowerLimits,
    PresetupReport,
    align_generators,
    align_markets,
    guarantee_windows,
    market_order,
    power_limits,
    presetup_report,
)
from .milp_markets import (
    Milp_AFRR,
    Milp_DayAhead,
    Milp_IntraDay01,
    Milp_IntraDay02,
    Milp_IntraDay03,
    Milp_MFRR,
)
from .milp_modules import Milp_System

# HiGHS options used unless overridden in ``solve(solver_options=...)``. ``mip_rel_gap`` comes
# from ``precision`` (%).
# mip_heuristic_effort (ignored by HiGHS for an LP): the default 0.05 leaves some long MILP cases
# above the gap after the root node, and the branch and bound then barely improves for hours; 0.5
# lets the root node run a second sub-MIP that usually closes it (2025 data, 3 months with aFRR
# guarantee and resting_period: > 2 h -> 259 s, gap 0.54 %).
# parallel "off" (user, 2026-11-20): "on" makes HiGHS solve LPs with its parallel dual simplex
# (PAMI, it also overrides simplex_strategy), which got stuck for good near the optimum (unstable
# factorization, no more pivots) on a 2025 year with a 4 h aFRR guarantee; the serial dual
# simplex solved it in 167 s.
DEFAULT_SOLVER_OPTIONS = {"parallel": "off", "threads": 12, "mip_heuristic_effort": 0.5}

# HiGHS fixes its thread pool on the first solve of a process and rejects another ``threads``
# later (the error surfaces in Pyomo as an invalid ``iteration_count``): reset it when it changes.
_highs_threads: int | None = None


def _set_highs_threads(threads: int | None) -> None:
    global _highs_threads
    if threads is None or threads == _highs_threads:
        return
    if _highs_threads is not None:
        import highspy

        highspy.Highs.resetGlobalScheduler(True)
    _highs_threads = threads


class PerfectOptimizer(Optimizer):
    """
    Benchmark optimizer: maximizes the revenues of the plant over the whole period with perfect
    foresight of prices and reserve activations.

    It builds one linear (LP) or mixed-integer (MILP) model solved with HiGHS. Its result is an
    upper bound on the value the plant can capture, not a realistic operation. The model is
    quarter-hourly and spans all the markets' data, from the earliest start to the latest end
    (quarter-hours a market does not publish count as 0; ``solve()`` reports them). The markets
    are cleared in a fixed order (day-ahead, intraday 1 to 3, aFRR, mFRR), whatever the order of
    the list.
    The model is a MILP only with batteries that have ``rsoc`` or ``resting_period``; otherwise it
    is an LP. ``solver_name`` and ``precision`` are keyword-only.

    Usage::

        optimizer = PerfectOptimizer(system, markets).solve()
        optimizer.results          # SimulationResult: plots, Excel export, to_run()

    :param system: The plant (``System`` with its batteries and PV plants). It is copied, not
        modified.
    :param markets: Markets with their data loaded (``DayAhead``, ``IntraDay01`` to
        ``IntraDay03``, ``AFRR``, ``MFRR``; at least one, each type at most once). They are
        copied, not modified.
    :param solver_name: Pyomo solver name (default ``"highs"``, the only one tested: the default
        options are HiGHS options).
    :param precision: Relative MIP gap accepted, in % (default 1). Ignored for an LP.
    :raises ValueError: If ``markets`` is empty.
    :raises TypeError: If a market type is not supported.
    :ivar model: The Pyomo model (after ``solve()``).
    :ivar results: ``SimulationResult`` with the operation, the revenues and the solver data
        (after ``solve()``).
    :ivar power_limits: ``PowerLimits`` of the plant at the meter (``sell`` series and ``buy``
        value, MW), computed by ``solve()`` before building the model (``None`` until then).
    :ivar market_sequence: The markets in their clearing order (after ``solve()``).
    :ivar presetup_report: ``PresetupReport``, what was done to the inputs before building the
        model (after ``solve()``; ``None`` until then).
    """

    system_class = Milp_System
    market_map = {
        DayAhead: Milp_DayAhead,
        IntraDay01: Milp_IntraDay01,
        IntraDay02: Milp_IntraDay02,
        IntraDay03: Milp_IntraDay03,
        AFRR: Milp_AFRR,
        MFRR: Milp_MFRR,
    }

    def __init__(
        self,
        system: System,
        markets: list[Market],
        *,
        solver_name: str = "highs",
        precision: float = 1,
    ):
        super().__init__(system, markets)

        self.solver_name = solver_name
        self.precision = precision

        self.model = None
        self.results = None
        self.power_limits: PowerLimits | None = None
        self.market_sequence: list[Market] = []
        self.presetup_report: PresetupReport | None = None
        self._solver_options: dict = {}
        self._tee = True
        self._build_time_s: float | None = None

    def _presetup(self) -> None:
        """Values the model setup needs, computed from the converted copies (functions of
        ``presetup.py``, no optimization code): every dataset on one quarter-hourly index, PV
        production aligned to it, plant power limits and the market clearing order, plus the
        report of what was done (``presetup_report``)."""
        alignment = align_markets(self.markets)
        index = alignment.index
        self.timestamps = pd.DataFrame(index=index)
        generators = align_generators(self.system, index)
        self.power_limits = power_limits(self.system, index)
        self.market_sequence = market_order(self.markets)
        self.presetup_report = presetup_report(
            self.system,
            self.markets,
            alignment,
            generators,
            self.power_limits,
            self.market_sequence,
        )

    def _model_setup(self) -> pyo.ConcreteModel:
        if self.power_limits is None:  # built without solve() (e.g. to inspect the model)
            self._presetup()

        time_index = self.timestamps.index.tolist()
        time_duration = calculate_time_deltas(time_index)

        day_index = sorted({t.date() for t in time_index})
        month_index = sorted({t.year * 100 + t.month for t in time_index})
        year_index = sorted({t.year for t in time_index})

        # MODEL
        self.model = pyo.ConcreteModel()

        # SETS
        self.model.T = pyo.Set(initialize=time_index, ordered=True)

        self.model.D = pyo.Set(initialize=day_index, ordered=True)
        self.model.M = pyo.Set(initialize=month_index, ordered=True)
        self.model.Y = pyo.Set(initialize=year_index, ordered=True)

        battery_names = [b.name for b in self.system.batteries]
        self.model.B = pyo.Set(initialize=battery_names)

        # PARAMETERS
        self.model.system_capacity_export = pyo.Param(
            initialize=self.system.capacity_sell, within=pyo.NonNegativeReals
        )

        self.model.system_capacity_import = pyo.Param(
            initialize=self.system.capacity_buy, within=pyo.NonNegativeReals
        )

        # Plant power limits at the market side, from the presetup (MW).
        self.model.plant_max_sell = pyo.Param(
            self.model.T,
            initialize=self.power_limits.sell.to_dict(),
            within=pyo.NonNegativeReals,
        )
        self.model.plant_max_buy = pyo.Param(
            initialize=self.power_limits.buy, within=pyo.NonNegativeReals
        )

        self.model.dt = pyo.Param(
            self.model.T,
            initialize=time_duration,
            within=pyo.PositiveReals,
            mutable=False,
        )

        self.model.day_of_t = pyo.Param(
            self.model.T, initialize={t: t.date() for t in time_index}, within=self.model.D
        )

        self.model.month_of_t = pyo.Param(
            self.model.T,
            initialize={t: t.year * 100 + t.month for t in time_index},
            within=self.model.M,
        )

        self.model.year_of_t = pyo.Param(
            self.model.T, initialize={t: t.year for t in time_index}, within=self.model.Y
        )

        # VARIABLES
        ## MARKET VARIABLES
        # NONE

        ## SYSTEM VARIABLES
        # self.model.bin_system = pyo.Var(self.model.T, domain = pyo.Binary)
        self.model.P_import = pyo.Var(self.model.T, domain=pyo.NonNegativeReals, initialize=0)
        self.model.P_export = pyo.Var(self.model.T, domain=pyo.NonNegativeReals, initialize=0)

        ## BATTERY VARIABLES
        self.model.P_charge = pyo.Var(self.model.B, self.model.T, domain=pyo.NonNegativeReals)
        self.model.P_discharge = pyo.Var(self.model.B, self.model.T, domain=pyo.NonNegativeReals)
        self.model.SOC = pyo.Var(self.model.B, self.model.T, domain=pyo.NonNegativeReals)
        self.model.cycles = pyo.Var(self.model.B, self.model.T, within=pyo.NonNegativeReals)
        self.model.charge = pyo.Var(self.model.B, self.model.T, within=pyo.Binary, initialize=0)
        self.model.discharge = pyo.Var(self.model.B, self.model.T, within=pyo.Binary, initialize=0)
        self.model.rest = pyo.Var(self.model.B, self.model.T, within=pyo.Binary, initialize=0)
        self.model.RSOC = pyo.Var(
            self.model.B, self.model.T, within=pyo.NonNegativeReals, initialize=0
        )

        # EXTERNAL COMPONENTS
        for battery in self.system.batteries:
            battery.components(self.model)

        for generator in self.system.generators:
            generator.components(self.model)

        for market in self.markets:
            market.components(self.model)

        # EXPRESSIONS
        def total_power_pre_allocated(m, t):
            return sum(
                getattr(m, f"Power_pre_allocated_{market.__class__.__name__}")[t]
                for market in self.markets
            )

        self.model.add_component(
            "Total_power_pre_allocated",
            pyo.Expression(self.model.T, rule=total_power_pre_allocated),
        )

        # SYSTEM CONSTRAINTS
        ## P_export / P_import are read at the meter (grid side): they are what the markets trade
        ## and what capacity_sell / capacity_buy limit. System.efficiency (transformer, cells
        ## before the meter) lies between the meter and the modules, both ways: the meter reads
        ## efficiency x what leaves the modules, and the modules get efficiency x what it imports.
        efficiency = self.system.efficiency

        ## Balance at the modules side
        def system_balance_rule(m, t):
            # Generation used (production minus curtailment of each generator).
            generation = sum((g.output(m, t) for g in self.system.generators), 0)

            discharge = sum((m.P_discharge[b, t] for b in m.B), 0)

            charge = sum((m.P_charge[b, t] for b in m.B), 0)

            if len(self.system.batteries) == 0:
                return generation == m.P_export[t] / efficiency

            return (
                efficiency * m.P_import[t] + generation + discharge
                == m.P_export[t] / efficiency + charge
            )

        self.model.system_balance = pyo.Constraint(self.model.T, rule=system_balance_rule)

        self.model.export_limit = pyo.Constraint(
            self.model.T, rule=lambda m, t: m.P_export[t] <= m.system_capacity_export
        )

        # Only the batteries can absorb imported energy (plant_max_buy = 0 without batteries).
        # plant_max_buy <= capacity_buy (presetup).
        self.model.import_limit = pyo.Constraint(
            self.model.T, rule=lambda m, t: m.P_import[t] <= m.plant_max_buy
        )

        # MARKET GLOBAL CONSTRAINTS
        ## Balace between markets and output power

        def market_sell_limit(m, t):
            return (
                sum(
                    getattr(m, f"Market_output_{market.__class__.__name__}")[t]
                    for market in self.markets
                )
                == m.P_export[t] - m.P_import[t]
            )

        self.model.market_sell_limit = pyo.Constraint(self.model.T, rule=market_sell_limit)

        self._add_market_position_limits()

        ## Reserve offered (aFRR band, mFRR offer) limited by the grid and the unit, shared by
        ## every reserve market. Markets are already converted: check the domain class.
        reserve_markets = [m for m in self.markets if isinstance(m, AFRR | MFRR)]
        if reserve_markets:
            self._add_reserve_limits(reserve_markets)
        for market in self.markets:
            if isinstance(market, AFRR):
                self._add_afrr_guarantee(market)

        return self.model

    def _add_market_position_limits(self) -> None:
        """The position accumulated after each market, in clearing order (``market_sequence``:
        day-ahead, intraday 1-3, aFRR, mFRR), must be one the plant could deliver:
        ``-plant_max_buy <= sum of Market_output of the markets cleared so far <= plant_max_sell``.

        Without it a market could sell more than the modules can deliver (only the grid limited
        it) and buy it back in a later session, a schedule the plant could never execute. Selling
        in one session and buying back in a later one stays allowed (it adjusts the program).
        The last position equals the balance with the system, already limited by it.
        """
        model = self.model
        outputs = [getattr(model, f"Market_output_{m.name}") for m in self.market_sequence]
        position_names = [m.name for m in self.market_sequence]

        model.position_market_index = pyo.Set(
            initialize=range(len(outputs)), ordered=True, doc=" > ".join(position_names)
        )

        def position(i, t):
            return sum(outputs[k][t] for k in range(i + 1))

        model.position_sell_limit = pyo.Constraint(
            model.position_market_index,
            model.T,
            rule=lambda m, i, t: position(i, t) <= m.plant_max_sell[t],
        )
        model.position_buy_limit = pyo.Constraint(
            model.position_market_index,
            model.T,
            rule=lambda m, i, t: -m.plant_max_buy <= position(i, t),
        )

    def _add_afrr_guarantee(self, market) -> None:
        """The aFRR band must be deliverable if fully activated during ``hours_up`` /
        ``hours_down`` (``None`` or ``0`` skips that direction), split by who backs it:
        ``Band[t] = batteries[t] + sum of the generators' bands[t]`` (MW at the meter).

        - Batteries (energy, on top of their own program): in every period ``tau`` of the
          window of ``t`` the energy left at the end of ``tau`` must cover the band activated
          since the start of ``t`` (``elapsed`` hours). The SOC trajectory already includes what
          the batteries committed in the energy markets.

              up:   sum_b (SOC_b[tau] - SOC_min_b) C_b sqrt(rte_b) eff  >= Bat_up[t] elapsed
              down: sum_b (SOC_max_b - SOC_b[tau]) C_b / (sqrt(rte_b) eff) >= Bat_down[t] elapsed

        - Generators: each one creates and limits its own band
          (``Milp_Photovoltaic.reserve_band``).
        """
        model = self.model
        name = market.name
        efficiency = self.system.efficiency
        index = self.timestamps.index
        for direction, hours in (("up", market._hours_up), ("down", market._hours_down)):
            if not hours:  # None or 0: no guarantee in this direction
                continue
            pairs = guarantee_windows(index, hours)
            elapsed = {(t, tau): h for t, tau, h in pairs}
            window_name = f"guarantee_window_{direction}_{name}"
            model.add_component(
                window_name, pyo.Set(dimen=2, initialize=list(elapsed), ordered=True)
            )
            window = getattr(model, window_name)

            batteries_name = f"Band_{direction}_batteries_{name}"
            model.add_component(batteries_name, pyo.Var(model.T, domain=pyo.NonNegativeReals))
            batteries = getattr(model, batteries_name)
            generators = [
                g.reserve_band(
                    model,
                    name,
                    direction,
                    window,
                    efficiency,
                    getattr(model, f"P_{direction}_{name}"),
                )
                for g in self.system.generators
            ]
            band = getattr(model, f"Band_{direction}_{name}")

            def split(m, t, band=band, batteries=batteries, generators=generators):
                return band[t] == batteries[t] + sum(g[t] for g in generators)

            model.add_component(
                f"band_{direction}_split_{name}", pyo.Constraint(model.T, rule=split)
            )

            def energy(m, t, tau, direction=direction, batteries=batteries, elapsed=elapsed):
                available = 0
                for b in self.system.batteries:
                    eta = b.rte ** (1 / 2)
                    soc = m.SOC[b.name, tau]
                    if direction == "up":
                        available += (soc - (1 - b.dod)) * b.capacity * eta * efficiency
                    else:
                        available += (b.soc_max - soc) * b.capacity / (eta * efficiency)
                return batteries[t] * elapsed[t, tau] <= available

            model.add_component(
                f"band_{direction}_battery_guarantee_{name}",
                pyo.Constraint(window, rule=energy),
            )

    def _add_reserve_limits(self, markets) -> None:
        """Limit the reserve offered by all the reserve markets together (aFRR band + mFRR offer).

        - Grid: the capacity left free by the energy markets (``reserve_*_operational_limit``).
        - Unit: what the assets could deliver if fully activated, whether or not it is finally
          activated (``reserve_*_unit_limit``), with the plant limits of the presetup at the
          meter. Up: ``plant_max_sell`` (battery discharge power plus PV output, after the
          efficiency) minus the energy already sold. Down: ``plant_max_buy`` (what the batteries
          can absorb, before the efficiency) plus the energy already sold, which can be withdrawn
          (curtailing PV or discharging less).

        Shared so the same power is not offered twice in two reserve markets.
        """
        model = self.model
        up_vars = [getattr(model, f"{m.reserve_up}_{m.name}") for m in markets]
        down_vars = [getattr(model, f"{m.reserve_down}_{m.name}") for m in markets]
        pre_allocated = model.Total_power_pre_allocated

        def reserve_up(t):
            return sum(v[t] for v in up_vars)

        def reserve_down(t):
            return sum(v[t] for v in down_vars)

        def up_limit(m, t):
            return reserve_up(t) <= m.system_capacity_export - pre_allocated[t]

        def down_limit(m, t):
            return reserve_down(t) <= m.system_capacity_import + pre_allocated[t]

        def up_unit_limit(m, t):
            return reserve_up(t) <= m.plant_max_sell[t] - pre_allocated[t]

        def down_unit_limit(m, t):
            return reserve_down(t) <= m.plant_max_buy + pre_allocated[t]

        for constraint_name, rule in (
            ("reserve_up_operational_limit", up_limit),
            ("reserve_down_operational_limit", down_limit),
            ("reserve_up_unit_limit", up_unit_limit),
            ("reserve_down_unit_limit", down_unit_limit),
        ):
            model.add_component(constraint_name, pyo.Constraint(model.T, rule=rule))

    def _objective_maximize_revenues(self) -> pyo.ConcreteModel:
        self.model.objective = pyo.Objective(
            expr=(
                sum(
                    getattr(self.model, f"Revenues_{market.__class__.__name__}")
                    for market in self.markets
                )
            ),
            sense=pyo.maximize,
        )

        return self.model

    def _solve(self):

        solver = pyo.SolverFactory(self.solver_name)
        # solver.options["mip_rel_gap"] = self.precision / 100
        # solver.options["solver"] = "aa"
        # solver.options["parallel"] = "on"
        # solver.options["threads"] = 12
        # solver.options["log_to_console"] = "true"
        # solver.options["output_flag"] = "true"

        options = {
            "mip_rel_gap": self.precision / 100,
            **DEFAULT_SOLVER_OPTIONS,
            **self._solver_options,
        }

        if self.solver_name == "highs":
            _set_highs_threads(options.get("threads"))
        start = time.perf_counter()
        results = solver.solve(self.model, tee=self._tee, options=options)
        solve_time_s = time.perf_counter() - start

        # Maximization: the lower bound is the best solution found, the upper bound the best
        # possible value.
        termination = results.solver.termination_condition
        incumbent = results.problem.lower_bound
        bound = results.problem.upper_bound
        has_solution = incumbent is not None and math.isfinite(incumbent)
        gap = (
            (bound - incumbent) / abs(incumbent)
            if has_solution and bound is not None and math.isfinite(bound) and incumbent
            else None
        )
        if termination == TerminationCondition.optimal and results.solver.status == SolverStatus.ok:
            pass
        elif termination == TerminationCondition.maxTimeLimit and has_solution:
            gap_text = f"{gap:.2%}" if gap is not None else "unknown"
            warnings.warn(
                f"Time limit reached: using the best solution found (gap {gap_text}).",
                stacklevel=3,
            )
        else:
            raise RuntimeError(
                f"Optimization failed: status {results.solver.status}, termination {termination}."
            )

        metadata = {
            "optimizer_params": {
                "solver_name": self.solver_name,
                "precision": self.precision,
                "solver_options": options,
            },
            "solver": {
                "status": str(results.solver.status),
                "termination_condition": str(termination),
                "objective": pyo.value(self.model.objective),
                "best_bound": bound if bound is not None and math.isfinite(bound) else None,
                "mip_gap": gap,
                "build_time_s": self._build_time_s,
                "solve_time_s": solve_time_s,
                "n_variables": self.model.nvariables(),
                "n_constraints": self.model.nconstraints(),
            },
        }

        self.results = SimulationResult(
            optimizer_name=self.__class__.__name__,
            markets=self.markets,
            system=self.system,
            simulation=self.model,
            metadata=metadata,
        )

        return self.model

    def solve(
        self, solver_options: dict | None = None, tee: bool = True, print_presetup: bool = False
    ):
        """
        Align the input data, build the model and solve it.

        The HiGHS defaults are ``parallel="off"``, ``threads=12``, ``mip_heuristic_effort=0.5`` and
        ``mip_rel_gap`` from ``precision``.

        :param solver_options: HiGHS options that override the defaults (default ``None``), e.g.
            ``{"threads": 4, "time_limit": 1800}``. The options used (these merged over the
            defaults) are stored in the run (``optimizer_params.solver_options``). With
            ``time_limit``, if the limit is reached the best solution found is used, with a warning
            that gives its gap.
        :param tee: Print the solver log (default ``True``; turn it off when running several
            simulations at once).
        :param print_presetup: Print what was done to the inputs before building the model
            (default ``False``): the system with its limits and modules, each market dataset
            (resolution, conversion to 15 min, quarter-hours not published and set to 0) and the
            model index. It is always kept in ``presetup_report``.
        :returns: The optimizer itself, with ``model`` and ``results`` filled.
        :raises MarketDataError: If a market has no data, a dataset is empty or its periods are not
            whole multiples of 15 min.
        :raises ValueError: If a PV plant has no production or its profile does not cover the
            simulated period, or a dataset name has an unknown prefix (see
            ``powersim.optimizers.presetup.DATASET_KINDS``).
        :raises RuntimeError: If the solver neither reaches the optimum nor stops at the time limit
            with a solution (e.g. an infeasible model).
        """
        self._solver_options = dict(solver_options or {})
        self._tee = tee
        start = time.perf_counter()
        self._presetup()
        if print_presetup:
            print(self.presetup_report)
        self._model_setup()
        self._objective_maximize_revenues()
        self._build_time_s = time.perf_counter() - start
        self._solve()

        return self
