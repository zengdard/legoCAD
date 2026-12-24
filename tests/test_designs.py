"""Tests des gabarits paramétriques et de leur constructibilité réelle."""
from __future__ import annotations

import pytest

from legocad import shapes
from legocad.brickify import brickify
from legocad.config import MAX_DIM
from legocad.designs import DESIGN_CATEGORIES, make_design
import legocad.designs as designs
from legocad.ldraw_model import COLORS
from legocad.quality import validity
from legocad.voxel import VoxelGrid


PILOTS = ("house", "castle", "rocket")
LEGACY = ("car", "tree", "spaceship", "diorama", "brick", "duck")
TRAIN = "train"
ALL_CATEGORIES = PILOTS + LEGACY + (TRAIN,)
TRAIN_STRUCTURAL = frozenset({"base", "boiler", "cab", "chimney", "wheels"})
TRAIN_OPTIONAL = ("face", "wagon", "track")


def _strict_report(grid: VoxelGrid, name: str) -> tuple[object, dict, dict]:
    """Compile sans options de complaisance et vérifie tous les compteurs."""
    model, report = brickify(grid, name)
    val = validity(model, report)
    assert report["coverage"] == 1.0, report
    assert report["gap_count"] == 0, report["gaps"]
    assert report["islands"] == 1, report
    assert report["min_stability"] >= 0.8, report
    assert report["unsupported"] == [], report
    assert report["build_error_count"] == 0, report["build_errors"]
    assert report["tipping_joint_count"] == 0, report["tipping_joints"]
    assert report["removed_cells"] == 0, report
    assert val["valid"], val
    assert not model.extras
    assert set(report.get("connectors") or {}) <= {"stud"}
    return model, report, val


def test_categories_metadata_and_ldraw_palette() -> None:
    assert set(DESIGN_CATEGORIES) == set(ALL_CATEGORIES)
    for category in ALL_CATEGORIES:
        grid, metadata = make_design(category)
        assert isinstance(grid, VoxelGrid)
        assert grid.count() > 0
        assert metadata["category"] == category
        expected_version = (
            "shell-v1" if category in PILOTS
            else "train-v2" if category == TRAIN
            else "legacy-v2"
        )
        assert metadata["template_version"] == expected_version
        assert metadata["seed"] == 0
        assert set(metadata["parameters"]) == {"width", "height", "depth"}
        assert isinstance(metadata["features"], list)
        assert metadata["bounds"]["voxels"] == grid.count()
        assert metadata["bounds"]["size"] == grid.size()
        assert set(grid.color_counts()) <= set(COLORS)
        assert all(1 <= value <= MAX_DIM for value in grid.size())


def test_determinism_and_seed_is_recorded() -> None:
    for category, seed in (("house", 17), ("castle", 23), ("rocket", 42), (TRAIN, 31)):
        first_grid, first_meta = make_design(category, seed=seed)
        second_grid, second_meta = make_design(category, seed=seed)
        assert first_grid.to_dict() == second_grid.to_dict()
        assert first_meta == second_meta
        assert first_meta["seed"] == seed
    # Le seed pilote uniquement les emplacements de végétation de house ; il
    # ne doit pas changer le hasard global ni les autres gabarits structurels.
    other_grid, other_meta = make_design("house", seed=18)
    assert other_meta["seed"] == 18
    assert other_grid.to_dict() != make_design("house", seed=17)[0].to_dict()


def test_limits_and_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="width"):
        make_design("house", width=MAX_DIM + 1)
    with pytest.raises(ValueError, match="height"):
        make_design("rocket", height=0)
    with pytest.raises(ValueError, match="depth"):
        make_design("castle", depth=True)
    with pytest.raises(ValueError, match="seed"):
        make_design("house", seed=-1)
    with pytest.raises(ValueError, match="catégorie inconnue"):
        make_design("not-a-design")
    with pytest.raises(ValueError, match="LDraw"):
        make_design("house", palette={"wall": "not-a-color"})
    with pytest.raises(ValueError, match="features inconnues"):
        make_design("house", features=("unknown",))
    with pytest.raises(ValueError, match="MAX_VOXELS"):
        # Le contrôle de volume est bien appliqué à la grille produite, pas
        # seulement aux trois arguments d'entrée.
        original = designs.MAX_VOXELS
        designs.MAX_VOXELS = 1
        try:
            make_design("brick")
        finally:
            designs.MAX_VOXELS = original


