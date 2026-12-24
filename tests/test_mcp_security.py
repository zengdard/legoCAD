#!/usr/bin/env python3
"""Tests de sécurité du serveur MCP et du sandbox de construction structurée.

Couvre : import et outils sans fastmcp, suppression de build_from_script,
build_from_steps structuré (rejet de code, de clés inconnues, de types
invalides, de traversal), list_parts réparé (PARTS), safe_name/Resolve_inside
sur tous les chemins dérivés d'un name, session_undo qui réindexe après pop.

Lancer : uv run --no-project --with pytest --with pillow python -m pytest tests/test_mcp_security.py -q
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))

import mcp_server                      # noqa: E402
import sandbox_exec                    # noqa: E402
import sandbox_runner                  # noqa: E402


def _tool_fn(name):
    """Retourne la fonction Python d'un outil, avec ou sans fastmcp."""
    obj = getattr(mcp_server, name)
    if callable(obj):
        return obj
    fn = getattr(obj, "fn", None)  # fastmcp : FunctionTool.fn
    assert callable(fn), f"outil {name} non appelable"
    return fn


def _call(name, *args, **kwargs):
    return json.loads(_tool_fn(name)(*args, **kwargs))


def _brick(**kw):
    brick = {"part": "3005", "x": 0, "z": 0, "y": 0, "color": "4", "rot": 0}
    brick.update(kw)
    return brick


_CREATED: list[Path] = []


def _track(path) -> Path:
    p = Path(path)
    _CREATED.append(p)
    return p


@pytest.fixture(autouse=True)
def _cleanup_models():
    yield
    for p in _CREATED:
        p.unlink(missing_ok=True)
    _CREATED.clear()
    mcp_server._SESSION["model"] = None


# --------------------------------------------------------------------------- #
# fastmcp optionnel
# --------------------------------------------------------------------------- #

def test_import_sans_fastmcp_en_sous_processus():
    code = (
        "import sys; sys.modules['fastmcp'] = None;"
        "sys.path.insert(0, 'tools');"
        "import mcp_server;"
        "print('mcp_none:', mcp_server.mcp is None);"
        "print('rc:', mcp_server.main())"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, cwd=str(PROJECT), timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "mcp_none: True" in proc.stdout
    assert "rc: 2" in proc.stdout
    assert "pip install fastmcp" in proc.stderr


def test_outils_appelables_sans_fastmcp():
    if mcp_server.mcp is not None:
        pytest.skip("fastmcp installé : les outils sont enveloppés")
    # les fonctions restent de simples appelables
    assert callable(mcp_server.session_start)
    assert callable(mcp_server.build_from_steps)
    assert mcp_server.main() == 2


def test_main_message_clair_sans_fastmcp(capsys):
    if mcp_server.mcp is not None:
        pytest.skip("fastmcp installé")
    assert mcp_server.main() == 2
    err = capsys.readouterr().err
    assert "fastmcp" in err and "pip install fastmcp" in err


# --------------------------------------------------------------------------- #
# build_from_script supprimé, build_from_steps structuré
# --------------------------------------------------------------------------- #

def test_build_from_script_supprime():
    assert not hasattr(mcp_server, "build_from_script")
    assert hasattr(mcp_server, "build_from_steps")
    source = (PROJECT / "src" / "legocad" / "mcp_server.py").read_text()
    assert "build_from_script" not in source


def test_run_sandbox_refuse_cle_code_sans_processus():
    out = sandbox_exec.run_sandbox({"name": "x", "code": "import os"})
    assert out["ok"] is False
    assert "code" in out["error"]


def test_validate_build_spec_refuse_code_et_cles_inconnues():
    with pytest.raises(sandbox_runner.BuildSpecError, match="code"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "code": "import os", "steps": [[_brick()]]})
    with pytest.raises(sandbox_runner.BuildSpecError, match="clés inconnues"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick()]], "script": "import os"})


