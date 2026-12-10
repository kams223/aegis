"""Tests for the terrain height field and line of sight."""

import pytest

from aegis.world_model.terrain import TerrainConfig, TerrainGrid

FLAT = """# flat ground
-100,-100,0
0,-100,0
100,-100,0
-100,0,0
0,0,0
100,0,0
-100,100,0
0,100,0
100,100,0
"""

RIDGE = """x,y,z
-100,-100,0
0,-100,0
100,-100,0
-100,0,0
0,0,80
100,0,0
-100,100,0
0,100,0
100,100,0
"""


def _grid(tmp_path, text, name="terrain.csv") -> TerrainGrid:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")

    return TerrainGrid.from_file(path)


# ---------------------------------------------------------------------------
# height
# ---------------------------------------------------------------------------


def test_flat_ground_reads_zero(tmp_path):
    grid = _grid(tmp_path, FLAT)

    assert grid.height_at(0.0, 0.0) == pytest.approx(0.0)
    assert grid.height_at(100.0, 100.0) == pytest.approx(0.0)


def test_a_ridge_is_interpolated(tmp_path):
    grid = _grid(tmp_path, RIDGE)

    assert grid.height_at(0.0, 0.0) == pytest.approx(80.0)
    assert grid.height_at(0.0, 50.0) == pytest.approx(40.0)
    assert grid.height_at(0.0, -50.0) == pytest.approx(40.0)


def test_outside_the_survey_is_unknown_not_zero(tmp_path):
    """A grid must not invent ground it did not survey."""

    grid = _grid(tmp_path, FLAT)

    assert grid.height_at(500.0, 0.0) is None
    assert grid.height_at(0.0, -500.0) is None


def test_a_header_line_is_tolerated(tmp_path):
    assert _grid(tmp_path, RIDGE).height_at(0.0, 0.0) == pytest.approx(
        80.0
    )


def test_irregular_spacing_is_rejected(tmp_path):
    path = tmp_path / "ragged.csv"
    path.write_text(
        "-100,0,0\n0,0,0\n150,0,0\n-100,100,0\n0,100,0\n150,100,0\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="evenly spaced"):
        TerrainGrid.from_file(path)


def test_a_missing_file_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        TerrainGrid.from_file(tmp_path / "absent.csv")


# ---------------------------------------------------------------------------
# line of sight
# ---------------------------------------------------------------------------


def test_flat_ground_does_not_block(tmp_path):
    grid = _grid(tmp_path, FLAT)

    assert grid.line_of_sight(
        (-50.0, 0.0, 20.0), (50.0, 0.0, 20.0)
    ) is True


def test_a_ridge_blocks_a_low_line_of_sight(tmp_path):
    grid = _grid(tmp_path, RIDGE)

    assert grid.line_of_sight(
        (-100.0, 0.0, 20.0), (100.0, 0.0, 20.0)
    ) is False


def test_a_high_line_of_sight_clears_the_ridge(tmp_path):
    grid = _grid(tmp_path, RIDGE)

    assert grid.line_of_sight(
        (-100.0, 0.0, 200.0), (100.0, 0.0, 200.0)
    ) is True


def test_unsurveyed_ground_does_not_block(tmp_path):
    """Outside coverage there is no evidence of an obstruction."""

    grid = _grid(tmp_path, FLAT)

    assert grid.line_of_sight(
        (400.0, 0.0, 20.0), (600.0, 0.0, 20.0)
    ) is True


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_terrain_config_defaults_to_a_safe_margin():
    config = TerrainConfig(path="terrain.csv")

    assert config.safety_margin_m == pytest.approx(30.0)