def test_cli_width_utilise_le_bon_parametre_ou_refuse_une_forme_fixe() -> None:
    assert shapes.width_kwargs("house", 20) == {"width": 20}
    assert shapes.width_kwargs("rocket", 20) == {"height": 20}
    assert shapes.width_kwargs("castle", 20) == {"size": 20}
    assert shapes.width_kwargs("diorama", 20) == {"size": 20}
    assert shapes.width_kwargs("train", None) == {}
    with pytest.raises(ValueError, match="--width non supporté.*train"):
        shapes.width_kwargs("train", 20)
    with pytest.raises(ValueError, match="strictement positif"):
        shapes.width_kwargs("house", 0)


def test_features_and_palette_are_effective() -> None:
    default_grid, default_meta = make_design("house")
    grid, metadata = make_design("house", features=("no_chimney",))
    assert "chimney" in default_meta["features"]
    assert "chimney" not in metadata["features"]
    assert grid.to_dict() != default_grid.to_dict()

    grid, metadata = make_design("rocket", features=("no_internal",))
    assert "internal" not in metadata["features"]
    assert "base" in metadata["features"] and "nose" in metadata["features"]
    with pytest.raises(ValueError, match="structurelles"):
        make_design("rocket", features=("no_nose",))
    with pytest.raises(ValueError, match="structurelles"):
        make_design("rocket", features=("no_base",))

    grid, metadata = make_design("rocket", palette={"accent": "14"})
    assert metadata["palette"]["accent"] == "14"
    assert metadata["palette"]["nose"] == "14"
    assert metadata["palette"]["fin"] == "14"
    assert "14" in grid.color_counts()
    brick, _ = make_design("brick", palette={"body": "1"})
    assert set(brick.color_counts()) == {"1"}


def test_rocket_structural_features_cannot_be_omitted() -> None:
    """F3 : aucune ré-introduction silencieuse de ``nose``/``base``.

    Toute sélection *effective* qui omet une feature structurelle lève une
    ``ValueError`` explicite, que l'omission vienne d'une liste exacte ou
    d'un alias ``no_``.
    """
    # Liste exacte sans "nose" : avant le correctif, "nose" était ré-ajouté
    # silencieusement par selected.update(structural).
    with pytest.raises(ValueError, match="structurelles.*nose"):
        make_design("rocket", features=("base", "fins", "hublot", "internal"))
    # Liste exacte sans "base".
    with pytest.raises(ValueError, match="structurelles.*base"):
        make_design("rocket", features=("nose", "fins", "hublot", "internal"))
    # Liste exacte sans les deux features structurelles.
    with pytest.raises(ValueError, match="structurelles") as both_error:
        make_design("rocket", features=("fins", "hublot", "internal"))
    assert "base" in str(both_error.value) and "nose" in str(both_error.value)
    # Alias no_ existants : comportement inchangé, y compris combinés à une
    # liste exacte.
    with pytest.raises(ValueError, match="structurelles.*nose"):
        make_design("rocket", features=("no_nose",))
    with pytest.raises(ValueError, match="structurelles.*base"):
        make_design("rocket", features=("no_base",))
    with pytest.raises(ValueError, match="structurelles.*nose"):
        make_design("rocket", features=("no_nose", "fins", "base"))


def test_valid_feature_selections_are_unchanged() -> None:
    """Une sélection valide reste identique, en liste exacte comme en alias."""
    # Liste exacte complète : même grille et mêmes métadonnées que les défauts.
    default_grid, default_meta = make_design("rocket")
    exact_grid, exact_meta = make_design(
        "rocket", features=("base", "fins", "hublot", "internal", "nose")
    )
    assert exact_meta["features"] == default_meta["features"] == [
        "base", "fins", "hublot", "internal", "nose"
    ]
    assert exact_grid.to_dict() == default_grid.to_dict()
    assert exact_meta == default_meta
    # Liste exacte ne retirant que des features optionnelles : identique à
    # l'alias no_ équivalent, pour les trois gabarits pilotes.  house et
    # castle n'ont aucune feature structurelle, leur comportement est inchangé.
    for category, alias, exact in (
        ("rocket", ("no_internal",), ("base", "fins", "hublot", "nose")),
        ("house", ("no_windows",),
         ("door", "floor", "roof", "chimney", "path", "vegetation")),
        ("castle", ("no_crenellations",),
         ("gate", "arrow_slits", "keep", "well", "banners")),
    ):
        alias_grid, alias_meta = make_design(category, features=alias)
        exact_grid, exact_meta = make_design(category, features=exact)
        assert exact_meta["features"] == alias_meta["features"]
        assert exact_grid.to_dict() == alias_grid.to_dict()
        assert exact_meta == alias_meta
    # house/castle : n'importe quelle sous-liste exacte de features connues
    # reste acceptée au niveau de la sélection (pas de contrainte structurelle).
    for category in ("house", "castle"):
        known = sorted(DESIGN_CATEGORIES[category]["features"])
        subset = tuple(known[:2])
        assert designs._feature_names(category, subset) == sorted(subset)


