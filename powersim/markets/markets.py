import copy
from typing import ClassVar, Literal

import numpy as np
import pandas as pd
from esios_request import EsiosClient, indicator_catalogue

from ..utils.helpers import calculate_time_deltas

# ESIOS geography of the Spanish price zone. Price indicators are published for several countries
# and must be requested for this one; the other indicators have a single geography (Península)
# and return nothing when filtered by it.
SPAIN = 3

# First instant with one aFRR band price per direction (``p_afrr_up`` / ``p_afrr_down``); checked
# against ESIOS on 2026-11-11. Before it there was a single band price, published as
# ``p_afrr_down``, and ``p_afrr_up`` has no data.
AFRR_SPLIT_PRICE_START = pd.Timestamp("2024-11-19T23:00:00Z")

# First instant settled through the European mFRR platform (MARI), checked against ESIOS on
# 2026-11-13: from it there is a single marginal price for both directions (indicator 2197);
# before it, one per direction (676 down, 677 up), no longer published afterwards.
MFRR_MARI_START = pd.Timestamp("2024-12-09T23:00:00Z")

# Default seed of the random activations of the reserve markets: the same simulation always
# draws the same activations, so simulations and models can be compared. ``seed=None`` gives
# a different draw every time.
DEFAULT_ACTIVATION_SEED = 42

