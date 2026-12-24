#!/usr/bin/env python3
"""Tests de sécurité de la DSL JSON et de ses runners.

Couvre : rejet du Python (comme JSON invalide), rejet des DSL malveillantes
(opérations/clés inconnues, types invalides, nombres non finis, coordonnées
excessives, budgets dépassés avant et après allocation), absence de tout
mécanisme d'exécution dynamique dans les sources, resource limits et
métadonnées de generate() sans code Python.

Lancer : uv run --no-project --with pytest --with pillow python -m pytest tests/test_dsl_security.py -q
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))

import dsl                             # noqa: E402
import text_to_voxel                   # noqa: E402
import voxel_runner                    # noqa: E402
from config import (                   # noqa: E402
    MAX_ABS_COORDINATE, MAX_DIM, MAX_DSL_OPS, MAX_OPERATION_CELLS,
)
from voxel import VoxelGrid            # noqa: E402


def _box(w=2, h=2, d=2, **extra):
    args = {"x": 0, "y": 0, "z": 0, "w": w, "h": h, "d": d, "color": "4"}
    args.update(extra)
    return {"op": "box", "args": args}


def _spec(*ops):
    return {"version": 1, "ops": list(ops)}


# --------------------------------------------------------------------------- #
# DSL valide
# --------------------------------------------------------------------------- #

def test_dsl_valide_box():
    grid = dsl.execute(_spec(_box(4, 3, 2)))
    assert grid.count() == 24
    assert grid.size() == (4, 3, 2)


def test_dsl_valide_primitives_et_normalize():
    grid = dsl.execute(_spec(
        {"op": "cylinder", "args": {"cx": 5, "cz": 5, "y0": 0, "y1": 6, "r": 2,
                                    "color": "15"}},
        {"op": "cone", "args": {"cx": 5, "cz": 5, "y0": 6, "y1": 9, "r0": 2,
                                "r1": 0.5, "color": "4"}},
        {"op": "ellipsoid", "args": {"cx": 20, "cy": 2, "cz": 20, "rx": 2,
                                     "ry": 2, "rz": 2, "color": "2"}},
        {"op": "paint_box", "args": {"x": 0, "y": 0, "z": 0, "w": 1, "h": 1,
                                     "d": 1, "color": "0"}},
        {"op": "erase", "args": {"x": 30, "y": 0, "z": 30, "w": 1, "h": 1, "d": 1}},
        {"op": "translate", "args": {"dx": 3, "dy": 1, "dz": 2}},
        {"op": "normalize", "args": {}},
    ))
    assert grid.count() > 0
    lo, _hi = grid.bounds()
    assert lo == (0, 0, 0)


def test_dsl_mirror_x_fait_union():
    grid = dsl.execute(_spec(
        _box(2, 2, 2),
        {"op": "mirror_x", "args": {"at": 5}},
    ))
    assert grid.count() == 16
    assert grid.size() == (6, 2, 2)


def test_dsl_defauts_remplis():
    norm = dsl.validate_spec(_spec({"op": "box", "args": {
        "x": 0, "y": 0, "z": 0, "w": 2, "h": 2, "d": 2}}))
    assert norm["ops"][0]["args"]["color"] == "4"
    norm = dsl.validate_spec(_spec({"op": "shell", "args": {}}))
    assert norm["ops"][0]["args"]["thickness"] == 1


def test_parse_spec_accepte_objet_et_texte():
    obj = _spec(_box())
    assert dsl.parse_spec(obj)["version"] == 1
    assert dsl.parse_spec(json.dumps(obj))["version"] == 1


# --------------------------------------------------------------------------- #
# Python rejeté comme JSON invalide
# --------------------------------------------------------------------------- #

PYTHON_PAYLOADS = [
    "import os\nos.system('id')",
    "def build():\n    return g.normalize()",
    "__import__('subprocess').run(['id'])",
    "open('/etc/passwd').read()",
    "eval('__import__(\"os\")')",
    "g = VoxelGrid(); g.box(0,0,0,2,2,2,'4')",
]


@pytest.mark.parametrize("payload", PYTHON_PAYLOADS)
def test_python_rejete_comme_json_invalide(payload):
    with pytest.raises(dsl.SpecError, match="JSON invalide"):
        dsl.parse_spec(payload)


@pytest.mark.parametrize("payload", PYTHON_PAYLOADS)
def test_extract_spec_rejete_python(payload):
    with pytest.raises(dsl.SpecError):
        text_to_voxel.extract_spec(payload)


def test_extract_spec_bloc_json_et_prose():
    spec = _spec(_box())
    text = "Voici la spec :\n```json\n" + json.dumps(spec) + "\n```\nVoilà."
    assert text_to_voxel.extract_spec(text)["ops"][0]["op"] == "box"
    # prose autour de l'objet, sans bloc
    assert text_to_voxel.extract_spec("réponse: " + json.dumps(spec))["version"] == 1


def test_runner_refuse_cle_code():
    res = voxel_runner.run({"name": "x", "code": "import os\nos.system('id')"})
    assert res["ok"] is False
    assert "code" in res["error"]


def test_runner_refuse_dsl_texte_python():
    res = voxel_runner.run({"name": "x", "dsl": "import os"})
    assert res["ok"] is False


def test_runner_fichier_spec_python(tmp_path):
    """Un fichier spec contenant du Python est rejeté par le sous-processus."""
    spec_path = tmp_path / "spec.json"
    res_path = tmp_path / "result.json"
    spec_path.write_text("import os\nos.system('id')")
    proc = subprocess.run(
        [sys.executable, str(PROJECT / "tools" / "voxel_runner.py"),
         str(spec_path), str(res_path)],
        capture_output=True, text=True, cwd=str(PROJECT), timeout=60)
    assert proc.returncode == 0
    out = json.loads(res_path.read_text())
    assert out["ok"] is False
    assert "JSON invalide" in out["error"]


def test_run_spec_bout_en_bout():
    res = text_to_voxel.run_spec(_spec(_box(4, 3, 2), {"op": "normalize", "args": {}}),
                                 "test-dsl")
    assert res["ok"] is True
    assert res["stats"]["voxels"] == 24
    grid = VoxelGrid.from_dict(res["grid"])
    assert grid.count() == 24


def test_run_spec_transmet_erreur_runner():
    res = text_to_voxel.run_spec(_spec(_box(96, 96, 96)), "test-dsl")
    assert res["ok"] is False
    assert "budget" in res["error"]


# --------------------------------------------------------------------------- #
# DSL malveillante ou hors schéma
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("op", ["exec", "eval", "system", "__import__", "open",
                                "compile", "Box", " box", ""])
def test_operation_inconnue_refusee(op):
    with pytest.raises(dsl.SpecError, match="opération inconnue"):
        dsl.validate_spec(_spec({"op": op, "args": {}}))


def test_cles_inconnues_refusees():
    with pytest.raises(dsl.SpecError, match="clés invalides"):
        dsl.validate_spec({"version": 1, "ops": [_box()], "code": "import os"})
    with pytest.raises(dsl.SpecError, match="clés invalides"):
        dsl.validate_spec(_spec({"op": "box", "args": {
            "x": 0, "y": 0, "z": 0, "w": 2, "h": 2, "d": 2}, "extra": 1}))
    with pytest.raises(dsl.SpecError, match="arguments inconnus"):
        dsl.validate_spec(_spec({"op": "box", "args": {
            "x": 0, "y": 0, "z": 0, "w": 2, "h": 2, "d": 2, "color": "4",
            "scope": "__import__"}}))
    with pytest.raises(dsl.SpecError, match="clés invalides"):
        dsl.validate_spec(_spec({"op": "box", "args": {}, "args2": {}}))


def test_version_incorrecte_refusee():
    for version in (2, 0, "1", True, None, 1.0):
        with pytest.raises(dsl.SpecError, match="version"):
            dsl.validate_spec({"version": version, "ops": [_box()]})


def test_types_invalides_refuses():
    # booléen pris pour un entier (JSON true)
    with pytest.raises(dsl.SpecError, match="bool"):
        dsl.parse_spec('{"version": 1, "ops": [{"op": "box", "args": '
                       '{"x": 0, "y": 0, "z": 0, "w": true, "h": 2, "d": 2}}]}')
    with pytest.raises(dsl.SpecError, match="bool"):
        dsl.validate_spec(_spec(_box(w=True)))
    # chaîne pour un entier, null pour un requis, flottant pour un entier
    with pytest.raises(dsl.SpecError):
        dsl.validate_spec(_spec(_box(w="2")))
    with pytest.raises(dsl.SpecError):
        dsl.validate_spec(_spec(_box(w=None)))
    with pytest.raises(dsl.SpecError):
        dsl.validate_spec(_spec(_box(w=2.5)))
    # couleur invalide
    with pytest.raises(dsl.SpecError, match="couleur"):
        dsl.validate_spec(_spec(_box(color="rouge")))
    with pytest.raises(dsl.SpecError, match="couleur"):
        dsl.validate_spec(_spec(_box(color=4)))
    # args non objet
    with pytest.raises(dsl.SpecError):
        dsl.validate_spec(_spec({"op": "box", "args": []}))


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_nombres_non_finis_refuses(literal):
    text = ('{"version": 1, "ops": [{"op": "cylinder", "args": {"cx": %s, '
            '"cz": 0, "y0": 0, "y1": 2, "r": 1}}]}' % literal)
    with pytest.raises(dsl.SpecError, match="non fini"):
        dsl.parse_spec(text)


def test_debordement_flottant_refuse():
    # 1e999 déborde en inf à la lecture JSON : refusé par le contrôle de finitude
    text = ('{"version": 1, "ops": [{"op": "cylinder", "args": {"cx": 0, '
            '"cz": 0, "y0": 0, "y1": 2, "r": 1e999}}]}')
    with pytest.raises(dsl.SpecError, match="fini"):
        dsl.parse_spec(text)
    with pytest.raises(dsl.SpecError, match="fini"):
        dsl.validate_spec(_spec({"op": "cylinder", "args": {
            "cx": 0, "cz": 0, "y0": 0, "y1": 2, "r": float("inf")}}))
    with pytest.raises(dsl.SpecError, match="fini"):
        dsl.validate_spec(_spec({"op": "cylinder", "args": {
            "cx": 0, "cz": 0, "y0": 0, "y1": 2, "r": float("nan")}}))


def test_cles_dupliquees_refusees():
    text = ('{"version": 1, "version": 1, "ops": '
            '[{"op": "normalize", "args": {}}]}')
    with pytest.raises(dsl.SpecError, match="dupliquée"):
        dsl.parse_spec(text)


def test_coordonnees_et_dimensions_excessives_refusees():
    with pytest.raises(dsl.SpecError, match="hors limites"):
        dsl.validate_spec(_spec(_box(x=MAX_ABS_COORDINATE + 1)))
    with pytest.raises(dsl.SpecError, match="hors limites"):
        dsl.validate_spec(_spec(_box(x=-MAX_ABS_COORDINATE - 1)))
    with pytest.raises(dsl.SpecError, match="hors limites"):
        dsl.validate_spec(_spec(_box(w=MAX_DIM + 1)))
    with pytest.raises(dsl.SpecError, match="hors limites"):
        dsl.validate_spec(_spec(_box(w=0)))
    with pytest.raises(dsl.SpecError, match="hors limites"):
        dsl.validate_spec(_spec({"op": "cylinder", "args": {
            "cx": 0, "cz": 0, "y0": 0, "y1": 2, "r": MAX_DIM + 1}}))
    with pytest.raises(dsl.SpecError, match="y1"):
        dsl.validate_spec(_spec({"op": "cylinder", "args": {
            "cx": 0, "cz": 0, "y0": 5, "y1": 5, "r": 1}}))
    with pytest.raises(dsl.SpecError, match="hauteur"):
        dsl.validate_spec(_spec({"op": "cone", "args": {
            "cx": 0, "cz": 0, "y0": 0, "y1": MAX_DIM + 1, "r0": 1, "r1": 0}}))


def test_trop_d_operations_refuse():
    with pytest.raises(dsl.SpecError, match="opérations"):
        dsl.validate_spec(_spec(*[{"op": "normalize", "args": {}}] *
                                 (MAX_DSL_OPS + 1)))
    with pytest.raises(dsl.SpecError, match="opérations"):
        dsl.validate_spec({"version": 1, "ops": []})


def test_budget_refuse_avant_allocation():
    """La validation statique refuse une opération trop coûteuse SANS allouer."""
    huge = _spec(_box(MAX_DIM, MAX_DIM, MAX_DIM))  # 96^3 = 884736 cellules
    with pytest.raises(dsl.SpecError, match="avant allocation"):
        dsl.validate_spec(huge)
    # et execute() ne commence même pas : aucune grille n'est construite
    with pytest.raises(dsl.SpecError, match="avant allocation"):
        dsl.execute(huge)
    cost = dsl.estimate_cells(_box(MAX_DIM, MAX_DIM, MAX_DIM), 0)
    assert cost > MAX_OPERATION_CELLS


def test_budget_refuse_apres_chaque_operation():
    """Le cumul est contrôlé après chaque opération (pas seulement à la fin)."""
    step = _box(30, 30, 30)  # 27000 voxels, sous le budget unitaire
    ops = []
    for i in range(3):
        op = json.loads(json.dumps(step))
        op["args"]["x"] = i * 40
        ops.append(op)
    with pytest.raises(dsl.SpecError, match="après coup"):
        dsl.execute(_spec(*ops))
    # deux opérations passent, la troisième fait dépasser MAX_VOXELS
    grid = dsl.execute(_spec(*ops[:2]))
    assert grid.count() == 2 * 27000


def test_volume_trop_étendu_refuse_apres_operation():
    with pytest.raises(dsl.SpecError, match="par côté"):
        dsl.execute(_spec(
            _box(2, 2, 2),
            dict(_box(2, 2, 2), args=dict(_box()["args"], x=MAX_DIM + 10)),
        ))


def test_volume_vide_refuse_par_le_runner():
    res = voxel_runner.run({"name": "x", "dsl": _spec({"op": "normalize", "args": {}})})
    assert res["ok"] is False
    assert "vide" in res["error"]


def test_runner_spec_non_objet():
    assert voxel_runner.run(["not", "a", "dict"])["ok"] is False
    assert voxel_runner.run({"name": "x"})["ok"] is False  # dsl manquant


def test_spec_trop_volumineuse_refusee():
    with pytest.raises(dsl.SpecError, match="volumineux"):
        dsl.loads_protected(" " * (dsl.MAX_SPEC_CHARS + 1))


# --------------------------------------------------------------------------- #
# generate() : métadonnées sans code Python
# --------------------------------------------------------------------------- #

def test_generate_heuristique_meta():
    grid, meta = text_to_voxel.generate("une maison", use_llm=False, verbose=False)
    assert grid.count() > 0
    for key in ("mode", "rounds", "warning", "error", "spec"):
        assert key in meta
    assert meta["mode"] == "heuristique"
    assert meta["rounds"] == 0
    assert meta["spec"] is None
    assert "code" not in meta


def test_generate_prompt_trop_long_refuse():
    with pytest.raises(ValueError, match="trop long"):
        text_to_voxel.generate("x" * 5000, use_llm=False, verbose=False)
    with pytest.raises(ValueError, match="vide"):
        text_to_voxel.generate("   ", use_llm=False, verbose=False)


class _FakeClient:
    pass


def _patch_llm(monkeypatch, replies):
    """Remplace le client LLM par une suite de réponses factices."""
    monkeypatch.setattr(text_to_voxel, "_client", lambda: _FakeClient())
    iterator = iter(replies)
    monkeypatch.setattr(text_to_voxel, "_ask",
                        lambda client, messages, vision=False: next(iterator))


def test_generate_llm_dsl_valide(monkeypatch):
    _patch_llm(monkeypatch, [json.dumps(_spec(_box(4, 3, 2),
                                             {"op": "normalize", "args": {}}))])
    grid, meta = text_to_voxel.generate("un pavé", use_llm=True, verbose=False)
    assert meta["mode"] == "llm"
    assert meta["rounds"] == 1
    assert meta["error"] is None
    assert meta["spec"]["version"] == 1
    assert meta["spec"]["ops"][0]["op"] == "box"
    assert grid.count() == 24
    # jamais de code Python dans les métadonnées
    assert "code" not in meta
    assert "import" not in json.dumps(meta)


def test_generate_llm_python_rejete_puis_secours(monkeypatch):
    _patch_llm(monkeypatch, ["import os\nos.system('id')"] * 4)
    grid, meta = text_to_voxel.generate("une maison", use_llm=True, verbose=False)
    assert meta["mode"] == "heuristique-apres-erreur"
    assert meta["rounds"] == 4
    assert "JSON invalide" in meta["error"]
    assert meta["spec"] is None
    assert meta["warning"]
    assert "code" not in meta
    assert "os.system" not in json.dumps(meta)
    assert grid.count() > 0  # repli heuristique


def test_generate_llm_corrige_apres_erreur(monkeypatch):
    _patch_llm(monkeypatch, [
        "def build(): pass",                       # tour 1 : Python → refusé
        json.dumps(_spec(_box(2, 2, 2))),          # tour 2 : DSL valide
    ])
    grid, meta = text_to_voxel.generate("un pavé", use_llm=True, verbose=False)
    assert meta["mode"] == "llm"
    assert meta["rounds"] == 2
    assert grid.count() == 8


# --------------------------------------------------------------------------- #
# Resource limits du runner
# --------------------------------------------------------------------------- #

def test_resource_limits_appliquees_en_sous_processus():
    code = (
        "import sys, resource; sys.path.insert(0, 'tools');"
        "import dsl; dsl.apply_resource_limits();"
        "soft, hard = resource.getrlimit(resource.RLIMIT_AS);"
        "print(int(soft == hard and 0 < soft <= 512 * 1024 * 1024));"
        "cpu, _ = resource.getrlimit(resource.RLIMIT_CPU);"
        "print(int(0 < cpu <= 30))"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, cwd=str(PROJECT), timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["1", "1"]


def test_resource_limits_bornent_la_memoire():
    code = (
        "import sys; sys.path.insert(0, 'tools');"
        "import dsl; dsl.apply_resource_limits();"
        "try:"
        "    blob = bytearray(2 * 1024 * 1024 * 1024)"
        "except MemoryError:"
        "    print('borne')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, cwd=str(PROJECT), timeout=60)
    assert "borne" in proc.stdout or proc.returncode != 0


# --------------------------------------------------------------------------- #
# Absence de mécanisme d'exécution dynamique dans les sources
# --------------------------------------------------------------------------- #

SOURCE_FILES = [
    "src/legocad/dsl.py", "src/legocad/voxel_runner.py",
    "src/legocad/text_to_voxel.py", "src/legocad/sandbox_runner.py",
    "src/legocad/sandbox_exec.py", "src/legocad/mcp_server.py",
]

FORBIDDEN_PATTERNS = [
    r"(?<![\w.])exec\s*\(",       # exec(
    r"(?<![\w.])eval\s*\(",       # eval(
    r"exec_module",               # importlib exec_module
    r"__import__",                # import dynamique
    r"(?<![\w.])compile\s*\(",    # compile( (re.compile exclu par le lookbehind)
    r"importlib",
    r"\bshell\s*=\s*True",        # interpréteur de commandes
]


@pytest.mark.parametrize("relpath", SOURCE_FILES)
def test_aucun_exec_actif_dans_les_sources(relpath):
    source = (PROJECT / relpath).read_text()
    for pattern in FORBIDDEN_PATTERNS:
        match = re.search(pattern, source)
        assert match is None, f"{relpath}: pattern interdit {pattern!r} : {match.group(0)!r}"