@pytest.mark.parametrize(
    "optional",
    [
        (),
        ("face",),
        ("wagon",),
        ("track",),
        ("face", "wagon"),
        ("face", "track"),
        ("wagon", "track"),
        ("face", "wagon", "track"),
    ],
)
def test_train_huit_combinaisons_autorisees_compilent_strictement(optional) -> None:
    features = tuple(sorted(TRAIN_STRUCTURAL | frozenset(optional)))
    grid, metadata = make_design(TRAIN, features=features)

    assert set(metadata["features"]) == TRAIN_STRUCTURAL | frozenset(optional)
    assert metadata["template_version"] == "train-v2"
    assert grid.size() == (35 if "wagon" in optional else 24, 13, 8)
    _strict_report(grid, f"train-{'-'.join(optional) or 'base'}")


def test_train_track_est_peint_sans_ajouter_de_cellules() -> None:
    catalog = DESIGN_CATEGORIES[TRAIN]
    assert set(catalog["features"]) == TRAIN_STRUCTURAL | {"track"}
    assert set(catalog["supported_features"]) == TRAIN_STRUCTURAL | set(TRAIN_OPTIONAL)

    plain, _ = make_design(TRAIN, features=tuple(sorted(TRAIN_STRUCTURAL)))
    tracked, metadata = make_design(
        TRAIN, features=tuple(sorted(TRAIN_STRUCTURAL | {"track"}))
    )
    assert plain.cells.keys() == tracked.cells.keys()
    assert plain.color_counts() != tracked.color_counts()
    assert "peints" in metadata["feature_notes"]["track"]


def test_train_wagon_a_un_interieur_ouvert_et_des_appuis_continus() -> None:
    grid, metadata = make_design(
        TRAIN, features=tuple(sorted(TRAIN_STRUCTURAL | {"wagon"}))
    )

    # Deux plaques de plancher, deux plaques de parois, puis du vide : aucun
    # faux « chargement » plein ne doit réapparaître dans le wagon.
    for x in range(26, 34):
        for z in range(1, 7):
            assert (x, 1, z) in grid.cells  # plancher portant les parois
            for y in (2, 3):
                assert (x, y, z) not in grid.cells
    assert (25, 2, 0) in grid.cells  # paroi avant reliée à l'attelage
    assert (34, 3, 6) in grid.cells  # paroi d'extrémité
    assert (23, 0, 0) in grid.cells  # attelage porté depuis le sol
    assert "ouverts" in metadata["feature_notes"]["wagon"]


def test_train_refuse_dimensions_variables_et_features_structurelles_absentes() -> None:
    with pytest.raises(ValueError, match="enveloppe maximale fixe"):
        make_design(TRAIN, width=34)
    with pytest.raises(ValueError, match="structurelles.*chimney"):
        make_design(TRAIN, features=("no_chimney",))
    with pytest.raises(ValueError, match="structurelles.*base"):
        make_design(TRAIN, features=tuple(sorted(TRAIN_STRUCTURAL - {"base"})))
    with pytest.raises(ValueError, match="features inconnues"):
        make_design(TRAIN, features=("teleport",))


def test_house_has_real_door_recessed_windows_and_hollow_interior() -> None:
    grid, _ = make_design("house")
    # Gabarit par défaut : marge 2, porte x=9..11, z=2, y=3..9.
    for x in range(9, 12):
        for y in range(3, 10):
            assert (x, y, 2) not in grid.cells
    # La fenêtre avant est vide dans la peau externe, mais son panneau interne
    # est bien présent en trans-light-blue (code LDraw 43).
    assert (4, 7, 2) not in grid.cells
    assert grid.cells[(4, 7, 3)] == "43"
    assert (10, 5, 8) not in grid.cells
    assert (10, 2, 8) in grid.cells  # socle/plancher sous le vide


