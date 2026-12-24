"""Tests du critique déterministe, sans LLM ni appel réseau."""
import json
import math

import pytest

from legocad.brief import Brief
from legocad.critic import SELECTION_SCORE_VERSION, evaluate_candidate
from legocad.voxel import VoxelGrid


PARTS = {
    "3004": {"kind": "brick", "desc": "Brick 1 x 2", "studs_x": 2, "studs_z": 1},
    "3005": {"kind": "brick", "desc": "Brick 1 x 1", "studs_x": 1, "studs_z": 1},
    "3003": {"kind": "brick", "desc": "Brick 2 x 2", "studs_x": 2, "studs_z": 2},
    "3622": {"kind": "brick", "desc": "Brick 1 x 3", "studs_x": 3, "studs_z": 1},
    "3010": {"kind": "brick", "desc": "Brick 1 x 4", "studs_x": 4, "studs_z": 1},
    "3020": {"kind": "plate", "desc": "Plate 2 x 4", "studs_x": 4, "studs_z": 2},
    "3070b": {"kind": "tile", "desc": "Tile 1 x 1", "studs_x": 1, "studs_z": 1},
    "3040b": {"kind": "slope", "desc": "Slope Brick 45 2 x 1", "studs_x": 2, "studs_z": 1},
    "3062b": {"kind": "round", "desc": "Brick 1 x 1 Round", "studs_x": 1, "studs_z": 1},
}


class StubModel:
    """Modèle minimal avec la même interface que LDrawModel pour ces mesures."""

    def __init__(self, part_ids):
        self.bricks = [
            {"part_id": part_id, "x": index * 5, "y": 0, "z": 0,
             "rot": 0, "color": "4"}
            for index, part_id in enumerate(part_ids)
        ]
        self.steps = []

    def part(self, part_id):
        return PARTS[part_id]


def make_report(model, **overrides):
    pieces = len(model.bricks)
    report = {
        "pieces": pieces,
        "types": len({brick["part_id"] for brick in model.bricks}),
        "collisions": 0,
        "max_components": 1,
        "islands": 1 if pieces else 0,
        "min_stability": 1.0 if pieces else 0.0,
        "unsupported": [],
        "build_errors": [],
        "build_error_count": 0,
        "coverage": 1.0 if pieces else 0.0,
        "gap_count": 0,
        "build_steps": max(1, math.ceil(pieces / 4)) if pieces else 0,
    }
    report.update(overrides)
    return report


def by_code(result):
    return {check["code"]: check for check in result["objective_checks"]}


def test_contraintes_objectives_reussies_et_score_60_40():
    brief = Brief(
        prompt="test",
        colors=("4", "15"),
        max_width=2,
        max_height=1,
        max_depth=2,
        min_pieces=2,
        max_pieces=4,
        symmetry=True,
    )
    grid = VoxelGrid({
        (0, 0, 0): "4", (1, 0, 0): "4",
        (0, 0, 1): "15", (1, 0, 1): "15",
    })
    model = StubModel(["3004", "3003"])
    result = evaluate_candidate(brief, grid, model, make_report(model))

    assert result["valid"] is True
    assert result["eligible"] is True
    assert result["objective_score"] == 1.0
    assert all(check["ok"] is True for check in result["objective_checks"])
    assert set(by_code(result)) == {
        "max_width", "max_height", "max_depth",
        "color_present_4", "color_present_15",
        "min_pieces", "max_pieces", "symmetry_x", "compile_coverage",
    }
    assert by_code(result)["compile_coverage"]["weight"] == 0.0
    assert all(
        check["weight"] == 1.0
        for check in result["objective_checks"]
        if check["code"] != "compile_coverage"
    )
    assert result["selection_weights"] == {"objective": 0.6, "design": 0.4}
    assert result["score_basis"] == "objective+design"
    assert result["selection_score"] == pytest.approx(
        round(0.6 * result["objective_score"] + 0.4 * result["design_score"], 6)
    )
    assert result["selection_score_version"] == SELECTION_SCORE_VERSION
    assert result["semantic_score"] is None
    json.dumps(result, allow_nan=False)


