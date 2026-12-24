#!/usr/bin/env python3
"""Exécute une DSL JSON de volume dans un sous-processus borné. AUCUN code
Python n'est exécuté : la spec est de la donnée validée par ``tools/dsl.py``
(clés et opérations inconnues refusées, types stricts — un booléen n'est pas
un entier —, nombres finis, coordonnées/dimensions bornées, budget de
cellules vérifié avant allocation puis après chaque opération).

Des resource limits (CPU, mémoire, fichiers) sont appliquées au processus.

Usage : python3 voxel_runner.py <spec.json> <result.json>
  spec   = {"name": str, "dsl": {"version": 1, "ops": [{"op": ..., "args": {...}}]}}
  result = {"ok": bool, "error": str?, "grid": {...}?, "stats": {...}?}

Toute entrée qui n'est pas de la DSL JSON valide — y compris du code
Python — produit {"ok": False, "error": "JSON invalide ..."} ou une erreur
de schéma explicite.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


from legocad.config import MAX_DIM, MAX_VOXELS
from legocad import dsl
from legocad.dsl import SpecError
from legocad.security import safe_name

_SPEC_KEYS = {"name", "dsl"}


def run(spec: dict) -> dict:
    """Valide et exécute la spec. Retourne toujours un dict résultat."""
    try:
        if not isinstance(spec, dict):
            raise SpecError("spec invalide : objet JSON attendu")
        keys = set(spec)
        if keys - _SPEC_KEYS:
            unknown = sorted(keys - _SPEC_KEYS)
            if "code" in keys:
                raise SpecError(
                    "clé 'code' refusée : ce runner n'exécute aucun code "
                    "Python, fournir 'dsl' (DSL JSON version 1)")
            raise SpecError(f"spec : clés inconnues {unknown}")
        try:
            name = safe_name(spec.get("name"), "model")
        except ValueError as exc:
            raise SpecError(f"spec : {exc}") from exc
        grid = dsl.execute(spec.get("dsl"))
        grid = grid.normalize()
        if grid.count() == 0:
            raise SpecError("le volume est vide")
        sx, sy, sz = grid.size()
        if max(sx, sy, sz) > MAX_DIM:
            raise SpecError(f"volume trop grand ({sx}x{sy}x{sz}, max "
                            f"{MAX_DIM} par côté)")
        if grid.count() > MAX_VOXELS:
            raise SpecError(f"trop de voxels ({grid.count()} > {MAX_VOXELS})")
        return {"ok": True, "name": name, "grid": grid.to_dict(),
                "stats": {"voxels": grid.count(), "size": [sx, sy, sz]}}
    except Exception as exc:  # feedback exploitable par le LLM
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: voxel_runner.py spec.json result.json")
    dsl.apply_resource_limits()
    result_path = Path(sys.argv[2])
    try:
        spec = dsl.loads_protected(Path(sys.argv[1]).read_text())
        res = run(spec)
    except Exception as exc:
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    result_path.write_text(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