def test_castle_has_hollow_courtyard_gate_and_crenellations() -> None:
    grid, _ = make_design("castle")
    # Cour entre les tours et le donjon, au-dessus du socle.
    assert (10, 10, 10) not in grid.cells
    assert (10, 2, 10) in grid.cells
    # Porte cochère traversante sur la face avant (z=4).
    for x in range(13, 18):
        assert (x, 5, 4) not in grid.cells
    # Des merlons existent au-dessus de l'enceinte, sans remplir la cour.
    assert any(y >= 15 for (_, y, _) in grid.cells)


def test_rocket_is_hollow_with_internal_ring_fins_nose_and_hublot() -> None:
    grid, metadata = make_design("rocket")
    assert (4, 8, 5) not in grid.cells  # intérieur latéral vide
    assert (5, 8, 5) in grid.cells      # colonne centrale porteuse
    assert (5, 0, 5) in grid.cells      # base
    assert "43" in grid.color_counts()  # hublot trans-light-blue
    assert (5, 26, 5) in grid.cells      # sommet du nez
    assert any(x in (0, 10) and y > 1 for (x, y, _) in grid.cells)  # ailerons
    assert metadata["features"] == ["base", "fins", "hublot", "internal", "nose"]
    # Le plancher bas et deux anneaux internes sont distincts du vide latéral.
    assert (3, 4, 5) in grid.cells
    assert (3, 7, 5) in grid.cells
    assert (3, 8, 5) not in grid.cells


@pytest.mark.parametrize(
    ("category", "kwargs", "features"),
    [
        ("house", {}, ()),
        ("house", {"width": 16, "height": 24, "depth": 14}, ()),
        ("house", {}, ("no_windows",)),
        ("castle", {}, ()),
        ("castle", {"width": 24, "height": 40, "depth": 24}, ()),
        ("castle", {}, ("no_crenellations",)),
        ("rocket", {}, ()),
        ("rocket", {"width": 10, "height": 24, "depth": 10}, ()),
        ("rocket", {"width": 14, "height": 34, "depth": 14}, ()),
        ("rocket", {}, ("no_internal",)),
        ("rocket", {}, ("no_fins",)),
    ],
)
def test_reasonable_variants_compile_strict(category, kwargs, features) -> None:
    grid, _ = make_design(category, **kwargs, features=features)
    _strict_report(grid, f"{category}-variant")


def test_failed_variants_are_excluded_with_a_report() -> None:
    with pytest.raises(ValueError, match="exclue") as castle_error:
        make_design("castle", width=12, height=20, depth=12)
    assert "coverage" in str(castle_error.value)
    assert "gap_count" in str(castle_error.value)
    with pytest.raises(ValueError, match="exclue") as rocket_error:
        make_design("rocket", width=9, height=22, depth=9)
    assert "removed_cells" in str(rocket_error.value)


def test_fill_and_piece_reduction_against_shapes() -> None:
    """Comparaison à boîte équivalente, avec validité avant/après."""
    old_grids = {
        "house": shapes.house(),
        "castle": shapes.castle(),
        "rocket": shapes.rocket(),
    }
    for category, old_grid in old_grids.items():
        new_grid, _ = make_design(category)
        old_model, old_report = brickify(old_grid, f"old-{category}")
        new_model, new_report = brickify(new_grid, f"new-{category}")
        old_valid = validity(old_model, old_report)
        new_valid = validity(new_model, new_report)
        assert old_valid["valid"], (category, old_valid)
        assert new_valid["valid"], (category, new_valid)
        assert new_grid.count() < old_grid.count(), category
        assert new_report["voxels"] < old_report["voxels"], category
        assert new_report["pieces"] < old_report["pieces"], category
        # Au moins 20 % de volume en moins sur les trois gabarits pilotes ;
        # le nombre de pièces est contrôlé séparément ci-dessus.
        assert new_grid.count() <= 0.80 * old_grid.count(), category
        _strict_report(new_grid, f"strict-{category}")
