"""Gabarits paramétriques de ``legocad``.

Les trois gabarits pilotes de ce module sont des *ossatures*, pas des
volumes pleins auxquels on ajouterait une coque à la fin.  Les murs, les planchers
et les anneaux sont construits directement dans la grille ; les ouvertures
sont donc de vrais trous dans la géométrie. Les catégories historiques sont des
adaptateurs explicites vers :mod:`legocad.shapes` et portent ``legacy-v2``.
``train`` utilise aussi :mod:`legocad.shapes`, mais avec une enveloppe fixe,
des options explicites et la version ``train-v2``.

API publique
------------
``DESIGN_CATEGORIES`` décrit les catégories et leurs valeurs par défaut.
``make_design(category, *, width=None, height=None, depth=None, palette=None,
features=(), seed=0)`` retourne ``(VoxelGrid, metadata)``.

Pour les pilotes, ``width``, ``height`` et ``depth`` sont les dimensions
*cibles de la boîte englobante*, en studs pour x/z et en plaques pour y.  Les
marges de présentation sont comprises dans width/depth.  Les dimensions sont
validées avant allocation avec ``config.MAX_DIM`` ; le volume de la grille
produite est ensuite contrôlé avec ``config.MAX_VOXELS``.
``features=()`` sélectionne les détails recommandés de la catégorie.  Une
liste non vide est une sélection exacte de détails ; les noms préfixés par
``no_`` partent des détails recommandés et en retirent un (par exemple
``features=("no_chimney",)``).  Pour ``rocket``, ``nose`` et ``base`` sont
structurels et ne peuvent pas être désactivés ; ``internal``, ``hublot`` et
``fins`` sont optionnels.  Les rôles ``accent``, ``nose`` et ``fin`` de sa
palette sont synchronisés lorsqu'ils sont personnalisés, car des raccords de
couleurs isolés peuvent fragmenter le paveur.

La porte de ``house`` traverse les deux épaisseurs de mur.  Ses fenêtres sont
des réservations extérieures en retrait avec un panneau de vitrage sur la
rangée intérieure porteuse.  Les pilotes sont compilés avec ``brickify`` puis
contrôlés par ``quality.validity`` avant d'être retournés.  Une variante qui
a une couverture incomplète, des trous, plusieurs îlots, une stabilité
insuffisante, un ordre invalide ou des cellules retirées est **exclue** par une
``ValueError`` contenant son rapport ; il n'y a pas de repli silencieux vers un
volume plein.  Les dimensions legacy non exposées par les anciennes fonctions
sont également refusées explicitement.

Exclusions mesurées avec les palettes et le seed par défaut (exemples non
exhaustifs) : ``castle(width=12, height=20, depth=12)`` (couverture 0,993,
10 trous) ; ``rocket(width=9, height=22, depth=9)`` (couverture 0,9808,
8 trous, 215 cellules retirées) ; ``rocket(width=15, height=32, depth=15)``
(couverture 0,9647, 40 trous, 2 îlots, 156 cellules retirées).
Toute sélection effective qui omet une feature
structurelle de la fusée (``nose`` ou ``base``) est refusée par une
``ValueError`` explicite, que l'omission vienne d'une liste exacte ou des
alias ``no_nose``/``no_base`` : elle n'est jamais ré-introduite silencieusement.

Aucune pièce ou connexion hors grille n'est créée ici : seule une
``VoxelGrid`` colorée avec des codes LDraw est retournée.  Le compilateur
``brickify`` reste responsable du choix des pièces réellement modélisées.  Ces
mesures de constructibilité ne constituent pas une évaluation esthétique.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import random
from typing import Any

from legocad import shapes
from legocad.config import MAX_DIM, MAX_VOXELS
from legocad.voxel import VoxelGrid

# Codes LDraw courants, partagés avec shapes.py.  Les codes sont validés contre
# le catalogue au moment de la construction de la palette.
RED, WHITE, BLACK, YELLOW = "4", "15", "0", "14"
BLUE, GREEN, ORANGE, BROWN = "1", "2", "25", "70"
TAN, LGRAY, DGRAY = "19", "71", "72"
DARKRED, DARKBLUE, DARKGREEN = "320", "272", "288"
LBLUE, LIME = "43", "27"

PILOT_VERSION = "shell-v1"
LEGACY_VERSION = "legacy-v2"
TRAIN_VERSION = "train-v2"

_DEFAULT_PALETTES: dict[str, dict[str, str]] = {
    "house": {
        "base": GREEN, "wall": TAN, "trim": BROWN, "roof": DARKRED,
        "floor": LGRAY, "door": BROWN, "frame": BLACK, "glass": LBLUE,
        "path": TAN, "vegetation": DARKGREEN, "accent": YELLOW,
        "chimney": DGRAY,
    },
    "castle": {
        "base": DGRAY, "wall": LGRAY, "trim": DGRAY,
        "floor": TAN, "door": BROWN, "frame": BLACK, "glass": LBLUE,
        "accent": RED, "banner": DARKBLUE,
    },
    "rocket": {
        "base": DGRAY, "body": WHITE, "accent": RED, "nose": RED,
        "fin": RED, "floor": DGRAY, "internal": LGRAY, "frame": BLACK,
        "glass": LBLUE,
    },
    "car": {"body": RED, "glass": LBLUE},
    "train": {
        "body": RED, "trim": YELLOW, "glass": LBLUE, "wheel": DGRAY,
        "face": WHITE, "wagon": BLUE, "track": DGRAY,
    },
    "tree": {"foliage": DARKGREEN, "trunk": BROWN},
    "spaceship": {"body": LGRAY, "wing": BLUE, "canopy": "46", "accent": BLACK},
    "diorama": {},
    "brick": {"body": RED},
    "duck": {"body": YELLOW, "beak": ORANGE},
}

# Les détails listés ici sont tous désactivables sans changer l'API.  Les
# gabarits veillent à conserver une structure porteuse même si un détail est
# retiré.  Les valeurs par défaut sont volontairement explicites dans metadata.
_DEFAULT_FEATURES: dict[str, tuple[str, ...]] = {
    "house": ("door", "windows", "floor", "roof", "chimney", "path", "vegetation"),
    "castle": ("gate", "arrow_slits", "crenellations", "keep", "well", "banners"),
    "rocket": ("nose", "fins", "hublot", "internal", "base"),
    "car": (), "tree": (), "spaceship": (), "diorama": (), "brick": (), "duck": (),
    "train": ("base", "boiler", "cab", "chimney", "wheels", "track"),
}

# Features ajoutables ou retirables sans toucher à la structure porteuse.
# Les défauts et le périmètre supporté restent distingués dans le catalogue.
_OPTIONAL_FEATURES: dict[str, frozenset[str]] = {
    "train": frozenset({"face", "wagon", "track"}),
}

_DEFAULT_DIMENSIONS: dict[str, dict[str, int]] = {
    # Les dimensions pilotes correspondent aux boîtes des formes historiques
    # pour faciliter les comparaisons à paramètres équivalents.
    "house": {"width": 20, "height": 27, "depth": 16},
    "castle": {"width": 32, "height": 52, "depth": 32},
    "rocket": {"width": 11, "height": 27, "depth": 11},
    "car": {"width": 18, "height": 12, "depth": 8},
    # Enveloppe maximale : 24×13×8 seul, 35×13×8 avec wagon.
    "train": {"width": 35, "height": 13, "depth": 8},
    "tree": {"width": 13, "height": 22, "depth": 13},
    "spaceship": {"width": 22, "height": 15, "depth": 22},
    "diorama": {"width": 32, "height": 21, "depth": 32},
    "brick": {"width": 4, "height": 3, "depth": 2},
    "duck": {"width": 16, "height": 4, "depth": 10},
}

# Mapping public et volontairement simple : set(DESIGN_CATEGORIES), itération
# et consultation des valeurs par défaut fonctionnent sans adaptateur.
DESIGN_CATEGORIES: dict[str, dict[str, Any]] = {
    category: {
        "template_version": (
            PILOT_VERSION if category in {"house", "castle", "rocket"}
            else TRAIN_VERSION if category == "train" else LEGACY_VERSION
        ),
        "defaults": dict(_DEFAULT_DIMENSIONS[category]),
        "features": tuple(_DEFAULT_FEATURES[category]),
        "palette": dict(_DEFAULT_PALETTES[category]),
    }
    for category in _DEFAULT_DIMENSIONS
}
DESIGN_CATEGORIES["train"]["supported_features"] = tuple(sorted(
    set(_DEFAULT_FEATURES["train"]) | _OPTIONAL_FEATURES["train"]
))

_PILOTS = frozenset({"house", "castle", "rocket"})
_LEGACY = frozenset({"car", "tree", "spaceship", "diorama", "brick", "duck"})
# Ces éléments sont nécessaires à la silhouette et à la stability du gabarit ;
# toute sélection effective qui les omet est refusée par une ValueError
# explicite (liste exacte ou alias no_), jamais ré-introduite silencieusement.
# Les autres détails sont réellement optionnels.
_STRUCTURAL_FEATURES = {
    "house": frozenset(),
    "castle": frozenset(),
    "rocket": frozenset({"nose", "base"}),
    "train": frozenset({"base", "boiler", "cab", "chimney", "wheels"}),
}
_DIMENSION_NAMES = ("width", "height", "depth")


def _error(message: str) -> ValueError:
    return ValueError(message)


def _dimension(value: int | None, name: str, default: int) -> int:
    """Valide une dimension avant toute allocation de grille."""
    value = default if value is None else value
    if isinstance(value, bool) or not isinstance(value, int):
        raise _error(f"{name} doit être un entier entre 1 et {MAX_DIM}")
    if not 1 <= value <= MAX_DIM:
        raise _error(f"{name} doit être entre 1 et {MAX_DIM}")
    return value


def _dimensions(category: str, width: int | None, height: int | None,
                depth: int | None) -> dict[str, int]:
    defaults = _DEFAULT_DIMENSIONS[category]
    return {
        "width": _dimension(width, "width", defaults["width"]),
        "height": _dimension(height, "height", defaults["height"]),
        "depth": _dimension(depth, "depth", defaults["depth"]),
    }


def _ldraw_codes() -> frozenset[str]:
    # Import paresseux : la catalogue reste la source de vérité des couleurs.
    from legocad.ldraw_model import COLORS

    return frozenset(str(code) for code in COLORS)


def _palette(category: str, value: Mapping[str, Any] | None) -> dict[str, str]:
    if value is None:
        return dict(_DEFAULT_PALETTES[category])
    if not isinstance(value, Mapping):
        raise _error("palette doit être un mapping nom_de_rôle -> code LDraw")
    result = dict(_DEFAULT_PALETTES[category])
    valid_codes = _ldraw_codes()
    aliases = {
        "primary": "wall" if category in {"house", "castle"} else "body",
        "secondary": ("roof" if category == "house" else
                      "banner" if category == "castle" else "accent"),
        "color": "wall" if category in {"house", "castle"} else "body",
        "walls": "wall", "glazing": "glass", "windows": "glass",
        "foliage": "vegetation" if category == "house" else "foliage",
    }
    supplied_roles = set()
    for raw_key, raw_color in value.items():
        key = aliases.get(str(raw_key), str(raw_key))
        supplied_roles.add(key)
        if key not in result:
            raise _error(f"rôle de palette inconnu pour {category}: {raw_key!r}")
        if isinstance(raw_color, bool):
            raise _error(f"code LDraw invalide pour {key}: {raw_color!r}")
        code = str(raw_color)
        if code not in valid_codes:
            raise _error(f"code LDraw inconnu pour {key}: {code!r}")
        result[key] = code
    if category == "rocket":
        # Le sommet, le nez et les ailerons forment un même raccord de cours
        # dans le paveur.  Une couleur isolée au sommet créait des îlots ;
        # ces trois rôles partagent donc volontairement la couleur choisie.
        roles = ("accent", "nose", "fin")
        if supplied_roles.intersection(roles):
            chosen = next((result[role] for role in roles if role in supplied_roles),
                          result["accent"])
            for role in roles:
                result[role] = chosen
    return result


def _feature_names(category: str, features: Iterable[str] | str | None) -> list[str]:
    if features is None:
        requested: list[str] = []
    elif isinstance(features, str):
        requested = [features]
    else:
        try:
            requested = list(features)
        except TypeError as exc:
            raise _error("features doit être un itérable de noms") from exc
    known = set(_DEFAULT_FEATURES[category]) | _OPTIONAL_FEATURES.get(
        category, frozenset()
    )
    # Les adaptations legacy n'ont pas de détails supplémentaires inventés.
    if category in _LEGACY and requested:
        raise _error(f"la catégorie legacy {category!r} n'a pas de features paramétriques")
    normalized = [str(item).strip().lower().replace("-", "_") for item in requested]
    if any(not item for item in normalized):
        raise _error("nom de feature vide")
    structural = _STRUCTURAL_FEATURES.get(category, frozenset())
    disabled_structural = sorted({item[3:] for item in normalized
                                  if item.startswith("no_") and item[3:] in structural})
    if disabled_structural:
        raise _error("les features structurelles de "
                     f"{category} ne peuvent pas être désactivées : "
                     f"{', '.join(disabled_structural)}")
    unknown = sorted({item.removeprefix("no_") for item in normalized} - known)
    if unknown:
        raise _error(f"features inconnues pour {category}: {', '.join(unknown)}")
    if not normalized:
        selected = set(_DEFAULT_FEATURES[category])
    elif any(item.startswith("no_") for item in normalized):
        selected = set(_DEFAULT_FEATURES[category])
        for item in normalized:
            if item.startswith("no_"):
                selected.discard(item[3:])
            else:
                selected.add(item)
    else:
        selected = set(normalized)
    # F3 : ne jamais ré-introduire silencieusement une feature structurelle.
    # Toute sélection effective qui en omet une est refusée explicitement,
    # que l'omission vienne d'une liste exacte ou des alias ``no_`` filtrés
    # ci-dessus ; le message est identique dans les deux cas.
    missing_structural = sorted(structural - selected)
    if missing_structural:
        raise _error("les features structurelles de "
                     f"{category} ne peuvent pas être désactivées : "
                     f"{', '.join(missing_structural)}")
    return sorted(selected)


def _check_grid(grid: VoxelGrid, category: str, parameters: dict[str, int]) -> VoxelGrid:
    grid = grid.normalize()
    if not grid.cells:
        raise _error(f"le gabarit {category!r} a produit une grille vide")
    if grid.count() > MAX_VOXELS:
        raise _error(f"le gabarit dépasse MAX_VOXELS={MAX_VOXELS}")
    size = grid.size()
    if any(dim > MAX_DIM for dim in size):
        raise _error(f"le gabarit dépasse MAX_DIM={MAX_DIM}: {size}")
    # Les dimensions demandées sont des cibles, jamais des licences pour
    # allouer une grille hors limites.  Les builders pilotes restent dans leur
    # boîte ; ce contrôle protège aussi les adaptateurs legacy.
    if any(size[i] > parameters[_DIMENSION_NAMES[i]] for i in range(3)):
        raise _error(
            f"dimensions produites {size} supérieures aux cibles {parameters}"
        )
    return grid


_VALIDATION_CACHE: dict[
    tuple[str, tuple[int, ...], tuple[tuple[str, str], ...], tuple[str, ...], int],
    dict[str, Any],
] = {}


def _validate_pilot(grid: VoxelGrid, category: str, parameters: dict[str, int],
                    pal: dict[str, str], features: list[str], seed: int) -> None:
    """Exclut une variante qui ne passe pas le pipeline réel de compilation.

    ``quality.validity`` ne contrôle volontairement pas la couverture : le
    contrôle ci-dessous la rend donc explicite, ainsi que l'absence de cellules
    silencieusement retirées par la réparation d'îlots.  Le résultat est mis en
    cache par paramètres complets ; aucune grille ni aucun modèle n'est modifié.
    """
    key = (category, tuple(parameters[name] for name in _DIMENSION_NAMES),
           tuple(sorted(pal.items())), tuple(features), seed)
    cached = _VALIDATION_CACHE.get(key)
    if cached is None:
        from legocad.brickify import brickify
        from legocad.quality import validity

        try:
            model, report = brickify(grid, f"design_{category}")
            val = validity(model, report)
            summary = {
                "coverage": report.get("coverage", 0.0),
                "gap_count": report.get("gap_count", 0),
                "gaps": list(report.get("gaps", [])[:5]),
                "islands": report.get("islands", 0),
                "min_stability": report.get("min_stability", 0.0),
                "build_error_count": report.get("build_error_count", 0),
                "tipping_joint_count": report.get("tipping_joint_count", 0),
                "removed_cells": report.get("removed_cells", 0),
                "unsupported": len(report.get("unsupported") or []),
                "reasons": list(val.get("reasons") or []),
                "valid": bool(val.get("valid")),
                "pieces": report.get("pieces", 0),
            }
            summary["ok"] = bool(
                summary["valid"]
                and summary["coverage"] == 1.0
                and summary["gap_count"] == 0
                and summary["islands"] == 1
                and summary["min_stability"] >= 0.8
                and summary["build_error_count"] == 0
                and summary["tipping_joint_count"] == 0
                and summary["removed_cells"] == 0
                and summary["unsupported"] == 0
            )
        except Exception as exc:  # une variante impossible est exclue, pas cachée
            summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        _VALIDATION_CACHE[key] = summary
    else:
        summary = cached
    if not summary.get("ok"):
        raise _error(
            f"variante {category} exclue (parameters={parameters}, "
            f"features={features}, seed={seed}) : {summary}"
        )


def _ring(g: VoxelGrid, x0: int, z0: int, x1: int, z1: int,
          y0: int, y1: int, color: str, thickness: int = 1) -> None:
    """Ajoute un anneau rectangulaire creux, y1 exclus."""
    if x1 < x0 or z1 < z0 or y1 <= y0:
        return
    thickness = max(1, thickness)
    for y in range(y0, y1):
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                if min(x - x0, x1 - x, z - z0, z1 - z) < thickness:
                    g.add(x, y, z, color)


def _paint_ring(g: VoxelGrid, x0: int, z0: int, x1: int, z1: int,
                y: int, color: str) -> None:
    for x in range(x0, x1 + 1):
        for z in (z0, z1):
            if (x, y, z) in g.cells:
                g.cells[(x, y, z)] = color
    for z in range(z0 + 1, z1):
        for x in (x0, x1):
            if (x, y, z) in g.cells:
                g.cells[(x, y, z)] = color


def _roof_steps(depth: int) -> int:
    """Nombre de marches de 3 plaques pour deux pans qui se rejoignent."""
    steps = 0
    left, right = 0, depth - 1
    while left <= right and steps < 32:
        steps += 1
        left += 2
        right -= 2
    return max(1, steps)


def _house(parameters: dict[str, int], pal: dict[str, str],
           features: set[str], seed: int) -> VoxelGrid:
    W, H, D = (parameters[k] for k in _DIMENSION_NAMES)
    if W < 8 or D < 8 or H < 14:
        raise _error("house exige width/depth >= 8 et height >= 14")
    margin = 2 if W >= 12 and D >= 12 else 1
    x0, z0 = margin, margin
    x1, z1 = W - margin - 1, D - margin - 1
    w, d = x1 - x0 + 1, z1 - z0 + 1
    if w < 5 or d < 5:
        raise _error("house: bâtiment intérieur trop petit")
    base_h = 3
    g = VoxelGrid()
    # Un socle d'une brique (3 plaques) lie les rangées de fondation.  Il est
    # plein uniquement sur cette épaisseur ; tout le volume au-dessus est creux.
    g.box(0, 0, 0, W, base_h, D, pal["base"])
    g.paint_box(0, base_h - 1, 0, W, 1, D, pal["base"])

    roof_on = "roof" in features
    chimney_on = "chimney" in features
    steps = _roof_steps(d) if roof_on else 0
    # Avec cheminée, le faîtage garde trois plaques sous le sommet ; cela
    # laisse aussi un nombre de cours muraux multiple de trois sur le gabarit
    # par défaut, évitant de minuscules plaques porteuses sous le toit.
    ridge_y = H - (3 if chimney_on else 1) if roof_on else H
    wall_top = ridge_y - 3 * steps if roof_on else H
    wall_h = wall_top - base_h
    if wall_h < 5:
        raise _error("house: height trop petite pour les murs et le toit")

    if "floor" in features:
        g.box(x0 + 1, base_h, z0 + 1, w - 2, 1, d - 2, pal["floor"])
    # Deux studs d'épaisseur sur toute la hauteur : la paroi reste creuse,
    # mais sa rangée intérieure est portée verticalement (pas une ceinture en
    # porte-à-faux) et offre une assise suffisante aux pans du toit.
    _ring(g, x0, z0, x1, z1, base_h, wall_top, pal["wall"], thickness=2)

    # Réservation de la porte : le panneau est ouvert vers l'intérieur et ne
    # bouche pas le passage dans le mur.  Les encadrements peignent des voxels
    # existants, sans introduire de connecteur non modélisé.
    door_x = x0 + w // 2 - 1
    door_w = 3 if w >= 9 else 2
    door_x = max(x0 + 1, min(door_x, x1 - door_w))
    door_h = min(7, wall_h - 2)
    if "door" in features:
        # Deux studs d'épaisseur si la ceinture sommitale est présente ;
        # sur les murs ordinaires le second erase est sans effet.
        g.erase(door_x, base_h, z0, door_w, door_h, 2)
        leaf_depth = min(3, d - 2)
        g.box(door_x, base_h, z0 + 1, 1, door_h, leaf_depth, pal["door"])
        if (door_x, base_h + min(3, door_h - 1), z0 + leaf_depth) in g.cells:
            g.cells[(door_x, base_h + min(3, door_h - 1), z0 + leaf_depth)] = pal["accent"]
        for x in (door_x - 1, door_x + door_w):
            g.paint_box(x, base_h, z0, 1, door_h + 1, 1, pal["frame"])
        g.paint_box(door_x - 1, base_h + door_h, z0,
                    door_w + 2, 1, 1, pal["frame"])
        g.paint_box(door_x, base_h - 1, z0, door_w, 1, 1, pal["door"])

    # Fenêtres en retrait : le vide est bien présent dans la peau extérieure,
    # tandis que le panneau trans-bleu occupe la rangée intérieure porteuse.
    # La porte, elle, traverse les deux épaisseurs.
    if "windows" in features:
        ww = 3 if w >= 10 else 2
        wh = 3 if wall_h >= 9 else 2
        sy = base_h + max(2, wall_h // 3)
        if sy + wh >= wall_top:
            sy = wall_top - wh - 1
        openings: list[tuple[int, int, int, int, str]] = []
        front_positions = [x0 + 2, x1 - ww - 1]
        for wx in front_positions:
            if wx < x0 + 1 or wx + ww > x1:
                continue
            if "door" in features and not (wx + ww <= door_x or wx >= door_x + door_w):
                # La fenêtre arrière reste possible ; on évite seulement la
                # chevauchement avec la porte sur la face avant.
                openings.append((wx, sy, ww, wh, "back"))
            else:
                openings.append((wx, sy, ww, wh, "front"))
                openings.append((wx, sy, ww, wh, "back"))
        for wz in (z0 + 2, z1 - ww - 1):
            if z0 + 1 <= wz and wz + ww <= z1:
                openings.append((wz, sy, ww, wh, "left"))
                openings.append((wz, sy, ww, wh, "right"))
        seen = set()
        for a, sy0, ww0, wh0, side in openings:
            key = (a, sy0, ww0, wh0, side)
            if key in seen:
                continue
            seen.add(key)
            if side in {"front", "back"}:
                wz = z0 if side == "front" else z1
                g.erase(a, sy0, wz, ww0, wh0, 1)
                pane_z = z0 + 1 if side == "front" else z1 - 1
                g.paint_box(a, sy0, pane_z, ww0, wh0, 1, pal["glass"])
                g.paint_box(a - 1, sy0 - 1, wz, ww0 + 2, 1, 1, pal["glass"])
                g.paint_box(a - 1, sy0 + wh0, wz, ww0 + 2, 1, 1, pal["frame"])
                for xx in (a - 1, a + ww0):
                    g.paint_box(xx, sy0, wz, 1, wh0, 1, pal["frame"])
            else:
                wx = x0 if side == "left" else x1
                g.erase(wx, sy0, a, 1, wh0, ww0)
                pane_x = x0 + 1 if side == "left" else x1 - 1
                g.paint_box(pane_x, sy0, a, 1, wh0, ww0, pal["glass"])
                g.paint_box(wx, sy0 - 1, a - 1, 1, 1, ww0 + 2, pal["glass"])
                g.paint_box(wx, sy0 + wh0, a - 1, 1, 1, ww0 + 2, pal["frame"])
                for zz in (a - 1, a + ww0):
                    g.paint_box(wx, sy0, zz, 1, wh0, 1, pal["frame"])

    # Colombages et bandeaux sont des peintures de parois existantes.
    for x, z in ((x0, z0), (x1, z0), (x0, z1), (x1, z1)):
        g.paint_box(x, base_h, z, 1, wall_h, 1, pal["trim"])
    # Pas de bandeau horizontal d'une plaque sur toute la façade : sur une
    # paroi creuse il fragmente le cours porteur et peut créer un joint de
    # basculement artificiel.  Les poteaux d'angle suffisent au colombage.

    if roof_on:
        # Deux pans en escalier, chacun de 3 studs de profondeur.  Le recul de
        # 2 studs laisse une rangée de recouvrement vertical avec la marche
        # précédente : les pans sont portés, pas suspendus dans le vide.
        for step in range(steps):
            y = wall_top + 3 * step
            left = z0 + 2 * step
            right = z1 - 2 * step
            left_end = min(left + 2, z1)
            right_start = max(right - 2, z0)
            if left > right:
                break
            g.box(x0, y, left, w, 3, left_end - left + 1, pal["roof"])
            g.box(x0, y, right_start, w, 3, right - right_start + 1, pal["roof"])
        ridge_z = (z0 + z1) // 2
        g.box(x0, ridge_y, ridge_z, w, 1, 1, pal["trim"])
        # Les rives sont peintes, sans remplir les pignons ni l'intérieur.
        for step in range(steps):
            y = wall_top + 3 * step
            g.paint_box(x0, y, z0, 1, 3, d, pal["trim"])
            g.paint_box(x1, y, z0, 1, 3, d, pal["trim"])

    if chimney_on:
        # Cheminée creuse 3×3 (ou 2×2 sur les très petits gabarits), portée par
        # le socle et traversant le toit.  Son conduit reste ouvert au sommet.
        cw = 3 if w >= 8 and d >= 8 else 2
        cx = x1 - cw - 1
        cz = z1 - cw - 1
        # Retirer aussi les cellules de toit qui traverseraient le conduit ;
        # sinon elles deviendraient des îlots dans la cheminée creuse.
        if cw > 2:
            g.erase(cx + 1, base_h, cz + 1, cw - 2, H - base_h, cw - 2)
        for y in range(base_h, H):
            for x in range(cx, cx + cw):
                for z in range(cz, cz + cw):
                    if min(x - cx, cx + cw - 1 - x,
                           z - cz, cz + cw - 1 - z) >= 1:
                        continue
                    # Conserver la couleur du toit aux intersections : une
                    # rangée de même couleur peut alors enjamber le débord
                    # jusqu'à l'appui.  La cheminée reprend au-dessus.
                    if roof_on and y >= wall_top and (x, y, z) in g.cells:
                        continue
                    g.add(x, y, z, pal["chimney"])
        _paint_ring(g, cx, cz, cx + cw - 1, cz + cw - 1, H - 1, pal["frame"])

    if "path" in features:
        path_x = max(0, min(door_x, W - door_w))
        g.paint_box(path_x, base_h - 1, 0, door_w, 1, z0 + 1, pal["path"])
        for z in range(0, z0 + 1, 2):
            g.paint_box(path_x, base_h - 1, z, door_w, 1, 1, pal["trim"])

    if "vegetation" in features:
        # Deux buissons bas, choisis parmi des emplacements fixes par un PRNG
        # local dont la graine est précisément celle enregistrée dans metadata.
        rng = random.Random(seed)  # noqa: S311 - PRNG local enregistré, pas cryptographique
        candidates = [(0, 0), (W - 2, 0), (0, D - 2), (W - 2, D - 2)]
        candidates = [(x, z) for x, z in candidates
                      if x >= 0 and z >= 0 and x + 1 < W and z + 1 < D
                      and (x + 1 < x0 or x > x1 or z + 1 < z0 or z > z1)]
        rng.shuffle(candidates)
        for x, z in candidates[:2]:
            h = 2 + rng.randrange(2)
            g.box(x, base_h, z, 2, h, 2, pal["vegetation"])
            g.paint_box(x, base_h + h - 1, z, 2, 1, 2, pal["accent"])
    return g


def _castle(parameters: dict[str, int], pal: dict[str, str],
            features: set[str], seed: int) -> VoxelGrid:
    W, H, D = (parameters[k] for k in _DIMENSION_NAMES)
    if W < 12 or D < 12 or H < 20:
        raise _error("castle exige width/depth >= 12 et height >= 20")
    base_h = 3
    # Les grands anneaux d'un stud sont suffisants et plus économes ; les
    # petits gabarits utilisent deux studs pour porter les linteaux.
    wall_thickness = 1 if min(W, D) >= 24 and H >= 36 else 2
    g = VoxelGrid()
    g.box(0, 0, 0, W, base_h, D, pal["base"])
    g.paint_box(0, base_h - 1, 0, W, 1, D, pal["floor"])
    margin = max(1, min(4, W // 8, D // 8))
    x0, z0 = margin, margin
    x1, z1 = W - margin - 1, D - margin - 1
    span_x, span_z = x1 - x0 + 1, z1 - z0 + 1
    if span_x < 7 or span_z < 7:
        raise _error("castle: enceinte trop petite")
    wall_top = min(base_h + max(5, H // 4), H - 6)
    if wall_top - base_h < 4:
        raise _error("castle: height trop petite pour l'enceinte")
    _ring(g, x0, z0, x1, z1, base_h, wall_top, pal["wall"],
          thickness=wall_thickness)
    _paint_ring(g, x0, z0, x1, z1, base_h, pal["trim"])
    _paint_ring(g, x0, z0, x1, z1, wall_top - 1, pal["trim"])

    gate_w = 5 if span_x >= 15 else 3
    gate_x = (W - gate_w) // 2
    gate_h = min(8, wall_top - base_h - 2)
    if "gate" in features:
        g.erase(gate_x, base_h, z0, gate_w, gate_h, wall_thickness)
        for x in (gate_x - 1, gate_x + gate_w):
            g.paint_box(x, base_h, z0, 1, gate_h + 1, 1, pal["frame"])
        g.paint_box(gate_x - 1, base_h + gate_h, z0,
                    gate_w + 2, 1, 1, pal["frame"])
        # Le tablier est une peinture du socle, pas une pièce flottante.
        g.paint_box(gate_x, base_h - 1, 0, gate_w, 1, z0 + 1, pal["door"])
        g.paint_box(gate_x, base_h - 1, 0, gate_w, 1, 1, pal["frame"])

    if "arrow_slits" in features:
        slit_y = base_h + max(3, (wall_top - base_h) // 2)
        slit_h = min(4, wall_top - slit_y - 1)
        if slit_h >= 2:
            for x in range(x0 + 3, x1 - 2, 5):
                for z in (z0, z1):
                    if "gate" in features and z == z0 and gate_x - 1 <= x <= gate_x + gate_w:
                        continue
                    g.erase(x, slit_y, z, 1, slit_h, 1)
                    g.paint_box(x - 1, slit_y - 1, z, 3, 1, 1, pal["frame"])
                    g.paint_box(x - 1, slit_y + slit_h, z, 3, 1, 1, pal["frame"])
            for z in range(z0 + 3, z1 - 2, 5):
                for x in (x0, x1):
                    g.erase(x, slit_y, z, 1, slit_h, 1)
                    g.paint_box(x, slit_y - 1, z - 1, 1, 1, 3, pal["frame"])
                    g.paint_box(x, slit_y + slit_h, z - 1, 1, 1, 3, pal["frame"])

    # Tours carrées creuses aux quatre angles.  Leur fût chevauche l'enceinte ;
    # les merlons reposent directement sur l'anneau sommital.
    tower_size = max(3, min(7, min(W, D) // 6))
    tower_merlon_y = H - 3
    tower_ranges = [
        (x0, z0), (x1 - tower_size + 1, z0),
        (x0, z1 - tower_size + 1), (x1 - tower_size + 1, z1 - tower_size + 1),
    ]
    for tx, tz in tower_ranges:
        _ring(g, tx, tz, tx + tower_size - 1, tz + tower_size - 1,
              base_h, tower_merlon_y, pal["wall"], thickness=wall_thickness)
        _paint_ring(g, tx, tz, tx + tower_size - 1, tz + tower_size - 1,
                    base_h, pal["trim"])
        # Ouvertures étroites sur les deux faces extérieures de chaque tour.
        slit_y = base_h + max(4, (tower_merlon_y - base_h) // 2)
        slit_h = min(4, tower_merlon_y - slit_y - 1)
        if "arrow_slits" in features and slit_h >= 2:
            g.erase(tx + tower_size // 2, slit_y, tz, 1, slit_h, 1)
            g.erase(tx + tower_size // 2, slit_y, tz + tower_size - 1, 1, slit_h, 1)
            g.erase(tx, slit_y, tz + tower_size // 2, 1, slit_h, 1)
            g.erase(tx + tower_size - 1, slit_y, tz + tower_size // 2, 1, slit_h, 1)
        if "crenellations" in features:
            for i in range(0, tower_size, 2):
                for x, z in ((tx + i, tz), (tx + i, tz + tower_size - 1),
                             (tx, tz + i), (tx + tower_size - 1, tz + i)):
                    g.box(x, tower_merlon_y, z, 1, 3, 1, pal["wall"])

    if "crenellations" in features:
        for x in range(x0, x1 + 1, 2):
            for z in (z0, z1):
                g.box(x, wall_top, z, 1, 3, 1, pal["wall"])
        for z in range(z0 + 1, z1, 2):
            for x in (x0, x1):
                g.box(x, wall_top, z, 1, 3, 1, pal["wall"])

    if "keep" in features:
        keep_size = max(3, min(9, min(span_x, span_z) - 4))
        kx, kz = (W - keep_size) // 2, (D - keep_size) // 2
        keep_merlon_y = max(wall_top + 4, H - 9)
        keep_merlon_y = min(keep_merlon_y, H - 4)
        _ring(g, kx, kz, kx + keep_size - 1, kz + keep_size - 1,
              base_h, keep_merlon_y, pal["wall"], thickness=wall_thickness)
        # Plancher bas du donjon, porté par le socle ; la cour au-dessus reste
        # vide et le donjon n'est pas un bloc plein.
        g.box(kx + 1, base_h, kz + 1, keep_size - 2, 1, keep_size - 2, pal["floor"])
        _paint_ring(g, kx, kz, kx + keep_size - 1, kz + keep_size - 1,
                    base_h, pal["trim"])
        keep_door_w = 3 if keep_size >= 5 else 1
        keep_door_x = kx + (keep_size - keep_door_w) // 2
        keep_door_h = min(6, keep_merlon_y - base_h - 2)
        g.erase(keep_door_x, base_h, kz, keep_door_w, keep_door_h, wall_thickness)
        g.paint_box(keep_door_x - 1, base_h + keep_door_h, kz,
                    keep_door_w + 2, 1, 1, pal["frame"])
        # Fenêtres du donjon sur les quatre faces, avec meneaux peints.
        win_y = base_h + max(5, (keep_merlon_y - base_h) // 2)
        win_h = min(4, keep_merlon_y - win_y - 1)
        if win_h >= 2:
            for off in (1, keep_size - 3):
                if off < 0 or off + 1 >= keep_size:
                    continue
                for z in (kz, kz + keep_size - 1):
                    g.erase(kx + off, win_y, z, 2, win_h, 1)
                    g.paint_box(kx + off - 1, win_y + win_h, z, 4, 1, 1, pal["frame"])
                for x in (kx, kx + keep_size - 1):
                    g.erase(x, win_y, kz + off, 1, win_h, 2)
                    g.paint_box(x, win_y + win_h, kz + off - 1, 1, 1, 4, pal["frame"])
        if "crenellations" in features:
            for i in range(0, keep_size, 2):
                for x, z in ((kx + i, kz), (kx + i, kz + keep_size - 1),
                             (kx, kz + i), (kx + keep_size - 1, kz + i)):
                    g.box(x, keep_merlon_y, z, 1, 3, 1, pal["wall"])
        if "banners" in features:
            # Bannières peintes sur la paroi ; aucun tenon SNOT n'est inventé.
            bx = kx + keep_size // 2
            g.paint_box(bx, base_h + 3, kz, 1, min(5, keep_merlon_y - base_h - 3),
                        1, pal["banner"])
            g.paint_box(bx, base_h + 4, kz, 1, 1, 1, pal["accent"])
            # Le mât est posé sur un merlon/anneau existant et reste dans la grille.
            g.box(kx, keep_merlon_y, kz, 1, H - keep_merlon_y, 1, pal["trim"])

    if "well" in features:
        # Puits bas dans un angle de la cour, anneau posé sur le socle.
        wx, wz = x0 + 2, z1 - 4
        if wx + 2 < x1 and wz >= z0 + 1:
            _ring(g, wx, wz, wx + 2, wz + 2, base_h, base_h + 3, pal["trim"])
            g.paint_box(wx + 1, base_h - 1, wz + 1, 1, 1, 1, pal["glass"])

    # Le damier est peint sur le socle et ne remplit jamais la cour en hauteur.
    for x in range(x0 + 1, x1, 3):
        for z in range(z0 + 1, z1, 3):
            if (x + z) % 2 == 0:
                g.paint_box(x, base_h - 1, z, 1, 1, 1, pal["wall"])
    return g


def _rocket(parameters: dict[str, int], pal: dict[str, str],
            features: set[str], seed: int) -> VoxelGrid:
    W, H, D = (parameters[k] for k in _DIMENSION_NAMES)
    if W < 5 or D < 5 or H < 12:
        raise _error("rocket exige width/depth >= 5 et height >= 12")
    cx, cz = (W - 1) / 2.0, (D - 1) / 2.0
    radius = max(1.25, min(W, D) * 0.32)
    # Socle structurel fin ; la colonne centrale ci-dessous relie les secteurs
    # de la coque sans transformer la base en pavé épais.
    base_h = 1
    nose_h = max(3, round((H - base_h) * 0.32)) if "nose" in features else 0
    body_top = H - nose_h
    if body_top - base_h < 5:
        raise _error("rocket: height trop petite pour le corps et le nez")
    hublot_y = base_h + max(3, (body_top - base_h) // 2)
    fin_h = min(7, max(3, body_top - base_h - 2))
    fin_len = max(1.0, min(4.0, min(W, D) * 0.18))
    fin_half = 1 if min(W, D) >= 7 else 0

    def dist(x: int, z: int) -> float:
        return math.hypot(x - cx, z - cz)

    def body_mask(x: int, z: int) -> bool:
        return dist(x, z) <= radius

    def shell_mask(x: int, z: int) -> bool:
        d = dist(x, z)
        return d <= radius and d > max(0.0, radius - 1.05)

    def fin_mask(x: int, z: int) -> bool:
        if "fins" not in features:
            return False
        dx, dz = abs(x - cx), abs(z - cz)
        d = dist(x, z)
        if d < max(0.0, radius - 1.0) or d > radius + fin_len:
            return False
        return ((dx >= radius - 1.0 and dz <= fin_half)
                or (dz >= radius - 1.0 and dx <= fin_half))

    g = VoxelGrid()
    # La base épouse l'union du disque et des ailerons : chaque cellule du sol
    # a une cellule au-dessus, évitant les îlots de fondation dans les coins.
    for x in range(W):
        for z in range(D):
            if body_mask(x, z) or fin_mask(x, z):
                for y in range(base_h):
                    g.add(x, y, z, pal["base"])
                g.add(x, base_h, z, pal["floor"] if body_mask(x, z) else pal["fin"])
    # Corps cylindrique creux et plancher bas.  Le plancher bas est porté par
    # la base ; les niveaux supérieurs sont des anneaux et non des disques pleins.
    for y in range(base_h, body_top):
        for x in range(W):
            for z in range(D):
                if shell_mask(x, z):
                    g.add(x, y, z, pal["body"])
    # Ossature minimale permanente : la colonne centrale relie les secteurs de
    # coque et la base.  La feature ``internal`` ne retire que les anneaux de
    # plancher, jamais cet appui structurel.
    center_x, center_z = round(cx), round(cz)
    g.box(center_x, base_h, center_z, 1, H - base_h, 1, pal["internal"])
    if "internal" in features:
        candidates = (base_h + 3, base_h + 6, base_h + 9, body_top - 3)
        levels = sorted({y for y in candidates
                         if base_h < y < body_top and abs(y - hublot_y) > 2})[:2]
        for y in levels:
            for x in range(W):
                for z in range(D):
                    d = dist(x, z)
                    if radius - 2.0 < d <= radius:
                        # L'anneau est géométrique ; reprendre la couleur de
                        # la coque évite de fragmenter chaque cours en 1×1.
                        g.add(x, y, z, pal["body"])
    if "fins" in features:
        for y in range(base_h + 1, base_h + fin_h + 1):
            for x in range(W):
                for z in range(D):
                    if fin_mask(x, z):
                        g.add(x, y, z, pal["fin"])
    if "nose" in features:
        # Nez en bandes de 3 plaques, à empreinte strictement décroissante.
        # La colonne centrale assure le raccord du tout petit sommet.
        bands = max(1, math.ceil(nose_h / 3))
        for y in range(body_top, H):
            band = min(bands - 1, (y - body_top) // 3)
            r = max(0.45, radius * (1.0 - band / bands))
            for x in range(W):
                for z in range(D):
                    d = dist(x, z)
                    if d <= r and (r <= 1.1 or d > max(0.0, r - 0.95)):
                        g.add(x, y, z, pal["nose"])
        g.box(round(cx), H - 1, round(cz), 1, 1, 1, pal["accent"])
    if "hublot" in features:
        # Hublot peint dans l'épaisseur de la coque, avec un encadrement noir ;
        # il ne remplit pas le volume intérieur.
        hy = hublot_y
        hz = round(cz - radius)
        for y in range(max(base_h, hy - 1), min(body_top, hy + 2)):
            for x in range(W):
                for z in range(D):
                    if shell_mask(x, z) and abs(x - cx) <= 1.25 and abs(z - hz) <= 1.25:
                        g.cells[(x, y, z)] = pal["glass"]
        for y in range(max(base_h, hy - 2), min(body_top, hy + 3)):
            for x in range(W):
                for z in range(D):
                    if (shell_mask(x, z) and abs(x - cx) <= 2.0
                            and abs(z - hz) <= 2.0
                            and (abs(x - cx) > 1.25 or abs(z - hz) > 1.25
                                 or y < hy - 1 or y >= hy + 2)):
                        g.cells[(x, y, z)] = pal["frame"]
    # La graine est enregistrée par make_design ; cette ossature ne tire aucun
    # aléa supplémentaire qui pourrait fragiliser les raccords de coque.
    return g


def _train(parameters: dict[str, int], pal: dict[str, str],
           features: list[str], seed: int) -> VoxelGrid:
    """Locomotive à enveloppe fixe, avec options géométriques explicites."""
    del seed  # la géométrie est déterministe ; la graine reste dans metadata
    defaults = _DEFAULT_DIMENSIONS["train"]
    if parameters != defaults:
        raise _error(
            f"train expose une enveloppe maximale fixe {defaults}, pas des "
            f"dimensions ajustables ; paramètres reçus {parameters}"
        )
    optional = set(features) & _OPTIONAL_FEATURES["train"]
    return shapes.train(
        body=pal["body"], trim=pal["trim"], glass=pal["glass"],
        wheel=pal["wheel"], face=pal["face"], wagon=pal["wagon"],
        track=pal["track"], features=tuple(sorted(optional)),
    )


def _legacy(category: str, parameters: dict[str, int], pal: dict[str, str],
            features: list[str], seed: int) -> VoxelGrid:
    """Adapte les anciennes formes sans leur faire perdre leur identité.

    Les anciennes fonctions n'exposent pas toutes les trois dimensions.  Pour
    ne pas prétendre à un paramétrage qu'elles n'ont pas, une dimension non
    fournie utilise leur défaut ; une dimension différente est refusée avec un
    message explicite plutôt que d'être silencieusement ignorée.
    """
    del features, seed  # recorded by make_design; legacy shapes have no seed input
    defaults = _DEFAULT_DIMENSIONS[category]
    requested = {k: parameters[k] for k in _DIMENSION_NAMES}
    if category == "brick":
        if requested["height"] != defaults["height"]:
            raise _error("brick legacy a une hauteur fixe de 3 plaques")
        grid = shapes.brick(width=requested["width"], depth=requested["depth"])
        if pal["body"] != RED:
            for cell in grid.cells:
                grid.cells[cell] = pal["body"]
        return grid
    if category == "tree":
        if requested["width"] != requested["depth"]:
            raise _error("tree legacy exige width == depth")
        # foliage_r est le seul réglage de largeur de l'ancienne fonction.
        radius = max(1.0, (requested["width"] - 1) / 2.0)
        trunk_h = max(1, requested["height"] - int(radius) * 2)
        grid = shapes.tree(trunk_h=trunk_h, foliage_r=radius)
        defaults_pal = _DEFAULT_PALETTES["tree"]
        for cell, color in list(grid.cells.items()):
            if color == BROWN and pal["trunk"] != defaults_pal["trunk"]:
                grid.cells[cell] = pal["trunk"]
            elif color in {DARKGREEN, GREEN} and pal["foliage"] != defaults_pal["foliage"]:
                grid.cells[cell] = pal["foliage"]
        return grid
    if category == "diorama":
        if requested["width"] != requested["depth"]:
            raise _error("diorama legacy exige width == depth")
        if requested["height"] != defaults["height"]:
            raise _error("diorama legacy ne permet pas de régler height")
        return shapes.diorama(size=requested["width"])
    if any(requested[k] != defaults[k] for k in _DIMENSION_NAMES):
        raise _error(f"{category} legacy a des dimensions fixes {defaults}")
    if category == "car":
        return shapes.car(body=pal["body"], glass=pal["glass"])
    if category == "spaceship":
        return shapes.spaceship(body=pal["body"], wing=pal["wing"],
                                canopy=pal["canopy"], accent=pal["accent"])
    if category == "duck":
        return shapes.duck(body=pal["body"], beak=pal["beak"])
    raise _error(f"catégorie legacy inconnue: {category}")


def make_design(category: str, *, width: int | None = None,
                height: int | None = None, depth: int | None = None,
                palette: Mapping[str, Any] | None = None,
                features: Iterable[str] | str | None = (), seed: int = 0
                ) -> tuple[VoxelGrid, dict[str, Any]]:
    """Construit un gabarit et ses métadonnées reproductibles.

    Les catégories pilotes sont ``house``, ``castle`` et ``rocket``.  Les
    catégories ``car``, ``tree``, ``spaceship``, ``diorama``, ``brick`` et
    ``duck`` délèguent aux formes historiques et portent ``legacy-v2``.
    ``train`` a une enveloppe fixe, une cheminée structurelle et des options
    ``face``, ``wagon`` et ``track`` ; sa version de gabarit est ``train-v2``.
    """
    if not isinstance(category, str) or category not in DESIGN_CATEGORIES:
        raise _error(f"catégorie inconnue {category!r}; disponibles: "
                     f"{', '.join(sorted(DESIGN_CATEGORIES))}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise _error("seed doit être un entier")
    if not 0 <= seed <= 0xFFFFFFFF:
        raise _error("seed doit être entre 0 et 4294967295")
    parameters = _dimensions(category, width, height, depth)
    pal = _palette(category, palette)
    feature_list = _feature_names(category, features)
    feature_set = set(feature_list)
    if category == "house":
        grid = _house(parameters, pal, feature_set, seed)
    elif category == "castle":
        grid = _castle(parameters, pal, feature_set, seed)
    elif category == "rocket":
        grid = _rocket(parameters, pal, feature_set, seed)
    elif category == "train":
        grid = _train(parameters, pal, feature_list, seed)
    else:
        grid = _legacy(category, parameters, pal, feature_list, seed)
    grid = _check_grid(grid, category, parameters)
    if category in _PILOTS or category == "train":
        _validate_pilot(grid, category, parameters, pal, feature_list, seed)
    metadata: dict[str, Any] = {
        "category": category,
        "template_version": (
            PILOT_VERSION if category in _PILOTS
            else TRAIN_VERSION if category == "train" else LEGACY_VERSION
        ),
        "seed": seed,
        "parameters": dict(parameters),
        "features": feature_list,
        "palette": dict(pal),
        "bounds": {"size": tuple(grid.size()), "voxels": grid.count()},
    }
    if category == "train":
        metadata["feature_notes"] = {
            "track": "rails peints sur le châssis, pas de rails séparés",
            "face": "détails peints sur la chaudière, pas un personnage complet",
            "wagon": "plancher et parois ouverts avec attelage ; cargaison et personnages non déduits",
            "envelope": "enveloppe maximale avec wagon ; la locomotive seule est plus compacte",
            "parameters": "catalogue = enveloppe maximale ; bounds.size = variante réelle",
            "tile_cap": "la finition peut ajouter une plaque ; max_height est mesuré sur le modèle compilé",
        }
    return grid, metadata


__all__ = ["DESIGN_CATEGORIES", "make_design"]
