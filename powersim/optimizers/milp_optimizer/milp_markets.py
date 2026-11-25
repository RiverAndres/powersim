import pandas as pd
import pyomo.environ as pyo

from ...markets.markets import AFRR, MFRR, DayAhead, IntraDay01, IntraDay02, IntraDay03


def add_trade_caps(market, model: pyo.ConcreteModel) -> None:
    """User caps on the power traded in an intraday market in every period
    (``max_sell`` / ``max_buy``, MW): ``P_sell[t] <= max_sell``, ``P_buy[t] <= max_buy``.
    Added only when the user gives them."""
    for side in ("sell", "buy"):
        cap = getattr(market, f"_max_{side}", None)
        if cap is None:
            continue
        power = getattr(model, f"P_{side}_{market.name}")
        model.add_component(
            f"{side}_max_{market.name}",
            pyo.Constraint(model.T, rule=lambda m, t, power=power, cap=cap: power[t] <= cap),
        )


class Milp_DayAhead(DayAhead):
    """
    Class that represents the day ahead market for the PerfectOptimizer.
    """

    def components(self, model: pyo.ConcreteModel):
        """
        Adds the components (Sets, Variables, Parameters, Constraints) required to include this market in the ``model``.
        """
        self.name = self.__class__.__name__
        prices = self.datasets["p_pmd"]["value"].to_dict()
        energy = self.datasets["e_pmd"]["value"].to_dict()

        # Sets
        # NONE

        # Parameters
        model.add_component(
            f"p_{self.name}",
            pyo.Param(model.T, initialize=prices, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(
            f"e_{self.name}",
            pyo.Param(model.T, initialize=energy, within=pyo.Reals, mutable=False, default=0),
        )

        # Variables
        model.add_component(f"P_buy_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"P_sell_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(
            f"sell_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t] <= m.system_capacity_export
                ),
            ),
        )

        model.add_component(
            f"buy_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_buy_{self.name}")[t] <= m.system_capacity_import
                ),
            ),
        )

        # Expressions
        model.add_component(
            f"Market_output_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Power_pre_allocated_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Revenues_{self.name}",
            pyo.Expression(
                expr=sum(
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        - getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * getattr(model, f"p_{self.name}")[t]
                    * model.dt[t]
                    for t in model.T
                )
            ),
        )

    def results(self, model: pyo.ConcreteModel):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    f"p_{self.parent_name}": pyo.value(getattr(model, f"p_{self.name}")[t]),
                    f"e_{self.parent_name}": pyo.value(getattr(model, f"e_{self.name}")[t]),
                    f"P_sell_{self.parent_name}": pyo.value(
                        getattr(model, f"P_sell_{self.name}")[t]
                    ),
                    f"P_buy_{self.parent_name}": pyo.value(getattr(model, f"P_buy_{self.name}")[t]),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()

        return df


class Milp_IntraDay01(IntraDay01):
    def components(self, model: pyo.ConcreteModel):
        """
        Adds the components (Sets, Variables, Parameters, Constraints) required to include this market in the ``model``.
        """
        self.name = self.__class__.__name__
        prices = self.datasets["p_pmi1"]["value"].to_dict()
        energy = self.datasets["e_pmi1"]["value"].to_dict()

        # Sets
        # NONE

        # Parameters
        model.add_component(
            f"p_{self.name}",
            pyo.Param(model.T, initialize=prices, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(
            f"e_{self.name}",
            pyo.Param(model.T, initialize=energy, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(f"P_buy_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"P_sell_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))
        # Constraints
        model.add_component(
            f"output_market_limit_{self.name}",
            pyo.Constraint(
                model.T,
                # Power (MW) x period length (h) against the traded energy (MWh).
                rule=lambda m, t: (
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        + getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * m.dt[t]
                    <= getattr(model, f"e_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"sell_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t] <= m.system_capacity_export
                ),
            ),
        )

        model.add_component(
            f"buy_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_buy_{self.name}")[t] <= m.system_capacity_import
                ),
            ),
        )

        # Expressions
        model.add_component(
            f"Market_output_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Power_pre_allocated_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Revenues_{self.name}",
            pyo.Expression(
                expr=sum(
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        - getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * getattr(model, f"p_{self.name}")[t]
                    * model.dt[t]
                    for t in model.T
                )
            ),
        )

        add_trade_caps(self, model)

    def results(self, model: pyo.ConcreteModel):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    f"p_{self.parent_name}": pyo.value(getattr(model, f"p_{self.name}")[t]),
                    f"e_{self.parent_name}": pyo.value(getattr(model, f"e_{self.name}")[t]),
                    f"P_sell_{self.parent_name}": pyo.value(
                        getattr(model, f"P_sell_{self.name}")[t]
                    ),
                    f"P_buy_{self.parent_name}": pyo.value(getattr(model, f"P_buy_{self.name}")[t]),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()

        return df


