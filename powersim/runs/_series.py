"""Small helpers on a run's wide time series and inputs, shared by indicators and the dashboard.

Pure pandas, no plotting. The period length is always taken from the time index (runs may mix
15-minute and hourly periods).
"""

import pandas as pd


def period_hours(index: pd.DatetimeIndex) -> pd.Series:
    """Length of each period in hours (the last one repeats the previous)."""
    if len(index) < 2:
        return pd.Series(1.0, index=index)
    hours = pd.Series(index, index=index).diff().shift(-1).dt.total_seconds() / 3600
    return hours.fillna(hours.iloc[-2])


def energy(data: pd.DataFrame, variable: str) -> float:
    """Absolute energy (MWh) of a power variable over the run (power × period length)."""
    if variable not in data:
        return 0.0
    return abs(float((data[variable] * period_hours(data.index)).sum()))


# Energy flows per period (``energy_flows``), MW, positive (the direction is in the name),
# measured at the plant's internal node (modules side). Stored in runs of schema 7+.
FLOW_COLUMNS = (
    "P_flow_pv_battery",
    "P_flow_pv_grid",
    "P_flow_grid_battery",
)


def energy_flows(data: pd.DataFrame) -> pd.DataFrame:
    """PV -> battery, PV -> grid and grid -> battery per period (MW, ``FLOW_COLUMNS``), from the
    netted series of the run (user, 2026-12-11; one battery per system).

    Balance of the modules at the internal node, with G = ``P_generation`` − ``P_excess`` and
    P_bat = ``P_storage_discharge`` + ``P_storage_charge`` (+ discharge, − charge):

    - PV: G = P_pv→bat + P_pv→grid
    - battery: P_bat = P_bat↔grid − P_pv→bat (P_bat↔grid + to the grid, − from it)
    - grid: P_grid = G + P_bat = P_pv→grid + P_bat↔grid

    The meter nets import and export, so the PV does not go to the grid while the grid charges
    the battery: P_pv→grid = min(max(P_grid, 0), G), then P_pv→bat = G − P_pv→grid and
    P_grid→bat = max(P_pv→grid − P_grid, 0). P_grid is taken at the internal node (from the
    balance itself), not at the meter: ``System.efficiency`` and the energy the model burns by
    importing and exporting at once lie between the node and the meter, so they are connection
    losses, and P_pv→bat + P_grid→bat is always the battery charge. Missing series count as 0.
    """

    def series(column):
        if column not in data:
            return pd.Series(0.0, index=data.index)
        return data[column].astype(float)

    pv = (series("P_generation") - series("P_excess")).clip(lower=0)
    battery = series("P_storage_discharge") + series("P_storage_charge")
    grid = pv + battery
    pv_to_grid = pd.concat([grid.clip(lower=0), pv], axis=1).min(axis=1)
    pv_to_battery = pv - pv_to_grid
    grid_to_battery = (pv_to_grid - grid).clip(lower=0)
    flows = (pv_to_battery, pv_to_grid, grid_to_battery)
    return pd.DataFrame(dict(zip(FLOW_COLUMNS, flows, strict=True)), index=data.index)


def run_flows(data: pd.DataFrame) -> pd.DataFrame:
    """The energy flows of a run (``FLOW_COLUMNS``): the stored ones (schema 7+) or, for older
    runs, computed with ``energy_flows`` from its series."""
    if all(column in data for column in FLOW_COLUMNS):
        return data[list(FLOW_COLUMNS)].abs()
    return energy_flows(data)


def system_efficiency(inputs: dict | None) -> float:
    """``System.efficiency`` of the run inputs (every run stores it); 1 without inputs."""
    efficiency = ((inputs or {}).get("system") or {}).get("efficiency")
    return float(efficiency) if efficiency else 1.0


def plant_cycles(data: pd.DataFrame, inputs: dict) -> pd.Series:
    """Equivalent full cycles of the plant in each period, as the model counts them.

    Each battery: energy through its cells over twice its capacity (``Battery.equivalent_cycles``,
    stored as ``cycles_<battery>`` since run schema 4). Several batteries: capacity-weighted
    mean (all the cell energy over twice the total capacity). Older runs fall back to
    ``|ΔSOC| / 2`` from ``SOC_<battery>`` (the first period from ``soc_initial``), the same value
    unless the battery charged and discharged at once. Empty when there is no battery or no data.
    """
    empty = pd.Series(dtype=float, index=data.index[:0])
    batteries = [b for b in inputs.get("batteries", []) if b.get("capacity")]
    total = sum(b["capacity"] for b in batteries)
    if not total:
        return empty
    weighted = pd.Series(0.0, index=data.index)
    for battery in batteries:
        name = battery.get("name")
        if f"cycles_{name}" in data:
            cycles = data[f"cycles_{name}"]
        elif f"SOC_{name}" in data:
            soc = data[f"SOC_{name}"]
            cycles = (soc - soc.shift(1).fillna(battery.get("soc_initial") or 0.0)).abs() / 2
        else:
            return empty
        weighted += cycles * battery["capacity"]
    return weighted / total


def plant_ratings(inputs: dict) -> dict:
    """Rated PV peak power (MW), battery power (MW) and capacity (MWh); None when unknown.

    Several batteries or generators are summed.
    """
    batteries = inputs.get("batteries", [])
    return {
        "pv_peak": sum_known(g.get("peak_power") for g in inputs.get("generators", [])),
        "battery_power": sum_known(battery_power(b) for b in batteries),
        "battery_capacity": sum_known(b.get("capacity") for b in batteries),
    }


def battery_ratings(inputs: dict) -> dict:
    """Battery figures used by the indicators (None when there is no battery).

    ``power`` (MW) and ``capacity`` (MWh) are summed over batteries; ``rte``, ``soc_min``
    (1 − DoD) and ``soc_max`` are capacity-weighted; ``max_cycles_day`` is the strictest limit.
    """
    batteries = [b for b in inputs.get("batteries", []) if b.get("capacity")]
    ratings = plant_ratings(inputs)
    capacity = ratings["battery_capacity"]

    def weighted(key, default):
        values = [(b.get(key), b["capacity"]) for b in batteries]
        values = [(v if v is not None else default, c) for v, c in values]
        return sum(v * c for v, c in values) / capacity if capacity and values else None

    limits = [b["max_cycles_day"] for b in batteries if b.get("max_cycles_day")]
    return {
        "power": ratings["battery_power"],
        "capacity": capacity,
        "rte": weighted("rte", None) if all(b.get("rte") for b in batteries) else None,
        "soc_min": 1 - weighted("dod", 1.0) if batteries else None,
        "soc_max": weighted("soc_max", 1.0),
        "max_cycles_day": min(limits) if limits else None,
    }


def battery_power(battery: dict):
    """Rated power of one battery: ``max_power_output``, else capacity × c-rate."""
    if battery.get("max_power_output") is not None:
        return battery["max_power_output"]
    if battery.get("capacity") is not None and battery.get("c_rate") is not None:
        return battery["capacity"] * battery["c_rate"]
    return None


def sum_known(values):
    """Sum of the values that are not None (None if all are)."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None
