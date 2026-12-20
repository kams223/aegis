"""Scripted ground truth for the Aegis simulator.

A scenario describes what is physically in the airspace: where each
object is, how it moves, and whether it is cooperative. It says nothing
about sensors or the fleet — that is the simulator's composition.

Keeping ground truth separate from perception is what makes the simulator
useful: the truth is known, so every track can be scored against it.

Target motion models are inspired by the evasive patterns used in the
Autonomous Intercept Drone project (circle, sinusoidal, random walk).
They are reimplemented here rather than copied: these are a dozen lines
of trigonometry, and that project carries no licence grant for its
simulation package. Their purpose is to make Aegis's own tracking and
threat assessment face targets that do not fly in a straight line.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# motion models
# ---------------------------------------------------------------------------


class MotionModel:
    """Advance a target's position and velocity by one step."""

    def update(self, target: "SimTarget", dt: float) -> None:
        raise NotImplementedError


@dataclass
class LinearMotion(MotionModel):
    """Constant velocity — the trivial case."""

    def update(self, target: "SimTarget", dt: float) -> None:
        x, y, z = target.position
        vx, vy, vz = target.velocity
        target.position = (
            x + vx * dt,
            y + vy * dt,
            max(0.0, z + vz * dt),
        )


@dataclass
class CircularMotion(MotionModel):
    """Orbit a point at a fixed radius and angular rate.

    Useful for a contact that loiters over an area rather than crossing
    it — the case where persistence is high but intent may be benign.
    """

    radius_m: float = 50.0
    angular_rate_rad_s: float = 0.08

    _centre: tuple[float, float, float] | None = None
    _angle: float = 0.0

    def update(self, target: "SimTarget", dt: float) -> None:
        if self._centre is None:
            x, y, z = target.position
            self._centre = (x - self.radius_m, y, z)
            self._angle = 0.0

        self._angle += self.angular_rate_rad_s * dt

        cx, cy, cz = self._centre
        angle = self._angle

        target.position = (
            cx + self.radius_m * math.cos(angle),
            cy + self.radius_m * math.sin(angle),
            cz,
        )

        speed = self.radius_m * self.angular_rate_rad_s
        target.velocity = (
            -speed * math.sin(angle),
            speed * math.cos(angle),
            0.0,
        )


@dataclass
class SinusoidalMotion(MotionModel):
    """Weave while closing: constant forward speed plus a lateral sine.

    This is the pattern that most directly stresses a tracker. The
    velocity estimate must follow a continuously changing vector while
    the position estimate stays inside the association gate.
    """

    forward_speed_mps: float = 18.0
    lateral_speed_mps: float = 5.0
    frequency_hz: float = 0.1
    heading_deg: float = 225.0

    def update(self, target: "SimTarget", dt: float) -> None:
        heading = math.radians(self.heading_deg)
        forward = (math.cos(heading), math.sin(heading))
        lateral_axis = (-forward[1], forward[0])

        lateral = self.lateral_speed_mps * math.sin(
            2.0 * math.pi * self.frequency_hz * target.elapsed_s
        )

        vx = forward[0] * self.forward_speed_mps + (
            lateral_axis[0] * lateral
        )
        vy = forward[1] * self.forward_speed_mps + (
            lateral_axis[1] * lateral
        )

        x, y, z = target.position
        target.position = (x + vx * dt, y + vy * dt, z)
        target.velocity = (vx, vy, 0.0)


@dataclass
class RandomWalkMotion(MotionModel):
    """Irregular motion: noisy acceleration, bounded speed, soft containment.

    Deterministic for a given seed, so a scenario that uses it still
    reproduces.
    """

    max_speed_mps: float = 8.0
    acceleration_noise: float = 1.0
    containment_radius_m: float = 300.0
    centre: tuple[float, float, float] = (0.0, 0.0, 0.0)
    seed: int = 7

    _rng: random.Random | None = None

    def update(self, target: "SimTarget", dt: float) -> None:
        if self._rng is None:
            self._rng = random.Random(self.seed)

        vx, vy, _ = target.velocity

        x, y, z = target.position
        cx, cy, _ = self.centre
        dx, dy = x - cx, y - cy
        distance = math.hypot(dx, dy)

        # steer back inside the containment volume instead of escaping it
        if distance > self.containment_radius_m and distance > 1e-9:
            pull = (distance - self.containment_radius_m) * 0.5
            vx -= (dx / distance) * pull * dt
            vy -= (dy / distance) * pull * dt

        vx += self._rng.gauss(0.0, self.acceleration_noise)
        vy += self._rng.gauss(0.0, self.acceleration_noise)

        speed = math.hypot(vx, vy)

        if speed > self.max_speed_mps:
            scale = self.max_speed_mps / speed
            vx *= scale
            vy *= scale

        target.position = (x + vx * dt, y + vy * dt, z)
        target.velocity = (vx, vy, 0.0)