# Hours the aFRR band must be deliverable if fully activated (user, 2026-11-14).
DEFAULT_GUARANTEE_HOURS = 1.5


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
    indicator_ids: dict[str, int] | None = None,
) -> dict[str, pd.DataFrame]:
    """
    Download ``indicators`` (``{alias: geo_id or None}``) between ``start_date`` and ``end_date``.

    Each key is an ``esios_request`` alias, or a dataset name with its numeric ESIOS id in
    ``indicator_ids`` (for indicators without an alias in the catalogue).

    Indicators that share the geography are requested together, so all their blocks are
    downloaded in parallel. Returns one DataFrame per alias, indexed by ``datetime_utc`` (sorted,
    one row per instant) with a ``value`` column.

    The geography is also filtered here, because the API ignores the filter for some indicators.
    A dataset that comes back empty (unless listed in ``optional``) or with several values per
    instant raises ``MarketDataError``.
    """
    catalogue = indicator_catalogue()["id"]
    indicator_ids = indicator_ids or {}

    def numeric_id(alias):
        return indicator_ids[alias] if alias in indicator_ids else catalogue[alias]

    by_geo: dict[int | None, list[str]] = {}
    for alias, geo_id in indicators.items():
        by_geo.setdefault(geo_id, []).append(alias)

    datasets = {}
    for geo_id, aliases in by_geo.items():
        requested = [indicator_ids.get(alias, alias) for alias in aliases]
        long = client.indicators(
            requested, start_date, end_date, geo_ids=None if geo_id is None else [geo_id]
        )
        for alias in aliases:
            frame = long[long["indicator"] == numeric_id(alias)].drop(columns="indicator")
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
    # Numeric ESIOS id of the datasets whose name is not an esios_request alias.
    indicator_ids: ClassVar[dict[str, int]] = {}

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
        return _fetch(
            client, self.indicators, start_date, end_date, indicator_ids=self.indicator_ids
        )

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
    aFRR market (secondary regulation, P.O. 7.2): band (EUR/MW per period) and activated energy.

    - ``max_up`` / ``max_down``: cap on the band in each direction (MW), e.g. the enabled reserve.
    - ``hours_up`` / ``hours_down``: hours the band must be deliverable if fully activated
      (default ``DEFAULT_GUARANTEE_HOURS``, 1.5 h; ``0`` or ``None`` disables it in that
      direction). The
      batteries must keep the energy of the band on top of what they already committed in the
      energy markets, and each generator can only back, in every period of the window, the
      power it produces (down) or curtails (up).
    - ``act`` / ``seed``: activation type and seed of the random draws (see
      ``activation_shares``).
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
        seed: int | None = DEFAULT_ACTIVATION_SEED,
        hours_up: float | None = DEFAULT_GUARANTEE_HOURS,
        hours_down: float | None = DEFAULT_GUARANTEE_HOURS,
    ):
        super().__init__()
        for label, hours in (("hours_up", hours_up), ("hours_down", hours_down)):
            if hours is not None and not hours >= 0:
                raise ValueError(f"{label} must be >= 0 or None, got {hours}.")
        self._act = act
        self._max_up = max_up
        self._max_down = max_down
        self._seed = seed
        # 0 and None both disable the guarantee in that direction: stored as None.
        self._hours_up = hours_up or None
        self._hours_down = hours_down or None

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

    def _energy_activation_requirements(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        """
        Share (0-1) of the offered band activated up and down in every period, computed before
        optimizing from the system activated energy and the system allocated band.
        """
        return activation_shares(
            self.datasets["e_afrr_act_up"],
            self.datasets["e_afrr_act_down"],
            self.datasets["band_afrr_up"],
            self.datasets["band_afrr_down"],
            self._act,
            _activation_rng(getattr(self, "_seed", DEFAULT_ACTIVATION_SEED), stream=1),
        )


def _probability(energy: pd.Series, reference_energy: pd.Series) -> pd.Series:
    """Activated energy over the reference energy, within [0, 1]. Without a reference (0 or
    missing, e.g. a day with no published band) the probability is 0: no band can be offered
    there anyway."""
    probability = energy / reference_energy
    return probability.replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(0.0, 1.0)


def _activation_rng(seed: int | None, stream: int) -> np.random.Generator:
    """Random generator of one reserve market. ``stream`` differs per market, so markets with
    the same seed draw independent activations; ``seed=None`` draws differently every time."""
    return np.random.default_rng(None if seed is None else [seed, stream])


def activation_shares(
    energy_up: pd.DataFrame,
    energy_down: pd.DataFrame,
    reference_up: pd.DataFrame,
    reference_down: pd.DataFrame,
    act: Literal["bin_prop", "bin_max", "rand"] | None,
    rng: np.random.Generator | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Activation share (0-1) of an offer in every period of ``energy_up.index``, used by the
    reserve markets (aFRR, mFRR) before optimizing.

    The probability of activation in a period is the system activated energy (MWh) over what the
    reference volume (MW) could deliver in that period: ``energy / (reference * dt)``, with ``dt``
    the period length in hours. ``act``:

    - ``None``: no activation.
    - ``"bin_prop"``: activated (up or down, never both) with that probability; the share is the
      probability.
    - ``"bin_max"``: same draw; the share is 1 when activated.
    - ``"rand"``: in every period with activation in the system (activated energy > 0 in that
      direction) the share is a uniform random number in [0, 1); 0 otherwise. If the system was
      activated both ways, one direction is drawn 50/50. The reference volume is not used.

    ``rng`` gives the random draws (a new unseeded generator if None).
    """
    rng = rng if rng is not None else np.random.default_rng()
    # Activations may be published only in the periods with activation, and not in the same
    # periods up and down: work on the union, 0 where a direction has no data.
    index = energy_up.index.union(energy_down.index)
    up = pd.DataFrame(index=index)
    down = pd.DataFrame(index=index)

    if act is None:
        up["value"] = 0.0
        down["value"] = 0.0
        return up, down
    if act not in ("bin_prop", "bin_max", "rand"):
        raise ValueError(
            f"Unknown activation type {act!r}: use None, 'bin_prop', 'bin_max' or 'rand'."
        )

    energy_up_values = energy_up["value"].reindex(index).fillna(0.0)
    energy_down_values = energy_down["value"].reindex(index).fillna(0.0)
    n = len(index)

    if act == "rand":
        system_up = (energy_up_values > 0).to_numpy()
        system_down = (energy_down_values > 0).to_numpy()
        coin = rng.random(n) < 0.5  # direction when the system was activated both ways
        act_up = system_up & (~system_down | coin)
        act_down = system_down & (~system_up | ~coin)
        up["value"] = act_up * rng.random(n)
        down["value"] = act_down * rng.random(n)
        return up, down

    dt = pd.Series(calculate_time_deltas(list(index)), index=index)
    prob_up = _probability(energy_up_values, reference_up["value"].reindex(index) * dt)
    prob_down = _probability(energy_down_values, reference_down["value"].reindex(index) * dt)

    coin = rng.random(n) < 0.5
    hit_up = rng.random(n) < prob_up
    hit_down = rng.random(n) < prob_down
    tie = hit_up & hit_down
    up_wins_tie = (prob_up > prob_down) | ((prob_up == prob_down) & coin)
    down_wins_tie = (prob_down > prob_up) | ((prob_up == prob_down) & ~coin)
    act_up = (hit_up & ~hit_down) | (tie & up_wins_tie)
    act_down = (hit_down & ~hit_up) | (tie & down_wins_tie)

    if act == "bin_prop":
        up["value"] = act_up * prob_up
        down["value"] = act_down * prob_down
    else:
        up["value"] = act_up * 1.0
        down["value"] = act_down * 1.0
    return up.fillna(0), down.fillna(0)


class MFRR(Market):
    """
    mFRR (tertiary regulation, P.O. 7.3): only the activated energy is paid (EUR/MWh), there is
    no band payment.

    Activations are computed before optimizing, like in ``AFRR``: ``act`` gives the type
    (``None``, ``"bin_prop"``, ``"bin_max"``, ``"rand"``). The optimizer decides the offer (MW)
    in every period and is paid ``share x offer x price x dt``.

    Datasets (scheduled activation, "AP"), all on the quarter-hourly index of the reserve
    requirement, 0 where ESIOS publishes nothing (no activation):

    - ``e_mfrr_act_up`` / ``e_mfrr_act_down``: energy activated in the system, MWh (675 / 674).
    - ``p_mfrr_act_up`` / ``p_mfrr_act_down``: marginal price, EUR/MWh. Up to
      ``MFRR_MARI_START`` 677 / 676; from it the single MARI price 2197 for both.
    - ``ref_mfrr_up`` / ``ref_mfrr_down``: mFRR reserve requirement, MW (1788 / 1789): reference
      volume for the activation probability.
    """

    indicators = {
        "e_mfrr_act_up": None,
        "e_mfrr_act_down": None,
        "ref_mfrr_up": None,
        "ref_mfrr_down": None,
        "p_mfrr_act_up_ap": None,
        "p_mfrr_act_down_ap": None,
        "p_mfrr_act_mari": None,
    }
    indicator_ids = {
        "e_mfrr_act_up": 675,
        "e_mfrr_act_down": 674,
        "ref_mfrr_up": 1788,
        "ref_mfrr_down": 1789,
        "p_mfrr_act_up_ap": 677,
        "p_mfrr_act_down_ap": 676,
        "p_mfrr_act_mari": 2197,
    }

    def __init__(
        self,
        max_up: float | None = None,
        max_down: float | None = None,
        act: Literal["bin_prop", "bin_max", "rand"] | None = None,
        seed: int | None = DEFAULT_ACTIVATION_SEED,
    ):
        super().__init__()
        self._act = act
        self._max_up = max_up
        self._max_down = max_down
        self._seed = seed

    def _download(self, client: EsiosClient, start_date, end_date) -> dict[str, pd.DataFrame]:
        # Activations and prices are only published in periods with activation, and each price
        # series only covers its side of the MARI switch: all of them are optional.
        optional = (
            "e_mfrr_act_up",
            "e_mfrr_act_down",
            "p_mfrr_act_up_ap",
            "p_mfrr_act_down_ap",
            "p_mfrr_act_mari",
        )
        raw = _fetch(
            client,
            self.indicators,
            start_date,
            end_date,
            optional=optional,
            indicator_ids=self.indicator_ids,
        )
        index = raw["ref_mfrr_up"].index

        def on_index(frame: pd.DataFrame) -> pd.DataFrame:
            values = frame["value"] if not frame.empty else pd.Series(dtype="float64")
            return pd.DataFrame({"value": values.reindex(index).fillna(0.0)})

        def price(direction_ap: pd.DataFrame) -> pd.DataFrame:
            mari = raw["p_mfrr_act_mari"]
            joined = pd.concat(
                [
                    direction_ap[direction_ap.index < MFRR_MARI_START],
                    mari[mari.index >= MFRR_MARI_START],
                ]
            )
            return on_index(joined)

        return {
            "p_mfrr_act_up": price(raw["p_mfrr_act_up_ap"]),
            "p_mfrr_act_down": price(raw["p_mfrr_act_down_ap"]),
            "e_mfrr_act_up": on_index(raw["e_mfrr_act_up"]),
            "e_mfrr_act_down": on_index(raw["e_mfrr_act_down"]),
            "ref_mfrr_up": on_index(raw["ref_mfrr_up"]),
            "ref_mfrr_down": on_index(raw["ref_mfrr_down"]),
        }

    def _energy_activation_requirements(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Share (0-1) of the offer activated up and down in every period."""
        return activation_shares(
            self.datasets["e_mfrr_act_up"],
            self.datasets["e_mfrr_act_down"],
            self.datasets["ref_mfrr_up"],
            self.datasets["ref_mfrr_down"],
            self._act,
            _activation_rng(getattr(self, "_seed", DEFAULT_ACTIVATION_SEED), stream=2),
        )
