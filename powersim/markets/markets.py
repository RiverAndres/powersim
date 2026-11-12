import copy
from typing import ClassVar, Literal

import numpy as np
import pandas as pd
from esios_request import EsiosClient, indicator_catalogue

# ESIOS geography of the Spanish price zone. Price indicators are published for several countries
# and must be requested for this one; the other indicators have a single geography (Península)
# and return nothing when filtered by it.
SPAIN = 3

# First instant with one aFRR band price per direction (``p_afrr_up`` / ``p_afrr_down``); checked
# against ESIOS on 2026-11-11. Before it there was a single band price, published as
# ``p_afrr_down``, and ``p_afrr_up`` has no data.
AFRR_SPLIT_PRICE_START = pd.Timestamp("2024-11-19T23:00:00Z")


class MarketDataError(ValueError):
    """The data downloaded for a market cannot be used as it is (empty or ambiguous)."""


def _check(alias: str, frame: pd.DataFrame, start_date, end_date) -> pd.DataFrame:
    """A dataset must have exactly one value per instant; never pick one silently."""
    if frame.empty:
        raise MarketDataError(
            f"ESIOS returned no data for '{alias}' between {start_date} and {end_date}."
        )
    if not frame.index.is_unique:
        geos = sorted(frame["geo_name"].dropna().unique()) if "geo_name" in frame else []
        raise MarketDataError(
            f"ESIOS returned several values per instant for '{alias}' (geographies: "
            f"{', '.join(map(str, geos)) or 'unknown'}). Declare the geography to use in the "
            "market's `indicators`."
        )
    return frame


def _fetch(
    client: EsiosClient,
    indicators: dict[str, int | None],
    start_date,
    end_date,
    optional: tuple[str, ...] = (),
) -> dict[str, pd.DataFrame]:
    """
    Download ``indicators`` (``{alias: geo_id or None}``) between ``start_date`` and ``end_date``.

    Indicators that share the geography are requested together, so all their blocks are
    downloaded in parallel. Returns one DataFrame per alias, indexed by ``datetime_utc`` (sorted,
    one row per instant) with a ``value`` column.

    The geography is also filtered here, because the API ignores the filter for some indicators.
    A dataset that comes back empty (unless listed in ``optional``) or with several values per
    instant raises ``MarketDataError``.
    """
    ids = indicator_catalogue()["id"]
    by_geo: dict[int | None, list[str]] = {}
    for alias, geo_id in indicators.items():
        by_geo.setdefault(geo_id, []).append(alias)

    datasets = {}
    for geo_id, aliases in by_geo.items():
        long = client.indicators(
            aliases, start_date, end_date, geo_ids=None if geo_id is None else [geo_id]
        )
        for alias in aliases:
            frame = long[long["indicator"] == ids[alias]].drop(columns="indicator")
            if geo_id is not None and "geo_id" in frame.columns:
                frame = frame[frame["geo_id"].eq(geo_id).fillna(False).to_numpy(dtype=bool)]
            frame = frame.sort_index()
            if not (frame.empty and alias in optional):
                _check(alias, frame, start_date, end_date)
            datasets[alias] = frame
    return {alias: datasets[alias] for alias in indicators}


