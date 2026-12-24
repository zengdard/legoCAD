"""Benchmark de génération sur la suite de prompts versionnée.

Le mode ``legacy-heuristic`` rejouable fige l'ancien classificateur pour une
comparaison avant/après à compilateur identique. Le mode ``hybrid-offline``
utilise exactement les mêmes mesures dans ``summary``, sur la grille du modèle
compilé. ``strict_summary`` mesure la sortie finale ; ``natural_strict_summary``
mesure la grille source avant toute transformation miroir.

La « catégorie » compare la prédiction du classifieur à ``expected.category``,
pas une reconnaissance visuelle. Les features sémantiques et le jugement
humain ne sont pas mesurés.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from legocad import brickify, quality, text_to_voxel, voxel
from legocad.paths import DATA_DIR, LDRAW_DIR
from legocad.provenance import runtime_info, sha256_file
from legocad.security import write_json

_CATALOG_NAMES = ("pieces_catalog.json", "part_colors.json", "bricklink_colors.json")
# v1 : mesures initiales ; v2 : options dynamiques explicites, compteurs de
# source hors cap, pertes de reprise et distinction source_loss / strict.
BENCHMARK_SCHEMA_VERSION = 2


def _runtime_manifest() -> dict[str, Any]:
    info = runtime_info()
    # Pas de chemin absolu dans un manifeste public ; la disponibilité suffit à
    # signaler le mode de résolution. Les IDs du runtime sont dans le catalogue
    # embarqué, dont le hash est enregistré séparément.
    info["ldraw"] = {"available": (LDRAW_DIR / "parts").is_dir()}
    return info


def _catalog_sha256() -> dict[str, str]:
    return {
        f"data/{name}": sha256_file(DATA_DIR / name)
        for name in _CATALOG_NAMES
        if (DATA_DIR / name).is_file()
    }


def _compilation_options(
    preserve_colors: Any, preserve_symmetry_x: Any = False
) -> tuple[dict[str, Any], dict[str, str]]:
    """Options fixes et sources des valeurs calculées pour chaque prompt.

    Une valeur dynamique vaut ``null`` dans ``brickify_options`` ; son
    expression est dans ``option_sources``. Les types ne changent donc pas
    selon le mode et un consommateur ne confond pas une chaîne avec un booléen.
    """
    options = asdict(brickify.BrickifyOptions())
    sources: dict[str, str] = {}
    if isinstance(preserve_colors, (tuple, list)):
        options["preserve_colors"] = list(preserve_colors)
    else:
        options["preserve_colors"] = None
        sources["preserve_colors"] = str(preserve_colors)
    if isinstance(preserve_symmetry_x, bool):
        options["preserve_symmetry_x"] = preserve_symmetry_x
    else:
        options["preserve_symmetry_x"] = None
        sources["preserve_symmetry_x"] = str(preserve_symmetry_x)
    return options, sources


def _comparison_manifest() -> dict[str, str]:
    return {
        "scope": (
            "Comparaison de deux pipelines complets à compilateur et suite "
            "identiques ; ce n'est pas une ablation du routage ou des gabarits."
        ),
        "intentional_difference": (
            "legacy preserve_colors=() et preserve_symmetry_x=False ; hybride "
            "preserve_colors=brief.colors et preserve_symmetry_x=(brief.symmetry "
            "is True) pour chaque prompt. Les autres options BrickifyOptions "
            "sont celles du manifeste ; le candidat retenu enregistre les siennes. "
            "Les réparations et finitions annulées sont exposées dans report_summary."
        ),
    }


def load_suite(path: str | Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    identifiers = [row["id"] for row in rows]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("identifiants de prompts dupliqués")
    return rows


def legacy_category(prompt: str) -> str:
    """Reproduction volontaire de l'ancien classificateur pour la baseline."""
    value = prompt.lower()
    table = [
        (("vaisseau", "spaceship", "classic space", "navette"), "spaceship"),
        (("fus", "rocket"), "rocket"),
        (("canard", "duck", "oiseau"), "duck"),
        (("voiture", "car", "camion", "truck", "bus"), "car"),
        (("arbre", "sapin", "tree", "forêt", "foret"), "tree"),
        (("maison", "house", "chalet", "cabane", "château", "chateau"), "house"),
    ]
    for words, category in table:
        if any(word in value for word in words):
            return category
    return "house"


def symmetry_mismatch(grid: Any) -> float:
    """Métrique historique : géométrie seule, seuil de compliance de 0,05."""
    if not grid.cells:
        return 1.0
    xs = [x for x, _, _ in grid.cells]
    low, high = min(xs), max(xs)
    original = set(grid.cells)
    mirrored = {(low + high - x, y, z) for x, y, z in original}
    return len(original ^ mirrored) / max(1, len(original | mirrored))


