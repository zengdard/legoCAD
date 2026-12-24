"""Évaluation JSON-friendly et déterministe de candidats LEGO, sans LLM.

Trois notions restent séparées :

* ``valid`` est la porte de constructibilité calculée par
  :func:`legocad.quality.validity` ;
* ``objective_score`` ne contient que des mesures sur la grille ou le rapport ;
* ``design_score`` est une heuristique explicite de variété, détails et
  lisibilité, **pas une mesure de beauté ou d'esthétique humaine**.

Les ``required_features`` et ``forbidden_features`` du brief ne sont jamais
interprétées comme des preuves géométriques : ``semantic_score`` vaut toujours
``None`` dans cette version.
"""
from __future__ import annotations

from collections import Counter
import math
from typing import Any, Mapping

from legocad import quality
from legocad.brief import Brief

SELECTION_SCORE_VERSION = "1.0"
OBJECTIVE_SELECTION_WEIGHT = 0.60
DESIGN_SELECTION_WEIGHT = 0.40

# Somme = 1.0.  Ces poids décrivent une heuristique de sélection interne ;
# ils ne prétendent pas modéliser un jugement esthétique humain.
DESIGN_WEIGHTS: dict[str, float] = {
    "variety": 0.30,
    "details": 0.20,
    "stability": 0.20,
    "coverage": 0.15,
    "readability": 0.15,
}

_OBJECTIVE_CHECK_WEIGHT = 1.0
_TINY_PART_IDS = frozenset({"3024", "3070b", "6141", "98138", "4073", "54200"})
_TILE_PART_IDS = frozenset(
    {"3068b", "3069b", "3070b", "2431", "63864", "6636", "26603", "87079"}
)
_SLOPE_PART_IDS = frozenset(
    {"3040b", "3043", "3039", "3298", "3299", "3037", "4286", "4871"}
)


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _report_dict(report: Any) -> dict[str, Any]:
    if report is None:
        return {}
    if isinstance(report, Mapping):
        return dict(report)
    try:
        return dict(vars(report))
    except TypeError as exc:
        raise TypeError("report doit être un mapping ou un objet avec attributs") from exc


def _integer(value: Any, default: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} doit être un entier")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} doit être un entier") from exc


def _unit(value: Any) -> float:
    """Convertit en float fini et borne dans [0, 1]."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return min(1.0, max(0.0, number))


def _rounded(value: float) -> float:
    # Évite notamment -0.0 et les NaN dans une sortie JSON stricte.
    result = round(_unit(value), 6)
    return 0.0 if result == 0 else result


def _grid_cells(grid: Any) -> dict[tuple[int, int, int], str]:
    raw = _value(grid, "cells", {})
    if not isinstance(raw, Mapping):
        raise ValueError("grid.cells doit être un mapping (x, y, z) -> couleur")
    cells: dict[tuple[int, int, int], str] = {}
    for coordinate, color in raw.items():
        try:
            if len(coordinate) != 3:
                raise ValueError
            x, y, z = coordinate
            if any(isinstance(axis, bool) or not isinstance(axis, int) for axis in (x, y, z)):
                raise ValueError
            cells[(x, y, z)] = str(color)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"coordonnée de grille invalide : {coordinate!r}") from exc
    return cells


def _grid_size(grid: Any, cells: dict[tuple[int, int, int], str]) -> tuple[int, int, int] | None:
    size = _value(grid, "size")
    try:
        if callable(size):
            size = size()
        if size is not None:
            if len(size) != 3:
                return None
            return tuple(int(axis) for axis in size)  # type: ignore[return-value]
        if not cells:
            return (0, 0, 0)
        return tuple(
            max(coordinate[index] for coordinate in cells)
            - min(coordinate[index] for coordinate in cells)
            + 1
            for index in range(3)
        )  # type: ignore[return-value]
    except (TypeError, ValueError, OverflowError):
        return None


def _symmetry_mismatch(cells: dict[tuple[int, int, int], str]) -> float | None:
    """Part de l'union grille/miroir X sans cellule de même couleur.

    Le plan est celui de :meth:`legocad.voxel.VoxelGrid.mirror_x` par défaut :
    ``x' = min_x + max_x - x``.  Une grille vide ne fournit aucune mesure et
    retourne ``None`` plutôt qu'un faux score de symétrie parfaite.
    """
    if not cells:
        return None
    min_x = min(x for x, _y, _z in cells)
    max_x = max(x for x, _y, _z in cells)
    mirror_at = min_x + max_x
    mirrored = {(mirror_at - x, y, z): color for (x, y, z), color in cells.items()}
    union = set(cells) | set(mirrored)
    missing = object()
    mismatches = sum(
        cells.get(coordinate, missing) != mirrored.get(coordinate, missing)
        for coordinate in union
    )
    return mismatches / len(union)


def symmetry_mismatch(grid: Any) -> float | None:
    """Mesure publique de symétrie X, couleurs comprises, d'une grille."""
    return _symmetry_mismatch(_grid_cells(grid))