class Milp_IntraDay02(IntraDay02):
    def components(self, model: pyo.ConcreteModel):
        """
        Adds the components (Sets, Variables, Parameters, Constraints) required to include this market in the ``model``.
        """
        self.name = self.__class__.__name__
        prices = self.datasets["p_pmi2"]["value"].to_dict()
        energy = self.datasets["e_pmi2"]["value"].to_dict()

        # Sets
        # NONE

        # Parameters
        model.add_component(
            f"p_{self.name}",
            pyo.Param(model.T, initialize=prices, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(
            f"e_{self.name}",
            pyo.Param(model.T, initialize=energy, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(f"P_buy_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"P_sell_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))
        # Constraints
        model.add_component(
            f"output_market_limit_{self.name}",
            pyo.Constraint(
                model.T,
                # Power (MW) x period length (h) against the traded energy (MWh).
                rule=lambda m, t: (
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        + getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * m.dt[t]
                    <= getattr(model, f"e_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"sell_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t] <= m.system_capacity_export
                ),
            ),
        )

        model.add_component(
            f"buy_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_buy_{self.name}")[t] <= m.system_capacity_import
                ),
            ),
        )

        # Expressions
        model.add_component(
            f"Market_output_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Power_pre_allocated_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Revenues_{self.name}",
            pyo.Expression(
                expr=sum(
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        - getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * getattr(model, f"p_{self.name}")[t]
                    * model.dt[t]
                    for t in model.T
                )
            ),
        )

        add_trade_caps(self, model)

    def results(self, model: pyo.ConcreteModel):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    f"p_{self.parent_name}": pyo.value(getattr(model, f"p_{self.name}")[t]),
                    f"e_{self.parent_name}": pyo.value(getattr(model, f"e_{self.name}")[t]),
                    f"P_sell_{self.parent_name}": pyo.value(
                        getattr(model, f"P_sell_{self.name}")[t]
                    ),
                    f"P_buy_{self.parent_name}": pyo.value(getattr(model, f"P_buy_{self.name}")[t]),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()

        return df


