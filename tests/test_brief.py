"""Tests du parsing déterministe de :mod:`legocad.brief` (aucun LLM)."""
import json

import pytest

from legocad import config
from legocad.brief import Brief, CATEGORIES


@pytest.mark.parametrize(
    ("prompt", "category"),
    [
        ("une maison rouge", "house"),
        ("un chalet blanc", "house"),
        ("une villa blanche", "house"),
        ("une cabane rouge", "house"),
        ("un château fort gris", "castle"),
        ("un chateau fort gris", "castle"),
        ("a castle with two towers", "castle"),
        ("une fusée rouge", "rocket"),
        ("un vaisseau spatial bleu", "spaceship"),
        ("une navette spatiale blanche", "spaceship"),
        ("a spaceship", "spaceship"),
        ("une voiture bleue", "car"),
        ("un bus jaune", "car"),
        ("un train rouge", "train"),
        ("une locomotive bleue", "train"),
        ("un sapin vert", "tree"),
        ("un robot gris", "robot"),
        ("un canard jaune", "animal"),
        ("un oiseau bleu", "animal"),
        ("un village avec deux maisons et un arbre", "diorama"),
        ("une ferme avec deux arbres", "diorama"),
        ("un diorama avec une maison", "diorama"),
        ("une brique rouge", "brick"),
        ("un monument bleu", "unknown"),
    ],
)
def test_categories_et_alias(prompt, category):
    assert Brief.from_prompt(prompt).category == category


@pytest.mark.parametrize(
    ("prompt", "category"),
    [
        ("an engine with a chimney and a wagon", "train"),
        ("an engine with a chimney", "unknown"),
        ("a drag racer with tiny front wheels and an exposed engine", "unknown"),
        ("a trolley on a railway track", "train"),
        ("a supermarket trolley with four wheels", "unknown"),
        ("a delivery spaceship around its rear engine", "spaceship"),
        ("un diesel engine pour une maison", "house"),
        ("un minecart dans un chateau", "castle"),
        ("trolley robot on a track", "robot"),
        ("engine-powered robot with a chimney and a wagon", "robot"),
        ("un wagon bleu avec des rails", "train"),
        ("un engine avec une cheminée et un wagon", "train"),
        ("un chemin de fer rouge", "train"),
    ],
)
def test_train_desambiguise_les_mots_ambigus(prompt, category):
    """Un indice contextuel ne reroute pas une catégorie explicite."""
    assert Brief.from_prompt(prompt).category == category


def test_chateau_n_est_jamais_une_maison():
    brief = Brief.from_prompt("un château avec une maison miniature")
    # Le premier nom rencontré détermine la catégorie ; surtout, l'alias château
    # ne doit jamais être absorbé par celui de maison.
    assert brief.category == "castle"
    assert Brief.from_prompt("un château").category == "castle"
    assert "house" not in Brief.from_prompt("un château").category


def test_couleurs_ldraw_dans_l_ordre_du_prompt():
    brief = Brief.from_prompt(
        "un vaisseau blanc et rouge avec un tronc marron, "
        "un bec orange et une antenne argentée"
    )
    assert brief.colors == ("15", "4", "70", "25", "71")
    assert Brief.from_prompt("gris foncé et bleu").colors == ("72", "1")
    assert Brief.from_prompt("vert, jaune, noir et cyan").colors == ("2", "14", "0", "3")
    assert Brief.from_prompt("bleu clair, rouge foncé et vert foncé").colors == (
        "43", "320", "288",
    )


def test_couleurs_niees_ne_sont_pas_des_couleurs_requises():
    brief = Brief.from_prompt("une maison rouge sans toit bleu et sans douve")
    assert brief.colors == ("4",)
    assert brief.forbidden_features == ("toit_bleu", "douve")

    english = Brief.from_prompt("a house without red and with a door")
    assert english.colors == ()
    assert english.required_features == ("door",)
    assert english.forbidden_features == ("red",)


def test_dimensions_nommees_compactes_et_en_plaques():
    brief = Brief.from_prompt(
        "un chalet large de 16 studs, haut de 30 plaques et profond de 12 studs"
    )
    assert (brief.max_width, brief.max_height, brief.max_depth) == (16, 30, 12)

    compact = Brief.from_prompt("une maison de 20 x 24 x 12 studs")
    assert (compact.max_width, compact.max_height, compact.max_depth) == (20, 24, 12)

    english = Brief.from_prompt("a 10 studs wide and 8 studs deep brick")
    assert (english.max_width, english.max_depth) == (10, 8)

    en_largeur = Brief.from_prompt("une maison de 20 studs en largeur et 12 studs en profondeur")
    assert (en_largeur.max_width, en_largeur.max_depth) == (20, 12)


