"""RF jammer effector — protocol-specific jamming for drone control/video links.

Handles frequency-hopping spread spectrum (FHSS) jamming across common
drone bands: 2.4 GHz, 5.8 GHz, 433/868/915 MHz.
"""

from aegis.core.types import CountermeasureType
from aegis.engagement.effectors.base import Effector, EffectorState


class RFJammer(Effector):
    """Directional RF jamming effector for drone neutralization."""

    def __init__(self, effector_id: str = "rf_jammer_01") -> None:
        super().__init__(effector_id, CountermeasureType.RF_JAM)
        self._armed = False
        self._active_frequency_hz: float | None = None
        self._jam_power_watts: float = 10.0

    async def arm(self) -> None:
        self._armed = True
        self._state = EffectorState.ARMED

    async def disarm(self) -> None:
        self._armed = False
        self._active_frequency_hz = None
        self._state = EffectorState.IDLE

    async def activate(self, target_params: dict) -> bool:
        if not self._armed:
            return False
        self._active_frequency_hz = target_params.get(
            "frequency_hz", 2450e6
        )
        self._state = EffectorState.ACTIVE
        return True

    async def abort(self) -> None:
        await self.disarm()

    def is_ready(self) -> bool:
        return self._armed

    def remaining_uses(self) -> int:
        return -1  # unlimited (power supply dependent)


class NetLauncher(Effector):
    """Compressed-gas net launcher for physical drone capture."""

    def __init__(self, effector_id: str = "net_launcher_01") -> None:
        super().__init__(effector_id, CountermeasureType.NET_CAPTURE)
        self._armed = False
        self._nets_remaining: int = 3
        self._max_range_m: float = 15.0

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
        await self.disarm()

    def is_ready(self) -> bool:
        return self._armed and self._nets_remaining > 0

    def remaining_uses(self) -> int:
        return self._nets_remaining


class KineticEffector(Effector):
    """Kinetic hard-kill effector (projectile/missile system)."""

    def __init__(self, effector_id: str = "kinetic_01") -> None:
        super().__init__(effector_id, CountermeasureType.KINETIC)
        self._armed = False
        self._rounds_remaining: int = 2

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
        await self.disarm()

    def is_ready(self) -> bool:
        return self._armed and self._rounds_remaining > 0

    def remaining_uses(self) -> int:
        return self._rounds_remaining