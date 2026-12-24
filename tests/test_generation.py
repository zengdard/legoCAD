"""Tests de legocad.generation : orchestration avec mocks + tests réels gabarit.

Les mocks remplacent ``designs.make_design`` et ``text_to_voxel.generate`` ;
``brickify.brickify`` et ``critic.evaluate_candidate`` restent réels sur de
minuscules grilles (2×3×2) pour tester la sélection sur des évaluations
authentiques. Les tests « réel » sans mock couvrent le gabarit canard/brique.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from legocad import (
    brickify,
    critic,
    designs,
    generation as generation_mod,
    text_to_voxel,
    voxel,
)
from legocad.brief import Brief
from legocad.generation import (
    Candidate,
    GenerationConfig,
    GenerationResult,
    _aggregate_usage,
    _budget_attempt_summary,
    _budget_search_candidates,
    _compile_and_evaluate,
    _select,
    _strict_budget_candidate,
    _strip_tile_cap,
    generate_set,
)
from legocad.voxel import VoxelGrid

PROMPT_BRIQUE = "une brique rouge"


def tiny_grid(color: str = "4") -> VoxelGrid:
    grid = VoxelGrid()
    grid.box(0, 0, 0, 2, 3, 2, color)
    return grid


def fake_design_metadata(category: str, seed: int = 0, features=()) -> dict:
    return {
        "category": category,
        "template_version": "shell-v1",
        "seed": seed,
        "parameters": {"width": 2, "height": 3, "depth": 2},
        "features": list(features),
        "palette": {"body": "4"},
        "bounds": {"size": (2, 3, 2), "voxels": 12},
    }


class DesignSpy:
    """Remplace designs.make_design : petite grille + métadonnées factices."""

    def __init__(self, monkeypatch, grid: VoxelGrid | None = None):
        self.calls: list[dict] = []
        self.grid = grid if grid is not None else tiny_grid()

        def fake(category, *, width=None, height=None, depth=None,
                 palette=None, features=(), seed=0):
            self.calls.append({
                "category": category, "width": width, "height": height,
                "depth": depth, "palette": palette,
                "features": tuple(features), "seed": seed,
            })
            return self.grid, fake_design_metadata(category, seed=seed, features=features)

        monkeypatch.setattr(designs, "make_design", fake)


class LLMSpy:
    """Remplace text_to_voxel.generate ; behaviours par index d'appel."""

    USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def __init__(self, monkeypatch, behaviours=("ok",), grid: VoxelGrid | None = None):
        self.calls: list[dict] = []
        self.behaviours = list(behaviours)
        self.grid = grid if grid is not None else tiny_grid()

        def fake(prompt, **kwargs):
            index = len(self.calls)
            self.calls.append({"prompt": prompt, **kwargs})
            behaviour = self.behaviours[min(index, len(self.behaviours) - 1)]
            if behaviour == "generation_error":
                raise text_to_voxel.GenerationError(
                    "DSL refusée",
                    {"mode": "error", "rounds": 2, "error": "DSL refusée",
                     "usage": {"prompt_tokens": 3, "completion_tokens": 1,
                               "total_tokens": 4}},
                )
            if behaviour == "runtime_error":
                raise RuntimeError("DEEPSEEK_API_KEY / OPENAI_API_KEY manquante")
            response_meta = kwargs.get("response_meta")
            if response_meta is not None:
                response_meta["model"] = "fake-model"
                response_meta["usage"] = dict(self.USAGE)
            meta = {
                "mode": "llm", "rounds": 1, "warning": None, "error": None,
                "spec": {"version": 1, "ops": []},
                "model": "fake-model", "usage": dict(self.USAGE),
                "temperature": kwargs.get("temperature"),
                "seed": kwargs.get("seed"),
            }
            return self.grid, meta

        monkeypatch.setattr(text_to_voxel, "generate", fake)


class CriticSpy:
    """Espionne critic.evaluate_candidate en conservant l'évaluation réelle."""

    def __init__(self, monkeypatch):
        self.calls: list[dict] = []
        real = critic.evaluate_candidate

        def spy(brief, grid, model, report, **kwargs):
            self.calls.append(kwargs)
            return real(brief, grid, model, report, **kwargs)

        monkeypatch.setattr(critic, "evaluate_candidate", spy)


# --------------------------------------------------------------------------- #
# Allocation des candidats
# --------------------------------------------------------------------------- #

def test_hybride_un_gabarit_plus_un_llm(monkeypatch):
    """candidates=1 en hybride : 1 gabarit scale 1 + 1 LLM (coût d'un appel)."""
    designsSpy = DesignSpy(monkeypatch)
    llm = LLMSpy(monkeypatch)
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=1))

    assert isinstance(result, GenerationResult)
    assert [c.kind for c in result.candidates] == ["template", "llm"]
    assert [c.id for c in result.candidates] == ["template-0", "llm-0"]
    assert len(llm.calls) == 1  # un seul appel LLM
    assert len(designsSpy.calls) == 1
    template = result.candidates[0]
    assert template.metadata["scale"] == 1.0
    call = llm.calls[0]
    assert call["temperature"] == pytest.approx(0.4)
    assert call["seed"] == 0
    assert call["allow_heuristic_fallback"] is False
    assert call["max_tokens"] == 1800
    assert call["timeout"] == pytest.approx(60.0)
    assert call["max_rounds"] == 2
    assert isinstance(call["response_meta"], dict)
    assert "Catégorie cible : brick" in call["guidance"]
    assert result.status == "ok"
    # Scores identiques (mêmes grilles) : départage déterministe par id.
    assert result.best is not None and result.best.id == "llm-0"


def test_hybride_n_candidats_llm_temperature_et_graines(monkeypatch):
    DesignSpy(monkeypatch)
    llm = LLMSpy(monkeypatch)
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=3, seed=5))

    assert [c.kind for c in result.candidates] == ["template", "llm", "llm", "llm"]
    assert len(llm.calls) == 3
    assert [c["temperature"] for c in llm.calls] == pytest.approx([0.4, 0.5, 0.6])
    assert [c["seed"] for c in llm.calls] == [5, 6, 7]
    assert result.candidates[0].metadata["seed"] == 5


def test_temperature_plafonnee_a_2(monkeypatch):
    llm = LLMSpy(monkeypatch)
    generate_set(
        PROMPT_BRIQUE,
        GenerationConfig(candidates=3, temperature=1.95, include_templates=False),
    )
    assert [c["temperature"] for c in llm.calls] == pytest.approx([1.95, 2.0, 2.0])


