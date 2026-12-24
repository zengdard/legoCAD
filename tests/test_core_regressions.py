#!/usr/bin/env python3
"""Tests de non-régression transverse (branche production-hardening).

Contrats couverts :
  - tools/part_rules.py : source unique des hauteurs/exceptions, alias
    historiques de ldraw_model/studs/brickify pointant dessus ;
  - LDrawModel : index de doublons en O(1) + reindex() public reconstruisant
    _occupied et cet index après mutation directe de .bricks ;
  - voxel.py : catalogue couleurs et table RGB parsés une seule fois ;
  - studs.py : reachable par adjacence construite une fois (mêmes résultats) ;
  - quality.py : disponibilité non vérifiée = None + poids renormalisés,
    grade F si invalide, build_ok refuse islands=0 avec pièces>0, règle
    arbitraire 395<=pieces<=405 supprimée.

Lancer : uv run --no-project --with pytest --with pillow \
             python -m pytest tests/test_core_regressions.py -q
"""
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))

import brickify                      # noqa: E402
import ldraw_model                   # noqa: E402
import part_rules                    # noqa: E402
import quality                       # noqa: E402
import studs                         # noqa: E402
import voxel                         # noqa: E402
from ldraw_model import LDrawModel   # noqa: E402


# --- part_rules : source unique --------------------------------------- #

def test_ldraw_model_alias_pointent_sur_part_rules():
    assert ldraw_model._NOMINAL_H is part_rules.NOMINAL_H
    assert ldraw_model._PART_LEVELS is part_rules.PART_LEVEL_OVERRIDES
    assert ldraw_model._BOTTOM_ORIGIN is part_rules.BOTTOM_ORIGIN_PARTS
    assert ldraw_model.part_levels is part_rules.part_levels
    assert ldraw_model.LDU_PER_LEVEL == part_rules.LDU_PER_LEVEL == 8
    assert ldraw_model.LEVEL_BRICK == part_rules.LEVEL_BRICK == 3
    assert ldraw_model.STUD == part_rules.STUD == 20


def test_studs_et_brickify_utilisent_part_rules():
    assert studs.has_top_studs is part_rules.has_top_studs
    assert studs.part_levels is part_rules.part_levels
    assert brickify.part_levels is part_rules.part_levels
    assert brickify._TILE_TO_PLATE is part_rules.TILE_TO_PLATE


def test_part_rules_hauteurs_et_exceptions():
    # cheese slopes : 2 plaques au lieu de 3, origine en bas
    assert part_rules.PART_LEVEL_OVERRIDES["54200"] == 2
    assert part_rules.PART_LEVEL_OVERRIDES["85984"] == 2
    assert part_rules.PART_LEVEL_OVERRIDES["15068"] == 2
    assert {"54200", "85984", "15068"} <= set(part_rules.BOTTOM_ORIGIN_PARTS)
    # part_levels : champ levels de la fiche unifiée puis famille nominale
    assert part_rules.part_levels({"kind": "brick", "levels": 2}) == 2
    assert part_rules.part_levels({"kind": "brick"}) == 3
    assert part_rules.part_levels({"kind": "plate"}) == 1
    assert part_rules.part_levels({"kind": "tile"}) == 1
    assert part_rules.part_levels({"kind": "cone"}) == 6
    assert part_rules.part_levels({"kind": "inconnu"}) == 3   # défaut 24 LDU


def test_part_rules_dessus_sans_studs():
    assert part_rules.has_top_studs({"kind": "brick", "desc": "Brick 2 x 4"})
    assert not part_rules.has_top_studs({"kind": "tile", "desc": "Tile 1 x 2"})
    assert not part_rules.has_top_studs({"kind": "plate", "desc": "Grille 1 x 2"})
    assert not part_rules.has_top_studs({"kind": "brick",
                                         "desc": "Brick with Smooth Top"})


# --- LDrawModel : index de doublons + reindex() ------------------------ #

