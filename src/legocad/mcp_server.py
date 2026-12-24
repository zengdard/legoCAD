#!/usr/bin/env python3
"""Serveur MCP "text2legocad" : expose la génération de sets LEGO et le
rendu vidéo à n'importe quel client MCP (Claude, DeepSeek, etc.).

Lancer : python3 tools/mcp_server.py          (stdio)
       : python3 tools/mcp_server.py --http 8377

Sécurité : plus aucune voie d'exécution de code fourni par un LLM. La
construction se fait par specs STRUCTURÉES (build_from_steps / generate_model)
validées puis posées brique par brique. Tous les chemins dérivés d'un "name"
passent par safe_name/resolve_inside. fastmcp est optionnel à l'import : sans
lui, les fonctions restent importables (tests, usage bibliothèque) et main()
explique comment l'installer.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from legocad.paths import MODELS_DIR, RENDERS_DIR

try:
    from fastmcp import FastMCP
except ImportError:
    FastMCP = None  # optionnel : voir main()

from legocad.ldraw_model import (
    COLORS, PARTS, CollisionError, LDrawModel, UnknownPartError,
)
from legocad import parts_index
from legocad import render as rend
from legocad.security import resolve_inside, safe_name

if FastMCP is not None:
    mcp = FastMCP("text2legocad")
    _tool = mcp.tool
else:
    mcp = None

    def _tool(fn=None, **_kwargs):
        """Décorateur neutre quand fastmcp est absent : la fonction reste
        appelable directement (tests, usage hors serveur)."""
        if fn is None:
            return lambda f: f
        return fn


_PART_ID_RE = re.compile(r"^[0-9][A-Za-z0-9]{0,31}$")


def _path_error(exc: ValueError) -> str:
    return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


def _model_path(name: str, suffix: str = ".ldr") -> Path:
    """Chemin models/<name><suffix> validé (safe_name + resolve_inside)."""
    return resolve_inside(MODELS_DIR, name, suffix)


def _render_path(name: str, suffix: str = ".png") -> Path:
    return resolve_inside(RENDERS_DIR, name, suffix)


# ---------------------------------------------------------------------- #
# Session de construction itérative (workflow à la FreeCAD MCP) :
# le LLM pose les briques appel par appel, avec erreur immédiate et
# screenshot de l'état courant comme feedback visuel.

_SESSION: dict = {"model": None}


def _session() -> LDrawModel:
    if _SESSION["model"] is None:
        raise ValueError("Aucune session : appelle d'abord session_start.")
    return _SESSION["model"]


def _session_path() -> Path:
    return _model_path(_session().name, "_session.ldr")


def _session_flush() -> str:
    p = _session_path()
    _session().save(p)
    return str(p)


@_tool
def session_start(name: str = "session") -> str:
    """Démarre une nouvelle session de construction (vide la session précédente).
    Construis ensuite brique par brique avec session_add_part."""
    try:
        safe = safe_name(name, "session")
    except ValueError as exc:
        return _path_error(exc)
    _SESSION["model"] = LDrawModel(safe)
    return json.dumps({"ok": True, "name": safe, "message":
                       "Session démarrée. Pose les briques avec session_add_part, "
                       "termine par session_save puis render_video."})


@_tool
def session_add_part(part_id: str, x: int, z: int, y: int = 0,
                     color: str = "4", rot: int = 0) -> str:
    """Pose UNE brique dans la session en cours.
    - part_id : id LDraw exact (trouvé via search_parts)
    - x, z : position en studs du coin de la pièce (avant rotation)
    - y : niveau vertical en PLAQUES (1 brique = 3, 1 plaque = 1)
    - color : code couleur LDraw (ex "4" rouge, "15" blanc, "2" vert, "0" noir)
    - rot : 0, 90, 180 ou 270
    En cas d'erreur (collision, pièce inconnue), corrige et réessaie : la
    session n'est pas perdue."""
    if not isinstance(part_id, str) or not _PART_ID_RE.fullmatch(part_id):
        return json.dumps({"ok": False,
                           "error": f"identifiant de pièce invalide : {part_id!r}"})
    try:
        brick = _session().place(part_id, x, z, y, color, rot)
    except (CollisionError, UnknownPartError, ValueError) as e:
        return json.dumps({"ok": False, "error": str(e)})
    return json.dumps({"ok": True, "brick": brick,
                       "n_bricks": len(_session().bricks),
                       "warnings": _session().warnings[-3:]})


@_tool
def session_add_step() -> str:
    """Termine l'étape de construction en cours (visible dans la vidéo)."""
    _session().add_step()
    return json.dumps({"ok": True, "n_bricks": len(_session().bricks)})