def _measure_row(
    row: dict[str, Any],
    *,
    predicted_category: str,
    category_ok: bool,
    grid: Any = None,
    model: Any = None,
    report: dict[str, Any] | None = None,
    source_voxels: int | None = None,
) -> dict[str, Any]:
    """Mesures communes aux deux modes, y compris pour un échec sans modèle.

    Les couleurs, dimensions et la symétrie sont mesurées sur le modèle compilé.
    Une contrainte absente est vacuement satisfaite, comme dans la baseline.
    Une contrainte présente n'est jamais déclarée satisfaite sans artefact à
    mesurer. Les moyennes incluent les échecs comme zéro pièce, tandis que les
    résumés ``supported`` permettent de lire les modèles effectivement produits.
    """
    expected = row["expect"]
    available = grid is not None and model is not None and report is not None
    source_voxel_count = (
        source_voxels
        if source_voxels is not None
        else grid.count() if grid is not None else 0
    )
    retry_dropped_voxels = 0
    retained_source_voxels = None
    coverage_vs_source = None
    source_loss = False
    if grid is not None and model is not None and report is not None:
        # Même mètre pour les deux modes : la grille du modèle compilé, pas la
        # grille brute avant clean_colors, tile_cap et réparations.
        measured_grid = voxel.from_model(model)
        colors = Counter(measured_grid.cells.values())
        pieces = report.get("pieces", 0)
        size = measured_grid.size()
        mismatch = symmetry_mismatch(measured_grid)
        valid = quality.validity(
            model,
            report,
            collisions=report.get("collisions", 0),
            max_components=report.get("max_components", 1),
        )["valid"]
        variety = quality.variety(model, report)
        flags = [flag["code"] for flag in quality.design_flags(model, report)]
        voxels = measured_grid.count()
        coverage = report.get("coverage")
        stability = report.get("min_stability")
        retry_dropped_voxels = int(report.get("retry_dropped_voxels", 0) or 0)
        retained_source_voxels = report.get("retained_source_voxels")
        coverage_vs_source = report.get("coverage_vs_source")
        source_loss = bool(report.get("source_loss", False))
    else:
        colors = Counter()
        pieces = 0
        size = (0, 0, 0)
        mismatch = 1.0
        valid = False
        variety = {"types": 0, "dominant_share": 0.0, "entropy": 0.0}
        flags = []
        voxels = 0
        coverage = None
        stability = None

    def constraint(name: str, ok: bool) -> bool:
        return expected.get(name) is None or (available and ok)

    checks = {
        "category": available and category_ok,
        "colors": all(colors.get(code, 0) > 0 for code in expected.get("colors", []))
        if available else not expected.get("colors"),
        "max_width": constraint("max_width", size[0] <= expected.get("max_width", 0)),
        "max_height": constraint("max_height", size[1] <= expected.get("max_height", 0)),
        "max_depth": constraint("max_depth", size[2] <= expected.get("max_depth", 0)),
        "max_pieces": constraint("max_pieces", pieces <= expected.get("max_pieces", 0)),
        "min_pieces": constraint("min_pieces", pieces >= expected.get("min_pieces", 0)),
    }
    if expected.get("symmetry") is not None:
        expected_symmetric = expected["symmetry"] is True
        checks["symmetry"] = available and (
            mismatch <= 0.05 if expected_symmetric else mismatch > 0.05
        )
    return {
        "id": row["id"],
        "prompt": row["prompt"],
        "expected": expected,
        "predicted_category": predicted_category,
        "valid": valid,
        "checks": checks,
        "pieces": pieces,
        "voxels": voxels,
        "source_voxels": source_voxel_count,
        "measurement_grid": "compiled_model" if available else None,
        "size": size,
        "coverage": coverage,
        "coverage_vs_source": coverage_vs_source,
        "retry_dropped_voxels": retry_dropped_voxels,
        "retained_source_voxels": retained_source_voxels,
        "source_loss": source_loss,
        "stability": stability,
        "types": variety["types"],
        "dominant_share": variety["dominant_share"],
        "entropy": variety["entropy"],
        "symmetry_mismatch": round(mismatch, 4),
        "flags": flags,
    }


def evaluate_legacy(row: dict[str, Any]) -> dict[str, Any]:
    prompt = row["prompt"]
    grid = text_to_voxel.heuristic(prompt).normalize()
    model, report = brickify.brickify(grid, row["id"])
    predicted = legacy_category(prompt)
    return _measure_row(
        row,
        predicted_category=predicted,
        category_ok=predicted == row["expect"]["category"],
        grid=grid,
        model=model,
        report=report,
    )