def test_contraintes_echouees_rendent_ineligible_meme_si_valide():
    brief = Brief(
        prompt="test", colors=("4", "15"), max_width=2, max_height=1,
        max_depth=2, min_pieces=2, max_pieces=4, symmetry=True,
    )
    grid = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4", (2, 0, 1): "4"})
    model = StubModel(["3004"] * 5)
    result = evaluate_candidate(brief, grid, model, make_report(model))
    checks = by_code(result)

    assert result["valid"] is True
    assert result["eligible"] is False
    assert checks["max_width"]["ok"] is False
    assert checks["max_height"]["ok"] is True
    assert checks["max_depth"]["ok"] is True
    assert checks["color_present_4"]["ok"] is True
    assert checks["color_present_15"]["ok"] is False
    assert checks["min_pieces"]["ok"] is True
    assert checks["max_pieces"]["ok"] is False
    assert checks["symmetry_x"]["ok"] is False
    assert result["objective_score"] == 0.5


@pytest.mark.parametrize(
    "overrides",
    [{"coverage": 0.75, "gap_count": 2}, {"coverage": None}, {"gap_count": 1}],
)
def test_couverture_compilation_est_un_gate_sans_redefinir_valid(overrides):
    """L1 : un rapport partiel est inéligible, mais validity et score restent distincts."""
    model = StubModel(["3004", "3003"])
    brief = Brief(prompt="test", colors=("4",), max_pieces=4)
    grid = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})
    complete = evaluate_candidate(brief, grid, model, make_report(model))
    partial = evaluate_candidate(
        brief, grid, model, make_report(model, **overrides)
    )

    assert complete["valid"] is True and complete["eligible"] is True
    assert partial["valid"] == complete["valid"]
    assert partial["eligible"] is False
    assert partial["objective_score"] == complete["objective_score"]
    gate = by_code(partial)["compile_coverage"]
    assert gate["ok"] is False
    assert gate["weight"] == 0.0
    assert any("compile_coverage" in warning for warning in partial["warnings"])


def test_gate_refuse_les_pertes_de_source_meme_si_la_passe_finale_est_complete():
    model = StubModel(["3004"])
    brief = Brief(prompt="test", colors=("4",))
    grid = VoxelGrid({(0, 0, 0): "4"})
    result = evaluate_candidate(
        brief,
        grid,
        model,
        make_report(
            model,
            coverage=1.0,
            gap_count=0,
            retry_dropped_voxels=2,
            coverage_vs_source=0.5,
        ),
    )
    assert result["valid"] is True
    assert result["eligible"] is False
    assert by_code(result)["compile_coverage"]["ok"] is False
    assert result["objective_score"] == 1.0


def test_absence_de_contraintes_objective_score_none_et_design_only():
    brief = Brief(prompt="test", required_features=("deux_tours",))
    model = StubModel(["3004", "3003"])
    result = evaluate_candidate(
        brief, VoxelGrid({(0, 0, 0): "4"}), model, make_report(model)
    )

    assert result["objective_score"] is None
    assert [check["code"] for check in result["objective_checks"]] == [
        "compile_coverage"
    ]
    assert result["objective_checks"][0]["weight"] == 0.0
    assert result["score_basis"] == "design_only"
    assert result["selection_weights"] == {"design": 1.0}
    assert result["selection_score"] == result["design_score"]
    assert result["semantic_score"] is None
    assert not any("tours" in check["code"] for check in result["objective_checks"])
    assert any("design_only" in warning for warning in result["warnings"])
    assert any("semantic_score=null" in warning for warning in result["warnings"])
    assert any("pas une esthétique humaine" in warning for warning in result["warnings"])


def test_gate_validite_utilise_collisions_et_max_components_du_report():
    brief = Brief(prompt="test", colors=("4",))
    grid = VoxelGrid({(0, 0, 0): "4"})
    model = StubModel(["3004"])

    two_allowed = make_report(model, islands=2, max_components=2)
    assert evaluate_candidate(brief, grid, model, two_allowed)["valid"] is True

    two_refused = make_report(model, islands=2, max_components=1)
    result = evaluate_candidate(brief, grid, model, two_refused)
    assert result["valid"] is False
    assert result["eligible"] is False
    assert result["objective_score"] == 1.0  # la porte de validité est indépendante
    assert result["validity"]["components"] == 2

    collision = make_report(model, collisions=1)
    result = evaluate_candidate(brief, grid, model, collision)
    assert result["valid"] is False
    assert result["eligible"] is False
    assert result["validity"]["collisions"] == 1


