from ..assets.modules import System
from ..markets.markets import Market


class Optimizer:
    """
    Base class of the optimizers.

    It copies the user's system and markets into the optimizer's own child classes
    (``system_class`` and ``market_map``), so the user's objects are never modified. Subclasses
    declare ``system_class`` (the ``System`` subclass they work with) and ``market_map`` (domain
    market class -> optimizer market class), add their own parameters and, if they need it, their
    own data preparation built from the functions of ``powersim.optimizers.presetup``.

    :param system: The plant to simulate.
    :param markets: The markets it operates in (at least one), with their data loaded.
    :raises ValueError: If ``markets`` is empty.
    :raises TypeError: If a market has no class in ``market_map``.
    """

    system_class = System
    market_map = {}

    def __init__(self, system: System, markets: list[Market]):

        if not markets:
            raise ValueError(f"{type(self).__name__} needs at least one market.")
        self.system = self.system_class.from_system(other=system)
        self.markets = [self._migrate_market(market) for market in markets]
        self.timestamps = None  # the model time index, set when the data is aligned

        self.model = None
        self.results = None

    @classmethod
    def _migrate_market(cls, market: Market):
        for parent_cls in type(market).__mro__:
            if parent_cls in cls.market_map:
                return cls.market_map[parent_cls].from_market(market)
        raise TypeError(
            f"{cls.__name__} does not support {type(market).__name__}: "
            f"add its class to {cls.__name__}.market_map."
        )
