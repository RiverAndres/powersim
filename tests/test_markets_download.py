"""``Market.get_info`` downloads the datasets through ``esios_request.EsiosClient``.

No test calls ESIOS: ``FakeClient`` stands in for the client and answers like the real API does
(checked on 2026-11-11): price indicators have one row per instant and country, Portugal first;
the other indicators have a single geography (Península) and return nothing when filtered by
another one.
"""

import pandas as pd
import pytest
from esios_request import indicator_catalogue

import powersim.markets.markets as markets_module
from powersim import (
    AFRR,
    MFRR,
    Battery,
    DayAhead,
    IntraDay01,
    IntraDay02,
    IntraDay03,
    PerfectOptimizer,
    System,
)

START, END = "2025/01/01T00:00:00Z", "2025/01/01T00:59:59Z"
IDS = indicator_catalogue()["id"]
PORTUGAL, SPAIN, PENINSULA = 1, 3, 8741
GEO_NAMES = {PORTUGAL: "Portugal", SPAIN: "España", PENINSULA: "Península"}
PRICES = {"p_pmd", "p_pmi1", "p_pmi2", "p_pmi3"}


def quarter_hours(start: str = "2025-01-01", periods: int = 4) -> pd.DatetimeIndex:
    return pd.date_range(start, periods=periods, freq="15min", tz="UTC", name="datetime_utc")


class FakeClient:
    """
    Minimal ``EsiosClient``: ``indicators()`` in long format, usable as a context manager.

    ``value`` is the ``geo_id`` for the price indicators (1.0 = Portugal, 3.0 = Spain) and the
    indicator id for the others. ``index`` overrides the instants of an alias or numeric id;
    ``ignore_filter`` lists aliases that return every geography whatever ``geo_ids`` says.
    Indicators may be requested by alias or by numeric id (those without an alias).
    """

    def __init__(self, index=None, ignore_filter=()):
        self.index = index or {}
        self.ignore_filter = set(ignore_filter)
        self.calls = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.closed = True

    def indicators(self, ids, start, end, wide=False, *, geo_ids=None):
        self.calls.append({"ids": list(ids), "start": start, "end": end, "geo_ids": geo_ids})
        return pd.concat([self._frame(alias, geo_ids) for alias in ids])

    def _frame(self, alias, geo_ids):
        geos = [PORTUGAL, SPAIN] if alias in PRICES else [PENINSULA]
        if geo_ids is not None and alias not in self.ignore_filter:
            geos = [geo for geo in geos if geo in geo_ids]
        index = self.index.get(alias, quarter_hours())
        rows = [(instant, geo) for instant in index for geo in geos]
        number = alias if isinstance(alias, int) else IDS[alias]
        frame = pd.DataFrame(
            {
                "indicator": pd.Series([number] * len(rows), dtype="Int64"),
                "value": pd.Series(
                    [geo if alias in PRICES else number for _, geo in rows], dtype="float64"
                ),
                "geo_id": pd.Series([geo for _, geo in rows], dtype="Int64"),
                "geo_name": [GEO_NAMES[geo] for _, geo in rows],
            }
        )
        frame.index = pd.DatetimeIndex(
            [instant for instant, _ in rows], tz="UTC", name="datetime_utc"
        )
        return frame


ENERGY_MARKETS = [
    (DayAhead, "p_pmd", "e_pmd"),
    (IntraDay01, "p_pmi1", "e_pmi1"),
    (IntraDay02, "p_pmi2", "e_pmi2"),
    (IntraDay03, "p_pmi3", "e_pmi3"),
]


@pytest.mark.parametrize(("market_class", "price", "energy"), ENERGY_MARKETS)
def test_energy_market_downloads_its_datasets(market_class, price, energy):
    client = FakeClient()
    market = market_class()

    assert market.get_info(START, END, client=client) is market

    assert list(market.datasets) == [price, energy]
    for dataset in market.datasets.values():
        assert "value" in dataset.columns
        assert len(dataset) == 4
    assert all(call["start"] == START and call["end"] == END for call in client.calls)


@pytest.mark.parametrize(("market_class", "price", "energy"), ENERGY_MARKETS)
def test_prices_are_requested_for_spain_and_the_rest_unfiltered(market_class, price, energy):
    client = FakeClient()
    market_class().get_info(START, END, client=client)

    requested = {tuple(call["ids"]): call["geo_ids"] for call in client.calls}
    assert requested == {(price,): [SPAIN], (energy,): None}


def test_afrr_downloads_its_datasets_in_one_request():
    client = FakeClient()
    market = AFRR(act="bin_prop").get_info(START, END, client=client)

    assert list(market.datasets) == list(AFRR.indicators)
    assert len(client.calls) == 1
    assert client.calls[0]["geo_ids"] is None


def test_get_info_creates_and_closes_its_own_client(monkeypatch):
    created = []

    def fake_client(token=None, *, use_cache=False):
        client = FakeClient()
        created.append({"token": token, "use_cache": use_cache, "client": client})
        return client

    monkeypatch.setattr(markets_module, "EsiosClient", fake_client)

    DayAhead().get_info(START, END)
    DayAhead().get_info(START, END, esios_token="my-token", use_cache=False)

    assert [(c["token"], c["use_cache"]) for c in created] == [(None, True), ("my-token", False)]
    assert all(c["client"].closed for c in created)