def test_symmetry_false_demande_une_asymmetry_mesurable():
    model = StubModel(["3004"])
    brief = Brief(prompt="test", symmetry=False)
    symmetric = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})
    asymmetric = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "1"})

    refused = evaluate_candidate(brief, symmetric, model, make_report(model))
    accepted = evaluate_candidate(brief, asymmetric, model, make_report(model))
    assert by_code(refused)["symmetry_x"]["ok"] is False
    assert refused["eligible"] is False
    assert by_code(accepted)["symmetry_x"]["ok"] is True
    assert accepted["eligible"] is True


def test_metrics_de_design_exactes_et_bornees():
    model = StubModel(["3004", "3070b", "3040b", "3062b"])
    report = make_report(
        model, islands=2, max_components=2, min_stability=4.0,
        coverage=-2.0, build_steps=2,
    )
    grid = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "1"})
    result = evaluate_candidate(Brief(prompt="test"), grid, model, report)
    metrics = result["design"]

    assert metrics["pieces"] == 4
    assert metrics["types"] == 4
    assert metrics["dominant_share"] == 0.25
    assert metrics["tiny_share"] == 0.5
    assert metrics["tile_share"] == 0.25
    assert metrics["slope_share"] == 0.25
    assert metrics["detail_share"] == 0.75
    assert metrics["components"] == 2
    assert metrics["stability"] == 1.0
    assert metrics["coverage"] == 0.0
    assert metrics["build_steps"] == 2
    assert metrics["pieces_per_step"] == 2.0
    assert metrics["symmetry_mismatch"] == 1.0
    for name in (
        "dominant_share", "tiny_share", "tile_share", "slope_share",
        "detail_share", "stability", "coverage", "symmetry_mismatch",
    ):
        assert 0.0 <= metrics[name] <= 1.0
    assert 0.0 <= result["design_score"] <= 1.0
    assert 0.0 <= result["selection_score"] <= 1.0
    assert set(result["design_weights"]) == set(result["design_subscores"])
    assert sum(result["design_weights"].values()) == pytest.approx(1.0)
    json.dumps(result, allow_nan=False)


def test_grille_vide_ne_invente_ni_symmetry_ni_score_objectif():
    model = StubModel([])
    result = evaluate_candidate(
        Brief(prompt="test", symmetry=True, colors=("4",)),
        VoxelGrid(), model, make_report(model),
    )
    checks = by_code(result)
    assert checks["symmetry_x"]["ok"] is None
    assert checks["color_present_4"]["ok"] is False
    assert result["objective_score"] == 0.0  # des contraintes existent
    assert result["design"]["symmetry_mismatch"] is None
    assert result["design_score"] == 0.0
    assert result["valid"] is False
    assert result["eligible"] is False
    assert any("non mesurable" in warning for warning in result["warnings"])
    json.dumps(result, allow_nan=False)


def test_selection_de_deux_candidats_prefere_le_candidat_eligible_et_varié():
    brief = Brief(prompt="test", colors=("4",), max_pieces=12)
    good_model = StubModel(["3004", "3003", "3622", "3010", "3020", "3040b", "3070b"])
    bad_model = StubModel(["3004"] * 7)

    good = evaluate_candidate(
        brief, VoxelGrid({(0, 0, 0): "4"}), good_model,
        make_report(good_model, build_steps=2),
    )
    bad = evaluate_candidate(
        brief, VoxelGrid({(0, 0, 0): "1"}), bad_model,
        make_report(bad_model, build_steps=1),
    )

    assert good["valid"] and good["eligible"]
    assert bad["valid"] and not bad["eligible"]
    assert good["objective_score"] == 1.0
    assert bad["objective_score"] == 0.5
    assert good["design"]["types"] > bad["design"]["types"]
    assert good["design"]["dominant_share"] < bad["design"]["dominant_share"]
    assert good["design_score"] > bad["design_score"]
    assert good["selection_score"] > bad["selection_score"]
    assert max((good, bad), key=lambda row: row["selection_score"]) is good


def test_une_feature_semantique_ne_devient_jamais_un_check():
    brief = Brief(
        prompt="test",
        required_features=("deux_tours", "esthétique"),
        forbidden_features=("douve",),
    )
    model = StubModel(["3004"])
    result = evaluate_candidate(
        brief, VoxelGrid({(0, 0, 0): "4"}), model, make_report(model)
    )
    assert result["semantic_score"] is None
    assert [check["code"] for check in result["objective_checks"]] == [
        "compile_coverage"
    ]
    assert result["objective_checks"][0]["weight"] == 0.0
    assert result["objective_score"] is None
    assert result["score_basis"] == "design_only"
