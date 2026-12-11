"""
powersim: simulate energy assets operating in electricity markets and measure the value they
capture (for now, the Spanish market).

A simulation has three parts:

1. **The plant**: a :class:`System` (grid connection) with its modules, :class:`Battery` and
   :class:`Photovoltaic`.
2. **The markets**: :class:`DayAhead`, :class:`IntraDay01` to :class:`IntraDay03`,
   :class:`AFRR` and :class:`MFRR`, filled with ESIOS data (the Spanish system operator's
   data portal) by ``get_info``. Downloading needs an ESIOS token: pass ``esios_token=...`` or
   set the ``ESIOS_API_KEY`` environment variable.
3. **The optimizer**: :class:`PerfectOptimizer` decides how the plant operates in every market
   with perfect foresight of prices and activations, which gives an upper bound on the value,
   not a realistic operation.

Example::

    import powersim as ps

    system = ps.System(capacity_buy=5, capacity_sell=5, efficiency=0.98)
    system.add_module(ps.Battery(capacity=20, rte=0.9, c_rate=0.25))
    markets = [ps.DayAhead().get_info("2025-01-01", "2025-01-31T23:59")]
    optimizer = ps.PerfectOptimizer(system, markets).solve()
    optimizer.results.to_run(label="example").save()  # saved under ./runs/

A saved simulation (:class:`SimulationRun`) gets its derived indicators when it is saved;
:func:`list_runs` lists the saved runs, :func:`update_runs` adds or refreshes the indicators of
older runs and :func:`load_derived` reads them.
"""

# The only place to bump the version (pyproject.toml and the dashboard read it from here).
__version__ = "0.2.0"

from .assets import Battery, Photovoltaic, System
from .markets import AFRR, MFRR, DayAhead, IntraDay01, IntraDay02, IntraDay03, MarketDataError
from .optimizers import PerfectOptimizer
from .runs import SimulationRun, list_runs, load_derived, update_runs

__all__ = [
    "__version__",
    "DayAhead",
    "IntraDay01",
    "IntraDay02",
    "IntraDay03",
    "AFRR",
    "MFRR",
    "MarketDataError",
    "System",
    "Photovoltaic",
    "Battery",
    "PerfectOptimizer",
    "SimulationRun",
    "list_runs",
    "load_derived",
    "update_runs",
]