def test_place_idempotent_via_index_doublons():
    m = LDrawModel("t")
    a = m.place("3001", 0, 0, 0, "4")
    m.place("3001", 4, 0, 0, "1")
    assert len(m.bricks) == 2
    # même pièce, mêmes coordonnées, même couleur : retournée, pas dupliquée
    assert m.place("3001", 0, 0, 0, "4") is a
    assert len(m.bricks) == 2
    assert m._dup_index[("3001", 0, 0, 0, 0, "4")] == 0
    assert m._dup_index[("3001", 4, 0, 0, 0, "1")] == 1


def test_remove_reconstruit_l_index_doublons():
    m = LDrawModel("t")
    m.place("3001", 0, 0, 0, "4")
    m.place("3001", 4, 0, 0, "1")
    m.remove(0)
    assert len(m.bricks) == 1
    assert m._dup_index == {("3001", 4, 0, 0, 0, "1"): 0}
    # l'ancienne position est de nouveau posable : plus de faux doublon
    m.place("3001", 0, 0, 0, "4")
    assert len(m.bricks) == 2


def test_reindex_apres_mutation_directe():
    """Contrat public : après une mutation directe de .bricks (suppression
    façon session_undo du serveur MCP), reindex() reconstruit _occupied ET
    l'index de doublons."""
    m = LDrawModel("t")
    m.place("3001", 0, 0, 0, "4")
    m.place("3001", 4, 0, 0, "1")
    m.bricks.pop(0)                  # mutation directe, sans remove()
    m.reindex()
    assert len(m.bricks) == 1
    assert len(m._occupied) == 24    # 4 x 2 studs x 3 plaques
    assert set(m._occupied.values()) == {0}
    assert m._dup_index == {("3001", 4, 0, 0, 0, "1"): 0}
    # la position libérée est de nouveau posable
    m.place("3001", 0, 0, 0, "4")
    assert len(m.bricks) == 2


def test_rebuild_occupied_reste_un_alias_de_reindex():
    m = LDrawModel("t")
    m.place("3001", 0, 0, 0, "4")
    m.bricks.clear()
    m._rebuild_occupied()            # alias historique toujours supporté
    assert m._occupied == {}
    assert m._dup_index == {}


def test_subset_a_un_index_coherent():
    m = LDrawModel("t")
    m.place("3001", 0, 0, 0, "4")
    m.place("3001", 4, 0, 0, "1")
    m.place("3001", 8, 0, 0, "2")
    sub = m.subset([0, 2])
    assert len(sub.bricks) == 2
    assert sub._dup_index[("3001", 0, 0, 0, 0, "4")] == 0
    assert sub._dup_index[("3001", 8, 0, 0, 0, "2")] == 1
    assert sub.place("3001", 8, 0, 0, "2") is sub.bricks[1]


# --- voxel : cache catalogue / RGB ------------------------------------- #

def test_voxel_cache_couleurs_parse_une_seule_fois():
    c1 = voxel._catalog_colors()
    c2 = voxel._catalog_colors()
    assert c1 is c2                       # même objet : pas de re-parse JSON
    t1 = voxel._color_rgb_table()
    assert voxel._color_rgb_table() is t1
    assert ("4", (0xC9, 0x1A, 0x09)) in t1   # rouge LDraw #C91A09


def test_nearest_color_utilise_le_cache_et_garde_la_table_explicite():
    assert voxel.nearest_color((200, 26, 9)) == "4"        # rouge
    assert voxel.nearest_color((255, 255, 255)) == "15"    # blanc
    custom = {"99": {"hex": "#FF0000"}}
    assert voxel.nearest_color((254, 0, 0), custom) == "99"


# --- studs : reachable par adjacence, mêmes résultats ------------------ #

def test_studs_reachable_adjacence_resultats_identiques():
    m = LDrawModel("chaine")
    for i in range(40):
        m.place("3005", 0, 0, i * 3, "4")
    m.place("3005", 10, 10, 9, "1")       # flottante
    m.place("3005", 20, 20, 9, "1")       # flottante
    rep = studs.report(m)
    assert rep["connections"] == 39
    assert rep["unsupported"] == [40, 41]
    assert rep["islands"] == 3
    assert 0 in rep["reachable"] and 39 in rep["reachable"]
    assert 40 not in rep["reachable"]


