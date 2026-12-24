#!/usr/bin/env python3
"""DSL JSON de description de volume (version 1) : schéma strict, validation,
budget de cellules et exécution bornée. Partagé par ``text_to_voxel`` (parent)
et ``voxel_runner`` (sous-processus).

Le format est de la donnée, jamais du code : un objet
``{"version": 1, "ops": [{"op": "box", "args": {...}}, ...]}``. Toute clé,
opération ou valeur hors schéma est refusée ; du texte Python n'est pas du
JSON valide et est rejeté comme tel. Aucun mécanisme d'exécution dynamique
n'existe dans ce module.

Schéma des opérations (args) :
  box         x, y, z, w, h, d (entiers), color (défaut "4")
  ellipsoid   cx, cy, cz, rx, ry, rz (nombres), color, hollow (défaut 0)
  cylinder    cx, cz (nombres), y0, y1 (entiers, y1 > y0), r (> 0), color, hollow
  cone        cx, cz, y0, y1, r0 (> 0), r1 (>= 0), color
  mirror_x    at (entier optionnel, null accepté) : union avec le reflet selon x
  translate   dx, dy, dz (entiers optionnels, défaut 0)
  normalize   (aucun argument) : ramène le coin minimal à (0, 0, 0)
  paint_box   x, y, z, w, h, d, color : repeint les voxels existants
  erase       x, y, z, w, h, d : supprime des voxels
  shell       thickness (1..8, défaut 1) : garde l'écorce du volume
  clean_colors min_size (défaut 3), passes (1..8, défaut 3)

Limites (tools/config.py) : coordonnées |v| <= MAX_ABS_COORDINATE, dimensions
1..MAX_DIM, <= MAX_DSL_OPS opérations, une opération touche au plus
MAX_OPERATION_CELLS cellules (vérifié AVANT son exécution puis après chaque
opération pour le volume cumulé, max MAX_VOXELS voxels et MAX_DIM par côté).
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from legocad.config import (
    MAX_ABS_COORDINATE,
    MAX_DIM,
    MAX_DSL_OPS,
    MAX_OPERATION_CELLS,
    MAX_VOXELS,
    RUNNER_MEMORY_BYTES,
    RUNNER_TIMEOUT_S,
)
from legocad.voxel import VoxelGrid

DSL_VERSION = 1
MAX_SPEC_CHARS = 256 * 1024          # taille max d'une spec JSON (texte)
MAX_RESULT_BYTES = 16 * 1024 * 1024  # taille max d'un fichier résultat
MAX_SHELL_THICKNESS = 8
MAX_COLOR_PASSES = 8
MAX_CLEAN_MIN_SIZE = 64

_COLOR_RE = re.compile(r"^[0-9]{1,3}$")


class SpecError(ValueError):
    """Spec DSL invalide : message exploitable comme feedback pour le LLM."""


# --------------------------------------------------------------------------- #
# Lecture JSON protégée
# --------------------------------------------------------------------------- #

def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise SpecError(f"clé JSON dupliquée : {key!r}")
        out[key] = value
    return out


def _reject_constant(name: str) -> None:
    raise SpecError(f"nombre non fini interdit en JSON : {name}")


def loads_protected(text: str) -> Any:
    """json.loads durci : refuse NaN/Infinity, les clés dupliquées et taille
    excessive. Une chaîne qui n'est pas du JSON (ex. du Python) lève
    SpecError("JSON invalide ...")."""
    if not isinstance(text, str):
        raise SpecError("JSON invalide : texte attendu")
    if len(text) > MAX_SPEC_CHARS:
        raise SpecError(f"JSON trop volumineux ({len(text)} > {MAX_SPEC_CHARS} caractères)")
    try:
        return json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except SpecError:
        raise
    except (ValueError, RecursionError) as exc:
        raise SpecError(f"JSON invalide : {exc}") from exc


# --------------------------------------------------------------------------- #
# Schéma des opérations
# --------------------------------------------------------------------------- #
# Chaque argument : (kind, requis, défaut, borne_basse, borne_haute, borne_basse_ouverte)
#   kind "int"   : entier JSON (un booléen est refusé)
#   kind "num"   : nombre JSON fini (entier ou flottant, booléen refusé)
#   kind "color" : chaîne de 1 à 3 chiffres (code couleur LDraw)

# (kind, requis, défaut, borne_basse, borne_haute, borne_basse_ouverte)
ArgSpec = tuple[str, bool, Any, Any, Any, bool]


def _i(lo: int, hi: int, required: bool = True, default: Any = None) -> ArgSpec:
    return ("int", required, default, lo, hi, False)


def _n(lo: float, hi: float, required: bool = True, default: Any = None,
       open_lo: bool = False) -> ArgSpec:
    return ("num", required, default, lo, hi, open_lo)


def _c(required: bool = False, default: Any = "4") -> ArgSpec:
    return ("color", required, default, None, None, False)


_COORD = (-MAX_ABS_COORDINATE, MAX_ABS_COORDINATE)
_DIM = (1, MAX_DIM)

OPS: dict[str, dict[str, ArgSpec]] = {
    "box": {
        "x": _i(*_COORD), "y": _i(*_COORD), "z": _i(*_COORD),
        "w": _i(*_DIM), "h": _i(*_DIM), "d": _i(*_DIM),
        "color": _c(),
    },
    "ellipsoid": {
        "cx": _n(*_COORD), "cy": _n(*_COORD), "cz": _n(*_COORD),
        "rx": _n(0, MAX_DIM, open_lo=True),
        "ry": _n(0, MAX_DIM, open_lo=True),
        "rz": _n(0, MAX_DIM, open_lo=True),
        "color": _c(),
        "hollow": _i(0, MAX_DIM, required=False, default=0),
    },
    "cylinder": {
        "cx": _n(*_COORD), "cz": _n(*_COORD),
        "y0": _i(*_COORD), "y1": _i(*_COORD),
        "r": _n(0, MAX_DIM, open_lo=True),
        "color": _c(),
        "hollow": _i(0, MAX_DIM, required=False, default=0),
    },
    "cone": {
        "cx": _n(*_COORD), "cz": _n(*_COORD),
        "y0": _i(*_COORD), "y1": _i(*_COORD),
        "r0": _n(0, MAX_DIM, open_lo=True),
        "r1": _n(0, MAX_DIM),
        "color": _c(),
    },
    "mirror_x": {
        "at": _i(*_COORD, required=False, default=None),
    },
    "translate": {
        "dx": _i(*_COORD, required=False, default=0),
        "dy": _i(*_COORD, required=False, default=0),
        "dz": _i(*_COORD, required=False, default=0),
    },
    "normalize": {},
    "paint_box": {
        "x": _i(*_COORD), "y": _i(*_COORD), "z": _i(*_COORD),
        "w": _i(*_DIM), "h": _i(*_DIM), "d": _i(*_DIM),
        "color": _c(),
    },
    "erase": {
        "x": _i(*_COORD), "y": _i(*_COORD), "z": _i(*_COORD),
        "w": _i(*_DIM), "h": _i(*_DIM), "d": _i(*_DIM),
    },
    "shell": {
        "thickness": _i(1, MAX_SHELL_THICKNESS, required=False, default=1),
    },
    "clean_colors": {
        "min_size": _i(1, MAX_CLEAN_MIN_SIZE, required=False, default=3),
        "passes": _i(1, MAX_COLOR_PASSES, required=False, default=3),
    },
}

_TOP_KEYS = {"version", "ops"}
_OP_KEYS = {"op", "args"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _check_arg(op: str, name: str, spec: ArgSpec, value: Any) -> Any:
    kind, _required, _default, lo, hi, open_lo = spec
    label = f"op {op!r} argument {name!r}"
    if value is None:
        raise SpecError(f"{label} : null interdit ici")
    if kind == "int":
        if not _is_int(value):
            raise SpecError(f"{label} : entier attendu (les booléens sont refusés), reçu {value!r}")
        if not lo <= value <= hi:
            raise SpecError(f"{label} : hors limites [{lo}, {hi}], reçu {value!r}")
        return int(value)
    if kind == "num":
        if not _is_num(value):
            raise SpecError(f"{label} : nombre fini attendu, reçu {value!r}")
        value = float(value)
        if open_lo:
            if not lo < value <= hi:
                raise SpecError(f"{label} : hors limites ]{lo}, {hi}], reçu {value!r}")
        elif not lo <= value <= hi:
            raise SpecError(f"{label} : hors limites [{lo}, {hi}], reçu {value!r}")
        return value
    # kind == "color"
    if not isinstance(value, str) or not _COLOR_RE.fullmatch(value):
        raise SpecError(f"{label} : code couleur LDraw attendu (1 à 3 chiffres), reçu {value!r}")
    return value


def _validate_op(raw: Any, index: int) -> dict[str, Any]:
    label = f"opération {index}"
    if not isinstance(raw, dict):
        raise SpecError(f"{label} : objet {{\"op\": ..., \"args\": {{...}}}} attendu")
    keys = set(raw)
    if keys != _OP_KEYS:
        unknown = sorted(keys - _OP_KEYS)
        missing = sorted(_OP_KEYS - keys)
        raise SpecError(f"{label} : clés invalides (inconnues {unknown}, manquantes {missing})")
    name = raw["op"]
    if not isinstance(name, str) or name not in OPS:
        raise SpecError(f"{label} : opération inconnue {name!r} (autorisées : {sorted(OPS)})")
    args = raw["args"]
    if not isinstance(args, dict):
        raise SpecError(f"{label} ({name}) : 'args' doit être un objet")
    schema = OPS[name]
    unknown = sorted(set(args) - set(schema))
    if unknown:
        raise SpecError(f"{label} ({name}) : arguments inconnus {unknown}")
    out: dict[str, Any] = {}
    for arg, spec in schema.items():
        kind, required, default, _lo, _hi, _open = spec
        if arg not in args:
            if required:
                raise SpecError(f"{label} ({name}) : argument requis manquant {arg!r}")
            out[arg] = default
            continue
        value = args[arg]
        if value is None and not required:
            out[arg] = default
            continue
        out[arg] = _check_arg(name, arg, spec, value)
    if name in ("cylinder", "cone"):
        if out["y1"] <= out["y0"]:
            raise SpecError(f"{label} ({name}) : y1 ({out['y1']}) doit être > y0 ({out['y0']})")
        if out["y1"] - out["y0"] > MAX_DIM:
            raise SpecError(f"{label} ({name}) : hauteur {out['y1'] - out['y0']} > {MAX_DIM}")
    return {"op": name, "args": out}


def validate_spec(raw: Any) -> dict[str, Any]:
    """Valide une spec DSL et retourne sa forme normalisée (défauts remplis).

    Lève SpecError sur toute entrée hors schéma : clés inconnues, opérations
    inconnues, types invalides (booléen pris pour un entier), nombres non
    finis, coordonnées/dimensions excessives, trop d'opérations ou budget de
    cellules dépassé AVANT toute allocation."""
    if not isinstance(raw, dict):
        raise SpecError("DSL invalide : objet {\"version\": 1, \"ops\": [...]} attendu")
    keys = set(raw)
    if keys != _TOP_KEYS:
        unknown = sorted(keys - _TOP_KEYS)
        missing = sorted(_TOP_KEYS - keys)
        raise SpecError(f"DSL : clés invalides (inconnues {unknown}, manquantes {missing})")
    version = raw["version"]
    if not _is_int(version) or version != DSL_VERSION:
        raise SpecError(f"DSL : 'version' doit être l'entier {DSL_VERSION}, reçu {version!r}")
    ops = raw["ops"]
    if not isinstance(ops, list):
        raise SpecError("DSL : 'ops' doit être une liste")
    if not 1 <= len(ops) <= MAX_DSL_OPS:
        raise SpecError(f"DSL : {len(ops)} opérations (attendu 1..{MAX_DSL_OPS})")
    normalized = [_validate_op(op, i) for i, op in enumerate(ops)]
    for i, op in enumerate(normalized):
        cost = estimate_cells(op, 0)
        if cost > MAX_OPERATION_CELLS:
            raise SpecError(
                f"opération {i} ({op['op']}) : ~{cost} cellules > budget "
                f"{MAX_OPERATION_CELLS}, refusée avant allocation")
    return {"version": DSL_VERSION, "ops": normalized}


def parse_spec(text_or_obj: Any) -> dict[str, Any]:
    """Parse (si texte) puis valide une spec DSL. Du Python est rejeté comme
    JSON invalide."""
    if isinstance(text_or_obj, (str, bytes)):
        if isinstance(text_or_obj, bytes):
            try:
                text_or_obj = text_or_obj.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SpecError(f"JSON invalide : {exc}") from exc
        return validate_spec(loads_protected(text_or_obj))
    return validate_spec(text_or_obj)


# --------------------------------------------------------------------------- #
# Budget de cellules
# --------------------------------------------------------------------------- #

def estimate_cells(op: dict[str, Any], grid_count: int) -> int:
    """Borne supérieure des cellules touchées par une opération.

    ``grid_count`` est le nombre de voxels actuel (0 lors de la validation
    statique) : les opérations portant sur tout le volume en dépendent."""
    name, a = op["op"], op["args"]
    if name in ("box", "paint_box", "erase"):
        return int(a["w"] * a["h"] * a["d"])
    if name == "ellipsoid":
        return int((2 * math.ceil(a["rx"]) + 1) * (2 * math.ceil(a["ry"]) + 1)
                   * (2 * math.ceil(a["rz"]) + 1))
    if name == "cylinder":
        return int((2 * math.ceil(a["r"]) + 1) ** 2 * (a["y1"] - a["y0"]))
    if name == "cone":
        r = max(a["r0"], a["r1"])
        return int((2 * math.ceil(r) + 1) ** 2 * (a["y1"] - a["y0"]))
    if name == "mirror_x":
        return 2 * grid_count
    if name in ("translate", "normalize"):
        return grid_count
    if name == "shell":
        return int(grid_count * a["thickness"])
    if name == "clean_colors":
        return int(grid_count * a["passes"])
    raise SpecError(f"opération inconnue {name!r}")


# --------------------------------------------------------------------------- #
# Exécution bornée
# --------------------------------------------------------------------------- #

def apply_op(grid: VoxelGrid, op: dict[str, Any]) -> VoxelGrid:
    """Applique UNE opération validée. Aucune évaluation de code : dispatch
    statique vers les primitives de VoxelGrid."""
    name, a = op["op"], op["args"]
    if name == "box":
        return grid.box(a["x"], a["y"], a["z"], a["w"], a["h"], a["d"], a["color"])
    if name == "ellipsoid":
        return grid.ellipsoid(a["cx"], a["cy"], a["cz"], a["rx"], a["ry"],
                              a["rz"], a["color"], a["hollow"])
    if name == "cylinder":
        return grid.cylinder(a["cx"], a["cz"], a["y0"], a["y1"], a["r"],
                             a["color"], a["hollow"])
    if name == "cone":
        return grid.cone(a["cx"], a["cz"], a["y0"], a["y1"], a["r0"],
                         a["r1"], a["color"])
    if name == "mirror_x":
        mirrored = grid.mirror_x(a["at"])
        merged = dict(mirrored.cells)
        merged.update(grid.cells)  # le volume existant garde sa couleur
        return VoxelGrid(merged)
    if name == "translate":
        return grid.translate(a["dx"], a["dy"], a["dz"])
    if name == "normalize":
        return grid.normalize()
    if name == "paint_box":
        return grid.paint_box(a["x"], a["y"], a["z"], a["w"], a["h"], a["d"],
                              a["color"])
    if name == "erase":
        return grid.erase(a["x"], a["y"], a["z"], a["w"], a["h"], a["d"])
    if name == "shell":
        return grid.shell(a["thickness"])
    if name == "clean_colors":
        return grid.clean_colors(a["min_size"], a["passes"])
    raise SpecError(f"opération inconnue {name!r}")


def execute(raw: Any) -> VoxelGrid:
    """Valide puis exécute la DSL complète avec budget avant/après chaque
    opération. Lève SpecError ; retourne la grille (non normalisée)."""
    spec = validate_spec(raw)
    grid = VoxelGrid()
    for i, op in enumerate(spec["ops"]):
        cost = estimate_cells(op, grid.count())
        if cost > MAX_OPERATION_CELLS:
            raise SpecError(
                f"opération {i} ({op['op']}) : ~{cost} cellules > budget "
                f"{MAX_OPERATION_CELLS}, refusée avant allocation")
        grid = apply_op(grid, op)
        if grid.count() > MAX_VOXELS:
            raise SpecError(
                f"opération {i} ({op['op']}) : {grid.count()} voxels > "
                f"{MAX_VOXELS} après coup")
        if grid.count():
            sx, sy, sz = grid.size()
            if max(sx, sy, sz) > MAX_DIM:
                raise SpecError(
                    f"opération {i} ({op['op']}) : volume {sx}x{sy}x{sz} > "
                    f"{MAX_DIM} par côté")
    return grid


# --------------------------------------------------------------------------- #
# Limits système des sous-processus runners
# --------------------------------------------------------------------------- #

def apply_resource_limits(cpu_s: int = RUNNER_TIMEOUT_S,
                          memory_bytes: int = RUNNER_MEMORY_BYTES) -> None:
    """Borne le processus appelant (CPU, mémoire, fichiers ouverts, taille de
    fichier). Sans effet si la plateforme ne permet pas ces réglages ; ne
    relève jamais une limite existante plus stricte."""
    try:
        import resource
    except ImportError:
        return
    wanted = (
        ("RLIMIT_CPU", (int(cpu_s), int(cpu_s) + 5)),
        ("RLIMIT_AS", (int(memory_bytes), int(memory_bytes))),
        ("RLIMIT_NOFILE", (64, 64)),
        ("RLIMIT_FSIZE", (MAX_RESULT_BYTES, MAX_RESULT_BYTES)),
    )
    for name, (soft, hard) in wanted:
        try:
            limit = getattr(resource, name)
            cur_soft, cur_hard = resource.getrlimit(limit)
            if cur_soft != resource.RLIM_INFINITY:
                soft = min(soft, cur_soft)
            if cur_hard != resource.RLIM_INFINITY:
                hard = min(hard, cur_hard)
            resource.setrlimit(limit, (soft, hard))
        except (AttributeError, ValueError, OSError):
            continue
