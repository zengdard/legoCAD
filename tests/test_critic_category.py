from legocad import brickify
from legocad.brief import Brief
from legocad.critic import evaluate_candidate
from legocad.voxel import VoxelGrid


def test_candidate_category_is_an_explicit_objective_check():
    grid = VoxelGrid()
    grid.box(0, 0, 0, 2, 3, 2, "4")
    model, report = brickify.brickify(grid, "category")
    brief = Brief(prompt="un château rouge", category="castle", colors=("4",))

    wrong = evaluate_candidate(brief, grid, model, report, candidate_category="house")
    right = evaluate_candidate(brief, grid, model, report, candidate_category="castle")

    assert wrong["objective_checks"][0]["code"] == "category"
    assert wrong["objective_checks"][0]["ok"] is False
    assert wrong["eligible"] is False
    assert wrong["objective_score"] == 0.5
    assert right["objective_checks"][0]["ok"] is True
    assert right["eligible"] is True
    assert right["objective_score"] == 1.0