# --- quality : disponibilité None, poids renormalisés, porte dure ------ #

def _mini_model_and_report():
    m = LDrawModel("mini")
    m.place("3001", 0, 0, 0, "4")
    rep = {"pieces": 1, "coverage": 1.0, "islands": 1, "unsupported": [],
           "build_errors": [], "min_stability": 1.0, "build_steps": 1,
           "max_components": 1, "collisions": 0}
    return m, rep


def test_score_disponibilite_non_verifiee_none_et_poids_renormalises():
    m, rep = _mini_model_and_report()
    w = quality.WEIGHTS
    sc = quality.score(m, rep, {"mix_similarity": 0.0}, {"checked": False})
    assert sc["values"]["availability"] is None
    check = next(c for c in sc["checks"] if c["name"] == "Pièces disponibles")
    assert check["ok"] is None
    assert check["detail"] == "non vérifié"
    # poids renormalisés : la disponibilité est exclue, pas comptée à 1.0
    num = (1.0 * w["buildability"] + 1.0 * w["stability"]
           + 1.0 * w["coverage"] + 0.0 * w["realism"]
           + 0.6 * w["instructions"])
    assert sc["overall"] == round(num / (1.0 - w["availability"]), 3)
    assert "availability n/a" in quality.summary_line(sc)


def test_score_disponibilite_verifiee_compte_dans_le_score():
    m, rep = _mini_model_and_report()
    w = quality.WEIGHTS
    sc = quality.score(m, rep, {"mix_similarity": 0.0},
                       {"checked": True, "score": 0.5})
    assert sc["values"]["availability"] == 0.5
    check = next(c for c in sc["checks"] if c["name"] == "Pièces disponibles")
    assert check["ok"] is False
    assert check["detail"] == "50% observés dans le corpus"
    num = (1.0 * w["buildability"] + 1.0 * w["stability"]
           + 1.0 * w["coverage"] + 0.5 * w["availability"]
           + 0.0 * w["realism"] + 0.6 * w["instructions"])
    assert sc["overall"] == round(num, 3)     # poids totals = 1, pas de division
    assert "n/a" not in quality.summary_line(sc)


def test_grade_f_porte_dure_si_modele_invalide():
    m = LDrawModel("cassé")
    m.place("3001", 0, 0, 0, "4")
    m.place("3001", 0, 0, 12, "1")         # flottante
    rep = {"pieces": 2, "coverage": 1.0, "islands": 2, "unsupported": [1],
           "build_errors": [], "min_stability": 0.0, "build_steps": 1,
           "max_components": 1}
    # même avec disponibilité et réalisme parfaits, l'invalidité impose F
    sc = quality.score(m, rep, {"mix_similarity": 1.0},
                       {"checked": True, "score": 1.0})
    assert not sc["validity"]["valid"]
    assert sc["grade"] == "F"


def test_build_ok_refuse_zero_composant_avec_pieces():
    m = LDrawModel("incohérent")
    m.place("3001", 0, 0, 0, "4")
    rep = {"pieces": 1, "islands": 0, "coverage": 1.0, "min_stability": 1.0,
           "unsupported": [], "build_errors": []}
    val = quality.validity(m, rep)
    assert not val["valid"]
    assert val["buildable"] is False
    sc = quality.score(m, rep, {})
    assert sc["validity"]["buildable"] is False
    assert sc["grade"] == "F"


def test_regle_arbitraire_395_405_supprimee():
    """Un modèle de exactement 400 pièces ne doit plus déclencher de drapeau
    « plancher_de_pieces » (règle arbitraire supprimée)."""
    m = LDrawModel("plancher")
    for x in range(20):
        for z in range(20):
            m.place("3005", x, z, 0, "4")
    assert len(m.bricks) == 400
    flags = quality.design_flags(m, {"pieces": 400, "islands": 1})
    codes = {f["code"] for f in flags}
    assert "plancher_de_pieces" not in codes