# ---------------------------------------------------------------------------
# targets and scenarios
# ---------------------------------------------------------------------------


@dataclass
class SimTarget:
    """One physical object in the simulated airspace."""

    name: str
    label: str
    position: tuple[float, float, float]
    velocity: tuple[float, float, float] = (0.0, 0.0, 0.0)

    # cooperative Aegis / registered asset: broadcasts a signed beacon
    beacon_secret: str | None = None

    # when set, the model owns position and velocity
    motion: MotionModel | None = None

    # simulated countermeasure effect: None while unaffected,
    # otherwise "jammed", "captured" or "destroyed"
    effect: str | None = None
    effect_at_s: float | None = None

    elapsed_s: float = 0.0
    _distance_travelled_m: float = 0.0

    def apply_effect(self, effect: str) -> bool:
        """Record a countermeasure effect once; returns whether it landed."""

        if self.effect is not None:
            return False

        self.effect = effect
        self.effect_at_s = self.elapsed_s
        self.velocity = (0.0, 0.0, 0.0)

        return True

    @property
    def neutralized(self) -> bool:
        return self.effect in ("jammed", "captured", "destroyed")

    def advance(self, dt: float) -> None:
        self.elapsed_s += dt

        if self.neutralized:
            # a jammed or captured drone stops responding; a destroyed
            # one is gone and is filtered out of the sensed positions
            self.velocity = (0.0, 0.0, 0.0)
            return

        previous_x, previous_y, previous_z = self.position

        if self.motion is None:
            LinearMotion().update(self, dt)
        else:
            self.motion.update(self, dt)

        x, y, z = self.position
        self._distance_travelled_m += math.dist(
            (previous_x, previous_y, previous_z), (x, y, z)
        )

    @property
    def speed(self) -> float:
        vx, vy, vz = self.velocity
        return math.sqrt(vx * vx + vy * vy + vz * vz)

    @property
    def distance_travelled_m(self) -> float:
        return self._distance_travelled_m


@dataclass
class Scenario:
    """A named, scripted airspace situation."""

    name: str
    description: str
    duration_s: float
    targets: list[SimTarget] = field(default_factory=list)

    def advance(self, dt: float) -> None:
        for target in self.targets:
            target.advance(dt)

    @property
    def observable_targets(self) -> list[SimTarget]:
        """Targets a sensor can still see: a destroyed one is gone."""

        return [
            target
            for target in self.targets
            if target.effect != "destroyed"
        ]

    @property
    def positions(self) -> list[tuple[float, float, float]]:
        return [target.position for target in self.observable_targets]


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------


def intruder_scenario() -> Scenario:
    """One uncooperative quadcopter closing on the protected zone."""

    return Scenario(
        name="intruder",
        description=(
            "A single uncooperative quadcopter approaches from the "
            "north-east and enters the protected airspace at about 20 m/s."
        ),
        duration_s=35.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(760.0, 420.0, 85.0),
                velocity=(-18.0, -9.0, 0.0),
            ),
        ],
    )


def friendly_scenario() -> Scenario:
    """One beacon-authenticated friendly crossing the same airspace."""

    return Scenario(
        name="friendly",
        description=(
            "An Aegis-authenticated asset crosses the protected airspace "
            "at 15 m/s. It must be identified as friendly and never task "
            "an interceptor."
        ),
        duration_s=25.0,
        targets=[
            SimTarget(
                name="asset-alpha",
                label="drone",
                position=(700.0, -300.0, 120.0),
                velocity=(-15.0, 5.0, 0.0),
                beacon_secret="sim-asset-alpha-secret",
            ),
        ],
    )


