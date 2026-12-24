#!/usr/bin/env python3
"""Tests du pipeline v2 : volume → briques → nomenclature → notice.

Lancer : python3 -m pytest tests/ -q
"""
import sys
from pathlib import Path


PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))

import bom as bmod                      # noqa: E402
import brickify                         # noqa: E402
import instructions                     # noqa: E402
import preview_svg                      # noqa: E402
import quality                          # noqa: E402
import shapes                           # noqa: E402
import studs                            # noqa: E402
import voxel                            # noqa: E402


def _box(w=8, h=6, d=6, name="t"):
    return brickify.brickify(voxel.VoxelGrid().box(0, 0, 0, w, h, d, "4"),
                             name)


# --- volume → briques ------------------------------------------------- #

def test_boite_compile_sans_trou():
    model, rep = _box()
    assert rep["coverage"] == 1.0
    assert rep["gap_count"] == 0
    assert rep["islands"] == 1
    assert rep["min_stability"] >= 0.8
    assert rep["build_errors"] == []
    assert rep["pieces"] > 0


def test_chaque_piece_est_posee_sur_des_studs():
    model, _ = _box(10, 6, 8)
    rep = studs.report(model)
    assert rep["islands"] == 1
    assert rep["unsupported"] == []
    assert rep["connections"] > 0