@pytest.mark.parametrize(
    ("prompt", "minimum", "maximum"),
    [
        ("une maison avec moins de 400 pièces", None, 400),
        ("une maison avec 400 max", None, 400),
        ("une maison avec 400 pièces maximum", None, 400),
        ("une maison avec 400 pièces au maximum", None, 400),
        ("une maison avec maximum 400 pièces", None, 400),
        ("une maison avec pas plus de 400 pièces", None, 400),
        ("une maison avec au moins 100 pièces", 100, None),
        ("une maison avec 100 pieces minimum", 100, None),
        ("une maison avec 100 pièces au minimum", 100, None),
        ("une maison avec minimum 100 pièces", 100, None),
        ("une maison au moins de 100 pièces", 100, None),
        ("une maison avec au moins 100 et moins de 400 pièces", 100, 400),
        ("une maison entre 100 et 400 pièces", 100, 400),
        ("a house with at least 100 pieces and no more than 400 pieces", 100, 400),
    ],
)
def test_budgets(prompt, minimum, maximum):
    brief = Brief.from_prompt(prompt)
    assert brief.min_pieces == minimum
    assert brief.max_pieces == maximum


@pytest.mark.parametrize(
    ("prompt", "dimension"),
    [
        # Exemples de la revue F2 : le nombre borne une dimension, pas des pièces.
        ("une maison largeur max 20 studs", ("max_width", 20)),
        ("une maison hauteur maximum 30 plaques", ("max_height", 30)),
        ("une maison profondeur max 12 studs", ("max_depth", 12)),
        ("a house width max 20 studs", ("max_width", 20)),
        # Sans unité stud/plaque, l'alias de dimension suffit à bloquer le budget.
        ("une maison largeur max 20", ("max_width", 20)),
        ("une maison hauteur maximum 30", ("max_height", 30)),
        # L'unité de dimension suit le nombre : « moins de 20 studs » n'est pas un budget.
        ("une maison moins de 20 studs de large", ("max_width", 20)),
        ("a house with no more than 30 plates tall", ("max_height", 30)),
        ("une maison au moins 40 de haut", ("max_height", 40)),
        # Minimum de dimension : l'API n'expose que max_*, on n'invente rien.
        ("une maison largeur minimum 10 studs", None),
    ],
)
def test_dimensions_ne_deviennent_jamais_des_budgets(prompt, dimension):
    """Un nombre dans un contexte de dimension ne produit aucun budget de pièces."""
    brief = Brief.from_prompt(prompt)
    assert brief.min_pieces is None
    assert brief.max_pieces is None
    if dimension is None:
        assert (brief.max_width, brief.max_height, brief.max_depth) == (None, None, None)
    else:
        name, value = dimension
        assert getattr(brief, name) == value


def test_dimension_et_budget_reel_coexistent():
    """Une clause de dimension ne masque pas un budget explicite ailleurs."""
    brief = Brief.from_prompt("une maison large de 20 studs, 400 max")
    assert brief.max_width == 20
    assert brief.min_pieces is None
    assert brief.max_pieces == 400


@pytest.mark.parametrize(
    ("prompt", "minimum", "maximum"),
    [
        # Contrôles positifs : unités pièce explicite (fr et en).
        ("une maison avec moins de 500 pieces", None, 500),
        ("une maison avec 500 parts max", None, 500),
        ("une maison avec 500 briques maximum", None, 500),
        ("une maison avec au moins 50 briques", 50, None),
        ("a house with less than 500 pieces", None, 500),
        ("a house with at most 500 parts", None, 500),
        ("a house with 500 bricks max", None, 500),
        ("a house with at least 50 pieces", 50, None),
        # Sans unité, accepté si le contexte immédiat n'est pas une dimension.
        ("une maison avec moins de 500", None, 500),
        ("a house with less than 500", None, 500),
        ("a house with at most 500", None, 500),
        ("une maison avec au moins 100 et moins de 500", 100, 500),
    ],
)
def test_budgets_unites_piece_et_contexte_univoque(prompt, minimum, maximum):
    brief = Brief.from_prompt(prompt)
    assert brief.min_pieces == minimum
    assert brief.max_pieces == maximum