def summarize(
    results: Iterable[dict[str, Any]], checks_key: str = "checks"
) -> dict[str, Any]:
    rows = list(results)
    total = len(rows)
    if not total:
        return {"total": 0}

    def mean(key: str) -> float:
        return round(sum(float(row.get(key, 0) or 0) for row in rows) / total, 4)

    return {
        "total": total,
        "valid": sum(bool(row["valid"]) for row in rows),
        "category_accuracy": round(
            sum(bool(row[checks_key].get("category")) for row in rows) / total, 4
        ),
        "color_compliance": round(
            sum(bool(row[checks_key].get("colors")) for row in rows) / total, 4
        ),
        "budget_compliance": round(
            sum(bool(row[checks_key].get("max_pieces")) for row in rows) / total, 4
        ),
        "all_objective_checks": sum(all(row[checks_key].values()) for row in rows),
        "mean_pieces": mean("pieces"),
        "mean_types": mean("types"),
        "mean_dominant_share": mean("dominant_share"),
    }


def run_legacy_suite(suite: str | Path, limit: int | None = None) -> dict[str, Any]:
    suite = Path(suite)
    rows = load_suite(suite)
    if limit is not None:
        rows = rows[:limit]
    results = [evaluate_legacy(row) for row in rows]
    compilation_options, option_sources = _compilation_options(())
    return {
        "mode": "legacy-heuristic",
        "manifest": {
            "schema_version": BENCHMARK_SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "prompt_suite": str(suite),
            "prompt_suite_sha256": hashlib.sha256(suite.read_bytes()).hexdigest(),
            "runtime": _runtime_manifest(),
            "catalog_sha256": _catalog_sha256(),
            "configuration": {
                "classifier": "legacy-keyword-v1",
                "brickify_options": compilation_options,
                "option_sources": option_sources,
            },
            "comparison": _comparison_manifest(),
            "metric_schema": {
                "summary": "compiled-model-v2: grille du modèle, symétrie géométrie <= 0.05",
                "category": "prédiction du classifieur comparée à expected.category",
            },
            "note": (
                "Ancien classificateur par mots-clés + compilateur actuel. "
                "Référence avant hybridation, pas une évaluation esthétique humaine."
            ),
        },
        "summary": summarize(results),
        "results": results,
    }


def _objective_check(evaluation: dict[str, Any], code: str, default: bool = True) -> bool:
    for check in evaluation.get("objective_checks", []):
        if check.get("code") == code:
            return check.get("ok") is True
    return default


def evaluate_hybrid_offline(row: dict[str, Any], candidates: int = 3) -> dict[str, Any]:
    """Évalue le nouveau mode hors ligne avec les métriques de la baseline."""
    from legocad.generation import GenerationConfig, generate_set

    result = generate_set(
        row["prompt"],
        GenerationConfig(
            candidates=candidates,
            use_llm=False,
            include_templates=True,
            seed=0,
            name="hybrid-offline",
        ),
    )
    best = result.best
    evaluation = best.evaluation if best is not None else None
    # Même métrique que la baseline : comparer la catégorie prédite par le
    # classifieur à la catégorie attendue. Le gabarit choisi ne doit pas servir
    # à se donner lui-même un faux score de reconnaissance.
    predicted = result.brief.category
    category_ok = predicted == row["expect"]["category"]
    design_category = (
        best.metadata.get("design_category") if best is not None else None
    )
    measured = _measure_row(
        row,
        predicted_category=predicted,
        category_ok=category_ok,
        grid=best.grid if best is not None else None,
        model=best.model if best is not None else None,
        report=best.report if best is not None else None,
        source_voxels=(
            best.metadata.get("compile_source_voxels") if best is not None else None
        ),
    )
    strict_checks = dict(measured["checks"])
    strict_symmetry = (
        evaluation.get("design", {}).get("symmetry_mismatch")
        if evaluation is not None
        else None
    )
    source_symmetry = (
        best.metadata.get("source_symmetry_mismatch") if best is not None else None
    )
    transform = (
        best.metadata.get("symmetry_transform", {}) if best is not None else {}
    )
    expected_symmetry = row["expect"].get("symmetry")
    if expected_symmetry is not None:
        # Le brief peut demander une reprise de symétrie alors que la suite attend
        # précisément le résultat inverse : mesurer la sortie, pas le souhait du prompt.
        if best is not None and strict_symmetry is not None:
            strict_checks["symmetry"] = (
                strict_symmetry == 0.0
                if expected_symmetry is True
                else strict_symmetry != 0.0
            )
        else:
            strict_checks["symmetry"] = False
    natural_checks = dict(strict_checks)
    transformed = transform.get("applied") is True
    # Le champ naturel décrit la source avant mirror lorsqu'une transformation
    # a été appliquée, même si la suite ne fixe aucun check de symétrie.
    natural_symmetry = source_symmetry if transformed else strict_symmetry
    if transformed and expected_symmetry is not None:
        # Mesure séparée avant mirror-union : ne présente jamais une transformation
        # comme une symétrie naturelle du gabarit ou du candidat LLM.
        if source_symmetry is None:
            natural_checks["symmetry"] = False
        elif expected_symmetry is True:
            natural_checks["symmetry"] = source_symmetry == 0.0
        else:
            natural_checks["symmetry"] = source_symmetry != 0.0
    measured.update({
        "design_category": design_category,
        "supported": any(
            candidate.kind == "template" and candidate.metadata.get("design_category")
            for candidate in result.candidates
        ),
        "status": result.status,
        "strict_checks": strict_checks,
        "strict_symmetry_mismatch": strict_symmetry,
        "natural_strict_checks": natural_checks,
        "source_symmetry_mismatch": source_symmetry,
        "natural_symmetry_mismatch": natural_symmetry,
        "symmetry_transform": transform or None,
        "objective_score": evaluation.get("objective_score") if evaluation else None,
        "design_score": evaluation.get("design_score") if evaluation else None,
        "selection_score": evaluation.get("selection_score") if evaluation else None,
        "selection_reason": result.selection_reason,
        "warnings": result.warnings,
        "error": result.selection_reason if best is None else None,
        "candidates": [candidate.to_dict() for candidate in result.candidates],
    })
    return measured