def test_collision_impossible_dans_le_compile():
    """Le compilateur ne doit jamais produire deux pièces qui se chevauchent."""
    from ldraw_model import _NOMINAL_H, LDU_PER_LEVEL
    model, _ = _box(12, 9, 12)
    seen = set()
    for b in model.bricks:
        part = model.part(b["part_id"])
        sx, sz = model._footprint(part, b["rot"])
        h = max(1, _NOMINAL_H.get(part["kind"], 24) // LDU_PER_LEVEL)
        for x in range(b["x"], b["x"] + sx):
            for z in range(b["z"], b["z"] + sz):
                for y in range(b["y"], b["y"] + h):
                    key = (x, y, z)
                    assert key not in seen, f"collision en {key}"
                    seen.add(key)


def test_appareillage_decale_les_joints():
    """Deux cours de briques ne doivent pas être alignés (sinon le modèle
    se sépare en colonnes indépendantes)."""
    model, rep = brickify.brickify(
        voxel.VoxelGrid().box(0, 0, 0, 16, 6, 8, "4"), "t")
    assert rep["islands"] == 1
    y0 = {b["x"] for b in model.bricks if b["y"] == 0 and b["z"] == 0}
    y3 = {b["x"] for b in model.bricks if b["y"] == 3 and b["z"] == 0}
    assert y0 != y3


def test_volume_qui_s_elargit_reste_constructible():
    """Un escalier qui s'élargit d'un stud par niveau est constructible : la
    pièce du dessus enjambe le bord et repose sur la couche précédente."""
    g = voxel.VoxelGrid()
    g.box(0, 0, 0, 4, 3, 4, "4")
    g.box(0, 3, 0, 5, 3, 4, "4")
    g.box(0, 6, 0, 6, 3, 4, "4")
    model, rep = brickify.brickify(g, "elargi")
    # un débord d'un stud peut être perdu au coin (le compilateur refuse une
    # pièce sans appui) : on tolère une petite perte, mais pas un modèle cassé
    assert rep["coverage"] >= 0.9
    assert rep["islands"] == 1


def test_couleur_isolee_est_nettoyee():
    g = voxel.VoxelGrid().box(0, 0, 0, 6, 3, 6, "15")
    g.add(3, 2, 3, "0")            # un pixel noir isolé
    model, rep = brickify.brickify(g, "propre")
    assert rep["coverage"] == 1.0
    assert all(b["color"] == "15" for b in model.bricks)


def test_import_ldr_roundtrip(tmp_path):
    model, _ = _box(8, 6, 6)
    path = tmp_path / "m.ldr"
    model.save(path)
    grid = voxel.from_ldr(path)
    assert grid.count() > 0
    model2, rep = brickify.brickify(grid, "m2")
    assert rep["pieces"] > 0
    assert model2.bricks


def test_import_natif_conserve_les_pieces(tmp_path):
    import ldr_io
    model, _ = _box(8, 6, 6)
    path = tmp_path / "n.ldr"
    model.save(path)
    native, stats = ldr_io.load(path)
    assert stats["pieces"] == len(model.bricks)
    assert stats["collisions"] == 0
    assert stats["skipped_rotated"] == 0
    assert studs.report(native)["islands"] == 1


def test_validite_brickbench():
    model, rep = _box(8, 6, 6)
    val = quality.validity(model, rep)
    assert val["valid"] and val["components"] == 1
    assert val["collisions"] == 0 and val["stable"]


def test_degrade_contraintes_impossible():
    """Un volume vide ne doit pas planter le compilateur."""
    model, rep = brickify.brickify(voxel.VoxelGrid(), "vide")
    assert rep["status"] == "EMPTY"
    assert model.bricks == []


def test_pentes_sur_marche_de_trois_plaques():
    g = voxel.VoxelGrid().box(0, 0, 0, 4, 3, 4, "4")
    g.box(0, 3, 2, 4, 3, 2, "4")
    model, rep = brickify.brickify(g, "pente")
    slopes = {"3040b", "3039", "3037", "4286", "3298"}
    assert rep["slopes"] >= 1
    assert any(b["part_id"] in slopes for b in model.bricks)
    assert rep["coverage"] == 1.0 and rep["islands"] == 1


def test_mode_symmetry_x_preserve_la_grille_et_la_constructibilite():
    """Le mode optionnel ne sacrifie ni la couverture ni la validité."""
    grid = voxel.VoxelGrid()
    grid.box(0, 0, 0, 6, 2, 6, "71")
    grid.box(0, 2, 0, 6, 2, 3, "71")
    model, report = brickify.brickify(
        grid, "symmetry-mode",
        brickify.BrickifyOptions(preserve_symmetry_x=True),
    )
    compiled = voxel.from_model(model)
    assert compiled.cells == compiled.mirror_x().cells
    assert report["symmetry_x_requested"] is True
    assert report["coverage"] == 1.0
    assert report["gap_count"] == 0
    assert quality.validity(model, report)["valid"] is True


def test_tile_cap_lisse_le_dessus():
    model, rep = _box(8, 6, 6)
    tiles = {"3070b", "3069b", "63864", "2431", "6636", "3068b",
             "26603", "87079"}
    assert rep["coverage"] == 1.0
    assert any(b["part_id"] in tiles for b in model.bricks)
    assert model.tile_cap_cells
    assert rep["tile_cap_count"] == len(model.tile_cap_cells)


def test_fondation_4x4_2d():
    model, rep = _box(12, 6, 12)
    big = {"3031", "3035"}
    assert any(b["part_id"] in big for b in model.bricks)
    assert rep["islands"] == 1


def test_cheese_slope_sur_marche_de_deux_plaques():
    """Les pentes 2 plaques (31°) remplissent une marche de 2 plaques et
    leur origine LDraw est en bas (pas de flottement d'une plaque)."""
    g = voxel.VoxelGrid()
    g.box(0, 0, 0, 6, 2, 6, "71")
    g.box(0, 2, 0, 6, 2, 3, "71")
    model, rep = brickify.brickify(g, "marche")
    slopes = [b for b in model.bricks
              if b["part_id"] in ("54200", "85984", "15068")]
    assert rep["slopes"] >= 1
    assert slopes
    b = slopes[0]
    lines = [ln for ln in model.to_ldraw().splitlines()
             if f"{b['part_id']}.dat" in ln
             and abs(float(ln.split()[3]) + b["y"] * 8) < 0.01]
    # origine en bas : y LDraw = -niveau × 8 (pas -niveau×8 - 8)
    assert lines


def test_scene_deux_composants_stables():
    """Une scène BrickBench peut avoir 2 composants, chacun stable."""
    g = voxel.VoxelGrid()
    g.box(0, 0, 0, 6, 6, 6, "4")
    g.box(12, 0, 0, 3, 4, 3, "2")
    model, rep = brickify.brickify(
        g, "scene", brickify.BrickifyOptions(max_components=2))
    assert rep["islands"] == 2
    assert len(rep["components"]) == 2
    assert all(c["min_stability"] >= 0.8 for c in rep["components"])
    assert all(c["grounded"] for c in rep["components"])
    assert quality.validity(model, rep, max_components=2)["valid"]
    assert not quality.validity(model, rep)["valid"]


def test_studs_exposes_par_remplacement_de_tuiles():
    g = voxel.VoxelGrid().box(0, 0, 0, 12, 9, 10, "71")
    model, rep = brickify.brickify(
        g, "studs", brickify.BrickifyOptions(stud_rate=1.0))
    assert rep["stud_pieces"] > 0
    assert rep["coverage"] == 1.0
    assert rep["islands"] == 1
    assert rep["min_stability"] >= 0.9
    assert not any(model.part(b["part_id"]).get("kind") == "tile"
                   for b in model.bricks)


def test_plaque_de_base_32x32():
    model, rep = _box(32, 3, 32)
    assert any(b["part_id"] == "3811" for b in model.bricks)
    assert rep["coverage"] == 1.0
    assert rep["islands"] == 1


def test_pas_de_plaque_de_base_sur_empreinte_non_standard():
    model, rep = _box(33, 3, 31)
    assert not any(b["part_id"] in ("3811", "4186") for b in model.bricks)
    assert rep["coverage"] == 1.0
    assert rep["islands"] == 1


def test_debord_de_tour_couvert_par_un_corbeau():
    """Le parapet d'une tour ronde est plus large que le fût : ses cellules
    extérieures n'ont aucun appui vertical et doivent être couvertes par des
    pièces posées en travers (corbeaux), pas laissées vides."""
    g = voxel.VoxelGrid()
    shapes._castle_round_tower(g, 8, 8, 3.3, 0, 14, "71", "272", "72")
    model, rep = brickify.brickify(g, "tour")
    assert rep["coverage"] == 1.0
    assert rep["gap_count"] == 0
    assert rep["islands"] == 1


def test_1x1_isoles_deviennent_ronds():
    g = voxel.VoxelGrid().box(0, 0, 0, 3, 3, 1, "71")
    g.box(1, 3, 0, 1, 3, 1, "71")          # colonne 1x1 isolée
    model, rep = brickify.brickify(g, "merlon")
    assert rep["round_parts"] >= 2
    assert any(b["part_id"] in ("3062b", "6141", "98138")
               for b in model.bricks)
    assert rep["coverage"] == 1.0


def test_banniere_snot_tenue_par_un_tenon_lateral():
    """Un mur d'un stud reçoit une bannière 1x2 verticale, tenue par le
    tenon latéral d'une brique 4070 (aucun appui vertical)."""
    g = voxel.VoxelGrid().box(0, 0, 0, 8, 12, 1, "71")
    opts = brickify.BrickifyOptions(snot_banners=2, foundation=False)
    model, rep = brickify.brickify(g, "mur", opts)
    assert rep["snot_banners"] == 2
    assert len(model.extras) == 2
    assert sum(1 for b in model.bricks if b["part_id"] == "4070") == 2
    assert model.parts_summary().get("3023", 0) == 2
    ldr = model.to_ldraw()
    assert "3023.dat" in ldr
    # la plaque a une matrice complète (pas une simple rotation 0/90)
    extra_lines = [ln for ln in ldr.splitlines() if "3023.dat" in ln]
    assert extra_lines and extra_lines[0].split()[5] != "1"


def test_banniere_snot_est_dans_le_bom():
    import bom
    g = voxel.VoxelGrid().box(0, 0, 0, 8, 12, 1, "71")
    model, _ = brickify.brickify(
        g, "mur", brickify.BrickifyOptions(snot_banners=2, foundation=False))
    rows = bom.build(model)
    assert any(r.part_id == "3023" and r.count == 2 for r in rows)


def test_render_aplatit_les_etapes(tmp_path):
    import render
    model, _ = _box(6, 3, 6)
    ldr = tmp_path / "m.ldr"
    model.save(ldr)
    assert "0 STEP" in ldr.read_text().upper()
    flat = render._flatten(ldr, tmp_path / "preview.png")
    assert "0 STEP" not in flat.read_text().upper()
    assert flat.exists()


def test_familles_de_connecteurs():
    model, _ = _box(8, 6, 8)
    fam = studs.families(model)
    assert fam["counts"].get("stud", 0) == len(model.bricks)
    assert fam["non_stud"] == []


def test_snot_connexion_laterale(tmp_path):
    import snot
    scene = snot.demo()
    assert len(scene.items) == 4
    assert scene.connected()
    path = scene.save(tmp_path / "snot.ldr")
    text = path.read_text()
    assert "4070.dat" in text
    assert text.count("\n1 ") == 4


def test_profondeur_avec_masque(tmp_path):
    from PIL import Image
    import depth_to_voxel
    d = Image.new("L", (16, 16), 0)
    px = d.load()
    for y in range(16):
        for x in range(16):
            px[x, y] = 255 - (abs(x - 8) + abs(y - 8)) * 12
    dp = tmp_path / "d.png"; d.save(dp)
    m = Image.new("L", (16, 16), 0)
    mp = m.load()
    for y in range(4, 12):
        for x in range(4, 12):
            mp[x, y] = 255
    mk = tmp_path / "m.png"; m.save(mk)
    plain = depth_to_voxel.from_depth(dp, width=8, max_height=6)
    masked = depth_to_voxel.from_depth(dp, width=8, max_height=6, mask=mk)
    assert 0 < masked.count() < plain.count()


def test_profondeur_vers_relief(tmp_path):
    from PIL import Image
    import depth_to_voxel
    d = Image.new("L", (24, 18), 0)
    px = d.load()
    for y in range(18):
        for x in range(24):
            px[x, y] = 255 - (abs(x - 12) + abs(y - 9)) * 10
    dp = tmp_path / "d.png"
    d.save(dp)
    c = Image.new("RGB", (24, 18), (200, 30, 30))
    cp = tmp_path / "c.png"
    c.save(cp)
    g = depth_to_voxel.from_depth(dp, cp, width=16, max_height=8)
    assert g.count() > 0
    model, rep = brickify.brickify(g, "relief")
    assert rep["coverage"] == 1.0
    assert rep["islands"] == 1


# --- formes de démonstration ----------------------------------------- #

def test_formes_demo_constructibles():
    for name in ("house", "rocket", "car", "tree", "brick", "spaceship",
                 "duck", "castle", "diorama", "gingerbread"):
        model, rep = brickify.brickify(shapes.make(name), name)
        assert rep["coverage"] >= 0.99, (name, rep["coverage"])
        assert rep["islands"] == 1, name
        assert rep["min_stability"] >= 0.8, name
        assert rep["unsupported"] == [], name


def test_mosaique_image(tmp_path):
    from PIL import Image
    img = Image.new("RGB", (8, 8), "white")
    for x in range(2, 6):
        for y in range(2, 6):
            img.putpixel((x, y), (200, 20, 20))
    p = tmp_path / "img.png"
    img.save(p)
    g = shapes.mosaic(p, max_width=8)
    assert g.count() > 0
    assert "4" in g.color_counts()


# --- stabilité / connexions ------------------------------------------ #

def test_accolement_lateral_ne_cree_pas_de_connexion():
    from ldraw_model import LDrawModel
    m = LDrawModel("lateral")
    m.place("3001", 0, 0, 0, "4")
    m.place("3001", 4, 0, 0, "1")       # à côté, même niveau
    rep = studs.report(m)
    assert rep["islands"] == 2


def test_piece_sur_tile_n_est_pas_attachee():
    from ldraw_model import LDrawModel
    m = LDrawModel("tile")
    m.place("3001", 0, 0, 0, "4")       # brique
    m.place("3069b", 0, 0, 3, "15")     # tile 1x2 sur le dessus
    m.place("3001", 0, 0, 4, "1")       # brique sur la tile (pas de studs)
    rep = studs.report(m)
    assert 2 in rep["unsupported"]


# --- livrables ------------------------------------------------------- #

def test_bom_exporte_et_disponibilite(tmp_path):
    model, _ = _box(10, 6, 8)
    rows = bmod.build(model)
    assert rows and sum(r.count for r in rows) == len(model.bricks)
    csv = bmod.to_csv(rows)
    assert "part_id" in csv and "quantity" in csv
    xml, missing = bmod.to_bricklink_xml(rows)
    assert "<INVENTORY>" in xml and "<ITEM>" in xml
    avail = bmod.check_availability(rows)
    if avail.get("checked"):
        assert 0.0 <= avail["score"] <= 1.0
    files = bmod.export_all(model, tmp_path, "test")
    assert Path(files["csv"]).exists()
    assert Path(files["xml"]).exists()


def test_flags_anti_patterns_1x1():
    from ldraw_model import LDrawModel
    m = LDrawModel("tapis")
    for x in range(10):
        for z in range(5):
            m.place("3024", x, z, 0, "4")
    flags = quality.design_flags(m, {"pieces": 50, "islands": 1})
    codes = {f["code"] for f in flags}
    assert "type_dominant" in codes
    assert "trop_de_1x1" in codes


def test_pas_de_faux_positif_sur_une_forme_saine():
    model, rep = _box(10, 6, 8)
    flags = quality.design_flags(model, rep)
    assert not any(f["severity"] == "error" for f in flags)
    assert not any(f["code"] in ("trop_de_1x1", "trop_de_tuiles")
                   for f in flags)


def test_variete_de_pieces():
    model, rep = _box(10, 6, 8)
    var = quality.variety(model, rep)
    assert var["types"] >= 2
    assert 0.0 <= var["entropy"] <= 1.0
    assert 0.0 <= var["dominant_share"] <= 1.0


def test_score_qualite():
    model, rep = _box(10, 6, 8)
    bom_meta = {"mix_similarity": 0.5, "availability": {"checked": False}}
    sc = quality.score(model, rep, bom_meta)
    assert sc["overall"] > 0.8
    assert sc["grade"] in ("A", "B")
    assert all("ok" in c for c in sc["checks"])
    # disponibilité non vérifiée : None (pas 1.0), check ok=None avec
    # detail « non vérifié », poids renormalisés, summary_line gère None
    assert sc["values"]["availability"] is None
    check = next(c for c in sc["checks"] if c["name"] == "Pièces disponibles")
    assert check["ok"] is None
    assert check["detail"] == "non vérifié"
    assert "availability n/a" in quality.summary_line(sc)


def test_rapport_brickify_expose_les_compteurs_totaux():
    """Les clés historiques sont conservées ; les compteurs exacts
    accompagnent les échantillons bornés (build_errors, tipping_joints)."""
    model, rep = _box(8, 6, 6)
    assert rep["build_errors"] == []
    assert rep["build_error_count"] == 0
    assert isinstance(rep["tipping_joints"], list)
    assert rep["tipping_joint_count"] == 0
    model, rep = brickify.brickify(voxel.VoxelGrid(), "vide")
    assert rep["status"] == "EMPTY"
    assert rep["build_error_count"] == 0
    assert rep["tipping_joint_count"] == 0


def test_brickify_canonicalise_l_ordre_des_cellules():
    cells = {
        (0, 0, 0): "4", (1, 0, 0): "1", (2, 0, 0): "4",
        (0, 1, 0): "4", (1, 1, 0): "1", (2, 1, 0): "4",
        (0, 2, 0): "4", (1, 2, 0): "1", (2, 2, 0): "4",
        (0, 3, 0): "2",
    }
    first = voxel.VoxelGrid(dict(sorted(cells.items())))
    second = voxel.VoxelGrid(dict(reversed(list(cells.items()))))
    options = brickify.BrickifyOptions(clean_colors=3)
    model_first, report_first = brickify.brickify(first, "ordered", options)
    model_second, report_second = brickify.brickify(second, "ordered", options)
    assert model_first.bricks == model_second.bricks
    assert report_first == report_second


def test_mode_symmetry_ignore_un_nettoyage_qui_casserait_les_couleurs(monkeypatch):
    grid = voxel.VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})
    monkeypatch.setattr(
        voxel.VoxelGrid,
        "clean_colors",
        lambda self, *args, **kwargs: voxel.VoxelGrid({
            (0, 0, 0): "4", (1, 0, 0): "1",
        }),
    )
    model, report = brickify.brickify(
        grid, "clean-symmetry",
        brickify.BrickifyOptions(
            preserve_symmetry_x=True, tile_cap=False, slopes=False
        ),
    )
    assert report["symmetry_clean_skipped"] is True
    assert voxel.from_model(model).cells == grid.cells