class Milp_IntraDay03(IntraDay03):
    def components(self, model: pyo.ConcreteModel):
        """
        Adds the components (Sets, Variables, Parameters, Constraints) required to include this market in the ``model``.
        """
        self.name = self.__class__.__name__
        prices = self.datasets["p_pmi3"]["value"].to_dict()
        energy = self.datasets["e_pmi3"]["value"].to_dict()

        # Sets
        # NONE

        # Parameters
        model.add_component(
            f"p_{self.name}",
            pyo.Param(model.T, initialize=prices, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(
            f"e_{self.name}",
            pyo.Param(model.T, initialize=energy, within=pyo.Reals, mutable=False, default=0),
        )

        model.add_component(f"P_buy_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"P_sell_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))
        # Constraints
        model.add_component(
            f"output_market_limit_{self.name}",
            pyo.Constraint(
                model.T,
                # Power (MW) x period length (h) against the traded energy (MWh).
                rule=lambda m, t: (
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        + getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * m.dt[t]
                    <= getattr(model, f"e_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"sell_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t] <= m.system_capacity_export
                ),
            ),
        )

        model.add_component(
            f"buy_mode_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_buy_{self.name}")[t] <= m.system_capacity_import
                ),
            ),
        )

        # Expressions
        model.add_component(
            f"Market_output_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Power_pre_allocated_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"P_sell_{self.name}")[t]
                    - getattr(model, f"P_buy_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Revenues_{self.name}",
            pyo.Expression(
                expr=sum(
                    (
                        getattr(model, f"P_sell_{self.name}")[t]
                        - getattr(model, f"P_buy_{self.name}")[t]
                    )
                    * getattr(model, f"p_{self.name}")[t]
                    * model.dt[t]
                    for t in model.T
                )
            ),
        )

        add_trade_caps(self, model)

    def results(self, model: pyo.ConcreteModel):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    f"p_{self.parent_name}": pyo.value(getattr(model, f"p_{self.name}")[t]),
                    f"e_{self.parent_name}": pyo.value(getattr(model, f"e_{self.name}")[t]),
                    f"P_sell_{self.parent_name}": pyo.value(
                        getattr(model, f"P_sell_{self.name}")[t]
                    ),
                    f"P_buy_{self.parent_name}": pyo.value(getattr(model, f"P_buy_{self.name}")[t]),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()

        return df


class Milp_AFRR(AFRR):
    # Variables holding the reserve offered, shared with the other reserve markets (see
    # PerfectOptimizer._add_reserve_limits).
    reserve_up = "Band_up"
    reserve_down = "Band_down"

    def components(self, model: pyo.ConcreteModel):
        """
        Adds the components (Sets, Variables, Parameters, Constraints) required to include this market in the ``model``.
        """
        self.name = self.__class__.__name__
        p_afrr_up = self.datasets["p_afrr_up"]["value"].to_dict()
        p_afrr_down = self.datasets["p_afrr_down"]["value"].to_dict()
        p_afrr_act_up = self.datasets["p_afrr_act_up"]["value"].to_dict()
        p_afrr_act_down = self.datasets["p_afrr_act_down"]["value"].to_dict()
        band_afrr_up = self.datasets["band_afrr_up"]["value"].to_dict()
        band_afrr_down = self.datasets["band_afrr_down"]["value"].to_dict()

        e_afrr_act_up, e_afrr_act_down = self._energy_activation_requirements()
        # Sets
        # NONE

        # Parameters
        model.add_component(
            f"p_up_{self.name}",
            pyo.Param(model.T, initialize=p_afrr_up, within=pyo.Reals, mutable=False, default=0),
        )
        model.add_component(
            f"p_down_{self.name}",
            pyo.Param(model.T, initialize=p_afrr_down, within=pyo.Reals, mutable=False, default=0),
        )
        model.add_component(
            f"p_act_up_{self.name}",
            pyo.Param(
                model.T, initialize=p_afrr_act_up, within=pyo.Reals, mutable=False, default=0
            ),
        )
        model.add_component(
            f"p_act_down_{self.name}",
            pyo.Param(
                model.T, initialize=p_afrr_act_down, within=pyo.Reals, mutable=False, default=0
            ),
        )
        model.add_component(
            f"band_up_{self.name}",
            pyo.Param(model.T, initialize=band_afrr_up, within=pyo.Reals, mutable=False, default=0),
        )
        model.add_component(
            f"band_down_{self.name}",
            pyo.Param(
                model.T, initialize=band_afrr_down, within=pyo.Reals, mutable=False, default=0
            ),
        )
        model.add_component(
            f"e_act_up_{self.name}",
            pyo.Param(
                model.T, initialize=e_afrr_act_up, within=pyo.Reals, mutable=False, default=0
            ),
        )
        model.add_component(
            f"e_act_down_{self.name}",
            pyo.Param(
                model.T, initialize=e_afrr_act_down, within=pyo.Reals, mutable=False, default=0
            ),
        )
        # Variables
        model.add_component(f"Band_up_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"Band_down_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"P_up_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        model.add_component(f"P_down_{self.name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))
        # Constraints
        model.add_component(
            f"band_up_market_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"Band_up_{self.name}")[t]
                    <= getattr(model, f"band_up_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"band_down_market_limit_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(model, f"Band_down_{self.name}")[t]
                    <= getattr(model, f"band_down_{self.name}")[t]
                ),
            ),
        )

        # User caps on the band. The grid and the plant limits are shared with the other reserve
        # markets (PerfectOptimizer._add_reserve_limits), not repeated here.
        if self._max_up is not None:
            model.add_component(
                f"band_up_max_{self.name}",
                pyo.Constraint(
                    model.T,
                    rule=lambda m, t: getattr(m, f"Band_up_{self.name}")[t] <= self._max_up,
                ),
            )
        if self._max_down is not None:
            model.add_component(
                f"band_down_max_{self.name}",
                pyo.Constraint(
                    model.T,
                    rule=lambda m, t: getattr(m, f"Band_down_{self.name}")[t] <= self._max_down,
                ),
            )

        model.add_component(
            f"act_up_requirement_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(m, f"P_up_{self.name}")[t]  # Var
                    == getattr(m, f"e_act_up_{self.name}")[t]  # Param from 0 to 1
                    * getattr(m, f"Band_up_{self.name}")[t]  # Var ofered act band
                ),
            ),
        )

        model.add_component(
            f"act_down_requirement_{self.name}",
            pyo.Constraint(
                model.T,
                rule=lambda m, t: (
                    getattr(m, f"P_down_{self.name}")[t]
                    == getattr(m, f"e_act_down_{self.name}")[t]
                    * getattr(m, f"Band_down_{self.name}")[t]
                ),
            ),
        )

        # Expressions
        model.add_component(
            f"Market_output_{self.name}",
            pyo.Expression(
                model.T,
                rule=lambda m, t: (
                    getattr(m, f"P_up_{self.name}")[t] - getattr(m, f"P_down_{self.name}")[t]
                ),
            ),
        )

        model.add_component(
            f"Power_pre_allocated_{self.name}", pyo.Expression(model.T, rule=lambda m, t: 0)
        )

        model.add_component(
            f"Revenues_{self.name}",
            pyo.Expression(
                expr=sum(
                    (
                        getattr(model, f"Band_up_{self.name}")[t]
                        * getattr(model, f"p_up_{self.name}")[t]
                    )
                    + (
                        getattr(model, f"Band_down_{self.name}")[t]
                        * getattr(model, f"p_down_{self.name}")[t]
                    )
                    + (
                        (
                            getattr(model, f"P_up_{self.name}")[t]
                            * getattr(model, f"p_act_up_{self.name}")[t]
                        )
                        + (
                            -getattr(model, f"P_down_{self.name}")[t]
                            * getattr(model, f"p_act_down_{self.name}")[t]
                        )
                    )
                    * model.dt[t]
                    for t in model.T
                )
            ),
        )

    def results(self, model: pyo.ConcreteModel):
        records = []

        for t in model.T:
            records.append(
                {
                    "time": t,
                    f"p_up_{self.parent_name}": pyo.value(getattr(model, f"p_up_{self.name}")[t]),
                    f"p_down_{self.parent_name}": pyo.value(
                        getattr(model, f"p_down_{self.name}")[t]
                    ),
                    f"p_act_up_{self.parent_name}": pyo.value(
                        getattr(model, f"p_act_up_{self.name}")[t]
                    ),
                    f"p_act_down_{self.parent_name}": pyo.value(
                        getattr(model, f"p_act_down_{self.name}")[t]
                    ),
                    f"band_up_{self.parent_name}": pyo.value(
                        getattr(model, f"band_up_{self.name}")[t]
                    ),
                    f"band_down_{self.parent_name}": pyo.value(
                        getattr(model, f"band_down_{self.name}")[t]
                    ),
                    f"e_act_up_{self.parent_name}": pyo.value(
                        getattr(model, f"e_act_up_{self.name}")[t]
                    ),
                    f"e_act_down_{self.parent_name}": pyo.value(
                        getattr(model, f"e_act_down_{self.name}")[t]
                    ),
                    f"Band_up_{self.parent_name}": pyo.value(
                        getattr(model, f"Band_up_{self.name}")[t]
                    ),
                    f"Band_down_{self.parent_name}": pyo.value(
                        getattr(model, f"Band_down_{self.name}")[t]
                    ),
                    f"P_up_{self.parent_name}": pyo.value(getattr(model, f"P_up_{self.name}")[t]),
                    f"P_down_{self.parent_name}": pyo.value(
                        getattr(model, f"P_down_{self.name}")[t]
                    ),
                }
            )

        df = pd.DataFrame(records).set_index("time").sort_index()

        return df


