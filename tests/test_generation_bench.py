import hashlib
import json
import re
from pathlib import Path

import pytest

from legocad import designs, generation_bench
from legocad.voxel import VoxelGrid


ROOT = Path(__file__).resolve().parent.parent
_TEMPLATE_LIST_PROSE = re.compile(r"gabarits disponibles : [^.]*\.")


def _normalize_template_list_prose(value):
    """Ignore seulement la liste de catalogue dans les phrases de diagnostic.

    L'artefact historique reste intact lors de l'ajout d'une catégorie. La
    liste courante est vérifiée séparément et toutes les autres valeurs, y
    compris les mesures et le reste des messages, demeurent comparées à
    l'identique.
    """
    normalized = json.loads(json.dumps(value))
    if isinstance(normalized, dict):
        return {key: _normalize_template_list_prose(item)
                for key, item in normalized.items()}
    if isinstance(normalized, list):
        return [_normalize_template_list_prose(item) for item in normalized]
    if isinstance(normalized, str):
        return _TEMPLATE_LIST_PROSE.sub("gabarits disponibles : <catalogue>.", normalized)
    return normalized


def test_legacy_classifier_documente_son_biais():
    assert generation_bench.legacy_category("un château fort") == "house"
    assert generation_bench.legacy_category("une fusée") == "rocket"


def test_symmetry_mismatch():
    grid = VoxelGrid()
    grid.box(0, 0, 0, 3, 1, 1, "4")
    assert generation_bench.symmetry_mismatch(grid) == 0.0
    grid.add(5, 0, 0, "4")
    assert generation_bench.symmetry_mismatch(grid) > 0.0


def test_mesures_communes_utilisent_le_modele_compile():
    rows = generation_bench.load_suite(ROOT / "tests/prompts.jsonl")
    row = rows[0]
    source = generation_bench.text_to_voxel.heuristic(row["prompt"]).normalize()
    result = generation_bench.evaluate_legacy(row)
    assert result["measurement_grid"] == "compiled_model"
    assert result["source_voxels"] == source.count()
    assert result["voxels"] != result["source_voxels"]
    assert tuple(result["size"]) != source.size()


def test_legacy_suite_court():
    result = generation_bench.run_legacy_suite(ROOT / "tests/prompts.jsonl", limit=2)
    assert result["mode"] == "legacy-heuristic"
    assert result["summary"]["total"] == 2
    assert len(result["results"]) == 2
    assert result["manifest"]["prompt_suite_sha256"]
    assert result["manifest"]["catalog_sha256"]["data/pieces_catalog.json"]
    assert isinstance(result["manifest"]["runtime"]["ldraw"]["available"], bool)


def test_manifestes_enregistrent_les_options_et_la_comparaison_de_pipelines():
    legacy = generation_bench.run_legacy_suite(ROOT / "tests/prompts.jsonl", limit=1)
    hybrid = generation_bench.run_hybrid_offline_suite(
        ROOT / "tests/prompts.jsonl", limit=1, candidates=1
    )
    legacy_configuration = legacy["manifest"]["configuration"]
    hybrid_configuration = hybrid["manifest"]["configuration"]
    assert legacy["manifest"]["schema_version"] == 2
    assert hybrid["manifest"]["schema_version"] == 2
    assert generation_bench.BENCHMARK_SCHEMA_VERSION == 2
    legacy_options = legacy_configuration["brickify_options"]
    hybrid_options = hybrid_configuration["brickify_options"]
    assert legacy_options["preserve_colors"] == []
    assert legacy_options["preserve_symmetry_x"] is False
    assert legacy_configuration["option_sources"] == {}
    assert hybrid_options["preserve_colors"] is None
    assert hybrid_options["preserve_symmetry_x"] is None
    assert hybrid_configuration["option_sources"] == {
        "preserve_colors": "brief.colors (par prompt)",
        "preserve_symmetry_x": "brief.symmetry is True",
    }
    for result in (legacy, hybrid):
        comparison = result["manifest"]["comparison"]
        assert "pas une ablation" in comparison["scope"]
        assert "legacy preserve_colors=()" in comparison["intentional_difference"]
        assert "hybride preserve_colors=brief.colors" in comparison["intentional_difference"]


def test_baseline_versionnee_est_intacte():
    path = ROOT / "benchmarks/legacy-heuristic.json"
    data = json.loads(path.read_text())
    assert data["summary"]["total"] == 37
    assert len(data["results"]) == 37
    suite_hash = hashlib.sha256((ROOT / "tests/prompts.jsonl").read_bytes()).hexdigest()
    assert data["manifest"]["prompt_suite_sha256"] == suite_hash


def test_rejeu_legacy_reproduit_la_baseline_figée():
    data = json.loads((ROOT / "benchmarks/legacy-heuristic.json").read_text())
    replay = generation_bench.run_legacy_suite(ROOT / "tests/prompts.jsonl")
    # Les tuples Python deviennent des listes dans le JSON versionné.
    normalized = json.loads(json.dumps(replay["results"]))
    assert normalized == data["results"]
    for key, value in data["summary"].items():
        assert replay["summary"][key] == pytest.approx(value, abs=0.00005)


def test_rejeu_hybrid_offline_reproduit_la_reference_versionnee():
    data = json.loads((ROOT / "benchmarks/hybrid-offline.json").read_text())
    replay = generation_bench.run_hybrid_offline_suite(
        ROOT / "tests/prompts.jsonl", candidates=3
    )
    # Seule la liste de gabarits dans les phrases change avec le catalogue ;
    # elle est vérifiée exactement dans le test suivant. Tout le reste, y
    # compris les mesures et les autres messages, reste comparé à l'identique.
    normalized = _normalize_template_list_prose(replay["results"])
    expected = _normalize_template_list_prose(data["results"])
    assert normalized == expected
    for key in (
        "summary", "supported_summary", "strict_summary",
        "strict_supported_summary", "natural_strict_summary",
        "natural_strict_supported_summary", "symmetry_transformed_ids",
        "unsupported_ids",
    ):
        assert replay[key] == data[key], key
    assert replay["manifest"]["catalog_sha256"] == data["manifest"]["catalog_sha256"]