def mixed_scenario() -> Scenario:
    """An intruder, a friendly, and a bird-like low-threat contact."""

    return Scenario(
        name="mixed",
        description=(
            "An intruder closes on the zone while a friendly asset crosses "
            "it and a slow bird-like contact loiters well outside it. Only "
            "the intruder should be engaged."
        ),
        duration_s=35.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(760.0, 420.0, 85.0),
                velocity=(-18.0, -9.0, 0.0),
            ),
            SimTarget(
                name="asset-alpha",
                label="drone",
                position=(700.0, -300.0, 120.0),
                velocity=(-15.0, 5.0, 0.0),
                beacon_secret="sim-asset-alpha-secret",
            ),
            SimTarget(
                name="bird-1",
                label="bird",
                position=(950.0, 820.0, 35.0),
                velocity=(-3.0, -2.0, 0.0),
            ),
        ],
    )


def swarm_scenario() -> Scenario:
    """Three intruders converging from different bearings."""

    return Scenario(
        name="swarm",
        description=(
            "Three uncooperative quadcopters converge on the protected "
            "zone from the north, east, and south-east. One interceptor "
            "cannot service all three — this scenario exists to show "
            "tasking limits, not to be won."
        ),
        duration_s=35.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(760.0, 420.0, 85.0),
                velocity=(-18.0, -9.0, 0.0),
            ),
            SimTarget(
                name="contact-2",
                label="drone",
                position=(820.0, -180.0, 95.0),
                velocity=(-20.0, 4.0, 0.0),
            ),
            SimTarget(
                name="contact-3",
                label="drone",
                position=(240.0, 780.0, 110.0),
                velocity=(-4.0, -17.0, 0.0),
            ),
        ],
    )


def evasive_scenario() -> Scenario:
    """Manoeuvring contacts: a weaver, a loiterer, and a random walker.

    Straight-line targets flatter both the tracker and the threat
    scorer. This scenario exists so the metrics have something to say.
    """

    return Scenario(
        name="evasive",
        description=(
            "Three manoeuvring contacts: one weaves while closing on the "
            "zone, one loiters in a slow circle at its edge, and one "
            "moves irregularly across the approach. None fly straight."
        ),
        duration_s=45.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(760.0, 420.0, 85.0),
                velocity=(-18.0, -9.0, 0.0),
                motion=SinusoidalMotion(
                    forward_speed_mps=18.0,
                    lateral_speed_mps=5.0,
                    frequency_hz=0.1,
                    heading_deg=225.0,
                ),
            ),
            SimTarget(
                name="contact-2",
                label="drone",
                position=(420.0, 300.0, 90.0),
                velocity=(0.0, 0.0, 0.0),
                motion=CircularMotion(
                    radius_m=40.0,
                    angular_rate_rad_s=0.05,
                ),
            ),
            SimTarget(
                name="contact-3",
                label="drone",
                position=(500.0, -420.0, 70.0),
                velocity=(3.0, 3.0, 0.0),
                motion=RandomWalkMotion(
                    max_speed_mps=8.0,
                    acceleration_noise=1.2,
                    containment_radius_m=250.0,
                    centre=(400.0, -300.0, 70.0),
                    seed=11,
                ),
            ),
        ],
    )


def live_scenario() -> Scenario:
    """No scripted targets: the sensors supply the picture.

    Used when Aegis watches a real or simulated world instead of a
    scenario. With no ``simulated_*`` sensors configured, nothing is
    injected anywhere, so this scenario only supplies a name and a loop
    that keeps running until the operator stops it.
    """

    return Scenario(
        name="live",
        description=(
            "No scripted targets. Sensor adapters (udp_radar, radar_feed, "
            "replay) supply every detection."
        ),
        duration_s=3600.0,
        targets=[],
    )


SCENARIO_FACTORIES: dict[str, Callable[[], Scenario]] = {
    "intruder": intruder_scenario,
    "friendly": friendly_scenario,
    "mixed": mixed_scenario,
    "swarm": swarm_scenario,
    "evasive": evasive_scenario,
    "live": live_scenario,
}

SCENARIO_NAMES = tuple(sorted(SCENARIO_FACTORIES))


def get_scenario(name: str) -> Scenario:
    """Build a fresh scenario by name."""

    try:
        factory = SCENARIO_FACTORIES[name]

    except KeyError as error:
        raise ValueError(
            f"Unknown scenario {name!r}. "
            f"Available: {', '.join(SCENARIO_NAMES)}"
        ) from error

    return factory()
