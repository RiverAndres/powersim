"""
Electricity markets (domain classes, no optimization code): what each market trades and the
ESIOS data needed to model it.

- ``DayAhead`` and ``IntraDay01`` to ``IntraDay03``: energy auctions (price and traded volume).
- ``AFRR`` (secondary regulation) and ``MFRR`` (tertiary regulation): reserve markets.

Every market downloads its data with ``get_info`` into ``datasets``: one DataFrame per dataset,
indexed by time (UTC) with a ``value`` column.
"""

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


ACTIVATION_TYPES = (None, "bin_prop", "bin_max", "rand")


def _check_act(act) -> None:
    if act not in ACTIVATION_TYPES:
        raise ValueError(f"act must be one of {list(ACTIVATION_TYPES)}, got {act!r}.")


def _check_caps(**caps: float | None) -> None:
    """Power caps given by the user (MW) must be >= 0; ``None`` means no cap."""
    for label, value in caps.items():
        if value is not None and not value >= 0:
            raise ValueError(f"{label} must be >= 0 or None, got {value}.")


class MarketDataError(ValueError):
    """
    The data of a market cannot be used as it is: empty, ambiguous (several values per instant)
    or with periods that are not whole quarter-hours.
    """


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
    Base class of the markets: a market and the datasets needed to model it.

    Subclasses declare ``indicators``, a dict that maps each ESIOS indicator ``get_info``
    downloads (usually one per dataset, with the same name) to the geography to request (``None``
    when the indicator has a single one), and ``indicator_ids`` for the indicators that have no
    ``esios_request`` alias (their numeric ESIOS id).

    To use your own data instead of downloading it, assign ``market.datasets`` directly, with the
    dataset names listed in the market's class docstring.

    :param datasets: Initial datasets (default empty). Only ``Market`` and ``DayAhead`` take it;
        the other markets have their own parameters.
    :ivar datasets: Dataset name -> DataFrame with a time-zone aware (UTC) ``DatetimeIndex`` and a
        ``value`` column.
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
        Download the data of the market from ESIOS into ``datasets``.

        Every instant from ``start_date`` to ``end_date`` (both inclusive) is downloaded. A date
        without a time is 00:00, so use e.g. ``"2025-01-31T23:59"`` to include the whole last day.
        Datasets already in ``datasets`` with the same name are replaced.

        :param start_date: ``str`` (ISO 8601 or ``YYYY/MM/DDThh:mm:ssZ``), ``datetime``, ``date``
            or ``pd.Timestamp``. Dates without a time zone are Madrid time; a time that does not
            exist or repeats at a daylight saving change raises ``ValueError``.
        :param end_date: Same formats as ``start_date``.
        :param esios_token: Your personal ESIOS token (default ``None``: the ``ESIOS_API_KEY``
            environment variable is used; ``esios_request`` raises an error if neither is set).
        :param use_cache: Keep the downloaded data on disk (``esios_request`` cache) so it is not
            downloaded again (default ``True``). Data of past months is never downloaded again: call
            ``esios_request.clear_cache()`` to refresh it.
        :param client: An existing ``esios_request.EsiosClient`` to reuse, e.g. to download several
            markets with the same session (default ``None``). ``esios_token`` and ``use_cache`` are
            then ignored.
        :returns: The market itself, with ``datasets`` filled.
        :raises MarketDataError: If a dataset comes back empty or with several values per instant.
        :raises NotImplementedError: If the market class declares no ``indicators``.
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
        """
        Deep copy of a market as an instance of this class, without running ``__init__``.

        Used by the optimizers to convert the user's market into their own subclass.

        :param other: The market to copy.
        :returns: The copy.
        """
        new = cls.__new__(cls)
        new.__dict__.update(copy.deepcopy(other.__dict__))
        return new


class DayAhead(Market):
    """
    Day-ahead market (daily auction, Spanish zone).

    Datasets: ``p_pmd`` (marginal price, EUR/MWh) and ``e_pmd`` (energy traded in the auction,
    MWh; for reference only, it does not limit what the plant trades).

    :param datasets: Initial datasets (default empty; see ``Market``).
    """

    indicators = {"p_pmd": SPAIN, "e_pmd": None}


