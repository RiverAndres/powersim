"""PerfectOptimizer.solve(solver_options=..., tee=...): HiGHS options, time limit, metadata."""

import numpy as np
import pytest
from conftest import make_day_ahead

from powersim import Battery, PerfectOptimizer, System


def make_optimizer(days: int = 1, hard: bool = False) -> PerfectOptimizer:
    system = System(capacity_buy=5, capacity_sell=5, efficiency=0.98)
    # Cycle limits alone keep the model an LP: resting_period adds the mode binaries.
    battery = {"max_cycles_day": 1, "resting_period": 1.0} if hard else {}
    system.add_module(Battery(capacity=10, rte=0.9, c_rate=0.5, name="b", **battery))
    prices = list(np.random.default_rng(1).normal(60, 40, 24 * days))
    return PerfectOptimizer(system, [make_day_ahead(prices)])


def test_default_solver_options_are_stored():
    optimizer = make_optimizer().solve(tee=False)

    params = optimizer.results.metadata["optimizer_params"]
    assert params["solver_options"] == {
        "mip_rel_gap": 0.01,
        "parallel": "off",
        "threads": 12,
        "mip_heuristic_effort": 0.5,
    }
    solver = optimizer.results.metadata["solver"]
    assert solver["build_time_s"] > 0 and solver["solve_time_s"] > 0


def test_solver_options_override_the_defaults():
    # A week: tiny models solved without LP iterations hit a Pyomo 6.9.5 bug
    # (iteration_count = -1 rejected).
    optimizer = make_optimizer(days=7).solve(
        solver_options={"threads": 2, "mip_rel_gap": 0.001}, tee=False
    )

    options = optimizer.results.metadata["optimizer_params"]["solver_options"]
    assert options["threads"] == 2 and options["mip_rel_gap"] == 0.001
    assert options["parallel"] == "off"


def test_user_heuristic_effort_overrides_the_default():
    optimizer = make_optimizer(days=7, hard=True).solve(
        solver_options={"mip_heuristic_effort": 0.1}, tee=False
    )

    options = optimizer.results.metadata["optimizer_params"]["solver_options"]
    assert options["mip_heuristic_effort"] == 0.1


def test_tee_false_prints_no_solver_log(capfd):
    make_optimizer().solve(tee=False)

    assert "HiGHS" not in capfd.readouterr().out


def test_time_limit_uses_the_best_solution_found():
    """A hard case (mode binaries, zero gap) stopped by time: the best solution found is kept
    (at worst the idle battery, objective 0), with a warning, instead of raising."""
    optimizer = make_optimizer(days=120, hard=True)

    with pytest.warns(UserWarning, match="Time limit reached"):
        optimizer.solve(solver_options={"time_limit": 3, "mip_rel_gap": 0.0}, tee=False)

    solver = optimizer.results.metadata["solver"]
    assert solver["termination_condition"] == "maxTimeLimit"
    assert solver["objective"] >= 0
    assert solver["best_bound"] >= solver["objective"]
    assert optimizer.results.operation_timeseries is not None


def test_threads_can_change_between_solves_in_one_process():
    """HiGHS keeps its thread pool per process: changing ``threads`` must not break the solve."""
    make_optimizer(days=7).solve(solver_options={"threads": 4}, tee=False)
    optimizer = make_optimizer(days=7).solve(solver_options={"threads": 2}, tee=False)

    assert optimizer.results.metadata["solver"]["termination_condition"] == "optimal"
