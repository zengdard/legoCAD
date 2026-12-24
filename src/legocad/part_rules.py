#!/usr/bin/env python3
"""Règles de pièces partagées : hauteurs de construction et exceptions.

Source unique pour les tables que `ldraw_model.py`, `studs.py` et
`brickify.py` dupliquaient chacune de leur côté :

  - unités LDraw et hauteur nominale par famille (`NOMINAL_H`) ;
  - hauteurs de construction qui dérogent à la famille
    (`PART_LEVEL_OVERRIDES`) et pièces dont l'origine LDraw est en bas
    (`BOTTOM_ORIGIN_PARTS`) ;
  - dessus sans tenons (`has_top_studs`) ;
  - correspondance tuile → plaque de même empreinte (`TILE_TO_PLATE`,
    historiquement copiée dans `slopes.py` et `brickify.py`).

Honnêteté sur les sources : ces règles NE sont PAS dérivées de l'analyse
géométrique des fichiers .dat LDraw. Elles viennent du catalogue curé
(`pieces_catalog.json`, champ ``levels`` quand il est présent) et
d'exceptions maintenues à la main dans ce module, validées par les tests
(`tests/test_core_regressions.py`). Le parsing des .dat
(`tools/build_catalog.py`) décrit les pièces hors catalogue ; il ne
déduit pas leur hauteur de construction. Ne pas prétendre le contraire.
"""
from __future__ import annotations

# --------------------------------------------------------------------------- #
# Unités LDraw (ré-exportées par ldraw_model pour compatibilité)
# --------------------------------------------------------------------------- #
STUD = 20          # LDU par stud
BRICK_H = 24       # LDU par brique
PLATE_H = 8        # LDU par plaque
LDU_PER_LEVEL = PLATE_H            # l'axe vertical est gradué en plaques
LEVEL_BRICK = BRICK_H // PLATE_H   # 3 niveaux-plaques par brique

# Hauteur nominale en LDU par famille : le bbox réel inclut le stud
# supérieur (+4 LDU), on utilise donc la hauteur de construction normalisée.
NOMINAL_H = {"brick": 24, "round": 24, "slope": 24, "cylinder": 24,
             "technic": 24, "other": 24,
             "cone": 48, "plate": 8, "tile": 8, "baseplate": 8}

# Quelques pièces dont la hauteur réelle diffère de la famille LDraw
# (les « cheese slopes » 2/3 de brique font 2 plaques, pas 3 ; les pièces
# rondes 1x1 de finition font 1 plaque).
PART_LEVEL_OVERRIDES = {
    "54200": 2, "85984": 2, "15068": 2,
    "6141": 1, "98138": 1, "4073": 1,
    # Hauteurs de construction mesurées sur les fichiers épinglés : 6233 fait
    # 48 LDU hors tenon (6 plaques), 98100 fait 24 LDU (3 plaques).
    "6233": 6, "98100": 3,
}

# Pièces modélisées avec l'origine en **bas** (y local de -h à 0) et non en
# haut comme les briques : les cheese slopes. Sans correction, elles flottent
# d'une plaque au-dessus du support.
BOTTOM_ORIGIN_PARTS = frozenset({"54200", "85984", "15068"})

# Pièces dont le dessus n'a pas de tenons : rien ne peut s'y fixer.
NO_TOP_STUDS_WORDS = ("tile", "smooth", "printed tile", "grille")


def has_top_studs(part: dict) -> bool:
    """Vrai si la pièce possède des tenons sur sa face supérieure."""
    desc = str(part.get("desc", "")).lower()
    kind = str(part.get("kind", "")).lower()
    if kind == "tile":
        return False
    if any(word in desc for word in NO_TOP_STUDS_WORDS):
        # « Tile 1 x 2 » n'a pas de tenons ; « Brick with studs on side »
        # en a sur le côté mais pas forcément dessus : on reste prudent.
        return False
    return True


def part_levels(part: dict) -> int:
    """Hauteur de construction d'une pièce, en plaques (1 brique = 3).

    Le champ ``levels`` de la fiche unifiée prime (il porte déjà les
    exceptions de `PART_LEVEL_OVERRIDES`, injectées par
    `ldraw_model._part_data`) ; à défaut on retombe sur la hauteur
    nominale de la famille.
    """
    if part.get("levels"):
        return int(part["levels"])
    return max(1, NOMINAL_H.get(part.get("kind", ""), 24) // LDU_PER_LEVEL)


# Tuile -> plaque de même empreinte (une pente ou un stud exposé a besoin
# de tenons dessous). Table unique : brickify.py l'importe ici.
TILE_TO_PLATE = {
    "3070b": "3024", "3069b": "3023", "63864": "3623", "2431": "3710",
    "6636": "3666", "3068b": "3022", "26603": "3021", "87079": "3020",
}
