#!/usr/bin/env python3
"""Construit un modèle LEGO à partir d'une spec STRUCTURÉE (JSON, aucun code).

L'ancien sandbox exécutait un script Python fourni par un LLM : cette voie a
été supprimée. La spec est maintenant de la donnée validée puis posée brique
par brique — il n'existe aucun mécanisme d'exécution dynamique dans ce
fichier. Des resource limits (CPU, mémoire, fichiers) bornent le processus.

Usage : python3 sandbox_runner.py <spec.json> <result.json>
  spec   = {"name": str,
            "steps": [[{"part": id, "x": int, "z": int,
                        "y": int?, "color": str?, "rot": 0|90|180|270?}, ...], ...],
            "prompt": str? (commentaires du .ldr), "description": str? (alias)}
  result = {"ok": bool, "error": str?, "ldr": str?, "n_bricks": int?, ...}

Toute clé inconnue (notamment "code"), type invalide (booléen pris pour un
entier), coordonnée excessive, rotation invalide, identifiant de pièce
dangereux ou dépassement de budget est refusé AVANT la pose.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from legocad.paths import MODELS_DIR

from legocad.config import (
    MAX_ABS_COORDINATE,
    MAX_PARTS_PER_STEP,
    MAX_PROMPT_CHARS,
)
from legocad import dsl  # (loads_protected, apply_resource_limits, bornes)
from legocad.security import resolve_inside, safe_name
from legocad.ldraw_model import LDrawModel

MAX_BRICKS = 600
MAX_STEPS = 64

_SPEC_KEYS = {"name", "steps", "prompt", "description"}
_BRICK_KEYS = {"part", "x", "z", "y", "color", "rot"}
_BRICK_REQUIRED = {"part", "x", "z"}
_ROTS = {0, 90, 180, 270}
_PART_RE = re.compile(r"^[0-9][A-Za-z0-9]{0,31}$")
_COLOR_RE = re.compile(r"^[0-9]{1,3}$")


class BuildSpecError(ValueError):
    """Spec de construction invalide (message exploitable par l'appelant)."""


def _int(value, label: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BuildSpecError(f"{label} : entier attendu (booléen refusé), reçu {value!r}")
    if not lo <= value <= hi:
        raise BuildSpecError(f"{label} : hors limites [{lo}, {hi}], reçu {value!r}")
    return int(value)


def validate_brick(raw, label: str) -> dict:
    """Valide une brique et retourne sa forme normalisée."""
    if not isinstance(raw, dict):
        raise BuildSpecError(f"{label} : objet brique attendu")
    keys = set(raw)
    unknown = sorted(keys - _BRICK_KEYS)
    if unknown:
        raise BuildSpecError(f"{label} : clés inconnues {unknown}")
    missing = sorted(_BRICK_REQUIRED - keys)
    if missing:
        raise BuildSpecError(f"{label} : clés requises manquantes {missing}")
    part = raw["part"]
    if not isinstance(part, str) or not _PART_RE.fullmatch(part):
        raise BuildSpecError(
            f"{label} : identifiant de pièce invalide {part!r} "
            "(1 à 32 caractères alphanumériques, commençant par un chiffre)")
    color = raw.get("color", "4")
    if not isinstance(color, str) or not _COLOR_RE.fullmatch(color):
        raise BuildSpecError(f"{label} : couleur invalide {color!r} (1 à 3 chiffres)")
    rot = raw.get("rot", 0)
    rot = _int(rot, f"{label} rot", 0, 270)
    if rot not in _ROTS:
        raise BuildSpecError(f"{label} : rotation {rot} non supportée (0/90/180/270)")
    return {
        "part": part,
        "x": _int(raw["x"], f"{label} x", -MAX_ABS_COORDINATE, MAX_ABS_COORDINATE),
        "z": _int(raw["z"], f"{label} z", -MAX_ABS_COORDINATE, MAX_ABS_COORDINATE),
        "y": _int(raw.get("y", 0), f"{label} y", -MAX_ABS_COORDINATE, MAX_ABS_COORDINATE),
        "color": color,
        "rot": rot,
    }


def validate_build_spec(raw) -> dict:
    """Valide la spec complète ; lève BuildSpecError. Forme normalisée :
    {"name": str, "steps": [[brique normalisée, ...], ...], "prompt": str}."""
    if not isinstance(raw, dict):
        raise BuildSpecError("spec invalide : objet JSON attendu")
    keys = set(raw)
    unknown = sorted(keys - _SPEC_KEYS)
    if unknown:
        if "code" in keys:
            raise BuildSpecError(
                "clé 'code' refusée : ce sandbox n'exécute aucun code Python, "
                "fournir des 'steps' structurés (build_from_steps)")
        raise BuildSpecError(f"spec : clés inconnues {unknown}")
    try:
        name = safe_name(raw.get("name"), "model")
    except ValueError as exc:
        raise BuildSpecError(f"spec : {exc}") from exc
    steps = raw.get("steps")
    if not isinstance(steps, list):
        raise BuildSpecError("spec : 'steps' doit être une liste d'étapes")
    if not 1 <= len(steps) <= MAX_STEPS:
        raise BuildSpecError(f"spec : {len(steps)} étapes (attendu 1..{MAX_STEPS})")
    normalized: list[list[dict]] = []
    total = 0
    for si, step in enumerate(steps):
        if not isinstance(step, list):
            raise BuildSpecError(f"étape {si} : liste de briques attendue")
        if not 1 <= len(step) <= MAX_PARTS_PER_STEP:
            raise BuildSpecError(
                f"étape {si} : {len(step)} briques (attendu 1..{MAX_PARTS_PER_STEP})")
        bricks = [validate_brick(b, f"étape {si} brique {bi}")
                  for bi, b in enumerate(step)]
        total += len(bricks)
        if total > MAX_BRICKS:
            raise BuildSpecError(f"spec : plus de {MAX_BRICKS} briques au total")
        normalized.append(bricks)
    comment = raw.get("prompt", raw.get("description", "")) or ""
    if not isinstance(comment, str):
        raise BuildSpecError("spec : 'prompt'/'description' doit être une chaîne")
    return {"name": name, "steps": normalized, "prompt": comment[:MAX_PROMPT_CHARS]}


def run_build(spec: dict) -> dict:
    """Valide puis construit le modèle. Retourne toujours un dict résultat."""
    try:
        norm = validate_build_spec(spec)
    except BuildSpecError as exc:
        return {"ok": False, "error": str(exc)}
    model = LDrawModel(norm["name"])
    # Collisions fatales : l'appelant doit corriger sa géométrie (l'auto-décalage
    # produit des modèles incohérents). Les doublons exacts restent ignorés.
    model.autofit = False
    try:
        for step in norm["steps"]:
            for b in step:
                model.place(b["part"], b["x"], b["z"], b["y"], b["color"], b["rot"])
            model.add_step()
        if len(model.bricks) == 0:
            raise ValueError("La spec n'a posé aucune brique.")
        if len(model.bricks) > MAX_BRICKS:
            raise ValueError(f"Trop de briques ({len(model.bricks)} > {MAX_BRICKS}).")
        moved = model.settle()
        # Ordre de montage recalculé : les steps de la spec ne garantissent pas
        # qu'un humain puisse suivre (il peut poser le toit avant les murs).
        from legocad import build_order
        steps = build_order.plan(model)
        order_problems = build_order.validate(model, steps)
        build_order.apply(model, steps)
        ldr = resolve_inside(MODELS_DIR, norm["name"], ".ldr")
        model.save(ldr, comments=norm["prompt"])
        conn = model.connectivity()
        stab = model.stability()
        return {"ok": True, "ldr": str(ldr), "n_bricks": len(model.bricks),
                "n_steps": len(model.steps) + 1, "settled": moved,
                "islands": conn["islands"], "island_sizes": conn["sizes"],
                "stability": {"min": stab["min_stability"],
                              "mean": stab["mean_stability"],
                              "unsupported": len(stab["unsupported"]),
                              "overhang_cells": stab["overhang_cells"],
                              "tipping_joints": stab.get(
                                  "tipping_joint_count", len(stab["tipping_joints"])),
                              "tipping_joint_count": stab.get(
                                  "tipping_joint_count", len(stab["tipping_joints"])),
                              "weak_total": stab.get("weak_total", len(stab["weak"]))},
                "build_order": build_order.report(model, steps),
                "build_order_problems": order_problems[:5],
                "build_order_problem_count": len(order_problems),
                "weak": stab["weak"][:6],
                "warnings": model.warnings[:10],
                "warning_count": len(model.warnings),
                "parts_used": model.parts_summary()}
    except Exception as e:  # noqa: BLE001 - tout doit revenir à l'appelant
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: sandbox_runner.py spec.json result.json")
    dsl.apply_resource_limits()
    result_path = Path(sys.argv[2])
    try:
        spec = dsl.loads_protected(Path(sys.argv[1]).read_text())
        out = run_build(spec)
    except Exception as exc:
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    result_path.write_text(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