def test_validate_build_spec_types_invalides():
    # booléen pris pour un entier
    with pytest.raises(sandbox_runner.BuildSpecError, match="bool"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick(x=True)]]})
    # coordonnée excessive
    with pytest.raises(sandbox_runner.BuildSpecError, match="hors limites"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick(x=10 ** 6)]]})
    # rotation invalide
    with pytest.raises(sandbox_runner.BuildSpecError, match="rotation"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick(rot=45)]]})
    # identifiant de pièce dangereux (traversal vers les .dat)
    with pytest.raises(sandbox_runner.BuildSpecError, match="pièce"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick(part="../../etc/passwd")]]})
    with pytest.raises(sandbox_runner.BuildSpecError, match="pièce"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick(part="../3005")]]})
    # couleur invalide, clé de brique inconnue
    with pytest.raises(sandbox_runner.BuildSpecError, match="couleur"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick(color="rouge")]]})
    with pytest.raises(sandbox_runner.BuildSpecError, match="clés inconnues"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[dict(_brick(), scope="__import__")]]})


def test_validate_build_spec_budgets():
    with pytest.raises(sandbox_runner.BuildSpecError, match="étapes"):
        sandbox_runner.validate_build_spec({"name": "x", "steps": []})
    with pytest.raises(sandbox_runner.BuildSpecError, match="étapes"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick()]] * 65})
    with pytest.raises(sandbox_runner.BuildSpecError, match="briques"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[_brick()]] * 1 + [[_brick(x=i) for i in range(101)]]})
    with pytest.raises(sandbox_runner.BuildSpecError, match="600"):
        sandbox_runner.validate_build_spec(
            {"name": "x", "steps": [[dict(_brick(), x=i) for i in range(100)]
                                    for _ in range(7)]})


def test_validate_build_spec_name_traversal():
    for bad in ("../evil", "a/b", "..", "a" * 41, "nom avec espaces"):
        with pytest.raises(sandbox_runner.BuildSpecError):
            sandbox_runner.validate_build_spec(
                {"name": bad, "steps": [[_brick()]]})


def test_build_from_steps_bout_en_bout():
    out = _call("build_from_steps", "test-mcp-bfs", [
        [_brick(x=0), _brick(x=2, color="1")],
        [_brick(part="3020", x=0, y=3, color="2")],
    ])
    assert out["ok"] is True, out.get("error")
    assert out["n_bricks"] == 3
    ldr = _track(out["ldr"])
    assert ldr.parent == (PROJECT / "models").resolve()
    assert ldr.exists()
    assert out["parts_used"] == {"3005": 2, "3020": 1}


def test_build_from_steps_refuse_traversal_et_code():
    out = _call("build_from_steps", "../evil", [[_brick()]])
    assert out["ok"] is False
    # steps qui ne sont pas une liste structurée (du Python) : refusé
    out = _call("build_from_steps", "test-mcp-bfs", "import os")
    assert out["ok"] is False


# --------------------------------------------------------------------------- #
# list_parts réparé (PARTS manquant)
# --------------------------------------------------------------------------- #

def test_list_parts_fonctionne():
    out = _call("list_parts")
    assert len(out["parts"]) > 0
    assert len(out["colors"]) > 0
    for part in out["parts"][:5]:
        assert part["id"]
        assert part["desc"]
        assert len(part["footprint_studs"]) == 2
    ids = {p["id"] for p in out["parts"]}
    assert "3005" in ids


# --------------------------------------------------------------------------- #
# safe_name / resolve_inside sur tous les chemins dérivés d'un name
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("bad", ["../evil", "..", "a/b", "a\\b", "a" * 41,
                                 "/tmp/evil", "nom avec espaces"])
def test_generate_model_refuse_traversal(bad):
    out = _call("generate_model", {"name": bad, "steps": [[_brick()]]})
    assert "error" in out
    assert not (PROJECT / "models" / f"{bad}.ldr").exists()


@pytest.mark.parametrize("bad", ["../evil", "..", "a/b", "/tmp/evil"])
def test_outils_rendu_refusent_traversal(bad):
    for tool in ("build_screenshot", "render_preview", "render_video"):
        out = _call(tool, bad)
        assert out.get("ok") is False or "error" in out
    out = _call("session_start", bad)
    assert out["ok"] is False


def test_generate_model_bout_en_bout_et_chemin_contraint():
    out = _call("generate_model", {
        "name": "test-mcp-gm",
        "steps": [[_brick(x=0)], [_brick(x=2, y=0, color="1")]],
        "description": "commentaire de test",
    })
    assert "ldr_path" in out, out
    ldr = _track(out["ldr_path"])
    assert ldr.parent == (PROJECT / "models").resolve()
    assert ldr.name == "test-mcp-gm.ldr"
    assert out["n_bricks"] == 2
    assert ldr.exists()
    assert "commentaire de test" in ldr.read_text()