def test_clean_colors_departage_les_egalites_sans_ordre_d_insertion():
    cells = {(0, 0, 0): "4", (1, 0, 0): "1", (-1, 0, 0): "2"}
    first = voxel.VoxelGrid(dict(sorted(cells.items())))
    second = voxel.VoxelGrid(dict(reversed(list(cells.items()))))
    cleaned_first = first.clean_colors(2, passes=1, preserve_colors=("1", "2"))
    cleaned_second = second.clean_colors(2, passes=1, preserve_colors=("1", "2"))
    assert cleaned_first.cells == cleaned_second.cells
    assert cleaned_first.cells[(0, 0, 0)] == "2"


def test_pente_refusee_restaure_les_tuiles(monkeypatch):
    from legocad import slopes

    grid = voxel.VoxelGrid()
    grid.box(0, 0, 0, 6, 2, 6, "71")
    grid.box(0, 2, 0, 6, 2, 3, "71")
    model, _ = brickify.brickify(
        grid, "rollback", brickify.BrickifyOptions(slopes=False)
    )
    before = [dict(brick) for brick in model.bricks]
    monkeypatch.setattr(model, "try_place", lambda *args, **kwargs: False)
    _model, stats = slopes.apply(model)
    assert stats["slopes"] == 0
    assert model.bricks == before