class Milp_MFRR(MFRR):
    """mFRR for the PerfectOptimizer: offers decided by the model, paid only when activated."""

    # Variables holding the reserve offered, shared with the other reserve markets (see
    # PerfectOptimizer._add_reserve_limits).
    reserve_up = "Offer_up"
    reserve_down = "Offer_down"

    def components(self, model: pyo.ConcreteModel):
        """
        Adds the components (Sets, Variables, Parameters, Constraints) required to include this market in the ``model``.
        """
        self.name = self.__class__.__name__
        name = self.name
        p_act_up = self.datasets["p_mfrr_act_up"]["value"].to_dict()
        p_act_down = self.datasets["p_mfrr_act_down"]["value"].to_dict()
        share_up, share_down = self._energy_activation_requirements()

        def param(values):
            return pyo.Param(model.T, initialize=values, within=pyo.Reals, mutable=False, default=0)

        model.add_component(f"p_act_up_{name}", param(p_act_up))
        model.add_component(f"p_act_down_{name}", param(p_act_down))
        model.add_component(f"e_act_up_{name}", param(share_up["value"].to_dict()))
        model.add_component(f"e_act_down_{name}", param(share_down["value"].to_dict()))

        for variable in ("Offer_up", "Offer_down", "P_up", "P_down"):
            model.add_component(f"{variable}_{name}", pyo.Var(model.T, domain=pyo.NonNegativeReals))

        offer_up = getattr(model, f"Offer_up_{name}")
        offer_down = getattr(model, f"Offer_down_{name}")
        p_up = getattr(model, f"P_up_{name}")
        p_down = getattr(model, f"P_down_{name}")
        share_up_param = getattr(model, f"e_act_up_{name}")
        share_down_param = getattr(model, f"e_act_down_{name}")
        price_up = getattr(model, f"p_act_up_{name}")
        price_down = getattr(model, f"p_act_down_{name}")

        if self._max_up is not None:
            model.add_component(
                f"offer_up_max_{name}",
                pyo.Constraint(model.T, rule=lambda m, t: offer_up[t] <= self._max_up),
            )
        if self._max_down is not None:
            model.add_component(
                f"offer_down_max_{name}",
                pyo.Constraint(model.T, rule=lambda m, t: offer_down[t] <= self._max_down),
            )

        model.add_component(
            f"act_up_requirement_{name}",
            pyo.Constraint(model.T, rule=lambda m, t: p_up[t] == share_up_param[t] * offer_up[t]),
        )
        model.add_component(
            f"act_down_requirement_{name}",
            pyo.Constraint(
                model.T, rule=lambda m, t: p_down[t] == share_down_param[t] * offer_down[t]
            ),
        )

        # Expressions required by PerfectOptimizer
        model.add_component(
            f"Market_output_{name}",
            pyo.Expression(model.T, rule=lambda m, t: p_up[t] - p_down[t]),
        )
        model.add_component(
            f"Power_pre_allocated_{name}", pyo.Expression(model.T, rule=lambda m, t: 0)
        )
        # Only the activated energy is paid (no band payment).
        model.add_component(
            f"Revenues_{name}",
            pyo.Expression(
                expr=sum(
                    (p_up[t] * price_up[t] - p_down[t] * price_down[t]) * model.dt[t]
                    for t in model.T
                )
            ),
        )

    def results(self, model: pyo.ConcreteModel):
        names = ("p_act_up", "p_act_down", "e_act_up", "e_act_down", "Offer_up", "Offer_down",
                 "P_up", "P_down")  # fmt: skip
        records = [
            {
                "time": t,
                **{
                    f"{v}_{self.parent_name}": pyo.value(getattr(model, f"{v}_{self.name}")[t])
                    for v in names
                },
            }
            for t in model.T
        ]
        return pd.DataFrame(records).set_index("time").sort_index()
