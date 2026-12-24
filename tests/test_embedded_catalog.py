"""Le compilateur courant doit être identique sans bibliothèque LDraw externe."""
from __future__ import annotations

import pytest

from legocad import brickify, build_catalog, ldraw_model, parts_index
from legocad.part_rules import part_levels
from legocad.voxel import VoxelGrid


def test_toutes_les_pieces_runtime_sont_embarquees():
    assert len(build_catalog.RUNTIME_IDS) == len(set(build_catalog.RUNTIME_IDS))
    assert set(build_catalog.RUNTIME_IDS) <= set(ldraw_model.PARTS)
    plate = ldraw_model.PARTS["3021"]
    assert (plate["studs_x"], plate["studs_z"], part_levels(plate)) == (3.0, 2.0, 1)
    baseplate = ldraw_model.PARTS["3857"]
    assert (baseplate["studs_x"], baseplate["studs_z"]) == (32.0, 16.0)
    assert part_levels(ldraw_model.PARTS["54200"]) == 2
    assert part_levels(ldraw_model.PARTS["98138"]) == 1


def test_fiches_runtime_ne_appellent_jamais_lexterne(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("accès à la bibliothèque LDraw externe interdit")

    monkeypatch.setattr(parts_index, "get", forbidden)
    monkeypatch.setattr(build_catalog, "parse_part", forbidden)
    for part_id in build_catalog.RUNTIME_IDS:
        data = ldraw_model._part_data(part_id)
        assert data is not None
        assert data["studs_x"] > 0 and data["studs_z"] > 0
        assert part_levels(data) >= 1


def _grid(kind: str) -> tuple[VoxelGrid, set[str]]:
    grid = VoxelGrid()
    if kind == "plate-2x3":
        grid.box(0, 0, 0, 3, 3, 2, "4")
        return grid, {"3021"}
    if kind == "cheese-slope":
        grid.box(0, 0, 0, 2, 3, 2, "4")
        grid.box(0, 3, 0, 1, 2, 1, "4")
        return grid, {"54200"}
    if kind == "round-tile":
        grid.box(0, 0, 0, 1, 2, 1, "4")
        return grid, {"98138"}
    raise ValueError(kind)


@pytest.mark.parametrize("kind", ["plate-2x3", "cheese-slope", "round-tile"])
def test_brickify_est_identique_sans_acces_externe(monkeypatch, kind):
    grid, required_parts = _grid(kind)
    expected_model, expected_report = brickify.brickify(grid, "embedded-catalog")
    assert required_parts <= {brick["part_id"] for brick in expected_model.bricks}

    def forbidden(*args, **kwargs):
        raise AssertionError("accès à la bibliothèque LDraw externe interdit")

    monkeypatch.setattr(parts_index, "get", forbidden)
    monkeypatch.setattr(build_catalog, "parse_part", forbidden)
    actual_model, actual_report = brickify.brickify(grid, "embedded-catalog")

    assert actual_model.bricks == expected_model.bricks
    assert actual_model.extras == expected_model.extras
    for key in (
        "pieces", "coverage", "islands", "min_stability", "build_error_count",
        "removed_cells", "slopes",
    ):
        assert actual_report.get(key) == expected_report.get(key), key


def test_dimensions_manquantes_hors_catalogue_sont_un_echec_explicite(monkeypatch):
    part_id = "999999"
    assert part_id not in ldraw_model.PARTS
    monkeypatch.setattr(
        parts_index, "get",
        lambda value: {"desc": "Pièce sans .dat", "family": "brick", "height_ldu": 24},
    )
    monkeypatch.setattr(build_catalog, "parse_part", lambda path: (None, None))
    model = ldraw_model.LDrawModel("missing-dimensions")
    with pytest.raises(ldraw_model.UnknownPartError, match="dimensions .dat indisponibles"):
        model.part(part_id)
    assert model.bricks == []
