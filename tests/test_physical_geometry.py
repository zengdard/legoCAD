from __future__ import annotations

import json
from pathlib import Path

import pytest

from legocad import build_catalog, ldr_io, ldraw_model, voxel
from legocad.build_catalog import PINNED_BOUNDS_PROVENANCE
from legocad.ldraw_model import LDrawModel, transformed_part_bounds
from legocad.part_rules import part_levels


def _pose(model: LDrawModel, brick: dict) -> tuple[tuple[float, ...], tuple[float, ...]]:
    pos, matrix = model.brick_pose(brick)
    return pos, matrix


def test_embedded_catalog_has_valid_real_bounds_and_corrected_levels():
    assert len(ldraw_model.PARTS) == 62
    for part_id, part in ldraw_model.PARTS.items():
        lo, hi = ldraw_model.part_bounds(part)
        assert all(hi[axis] > lo[axis] for axis in range(3)), part_id
    assert part_levels(ldraw_model.PARTS["6233"]) == 6
    assert part_levels(ldraw_model.PARTS["98100"]) == 3


def test_mixed_brick_plate_stack_uses_native_top_origins():
    model = LDrawModel("mixed-stack")
    lower = model.place("3005", 0, 0, 0)
    plate = model.place("3024", 0, 0, 3)
    upper = model.place("3005", 0, 0, 4)

    # Mesures épinglées : corps 3005 y=[0,24], corps 3024 y=[0,8].
    # Les positions attendues placent les faces à -24 puis -32, sans trou ni
    # interpénétration des corps (les tenons sont hors de ces intervalles).
    assert _pose(model, lower)[0] == (10, -24, 10)
    assert _pose(model, plate)[0] == (10, -32, 10)
    assert _pose(model, upper)[0] == (10, -56, 10)
    assert -32 + 8 == -24   # face basse de la plaque = haut de la brique inférieure
    assert -56 + 24 == -32  # face basse de la brique supérieure = haut de la plaque


@pytest.mark.parametrize(
    ("rot", "expected"),
    [
        (0, (60, -48, 130)),
        (90, (90, -48, 100)),
        (180, (60, -48, 90)),
        (270, (50, -48, 100)),
    ],
)
def test_decentered_slope_all_rotations_align_real_bounds(rot, expected):
    model = LDrawModel("slope")
    brick = model.place("3298", 2, 4, 3, rot=rot)
    pos, matrix = _pose(model, brick)
    assert pos == expected

    # Bornes natives 3298 épinglées : lo=(-20,-4,-50), hi=(20,24,10).
    # Quelle que soit la rotation Y, le coin monde reste la cellule (2,4), et
    # le plan de pose du niveau 3 reste Y=-24.
    world_lo, world_hi = transformed_part_bounds(model.part("3298"), pos, matrix)
    assert world_lo[0] == 40
    assert world_lo[2] == 80
    assert world_hi[1] == -24


def test_bottom_origin_slope_and_baseplate_keep_grid_plane():
    model = LDrawModel("origins")
    cheese = model.place("54200", 0, 0, 0)
    assert _pose(model, cheese)[0] == (10, 0, 10)

    other = LDrawModel("baseplate")
    base = other.place("3811", 0, 0, 0)
    assert _pose(model=other, brick=base)[0] == (320, -4, 320)
    _lo, hi = transformed_part_bounds(other.part("3811"), *_pose(other, base))
    assert hi[1] == 0


def test_generated_ldr_roundtrip_preserves_mixed_geometry(tmp_path):
    model = LDrawModel("roundtrip")
    model.place("3005", 0, 0, 0)
    model.place("3024", 0, 0, 3)
    model.place("3005", 0, 0, 4)
    model.place("3298", 2, 0, 0, rot=90)
    path = tmp_path / "roundtrip.ldr"
    model.save(path)

    imported = voxel.from_ldr(path)
    expected = voxel.from_model(model)
    assert imported.cells == expected.cells


def test_native_import_reads_real_top_origin_as_ground_level(tmp_path):
    path = tmp_path / "native.ldr"
    path.write_text(
        "1 4 0 -24 0 1 0 0 0 1 0 0 0 1 3005.dat\n",
        encoding="utf-8",
    )
    model, stats = ldr_io.load(path)
    assert stats["pieces"] == 1
    assert stats["collisions"] == 0
    assert model.bricks[0]["y"] == 0


def test_runtime_part_preserves_bounds_and_rejects_missing_ones(monkeypatch):
    bounds = {"lo": [-10, -4, -10], "hi": [10, 24, 10]}
    monkeypatch.setattr(build_catalog, "parse_part", lambda path: ("Brick", (20, 28, 20)))
    monkeypatch.setattr(build_catalog, "parse_part_bounds", lambda path: bounds)
    info = {"desc": "Brick", "family": "brick", "height_ldu": 24}
    data = build_catalog.runtime_part(Path("3005.dat"), info)
    assert data is not None and data["bounds_ldu"] == bounds

    monkeypatch.setattr(build_catalog, "parse_part_bounds", lambda path: None)
    assert build_catalog.runtime_part(Path("3005.dat"), info) is None


def test_catalog_regeneration_does_not_overwrite_pinned_bounds(monkeypatch, tmp_path):
    parts = tmp_path / "parts"
    parts.mkdir()
    (parts / "3005.dat").write_text(
        "0 Brick 1 x 1\n4 16 -10 24 -10 10 24 -10 10 0 -10 -10 0 -10\n",
        encoding="utf-8",
    )
    pinned = {"lo": [-10, -4, -10], "hi": [10, 24, 10]}
    conservative = {"lo": [-11, -5, -11], "hi": [11, 25, 11]}
    (tmp_path / "pieces_catalog.json").write_text(json.dumps({
        "colors": {"44": {"name": "Custom", "hex": "#123456"}},
        "parts": {"3005": {"bounds_ldu": pinned}},
        "bounds_provenance": PINNED_BOUNDS_PROVENANCE,
    }), encoding="utf-8")
    monkeypatch.setattr(build_catalog, "DATA_DIR", tmp_path)
    monkeypatch.setattr(build_catalog, "LDRAW_PARTS", parts)
    monkeypatch.setattr(build_catalog, "CURATED_IDS", ["3005"])
    monkeypatch.setattr(build_catalog, "RUNTIME_IDS", [])
    monkeypatch.setattr(
        build_catalog, "_parse_part_geometry",
        lambda path: ("Brick 1 x 1", (20, 28, 20), conservative),
    )

    build_catalog.main()

    regenerated = json.loads((tmp_path / "pieces_catalog.json").read_text())
    assert regenerated["parts"]["3005"]["bounds_ldu"] == pinned
    assert regenerated["colors"]["44"] == {"name": "Custom", "hex": "#123456"}
    assert regenerated["bounds_provenance"] == PINNED_BOUNDS_PROVENANCE