def test_hors_ligne_n_variantes_gabarit(monkeypatch):
    """Hors ligne : N variantes avec scales tronqués et graines seed+i."""
    designsSpy = DesignSpy(monkeypatch)
    llm = LLMSpy(monkeypatch)
    result = generate_set(
        "une maison rouge", GenerationConfig(use_llm=False, candidates=3, seed=10)
    )

    assert llm.calls == []  # aucun appel LLM hors ligne
    assert [c.kind for c in result.candidates] == ["template"] * 3
    assert [c.metadata["scale"] for c in result.candidates] == [1.0, 0.8, 0.6]
    assert [c.metadata["seed"] for c in result.candidates] == [10, 11, 12]
    # Dimensions = défauts house (20,27,16) mis à l'échelle (arrondi, min 1).
    assert [(c["width"], c["height"], c["depth"]) for c in designsSpy.calls] == [
        (20, 27, 16), (16, 22, 13), (12, 16, 10),
    ]


def test_hors_ligne_dimensions_limitees_une_seule_variante(monkeypatch):
    """Un adaptateur à hauteur fixe ne reçoit pas d'échelles impossibles."""
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        PROMPT_BRIQUE, GenerationConfig(use_llm=False, candidates=3, seed=10)
    )

    assert len(result.candidates) == 1
    assert result.candidates[0].metadata["scale"] == 1.0
    assert [(c["width"], c["height"], c["depth"]) for c in designsSpy.calls] == [
        (4, 3, 2),
    ]


def test_largeur_cli_est_une_borne_conjunctive(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "une maison rouge large de 20 studs",
        GenerationConfig(use_llm=False, candidates=1, max_width=16),
    )
    assert result.brief.max_width == 16
    assert designsSpy.calls[0]["width"] == 16

    designsSpy.calls.clear()
    result = generate_set(
        "une maison rouge large de 10 studs",
        GenerationConfig(use_llm=False, candidates=1, max_width=16),
    )
    assert result.brief.max_width == 10
    assert designsSpy.calls[0]["width"] == 10


def test_llm_seul_sans_gabarit(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    llm = LLMSpy(monkeypatch)
    result = generate_set(
        PROMPT_BRIQUE,
        GenerationConfig(candidates=2, include_templates=False),
    )
    assert designsSpy.calls == []
    assert [c.kind for c in result.candidates] == ["llm", "llm"]
    assert len(llm.calls) == 2


# --------------------------------------------------------------------------- #
# Mapping des catégories
# --------------------------------------------------------------------------- #

def test_mapping_chateau(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "un château fort", GenerationConfig(use_llm=False, candidates=1)
    )
    assert designsSpy.calls[0]["category"] == "castle"
    candidate = result.candidates[0]
    assert result.brief.category == "castle"
    assert candidate.metadata["design_category"] == "castle"
    assert candidate.metadata["category_assessment"] == {
        "ok": True, "measured": True, "source": "template_metadata",
    }


def test_mapping_canard_animal(monkeypatch):
    """animal + mot-clé canard -> gabarit duck, catégorie brief inchangée."""
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "un canard jaune", GenerationConfig(use_llm=False, candidates=1)
    )
    assert designsSpy.calls[0]["category"] == "duck"
    candidate = result.candidates[0]
    assert result.brief.category == "animal"
    assert candidate.metadata["design_category"] == "duck"
    assert candidate.metadata["category_assessment"] == {
        "ok": True, "measured": True, "source": "template_metadata",
    }
    # Palette : 1re couleur du brief -> rôle 'body' du canard.
    assert designsSpy.calls[0]["palette"] == {"body": "14"}


@pytest.mark.parametrize("prompt", ["un robot", "un animal", "un chat",
                                    "une chose inconnue"])
def test_refus_sans_gabarit_jamais_house(monkeypatch, prompt):
    """robot / animal générique / unknown : échec explicite, jamais house."""
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(prompt, GenerationConfig(use_llm=False, candidates=2))

    assert result.status == "failed"
    assert result.best is None
    assert designsSpy.calls == []  # make_design jamais appelé, donc jamais 'house'
    assert all(c.error for c in result.candidates)
    assert all(c.evaluation is None for c in result.candidates)
    assert all("pas de gabarit" in c.error for c in result.candidates)
    assert any("house" in c.error for c in result.candidates)  # refus documenté


def test_hybride_sans_gabarit_ne_planifie_pas_un_echec_factice(monkeypatch):
    """Hybride : sans gabarit, seul le LLM est planifié et peut réussir."""
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch)
    result = generate_set("un robot", GenerationConfig(candidates=1))

    assert len(result.candidates) == 1
    llm = result.candidates[0]
    assert llm.kind == "llm" and llm.error is None
    assert result.status == "ok"
    assert result.best is not None and result.best.id == "llm-0"
    assert any("aucun gabarit" in warning for warning in result.warnings)


# --------------------------------------------------------------------------- #
# Palette et features
# --------------------------------------------------------------------------- #

