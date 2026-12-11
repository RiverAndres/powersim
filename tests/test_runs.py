"""SimulationRun: standardized export, save/load round trip, KPIs and catalog."""

import pandas as pd
import pytest
from conftest import TOL, make_afrr, make_day_ahead, time_index

from powersim import Battery, PerfectOptimizer, SimulationRun, System, list_runs
from powersim.runs._series import energy_flows

RUN_FILES = {
    "manifest.json",
    "inputs.json",
    "solver.json",
    "kpis.json",
    "timeseries.parquet",
    "market_data.parquet",
}


def solve_known_case(with_afrr: bool = False) -> PerfectOptimizer:
    """RTE = 1 battery, 4 h at 10 EUR/MWh then 4 h at 100 EUR/MWh: exactly one cycle, 900 EUR."""
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1.0)
    system.add_module(Battery(capacity=10, rte=1.0, c_rate=0.25, name="b"))
    markets = [make_day_ahead([10] * 4 + [100] * 4)]
    if with_afrr:
        markets.append(make_afrr(time_index(8), p_up=5))
    return PerfectOptimizer(system, markets).solve()


@pytest.fixture(scope="module")
def known_run() -> SimulationRun:
    return solve_known_case().results.to_run(label="Known case", tags=["test"])


@pytest.fixture(scope="module")
def afrr_run() -> SimulationRun:
    return solve_known_case(with_afrr=True).results.to_run(label="With aFRR")


def assert_same_run(a: SimulationRun, b: SimulationRun):
    assert a.manifest == b.manifest
    assert a.inputs == b.inputs
    assert a.solver == b.solver
    assert a.kpis == b.kpis
    pd.testing.assert_frame_equal(a.timeseries, b.timeseries)
    pd.testing.assert_frame_equal(a.market_data, b.market_data)


@pytest.mark.parametrize("run_fixture", ["known_run", "afrr_run"])
def test_save_and_load_round_trip(run_fixture, request, tmp_path):
    run = request.getfixturevalue(run_fixture)
    path = run.save(tmp_path)

    assert {p.name for p in path.iterdir()} == RUN_FILES | {"derived"}
    assert_same_run(SimulationRun.load(path), run)


def test_kpis_of_known_case(known_run):
    kpis = known_run.kpis

    assert kpis["revenue_total"] == pytest.approx(900, abs=TOL)
    assert kpis["revenue_by_market"] == {"DayAhead": pytest.approx(900, abs=TOL)}
    assert kpis["energy_charged_MWh"] == pytest.approx(10, abs=TOL)
    assert kpis["energy_discharged_MWh"] == pytest.approx(10, abs=TOL)
    assert kpis["equivalent_cycles"] == pytest.approx(1, abs=TOL)
    assert kpis["excess_energy_MWh"] == pytest.approx(0, abs=TOL)


def test_equivalent_cycles_count_the_cell_energy_as_the_model():
    """rte 0.81 (0.9 each way): 9 MWh enter the cells and 9 MWh leave them (8.1 MWh reach the
    meter). Cell energy / (2 x 10 MWh) = 0.9 cycles; discharged / capacity would give 0.81."""
    system = System(capacity_buy=100, capacity_sell=100, efficiency=1.0)
    system.add_module(Battery(capacity=10, rte=0.81, c_rate=1, name="b"))
    run = PerfectOptimizer(system, [make_day_ahead([0, 1000])]).solve().results.to_run()

    assert run.kpis["equivalent_cycles"] == pytest.approx(0.9, abs=1e-6)
    stored = run.timeseries[run.timeseries["variable"] == "cycles_b"]["value"]
    assert stored.sum() == pytest.approx(0.9, abs=1e-6)  # full precision, not rounded


def test_revenue_by_market_adds_up_to_objective(afrr_run):
    kpis = afrr_run.kpis
    assert set(kpis["revenue_by_market"]) == {"DayAhead", "AFRR"}
    assert sum(kpis["revenue_by_market"].values()) == pytest.approx(kpis["revenue_total"], abs=1e-3)


