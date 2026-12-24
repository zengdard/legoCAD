"""Tests de la CLI hybride, sans appel réseau ni artefact dans le clone."""
from __future__ import annotations

import json

import pytest

from legocad import brickify, generation_cli, make_model
from legocad.brief import Brief
from legocad.config import GenerateOptions
from legocad.generation import Candidate, GenerationResult
from legocad.voxel import VoxelGrid


def _generation(prompt: str, grid: VoxelGrid | None = None) -> GenerationResult:
    brief = Brief.from_prompt(prompt)
    best = None
    candidates = []
    if grid is not None:
        best = Candidate(
            id="template-0",
            kind="template",
            grid=grid,
            metadata={"warnings": []},
            report={"pieces": 12},
            evaluation={"valid": True, "eligible": True, "warnings": []},
        )
        candidates.append(best)
    return GenerationResult(
        brief=brief,
        candidates=candidates,
        best=best,
        status="ok" if best is not None else "failed",
        warnings=[],
        selection_reason="test",
        usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
               "llm_calls": 0, "models": []},
    )


def _tiny_grid() -> VoxelGrid:
    grid = VoxelGrid()
    grid.box(0, 0, 0, 2, 3, 2, "4")
    return grid


def test_build_from_prompt_compile_le_meilleur_et_propage_le_source(monkeypatch, tmp_path):
    prompt = "une brique rouge"
    monkeypatch.setattr(generation_cli, "generate_set", lambda value, config: _generation(value, _tiny_grid()))
    captured = {}

    def fake_run(options, generation_meta=None):
        captured["options"] = options
        captured["generation_meta"] = generation_meta
        return {"ok": True, "score": {"validity": {"valid": True}}}

    monkeypatch.setattr(make_model, "run", fake_run)
    vox = tmp_path / "brique.vox.json"
    result = generation_cli.build_from_prompt(
        prompt,
        GenerateOptions(name="brique", vox=str(vox), no_render=True, no_notice=True, json=True),
        generation_cli.GenerationConfig(use_llm=False),
    )

    assert result["ok"] is True
    assert result["source"]["mode"] == "template"
    assert vox.is_file()
    assert captured["options"].shape is None
    assert captured["options"].ldr is None
    assert captured["options"].image is None
    assert captured["generation_meta"]["prompt"] == prompt
    assert "prompt" not in captured["generation_meta"]["brief"]


def test_build_from_prompt_echec_ne_lance_pas_le_compilateur(monkeypatch, tmp_path):
    monkeypatch.setattr(generation_cli, "generate_set", lambda value, config: _generation(value))

    def forbidden_run(*args, **kwargs):
        raise AssertionError("make_model.run ne doit pas être appelé sans candidat")

    monkeypatch.setattr(make_model, "run", forbidden_run)
    result = generation_cli.build_from_prompt(
        "un robot",
        GenerateOptions(name="robot", vox=str(tmp_path / "robot.vox.json"), json=True),
        generation_cli.GenerationConfig(use_llm=False),
    )
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert result["generation"]["best_id"] is None
    assert "prompt" not in result["generation"]["brief"]


def test_build_from_prompt_refuse_un_candidat_sans_grille(monkeypatch, tmp_path):
    generation = _generation("une brique rouge")
    generation.best = Candidate(id="template-0", kind="template", grid=None)
    generation.candidates = [generation.best]
    monkeypatch.setattr(generation_cli, "generate_set", lambda *args: generation)
    monkeypatch.setattr(
        make_model, "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("compilation interdite")),
    )
    result = generation_cli.build_from_prompt(
        "une brique rouge",
        GenerateOptions(name="brique", vox=str(tmp_path / "brique.vox.json")),
        generation_cli.GenerationConfig(use_llm=False),
    )
    assert result["ok"] is False
    assert result["status"] == "failed"