def test_get_info_reuses_a_given_client_without_closing_it(monkeypatch):
    def no_client(*args, **kwargs):
        raise AssertionError("EsiosClient must not be created when a client is given")

    monkeypatch.setattr(markets_module, "EsiosClient", no_client)
    client = FakeClient()

    DayAhead().get_info(START, END, client=client)
    IntraDay01().get_info(START, END, client=client)

    assert not client.closed
    assert len(client.calls) == 4


def test_get_info_keeps_datasets_set_by_the_user():
    market = DayAhead()
    market.datasets["extra"] = pd.DataFrame({"value": [1.0]})

    market.get_info(START, END, client=FakeClient())

    assert list(market.datasets) == ["extra", "p_pmd", "e_pmd"]


# ------------------------------------------------- mFRR: numeric ids, sparse data, MARI switch
# Values in FakeClient are the indicator ids: 675 / 674 energy, 677 / 676 AP prices, 2197 MARI
# price, 1788 / 1789 reserve requirement.

MARI = markets_module.MFRR_MARI_START


def test_mfrr_requests_its_indicators_by_numeric_id():
    client = FakeClient()
    market = MFRR(act="bin_max").get_info(START, END, client=client)

    assert sorted(client.calls[0]["ids"]) == [674, 675, 676, 677, 1788, 1789, 2197]
    assert list(market.datasets) == [
        "p_mfrr_act_up",
        "p_mfrr_act_down",
        "e_mfrr_act_up",
        "e_mfrr_act_down",
        "ref_mfrr_up",
        "ref_mfrr_down",
    ]
    assert market.datasets["e_mfrr_act_up"]["value"].tolist() == [675.0] * 4
    assert market.datasets["ref_mfrr_down"]["value"].tolist() == [1789.0] * 4


def test_mfrr_sparse_activations_are_zero_where_not_published():
    full = quarter_hours()
    client = FakeClient(index={675: full[[1, 3]], 674: full[:0]})

    market = MFRR().get_info(START, END, client=client)

    assert market.datasets["e_mfrr_act_up"]["value"].tolist() == [0.0, 675.0, 0.0, 675.0]
    assert market.datasets["e_mfrr_act_down"]["value"].tolist() == [0.0] * 4


@pytest.mark.parametrize(
    ("start", "up", "down"),
    [
        ("2024-06-10", [677.0] * 4, [676.0] * 4),  # before MARI: one price per direction
        ("2025-06-10", [2197.0] * 4, [2197.0] * 4),  # with MARI: a single price
    ],
)
def test_mfrr_prices_on_each_side_of_the_mari_switch(start, up, down):
    index = quarter_hours(start)
    before, after = index[index < MARI], index[index >= MARI]
    client = FakeClient(
        index={i: index for i in (674, 675, 1788, 1789)} | {677: before, 676: before, 2197: after}
    )

    market = MFRR().get_info(index[0], index[-1], client=client)

    assert market.datasets["p_mfrr_act_up"]["value"].tolist() == up
    assert market.datasets["p_mfrr_act_down"]["value"].tolist() == down


def test_mfrr_prices_across_the_mari_switch():
    index = quarter_hours("2024-12-09T22:00", periods=8)  # 4 periods before, 4 from MARI on
    before, after = index[index < MARI], index[index >= MARI]
    client = FakeClient(
        index={i: index for i in (674, 675, 1788, 1789)} | {677: before, 676: before, 2197: after}
    )

    market = MFRR().get_info(index[0], index[-1], client=client)

    assert market.datasets["p_mfrr_act_up"]["value"].tolist() == [677.0] * 4 + [2197.0] * 4
    assert market.datasets["p_mfrr_act_down"]["value"].tolist() == [676.0] * 4 + [2197.0] * 4


def test_mfrr_without_reserve_requirement_raises():
    client = FakeClient(index={1788: quarter_hours(periods=0)})

    with pytest.raises(markets_module.MarketDataError, match="ref_mfrr_up"):
        MFRR().get_info(START, END, client=client)


def test_downloaded_mfrr_can_be_optimized():
    market = MFRR(act="bin_max").get_info(START, END, client=FakeClient())
    system = System(capacity_buy=5, capacity_sell=5, efficiency=1)
    system.add_module(Battery(capacity=10, rte=0.9, c_rate=0.5, name="bat"))

    optimizer = PerfectOptimizer(system, [market]).solve()

    assert len(optimizer.results.operation_timeseries) == 4


def test_downloaded_market_can_be_optimized():
    market = DayAhead().get_info(START, END, client=FakeClient())
    system = System(capacity_buy=5, capacity_sell=5, efficiency=1)
    system.add_module(Battery(capacity=10, rte=0.9, c_rate=0.5, name="bat"))

    optimizer = PerfectOptimizer(system, [market]).solve()

    assert len(optimizer.results.operation_timeseries) == 4


# ------------------------------------------------- one value per instant, for Spain