@_tool
def session_undo() -> str:
    """Annule la dernière brique posée."""
    m = _session()
    if not m.bricks:
        return json.dumps({"ok": False, "error": "Session vide"})
    b = m.bricks.pop()
    # Reconstruit l'occupancy ET l'index de doublons à partir des briques
    # restantes (LDrawModel.reindex, ajouté côté ldraw_model) : sans cela les
    # index pointeraient vers de mauvais indices après le pop. La table des
    # hauteurs n'est pas dupliquée ici.
    m.reindex()
    return json.dumps({"ok": True, "removed": b, "n_bricks": len(m.bricks)})


@_tool
def session_state() -> str:
    """État de la session : nom, nombre de briques, dimensions, dernière erreur."""
    m = _session()
    x0, z0, x1, z1 = m.bounds()
    return json.dumps({"name": m.name, "n_bricks": len(m.bricks),
                       "n_steps": len(m.steps) + 1 if m.bricks else 0,
                       "bounds_studs": [x0, z0, x1, z1],
                       "parts_used": m.parts_summary(),
                       "warnings": m.warnings[-5:]})


@_tool
def session_screenshot(lat: float = 30, lon: float = 45) -> str:
    """Rend une image de l'état courant de la session (feedback visuel).
    Utilise-la après quelques briques pour vérifier l'allure du modèle."""
    m = _session()
    if not m.bricks:
        return json.dumps({"error": "Session vide, rien à rendre"})
    p = _session_flush()
    try:
        png = _render_path(m.name, "_session.png")
    except ValueError as exc:
        return _path_error(exc)
    png.parent.mkdir(parents=True, exist_ok=True)
    try:
        rend.render_image(Path(p), png, lat=lat, lon=lon)
    except RuntimeError as e:
        return json.dumps({"error": str(e)})
    return json.dumps({"png": str(png), "n_bricks": len(m.bricks)})


@_tool
def session_save() -> str:
    """Sauvegarde le modèle de la session en un .ldr définitif (models/)."""
    m = _session()
    if not m.bricks:
        return json.dumps({"error": "Session vide"})
    try:
        final = _model_path(m.name)
    except ValueError as exc:
        return _path_error(exc)
    m.save(final)
    x0, z0, x1, z1 = m.bounds()
    return json.dumps({"ldr": str(final), "n_bricks": len(m.bricks),
                       "bounds_studs": [x0, z0, x1, z1],
                       "parts_used": m.parts_summary()})


@_tool
def build_from_steps(name: str, steps: list, prompt: str = "") -> str:
    """Construit un modèle LEGO à partir d'étapes STRUCTURÉES, sans aucun code
    Python exécuté (sous-processus borné : timeout, resource limits).
    - name : nom du modèle (1 à 40 caractères alphanumériques, '_' ou '-')
    - steps : liste d'étapes ; chaque étape est une liste de briques
      {"part": id LDraw, "x": int, "z": int, "y": int (plaques, défaut 0),
       "color": code LDraw (défaut "4"), "rot": 0|90|180|270 (défaut 0)}
      x, z en studs (coin de la pièce avant rotation), y en plaques
      (1 brique = 3 plaques). Limites : 64 étapes, 100 briques/étape,
      600 briques au total.
    - prompt : commentaires libres enregistrés dans le .ldr
    Trouve les ids avec search_parts. En cas d'erreur, corrige la spec et
    relance. Retourne le chemin du .ldr, la liste de courses, la stabilité et
    l'ordre de montage."""
    from legocad.sandbox_exec import run_sandbox
    try:
        safe = safe_name(name, "model")
    except ValueError as exc:
        return _path_error(exc)
    return json.dumps(run_sandbox({"name": safe, "steps": steps,
                                   "prompt": prompt}), ensure_ascii=False)


@_tool
def build_screenshot(name: str, lat: float = 30, lon: float = 45) -> str:
    """Rend une image du modèle models/<name>.ldr (feedback visuel après
    build_from_steps)."""
    try:
        ldr = _model_path(name)
        png = _render_path(name)
    except ValueError as exc:
        return _path_error(exc)
    if not ldr.exists():
        return json.dumps({"error": f"Modèle {name} introuvable"})
    png.parent.mkdir(parents=True, exist_ok=True)
    try:
        rend.render_image(ldr, png, lat=lat, lon=lon)
    except RuntimeError as e:
        return json.dumps({"error": str(e)})
    return json.dumps({"png": str(png)})


@_tool
def search_parts(query: str, family: str | None = None, limit: int = 15) -> str:
    """Cherche des pièces dans la bibliothèque LDraw complète (~23 000 pièces)
    par mots-clés de la description officielle ("brick 2 x 4", "slope 45",
    "tile 1 x 2", "cone", "wheel"...). family optionnelle parmi : brick,
    plate, tile, slope, round, cylinder, cone, baseplate, technic.
    Renvoie les ids EXACTS à utiliser dans session_add_part / build_from_steps."""
    results = parts_index.search(query, family=family, limit=limit)
    return json.dumps({"query": query, "n": len(results), "results": results})


@_tool
def get_part(part_id: str) -> str:
    """Fiche complète d'une pièce LDraw : description, famille, hauteur."""
    info = parts_index.get(part_id)
    if not info:
        return json.dumps({"error": f"{part_id} introuvable"})
    return json.dumps(info)