class Market:
    """
    A market and the datasets needed to model it.

    ``indicators`` declares the datasets ``get_info`` downloads: the dataset name, which is also
    the ESIOS indicator alias, and the geography to request (``None`` when the indicator has a
    single one).
    """

    indicators: ClassVar[dict[str, int | None]] = {}

    def __init__(self, datasets: dict[str, pd.DataFrame] | None = None):
        self.parent_name = self.__class__.__name__
        self.datasets: dict[str, pd.DataFrame] = datasets or {}

    def get_info(
        self,
        start_date,
        end_date,
        *,
        esios_token: str | None = None,
        use_cache: bool = True,
        client: EsiosClient | None = None,
    ):
        """
        Download the data of the market between ``start_date`` and ``end_date`` (both inclusive)
        from ESIOS into ``self.datasets`` and return the market itself.

        :param start_date: ``str`` (ISO 8601 or ``AAAA/MM/DDThh:mm:ssZ``), ``datetime``, ``date``
            or ``pd.Timestamp``. Dates without a time zone are Madrid time.
        :param end_date: Same formats as ``start_date``.
        :param esios_token: Your personal ESIOS token. If None, the ``ESIOS_API_KEY`` environment
            variable is used.
        :param use_cache: Keep the downloaded data on disk (``esios_request`` cache) so it is not
            downloaded again. Months already finished are never downloaded again: call
            ``esios_request.clear_cache()`` to refresh them.
        :param client: An existing ``esios_request.EsiosClient`` to reuse (e.g. to download several
            markets with the same session). ``esios_token`` and ``use_cache`` are then ignored.
        """
        if not self.indicators:
            raise NotImplementedError(
                f"{self.__class__.__name__} does not declare the ESIOS indicators to download."
            )
        if client is not None:
            self.datasets.update(self._download(client, start_date, end_date))
        else:
            with EsiosClient(esios_token, use_cache=use_cache) as own_client:
                self.datasets.update(self._download(own_client, start_date, end_date))
        return self

    def _download(self, client: EsiosClient, start_date, end_date) -> dict[str, pd.DataFrame]:
        return _fetch(client, self.indicators, start_date, end_date)

    @classmethod
    def from_market(cls, other):
        new = cls.__new__(cls)  # sin ejecutar __init__
        new.__dict__.update(copy.deepcopy(other.__dict__))  # name, datasets, etc.
        return new


class DayAhead(Market):
    """
    Class that represents the day ahead market.
    """

    indicators = {"p_pmd": SPAIN, "e_pmd": None}


class IntraDay01(Market):
    """
    Class that represents the intra day 1 market.
    """

    indicators = {"p_pmi1": SPAIN, "e_pmi1": None}


class IntraDay02(Market):
    """
    Class that represents the intra day 2 market.
    """

    indicators = {"p_pmi2": SPAIN, "e_pmi2": None}


class IntraDay03(Market):
    """
    Class that represents the intra day 3 market.
    """

    indicators = {"p_pmi3": SPAIN, "e_pmi3": None}