def test_compilation_evaluee_et_livree_utilise_les_memes_options(monkeypatch, tmp_path):
    monkeypatch.setattr(make_model, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(make_model, "OUT_DIR", tmp_path / "out")
    real_generate = generation_cli.generate_set
    captured = {}

    def spy(prompt, config):
        result = real_generate(prompt, config)
        captured["result"] = result
        return result

    monkeypatch.setattr(generation_cli, "generate_set", spy)
    options = GenerateOptions(
        name="options",
        vox=str(tmp_path / "options.vox.json"),
        stack=True,
        studs=0.2,
        no_tiles=True,
        parts_per_step=7,
        no_render=True,
        no_notice=True,
        json=True,
    )
    result = generation_cli.build_from_prompt(
        "une maison rouge avec moins de 1500 pièces",
        options,
        generation_cli.GenerationConfig(use_llm=False, candidates=2, seed=0),
    )

    generation = captured["result"]
    best = generation.best
    compile_options = best.metadata["brickify_options"]
    assert compile_options["bond"] == "stack"
    assert compile_options["stud_rate"] == 0.2
    assert compile_options["tiles_on_top"] is False
    assert compile_options["max_parts_per_step"] == 7
    assert compile_options["preserve_colors"] == generation.brief.colors
    for key in ("pieces", "build_steps", "stud_pieces", "coverage", "islands", "min_stability"):
        assert result["bricks"].get(key) == best.report.get(key), key
    assert result["score"]["validity"]["valid"] is True


def test_livraison_reproduit_la_compilation_symmetrique(monkeypatch, tmp_path):
    monkeypatch.setattr(make_model, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(make_model, "OUT_DIR", tmp_path / "out")
    real_generate = generation_cli.generate_set
    captured = {}

    def spy(prompt, config):
        result = real_generate(prompt, config)
        captured["result"] = result
        return result

    monkeypatch.setattr(generation_cli, "generate_set", spy)
    result = generation_cli.build_from_prompt(
        "une voiture bleue symétrique avec 900 pièces maximum",
        GenerateOptions(
            name="symmetric",
            vox=str(tmp_path / "symmetric.vox.json"),
            no_render=True,
            no_notice=True,
            json=True,
        ),
        generation_cli.GenerationConfig(use_llm=False, candidates=1),
    )

    best = captured["result"].best
    assert 1 <= best.metadata["compilation_attempts"] <= 4
    assert best.metadata["brickify_options"]["preserve_symmetry_x"] is True
    assert best.evaluation["design"]["symmetry_mismatch"] == 0.0
    assert result["source"]["status"] == "ok"
    assert result["bricks"]["symmetry_x_requested"] is True
    for key in ("pieces", "coverage", "islands", "min_stability", "bounds"):
        assert result["bricks"].get(key) == best.report.get(key), key


def test_build_propage_un_cap_desactive_par_le_candidat(monkeypatch, tmp_path):
    generation = _generation("une brique rouge", _tiny_grid())
    generation.best.metadata["brickify_options"] = {"tile_cap": False}
    monkeypatch.setattr(generation_cli, "generate_set", lambda *args: generation)
    captured = {}

    def fake_run(options, generation_meta=None, *, brickify_options=None):
        captured["options"] = options
        captured["brickify_options"] = brickify_options
        return {"ok": True, "score": {"validity": {"valid": True}}}

    monkeypatch.setattr(make_model, "run", fake_run)
    result = generation_cli.build_from_prompt(
        "une brique rouge",
        GenerateOptions(name="height-1", vox=str(tmp_path / "height-1.vox.json")),
        generation_cli.GenerationConfig(use_llm=False),
    )
    assert result["ok"] is True
    assert captured["options"].no_tile_cap is True
    assert captured["brickify_options"].tile_cap is False


def test_main_transmet_toutes_les_options_hybrides(monkeypatch, capsys):
    captured = {}

    def fake_build(prompt, options, config):
        captured.update(prompt=prompt, options=options, config=config)
        return {
            "ok": True,
            "score": {"validity": {"valid": True}},
            "source": {"status": "ok"},
        }

    monkeypatch.setattr(generation_cli, "build_from_prompt", fake_build)
    code = generation_cli.main([
        "une maison rouge", "--name", "demo", "--candidates", "3",
        "--seed", "7", "--temperature", "0.8", "--max-rounds", "3",
        "--max-tokens", "1200", "--timeout", "12", "--width", "16",
        "--min-pieces", "10", "--max-pieces", "400",
        "--gate-max-pieces", "--physical-gate", "--physical-gate-allow-aliases",
        "--no-template", "--no-render", "--no-notice", "--json",
    ])
    payload = json.loads(capsys.readouterr().out)
    config = captured["config"]
    assert code == 0
    assert payload["ok"] is True
    assert captured["prompt"] == "une maison rouge"
    assert captured["options"].width == 16
    assert config.candidates == 3
    assert config.seed == 7
    assert config.temperature == 0.8
    assert config.max_rounds == 3
    assert config.max_tokens == 1200
    assert config.timeout == 12
    assert config.max_width == 16
    assert config.min_pieces == 10
    assert config.max_pieces == 400
    assert config.gate_max_pieces is True
    assert config.physical_gate is True
    assert config.physical_gate_allow_aliases is True
    assert config.include_templates is False
    assert config.use_llm is True


def test_main_json_erreur_de_configuration(monkeypatch, capsys):
    monkeypatch.setattr(
        generation_cli, "build_from_prompt",
        lambda *args: (_ for _ in ()).throw(AssertionError("ne doit pas être appelé")),
    )
    code = generation_cli.main(["une brique", "--candidates", "0", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["ok"] is False
    assert "candidates" in payload["error"]


def test_main_json_echec_generation_retourne_4(monkeypatch, capsys):
    monkeypatch.setattr(
        generation_cli, "build_from_prompt",
        lambda *args: {"ok": False, "status": "failed", "error": "aucun candidat"},
    )
    code = generation_cli.main(["un robot", "--no-llm", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 4
    assert payload["status"] == "failed"


def test_final_budget_gate_blocks_delivery_and_updates_report(monkeypatch, tmp_path):
    generation = _generation("une brique rouge", _tiny_grid())
    generation.brief.max_pieces = 1
    # Le rapport interne est dans le budget, seul le recomptage du LDR final
    # révèle le dépassement : la taxonomie ne doit pas rester sur « within ».
    generation.best.report["pieces"] = 1
    monkeypatch.setattr(generation_cli, "generate_set", lambda *args: generation)
    ldr = tmp_path / "final.ldr"
    line = "1 4 10 -24 10 1 0 0 0 1 0 0 0 1 3005.dat\n"
    ldr.write_text(line + line)
    report_path = tmp_path / "report.json"
    report_path.write_text("{}")

    def fake_run(options, generation_meta=None):
        return {
            "ok": True,
            "status": "ok",
            "ldr": str(ldr),
            "report": str(report_path),
            "warnings": [],
            "score": {"validity": {"valid": True}},
        }

    monkeypatch.setattr(make_model, "run", fake_run)
    result = generation_cli.build_from_prompt(
        "une brique rouge",
        GenerateOptions(
            name="budget", vox=str(tmp_path / "budget.vox.json"),
            no_render=True, no_notice=True, json=True,
        ),
        generation_cli.GenerationConfig(use_llm=False, gate_max_pieces=True),
    )

    assert result["ok"] is False and result["status"] == "failed"
    assert result["physical_gate"]["parts"] == 2
    assert result["physical_gate"]["measured"] is True
    assert result["physical_gate"]["physical_measured"] is False
    assert result["taxonomy"]["pieces_total"] == 2
    assert result["taxonomy"]["budget_status"] == "over"
    assert result["taxonomy"]["failure_category"] == "delivery_gate"
    saved = json.loads(report_path.read_text())
    assert saved["ok"] is False and saved["physical_gate"]["status"] == "invalid"
    assert saved["taxonomy"]["budget_status"] == "over"


def test_provenance_distincte_options_demandees_et_compilation_exacte(monkeypatch, tmp_path):
    monkeypatch.setattr(make_model, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(make_model, "OUT_DIR", tmp_path / "out")
    vox = tmp_path / "exact.vox.json"
    _tiny_grid().save(vox)
    requested = GenerateOptions(
        name="exact",
        vox=str(vox),
        stack=False,
        no_tile_cap=False,
        no_render=True,
        no_notice=True,
    )
    exact = brickify.BrickifyOptions(
        bond="stack",
        tile_cap=False,
        foundation=False,
        baseplate=False,
        slopes=False,
    )

    result = make_model.run(requested, brickify_options=exact)
    source = json.loads((tmp_path / "out" / "web" / "exact" / "source.json").read_text())

    assert result["ok"] is True
    assert source["options"]["stack"] is False
    assert source["options"]["no_tile_cap"] is False
    assert source["brickify_options"]["bond"] == "stack"
    assert source["brickify_options"]["tile_cap"] is False
    assert source["brickify_options"]["foundation"] is False
    assert source["brickify_options"]["baseplate"] is False
    assert source["brickify_options"]["slopes"] is False


def test_brickify_options_sont_validees_avant_le_mode_native(tmp_path):
    options = GenerateOptions(ldr_native=True, ldr=str(tmp_path / "missing.ldr"))

    with pytest.raises(ValueError, match="instance de BrickifyOptions"):
        make_model.run(options, brickify_options=object())
    with pytest.raises(ValueError, match="incompatible avec ldr_native"):
        make_model.run(options, brickify_options=brickify.BrickifyOptions())


def test_grid_from_args_refuse_explicitement_width_sur_un_train_fixe():
    options = GenerateOptions(shape="train", width=20)
    with pytest.raises(ValueError, match="--width non supporté.*train"):
        make_model._grid_from_args(options)