def _model_from_spec(spec: dict) -> LDrawModel:
    """Construit un LDrawModel depuis une spec structurée validée
    (même schéma que build_from_steps). Lève ValueError si invalide."""
    from legocad.sandbox_runner import validate_build_spec
    norm = validate_build_spec(spec)
    model = LDrawModel(norm["name"])
    for step in norm["steps"]:
        for b in step:
            model.place(b["part"], b["x"], b["z"], b["y"], b["color"], b["rot"])
        model.add_step()
    return model


@_tool
def list_parts() -> str:
    """Catalogue des pièces disponibles (id, description, empreinte en studs,
    hauteur en unités brique) et des couleurs LDraw (code -> nom).
    Utilise ces ids EXACTEMENT dans build_from_steps / generate_model."""
    parts = [
        {"id": p.get("id"), "desc": p.get("desc"), "kind": p.get("kind", "other"),
         "footprint_studs": [p.get("studs_x"), p.get("studs_z")],
         "height_brick_units": p.get("height_brick_units")}
        for p in PARTS.values()
    ]
    return json.dumps({"parts": parts, "colors": COLORS}, ensure_ascii=False)


@_tool
def generate_model(spec: dict) -> str:
    """Génère un fichier .ldr à partir d'une spécification structurée
    (aucun code exécuté).
    spec = {"name": "nom_du_set",
            "steps": [ [ {"part": "3001", "x": 0, "z": 0, "y": 0, "color": "4", "rot": 0}, ... ], ... ],
            "description": "commentaires optionnels"}
    - x, z : coordonnées en studs du coin de la pièce (avant rotation)
    - y : niveau vertical en PLAQUES (1 brique = 3 plaques, une plaque = 1)
    - color : code couleur LDraw (voir list_parts)
    - rot : 0, 90, 180 ou 270
    Chaque sous-liste de "steps" devient une étape visible dans la vidéo.
    Limites : 64 étapes, 100 briques/étape, 600 briques au total.
    Retourne le chemin du .ldr, la liste de courses et les dimensions."""
    try:
        model = _model_from_spec(spec)
    except (CollisionError, UnknownPartError, KeyError, ValueError) as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)
    try:
        ldr = _model_path(model.name)
    except ValueError as exc:
        return _path_error(exc)
    comment = ""
    if isinstance(spec, dict):
        comment = str(spec.get("description") or spec.get("prompt") or "")
    model.save(ldr, comments=comment[:4000])
    x0, z0, x1, z1 = model.bounds()
    return json.dumps({
        "ldr_path": str(ldr),
        "n_bricks": len(model.bricks),
        "n_steps": len(model.steps) + 1 if model.bricks else 0,
        "bounds_studs": [x0, z0, x1, z1],
        "parts_used": model.parts_summary(),
    }, ensure_ascii=False)


@_tool
def render_preview(name: str, lat: float = 30, lon: float = 45) -> str:
    """Rend une image PNG du modèle <name>.ldr (généré par generate_model)."""
    try:
        ldr = _model_path(name)
        png = _render_path(name)
    except ValueError as exc:
        return _path_error(exc)
    if not ldr.exists():
        return json.dumps({"error": f"Modèle {name} introuvable"})
    png.parent.mkdir(parents=True, exist_ok=True)
    try:
        rend.render_image(ldr, png, lat=lat, lon=lon)
    except RuntimeError as e:
        return json.dumps({"error": str(e)})
    return json.dumps({"png": str(png)})


@_tool
def render_video(name: str, lat: float = 30, turntable: bool = True) -> str:
    """Produit la vidéo timelapse de construction (+ rotation 360° finale)
    du modèle <name>.ldr. Peut prendre plusieurs minutes."""
    try:
        ldr = _model_path(name)
        mp4 = _render_path(name, ".mp4")
    except ValueError as exc:
        return _path_error(exc)
    if not ldr.exists():
        return json.dumps({"error": f"Modèle {name} introuvable"})
    try:
        mp4 = rend.build_video(ldr, mp4, lat=lat, turntable=turntable)
    except (RuntimeError, ValueError) as e:
        return json.dumps({"error": str(e)})
    return json.dumps({"video": str(mp4)})


def main() -> int:
    """Point d'entrée du serveur. Sans fastmcp, explique quoi installer."""
    if mcp is None:
        print("fastmcp est requis pour lancer le serveur MCP mais n'est pas "
              "installé.", file=sys.stderr)
        print("Installe-le avec : pip install fastmcp", file=sys.stderr)
        print("(les outils restent importables sans fastmcp pour les tests "
              "et un usage bibliothèque)", file=sys.stderr)
        return 2
    if "--http" in sys.argv:
        index = sys.argv.index("--http")
        port = int(sys.argv[index + 1]) if len(sys.argv) > index + 1 else 8377
        mcp.run(transport="http", host="127.0.0.1", port=port)
    else:
        mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
