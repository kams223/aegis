"""Terrain: a height field, and what it blocks.

A ground sensor cannot see through a hill, and an interceptor cannot fly
through one. This module holds the height field and the two questions
asked of it: what is the ground height here, and is there line of sight
between two points.

The grid is a plain text file of ``x,y,z`` samples on a regular lattice.
No new dependency, no projection: the coordinates are the same ENU metres
everything else in Aegis uses, and a point outside the surveyed area has
**no** height rather than a guessed one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

SAMPLE_EPSILON = 1e-6


@dataclass(frozen=True)
class TerrainConfig:
    """Where the terrain is, and how close to it a vehicle may fly."""

    path: str
    safety_margin_m: float = 30.0


class TerrainGrid:
    """Regular-lattice height field in ENU metres."""

    def __init__(
        self,
        heights: list[list[float]],
        xs: list[float],
        ys: list[float],
    ) -> None:
        if len(heights) != len(ys):
            raise ValueError("height rows must match the y samples")
        if any(len(row) != len(xs) for row in heights):
            raise ValueError("height columns must match the x samples")
        if len(xs) < 2 or len(ys) < 2:
            raise ValueError("a terrain grid needs at least 2x2 samples")

        self._heights = heights
        self._xs = xs
        self._ys = ys
        self._dx = xs[1] - xs[0]
        self._dy = ys[1] - ys[0]

    # ------------------------------------------------------------------
    # loading
    # ------------------------------------------------------------------

    @classmethod
    def from_file(cls, path: str | Path) -> "TerrainGrid":
        samples: dict[tuple[float, float], float] = {}
        header_skipped = False

        for line_number, line in enumerate(
            Path(path).read_text(encoding="utf-8").splitlines(),
            start=1,
        ):
            stripped = line.strip()

            if not stripped or stripped.startswith("#"):
                continue

            parts = [
                part
                for part in stripped.replace(",", " ").split()
                if part
            ]

            if len(parts) != 3:
                raise ValueError(
                    f"{path}:{line_number}: expected x,y,z"
                )

            try:
                x, y, z = (float(part) for part in parts)

            except ValueError as error:
                # one leading header line ("x,y,z") is tolerated; a
                # non-numeric sample after that is a real error
                if not header_skipped and not samples:
                    header_skipped = True
                    continue

                raise ValueError(
                    f"{path}:{line_number}: non-numeric sample"
                ) from error

            samples[(round(x, 6), round(y, 6))] = z

        if not samples:
            raise ValueError(f"{path}: no terrain samples")

        xs = sorted({point[0] for point in samples})
        ys = sorted({point[1] for point in samples})

        _require_regular(xs, "x", path)
        _require_regular(ys, "y", path)

        heights = [
            [samples[(x, y)] for x in xs]
            for y in ys
        ]

        return cls(heights, xs, ys)

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (
            self._xs[0],
            self._ys[0],
            self._xs[-1],
            self._ys[-1],
        )

    def height_at(self, x: float, y: float) -> float | None:
        """Bilinear height, or ``None`` outside the surveyed area."""

        fx = (x - self._xs[0]) / self._dx
        fy = (y - self._ys[0]) / self._dy

        if fx < -SAMPLE_EPSILON or fy < -SAMPLE_EPSILON:
            return None
        if fx > len(self._xs) - 1 + SAMPLE_EPSILON:
            return None
        if fy > len(self._ys) - 1 + SAMPLE_EPSILON:
            return None

        ix = min(int(fx), len(self._xs) - 2)
        iy = min(int(fy), len(self._ys) - 2)
        tx = min(max(fx - ix, 0.0), 1.0)
        ty = min(max(fy - iy, 0.0), 1.0)

        z00 = self._heights[iy][ix]
        z10 = self._heights[iy][ix + 1]
        z01 = self._heights[iy + 1][ix]
        z11 = self._heights[iy + 1][ix + 1]

        return (
            z00 * (1 - tx) * (1 - ty)
            + z10 * tx * (1 - ty)
            + z01 * (1 - tx) * ty
            + z11 * tx * ty
        )

    def line_of_sight(
        self,
        start: tuple[float, float, float],
        end: tuple[float, float, float],
        *,
        step_m: float = 10.0,
    ) -> bool:
        """True when nothing on the terrain blocks start→end.

        Samples outside coverage are treated as no obstruction: the grid
        never invents a hill it did not survey. Callers that need
        strictness check ``height_at`` first.
        """

        distance = math.dist(start, end)

        if distance <= 0.0:
            return True

        steps = max(2, int(distance / max(step_m, 1.0)) + 1)

        for index in range(1, steps):
            fraction = index / steps
            x = start[0] + (end[0] - start[0]) * fraction
            y = start[1] + (end[1] - start[1]) * fraction
            z = start[2] + (end[2] - start[2]) * fraction

            ground = self.height_at(x, y)

            if ground is None:
                continue

            if z < ground:
                return False

        return True


def _require_regular(
    samples: list[float], axis: str, path: str | Path
) -> None:
    if len(samples) < 2:
        raise ValueError(f"{path}: need at least two {axis} samples")

    spacing = samples[1] - samples[0]
    tolerance = abs(spacing) * 1e-6 + 1e-6

    for previous, current in zip(samples, samples[1:]):
        if abs((current - previous) - spacing) > tolerance:
            raise ValueError(
                f"{path}: {axis} samples are not evenly spaced"
            )