def test_inputs_and_solver_are_recorded(afrr_run):
    inputs = afrr_run.inputs
    assert inputs["system"]["capacity_sell"] == 10
    assert inputs["batteries"][0]["name"] == "b"
    assert [m["type"] for m in inputs["markets"]] == ["DayAhead", "AFRR"]
    assert inputs["period"]["n_periods"] == 32  # 8 hours, quarter-hourly model
    assert inputs["period"]["dt_hours"] == [0.25]
    assert inputs["optimizer_params"] == {
        "solver_name": "highs",
        "precision": 1,
        "solver_options": {
            "mip_rel_gap": 0.01,
            "parallel": "off",
            "threads": 12,
            "mip_heuristic_effort": 0.5,
        },
    }

    assert afrr_run.solver["termination_condition"] == "optimal"
    assert afrr_run.solver["objective"] == pytest.approx(afrr_run.kpis["revenue_total"])


def test_realized_activations_are_stored(afrr_run):
    afrr_datasets = set(afrr_run.market_data.query("market == 'AFRR'")["dataset"])
    assert {"e_act_up_realized", "e_act_down_realized"} <= afrr_datasets


def test_timeseries_wide_keeps_column_order(known_run):
    wide = known_run.timeseries_wide()
    assert list(wide.columns[:3]) == ["P_system_import", "P_system_export", "P_generation"]
    assert len(wide) == 32  # 8 hours, quarter-hourly model


def test_save_never_overwrites(tmp_path):
    optimizer = solve_known_case()
    first = optimizer.results.to_run(label="same").save(tmp_path)
    second = optimizer.results.to_run(label="same").save(tmp_path)

    assert first != second
    assert len(list(tmp_path.iterdir())) == 2


def test_list_runs(known_run, afrr_run, tmp_path):
    known_run.save(tmp_path)
    afrr_run.save(tmp_path)
    (tmp_path / "not_a_run").mkdir()

    catalog = list_runs(tmp_path)

    assert len(catalog) == 2
    assert catalog["created_at"].is_monotonic_decreasing
    assert set(catalog["label"]) == {"Known case", "With aFRR"}
    afrr_row = catalog.set_index("label").loc["With aFRR"]
    assert afrr_row["markets"] == ["DayAhead", "AFRR"]
    assert "revenue_AFRR" in catalog.columns


def test_list_runs_of_empty_folder(tmp_path):
    assert list_runs(tmp_path).empty


def _flows(**columns):
    data = pd.DataFrame(columns, index=time_index(len(next(iter(columns.values())))))
    return energy_flows(data)


def test_energy_flows_cases():
    # Charging while exporting, discharging, charging while importing, idle.
    flows = _flows(
        P_generation=[10.0, 6.0, 1.0, 4.0],
        P_excess=[1.0, 0.0, 0.0, 0.0],
        P_storage_charge=[-4.0, 0.0, -5.0, 0.0],
        P_storage_discharge=[0.0, 5.0, 0.0, 0.0],
    )
    assert flows["P_flow_pv_battery"].tolist() == pytest.approx([4.0, 0.0, 1.0, 0.0])
    assert flows["P_flow_pv_grid"].tolist() == pytest.approx([5.0, 6.0, 0.0, 4.0])
    assert flows["P_flow_grid_battery"].tolist() == pytest.approx([0.0, 0.0, 4.0, 0.0])


def test_energy_flows_close_the_charge_and_the_pv():
    # The meter does not enter: whatever it reads (efficiency, energy burned importing and
    # exporting at once), the charge and the PV used are split exactly.
    flows = _flows(
        P_generation=[5.0, 1.0],
        P_storage_charge=[-3.0, -5.0],
        P_system_export=[1.5, 0.0],
        P_system_import=[0.0, -4.5],
    )
    charge = flows["P_flow_pv_battery"] + flows["P_flow_grid_battery"]
    assert charge.tolist() == pytest.approx([3.0, 5.0])
    pv = flows["P_flow_pv_battery"] + flows["P_flow_pv_grid"]
    assert pv.tolist() == pytest.approx([5.0, 1.0])


def test_energy_flows_without_pv_or_battery():
    assert (_flows(P_system_export=[0.0, 0.0]) == 0).all().all()
    battery_only = _flows(P_storage_charge=[-2.0, 0.0], P_storage_discharge=[0.0, 3.0])
    assert battery_only["P_flow_grid_battery"].tolist() == pytest.approx([2.0, 0.0])
    assert (battery_only[["P_flow_pv_battery", "P_flow_pv_grid"]] == 0).all().all()