class AFRR(Market):
    """
    Class that represents the aFRR market.
    """

    indicators = {
        "p_afrr_up": None,
        "p_afrr_down": None,
        "p_afrr_act_up": None,
        "p_afrr_act_down": None,
        "band_afrr_up": None,
        "band_afrr_down": None,
        "e_afrr_act_up": None,
        "e_afrr_act_down": None,
    }

    def __init__(
        self,
        max_up: float | None = None,
        max_down: float | None = None,
        act: Literal["bin_prop", "bin_max", "rand"] | None = None,
    ):
        super().__init__()
        self._act = act
        self._max_up = max_up
        self._max_down = max_down

    def _download(self, client: EsiosClient, start_date, end_date) -> dict[str, pd.DataFrame]:
        # ``p_afrr_up`` does not exist before the regulatory change: the up band was then paid
        # at the single band price.
        datasets = _fetch(client, self.indicators, start_date, end_date, optional=("p_afrr_up",))
        single_price = datasets["p_afrr_down"]
        up_price = datasets["p_afrr_up"]
        datasets["p_afrr_up"] = _check(
            "p_afrr_up",
            pd.concat(
                [
                    single_price[single_price.index < AFRR_SPLIT_PRICE_START],
                    up_price[up_price.index >= AFRR_SPLIT_PRICE_START],
                ]
            ),
            start_date,
            end_date,
        )
        return datasets

    def _energy_activation_requirements(self) -> tuple[dict, dict]:
        """
        Provides the aFRR energy activation requirements by giving a timeseries
        of activation percentages both aFRR activation up and down.
        """
        # TODO
        self._act

        index = self.datasets["e_afrr_act_up"].index
        _perc_affr_act_up = pd.DataFrame(index=index)
        _perc_affr_act_down = pd.DataFrame(index=index)

        df_statistics = pd.DataFrame(index=index)

        match self._act:
            case None:
                _perc_affr_act_up["value"] = 0
                _perc_affr_act_down["value"] = 0

            case "bin_prop":
                df_statistics["prob_up"] = (
                    4
                    * self.datasets["e_afrr_act_up"]["value"]
                    / self.datasets["band_afrr_up"]["value"]
                )
                df_statistics["prob_down"] = (
                    4
                    * self.datasets["e_afrr_act_down"]["value"]
                    / self.datasets["band_afrr_down"]["value"]
                )

                coin = np.random.rand(len(df_statistics)) < 0.5
                rand_up = np.random.rand(len(df_statistics))
                rand_down = np.random.rand(len(df_statistics))

                df_temp_up = rand_up < df_statistics["prob_up"]
                df_temp_down = rand_down < df_statistics["prob_down"]
                tie = df_temp_up & df_temp_down

                up_wins_tie = (df_statistics["prob_up"] > df_statistics["prob_down"]) | (
                    (df_statistics["prob_up"] == df_statistics["prob_down"]) & coin
                )
                down_wins_tie = (df_statistics["prob_down"] > df_statistics["prob_up"]) | (
                    (df_statistics["prob_up"] == df_statistics["prob_down"]) & ~coin
                )

                df_statistics["act_up"] = (df_temp_up & ~df_temp_down) | (tie & up_wins_tie)
                df_statistics["act_down"] = (df_temp_down & ~df_temp_up) | (tie & down_wins_tie)

                _perc_affr_act_up["value"] = df_statistics["act_up"] * df_statistics["prob_up"]
                _perc_affr_act_down["value"] = (
                    df_statistics["act_down"] * df_statistics["prob_down"]
                )

            case "bin_max":
                df_statistics["prob_up"] = (
                    4
                    * self.datasets["e_afrr_act_up"]["value"]
                    / self.datasets["band_afrr_up"]["value"]
                )
                df_statistics["prob_down"] = (
                    4
                    * self.datasets["e_afrr_act_down"]["value"]
                    / self.datasets["band_afrr_down"]["value"]
                )

                coin = np.random.rand(len(df_statistics)) < 0.5
                rand_up = np.random.rand(len(df_statistics))
                rand_down = np.random.rand(len(df_statistics))

                df_temp_up = rand_up < df_statistics["prob_up"]
                df_temp_down = rand_down < df_statistics["prob_down"]
                tie = df_temp_up & df_temp_down

                up_wins_tie = (df_statistics["prob_up"] > df_statistics["prob_down"]) | (
                    (df_statistics["prob_up"] == df_statistics["prob_down"]) & coin
                )
                down_wins_tie = (df_statistics["prob_down"] > df_statistics["prob_up"]) | (
                    (df_statistics["prob_up"] == df_statistics["prob_down"]) & ~coin
                )

                df_statistics["act_up"] = (df_temp_up & ~df_temp_down) | (tie & up_wins_tie)
                df_statistics["act_down"] = (df_temp_down & ~df_temp_up) | (tie & down_wins_tie)

                _perc_affr_act_up["value"] = df_statistics["act_up"] * 1
                _perc_affr_act_down["value"] = df_statistics["act_down"] * 1

            case "rand":
                coin = np.random.rand(len(df_statistics)) < 0.5
                rand_up = np.random.rand(len(df_statistics))
                rand_down = np.random.rand(len(df_statistics))

                tie = rand_up & rand_down

                up_wins_tie = (rand_up > rand_down) | ((rand_up == rand_down) & coin)
                down_wins_tie = (rand_down > rand_up) | ((rand_up == rand_down) & ~coin)

                # Resultado final (mutuamente excluyente)
                df_statistics["act_up"] = (df_temp_up & ~df_temp_down) | (tie & up_wins_tie)
                df_statistics["act_down"] = (df_temp_down & ~df_temp_up) | (tie & down_wins_tie)

                _perc_affr_act_up["value"] = df_statistics["act_up"] * df_statistics["prob_up"]
                _perc_affr_act_down["value"] = (
                    df_statistics["act_down"] * df_statistics["prob_down"]
                )

        e_afrr_act_up = _perc_affr_act_up.fillna(0)
        e_afrr_act_down = _perc_affr_act_down.fillna(0)

        return e_afrr_act_up, e_afrr_act_down


class MFRR(Market):
    """
    Class that represents the mFRR market. Not finished: it has no ESIOS indicators yet, so
    ``get_info`` raises ``NotImplementedError``.
    """