def test_palette_deduite_des_couleurs(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    generate_set(
        "une fusée rouge et blanche", GenerationConfig(use_llm=False, candidates=1)
    )
    # Rôles documentés rocket : body, nose, fin, accent.
    assert designsSpy.calls[0]["palette"] == {"body": "4", "nose": "15"}


def test_palette_chateau_utilise_des_roles_reellement_presents(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    generate_set(
        "un château rouge et blanc", GenerationConfig(use_llm=False, candidates=1)
    )
    assert designsSpy.calls[0]["palette"] == {"wall": "4", "trim": "15"}


def test_train_hors_ligne_une_seule_echelle_et_enveloppe_fixe(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "un train rouge", GenerationConfig(use_llm=False, candidates=3, seed=10)
    )

    assert len(result.candidates) == 1
    assert result.candidates[0].metadata["scale"] == 1.0
    assert designsSpy.calls == [{
        "category": "train", "width": 35, "height": 13, "depth": 8,
        "palette": {"body": "4"}, "features": (), "seed": 10,
    }]


def test_train_palette_cinq_roles_et_couleur_excedentaire_en_warning(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "un train rouge, jaune, bleu, vert, noir, blanc",
        GenerationConfig(use_llm=False, candidates=1),
    )

    assert designsSpy.calls[0]["palette"] == {
        "body": "4", "trim": "14", "glass": "1", "wheel": "2", "face": "0",
    }
    assert any(
        "non mappée" in warning and "15" in warning
        for warning in result.candidates[0].metadata["warnings"]
    )


def test_train_palette_signale_que_la_couleur_n_est_pas_liee_a_l_objet(monkeypatch):
    DesignSpy(monkeypatch)
    result = generate_set(
        "un train rouge avec un wagon vert",
        GenerationConfig(use_llm=False, candidates=1),
    )

    assert any(
        "ordre de rôles" in warning and "wagon" in warning
        for warning in result.candidates[0].metadata["warnings"]
    )


def test_train_aliases_de_features_et_rails_interdits(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "un train avec un wagon et un visage sans rails",
        GenerationConfig(use_llm=False, candidates=1),
    )

    assert designsSpy.calls[0]["features"] == (
        "base", "boiler", "cab", "chimney", "face", "wagon", "wheels",
    )
    assert not any(
        "non supportée" in warning
        for warning in result.candidates[0].metadata["warnings"]
    )


def test_train_feature_structurelle_interdite_est_un_echec_explicite():
    result = generate_set(
        "un train sans cheminée", GenerationConfig(use_llm=False, candidates=1)
    )
    assert result.status == "failed"
    assert result.best is None
    assert len(result.candidates) == 1
    assert "structurelles" in result.candidates[0].error
    assert result.candidates[0].model is None


def test_couleur_excedentaire_produit_un_warning(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "une fusée rouge blanche jaune verte bleue",
        GenerationConfig(use_llm=False, candidates=1),
    )
    assert designsSpy.calls[0]["palette"] == {
        "body": "4", "nose": "15", "fin": "14", "accent": "2",
    }
    candidate = result.candidates[0]
    assert any("non mappée" in w and "1" in w
               for w in candidate.metadata["warnings"])
    assert any("non mappée" in w for w in result.warnings)


def test_feature_interdite_mappée_sur_le_gabarit(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "une maison sans cheminée", GenerationConfig(use_llm=False, candidates=1)
    )
    features = designsSpy.calls[0]["features"]
    assert "chimney" not in features
    assert "door" in features  # les autres défauts sont conservés
    assert not any("cheminee" in w for w in result.candidates[0].metadata["warnings"])


def test_feature_requise_deja_par_defaut_ne_change_rien(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "une maison avec cheminée", GenerationConfig(use_llm=False, candidates=1)
    )
    assert designsSpy.calls[0]["features"] == ()  # défauts inchangés
    assert result.candidates[0].metadata["warnings"] == []


def test_feature_non_supportee_warning_pas_de_faux_check(monkeypatch):
    designsSpy = DesignSpy(monkeypatch)
    result = generate_set(
        "un château fort avec deux tours",
        GenerationConfig(use_llm=False, candidates=1),
    )
    candidate = result.candidates[0]
    # La feature inconnue ne modifie pas la sélection (défauts) et produit
    # un warning explicite : aucun faux check réussi n'est déclaré.
    assert designsSpy.calls[0]["features"] == ()
    assert any("deux_tours" in w and "non supportée" in w
               for w in candidate.metadata["warnings"])
    assert any("deux_tours" in w for w in result.warnings)
    evaluation = candidate.evaluation
    assert evaluation is not None
    assert all(check["code"] != "deux_tours"
               for check in evaluation["objective_checks"])


def test_feature_structurelle_interdite_est_un_echec_explicite():
    result = generate_set(
        "une fusée sans nez", GenerationConfig(use_llm=False, candidates=1)
    )
    assert result.status == "failed"
    assert result.best is None
    assert len(result.candidates) == 1
    assert "structurelles" in result.candidates[0].error
    assert result.candidates[0].model is None


def test_palette_reelle_sync_rocket_produit_un_warning():
    result = generate_set(
        "une fusée rouge blanche jaune",
        GenerationConfig(use_llm=False, candidates=1),
    )
    assert any(
        "non conservée" in warning and "14" in warning
        for warning in result.warnings
    )


# --------------------------------------------------------------------------- #
# Échecs LLM visibles
# --------------------------------------------------------------------------- #

def test_echec_llm_generation_error_visible(monkeypatch):
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch, behaviours=("generation_error",))
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=1))

    template, llm = result.candidates
    assert llm.error is not None and "DSL refusée" in llm.error
    assert llm.metadata["mode"] == "error"
    assert llm.grid is None and llm.evaluation is None  # aucun repli silencieux
    assert template.error is None
    assert result.status == "degraded"
    assert result.best is not None and result.best.id == "template-0"


def test_echec_llm_exception_generique_visible(monkeypatch):
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch, behaviours=("runtime_error",))
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=1))

    llm = result.candidates[1]
    assert "RuntimeError" in llm.error
    assert "DEEPSEEK_API_KEY" in llm.error
    assert result.usage["llm_calls"] == 1  # appel tenté, même sans usage provider
    assert result.usage["total_tokens"] == 0
    assert result.status == "degraded"


def test_echec_llm_seul_statut_failed(monkeypatch):
    LLMSpy(monkeypatch, behaviours=("runtime_error",))
    result = generate_set(
        PROMPT_BRIQUE,
        GenerationConfig(candidates=2, include_templates=False),
    )
    assert result.status == "failed"
    assert result.best is None
    assert all(c.error for c in result.candidates)


# --------------------------------------------------------------------------- #
# Sélection : eligible -> degraded -> failed
# --------------------------------------------------------------------------- #

def test_selection_eligible_statut_ok(monkeypatch):
    DesignSpy(monkeypatch)
    criticSpy = CriticSpy(monkeypatch)
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(use_llm=False, candidates=1))

    assert result.status == "ok"
    assert result.best is not None and result.best.id == "template-0"
    assert result.best.evaluation["eligible"] is True
    assert "éligible" in result.selection_reason
    assert any(
        "candidat retenu template-0" in warning and "esthétique humaine" in warning
        for warning in result.warnings
    )
    # Périmètre identique : evaluate_candidate appelé SANS candidate_category.
    assert len(criticSpy.calls) == 1
    assert all("candidate_category" not in kwargs for kwargs in criticSpy.calls)


def test_selection_degraded_contraintes_non_satisfaites(monkeypatch):
    """Grille rouge alors que le brief exige du bleu : valide mais non éligible."""
    DesignSpy(monkeypatch, grid=tiny_grid("4"))
    result = generate_set(
        "une brique bleue", GenerationConfig(use_llm=False, candidates=1)
    )

    candidate = result.candidates[0]
    assert candidate.evaluation["valid"] is True
    assert candidate.evaluation["eligible"] is False
    assert result.status == "degraded"  # jamais un non-éligible comme succès « ok »
    assert result.best is not None and result.best.id == "template-0"
    assert "contraintes non satisfaites" in result.selection_reason
    assert "color_present_1" in result.selection_reason
    assert any("color_present_1" in w for w in result.warnings)


