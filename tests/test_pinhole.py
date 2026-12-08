import math

import pytest

from aegis.core.pinhole import PinholeIntrinsics, image_point_to_camera_ray


def test_principal_point_points_forward():
    intrinsics = PinholeIntrinsics(fx=800, fy=600, cx=320, cy=240)
    assert image_point_to_camera_ray(320, 240, intrinsics) == (0, 0, 1)


@pytest.mark.parametrize(
    "u, v, expected",
    [(1120, 240, (1, 0, 1)), (-480, 240, (-1, 0, 1)),
     (320, 840, (0, 1, 1)), (320, -360, (0, -1, 1)),
     (1120, 840, (1, 1, 1))],
)
def test_camera_axes_and_distinct_focal_lengths(u, v, expected):
    intrinsics = PinholeIntrinsics(fx=800, fy=600, cx=320, cy=240)
    ray = image_point_to_camera_ray(u, v, intrinsics)
    length = math.sqrt(sum(component ** 2 for component in expected))
    assert ray == pytest.approx(tuple(component / length for component in expected))
    assert math.hypot(*ray) == pytest.approx(1)


def test_subpixel_point_round_trips_through_pinhole_equations():
    intrinsics = PinholeIntrinsics(fx=713.5, fy=602.25, cx=319.5, cy=239.5)
    u, v = 123.125, 456.875
    x, y, z = image_point_to_camera_ray(u, v, intrinsics)
    assert z > 0
    assert intrinsics.fx * x / z + intrinsics.cx == pytest.approx(u)
    assert intrinsics.fy * y / z + intrinsics.cy == pytest.approx(v)


@pytest.mark.parametrize("field", ["fx", "fy", "cx", "cy"])
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_intrinsics_reject_nonfinite_values(field, value):
    values = dict(fx=800, fy=600, cx=320, cy=240)
    values[field] = value
    with pytest.raises(ValueError, match="finite"):
        PinholeIntrinsics(**values)


@pytest.mark.parametrize("field", ["fx", "fy"])
@pytest.mark.parametrize("value", [0, -1])
def test_intrinsics_reject_nonpositive_focal_lengths(field, value):
    values = dict(fx=800, fy=600, cx=320, cy=240)
    values[field] = value
    with pytest.raises(ValueError, match="positive"):
        PinholeIntrinsics(**values)


@pytest.mark.parametrize("u, v", [(math.nan, 0), (math.inf, 0), (-math.inf, 0),
                                  (0, math.nan), (0, math.inf), (0, -math.inf)])
def test_projection_rejects_nonfinite_points(u, v):
    with pytest.raises(ValueError, match="finite"):
        image_point_to_camera_ray(u, v, PinholeIntrinsics(1, 1, 0, 0))


def test_large_finite_coordinates_still_produce_a_unit_ray():
    ray = image_point_to_camera_ray(1.7e308, 1.7e308, PinholeIntrinsics(1, 1, 0, 0))
    assert all(math.isfinite(component) for component in ray)
    assert math.hypot(*ray) == pytest.approx(1)
    assert ray[2] > 0


def test_projection_rejects_normalized_coordinate_overflow():
    with pytest.raises(ValueError, match="finite"):
        image_point_to_camera_ray(1e308, 0, PinholeIntrinsics(0.1, 1, 0, 0))
