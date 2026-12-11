import pandas as pd
import pyomo.environ as pyo

from ..assets.modules import System
from ..markets.markets import AFRR, MFRR, Market
from ..runs._series import FLOW_COLUMNS, energy_flows


class SimulationResult:
    """Operation time series of a solved model (``operation_timeseries``), the table a run
    stores (``to_run``). The dashboard is the only viewer: it reads saved runs, so this class
    only builds the series a run needs. Signs: import, battery charge, buys and downward
    reserve are negative."""

    def __init__(
        self,
        optimizer_name: str,
        markets: list[Market],
        system: System,
        simulation: pyo.ConcreteModel,
        metadata: dict | None = None,
    ):
        self.optimizer_name = optimizer_name
        self.markets = markets
        self.system = system
        self.simulation = simulation
        # Optimizer parameters and solver information (status, objective, time...), if provided.
        self.metadata = metadata or {}

        system_results = system.results(simulation)
        self.dt = system_results["dt"]
        series = pd.DataFrame(index=system_results.index)

        # P_export / P_import are read at the meter, after System.efficiency. Netted per period:
        # if the model exports and imports in the same period, only the net is kept (see
        # .claude/TODO.md, "Simultaneous import and export at the meter").
        export, imported = _net(system_results["P_grid_export"], system_results["P_grid_import"])
        series["P_system_import"] = imported
        series["P_system_export"] = export

        generators = [generator.results(simulation) for generator in system.generators]
        # PV available after the inverter, and what the inverter limit cut before it (an input,
        # not a decision of the model).
        series["P_generation"] = sum((g["P_gen"] for g in generators), start=0.0)
        series["P_clipping"] = sum((g["P_clipping"] for g in generators), start=0.0)
        for column in ("P_excess", "P_excess_forced", "P_excess_voluntary"):
            series[column] = system_results[column]

        # Netted per battery, then added up.
        batteries = [battery.results(simulation) for battery in system.batteries]
        netted = [_net(b["P_discharge"], b["P_charge"]) for b in batteries]
        series["P_storage_charge"] = sum((charge for _, charge in netted), start=0.0)
        series["P_storage_discharge"] = sum((discharge for discharge, _ in netted), start=0.0)

        # PV -> battery, PV -> grid and grid -> battery, from the netted series above.
        flows = energy_flows(series)
        for column in FLOW_COLUMNS:
            series[column] = flows[column]

        for battery, results in zip(system.batteries, batteries, strict=True):
            for column in ("SOC", "charge", "discharge", "rest", "RSOC", "cycles"):
                series[f"{column}_{battery.name}"] = results[column]

        for market in markets:
            columns = _market_columns(market, market.results(simulation), self.dt)
            for column, values in columns.items():
                series[column] = values

        # Cycles per period are small (~0.03 per quarter-hour): rounding them to 4 decimals would
        # add up to a visible error over a year, so they keep full precision.
        cycles = [c for c in series if c.startswith("cycles_")]
        self.operation_timeseries = series.round(decimals=4)
        self.operation_timeseries[cycles] = series[cycles]

    def to_run(self, label: str | None = None, tags: list[str] | None = None):
        """
        Standardized, optimizer-independent export of this simulation.

        Returns a :class:`powersim.runs.SimulationRun`; call ``run.save()`` to store it on disk.
        """
        from ..runs.run import SimulationRun

        return SimulationRun.from_result(self, label=label, tags=tags)


def _net(positive: pd.Series, negative: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Two opposite powers (both >= 0) netted per period: (positive part, negative part of
    ``positive - negative``), the second <= 0; at most one of them is not 0."""
    net = positive - negative
    return net.clip(lower=0), net.clip(upper=0)


def _market_columns(market: Market, results: pd.DataFrame, dt: pd.Series) -> dict:
    """Run series of one market (suffix ``_<parent_name>``): prices, powers, energies (power x
    dt) and revenues. Downward / buy powers and energies are negative; aFRR band revenue is
    band x price, without dt (EUR/MW per period)."""
    name = market.parent_name

    def col(column: str) -> pd.Series:
        return results[f"{column}_{name}"]

    if isinstance(market, AFRR | MFRR):
        e_up, e_down = col("P_up") * dt, -col("P_down") * dt

    if isinstance(market, AFRR):
        b_band_up = col("Band_up") * col("p_up")
        b_band_down = col("Band_down") * col("p_down")
        b_act_up, b_act_down = e_up * col("p_act_up"), e_down * col("p_act_down")
        columns = {
            "p_up": col("p_up"),
            "p_down": col("p_down"),
            "p_act_up": col("p_act_up"),
            "p_act_down": col("p_act_down"),
            "Band_up": col("Band_up"),
            "Band_down": -col("Band_down"),
            "P_up": col("P_up"),
            "P_down": -col("P_down"),
            "E_up": e_up,
            "E_down": e_down,
            "B_band_up": b_band_up,
            "B_band_down": b_band_down,
            "B_act_up": b_act_up,
            "B_act_down": b_act_down,
            "B_benefit": b_band_up + b_band_down + b_act_up + b_act_down,
        }
    elif isinstance(market, MFRR):
        # Only the activated energy is paid (no band).
        b_act_up, b_act_down = e_up * col("p_act_up"), e_down * col("p_act_down")
        columns = {
            "p_act_up": col("p_act_up"),
            "p_act_down": col("p_act_down"),
            "Offer_up": col("Offer_up"),
            "P_up": col("P_up"),
            "P_down": -col("P_down"),
            "E_up": e_up,
            "E_down": e_down,
            "B_act_up": b_act_up,
            "B_act_down": b_act_down,
            "B_benefit": b_act_up + b_act_down,
            "Offer_down": -col("Offer_down"),
        }
    else:
        e_sell, e_buy = col("P_sell") * dt, -col("P_buy") * dt
        b_sell, b_buy = e_sell * col("p"), e_buy * col("p")
        columns = {
            "p": col("p"),
            "P_sell": col("P_sell"),
            "P_buy": -col("P_buy"),
            "E_sell": e_sell,
            "E_buy": e_buy,
            "B_sell": b_sell,
            "B_buy": b_buy,
            "B_benefit": b_sell + b_buy,
        }
    return {f"{column}_{name}": values for column, values in columns.items()}
