"""Taxonomie JSON bornée des échecs de génération et de livraison.

Ce module ne déduit aucune catégorie depuis la géométrie : il lit le brief et
les métadonnées des gabarits. Les diagnostics sont ajoutés aux artefacts sans
modifier les Scores ni les verdicts physiques.
"""
from __future__ import annotations

from collections import Counter
import hashlib
from typing import Any

TAXONOMY_SCHEMA = 1
MAX_CANDIDATE_DIAGNOSTICS = 32
MAX_ERROR_CHARS = 600
MAX_DETAIL_CHARS = 2_000


def _text(value: Any, maximum: int = MAX_ERROR_CHARS) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value[:maximum]


def _integer(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _error_category(error: str | None) -> str | None:
    if error is None:
        return None
    folded = error.lower()
    if "pas de gabarit template" in folded:
        return "no_template"
    if "compilation brickify" in folded:
        return "compilation_error"
    if "évaluation critic" in folded:
        return "evaluation_error"
    if "génération llm" in folded:
        return "llm_error"
    if "gabarit" in folded and "refusé" in folded:
        return "template_rejected"
    return "candidate_error"


def _candidate_taxonomy(candidate: Any, max_pieces: int | None) -> dict[str, Any]:
    metadata = candidate.metadata or {}
    report = candidate.report or {}
    evaluation = candidate.evaluation or {}
    error = _text(candidate.error)
    pieces = _integer(report.get("pieces_total", report.get("pieces")))
    if max_pieces is None:
        budget_status = "not_requested"
    elif pieces is None:
        budget_status = "not_measured"
    else:
        budget_status = "within" if pieces <= max_pieces else "over"
    if error is not None:
        status = "error"
    elif not evaluation:
        status = "not_evaluated"
    else:
        status = "valid" if evaluation.get("valid") is True else "invalid"
    checks = evaluation.get("objective_checks", [])
    if not isinstance(checks, list):
        checks = []
    failed_checks = [
        str(check.get("code")) for check in checks
        if isinstance(check, dict) and check.get("ok") is False
    ][:32]
    unmeasured_checks = [
        str(check.get("code")) for check in checks
        if isinstance(check, dict) and check.get("ok") is None
    ][:32]
    design_category = metadata.get("design_category", metadata.get("category"))
    budget = metadata.get("budget")
    return {
        "id": str(candidate.id),
        "kind": str(candidate.kind),
        "design_category": _text(design_category, 100),
        "scale": metadata.get("scale"),
        "seed": _integer(metadata.get("seed")),
        "status": status,
        "error_category": _error_category(error),
        "error": error,
        "pieces_total": pieces,
        "budget_status": budget_status,
        "failed_checks": failed_checks,
        "unmeasured_checks": unmeasured_checks,
        "coverage": report.get("coverage"),
        "gap_count": _integer(report.get("gap_count")),
        "islands": _integer(report.get("islands")),
        "removed_cells": _integer(report.get("removed_cells")),
        "source_loss": bool(metadata.get("source_loss", report.get("source_loss", False))),
        "budget_tier": _integer(metadata.get("budget_tier")) or 0,
        "budget": budget if isinstance(budget, dict) else None,
    }


def _failure_category(status: str, selection_reason: str, candidates: list[dict[str, Any]]) -> str | None:
    if status != "failed":
        return None
    folded = selection_reason.lower()
    if "gate dur max_pieces" in folded:
        return "hard_budget"
    if candidates and all(c["error_category"] == "no_template" for c in candidates):
        return "no_template"
    if candidates and all(c["status"] == "error" for c in candidates):
        categories = {c["error_category"] for c in candidates}
        if categories == {"compilation_error"}:
            return "compilation_error"
        if categories == {"llm_error"}:
            return "llm_error"
        if categories == {"template_rejected"}:
            return "template_rejected"
    if any(c["status"] == "valid" for c in candidates):
        return "constraints_not_satisfied"
    if candidates:
        return "no_valid_candidate"
    return "no_candidate"


def build_generation_taxonomy(generation: Any, prompt: str) -> dict[str, Any]:
    """Construit les diagnostics depuis un ``GenerationResult`` réel."""
    brief = generation.brief
    max_pieces = _integer(getattr(brief, "max_pieces", None))
    raw_candidates = list(generation.candidates)
    candidates = [
        _candidate_taxonomy(candidate, max_pieces)
        for candidate in raw_candidates[:MAX_CANDIDATE_DIAGNOSTICS]
    ]
    best_id = getattr(getattr(generation, "best", None), "id", None)
    best = next((c for c in candidates if c["id"] == best_id), None)
    design_categories = sorted({
        c["design_category"] for c in candidates if c["design_category"] is not None
    })
    design_category = (
        best.get("design_category") if best is not None
        else design_categories[0] if len(design_categories) == 1
        else None
    )
    status = str(generation.status)
    selection_reason = _text(generation.selection_reason, MAX_DETAIL_CHARS) or ""
    failure_category = _failure_category(status, selection_reason, candidates)
    if best is not None:
        budget_status = best["budget_status"]
        pieces_total = best["pieces_total"]
    elif failure_category == "hard_budget":
        budget_status = "over"
        pieces_total = None
    else:
        budget_status = "not_measured" if max_pieces is not None else "not_requested"
        pieces_total = None
    return {
        "taxonomy_schema": TAXONOMY_SCHEMA,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "brief_category": _text(getattr(brief, "category", None), 100),
        "design_category": _text(design_category, 100),
        "design_categories": design_categories,
        "status": status,
        "best_id": _text(best_id, 100),
        "failure_category": failure_category,
        "failure_detail": selection_reason or None,
        "max_pieces": max_pieces,
        "budget_status": budget_status,
        "pieces_total": pieces_total,
        "candidates": candidates,
        "candidates_truncated": max(0, len(raw_candidates) - len(candidates)),
    }


def taxonomy_row(taxonomy: dict[str, Any]) -> dict[str, Any]:
    """Sous-ensemble stable à copier dans une ligne BrickBench."""
    keys = (
        "taxonomy_schema", "prompt_sha256", "brief_category", "design_category", "design_categories",
        "best_id", "failure_category", "failure_detail", "budget_status",
        "pieces_total", "candidates_truncated",
    )
    row = {key: taxonomy.get(key) for key in keys if key in taxonomy}
    candidates = taxonomy.get("candidates")
    if isinstance(candidates, list):
        row["candidate_diagnostics"] = candidates[:MAX_CANDIDATE_DIAGNOSTICS]
    return row


def taxonomy_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Agrège les échecs et les verdicts par catégorie de brief."""
    failure_categories = Counter(
        row["failure_category"] for row in rows
        if row.get("generated") is not True and isinstance(row.get("failure_category"), str)
    )
    categories: dict[str, dict[str, Any]] = {}
    for row in rows:
        category = row.get("brief_category")
        if not isinstance(category, str) or not category:
            continue
        aggregate = categories.setdefault(category, {
            "total": 0, "generated": 0, "valid": 0, "failures": Counter(),
        })
        aggregate["total"] += 1
        aggregate["generated"] += int(row.get("generated") is True)
        aggregate["valid"] += int(row.get("verification_status") == "valid")
        failure = row.get("failure_category")
        if row.get("generated") is not True and isinstance(failure, str):
            aggregate["failures"][failure] += 1
    result: dict[str, Any] = {}
    if failure_categories:
        result["failure_categories"] = dict(sorted(failure_categories.items()))
    if categories:
        result["categories"] = {
            category: {
                "total": values["total"],
                "generated": values["generated"],
                "valid": values["valid"],
                "failures": dict(sorted(values["failures"].items())),
            }
            for category, values in sorted(categories.items())
        }
    return result


__all__ = [
    "TAXONOMY_SCHEMA", "build_generation_taxonomy", "taxonomy_row", "taxonomy_summary",
]