def test_selection_raison_ne_cite_que_les_checks_du_retenu():
    first = Candidate(
        id="a", kind="template",
        evaluation={
            "valid": True, "eligible": False, "selection_score": 0.9,
            "objective_checks": [{"code": "color_present_1", "ok": False}],
        },
    )
    second = Candidate(
        id="b", kind="template",
        evaluation={
            "valid": True, "eligible": False, "selection_score": 0.8,
            "objective_checks": [{"code": "max_pieces", "ok": False}],
        },
    )
    best, status, reason = _select([first, second], [])
    assert best is first and status == "degraded"
    assert "color_present_1" in reason
    assert "max_pieces" not in reason


def test_selection_failed_sans_candidat_valide(monkeypatch):
    """Aucun candidat ne passe la porte de constructibilité -> failed."""
    DesignSpy(monkeypatch)

    def fake_brickify(grid, name="model", opts=None):
        return SimpleNamespace(bricks=[]), {
            "status": "EMPTY", "pieces": 0, "coverage": 0.0, "islands": 0,
            "min_stability": 0.0, "build_error_count": 0, "tipping_joint_count": 0,
            "max_components": 1, "collisions": 0,
        }

    monkeypatch.setattr(brickify, "brickify", fake_brickify)
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(use_llm=False, candidates=2))

    assert result.status == "failed"
    assert result.best is None
    assert all(c.evaluation is not None and c.evaluation["valid"] is False
               for c in result.candidates)
    assert "constructibilité" in result.selection_reason
    assert any("invalide" in w for w in result.warnings)


def test_selection_hors_ligne_echec_variante_ne_degrade_pas_le_retenu(monkeypatch):
    """Une échelle facultative en échec reste visible sans dégrader le succès."""
    DesignSpy(monkeypatch)
    fake_design = designs.make_design

    def fail_scaled(category, **kwargs):
        if kwargs.get("width") != 20:
            raise ValueError("échelle impossible")
        return fake_design(category, **kwargs)

    monkeypatch.setattr(designs, "make_design", fail_scaled)
    result = generate_set(
        "une maison rouge", GenerationConfig(use_llm=False, candidates=2)
    )

    assert result.status == "ok"
    assert result.best is not None and result.best.id == "template-0"
    assert result.candidates[1].error is not None
    assert any("template-1 en échec" in warning for warning in result.warnings)
    assert "1 candidat(s) prévu(s) en échec" in result.selection_reason


def test_selection_degraded_si_candidat_prevu_en_echec(monkeypatch):
    """Un éligible retenu mais un candidat prévu en échec -> degraded."""
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch, behaviours=("ok", "generation_error"))
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=2))

    assert result.status == "degraded"
    assert result.best is not None
    assert result.best.evaluation["eligible"] is True
    assert "en échec" in result.selection_reason


# --------------------------------------------------------------------------- #
# Sorties JSON : pas de prompt brut, pas de grid/model bruts, usage agrégé
# --------------------------------------------------------------------------- #

def test_to_dict_sans_prompt_brut_ni_objets_bruts(monkeypatch):
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch)
    prompt = "une brique rouge quadrillions"
    result = generate_set(prompt, GenerationConfig(candidates=1))

    data = result.to_dict()
    serialized = json.dumps(data, ensure_ascii=False)
    assert "quadrillions" not in serialized
    assert "prompt" not in data["brief"]
    assert set(data) == {"brief", "candidates", "best_id", "status",
                         "warnings", "selection_reason", "usage"}
    assert data["best_id"] == result.best.id
    assert len(data["candidates"]) == 2
    for candidate_dict in data["candidates"]:
        assert "grid" not in candidate_dict
        assert "model" not in candidate_dict
        assert "report" not in candidate_dict
        assert set(candidate_dict["report_summary"]) == {
            "status", "pieces", "coverage", "gap_count", "removed_cells",
            "source_voxel_count", "source_covered_count", "source_gap_count",
            "islands", "min_stability", "build_error_count", "tipping_joint_count",
            "slopes", "slopes_skipped_symmetry", "symmetry_x_requested",
            "symmetry_clean_skipped", "compile_source_voxels",
            "retry_dropped_voxels", "retained_source_voxels", "coverage_vs_source",
            "source_loss", "tile_cap_count",
        }
    # Opt-in explicite pour le prompt.
    assert result.to_dict(include_prompt=True)["brief"]["prompt"] == prompt


def test_candidate_en_echec_to_dict(monkeypatch):
    LLMSpy(monkeypatch, behaviours=("runtime_error",))
    result = generate_set(
        PROMPT_BRIQUE,
        GenerationConfig(candidates=1, include_templates=False),
    )
    data = result.candidates[0].to_dict()
    assert data["error"] is not None
    assert data["report_summary"] is None
    assert data["evaluation"] is None
    json.dumps(data)


def test_usage_agrege_tous_les_appels(monkeypatch):
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch, behaviours=("ok", "generation_error"))
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=2))

    # 15 tokens (succès) + 4 tokens (échec avec usage rapporté) = 19.
    assert result.usage["prompt_tokens"] == 10 + 3
    assert result.usage["completion_tokens"] == 5 + 1
    assert result.usage["total_tokens"] == 19
    assert result.usage["llm_calls"] == 2
    assert result.usage["models"] == ["fake-model"]
    assert result.to_dict()["usage"] == result.usage


def test_usage_agrege_llm_calls_multi_rounds(monkeypatch):
    usage = {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42}

    def fake_generate(prompt, **kwargs):
        kwargs["response_meta"].update(
            llm_calls=2, usage=dict(usage), model="fake-model"
        )
        return tiny_grid(), {
            "mode": "llm", "rounds": 2, "llm_calls": 2,
            "usage": dict(usage), "model": "fake-model",
        }

    monkeypatch.setattr(text_to_voxel, "generate", fake_generate)
    result = generate_set(
        PROMPT_BRIQUE,
        GenerationConfig(candidates=1, include_templates=False),
    )
    assert result.usage["llm_calls"] == 2
    assert result.usage["total_tokens"] == 42
    assert result.usage["prompt_tokens"] == 30
    assert result.usage["completion_tokens"] == 12


