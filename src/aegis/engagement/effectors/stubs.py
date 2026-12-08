"""RF jammer effector — disrupts drone control/video links.

Protocol-specific jamming for common drone frequencies:
  - 2.4 GHz (control + video)
  - 5.8 GHz (video)
  - 433/868/915 MHz (long-range control)

In simulation mode, jamming always succeeds.
"""

from aegis.core.types import CountermeasureType
from aegis.engagement.effectors.base import Effector, EffectorState


class RFJammer(Effector):
    """Protocol-aware RF jamming effector."""

    def __init__(self, effector_id: str = "rf_jammer_01") -> None:
        super().__init__(effector_id, CountermeasureType.RF_JAM)
        self._armed = False

    async def arm(self) -> None:
        self._armed = True
        self._state = EffectorState.ARMED

    async def disarm(self) -> None:
        self._armed = False
        self._state = EffectorState.IDLE

    async def activate(self, target_params: dict) -> bool:
        if not self._armed:
            return False
        self._state = EffectorState.ACTIVE
        # in production: activate SDR jamming on target frequencies
        return True

    async def abort(self) -> None:
        self._armed = False
        self._state = EffectorState.IDLE

    def is_ready(self) -> bool:
        return self._armed

    def remaining_uses(self) -> int:
        return -1  # unlimited (power-dependent)


class NetLauncher(Effector):
    """Physical net capture effector."""

    def __init__(self, effector_id: str = "net_launcher_01") -> None:
        super().__init__(effector_id, CountermeasureType.NET_CAPTURE)
        self._armed = False
        self._nets_remaining = 3

    async def arm(self) -> None:
        self._armed = True
        self._state = EffectorState.ARMED

    async def disarm(self) -> None:
        self._armed = False
        self._state = EffectorState.IDLE

    async def activate(self, target_params: dict) -> bool:
        if not self._armed or self._nets_remaining <= 0:
            return False
        self._state = EffectorState.ACTIVE
        self._nets_remaining -= 1
        return True

    async def abort(self) -> None:
        self._armed = False
        self._state = EffectorState.IDLE

    def is_ready(self) -> bool:
        return self._armed and self._nets_remaining > 0

    def remaining_uses(self) -> int:
        return self._nets_remaining


class KineticEffector(Effector):
    """Kinetic hard-kill effector (projectile / missile)."""

    def __init__(self, effector_id: str = "kinetic_01") -> None:
        super().__init__(effector_id, CountermeasureType.KINETIC)
        self._armed = False
        self._rounds_remaining = 2

    async def arm(self) -> None:
        self._armed = True
        self._state = EffectorState.ARMED

    async def disarm(self) -> None:
        self._armed = False
        self._state = EffectorState.IDLE

    async def activate(self, target_params: dict) -> bool:
        if not self._armed or self._rounds_remaining <= 0:
            return False
        self._state = EffectorState.ACTIVE
        self._rounds_remaining -= 1
        return True

    async def abort(self) -> None:
        self._armed = False
        self._state = EffectorState.IDLE

    def is_ready(self) -> bool:
        return self._armed and self._rounds_remaining > 0

    def remaining_uses(self) -> int:
        return self._rounds_remaining