def test_compteurs_source_excluent_le_cap_de_finition():
    grid = voxel.VoxelGrid().box(0, 0, 0, 2, 1, 1, "4")
    _model, report = brickify.brickify(
        grid, "source-counts", brickify.BrickifyOptions(tile_cap=True)
    )
    assert report["voxels"] > grid.count()
    assert report["source_voxel_count"] == grid.count()
    assert report["source_covered_count"] == grid.count()
    assert report["source_gap_count"] == 0
    assert (report["source_covered_count"] + report["source_gap_count"]
            == report["source_voxel_count"])


def test_repair_rank_ne_recompense_pas_un_simple_retrecissement():
    original = {
        "source_voxel_count": 100, "source_covered_count": 90,
        "source_gap_count": 10, "gap_count": 10, "islands": 2,
    }
    shrunk_same_coverage = {
        "source_voxel_count": 90, "source_covered_count": 90,
        "source_gap_count": 0, "gap_count": 0, "islands": 2,
    }
    assert (brickify._repair_rank(shrunk_same_coverage)
            < brickify._repair_rank(original))
    structural_repair = {**shrunk_same_coverage, "islands": 1}
    # La réduction d'îlots reste autorisée malgré la perte, qui sera dégradée.
    assert (brickify._repair_rank(structural_repair)
            > brickify._repair_rank(original))

    less_covered_original = {
        "source_voxel_count": 100, "source_covered_count": 80,
        "source_gap_count": 20, "gap_count": 20, "islands": 2,
    }
    genuinely_better = {
        "source_voxel_count": 90, "source_covered_count": 90,
        "source_gap_count": 0, "gap_count": 0, "islands": 2,
    }
    # Dix voxels source sont perdus, mais dix de plus sont couverts au total :
    # le gain absolu reste acceptable et source_loss devra le signaler.
    assert (brickify._repair_rank(genuinely_better)
            > brickify._repair_rank(less_covered_original))


def test_notice_html_sans_leocad(tmp_path):
    model, rep = _box(8, 6, 6)
    ldr = tmp_path / "m.ldr"
    model.save(ldr)
    path = instructions.build(model, ldr, tmp_path / "notice",
                              render_steps=True, use_leocad=False)
    html = path.read_text()
    assert "Inventaire" in html and "Montage" in html
    assert "steps/step01.svg" in html
    assert (tmp_path / "notice" / "steps" / "step01.svg").exists()


def test_svg_est_valide_et_colore():
    model, _ = _box(6, 6, 6)
    svg = preview_svg.render_svg(model, title="test")
    assert svg.startswith("<svg")
    assert "polygon" in svg and "ellipse" in svg
