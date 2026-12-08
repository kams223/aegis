"""Effector abstract base class.

All countermeasure effectors (RF jammer, net launcher, kinetic)
implement this interface. Each effector controls a physical or
electronic countermeasure system.
"""

from abc import ABC, abstractmethod
from enum import Enum

from aegis.core.types import CountermeasureType


class EffectorState(Enum):
    IDLE = "idle"
    ARMED = "armed"
    ACTIVE = "active"
    COOLDOWN = "cooldown"
    ERROR = "error"


class Effector(ABC):
    """Abstract interface for all countermeasure effectors."""

    def __init__(
        self,
        effector_id: str,
        effector_type: CountermeasureType,
    ) -> None:
        self._effector_id = effector_id
        self._effector_type = effector_type
        self._state = EffectorState.IDLE

    @property
    def effector_id(self) -> str:
        return self._effector_id

    @property
    def effector_type(self) -> CountermeasureType:
        return self._effector_type

    @property
    def state(self) -> EffectorState:
        return self._state

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    @abstractmethod
    async def arm(self) -> None:
        """Prepare the effector for use."""
        ...

    @abstractmethod
    async def disarm(self) -> None:
        """Safe the effector."""
        ...

    @abstractmethod
    async def activate(self, target_params: dict) -> bool:
        """Execute the countermeasure. Returns True on success."""
        ...

    @abstractmethod
    async def abort(self) -> None:
        """Emergency abort / safe immediately."""
        ...

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    @abstractmethod
    def is_ready(self) -> bool:
        """Return True when effector can be activated."""
        ...

    @abstractmethod
    def remaining_uses(self) -> int:
        """Return how many times this effector can be used (-1 = unlimited)."""
        ...