class IntraDay(Market):
    """
    Base class of the intraday auction markets (``IntraDay01`` to ``IntraDay03``).

    In every period the plant may sell and buy energy at the session's marginal price, limited by
    the energy traded in the session (``(sold + bought) x period length <= e_pmiN``), the plant
    limits and the optional caps below.

    :param max_sell: Cap on the power sold in this market in every period (MW, >= 0; default
        ``None``, no cap).
    :param max_buy: Cap on the power bought in this market in every period (MW, >= 0; default
        ``None``, no cap).
    :raises ValueError: If a cap is negative.
    """

    def __init__(self, max_sell: float | None = None, max_buy: float | None = None):
        super().__init__()
        _check_caps(max_sell=max_sell, max_buy=max_buy)
        self._max_sell = max_sell
        self._max_buy = max_buy


class IntraDay01(IntraDay):
    """
    First intraday auction session.

    Datasets: ``p_pmi1`` (marginal price, EUR/MWh) and ``e_pmi1`` (energy traded in the
    session, MWh; it limits what the plant trades, see ``IntraDay``).

    :param max_sell: Cap on the power sold in every period (MW, >= 0; default ``None``, no cap).
    :param max_buy: Cap on the power bought in every period (MW, >= 0; default ``None``, no cap).
    :raises ValueError: If a cap is negative.
    """

    indicators = {"p_pmi1": SPAIN, "e_pmi1": None}


class IntraDay02(IntraDay):
    """
    Second intraday auction session.

    Datasets: ``p_pmi2`` (marginal price, EUR/MWh) and ``e_pmi2`` (energy traded in the
    session, MWh; it limits what the plant trades, see ``IntraDay``).

    :param max_sell: Cap on the power sold in every period (MW, >= 0; default ``None``, no cap).
    :param max_buy: Cap on the power bought in every period (MW, >= 0; default ``None``, no cap).
    :raises ValueError: If a cap is negative.
    """

    indicators = {"p_pmi2": SPAIN, "e_pmi2": None}


class IntraDay03(IntraDay):
    """
    Third intraday auction session.

    It only covers part of the day (12:00-24:00 Spanish time): the market is closed
    (no trading) in the other periods.

    Datasets: ``p_pmi3`` (marginal price, EUR/MWh) and ``e_pmi3`` (energy traded in the
    session, MWh; it limits what the plant trades, see ``IntraDay``).

    :param max_sell: Cap on the power sold in every period (MW, >= 0; default ``None``, no cap).
    :param max_buy: Cap on the power bought in every period (MW, >= 0; default ``None``, no cap).
    :raises ValueError: If a cap is negative.
    """

    indicators = {"p_pmi3": SPAIN, "e_pmi3": None}