def test_usage_zero_si_echec_avant_le_premier_appel(monkeypatch):
    def fail_generate(prompt, **kwargs):
        kwargs["response_meta"].update(llm_calls=0, usage={})
        raise RuntimeError("clé absente avant appel provider")

    monkeypatch.setattr(text_to_voxel, "generate", fail_generate)
    result = generate_set(
        PROMPT_BRIQUE,
        GenerationConfig(candidates=1, include_templates=False),
    )
    assert result.status == "failed"
    assert result.usage["llm_calls"] == 0
    assert result.usage["total_tokens"] == 0


def test_usage_nul_sans_llm(monkeypatch):
    DesignSpy(monkeypatch)
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(use_llm=False, candidates=1))
    assert result.usage["total_tokens"] == 0
    assert result.usage["llm_calls"] == 0
    assert result.usage["models"] == []


def test_category_assessment_llm_non_inferee(monkeypatch):
    DesignSpy(monkeypatch)
    LLMSpy(monkeypatch)
    result = generate_set(PROMPT_BRIQUE, GenerationConfig(candidates=1))

    llm = result.candidates[1]
    assert llm.metadata["category_assessment"] == {
        "ok": None, "measured": False, "source": "not_inferred",
    }
    assert any("not_inferred" in w for w in result.warnings)


# --------------------------------------------------------------------------- #
# Validation de la configuration et des entrées
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("kwargs", [
    {"candidates": 0}, {"candidates": 5}, {"candidates": -1},
    {"candidates": 1.5}, {"candidates": True},
    {"use_llm": False, "include_templates": False},
    {"use_llm": "oui"}, {"include_templates": 1},
    {"max_rounds": 0}, {"max_rounds": 5}, {"max_rounds": 1.5},
    {"temperature": -0.1}, {"temperature": 2.1}, {"temperature": True},
    {"seed": -1}, {"seed": 1.5}, {"seed": True},
    {"seed": 0xFFFFFFFF, "candidates": 2},
    {"max_tokens": 0}, {"max_tokens": 8193}, {"max_tokens": 1.5},
    {"timeout": 0}, {"timeout": -1}, {"timeout": "60"},
    {"max_width": 0}, {"max_width": 97}, {"max_width": True}, {"max_width": 1.5},
    {"min_pieces": 0}, {"max_pieces": 0}, {"min_pieces": True},
    {"max_pieces": 1.5}, {"min_pieces": 11, "max_pieces": 10},
    {"brickify_options": {}},
    {"name": ""}, {"name": "   "}, {"name": None},
])
def test_config_invalide_leve_value_error(kwargs):
    with pytest.raises(ValueError):
        GenerationConfig(**kwargs)


@pytest.mark.parametrize("candidates", [1, 2, 3, 4])
def test_config_candidates_1_a_4_valides(candidates):
    config = GenerationConfig(candidates=candidates)
    assert config.candidates == candidates


def test_config_defaut():
    config = GenerationConfig()
    assert (config.candidates, config.use_llm, config.include_templates) == (1, True, True)
    assert (config.max_rounds, config.temperature, config.seed) == (2, 0.4, 0)
    assert (config.max_tokens, config.timeout, config.name) == (1800, 60.0, "generation")
    assert config.max_width is None
    assert config.min_pieces is None and config.max_pieces is None
    assert isinstance(config.brickify_options, brickify.BrickifyOptions)


def test_generate_set_refuse_config_invalide():
    with pytest.raises(TypeError):
        generate_set(PROMPT_BRIQUE, config="pas une config")


def test_generate_set_refuse_prompt_invalide():
    with pytest.raises(ValueError):
        generate_set("   ")
    with pytest.raises(TypeError):
        generate_set(None)


def test_candidate_kind_invalide():
    with pytest.raises(ValueError):
        Candidate(id="x", kind="autre")


# --------------------------------------------------------------------------- #
# Tests réels (sans mock) : gabarits stables de designs.py
# --------------------------------------------------------------------------- #

def test_critique_mesure_les_couleurs_apres_nettoyage():
    grid = VoxelGrid()
    grid.box(0, 0, 0, 2, 3, 2, "15")
    grid.add(0, 3, 0, "4")
    grid.add(1, 3, 0, "4")
    assert sum(color == "4" for color in grid.cells.values()) == 2
    candidate = Candidate(id="template-0", kind="template", metadata={"warnings": []})
    brief = Brief(prompt="une forme blanche et rouge", colors=("15", "4"))

    _compile_and_evaluate(
        candidate, brief, grid, "clean-colors", brickify.BrickifyOptions()
    )

    assert candidate.error is None
    checks = {check["code"]: check["ok"] for check in candidate.evaluation["objective_checks"]}
    assert checks["color_present_4"] is False  # deux voxels rouges nettoyés
    assert candidate.metadata["evaluation_grid"]["source"] == "compiled_model.bricks"


def test_reel_gabarit_canard():
    result = generate_set(
        "un canard jaune", GenerationConfig(use_llm=False, candidates=1)
    )
    assert result.status == "ok"
    best = result.best
    assert best is not None and best.kind == "template"
    assert best.metadata["design_category"] == "duck"
    assert best.metadata["category_assessment"] == {
        "ok": True, "measured": True, "source": "template_metadata",
    }
    assert best.evaluation["eligible"] is True
    assert best.report_summary()["pieces"] > 0
    assert result.brief.category == "animal"
    json.dumps(result.to_dict())


def test_reel_gabarit_train_sans_rails():
    result = generate_set(
        "un train rouge sans rails", GenerationConfig(use_llm=False, candidates=3)
    )

    assert result.status == "ok"
    assert len(result.candidates) == 1
    best = result.best
    assert best is not None and best.kind == "template"
    assert best.metadata["design_category"] == "train"
    assert best.metadata["template_version"] == "train-v2"
    assert set(best.metadata["features"]) == {
        "base", "boiler", "cab", "chimney", "wheels",
    }
    assert best.metadata["category_assessment"] == {
        "ok": True, "measured": True, "source": "template_metadata",
    }
    assert best.evaluation["eligible"] is True
    report = best.report_summary()
    assert report["pieces"] > 0
    assert report["removed_cells"] == 0
    assert report["coverage_vs_source"] == 1.0
    assert report["source_loss"] is False