def test_generate_model_refuse_code_et_spec_invalide():
    out = _call("generate_model", {"name": "x", "code": "import os",
                                   "steps": [[_brick()]]})
    assert "error" in out
    out = _call("generate_model", {"name": "x", "steps": "import os"})
    assert "error" in out
    out = _call("generate_model", {"name": "x", "steps": [[_brick(x=True)]]})
    assert "error" in out


def test_session_save_chemin_contraint():
    out = _call("session_start", "test-mcp-session")
    assert out["ok"] is True
    _call("session_add_part", "3005", 0, 0, 0, "4", 0)
    out = _call("session_save")
    ldr = _track(out["ldr"])
    assert ldr.parent == (PROJECT / "models").resolve()
    assert ldr.name == "test-mcp-session.ldr"


def test_session_add_part_refuse_id_dangereux():
    _call("session_start", "test-mcp-session")
    out = _call("session_add_part", "../../etc/passwd", 0, 0)
    assert out["ok"] is False
    out = _call("session_add_part", "3005; rm -rf /", 0, 0)
    assert out["ok"] is False


# --------------------------------------------------------------------------- #
# session_undo : reindex après pop
# --------------------------------------------------------------------------- #

def test_session_undo_reindexe_occupancy():
    _call("session_start", "test-mcp-undo")
    _call("session_add_part", "3005", 0, 0, 0, "4", 0)
    _call("session_add_part", "3005", 2, 0, 0, "4", 0)
    out = _call("session_undo")
    assert out["ok"] is True
    assert out["n_bricks"] == 1
    # l'occupancy ne doit plus contenir de cellule fantôme : on peut re-poser
    # exactement au même endroit sans collision.
    out = _call("session_add_part", "3005", 2, 0, 0, "4", 0)
    assert out["ok"] is True, out
    assert out["n_bricks"] == 2


def test_session_undo_appelle_reindex():
    _call("session_start", "test-mcp-undo")
    _call("session_add_part", "3005", 0, 0, 0, "4", 0)
    model = mcp_server._SESSION["model"]
    calls = []
    original = model.reindex

    def spy():
        calls.append(1)
        original()

    model.reindex = spy  # espionne la méthode fournie par ldraw_model
    try:
        out = _call("session_undo")
        assert out["ok"] is True
        assert calls == [1]
    finally:
        del model.reindex


def test_session_undo_session_vide():
    _call("session_start", "test-mcp-undo")
    out = _call("session_undo")
    assert out["ok"] is False


def test_session_undo_reindexe_aussi_l_index_de_doublons():
    """reindex reconstruit occupancy ET _dup_index : après un pop, aucun
    index ne doit pointer vers la brique retirée."""
    _call("session_start", "test-mcp-undo")
    _call("session_add_part", "3005", 0, 0, 0, "4", 0)
    _call("session_add_part", "3005", 2, 0, 0, "4", 0)
    model = mcp_server._SESSION["model"]
    key = ("3005", 2, 0, 0, 0, "4")
    assert key in model._dup_index
    out = _call("session_undo")
    assert out["ok"] is True
    assert key not in model._dup_index
    assert all(i < len(model.bricks) for i in model._occupied.values())
    assert all(i < len(model.bricks) for i in model._dup_index.values())
    # re-poser au même endroit : ni collision fantôme ni doublon fantôme
    out = _call("session_add_part", "3005", 2, 0, 0, "4", 0)
    assert out["ok"] is True
    assert out["n_bricks"] == 2


# --------------------------------------------------------------------------- #
# Absence d'exec actif côté MCP / sandbox
# --------------------------------------------------------------------------- #

def test_mcp_server_sans_voie_dexecution_de_code():
    source = (PROJECT / "src" / "legocad" / "mcp_server.py").read_text()
    for pattern in (r"(?<![\w.])exec\s*\(", r"(?<![\w.])eval\s*\(",
                    "exec_module", "__import__", "importlib"):
        assert re.search(pattern, source) is None, pattern
    assert "run_sandbox" in source  # seul chemin de construction externalisé
