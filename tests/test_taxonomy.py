from __future__ import annotations

import hashlib

from legocad.brief import Brief
from legocad.generation import Candidate, GenerationResult
from legocad.taxonomy import (
    TAXONOMY_SCHEMA,
    build_generation_taxonomy,
    taxonomy_row,
    taxonomy_summary,
)


def _usage() -> dict:
    return {
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "llm_calls": 0, "models": [],
    }


def _result(
    brief: Brief,
    candidates: list[Candidate],
    *,
    best: Candidate | None,
    status: str,
    reason: str,
) -> GenerationResult:
    return GenerationResult(
        brief=brief,
        candidates=candidates,
        best=best,
        status=status,
        warnings=[],
        selection_reason=reason,
        usage=_usage(),
    )


def test_no_template_taxonomy_has_category_cause_and_prompt_hash():
    brief = Brief(prompt="un robot", category="robot", max_pieces=400)
    candidate = Candidate(
        id="template-0",
        kind="template",
        error="pas de gabarit template : catégorie robot",
    )
    generation = _result(
        brief, [candidate], best=None, status="failed", reason="aucun gabarit",
    )

    taxonomy = build_generation_taxonomy(generation, "un robot")

    assert taxonomy["taxonomy_schema"] == TAXONOMY_SCHEMA
    assert taxonomy["prompt_sha256"] == hashlib.sha256(b"un robot").hexdigest()
    assert taxonomy["brief_category"] == "robot"
    assert taxonomy["failure_category"] == "no_template"
    assert taxonomy["budget_status"] == "not_measured"
    assert taxonomy["candidates"][0]["error_category"] == "no_template"


def test_hard_budget_taxonomy_preserves_candidate_measurements():
    brief = Brief(prompt="une maison", category="house", max_pieces=400)
    over = Candidate(
        id="template-1",
        kind="template",
        metadata={"design_category": "house", "scale": 0.8, "seed": 1},
        report={
            "pieces": 480, "pieces_total": 491, "coverage": 1.0,
            "gap_count": 0, "islands": 1, "removed_cells": 0,
        },
        evaluation={
            "valid": True,
            "eligible": False,
            "objective_checks": [{"code": "max_pieces", "ok": False}],
        },
    )
    rejected = Candidate(
        id="template-2",
        kind="template",
        metadata={"design_category": "house"},
        error="gabarit 'house' refusé : hauteur trop petite",
    )
    generation = _result(
        brief,
        [over, rejected],
        best=None,
        status="failed",
        reason="aucun candidat valide ne respecte le gate dur max_pieces=400",
    )

    taxonomy = build_generation_taxonomy(generation, "une maison")

    assert taxonomy["failure_category"] == "hard_budget"
    assert taxonomy["design_category"] == "house"
    assert taxonomy["design_categories"] == ["house"]
    assert taxonomy["budget_status"] == "over"
    first = taxonomy["candidates"][0]
    assert first["pieces_total"] == 491
    assert first["budget_status"] == "over"
    assert first["failed_checks"] == ["max_pieces"]
    assert first["coverage"] == 1.0 and first["removed_cells"] == 0
    assert taxonomy["candidates"][1]["error_category"] == "template_rejected"


def test_success_taxonomy_and_row_expose_best_design_and_budget():
    brief = Brief(prompt="une maison", category="house", max_pieces=400)
    best = Candidate(
        id="budget-scale-0.75-house-no_tile_cap",
        kind="template",
        metadata={
            "design_category": "house",
            "budget_tier": 0,
            "budget": {"method": "template_scale", "scale": 0.75},
        },
        report={"pieces_total": 399, "coverage": 1.0, "gap_count": 0},
        evaluation={"valid": True, "eligible": True, "objective_checks": []},
    )
    generation = _result(brief, [best], best=best, status="ok", reason="retenu")

    taxonomy = build_generation_taxonomy(generation, "une maison")
    row = taxonomy_row(taxonomy)

    assert taxonomy["failure_category"] is None
    assert taxonomy["design_category"] == "house"
    assert taxonomy["pieces_total"] == 399
    assert taxonomy["budget_status"] == "within"
    assert row["taxonomy_schema"] == TAXONOMY_SCHEMA
    assert row["candidate_diagnostics"][0]["budget"] == {
        "method": "template_scale", "scale": 0.75,
    }


def test_taxonomy_summary_aggregates_failures_and_valid_by_category():
    rows = [
        {
            "brief_category": "house", "generated": False,
            "failure_category": "hard_budget", "verification_status": "not_run",
        },
        {
            "brief_category": "house", "generated": True,
            "verification_status": "valid",
        },
        {
            "brief_category": "robot", "generated": False,
            "failure_category": "no_template", "verification_status": "not_run",
        },
    ]

    summary = taxonomy_summary(rows)

    assert summary["failure_categories"] == {"hard_budget": 1, "no_template": 1}
    assert summary["categories"]["house"] == {
        "total": 2, "generated": 1, "valid": 1,
        "failures": {"hard_budget": 1},
    }
    assert summary["categories"]["robot"] == {
        "total": 1, "generated": 0, "valid": 0,
        "failures": {"no_template": 1},
    }


def test_taxonomy_bounds_error_text_and_candidate_count():
    brief = Brief(prompt="test", category="house")
    candidates = [
        Candidate(id=f"template-{index}", kind="template", error="x" * 1_000)
        for index in range(40)
    ]
    generation = _result(
        brief, candidates, best=None, status="failed", reason="x" * 3_000,
    )

    taxonomy = build_generation_taxonomy(generation, "test")

    assert len(taxonomy["candidates"]) == 32
    assert taxonomy["candidates_truncated"] == 8
    assert len(taxonomy["candidates"][0]["error"]) == 600
    assert len(taxonomy["failure_detail"]) == 2_000