def test_reel_train_borne_de_largeur_mesuree_sans_echec_de_gabarit():
    satisfying = generate_set(
        "un train rouge",
        GenerationConfig(use_llm=False, candidates=1, max_width=30),
    )
    assert satisfying.status == "ok"
    assert satisfying.best is not None
    assert satisfying.best.error is None
    assert satisfying.best.metadata["parameters"]["width"] == 35
    assert satisfying.best.metadata["bounds"]["size"][0] == 24

    too_narrow = generate_set(
        "un train rouge",
        GenerationConfig(use_llm=False, candidates=1, max_width=20),
    )
    assert too_narrow.status == "degraded"
    assert too_narrow.best is not None
    assert too_narrow.best.error is None
    checks = {
        check["code"]: check["ok"]
        for check in too_narrow.best.evaluation["objective_checks"]
    }
    assert checks["max_width"] is False


def test_reel_gabarit_brique_rouge():
    result = generate_set(
        PROMPT_BRIQUE, GenerationConfig(use_llm=False, candidates=1)
    )
    assert result.status == "ok"
    candidate = result.candidates[0]
    assert candidate.metadata["design_category"] == "brick"
    checks = {c["code"]: c["ok"] for c in candidate.evaluation["objective_checks"]}
    assert checks.get("color_present_4") is True


def test_reel_arbre_conserve_le_tronc_dans_le_modele_compile():
    result = generate_set(
        "un sapin vert avec un tronc marron et moins de 600 pièces",
        GenerationConfig(use_llm=False, candidates=1),
    )
    best = result.best
    assert result.status == "degraded"
    assert best is not None
    assert best.metadata["source_loss"] is True
    assert "perte de volume source" in result.selection_reason
    assert "post mirror-union" in result.selection_reason
    assert any("post mirror-union" in warning for warning in result.warnings)
    assert any(
        "référence = grille de compilation après mirror-union éventuelle" in warning
        for warning in best.metadata["warnings"]
    )
    assert any(brick["color"] == "70" for brick in best.model.bricks)
    checks = {check["code"]: check["ok"] for check in best.evaluation["objective_checks"]}
    assert checks["color_present_70"] is True
    assert best.metadata["brickify_options"]["preserve_colors"] == ("2", "70")


def test_reel_adaptateur_legacy_ne_planifie_pas_d_echelle_incompatible():
    """Le canard à dimensions fixes reste natif au lieu d'échouer en scale 0.8."""
    result = generate_set(
        "un canard", GenerationConfig(use_llm=False, candidates=3)
    )
    assert len(result.candidates) == 1
    first = result.candidates[0]
    assert first.error is None
    assert first.metadata["scale"] == 1.0
    assert result.status == "ok"
    assert result.best is not None and result.best.id == "template-0"


def test_reel_symetrie_x_stricte_sur_adaptateur_legacy():
    result = generate_set(
        "une voiture bleue symétrique avec 900 pièces maximum",
        GenerationConfig(use_llm=False, candidates=1),
    )
    best = result.best
    assert best is not None
    assert best.metadata["symmetry_transform"]["applied"] is True
    assert best.metadata["source_symmetry_mismatch"] > 0.0
    assert 1 <= best.metadata["compilation_attempts"] <= 4
    checks = {c["code"]: c["ok"] for c in best.evaluation["objective_checks"]}
    assert checks["symmetry_x"] is True
    assert best.evaluation["design"]["symmetry_mismatch"] == 0.0
    assert result.status == "ok"


def test_strip_tile_cap_retire_uniquement_la_couche_de_finition():
    source = VoxelGrid().box(4, 5, 7, 2, 3, 2, "4")
    normalized = source.normalize()
    offset = (4, 5, 7)
    cap = {
        (x + offset[0], y + offset[1], z + offset[2]): color
        for (x, y, z), color in brickify.tile_cap_cells(normalized).items()
    }
    compiled = VoxelGrid({**source.cells, **cap})
    stripped = _strip_tile_cap(
        compiled, source, brickify.BrickifyOptions(tile_cap=True)
    )
    assert stripped.cells == source.cells
    assert all(coordinate not in stripped.cells for coordinate in cap)


def test_cap_de_finition_ne_s_empile_pas_sur_la_voiture():
    """M1 : une reprise ne doit pas ajouter un cap à chaque passe."""
    result = generate_set(
        "une voiture bleue symétrique avec 900 pièces maximum",
        GenerationConfig(use_llm=False, candidates=1),
    )
    best = result.best
    assert result.status == "ok"
    assert best is not None and best.model is not None
    assert best.grid.size()[1] == 12  # hauteur native du gabarit, sans cap empilé
    assert voxel.from_model(best.model).size()[1] == 13  # un seul cap
    assert best.report["coverage"] == 1.0
    assert best.report["gap_count"] == 0
    assert best.evaluation["design"]["symmetry_mismatch"] == 0.0


def test_cap_est_reserve_dans_la_hauteur_maximale_d_une_maison():
    """M2 : le cap compte dans max_height au lieu de dépasser la contrainte."""
    result = generate_set(
        "une maison hauteur maximum 27 plaques",
        GenerationConfig(use_llm=False, candidates=1),
    )
    best = result.best
    assert result.status == "ok"
    assert result.brief.max_height == 27
    assert best is not None and best.model is not None
    assert best.grid.size()[1] <= 26  # une plaque est réservée au cap
    compiled_size = voxel.from_model(best.model).size()
    assert compiled_size[1] <= 27
    checks = {c["code"]: c["ok"] for c in best.evaluation["objective_checks"]}
    assert checks["max_height"] is True
    assert best.report["coverage"] == 1.0
    assert best.report["gap_count"] == 0


def _retry_options(tile_cap: bool = False) -> brickify.BrickifyOptions:
    return brickify.BrickifyOptions(
        tile_cap=tile_cap,
        clean_colors=0,
        slopes=False,
        foundation=False,
        baseplate=False,
        repair_islands=False,
        repair_gaps=False,
        max_components=4,
    )


def _compile_with_retry(
    monkeypatch,
    source: VoxelGrid,
    brief: Brief,
    first_grid: VoxelGrid,
    *,
    tile_cap: bool = False,
    first_report: dict | None = None,
    always_first: bool = False,
):
    """Force une première passe puis compile les reprises avec le vrai moteur."""
    real_brickify = brickify.brickify
    calls = []

    def fake_brickify(grid, name, options):
        calls.append(grid)
        if len(calls) == 1 or always_first:
            model_grid = first_grid
            if always_first and len(calls) > 1:
                # Éviter un no-op artificiel dans le test d'épuisement.
                model_grid = VoxelGrid({
                    **first_grid.cells, (len(calls) + 2, 0, 0): "1",
                })
            model, report = real_brickify(model_grid, name, options)
            if first_report:
                report.update(first_report)
            return model, report
        return real_brickify(grid, name, options)

    monkeypatch.setattr(brickify, "brickify", fake_brickify)
    candidate = Candidate(id="retry", kind="template", metadata={"warnings": []})
    result = _compile_and_evaluate(
        candidate, brief, source, "retry", _retry_options(tile_cap)
    )
    return result, calls


