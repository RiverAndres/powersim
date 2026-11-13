import time

import pandas as pd
import pyomo.environ as pyo
from pyomo.opt import SolverStatus, TerminationCondition

from ...assets.modules import System
from ...markets.markets import AFRR, MFRR, DayAhead, IntraDay01, IntraDay02, IntraDay03, Market
from ...utils.helpers import calculate_time_deltas
from ...visualization.results import SimulationResult
from ..optimizer import Optimizer
from ..presetup import PowerLimits, align_generators, align_markets, market_order, power_limits
from .milp_markets import (
    Milp_AFRR,
    Milp_DayAhead,
    Milp_IntraDay01,
    Milp_IntraDay02,
    Milp_IntraDay03,
    Milp_MFRR,
)
from .milp_modules import Milp_System


class PerfectOptimizer(Optimizer):
    """
    MILP approach to maximize the benefit of the system.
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
        precision: int = 1,
    ):
        super().__init__(system, markets)

        self.solver_name = solver_name
        self.precision = precision

        self.model = None
        self.results = None
        self.power_limits: PowerLimits | None = None
        self.market_sequence: list[Market] = []

    def _presetup(self) -> None:
        """Values the model setup needs, computed from the converted copies (functions of
        ``presetup.py``, no optimization code): every dataset on one quarter-hourly index, PV
        production aligned to it, plant power limits and the market clearing order."""
        index = align_markets(self.markets)
        self.timestamps = pd.DataFrame(index=index)
        align_generators(self.system, index)
        self.power_limits = power_limits(self.system, index)
        self.market_sequence = market_order(self.markets)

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
            # "mip_lp_solver": "ipx",
            "parallel": "on",
            "threads": 12,
        }

        start = time.perf_counter()
        results = solver.solve(self.model, tee=True, options=options)
        solve_time_s = time.perf_counter() - start

        if (
            results.solver.status != SolverStatus.ok
            or results.solver.termination_condition != TerminationCondition.optimal
        ):
            raise RuntimeError("Optimización fallida")

        metadata = {
            "optimizer_params": {"solver_name": self.solver_name, "precision": self.precision},
            "solver": {
                "status": str(results.solver.status),
                "termination_condition": str(results.solver.termination_condition),
                "objective": pyo.value(self.model.objective),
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

    def solve(self):
        self._presetup()
        self._model_setup()
        self._objective_maximize_revenues()
        self._solve()

        return self