def run_hybrid_offline_suite(
    suite: str | Path,
    limit: int | None = None,
    candidates: int = 3,
) -> dict[str, Any]:
    suite = Path(suite)
    rows = load_suite(suite)
    if limit is not None:
        rows = rows[:limit]
    results = [evaluate_hybrid_offline(row, candidates) for row in rows]
    supported = [row for row in results if row["supported"]]
    compilation_options, option_sources = _compilation_options(
        "brief.colors (par prompt)", "brief.symmetry is True"
    )
    return {
        "mode": "hybrid-offline",
        "manifest": {
            "schema_version": BENCHMARK_SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "prompt_suite": str(suite),
            "prompt_suite_sha256": hashlib.sha256(suite.read_bytes()).hexdigest(),
            "runtime": _runtime_manifest(),
            "catalog_sha256": _catalog_sha256(),
            "configuration": {
                "candidates": candidates,
                "use_llm": False,
                "include_templates": True,
                "seed": 0,
                "brickify_options": compilation_options,
                "option_sources": option_sources,
            },
            "comparison": _comparison_manifest(),
            "metric_schema": {
                "summary": "compiled-model-v2: grille du modèle, symétrie géométrie <= 0.05",
                "strict_summary": "sortie finale compilée: symétrie X exacte, couleurs comprises",
                "natural_strict_summary": "grille source avant mirror-union: symétrie X exacte",
                "category": "prédiction de Brief comparée à expected.category, comme la baseline",
            },
            "note": (
                "Gabarits sémantiques hors ligne + critique déterministe. "
                "Les features sémantiques et l'esthétique humaine restent non mesurées. "
                "Les résumés supported excluent les catégories sans gabarit ; ils ne "
                "remplacent pas le résumé brut comparable à la baseline."
            ),
        },
        "summary": summarize(results),
        "supported_summary": summarize(supported),
        "strict_summary": summarize(results, "strict_checks"),
        "strict_supported_summary": summarize(supported, "strict_checks"),
        "natural_strict_summary": summarize(results, "natural_strict_checks"),
        "natural_strict_supported_summary": summarize(supported, "natural_strict_checks"),
        "symmetry_transformed_ids": [
            row["id"] for row in results
            if (row.get("symmetry_transform") or {}).get("applied") is True
        ],
        "unsupported_ids": [row["id"] for row in results if not row["supported"]],
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="benchmark de génération legoCAD")
    parser.add_argument("--suite", default="tests/prompts.jsonl")
    parser.add_argument(
        "--mode",
        choices=["legacy-heuristic", "hybrid-offline"],
        default="legacy-heuristic",
    )
    parser.add_argument("--limit", type=int)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--json", help="écrit le manifeste et tous les résultats")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit doit être >= 1")
    if not 1 <= args.candidates <= 4:
        parser.error("--candidates doit être entre 1 et 4")
    result = (run_legacy_suite(args.suite, args.limit)
              if args.mode == "legacy-heuristic" else
              run_hybrid_offline_suite(args.suite, args.limit, args.candidates))
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    if args.json:
        write_json(Path(args.json), result)
        print(f"JSON : {args.json}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