class AFRR(Market):
    """
    aFRR market: automatic Frequency Restoration Reserve, or secondary regulation (REE operating
    procedure P.O. 7.2).

    The plant offers band (reserve capacity, MW) in each direction, paid per period in EUR/MW
    (not multiplied by the period length). The activated energy is settled at the activation
    price (EUR/MWh): upward energy is paid to the plant, downward energy is paid by the plant.
    The activations are computed before optimizing from the system data (see ``act``).

    Datasets: ``p_afrr_up`` / ``p_afrr_down`` (band price, EUR/MW; a single price for both
    directions before 2024-11-19 23:00 UTC), ``p_afrr_act_up`` / ``p_afrr_act_down``
    (activation price, EUR/MWh), ``band_afrr_up`` / ``band_afrr_down`` (system band, MW; also
    the most the plant can offer in each period) and ``e_afrr_act_up`` / ``e_afrr_act_down``
    (system activated energy, MWh).

    :param max_up: Cap on the upward band (MW, >= 0), e.g. the reserve enabled for the plant
        (default ``None``, no cap of its own).
    :param max_down: Cap on the downward band (MW, >= 0; default ``None``, no cap of its own).
    :param act: How the activations are computed (default ``None``: no activation, so no
        activation energy is delivered or paid): ``"bin_prop"``, ``"bin_max"`` or ``"rand"``,
        see ``powersim.markets.markets.activation_shares``.
    :param seed: Seed of the random activation draws (default 42): the same simulation always
        draws the same activations. ``None`` draws differently every time.
    :param hours_up: Hours the upward band must be deliverable if fully activated (default
        1.5; ``0`` or ``None`` disables it). The batteries must keep that energy on top of what
        they committed in the energy markets; each PV plant can back, in every period of those
        hours, up to what it curtails.
    :param hours_down: Same for the downward band (default 1.5); each PV plant can back up to
        what it produces.
    :raises ValueError: If a cap or a number of hours is negative, or ``act`` is not a known
        type.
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
        _check_caps(max_up=max_up, max_down=max_down)
        _check_act(act)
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
    Activation share (0-1) of a reserve offer in every period, used by the reserve markets (aFRR,
    mFRR) before optimizing.

    The probability of activation in a period is the system activated energy (MWh) over what the
    reference volume (MW) could deliver in that period: ``energy / (reference x period length)``.
    Only one direction is activated in a period.

    - ``None``: no activation.
    - ``"bin_prop"``: activated with that probability; the share is the probability. If both
      directions are drawn, the one with the higher probability wins (50/50 if equal).
    - ``"bin_max"``: same draw; the share is 1 when activated.
    - ``"rand"``: in every period with activation in the system (activated energy > 0 in that
      direction) the share is a uniform random number in [0, 1); 0 otherwise. If the system was
      activated both ways, one direction is drawn 50/50. The reference volume is not used.

    :param energy_up: System activated energy upwards (MWh, ``value`` column).
    :param energy_down: System activated energy downwards (MWh, ``value`` column).
    :param reference_up: Reference volume upwards (MW, ``value`` column).
    :param reference_down: Reference volume downwards (MW, ``value`` column).
    :param act: Activation type (see above).
    :param rng: Random generator of the draws (default ``None``: a new unseeded one).
    :returns: ``(up, down)``: DataFrames with the share in a ``value`` column, on the union of the
        energy indexes.
    :raises ValueError: If ``act`` is not one of the types above.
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
    mFRR market: manual Frequency Restoration Reserve, or tertiary regulation (REE operating
    procedure P.O. 7.3).

    Only the activated energy is settled (EUR/MWh); there is no band payment. The optimizer
    decides the offer (MW) in every period; ``share x offer x price x period length`` is paid to
    the plant for upward activations and paid by the plant for downward ones, where the
    activated share is computed before optimizing, as in ``AFRR``. The offer is only limited in
    power: there is no energy guarantee.

    Datasets (scheduled activation), all on the quarter-hourly index of the reserve requirement,
    0 where ESIOS publishes nothing (no activation):

    - ``e_mfrr_act_up`` / ``e_mfrr_act_down``: energy activated in the system, MWh (ESIOS 675 /
      674).
    - ``p_mfrr_act_up`` / ``p_mfrr_act_down``: marginal price, EUR/MWh: 677 / 676 until
      2024-12-09 23:00 UTC, then the single price of the European platform MARI (2197) for both
      directions.
    - ``ref_mfrr_up`` / ``ref_mfrr_down``: mFRR reserve requirement, MW (1788 / 1789), the
      reference volume for the activation probability.

    :param max_up: Cap on the upward offer (MW, >= 0; default ``None``, no cap of its own).
    :param max_down: Cap on the downward offer (MW, >= 0; default ``None``, no cap of its own).
    :param act: How the activations are computed (default ``None``: no activation, so nothing is
        delivered or paid): ``"bin_prop"``, ``"bin_max"`` or ``"rand"``, see
        ``powersim.markets.markets.activation_shares``.
    :param seed: Seed of the random activation draws (default 42; mFRR draws from its own stream,
        so aFRR and mFRR do not draw the same numbers). ``None`` draws differently every time.
    :raises ValueError: If a cap is negative or ``act`` is not a known type.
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
        _check_caps(max_up=max_up, max_down=max_down)
        _check_act(act)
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