def test_symmetry_tri_state():
    assert Brief.from_prompt("un robot symétrique").symmetry is True
    assert Brief.from_prompt("a symmetric robot").symmetry is True
    assert Brief.from_prompt("un robot en miroir").symmetry is True
    assert Brief.from_prompt("un robot asymétrique").symmetry is False
    assert Brief.from_prompt("un robot sans symétrie").symmetry is False
    assert Brief.from_prompt("un robot").symmetry is None


def test_no_anglais_porte_la_negation_sans_feature_parasite():
    symmetry = Brief.from_prompt("a house with no symmetry")
    assert symmetry.symmetry is False
    assert symmetry.required_features == ()
    assert symmetry.forbidden_features == ()

    doors = Brief.from_prompt("a house with no doors")
    assert doors.required_features == ()
    assert doors.forbidden_features == ("doors",)

    budget = Brief.from_prompt("a house with two windows and less than 400 pieces")
    assert budget.required_features == ("two_windows",)
    assert budget.max_pieces == 400


def test_features_semantiques_normalisees_et_separees_des_objectifs():
    brief = Brief.from_prompt(
        "un château rouge avec deux tours et un pont-levis sans douve, 400 max"
    )
    assert brief.required_features == ("deux_tours", "pont_levis")
    assert brief.forbidden_features == ("douve",)
    assert brief.colors == ("4",)
    assert brief.max_pieces == 400
    assert "deux_tours" not in brief.colors

    multiple = Brief.from_prompt("un village avec deux maisons et un arbre sans étang")
    assert multiple.required_features == ("deux_maisons", "arbre")
    assert multiple.forbidden_features == ("etang",)


def test_features_ne_sont_pas_deduites_du_category():
    brief = Brief.from_prompt("un château fort")
    assert brief.category == "castle"
    assert brief.required_features == ()
    # « deux tours » n'est notamment pas inventé pour un château.
    assert "deux_tours" not in brief.required_features


def test_to_dict_json_et_guidance_distinguent_les_contraintes():
    brief = Brief.from_prompt(
        "un château bleu symétrique avec deux tours sans douve, "
        "large de 20 studs et moins de 400 pièces"
    )
    raw = brief.to_dict()
    assert raw["colors"] == ["1"]
    assert raw["required_features"] == ["deux_tours"]
    assert raw["forbidden_features"] == ["douve"]
    assert isinstance(raw["colors"], list)
    json.dumps(raw, ensure_ascii=False, allow_nan=False)

    guidance = brief.guidance()
    assert "Contraintes objectives" in guidance
    assert "couleurs LDraw requises : 1" in guidance
    assert "largeur=20" in guidance
    assert "400 pièces" in guidance
    assert "symétrie selon X requise" in guidance
    assert "Features sémantiques requises (non vérifiables objectivement) : deux_tours" in guidance
    assert "Features sémantiques interdites" in guidance


def test_from_prompt_est_deterministe():
    prompt = "une fusée rouge et blanche avec trois ailerons et 900 pièces max"
    assert Brief.from_prompt(prompt) == Brief.from_prompt(prompt)


def test_prompt_est_borne_avant_parsing():
    brief = Brief.from_prompt("x" * (config.MAX_PROMPT_CHARS + 100) + " une maison")
    assert len(brief.prompt) == config.MAX_PROMPT_CHARS
    assert brief.category == "unknown"  # le suffixe hors borne n'est pas parsé
    with pytest.raises(ValueError, match="vide"):
        Brief.from_prompt("   ")


def test_validation_des_valeurs():
    with pytest.raises(ValueError, match="category"):
        Brief(prompt="test", category="château")
    with pytest.raises(ValueError, match="max_width"):
        Brief(prompt="test", max_width=0)
    with pytest.raises(ValueError, match="max_height"):
        Brief(prompt="test", max_height=config.MAX_DIM + 1)
    with pytest.raises(ValueError, match="min_pieces"):
        Brief(prompt="test", min_pieces=400, max_pieces=100)
    with pytest.raises(ValueError, match="symmetry"):
        Brief(prompt="test", symmetry="yes")
    with pytest.raises(ValueError, match="couleur"):
        Brief(prompt="test", colors=("rouge",))
    with pytest.raises(ValueError, match="feature vide"):
        Brief(prompt="test", required_features=(" ",))


def test_categories_publiees_couvrent_le_contrat():
    assert CATEGORIES == {
        "house", "castle", "rocket", "spaceship", "car", "train", "tree", "robot",
        "animal", "diorama", "brick", "unknown",
    }