def test_reprise_reelle_corrige_la_symetrie_sans_empiler_le_cap(monkeypatch):
    source = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})
    first = VoxelGrid({
        (0, 0, 0): "4", (1, 0, 0): "1", (2, 0, 0): "1",
    })
    brief = Brief(prompt="test", symmetry=True, colors=("4",))
    candidate, calls = _compile_with_retry(
        monkeypatch, source, brief, first, tile_cap=True
    )

    assert len(calls) == 2
    assert candidate.metadata["compilation_attempts"] == 2
    assert candidate.metadata["symmetry_transform"]["compile_repairs"] == 1
    assert candidate.metadata["retry_dropped_voxels"] == 0
    assert candidate.evaluation["eligible"] is True
    assert candidate.evaluation["design"]["symmetry_mismatch"] == 0.0
    assert voxel.from_model(candidate.model).size()[1] == 2  # source + un cap
    assert candidate.report["tile_cap_count"] == 3
    assert any("cap réel retiré" in warning for warning in candidate.metadata["warnings"])


def test_reprise_ne_blanchit_jamais_les_voxels_source_perdus(monkeypatch):
    source = VoxelGrid({
        (0, 0, 0): "4", (1, 0, 0): "4", (2, 0, 0): "4",
    })
    first = VoxelGrid({(1, 0, 0): "4"})
    brief = Brief(prompt="test", symmetry=True, colors=("4",))
    candidate, calls = _compile_with_retry(
        monkeypatch,
        source,
        brief,
        first,
        first_report={"coverage": 0.5, "gap_count": 1},
    )

    assert len(calls) == 2
    assert candidate.evaluation["valid"] is True
    assert candidate.evaluation["eligible"] is False
    assert candidate.metadata["retry_dropped_voxels"] == 2
    assert candidate.metadata["retry_drop_events"][0]["dropped_voxels"] == 2
    assert candidate.report["coverage"] == 1.0  # la passe suivante est propre
    assert candidate.report["coverage_vs_source"] == pytest.approx(1 / 3)
    gate = next(
        check for check in candidate.evaluation["objective_checks"]
        if check["code"] == "compile_coverage"
    )
    assert gate["ok"] is False
    assert any("voxel(s)" in warning for warning in candidate.metadata["warnings"])


def test_reprise_s_arrete_si_le_budget_est_depasse(monkeypatch):
    source = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})
    first = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "1"})
    brief = Brief(prompt="test", symmetry=True, colors=("4",), max_pieces=1)
    candidate, calls = _compile_with_retry(
        monkeypatch,
        source,
        brief,
        first,
        first_report={"pieces": 99},
    )
    assert len(calls) == 1
    assert candidate.metadata["compilation_attempts"] == 1
    assert "compile_repairs" not in candidate.metadata.get("symmetry_transform", {})


def test_reprise_est_bornee_et_memorise_les_essais(monkeypatch):
    source = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})
    first = VoxelGrid({
        (0, 0, 0): "4", (1, 0, 0): "1", (2, 0, 0): "1",
    })
    brief = Brief(prompt="test", symmetry=True, colors=("4",))
    candidate, calls = _compile_with_retry(
        monkeypatch, source, brief, first, always_first=True
    )
    assert len(calls) == 4
    assert candidate.metadata["compilation_attempts"] == 4
    assert candidate.metadata["symmetry_transform"]["compile_repairs"] == 3
    assert candidate.evaluation["eligible"] is False


def test_grille_vide_ne_lance_pas_quatre_compilations_identiques(monkeypatch):
    candidate, calls = _compile_with_retry(
        monkeypatch,
        VoxelGrid(),
        Brief(prompt="test", symmetry=True),
        VoxelGrid(),
    )
    assert len(calls) == 1
    assert candidate.metadata["compilation_attempts"] == 1
    assert candidate.evaluation["eligible"] is False
    assert any("sans changement" in warning for warning in candidate.metadata["warnings"])


def test_perte_de_source_impose_un_statut_degraded_meme_si_eligible():
    candidate = Candidate(
        id="source-loss",
        kind="template",
        metadata={"source_loss": True, "warnings": []},
        report={"removed_cells": 2, "coverage_vs_source": 0.5},
        evaluation={
            "valid": True,
            "eligible": True,
            "selection_score": 0.9,
            "objective_checks": [],
        },
    )
    best, status, reason = _select([candidate], [])
    assert best is candidate
    assert status == "degraded"
    assert "perte de volume source" in reason
    assert "post mirror-union" in reason
    assert "removed_cells=2" in reason


def test_max_height_un_desactive_le_cap_et_le_mesure_sur_le_modele():
    grid = VoxelGrid().box(0, 0, 0, 2, 1, 1, "4")
    brief = Brief(prompt="test", max_height=1)
    candidate = Candidate(id="height-1", kind="template", metadata={"warnings": []})
    result = _compile_and_evaluate(
        candidate, brief, grid, "height-1", _retry_options(tile_cap=True)
    )
    assert result.error is None
    assert result.metadata["brickify_options"]["tile_cap"] is False
    assert result.report["tile_cap_count"] == 0
    assert voxel.from_model(result.model).size()[1] == 1
    checks = {c["code"]: c["ok"] for c in result.evaluation["objective_checks"]}
    assert checks["max_height"] is True
    assert any("max_height=1" in warning for warning in result.metadata["warnings"])


def test_budget_gate_optimise_les_options_sans_perte(monkeypatch):
    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(prompt=prompt, category="brick")),
    )

    result = generate_set(
        "une brique",
        GenerationConfig(use_llm=False, max_pieces=4, gate_max_pieces=True),
    )

    assert result.status == "ok"
    assert result.best is not None
    assert result.best.id.startswith("budget-template-0-options-")
    assert result.best.report["pieces_total"] <= 4
    assert result.best.metadata["source_loss"] is False
    assert result.best.metadata["budget"]["method"] == "options"
    assert result.best.evaluation["eligible"] is True
    # La recherche explore bien plusieurs pavages, pas seulement le premier
    # candidat qui passe sous la borne.
    assert any(
        candidate.metadata.get("budget", {}).get("preset") == "stack_no_tile_cap"
        for candidate in result.candidates
    )


