"""Presetup report: what PerfectOptimizer did to the inputs, optionally printed by solve()."""

import numpy as np
import pandas as pd
import pytest
from conftest import make_afrr, make_day_ahead, series, time_index

from powersim import Battery, IntraDay01, PerfectOptimizer, Photovoltaic, System
from powersim.optimizers.presetup import PresetupReport, format_report


def make_system(battery: bool = True, pv: bool = True) -> System:
    system = System(capacity_buy=5, capacity_sell=5, efficiency=0.98)
    if battery:
        system.add_module(Battery(capacity=20, rte=0.9, c_rate=0.25, name="bess"))
    if pv:
        profile = pd.Series([0.0, 3.0, 6.0, 2.0], index=time_index(4))
        system.add_module(Photovoltaic.from_profile(profile, peak_power=6.5, name="pv"))
    return system


def make_intraday_half_covered() -> IntraDay01:
    """Covers hours 1 and 2 of 4: 8 quarter-hours not published."""
    intraday = IntraDay01()
    hours = time_index(4)[1:3]
    intraday.datasets = {"p_pmi1": series(hours, 50), "e_pmi1": series(hours, 100)}
    return intraday


def presetup(system, markets) -> PresetupReport:
    optimizer = PerfectOptimizer(system, markets)
    optimizer._presetup()
    return optimizer.presetup_report


def test_report_of_a_plant_with_battery_pv_and_three_markets():
    afrr = make_afrr(time_index(4), p_up=40, p_down=8, p_act_up=100, band_up=50, e_act_up=20)
    markets = [make_intraday_half_covered(), make_day_ahead([10, 20, 30, 40]), afrr]

    report = presetup(make_system(), markets)

    assert report.system["max_sell_min"] == pytest.approx(0.98 * 5)  # battery only, no sun
    assert report.system["max_sell_max"] == pytest.approx(5)
    assert report.system["sell_at_connection"] == 12  # 3 sunny hours reach the 5 MW connection
    assert report.system["max_buy"] == pytest.approx(5)
    assert report.system["buy_limited_by"] == "connection"  # 5 MW < 5 MW / 0.98
    assert report.modules["bess"] == {"type": "Battery", "power": 5.0, "capacity": 20.0}
    pv = report.modules["pv"]
    assert pv["source"] == "profile" and not pv["typical_year"] and pv["years"] == []
    assert pv["energy"] == pytest.approx(11) and pv["max_power"] == pytest.approx(6)

    assert list(report.markets) == ["DayAhead", "IntraDay01", "AFRR"]  # clearing order
    assert report.markets["IntraDay01"]["p_pmi1"]["zero_filled"] == 8
    assert report.markets["DayAhead"]["p_pmd"]["zero_filled"] == 0
    assert report.markets["AFRR"]["p_afrr_up"]["conversion"] == "spread"
    assert report.other["periods"] == 16
    assert report.other["start"] == "2025-01-01T00:00:00+00:00"
    assert report.other["end"] == "2025-01-01T04:00:00+00:00"
    assert report.other["clearing_order"] == ["DayAhead", "IntraDay01", "AFRR"]
    assert report.other["reordered"]


def test_without_batteries_the_plant_cannot_buy():
    report = presetup(make_system(battery=False), [make_day_ahead([10, 20, 30, 40])])

    assert report.system["max_buy"] == 0
    assert report.system["buy_limited_by"] == "no batteries"
    assert not report.other["reordered"]
    assert "buy limit at the meter: 0 MW (no batteries)" in str(report)


def test_a_non_leap_typical_year_on_a_leap_day_is_reported():
    """A whole 2023-style year (no 29 February) simulated on 2024-02-29."""
    pv = Photovoltaic.from_profile(np.full(8760, 1.0), peak_power=2, name="pv")
    system = make_system(pv=False)
    system.add_module(pv)
    index = pd.date_range("2024-02-29", periods=4, freq="1h", tz="UTC")
    market = make_day_ahead([10, 20, 30, 40])
    market.datasets = {name: frame.set_axis(index) for name, frame in market.datasets.items()}

    module = presetup(system, [market]).modules["pv"]

    assert module["typical_year"] and module["years"] == [2024]
    assert module["feb29_from_feb28"]
    assert "typical year laid on 2024 (29 February takes 28 February)" in format_report(
        presetup(system, [market]).to_dict()
    )


def test_text_has_the_system_markets_and_other_blocks():
    text = str(presetup(make_system(), [make_intraday_half_covered(), make_day_ahead([1] * 4)]))
    lines = text.splitlines()

    assert lines[:2] == ["Presetup", "System:"]
    assert lines.index("System:") < lines.index("Markets:") < lines.index("Other:")
    assert "  bess (Battery): 5 MW, 20 MWh" in lines
    assert "  IntraDay01:" in lines
    assert "    p_pmi1: 1 h -> 15 min, repeated; 8 quarter-hours not published, set to 0" in lines
    assert lines[-2:-1] == ["Other:"]  # only the model index after it
    assert "Clearing order" not in text


@pytest.mark.parametrize("print_presetup", [True, False])
def test_solve_prints_the_report_only_when_asked(print_presetup, capsys):
    optimizer = PerfectOptimizer(make_system(), [make_day_ahead([10, 20, 30, 40])])
    optimizer.solve(tee=False, print_presetup=print_presetup)

    printed = capsys.readouterr().out
    assert ("Presetup\nSystem:" in printed) == print_presetup
    assert optimizer.presetup_report is not None  # kept either way
