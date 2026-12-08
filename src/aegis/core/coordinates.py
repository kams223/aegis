"""Coordinate frames and transforms for the Aegis counter-drone system.

World frame: local ENU (East, North, Up) tangent plane anchored at a
configured origin. GeoPosition stores WGS84 for global interoperability.
"""

import math
from dataclasses import dataclass


# ---------------------------------------------------------------------------
# WGS84 constants
# ---------------------------------------------------------------------------

WGS84_A = 6378137.0  # semi-major axis (m)
WGS84_F = 1.0 / 298.257223563  # flattening
WGS84_E2 = 2 * WGS84_F - WGS84_F * WGS84_F  # first eccentricity squared


@dataclass(frozen=True, slots=True)
class GeoPosition:
    """WGS84 geodetic position."""

    lat: float  # degrees, -90 .. +90
    lon: float  # degrees, -180 .. +180
    alt: float  # metres above ellipsoid

    def __post_init__(self) -> None:
        if not (-90.0 <= self.lat <= 90.0):
            raise ValueError(f"lat {self.lat} out of range [-90, 90]")
        if not (-180.0 <= self.lon <= 180.0):
            raise ValueError(f"lon {self.lon} out of range [-180, 180]")


@dataclass(frozen=True, slots=True)
class EnuOrigin:
    """Local ENU (East, North, Up) tangent-plane origin in WGS84."""

    geo: GeoPosition


@dataclass(frozen=True, slots=True)
class EnuPosition:
    """Position in a local ENU frame, metres east / north / up from origin."""

    east: float
    north: float
    up: float

    def distance_to(self, other: "EnuPosition") -> float:
        de = self.east - other.east
        dn = self.north - other.north
        du = self.up - other.up
        return math.sqrt(de * de + dn * dn + du * du)


# ---------------------------------------------------------------------------
# ENU ↔ WGS84 (simple tangent-plane approximation, good for <~100 km)
# ---------------------------------------------------------------------------

def geo_to_enu(geo: GeoPosition, origin: EnuOrigin) -> EnuPosition:
    """Convert a WGS84 position to ENU relative to *origin*."""

    lat0 = math.radians(origin.geo.lat)
    lon0 = math.radians(origin.geo.lon)
    h0 = origin.geo.alt

    lat = math.radians(geo.lat)
    lon = math.radians(geo.lon)
    h = geo.alt

    sin_lat0 = math.sin(lat0)
    cos_lat0 = math.cos(lat0)

    # radii of curvature at origin latitude
    tmp = 1.0 - WGS84_E2 * sin_lat0 * sin_lat0
    rn = WGS84_A / math.sqrt(tmp)  # prime vertical
    rm = WGS84_A * (1.0 - WGS84_E2) / (tmp * math.sqrt(tmp))  # meridian

    dlat = lat - lat0
    dlon = lon - lon0

    east = (rn + h0) * math.cos(lat0) * dlon
    north = (rm + h0) * dlat
    up = h - h0

    return EnuPosition(east=east, north=north, up=up)


def enu_to_geo(enu: EnuPosition, origin: EnuOrigin) -> GeoPosition:
    """Convert an ENU position back to WGS84 (approximate inverse)."""

    lat0 = math.radians(origin.geo.lat)
    lon0 = math.radians(origin.geo.lon)
    h0 = origin.geo.alt

    sin_lat0 = math.sin(lat0)
    cos_lat0 = math.cos(lat0)

    tmp = 1.0 - WGS84_E2 * sin_lat0 * sin_lat0
    rn = WGS84_A / math.sqrt(tmp)
    rm = WGS84_A * (1.0 - WGS84_E2) / (tmp * math.sqrt(tmp))

    dlat = enu.north / (rm + h0)
    dlon = enu.east / ((rn + h0) * cos_lat0)

    lat = lat0 + dlat
    lon = lon0 + dlon
    alt = h0 + enu.up

    return GeoPosition(
        lat=math.degrees(lat),
        lon=math.degrees(lon),
        alt=alt,
    )