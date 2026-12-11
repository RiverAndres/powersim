from collections import defaultdict

import pandas as pd
import pyomo.environ as pyo

from ...assets.modules import Battery, Photovoltaic, System


class Milp_Photovoltaic(Photovoltaic):
    """PV with curtailment: in every period the model may leave part (or all) of the available
    production unused, ``0 <= P_curtail_{name}[t] <= production[t]``. Only the used generation
    ``P_gen_{name}[t] = production[t] - P_curtail_{name}[t]`` enters the balance."""

    def components(self, model: pyo.ConcreteModel):
        name = self.name
        production = self.production["power"].astype(float).to_dict()  # aligned by presetup

        model.add_component(f"P_curtail_{name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))
        curtail = getattr(model, f"P_curtail_{name}")
        model.add_component(
            f"curtail_limit_{name}",
            pyo.Constraint(model.T, rule=lambda m, t: curtail[t] <= production[t]),
        )
        model.add_component(
            f"P_gen_{name}",
            pyo.Expression(model.T, rule=lambda m, t: production[t] - curtail[t]),
        )

    def reserve_band(
        self,
        model: pyo.ConcreteModel,
        market_name: str,
        direction: str,
        window: pyo.Set,
        efficiency: float,
        activation,
    ):
        """Band this generator backs in reserve market ``market_name`` (``direction`` "up" or
        "down", MW at the meter). Created only when that market takes part in the simulation.

        In every period ``tau`` of the guarantee window of ``t`` (pairs ``(t, tau)`` of
        ``window``) the generator must be able to move by the whole band: down by reducing the
        power it produces, up by producing the power it curtails. Measured on its program
        before the activation: ``activation[tau]`` (the market's activated power in that
        direction, at the meter) is given back, otherwise a down activation delivered by
        curtailing would cancel the band that caused it. If another unit delivered it, this is
        slightly loose, only in periods with activation.
        """
        name = f"Band_{direction}_{self.name}_{market_name}"
        model.add_component(name, pyo.Var(model.T, domain=pyo.NonNegativeReals))
        band = getattr(model, name)
        production = self.production["power"].astype(float).to_dict()
        curtail = getattr(model, f"P_curtail_{self.name}")

        def source(tau):
            if direction == "down":  # power produced
                return production[tau] - curtail[tau]
            return curtail[tau]

        model.add_component(
            f"{name}_guarantee",
            pyo.Constraint(
                window,
                rule=lambda m, t, tau: band[t] <= efficiency * source(tau) + activation[tau],
            ),
        )
        return band

    def output(self, model: pyo.ConcreteModel, t):
        """Generation used in period ``t`` (production minus curtailment), modules side (MW)."""
        return getattr(model, f"P_gen_{self.name}")[t]

    def results(self, model: pyo.ConcreteModel) -> pd.DataFrame:
        """``P_gen``: available production; ``P_curtail``: the part left unused; ``P_clipping``:
        production lost before, at the inverter limit (an input, not a decision) (MW)."""
        df = pd.DataFrame(index=self.production.index)
        df["P_gen"] = self.production["power"]
        df["P_clipping"] = self.production["clipping"] if "clipping" in self.production else 0.0
        curtail = getattr(model, f"P_curtail_{self.name}")
        df["P_curtail"] = [pyo.value(curtail[t]) for t in df.index]

        return df


class Milp_Battery(Battery):
    def _base_components(self, model: pyo.ConcreteModel):
        name = self.name

        def soc_balance(m, t):
            if t == model.T.first():
                return (
                    m.SOC[name, t]
                    == self.soc_initial
                    + self.rte ** (1 / 2) * m.P_charge[name, t] * m.dt[t] / self.capacity
                    - (1 / self.rte ** (1 / 2)) * m.P_discharge[name, t] * m.dt[t] / self.capacity
                )
            t_prev = model.T.prev(t)

            return (
                m.SOC[name, t]
                == m.SOC[name, t_prev]
                + self.rte ** (1 / 2) * m.P_charge[name, t] * m.dt[t] / self.capacity
                - (1 / self.rte ** (1 / 2)) * m.P_discharge[name, t] * m.dt[t] / self.capacity
            )

        model.add_component(
            f"soc_balance_{name}",
            pyo.Constraint(model.T, rule=soc_balance),
        )

        model.add_component(
            f"soc_limit_{name}",
            pyo.Constraint(model.T, rule=lambda m, t: m.SOC[name, t] <= self.soc_max),
        )

        # Depth of discharge: at least 1 - dod of the capacity always stays in the battery.
        model.add_component(
            f"soc_min_limit_{name}",
            pyo.Constraint(model.T, rule=lambda m, t: m.SOC[name, t] >= 1 - self.dod),
        )

        model.add_component(
            f"charge_limit_{name}",
            pyo.Constraint(model.T, rule=lambda m, t: m.P_charge[name, t] <= self.max_power_output),
        )

        model.add_component(
            f"discharge_limit_{name}",
            pyo.Constraint(
                model.T, rule=lambda m, t: m.P_discharge[name, t] <= self.max_power_output
            ),
        )

    @property
    def uses_mode_binaries(self) -> bool:
        """rsoc and resting_period need the charge / discharge / rest mode binaries."""
        return bool(self.rsoc or self.resting_period)

    def _mode_components(self, model: pyo.ConcreteModel):
        """Exclusive charge / discharge / rest mode binaries linked to the power, and the
        minimum power that rsoc makes mandatory."""
        name = self.name

        def mode_of_operation_check(m, t):
            return m.rest[name, t] + m.charge[name, t] + m.discharge[name, t] == 1

        model.add_component(
            f"mode_of_operation_check_{name}", pyo.Constraint(model.T, rule=mode_of_operation_check)
        )

        def charge_mode(m, t):
            return m.P_charge[name, t] <= self.max_power_output * m.charge[name, t]

        model.add_component(f"charge_mode_{name}", pyo.Constraint(model.T, rule=charge_mode))

        def discharge_mode(m, t):
            return m.P_discharge[name, t] <= self.max_power_output * m.discharge[name, t]

        model.add_component(f"discharge_mode_{name}", pyo.Constraint(model.T, rule=discharge_mode))

        # Minimum power, mandatory with rsoc: rsoc only counts periods in rest mode, so an idle
        # period must be a rest period (not "charging at 0 MW").
        if self.rsoc:

            def min_charge_allowed(m, t):
                return m.P_charge[name, t] >= self.min_power_output * m.charge[name, t]

            def min_discharge_allowed(m, t):
                return m.P_discharge[name, t] >= self.min_power_output * m.discharge[name, t]

            model.add_component(
                f"min_charge_allowed_{name}", pyo.Constraint(model.T, rule=min_charge_allowed)
            )
            model.add_component(
                f"min_discharge_allowed_{name}", pyo.Constraint(model.T, rule=min_discharge_allowed)
            )

    def _additional_components(self, model: pyo.ConcreteModel):
        name = self.name
        day = model.D  # SET of days
        month = model.M  # set of months
        year = model.Y  # set of years

        # Mode binaries (charge / discharge / rest, exclusive) only where a constraint needs the
        # mode: rsoc (average SOC of the rest periods) and resting_period (rest between
        # directions). Cycle limits do not need them (cycles are counted from the energy below).
        if self.uses_mode_binaries:
            self._mode_components(model)

        # Equivalent full cycles of each period from the energy through the cells: what enters
        # after the charging losses plus what leaves before the discharging losses (P_charge /
        # P_discharge are measured outside the battery), over twice the capacity. Simultaneous
        # charge and discharge counts both, so it cannot dodge the cycle limits.
        if self.max_cycles_day or self.max_cycles_day_monthly_avg or self.max_cycles_day_yearly_avg:

            def cycles_rule(m, t):
                return m.cycles[name, t] == self.equivalent_cycles(
                    m.P_charge[name, t], m.P_discharge[name, t], m.dt[t]
                )

            model.add_component(f"cycles_{name}", pyo.Constraint(model.T, rule=cycles_rule))

        # Average limits are prorated (user, 2026-11-25): the budget of a month / year is the
        # limit x the days the simulation covers in it, not the whole calendar month / year.
        # Periods of each day / month / year, grouped once (summing over model.T for every group
        # made the build grow with periods x groups).
        periods_of_day = _periods_by(model, model.day_of_t)
        periods_of_month = _periods_by(model, model.month_of_t)
        periods_of_year = _periods_by(model, model.year_of_t)

        if self.max_cycles_day:

            def max_cycles_day(m, d):
                return sum(m.cycles[name, t] for t in periods_of_day[d]) <= self.max_cycles_day

            model.add_component(f"max_cycles_day_{name}", pyo.Constraint(day, rule=max_cycles_day))

        if self.max_cycles_day_yearly_avg:

            def max_cycles_year(m, y):
                periods = periods_of_year[y]
                return sum(m.cycles[name, t] for t in periods) <= (
                    self.max_cycles_day_yearly_avg * _simulated_days(m, periods)
                )

            model.add_component(
                f"max_cycles_day_yearly_avg{name}", pyo.Constraint(year, rule=max_cycles_year)
            )

        if self.max_cycles_day_monthly_avg:

            def max_cycles_month(m, month):
                periods = periods_of_month[month]
                return sum(m.cycles[name, t] for t in periods) <= (
                    self.max_cycles_day_monthly_avg * _simulated_days(m, periods)
                )

            model.add_component(
                f"max_cycles_day_monthly_avg{name}", pyo.Constraint(month, rule=max_cycles_month)
            )

        # limitacion de rsoc anual o mensual.
        if self.rsoc:
            rsoc_min = min(self.rsoc[:2])
            rsoc_max = max(self.rsoc[:2])

            model.add_component(
                f"rsoc_upper_absolute_bound_{name}",
                pyo.Constraint(
                    model.T, rule=lambda m, t: m.RSOC[name, t] <= self.soc_max * m.rest[name, t]
                ),
            )

            model.add_component(
                f"rsoc_upper_relative_bound_{name}",
                pyo.Constraint(model.T, rule=lambda m, t: m.RSOC[name, t] <= m.SOC[name, t]),
            )

            model.add_component(
                f"rsoc_lower_relative_bound_{name}",
                pyo.Constraint(
                    model.T,
                    rule=lambda m, t: (
                        m.RSOC[name, t] >= m.SOC[name, t] - self.soc_max * (1 - m.rest[name, t])
                    ),
                ),
            )

            # Average SOC of the rest periods of each year or month within [rsoc_min, rsoc_max].
            if self.rsoc[2] == "yearly":
                rsoc_set, rsoc_periods = year, periods_of_year
            else:
                rsoc_set, rsoc_periods = month, periods_of_month

            def rest_soc(m, period):
                return sum(m.RSOC[name, t] * m.dt[t] for t in rsoc_periods[period])

            def rest_time(m, period):
                return sum(m.dt[t] * m.rest[name, t] for t in rsoc_periods[period])

            model.add_component(
                f"rsoc_min_{name}",
                pyo.Constraint(
                    rsoc_set, rule=lambda m, p: rest_soc(m, p) >= rsoc_min * rest_time(m, p)
                ),
            )
            model.add_component(
                f"rsoc_max_{name}",
                pyo.Constraint(
                    rsoc_set, rule=lambda m, p: rest_soc(m, p) <= rsoc_max * rest_time(m, p)
                ),
            )

        # Minimum rest between charging and discharging (both ways). Only a change of direction
        # needs the rest: the power may change freely while charging or discharging, and stopping
        # and charging again needs no rest. Periods are whole, so the rest is rounded up to them.
        if self.resting_period:
            rest = pd.Timedelta(hours=self.resting_period)
            times = list(model.T)
            pairs = []  # (earlier, later): an earlier period ending less than `rest` before later
            for i, later in enumerate(times):
                j = i - 1
                while j >= 0 and times[j] + pd.Timedelta(hours=pyo.value(model.dt[times[j]])) > (
                    later - rest
                ):
                    pairs.append((times[j], later))
                    j -= 1

            constraints = pyo.ConstraintList()
            model.add_component(f"resting_period_{name}", constraints)
            for earlier, later in pairs:
                constraints.add(model.charge[name, earlier] + model.discharge[name, later] <= 1)
                constraints.add(model.discharge[name, earlier] + model.charge[name, later] <= 1)

    def components(self, model: pyo.ConcreteModel):
        components = [
            self.max_cycles_day,
            self.max_cycles_day_monthly_avg,
            self.max_cycles_day_yearly_avg,
            self.rsoc,
            self.resting_period,
        ]
        additional_components = sum([bool(component) for component in components])

        self._base_components(model=model)
        if additional_components:
            self._additional_components(model=model)

    def results(self, model: pyo.ConcreteModel):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    "P_charge": pyo.value(model.P_charge[self.name, t]),
                    "P_discharge": pyo.value(model.P_discharge[self.name, t]),
                    "SOC": pyo.value(model.SOC[self.name, t]),
                    "dt": pyo.value(model.dt[t]),
                    "name": self.name,
                    "charge": pyo.value(model.charge[self.name, t]),
                    "discharge": pyo.value(model.discharge[self.name, t]),
                    "rest": pyo.value(model.rest[self.name, t]),
                    "RSOC": pyo.value(model.RSOC[self.name, t]),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()

        # From the gross charge and discharge (the results net them afterwards).
        df["cycles"] = self.equivalent_cycles(df["P_charge"], df["P_discharge"], df["dt"])

        return df


class Milp_System(System):
    module_map = {Battery: Milp_Battery, Photovoltaic: Milp_Photovoltaic}

    def results(self, model):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    "P_grid_import": pyo.value(model.P_import[t]),
                    "P_grid_export": pyo.value(model.P_export[t]),
                    "dt": pyo.value(model.dt[t]),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()
        df["P_excess"] = 0.0
        available = pd.Series(0.0, index=df.index)
        for generator in self.generators:
            generator_results = generator.results(model)
            df["P_excess"] += generator_results["P_curtail"]
            available += generator_results["P_gen"].clip(lower=0)
        forced, voluntary = split_curtailment(
            df["P_excess"], available, self.capacity_sell / self.efficiency
        )
        df["P_excess_forced"] = forced
        df["P_excess_voluntary"] = voluntary

        return df


def split_curtailment(
    curtailed: pd.Series, available: pd.Series, exportable: float
) -> tuple[pd.Series, pd.Series]:
    """Split the curtailed power (modules side, MW) into forced and voluntary.

    - Forced: the part of the available production above what the connection can take
      (``exportable = capacity_sell / efficiency``), up to what was actually curtailed. It is
      what any plant with this connection would have to curtail without storage: a sizing
      matter.
    - Voluntary: the rest, curtailed by decision (negative price, backing a downward band...).

    E.g. 20 MW available, connection for 10, everything curtailed for a negative price:
    10 forced + 10 voluntary. With a battery the forced part is the same (the battery may store
    some of it; then less is curtailed and the forced part is capped by what was curtailed).
    """
    above_connection = (available - exportable).clip(lower=0)
    forced = pd.concat([curtailed, above_connection], axis=1).min(axis=1)
    return forced, curtailed - forced


def _simulated_days(model: pyo.ConcreteModel, periods) -> float:
    """Days covered by ``periods`` (sum of their lengths / 24 h): the prorated budget of the
    average cycle limits."""
    return sum(pyo.value(model.dt[t]) for t in periods) / 24


def _periods_by(model: pyo.ConcreteModel, group_of_t) -> dict:
    """Periods of ``model.T`` grouped by the value of ``group_of_t[t]`` (day, month or year)."""
    groups = defaultdict(list)
    for t in model.T:
        groups[group_of_t[t]].append(t)
    return groups