def _objective_checks(
    brief: Brief,
    grid: Any,
    cells: dict[tuple[int, int, int], str],
    pieces: int | None,
    symmetry_mismatch: float | None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(code: str, ok: bool | None, detail: str) -> None:
        checks.append(
            {
                "code": code,
                "ok": ok,
                "detail": detail,
                "weight": _OBJECTIVE_CHECK_WEIGHT,
            }
        )

    size = _grid_size(grid, cells)
    for field, index, label in (
        ("max_width", 0, "largeur"),
        ("max_height", 1, "hauteur"),
        ("max_depth", 2, "profondeur"),
    ):
        maximum = getattr(brief, field)
        if maximum is None:
            continue
        actual = size[index] if size is not None else None
        ok = None if actual is None else actual <= maximum
        detail = (
            f"{label} non mesurable sur la grille ; maximum demandé={maximum}"
            if actual is None
            else f"{label} grille={actual} ; maximum demandé={maximum}"
        )
        add(field, ok, detail)

    color_counts = Counter(cells.values())
    for code in brief.colors:
        count = color_counts.get(code, 0)
        add(
            f"color_present_{code}",
            count > 0,
            f"couleur LDraw {code} : {count} cellule(s) dans grid.cells",
        )

    if brief.min_pieces is not None:
        ok = None if pieces is None else pieces >= brief.min_pieces
        detail = (
            "nombre de pièces non mesurable"
            if pieces is None
            else f"report.pieces={pieces} ; minimum demandé={brief.min_pieces}"
        )
        add("min_pieces", ok, detail)
    if brief.max_pieces is not None:
        ok = None if pieces is None else pieces <= brief.max_pieces
        detail = (
            "nombre de pièces non mesurable"
            if pieces is None
            else f"report.pieces={pieces} ; maximum demandé={brief.max_pieces}"
        )
        add("max_pieces", ok, detail)

    if brief.symmetry is not None:
        if symmetry_mismatch is None:
            ok = None
            detail = "symétrie X non mesurable : grille vide"
        else:
            symmetric = symmetry_mismatch == 0.0
            ok = symmetric if brief.symmetry else not symmetric
            expectation = "symétrique" if brief.symmetry else "asymétrique"
            detail = (
                f"grille attendue {expectation} selon X ; "
                f"symmetry_mismatch={symmetry_mismatch:.6f}"
            )
        add("symmetry_x", ok, detail)
    return checks


def _objective_score(checks: list[dict[str, Any]]) -> float | None:
    if not checks:
        return None
    measured = [check for check in checks if check["ok"] is not None]
    total_weight = sum(float(check["weight"]) for check in measured)
    if total_weight <= 0:
        # Une contrainte existe mais n'est pas mesurable : ce n'est pas le cas
        # « aucune contrainte objective », qui seul produit None.
        return 0.0
    achieved = sum(
        float(check["weight"]) for check in measured if check["ok"] is True
    )
    return round(achieved / total_weight, 6)


def compile_coverage_check(report: Any) -> dict[str, Any]:
    """Gate dur, de poids zéro, sur la couverture et les reprises compilées."""
    report_data = _report_dict(report)
    raw_coverage = report_data.get("coverage")
    raw_gaps = report_data.get("gap_count", 0)
    raw_retry_dropped = report_data.get("retry_dropped_voxels", 0)
    try:
        if raw_coverage is None or isinstance(raw_coverage, bool):
            raise ValueError
        coverage_value = float(raw_coverage)
    except (TypeError, ValueError, OverflowError):
        coverage_value = math.nan
    try:
        if isinstance(raw_gaps, bool):
            raise ValueError
        gap_count = int(raw_gaps)
        if gap_count != raw_gaps:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        gap_count = 1
    try:
        if isinstance(raw_retry_dropped, bool):
            raise ValueError
        retry_dropped = int(raw_retry_dropped)
        if retry_dropped < 0 or retry_dropped != raw_retry_dropped:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        retry_dropped = 1
    ok = (
        math.isfinite(coverage_value)
        and coverage_value >= 1.0
        and gap_count == 0
        and retry_dropped == 0
    )
    return {
        "code": "compile_coverage",
        "ok": ok,
        "detail": (
            f"report.coverage={raw_coverage!r}, report.gap_count={raw_gaps!r}, "
            f"retry_dropped_voxels={raw_retry_dropped!r}, "
            f"coverage_vs_source={report_data.get('coverage_vs_source')!r} ; "
            "couverture >= 1, zéro gap et aucune perte de source pendant "
            "une reprise requis pour être retenable"
        ),
        "weight": 0.0,
    }


def _part_metadata(model: Any, brick: Any, part_id: str) -> dict[str, Any]:
    direct = _value(brick, "part")
    if isinstance(direct, Mapping):
        return dict(direct)
    getter = getattr(model, "part", None)
    if callable(getter):
        try:
            part = getter(part_id)
            if isinstance(part, Mapping):
                return dict(part)
        except Exception:
            # Une pièce hors catalogue ne doit pas faire échouer toutes les
            # autres mesures ; les fallback par identifiant/description ci-dessous
            # restent prudents et le rapport de validité demeure indépendant.
            pass
    if isinstance(brick, Mapping):
        return dict(brick)
    return {}


def _part_flags(model: Any, brick: Any, part_id: str) -> tuple[bool, bool, bool, bool]:
    """Retourne (tiny, tile, slope, detail) pour une brique."""
    part = _part_metadata(model, brick, part_id)
    description = str(_value(part, "desc", _value(brick, "desc", ""))).lower()
    kind = str(_value(part, "kind", _value(brick, "kind", ""))).lower()
    if not kind:
        if part_id in _SLOPE_PART_IDS or "slope" in description:
            kind = "slope"
        elif part_id in _TILE_PART_IDS or "tile" in description:
            kind = "tile"
        elif "round" in description:
            kind = "round"

    is_tile = kind == "tile" or part_id in _TILE_PART_IDS
    is_slope = kind == "slope" or part_id in _SLOPE_PART_IDS or "slope" in description
    is_round = kind in {"round", "cone", "cylinder"} or "round" in description
    is_detail = is_tile or is_slope or is_round

    tiny = part_id in _TINY_PART_IDS or "1 x 1" in description
    if not tiny:
        try:
            studs_x = float(_value(part, "studs_x", 0.0))
            studs_z = float(_value(part, "studs_z", 0.0))
            tiny = 0 < studs_x <= 1.01 and 0 < studs_z <= 1.01
        except (TypeError, ValueError, OverflowError):
            tiny = False
    return tiny, is_tile, is_slope, is_detail


def _design_metrics(
    model: Any,
    bricks: list[Any],
    report: dict[str, Any],
    pieces: int,
    symmetry_mismatch: float | None,
) -> dict[str, Any]:
    part_ids = [str(_value(brick, "part_id", "unknown")) for brick in bricks]
    counts = Counter(part_ids)
    total = len(bricks)
    denominator = max(1, total)

    tiny = 0
    tiles = 0
    slopes = 0
    details = 0
    for brick, part_id in zip(bricks, part_ids):
        is_tiny, is_tile, is_slope, is_detail = _part_flags(model, brick, part_id)
        tiny += int(is_tiny)
        tiles += int(is_tile)
        slopes += int(is_slope)
        details += int(is_detail)

    if bricks:
        types = len(counts)
        dominant = max(counts.values()) / denominator
    else:
        types = max(0, _integer(report.get("types"), 0, "report.types"))
        dominant = 0.0

    components_value = report.get("islands")
    if components_value is None:
        raw_components = report.get("components", 0)
        components_value = len(raw_components) if isinstance(raw_components, list) else raw_components
    components = max(0, _integer(components_value, 0, "report.islands"))

    build_steps_value = report.get("build_steps")
    if build_steps_value is None:
        model_steps = _value(model, "steps", [])
        try:
            build_steps_value = len(model_steps) + 1 if bricks else 0
        except TypeError:
            build_steps_value = 1 if bricks else 0
    build_steps = max(0, _integer(build_steps_value, 0, "report.build_steps"))
    safe_pieces = max(0, pieces)
    pieces_per_step = safe_pieces / build_steps if build_steps else 0.0
    if not math.isfinite(pieces_per_step):
        pieces_per_step = 0.0

    return {
        "pieces": safe_pieces,
        "types": types,
        "dominant_share": _rounded(dominant),
        "tiny_share": _rounded(tiny / denominator if total else 0.0),
        "tile_share": _rounded(tiles / denominator if total else 0.0),
        "slope_share": _rounded(slopes / denominator if total else 0.0),
        "detail_share": _rounded(details / denominator if total else 0.0),
        "components": components,
        "stability": _rounded(_unit(report.get("min_stability", 0.0))),
        "coverage": _rounded(_unit(report.get("coverage", 0.0))),
        "build_steps": build_steps,
        "pieces_per_step": round(max(0.0, pieces_per_step), 6),
        "symmetry_mismatch": (
            None if symmetry_mismatch is None else _rounded(symmetry_mismatch)
        ),
    }


def _design_score(metrics: dict[str, Any]) -> tuple[float, dict[str, float]]:
    if metrics["pieces"] <= 0:
        subscores = {name: 0.0 for name in DESIGN_WEIGHTS}
        return 0.0, subscores

    type_score = min(1.0, metrics["types"] / 6.0)
    variety = _unit(
        0.50 * type_score
        + 0.30 * (1.0 - metrics["dominant_share"])
        + 0.20 * (1.0 - metrics["tiny_share"])
    )
    # 20 % de pièces de détail atteignent le maximum de ce sous-score.  Au-delà,
    # le score plafonne au lieu de récompenser indéfiniment l'accumulation.
    details = _unit(metrics["detail_share"] / 0.20)
    per_step = metrics["pieces_per_step"]
    if metrics["build_steps"] <= 0:
        readability = 0.0
    elif 2.0 <= per_step <= 16.0:
        readability = 1.0
    elif per_step <= 24.0:
        readability = 0.6
    else:
        readability = 0.3
    subscores = {
        "variety": _rounded(variety),
        "details": _rounded(details),
        "stability": metrics["stability"],
        "coverage": metrics["coverage"],
        "readability": _rounded(readability),
    }
    score = sum(DESIGN_WEIGHTS[name] * subscores[name] for name in DESIGN_WEIGHTS)
    return round(_unit(score), 6), subscores


def evaluate_candidate(brief: Brief, grid: Any, model: Any, report: Any, *,
                       candidate_category: str | None = None) -> dict[str, Any]:
    """Évalue un candidat et retourne uniquement des types sérialisables en JSON.

    ``eligible`` exige ``valid``, une couverture de compilation complète sans
    gap ni perte de source pendant une reprise, et aucun check objectif
    explicitement faux.  Le gate
    ``compile_coverage`` pèse zéro : il ne change ni ``valid`` ni les scores.
    Un check ``ok=None`` est signalé dans ``warnings`` et exclu de la moyenne
    des checks mesurés.  Le score de sélection ne remplace pas cette porte : un
    appelant doit filtrer sur ``eligible`` avant de comparer les candidats.
    ``candidate_category`` ajoute le check objectif de catégorie lorsque le
    générateur fournit ses métadonnées ; il ne devine jamais cette catégorie
    depuis la géométrie.
    """
    if not isinstance(brief, Brief):
        raise TypeError("brief doit être une instance de legocad.brief.Brief")
    report_data = _report_dict(report)
    cells = _grid_cells(grid)
    raw_bricks = _value(model, "bricks", [])
    try:
        bricks = list(raw_bricks or [])
    except TypeError as exc:
        raise ValueError("model.bricks doit être itérable") from exc

    pieces_value = report_data.get("pieces")
    pieces = (
        _integer(pieces_value, len(bricks), "report.pieces")
        if pieces_value is not None
        else len(bricks)
    )
    symmetry_mismatch = _symmetry_mismatch(cells)
    checks = _objective_checks(brief, grid, cells, pieces, symmetry_mismatch)
    if candidate_category is not None:
        checks.insert(0, {
            "code": "category",
            "ok": candidate_category == brief.category,
            "detail": f"candidat={candidate_category!r}, brief={brief.category!r}",
            "weight": _OBJECTIVE_CHECK_WEIGHT,
        })
    objective_score = _objective_score(checks)

    collisions = _integer(report_data.get("collisions"), 0, "report.collisions")
    max_components = _integer(report_data.get("max_components"), 1, "report.max_components")
    if max_components == 0:
        max_components = 1  # même convention que quality.score et bench._row
    validity = quality.validity(
        model,
        report_data,
        collisions=collisions,
        max_components=max_components,
    )
    valid = bool(validity["valid"])

    # Gate dur sur le rapport de CETTE compilation.  Il est visible avec les
    # checks mais pèse zéro : il ne modifie ni objective_score ni valid, et
    # empêche seulement de sélectionner un modèle dont des voxels ont disparu.
    coverage_check = compile_coverage_check(report_data)
    compile_coverage_ok = bool(coverage_check["ok"])
    scored_checks = list(checks)
    checks.append(coverage_check)
    eligible = valid and all(check["ok"] is not False for check in checks)

    metrics = _design_metrics(model, bricks, report_data, pieces, symmetry_mismatch)
    design_score, design_subscores = _design_score(metrics)
    if objective_score is None:
        selection_score = design_score
        selection_weights = {"design": 1.0}
        score_basis = "design_only"
    else:
        selection_score = round(
            OBJECTIVE_SELECTION_WEIGHT * objective_score
            + DESIGN_SELECTION_WEIGHT * design_score,
            6,
        )
        selection_weights = {
            "objective": OBJECTIVE_SELECTION_WEIGHT,
            "design": DESIGN_SELECTION_WEIGHT,
        }
        score_basis = "objective+design"

    warnings: list[str] = []
    if score_basis == "design_only":
        warnings.append(
            "score_basis='design_only' : aucune contrainte objective ; "
            "sélection fondée uniquement sur des heuristiques de design."
        )
    warnings.append(
        "design_score mesure des heuristiques de variété/détails/lisibilité, "
        "pas une esthétique humaine."
    )
    if brief.required_features or brief.forbidden_features:
        warnings.append(
            "semantic_score=null : les features sémantiques requises/interdites "
            "ne sont pas vérifiées par des mesures géométriques."
        )
    for check in scored_checks:
        if check["ok"] is None:
            warnings.append(f"check objectif {check['code']} non mesurable : {check['detail']}")
    if (
        objective_score == 0.0
        and scored_checks
        and all(check["ok"] is None for check in scored_checks)
    ):
        warnings.append("objective_score=0.0 : contraintes présentes mais aucune n'est mesurable.")
    if not compile_coverage_ok:
        warnings.append(
            "gate compile_coverage=false : couverture absente/incomplète, gaps "
            "ou voxels source perdus pendant une reprise ; le candidat est "
            "inéligible sans changer validity."
        )
    if not valid:
        reasons = validity.get("reasons") or ["raison non fournie"]
        warnings.append("validity=false : " + "; ".join(str(reason) for reason in reasons))
    if pieces != len(bricks):
        warnings.append(
            f"report.pieces={pieces} diffère de len(model.bricks)={len(bricks)} ; "
            "les parts de pièces sont calculées sur model.bricks."
        )

    return {
        "valid": valid,
        "eligible": eligible,
        "validity": validity,
        "objective_score": objective_score,
        "objective_checks": checks,
        "design": metrics,
        "design_score": design_score,
        "design_subscores": design_subscores,
        "design_weights": dict(DESIGN_WEIGHTS),
        "selection_score": selection_score,
        "selection_score_version": SELECTION_SCORE_VERSION,
        "selection_weights": selection_weights,
        "score_basis": score_basis,
        "semantic_score": None,
        "warnings": warnings,
    }


__all__ = [
    "DESIGN_WEIGHTS",
    "SELECTION_SCORE_VERSION",
    "compile_coverage_check",
    "evaluate_candidate",
    "symmetry_mismatch",
]
