"""Former known bugs outside aFRR (fixed 2026-11-13) and the ones still open.

Open bugs are xfail(strict=True): remove the marker when fixing them.
"""

import pytest
from conftest import make_day_ahead
from pyomo.repn import generate_standard_repn

from powersim import Battery, PerfectOptimizer, Photovoltaic, System


def build_model(battery: Battery, periods: int = 8):
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1.0)
    system.add_module(battery)
    return PerfectOptimizer(system, [make_day_ahead([50] * periods)])._model_setup()


def test_photovoltaic_accepts_name_and_parameters():
    pv = Photovoltaic(peak_power=1, latitude=40, longitude=-3, name="pv")
    assert pv.name == "pv"


def test_rsoc_max_uses_upper_bound():
    battery = Battery(capacity=10, rte=1, c_rate=0.5, rsoc=(0.2, 0.6, "monthly"), name="b")
    model = build_model(battery)

    constraint = next(iter(model.rsoc_max_b.values()))
    repn = generate_standard_repn(constraint.body)
    rest_coefs = [
        abs(coef / model.dt[var.index()[1]])
        for var, coef in zip(repn.linear_vars, repn.linear_coefs, strict=True)
        if var.parent_component() is model.rest
    ]
    assert rest_coefs
    assert rest_coefs == pytest.approx([0.6] * len(rest_coefs))


def test_unknown_optimizer_argument_gives_clear_error():
    system = System(capacity_buy=10, capacity_sell=10, efficiency=1.0)
    with pytest.raises(TypeError, match="PerfectOptimizer"):
        PerfectOptimizer(system, [make_day_ahead([50] * 4)], unknown_option=1)


def test_photovoltaic_without_name_needs_its_parameters():
    with pytest.raises(ValueError, match="required when name is not given"):
        Photovoltaic(peak_power=1, latitude=40)
    assert Photovoltaic(name="from_file").name == "from_file"
    assert Photovoltaic(peak_power=1, latitude=40, longitude=-3).name == "PV1LAT40LON-3"