def test_erreur_sans_gabarit_liste_le_catalogue_reel():
    rows = generation_bench.load_suite(ROOT / "tests/prompts.jsonl")
    row = next(item for item in rows if item["id"] == "robot-01")
    result = generation_bench.evaluate_hybrid_offline(row, candidates=3)

    error = result["candidates"][0]["error"]
    match = re.search(r"gabarits disponibles : ([^.]+)\.", error)
    assert match is not None
    listed = set(match.group(1).split(", "))
    assert listed == set(designs.DESIGN_CATEGORIES)
    assert "train" in listed


def test_hybrid_offline_separe_mesures_comparables_et_strictes():
    result = generation_bench.run_hybrid_offline_suite(
        ROOT / "tests/prompts.jsonl", limit=2, candidates=1
    )
    assert result["summary"]["total"] == 2
    assert result["supported_summary"]["total"] == 2
    assert result["strict_summary"]["total"] == 2
    assert result["unsupported_ids"] == []
    assert "compiled-model-v2" in result["manifest"]["metric_schema"]["summary"]
    assert result["natural_strict_summary"]["total"] == 2
    assert result["natural_strict_supported_summary"]["total"] == 2
    assert result["manifest"]["catalog_sha256"]["data/pieces_catalog.json"]
    assert isinstance(result["manifest"]["runtime"]["ldraw"]["available"], bool)
    for row in result["results"]:
        assert row["checks"].keys() == row["strict_checks"].keys()
        assert row["supported"] is True


@pytest.mark.parametrize("prompt_id", ["robot-01", "other-01"])
def test_echec_sans_gabarit_ne_invente_pas_de_mesures(prompt_id):
    rows = generation_bench.load_suite(ROOT / "tests/prompts.jsonl")
    row = next(item for item in rows if item["id"] == prompt_id)
    result = generation_bench.evaluate_hybrid_offline(row, candidates=3)
    assert result["supported"] is False
    assert result["valid"] is False
    assert result["checks"]["category"] is False
    assert result["checks"]["max_width"] is True  # contrainte absente : vacuement vraie
    assert result["checks"]["max_pieces"] is False
    assert result["coverage"] is None
    assert len(result["candidates"]) == 1  # pas d'échecs dupliqués artificiels
    if prompt_id == "other-01":
        assert result["checks"]["colors"] is True  # aucune couleur demandée
    else:
        assert result["checks"]["colors"] is False


def test_categorie_hybride_compare_le_brief_pas_le_gabarit_choisi():
    rows = generation_bench.load_suite(ROOT / "tests/prompts.jsonl")
    row = next(item for item in rows if item["id"] == "animal-01")
    result = generation_bench.evaluate_hybrid_offline(row, candidates=1)
    assert result["predicted_category"] == "animal"
    assert result["design_category"] == "duck"
    assert result["expected"]["category"] == "animal"
    assert result["checks"]["category"] is True


def test_symetrie_naturelle_et_finale_sont_distinctes():
    rows = generation_bench.load_suite(ROOT / "tests/prompts.jsonl")
    row = next(item for item in rows if item["id"] == "car-02")
    result = generation_bench.evaluate_hybrid_offline(row, candidates=1)
    assert result["symmetry_transform"]["applied"] is True
    assert result["source_symmetry_mismatch"] > 0.0
    assert result["natural_strict_checks"]["symmetry"] is False
    assert result["strict_checks"]["symmetry"] is True
    assert result["strict_symmetry_mismatch"] == 0.0


def test_symmetry_stricte_suit_expect_meme_si_le_prompt_demande_l_inversion():
    """L2 : ne jamais recopier le check du brief dans le check strict final."""
    rows = generation_bench.load_suite(ROOT / "tests/prompts.jsonl")
    row = next(item for item in rows if item["id"] == "car-02")
    row = dict(row)
    row["expect"] = dict(row["expect"], symmetry=False)
    result = generation_bench.evaluate_hybrid_offline(row, candidates=1)

    assert result["strict_symmetry_mismatch"] == 0.0
    assert result["strict_checks"]["symmetry"] is False
    assert result["checks"]["symmetry"] is False


def test_resume_supported_ne_remplace_pas_le_resume_brut(monkeypatch):
    def fake_evaluate(row, candidates):
        checks = {"category": True, "colors": True, "max_pieces": True}
        return {
            "id": row["id"],
            "supported": row["id"] == "house-01",
            "valid": True,
            "checks": checks,
            "strict_checks": dict(checks),
            "natural_strict_checks": dict(checks),
            "symmetry_transform": None,
            "pieces": 10,
            "types": 2,
            "dominant_share": 0.5,
        }

    monkeypatch.setattr(generation_bench, "evaluate_hybrid_offline", fake_evaluate)
    result = generation_bench.run_hybrid_offline_suite(
        ROOT / "tests/prompts.jsonl", limit=2, candidates=1
    )
    assert result["summary"]["total"] == 2
    assert result["supported_summary"]["total"] == 1
    assert result["strict_summary"]["total"] == 2
    assert result["strict_supported_summary"]["total"] == 1
    assert result["natural_strict_summary"]["total"] == 2
    assert result["natural_strict_supported_summary"]["total"] == 1
    assert result["unsupported_ids"] == ["house-02"]