def test_budget_search_est_ignoree_si_un_candidat_valide_est_dans_le_budget(monkeypatch):
    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(prompt=prompt, category="brick")),
    )

    result = generate_set(
        "une brique",
        GenerationConfig(use_llm=False, max_pieces=5, gate_max_pieces=True),
    )

    assert result.status == "ok"
    assert [candidate.id for candidate in result.candidates] == ["template-0"]
    assert result.best is not None and result.best.id == "template-0"
    assert result.best.report["pieces_total"] == 5


def test_budget_resampling_est_explicitement_degrade_et_mesure(monkeypatch):
    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(prompt=prompt, category="brick")),
    )

    result = generate_set(
        "une brique",
        GenerationConfig(use_llm=False, max_pieces=1, gate_max_pieces=True),
    )

    assert result.status == "degraded"
    assert result.best is not None
    budget = result.best.metadata["budget"]
    assert budget["method"] == "area_majority_resample"
    assert 0.08 <= budget["voxel_retention"] < 1.0
    assert budget["color_retention"] >= 0.80
    assert result.best.metadata["source_loss"] is True
    assert result.best.report["source_loss"] is True
    assert result.best.report["pieces_total"] <= 1
    assert "rééchantillonnage budget avec perte de détail mesurée" in result.selection_reason
    assert "détails sémantiques non garantis" in result.selection_reason


def test_budget_strict_refuse_les_mesures_absentes_booleennes_ou_avec_perte():
    base_report = {
        "pieces_total": 10,
        "coverage": 1.0,
        "coverage_vs_source": 1.0,
        "gap_count": 0,
        "removed_cells": 0,
        "retry_dropped_voxels": 0,
    }

    def candidate(report, source_loss=False):
        return Candidate(
            id="budget-test",
            kind="template",
            metadata={"source_loss": source_loss},
            report=report,
            evaluation={"eligible": True},
        )

    assert _strict_budget_candidate(candidate(dict(base_report)), 10)
    assert not _strict_budget_candidate(candidate(dict(base_report)), 9)
    assert not _strict_budget_candidate(candidate(dict(base_report), source_loss=True), 10)
    assert not _strict_budget_candidate(
        Candidate(
            id="budget-sans-mesure-source",
            kind="template",
            report=dict(base_report),
            evaluation={"eligible": True},
        ),
        10,
    )

    missing = object()
    invalid_values = {
        "coverage": (missing, None, True),
        "coverage_vs_source": (missing, None, True, 0.999999),
        "gap_count": (missing, None, False, 1),
        "removed_cells": (missing, None, False, 1),
        "retry_dropped_voxels": (missing, None, False, 1),
    }
    for key, values in invalid_values.items():
        for value in values:
            report = dict(base_report)
            if value is missing:
                report.pop(key)
            else:
                report[key] = value
            assert not _strict_budget_candidate(candidate(report), 10), (key, value)


def test_budget_search_refuse_un_parent_ayant_deja_perdu_des_voxels(monkeypatch):
    brief = Brief(prompt="test", category="brick", max_pieces=4)
    config = GenerationConfig(use_llm=False, max_pieces=4, gate_max_pieces=True)
    parent = Candidate(
        id="template-0",
        kind="template",
        grid=tiny_grid(),
        metadata={"source_loss": True},
        report={
            "pieces": 5,
            "coverage": 1.0,
            "coverage_vs_source": 1 / 3,
            "gap_count": 0,
            "removed_cells": 0,
            "retry_dropped_voxels": 2,
        },
        evaluation={"valid": True, "eligible": False},
    )

    def forbidden_compile(*args, **kwargs):
        raise AssertionError("un parent avec perte ne doit pas être recompilé")

    monkeypatch.setattr(generation_mod, "_compile_budget_variant", forbidden_compile)
    warnings = []
    assert _budget_search_candidates(brief, config, [parent], warnings) == []
    # Même un flag parent faux ne doit pas masquer les mesures de perte.
    parent.metadata["source_loss"] = False
    assert _budget_search_candidates(brief, config, [parent], warnings) == []
    assert warnings == []


def test_budget_variantes_llm_ne_comptent_pas_une_seconde_fois_usage_provider():
    parent = Candidate(
        id="llm-0",
        kind="llm",
        metadata={
            "model": "fake-model",
            "llm_calls": 2,
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )
    variant = Candidate(
        id="budget-llm-0-options-stack",
        kind="llm",
        metadata={**parent.metadata, "budget_parent_id": parent.id},
    )

    usage = _aggregate_usage([parent, variant])

    assert usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "llm_calls": 2,
        "models": ["fake-model"],
    }


def test_budget_phase_echelle_regenere_un_gabarit_et_mesure_sa_compilation(monkeypatch):
    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(prompt=prompt, category="house")),
    )
    calls = []
    initial_grid = tiny_grid()
    scaled_grid = VoxelGrid({(0, 0, 0): "4", (1, 0, 0): "4"})

    def fake_design(category, *, width=None, height=None, depth=None,
                    palette=None, features=(), seed=0):
        calls.append({
            "category": category, "width": width, "height": height,
            "depth": depth, "seed": seed,
        })
        grid = initial_grid if (width, height, depth) == (20, 27, 16) else scaled_grid
        metadata = fake_design_metadata(category, seed=seed, features=features)
        metadata["parameters"] = {"width": width, "height": height, "depth": depth}
        metadata["bounds"] = {"size": grid.size(), "voxels": grid.count()}
        return grid, metadata

    monkeypatch.setattr(designs, "make_design", fake_design)
    result = generate_set(
        "une maison",
        GenerationConfig(
            use_llm=False, candidates=1, max_pieces=2, gate_max_pieces=True,
        ),
    )

    assert result.status == "ok"
    assert result.best is not None
    assert result.best.metadata["budget"]["method"] == "template_scale"
    assert result.best.metadata["budget"]["scale"] == 0.9
    assert result.best.metadata["source_loss"] is False
    assert result.best.report["coverage_vs_source"] == 1.0
    assert result.best.report["pieces_total"] <= 2
    assert calls[0]["seed"] == 0
    assert calls[1:]
    assert {call["seed"] for call in calls[1:]} == {2}
    assert any("échelle réduite" in warning for warning in result.warnings)


def test_budget_attempt_summary_conserve_les_erreurs_et_reste_borne():
    summary = _budget_attempt_summary([
        Candidate(id="budget-bad", kind="template", error="x" * 5_000),
    ])

    assert "aucune variante mesurée" in summary
    assert "1 erreur(s) d'essai" in summary
    assert "budget-bad" in summary
    assert len(summary) <= 2_000