@pytest.mark.parametrize(("market_class", "price", "energy"), ENERGY_MARKETS)
def test_prices_are_the_spanish_ones(market_class, price, energy):
    market = market_class().get_info(START, END, client=FakeClient())

    prices = market.datasets[price]
    assert prices.index.is_unique
    assert set(prices["geo_name"]) == {"España"}
    assert (prices["value"] == SPAIN).all()


@pytest.mark.parametrize(("market_class", "price", "energy"), ENERGY_MARKETS)
def test_geography_is_filtered_even_if_the_api_ignores_the_filter(market_class, price, energy):
    client = FakeClient(ignore_filter=[price])

    market = market_class().get_info(START, END, client=client)

    assert market.datasets[price].index.is_unique
    assert set(market.datasets[price]["geo_name"]) == {"España"}


def test_datasets_are_sorted_by_time():
    index = quarter_hours()[::-1]
    market = DayAhead().get_info(START, END, client=FakeClient(index={"e_pmd": index}))

    assert market.datasets["e_pmd"].index.is_monotonic_increasing


def test_several_geographies_without_a_declared_one_raise():
    class UnfilteredIntraDay(IntraDay01):
        indicators = {"p_pmi1": None, "e_pmi1": None}

    with pytest.raises(markets_module.MarketDataError, match=r"p_pmi1.*España, Portugal"):
        UnfilteredIntraDay().get_info(START, END, client=FakeClient())


def test_empty_dataset_raises_and_leaves_the_market_untouched():
    empty = quarter_hours(periods=0)
    market = DayAhead()

    with pytest.raises(markets_module.MarketDataError, match="no data for 'e_pmd'"):
        market.get_info(START, END, client=FakeClient(index={"e_pmd": empty}))

    assert market.datasets == {}


def test_market_data_error_is_exported():
    import powersim

    assert powersim.MarketDataError is markets_module.MarketDataError
    assert issubclass(powersim.MarketDataError, ValueError)


# ------------------------------------------------- aFRR band price and the regulatory change
# Before 2024-11-19 23:00 UTC there is a single band price (``p_afrr_down``) and ``p_afrr_up``
# has no data. In ``FakeClient`` the up price is 2130.0 and the single/down price is 634.0.

SPLIT = markets_module.AFRR_SPLIT_PRICE_START
UP, SINGLE = float(IDS["p_afrr_up"]), float(IDS["p_afrr_down"])


def afrr_client(index: pd.DatetimeIndex) -> FakeClient:
    """aFRR data on ``index``; like in ESIOS, the up price only exists from ``SPLIT`` on."""
    per_alias = {alias: index for alias in AFRR.indicators}
    per_alias["p_afrr_up"] = index[index >= SPLIT]
    return FakeClient(index=per_alias)


def test_afrr_after_the_change_uses_the_up_price():
    index = quarter_hours("2025-01-01")
    market = AFRR().get_info(START, END, client=afrr_client(index))

    assert (market.datasets["p_afrr_up"]["value"] == UP).all()
    assert (market.datasets["p_afrr_down"]["value"] == SINGLE).all()


def test_afrr_before_the_change_uses_the_single_price_for_the_up_band():
    index = quarter_hours("2024-06-10")
    market = AFRR().get_info("2024-06-10", "2024-06-11", client=afrr_client(index))

    up_price = market.datasets["p_afrr_up"]
    assert up_price.index.equals(index)
    assert (up_price["value"] == SINGLE).all()


def test_afrr_across_the_change_joins_both_prices_at_the_first_split_instant():
    index = quarter_hours("2024-11-19T22:00", periods=8)  # 4 periods before, 4 from SPLIT on
    market = AFRR().get_info(index[0], index[-1], client=afrr_client(index))

    up_price = market.datasets["p_afrr_up"]["value"]
    assert up_price.index.equals(index)
    assert up_price.index.is_unique
    assert (up_price[up_price.index < SPLIT] == SINGLE).all()
    assert (up_price[up_price.index >= SPLIT] == UP).all()
    assert up_price[SPLIT] == UP
    assert (market.datasets["p_afrr_down"]["value"] == SINGLE).all()


def test_afrr_without_up_price_after_the_change_raises():
    index = quarter_hours("2025-01-01")
    client = FakeClient(index={"p_afrr_up": index[:0]})

    with pytest.raises(markets_module.MarketDataError, match="no data for 'p_afrr_up'"):
        AFRR().get_info(START, END, client=client)


@pytest.mark.parametrize("act", [None, "bin_prop", "bin_max"])
def test_downloaded_afrr_can_be_optimized(act):
    index = quarter_hours("2025-01-01")
    day_ahead = DayAhead().get_info(START, END, client=FakeClient())
    afrr = AFRR(act=act).get_info(START, END, client=afrr_client(index))
    system = System(capacity_buy=5, capacity_sell=5, efficiency=1)
    system.add_module(Battery(capacity=10, rte=0.9, c_rate=0.5, name="bat"))

    optimizer = PerfectOptimizer(system, [day_ahead, afrr]).solve()

    assert len(optimizer.results.operation_timeseries) == 4
