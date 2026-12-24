"""Adaptateur LDraw → BrickAgent et benchmark BrickBench ``Model/Valid``.

Le cœur de conversion est strictement borné : un .ldr plat produit par legoCAD,
des literals inertes dans build.py, aucune pièce ou ligne géométrique ignorée.
L'exécution de verify.py est réservée aux workspaces générés ici, jamais à un
build.py arbitraire. BrickAgent/BrickNet sont des dépendances optionnelles.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import pprint
import re
import shutil
import subprocess
import sys
from typing import Any, Iterable, Sequence

from legocad.config import MAX_PROMPT_CHARS, VERSION
from legocad.generation import MAX_CANDIDATES, MAX_SEED
from legocad.paths import PROJECT, subprocess_env
from legocad.security import resolve_inside, safe_name, write_json
from legocad.taxonomy import TAXONOMY_SCHEMA, taxonomy_row, taxonomy_summary

BRICKAGENT_COMMIT = "b3df55e36c669b22ef089b13db1ee841907d09b3"
BRICKNET_COMMIT = "23ddd7b1b8759d4c0b20b2a920beef4f8129f82d"
BRICKBENCH_TASKS_SHA256 = "137dddc6147c9e16adac1e81211fbda9a897b3813403b1375fd5086a8150f347"
BENCHMARK_SCHEMA_VERSION = 3
MODEL_MAX_PIECES = 400
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_INPUT_PARTS = 1_000
MAX_TASKS_BYTES = 16 * 1024 * 1024
MAX_VERIFICATION_BYTES = 4 * 1024 * 1024
_VERIFY_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
_PART_ID_RE = re.compile(r"[a-z0-9][a-z0-9_+.-]{0,127}")
_TASK_ID_RE = re.compile(r"model-[0-9]{3}")
_PROVIDER_KEYS = ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "HF_TOKEN")

# Seul le catalogue legoCAD peut approuver un renommage. Ces quatre entrées
# « ~Moved to … » sont des alias LDraw officiels ; BrickNet doit en outre
# confirmer une transformation wrapper identité, sinon la pose serait modifiée.
APPROVED_PART_ALIASES = {
    "3023": "3023b",
    "3063": "3063b",
    "3665": "3665a",
    "4032": "4032a",
}
_PACKAGE_ROOT = Path(__file__).resolve().parent
# Empreinte exhaustive du code et des données JSON du package : une liste
# manuelle omettait des modules déterminants (stabilité, qualité, pentes...).
# Les caches et les ressources de rendu, inutilisés par ce runner, sont exclus.
LEGOCAD_SOURCE_FILES = tuple(sorted(
    path.relative_to(_PACKAGE_ROOT).as_posix()
    for path in _PACKAGE_ROOT.rglob("*")
    if path.is_file()
    and path.suffix in {".py", ".json"}
    and "__pycache__" not in path.parts
))

Vector3 = tuple[float, float, float]
Matrix3 = tuple[
    float, float, float, float, float, float, float, float, float
]


class ConversionError(ValueError):
    """Entrée LDraw ou catalogue impossible à convertir sans perte silencieuse."""


@dataclass(frozen=True, slots=True)
class Placement:
    """Une ligne LDraw type 1 dans le repère natif, sans transformation."""

    part_id: str
    color: int
    pos: Vector3
    rot: Matrix3

    def literal(self) -> tuple[str, int, Vector3, Matrix3]:
        return (self.part_id, self.color, self.pos, self.rot)


@dataclass(frozen=True, slots=True)
class Task:
    identifier: str
    prompt: str
    question_count: int


@dataclass(frozen=True, slots=True)
class BenchmarkConfig:
    repo: Path
    output: Path
    candidates: int = 3
    seed: int = 0
    limit: int | None = None
    timeout: float = 120.0
    allow_aliases: bool = False
    verify: bool = True
    expected_commit: str | None = BRICKAGENT_COMMIT
    expected_tasks_sha256: str | None = BRICKBENCH_TASKS_SHA256

    def __post_init__(self) -> None:
        if (
            isinstance(self.candidates, bool)
            or not isinstance(self.candidates, int)
            or not 1 <= self.candidates <= MAX_CANDIDATES
        ):
            raise ValueError(f"candidates doit être entre 1 et {MAX_CANDIDATES}")
        if (
            isinstance(self.seed, bool)
            or not isinstance(self.seed, int)
            or not 0 <= self.seed <= MAX_SEED
            or self.seed + self.candidates - 1 > MAX_SEED
        ):
            raise ValueError("seed invalide pour le nombre de candidats")
        if self.limit is not None and (
            isinstance(self.limit, bool)
            or not isinstance(self.limit, int)
            or not 1 <= self.limit <= 100
        ):
            raise ValueError("limit doit être entre 1 et 100")
        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not math.isfinite(float(self.timeout))
            or float(self.timeout) <= 0
        ):
            raise ValueError("timeout doit être strictement positif et fini")
        if not isinstance(self.allow_aliases, bool) or not isinstance(self.verify, bool):
            raise ValueError("allow_aliases et verify doivent être des booléens")
        if self.expected_tasks_sha256 is not None and (
            not isinstance(self.expected_tasks_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.expected_tasks_sha256)
        ):
            raise ValueError("expected_tasks_sha256 doit être une empreinte SHA-256 hexadécimale")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_pose(pos: Vector3, rot: Matrix3, line_number: int) -> None:
    if not all(math.isfinite(value) for value in (*pos, *rot)):
        raise ConversionError(f"ligne {line_number}: coordonnée non finie")
    for row in range(3):
        for column in range(3):
            value = sum(rot[row * 3 + k] * rot[column * 3 + k] for k in range(3))
            expected = 1.0 if row == column else 0.0
            if abs(value - expected) > 1e-8:
                raise ConversionError(
                    f"ligne {line_number}: matrice non orthogonale (échelle/cisaillement)"
                )
    a, b, c, d, e, f, g, h, i = rot
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if determinant <= 0 or abs(determinant - 1.0) > 1e-8:
        raise ConversionError(
            f"ligne {line_number}: réflexion ou rotation improper (det={determinant:g})"
        )


def _read_placements(path: str | Path, *, allow_main_mpd: bool) -> list[Placement]:
    source = Path(path)
    try:
        raw = _read_limited_bytes(source, MAX_INPUT_BYTES, "LDraw")
        text = raw.decode("utf-8")
    except ConversionError:
        raise
    except UnicodeError as exc:
        raise ConversionError(f"LDraw illisible: {type(exc).__name__}: {exc}") from exc
    placements: list[Placement] = []
    seen_main = False
    for line_number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        tokens = stripped.split()
        if tokens[0] == "0":
            if len(tokens) > 1 and tokens[1].upper() == "FILE":
                if (
                    not allow_main_mpd
                    or len(tokens) != 3
                    or tokens[2] != "main.ldr"
                    or seen_main
                ):
                    raise ConversionError(
                        f"ligne {line_number}: entrée MPD non supportée ou inattendue"
                    )
                seen_main = True
            continue
        if allow_main_mpd and not seen_main:
            raise ConversionError(f"ligne {line_number}: placement hors de main.ldr")
        if tokens[0] != "1":
            raise ConversionError(
                f"ligne {line_number}: type LDraw {tokens[0]!r} non supporté par l'adaptateur"
            )
        if len(tokens) < 15:
            raise ConversionError(f"ligne {line_number}: ligne type 1 incomplète")
        try:
            color = int(tokens[1])
            values = [float(value) for value in tokens[2:14]]
        except ValueError as exc:
            raise ConversionError(f"ligne {line_number}: couleur/pose invalide") from exc
        if not 0 <= color <= 0xFFFFFF:
            raise ConversionError(f"ligne {line_number}: code couleur hors limites")
        reference = " ".join(tokens[14:]).strip()
        if not reference.lower().endswith(".dat"):
            raise ConversionError(
                f"ligne {line_number}: seule une pièce .dat est acceptée dans un .ldr plat"
            )
        part_id = reference[:-4].lower()
        if not _PART_ID_RE.fullmatch(part_id):
            raise ConversionError(f"ligne {line_number}: identifiant de pièce interdit")
        pos: Vector3 = (values[0], values[1], values[2])
        rot: Matrix3 = (
            values[3], values[4], values[5], values[6], values[7], values[8],
            values[9], values[10], values[11],
        )
        _validate_pose(pos, rot, line_number)
        placements.append(Placement(part_id, color, pos, rot))
        if len(placements) > MAX_INPUT_PARTS:
            raise ConversionError(f"trop de pièces (max adaptateur {MAX_INPUT_PARTS})")
    if allow_main_mpd and not seen_main:
        raise ConversionError("MPD généré invalide : 0 FILE main.ldr absent")
    if not placements:
        raise ConversionError("aucune pièce LDraw type 1")
    return placements


def read_ldraw(path: str | Path) -> list[Placement]:
    """Lit un .ldr **plat** en refusant toute perte ou géométrie non type 0/1."""

    return _read_placements(path, allow_main_mpd=False)


def _read_generated_mpd(path: str | Path) -> list[Placement]:
    """Relit le MPD plat produit par BrickAgent pour le comparer à la source."""

    return _read_placements(path, allow_main_mpd=True)


def build_python(placements: Sequence[Placement], name: str) -> str:
    """Produit uniquement des literals et les appels Assembly/Pose/add."""

    model_name = safe_name(name)
    literals = pprint.pformat(
        tuple(placement.literal() for placement in placements),
        width=100,
        sort_dicts=False,
    )
    return f'''"""Workspace BrickBench généré par legoCAD ; literals inertes uniquement.

verify.py importe ce fichier. Ne jamais exécuter un build.py d'origine inconnue.
"""
from brickagent import Assembly, Pose

PLACEMENTS = {literals}


def build():
    model = Assembly({model_name!r})
    for part_id, color, pos, rot in PLACEMENTS:
        model.add(part_id, pose=Pose(rot=rot, t=pos), color=color)
    return model
'''


def validate_build_python(source: str) -> None:
    """Whitelist AST du template généré avant toute exécution par verify.py."""

    if len(source.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ConversionError("build.py trop volumineux")
    try:
        tree = ast.parse(source, filename="build.py")
    except SyntaxError as exc:
        raise ConversionError(f"build.py invalide: {exc}") from exc
    allowed_nodes = (
        ast.Module, ast.Expr, ast.Constant, ast.ImportFrom, ast.alias,
        ast.Assign, ast.Name, ast.Load, ast.Store, ast.Tuple, ast.List,
        ast.FunctionDef, ast.arguments, ast.For, ast.Return, ast.Call,
        ast.Attribute, ast.keyword, ast.UnaryOp, ast.USub, ast.UAdd,
    )
    allowed_names = {
        "Assembly", "Pose", "PLACEMENTS", "model", "part_id", "color", "pos", "rot"
    }
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise ConversionError(f"build.py: construction AST interdite {type(node).__name__}")
        if isinstance(node, ast.Constant) and (
            isinstance(node.value, bool)
            or not isinstance(node.value, (str, int, float, type(None)))
        ):
            raise ConversionError("build.py: constante non littérale interdite")
        if isinstance(node, ast.UnaryOp) and (
            not isinstance(node.op, (ast.USub, ast.UAdd))
            or not isinstance(node.operand, ast.Constant)
            or isinstance(node.operand.value, bool)
            or not isinstance(node.operand.value, (int, float))
        ):
            raise ConversionError("build.py: seul le signe de nombres littéraux est permis")
        if isinstance(node, ast.Name) and node.id not in allowed_names:
            raise ConversionError(f"build.py: nom interdit {node.id!r}")
        if isinstance(node, ast.Attribute) and (
            node.attr != "add"
            or not isinstance(node.value, ast.Name)
            or node.value.id != "model"
        ):
            raise ConversionError("build.py: accès attribut interdit")
        if isinstance(node, ast.ImportFrom) and (
            node.module != "brickagent"
            or [(alias.name, alias.asname) for alias in node.names]
            != [("Assembly", None), ("Pose", None)]
        ):
            raise ConversionError("build.py: seul from brickagent import Assembly, Pose est permis")
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id not in {"Assembly", "Pose"}:
                    raise ConversionError("build.py: fonction appelée interdite")
            elif not isinstance(node.func, ast.Attribute) or node.func.attr != "add":
                raise ConversionError("build.py: seul model.add est permis comme méthode")
        if isinstance(node, ast.keyword) and (
            node.arg is None or node.arg not in {"rot", "t", "pose", "color"}
        ):
            raise ConversionError("build.py: argument nommé interdit")
        if isinstance(node, ast.Return) and (
            not isinstance(node.value, ast.Name) or node.value.id != "model"
        ):
            raise ConversionError("build.py: build doit retourner model")
    imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)]
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)]
    if len(imports) != 1 or len(functions) != 1 or len(assignments) != 1:
        raise ConversionError("build.py: structure top-level inattendue")
    function = functions[0]
    if (
        function.name != "build"
        or function.args.args
        or function.args.vararg
        or function.args.kwarg
        or function.decorator_list
    ):
        raise ConversionError("build.py: signature build() inattendue")
    assignment = assignments[0]
    if (
        len(assignment.targets) != 1
        or not isinstance(assignment.targets[0], ast.Name)
        or assignment.targets[0].id != "PLACEMENTS"
    ):
        raise ConversionError("build.py: affectation PLACEMENTS attendue")
    try:
        literal = ast.literal_eval(assignment.value)
    except (ValueError, TypeError) as exc:
        raise ConversionError("build.py: PLACEMENTS doit être un literal") from exc
    if not isinstance(literal, (tuple, list)) or not literal:
        raise ConversionError("build.py: PLACEMENTS vide ou invalide")
    loops = [node for node in ast.walk(function) if isinstance(node, ast.For)]
    if len(loops) != 1 or not isinstance(loops[0].iter, ast.Name) or loops[0].iter.id != "PLACEMENTS":
        raise ConversionError("build.py: boucle unique sur PLACEMENTS attendue")

    # La whitelist ci-dessus borne les primitives ; ces checks de forme interdisent
    # aussi toute instruction ajoutée au template, y compris au niveau top-level.
    if [type(node) for node in tree.body] != [
        ast.Expr, ast.ImportFrom, ast.Assign, ast.FunctionDef
    ]:
        raise ConversionError("build.py: seules la docstring, l'import, PLACEMENTS et build sont permis")
    docstring = tree.body[0]
    if not isinstance(docstring, ast.Expr) or not isinstance(docstring.value, ast.Constant) \
            or not isinstance(docstring.value.value, str):
        raise ConversionError("build.py: docstring initiale attendue")
    if imports[0].level != 0:
        raise ConversionError("build.py: import relatif interdit")
    if not isinstance(literal, tuple) or not 1 <= len(literal) <= MAX_INPUT_PARTS:
        raise ConversionError("build.py: PLACEMENTS doit être un tuple de 1 à 1000 lignes")
    for index, row in enumerate(literal):
        if not isinstance(row, tuple) or len(row) != 4:
            raise ConversionError(f"build.py: PLACEMENTS[{index}] invalide")
        part_id, color, pos, rot = row
        if not isinstance(part_id, str) or not _PART_ID_RE.fullmatch(part_id):
            raise ConversionError(f"build.py: pièce interdite à l'index {index}")
        if isinstance(color, bool) or not isinstance(color, int) or not 0 <= color <= 0xFFFFFF:
            raise ConversionError(f"build.py: couleur invalide à l'index {index}")
        if not isinstance(pos, tuple) or len(pos) != 3 \
                or not isinstance(rot, tuple) or len(rot) != 9:
            raise ConversionError(f"build.py: pose invalide à l'index {index}")
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            for value in (*pos, *rot)
        ):
            raise ConversionError(f"build.py: coordonnée non numérique à l'index {index}")
        try:
            pos_values: Vector3 = (float(pos[0]), float(pos[1]), float(pos[2]))
            rot_values: Matrix3 = (
                float(rot[0]), float(rot[1]), float(rot[2]),
                float(rot[3]), float(rot[4]), float(rot[5]),
                float(rot[6]), float(rot[7]), float(rot[8]),
            )
            _validate_pose(pos_values, rot_values, index + 1)
        except ConversionError as exc:
            raise ConversionError(f"build.py: PLACEMENTS[{index}]: {exc}") from exc
        except (OverflowError, ValueError) as exc:
            raise ConversionError(
                f"build.py: PLACEMENTS[{index}]: coordonnée numérique invalide"
            ) from exc

    if (
        function.args.posonlyargs
        or function.args.kwonlyargs
        or function.args.defaults
        or function.args.kw_defaults
        or len(function.body) != 3
    ):
        raise ConversionError("build.py: corps de build() inattendu")
    model_assignment = function.body[0]
    loop = function.body[1]
    return_node = function.body[2]
    if not isinstance(model_assignment, ast.Assign) \
            or not isinstance(loop, ast.For) or not isinstance(return_node, ast.Return):
        raise ConversionError("build.py: affectation, boucle et return attendus")
    if (
        len(model_assignment.targets) != 1
        or not isinstance(model_assignment.targets[0], ast.Name)
        or model_assignment.targets[0].id != "model"
    ):
        raise ConversionError("build.py: initialisation de model inattendue")
    assembly_call = model_assignment.value
    if not isinstance(assembly_call, ast.Call):
        raise ConversionError("build.py: appel Assembly() attendu")
    if (
        not isinstance(assembly_call.func, ast.Name)
        or assembly_call.func.id != "Assembly"
        or len(assembly_call.args) != 1
        or not isinstance(assembly_call.args[0], ast.Constant)
        or not isinstance(assembly_call.args[0].value, str)
        or assembly_call.keywords
    ):
        raise ConversionError("build.py: appel Assembly() inattendu")
    if safe_name(assembly_call.args[0].value) != assembly_call.args[0].value:
        raise ConversionError("build.py: nom de modèle non canonique")
    if (
        not isinstance(loop.target, ast.Tuple)
        or [node.id if isinstance(node, ast.Name) else None for node in loop.target.elts]
        != ["part_id", "color", "pos", "rot"]
        or any(not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Store)
               for node in loop.target.elts)
        or loop.orelse
        or len(loop.body) != 1
    ):
        raise ConversionError("build.py: boucle de placement inattendue")
    loop_expression = loop.body[0]
    if not isinstance(loop_expression, ast.Expr) \
            or not isinstance(loop_expression.value, ast.Call):
        raise ConversionError("build.py: seul model.add() est permis dans la boucle")
    add_call = loop_expression.value
    if (
        not isinstance(add_call.func, ast.Attribute)
        or not isinstance(add_call.func.value, ast.Name)
        or add_call.func.value.id != "model"
        or add_call.func.attr != "add"
        or len(add_call.args) != 1
        or not isinstance(add_call.args[0], ast.Name)
        or add_call.args[0].id != "part_id"
        or [keyword.arg for keyword in add_call.keywords] != ["pose", "color"]
    ):
        raise ConversionError("build.py: appel model.add() inattendu")
    pose_call = add_call.keywords[0].value
    if (
        not isinstance(pose_call, ast.Call)
        or not isinstance(pose_call.func, ast.Name)
        or pose_call.func.id != "Pose"
        or pose_call.args
        or [keyword.arg for keyword in pose_call.keywords] != ["rot", "t"]
        or not isinstance(pose_call.keywords[0].value, ast.Name)
        or pose_call.keywords[0].value.id != "rot"
        or not isinstance(pose_call.keywords[1].value, ast.Name)
        or pose_call.keywords[1].value.id != "pos"
        or not isinstance(add_call.keywords[1].value, ast.Name)
        or add_call.keywords[1].value.id != "color"
    ):
        raise ConversionError("build.py: appel Pose() ou couleur inattendu")


def _brickagent_module() -> Any:
    try:
        import brickagent
    except ImportError as exc:
        raise ConversionError(
            "BrickAgent absent ; suivre docs/BRICKBENCH.md pour l'environnement isolé"
        ) from exc
    return brickagent


def _validate_approved_alias(source: str, resolved: str) -> None:
    """Exige l'alias catalogue attendu et un wrapper BrickNet identité."""

    if APPROVED_PART_ALIASES.get(source) != resolved:
        raise ConversionError(f"{source}: alias vers {resolved} non approuvé par legoCAD")
    try:
        from bricknet.data import load_aliases

        alias = load_aliases().get(source)
    except Exception as exc:
        raise ConversionError(
            f"{source}: métadonnées d'alias BrickNet illisibles: {type(exc).__name__}: {exc}"
        ) from exc
    if alias is None or str(alias[0]) != resolved:
        raise ConversionError(f"{source}: alias {resolved} absent du catalogue BrickNet")
    matrix = alias[1]
    try:
        identity = len(matrix) == 4 and all(
            len(matrix[row]) == 4
            and all(
                math.isfinite(float(matrix[row][column]))
                and abs(float(matrix[row][column]) - (1.0 if row == column else 0.0))
                <= 1e-12
                for column in range(4)
            )
            for row in range(4)
        )
    except (TypeError, ValueError, IndexError) as exc:
        raise ConversionError(f"{source}: transformation d'alias invalide") from exc
    if not identity:
        raise ConversionError(
            f"{source}: alias vers {resolved} refusé, transformation non identité "
            "(les poses doivent être préservées)"
        )


def _ensure_same_placements(
    actual: Sequence[Placement], expected: Sequence[Placement], context: str
) -> None:
    if len(actual) != len(expected):
        raise ConversionError(
            f"{context}: nombre de pièces modifié ({len(actual)} au lieu de {len(expected)})"
        )
    for index, (written, source) in enumerate(zip(actual, expected)):
        if written != source:
            raise ConversionError(
                f"{context}: pièce {index} modifiée ; attendu={source.literal()!r}, "
                f"lu={written.literal()!r}"
            )


def export_workspace(
    ldr_path: str | Path,
    workspace: str | Path,
    name: str,
    *,
    allow_aliases: bool = False,
) -> dict[str, Any]:
    """Convertit sans perte un .ldr legoCAD en build.py + model.mpd."""

    model_name = safe_name(name)
    target = Path(workspace).resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ConversionError(
            "workspace non vide ou invalide : répertoire absent ou complètement vide requis"
        )
    source = Path(ldr_path).resolve()
    placements = read_ldraw(source)
    brickagent = _brickagent_module()
    resolved: list[Placement] = []
    aliases: list[dict[str, str]] = []
    errors: list[str] = []
    for placement in placements:
        try:
            stem = str(brickagent.resolve(placement.part_id))
        except Exception as exc:
            errors.append(f"{placement.part_id}: {type(exc).__name__}: {exc}")
            continue
        if stem != placement.part_id:
            if not allow_aliases:
                errors.append(
                    f"{placement.part_id}: alias vers {stem} refusé sans allow_aliases"
                )
                continue
            try:
                _validate_approved_alias(placement.part_id, stem)
            except ConversionError as exc:
                errors.append(str(exc))
                continue
            aliases.append({
                "source": placement.part_id,
                "resolved": stem,
                "transform": "identity",
            })
        resolved.append(Placement(stem, placement.color, placement.pos, placement.rot))
    if errors:
        raise ConversionError(" | ".join(errors[:20]))
    target.mkdir(parents=True, exist_ok=True)
    model = brickagent.Assembly(model_name)
    for placement in resolved:
        model.add(
            placement.part_id,
            pose=brickagent.Pose(rot=placement.rot, t=placement.pos),
            color=placement.color,
        )
    if len(brickagent.parts(model)) != len(resolved):
        raise ConversionError("nombre de pièces modifié pendant la conversion")
    mpd_path = target / "model.mpd"
    model.write(mpd_path)
    _ensure_same_placements(_read_generated_mpd(mpd_path), resolved, "model.mpd")
    source_python = build_python(resolved, model_name)
    validate_build_python(source_python)
    (target / "build.py").write_text(source_python, encoding="utf-8")
    report: dict[str, Any] = {
        "status": "ok",
        "input_sha256": _sha256(source),
        "build_sha256": hashlib.sha256(source_python.encode()).hexdigest(),
        "mpd_sha256": _sha256(mpd_path),
        "mpd_placements_verified": True,
        "parts": len(resolved),
        "skipped": 0,
        "aliases": aliases,
        "allow_aliases": allow_aliases,
        "brickagent_version": str(getattr(brickagent, "__version__", "unknown")),
        "coordinates": "LDraw natives préservées : positions LDU et matrices row-major",
    }
    write_json(target / "conversion.json", report)
    return report


def load_tasks(path: str | Path) -> list[Task]:
    source = Path(path)
    raw = _read_limited_bytes(source, MAX_TASKS_BYTES, "tasks.json")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("tasks.json doit être une liste non vide")
    tasks: list[Task] = []
    identifiers: set[str] = set()
    for index, row in enumerate(data):
        if not isinstance(row, dict):
            raise ValueError(f"tâche {index}: objet JSON attendu")
        identifier = row.get("id")
        prompt = row.get("prompt")
        questions = row.get("questions")
        if (
            not isinstance(identifier, str)
            or not _TASK_ID_RE.fullmatch(identifier)
            or identifier in identifiers
        ):
            raise ValueError(f"tâche {index}: identifiant model-NNN invalide ou dupliqué")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError(f"{identifier}: prompt vide ou trop long")
        if not isinstance(questions, list):
            raise ValueError(f"{identifier}: questions doit être une liste")
        keys: set[str] = set()
        for question in questions:
            if not isinstance(question, dict) or not isinstance(question.get("key"), str):
                raise ValueError(f"{identifier}: question invalide")
            key = question["key"]
            if key in keys:
                raise ValueError(f"{identifier}: clé de question dupliquée {key!r}")
            keys.add(key)
        identifiers.add(identifier)
        tasks.append(Task(identifier, prompt, len(questions)))
    return tasks


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _git_commit(repo: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _git_worktree_dirty(repo: Path) -> bool | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=normal"],
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return bool(result.stdout.strip()) if result.returncode == 0 else None


def _legocad_repo() -> Path | None:
    project = PROJECT.resolve()
    try:
        Path(__file__).resolve().relative_to(project)
    except ValueError:
        return None
    return project


def _legocad_source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parent
    hashes: dict[str, str] = {}
    for relative in LEGOCAD_SOURCE_FILES:
        path = (root / relative).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"source legoCAD hors du package: {relative}") from exc
        if not path.is_file():
            raise ValueError(f"source legoCAD absente: {relative}")
        hashes[relative] = _sha256(path)
    return hashes


def _clean_env(home: Path | None = None) -> dict[str, str]:
    env = subprocess_env()
    for key in _PROVIDER_KEYS:
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("BRICKAGENT_SET", None)
    if home is not None:
        env["LEGOCAD_HOME"] = str(home)
        env["LEGOCAD_OUT"] = str(home / "out")
        env["LEGOCAD_NO_RENDER"] = "1"
    return env


def _write_log(path: Path, value: str) -> None:
    path.write_text(value[-200_000:], encoding="utf-8")


def _generate_task(task: Task, workspace: Path, home: Path, config: BenchmarkConfig) -> dict[str, Any]:
    prompt_sha256 = hashlib.sha256(task.prompt.encode("utf-8")).hexdigest()
    command = [
        sys.executable, "-m", "legocad.generation_cli", task.prompt,
        "--name", task.identifier, "--no-llm",
        "--candidates", str(config.candidates), "--seed", str(config.seed),
        "--max-pieces", str(MODEL_MAX_PIECES), "--gate-max-pieces",
        "--no-render", "--no-notice", "--json",
    ]
    if config.verify:
        command.append("--physical-gate")
    if config.verify and config.allow_aliases:
        command.append("--physical-gate-allow-aliases")
    try:
        result = subprocess.run(
            command,
            text=True,
            capture_output=True,
            timeout=float(config.timeout),
            check=False,
            env=_clean_env(home),
        )
    except subprocess.TimeoutExpired:
        return {
            "generated": False,
            "generation_returncode": None,
            "generation_status": "timeout",
            "generation_error": f"génération > {config.timeout:g}s",
            "prompt_sha256": prompt_sha256,
            "failure_category": "timeout",
        }
    _write_log(workspace / "generation.stdout.log", result.stdout)
    _write_log(workspace / "generation.stderr.log", result.stderr)
    row: dict[str, Any] = {
        "generated": False,
        "generation_returncode": result.returncode,
        "generation_status": "error",
        "generation_error": None,
        "prompt_sha256": prompt_sha256,
    }
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        row["generation_error"] = "JSON de génération illisible"
        return row
    if not isinstance(payload, dict):
        row["generation_error"] = "JSON de génération non objet"
        return row
    write_json(workspace / "generation.json", payload)
    taxonomy = payload.get("taxonomy")
    if isinstance(taxonomy, dict):
        taxonomy_prompt_hash = taxonomy.get("prompt_sha256")
        if taxonomy_prompt_hash not in (None, prompt_sha256):
            row["generation_error"] = "prompt_sha256 de la taxonomie incohérent avec la tâche"
            row["failure_category"] = "taxonomy_error"
            return row
        row.update(taxonomy_row(taxonomy))
        # La référence autoritaire reste le prompt de tasks.json, jamais une
        # valeur fournie par le sous-processus.
        row["prompt_sha256"] = prompt_sha256
    row["delivery_status"] = str(payload.get("status") or "unknown")
    source = payload.get("source")
    source_status = source.get("status") if isinstance(source, dict) else None
    row["generation_status"] = str(source_status or payload.get("status") or "unknown")
    score = payload.get("score")
    validity = score.get("validity", {}) if isinstance(score, dict) else {}
    row["internal_valid"] = validity.get("valid") if isinstance(validity, dict) else None
    gate = payload.get("physical_gate")
    if gate is not None:
        if not isinstance(gate, dict):
            row["generation_error"] = "physical_gate non objet"
            return row
        gate_status = gate.get("status")
        gate_measured = gate.get("measured")
        gate_ok = gate.get("ok")
        if (
            gate_status not in {"valid", "invalid", "error", "not_measured"}
            or not isinstance(gate_measured, bool)
            or not isinstance(gate_ok, bool)
            or gate_ok != (gate_status == "valid")
            or (gate_status == "valid" and not gate_measured)
            or (payload.get("ok") is True and not gate_ok)
        ):
            row["generation_error"] = "physical_gate: schéma de mesure invalide"
            return row
        row["delivery_gate_status"] = gate_status
        row["delivery_gate_measured"] = gate_measured
        row["delivery_gate_ok"] = gate_ok
        gate_parts = gate.get("parts")
        if isinstance(gate_parts, int) and not isinstance(gate_parts, bool) and gate_parts >= 0:
            row["pieces_total"] = gate_parts
    if not payload.get("ok"):
        row["generation_error"] = str(payload.get("error") or "échec de génération")
        if not isinstance(row.get("failure_category"), str):
            row["failure_category"] = (
                "delivery_gate" if isinstance(gate, dict) else "generation_failed"
            )
        return row
    raw_ldr = payload.get("ldr")
    if not isinstance(raw_ldr, str):
        row["generation_error"] = "LDR absent du résultat"
        row["failure_category"] = "delivery_error"
        return row
    ldr = Path(raw_ldr).resolve()
    try:
        ldr.relative_to(home.resolve())
    except ValueError:
        row["generation_error"] = "chemin LDR hors du répertoire de la tâche"
        row["failure_category"] = "security_error"
        return row
    if not ldr.is_file():
        row["generation_error"] = "fichier LDR absent"
        row["failure_category"] = "delivery_error"
        return row
    shutil.copyfile(ldr, workspace / "legocad.ldr")
    row["generated"] = True
    row["generation_error"] = None
    return row


def _verification_limits() -> None:
    if os.name != "posix":
        return
    import resource

    resource.setrlimit(
        resource.RLIMIT_AS,
        (_VERIFY_MEMORY_BYTES, _VERIFY_MEMORY_BYTES),
    )


def _read_limited_bytes(path: Path, maximum: int, label: str) -> bytes:
    if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 0:
        raise ValueError("maximum doit être un entier positif ou nul")
    try:
        with path.open("rb") as stream:
            raw = stream.read(maximum + 1)
    except OSError as exc:
        raise ConversionError(f"{label} illisible: {type(exc).__name__}: {exc}") from exc
    if len(raw) > maximum:
        raise ConversionError(f"{label} trop volumineux (max {maximum} octets)")
    return raw


def _decode_json_object(raw: bytes, label: str) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ConversionError(f"{label} invalide: {type(exc).__name__}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConversionError(f"{label}: objet JSON attendu")
    return data


def _read_json_object(path: Path, label: str, maximum: int) -> dict[str, Any]:
    return _decode_json_object(_read_limited_bytes(path, maximum, label), label)


def _json_int(data: dict[str, Any], key: str, maximum: int, label: str) -> int:
    value = data.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= maximum
    ):
        raise ConversionError(f"{label}: {key} entier invalide ou hors bornes")
    return value


def _json_bool(data: dict[str, Any], key: str, label: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise ConversionError(f"{label}: {key} booléen requis")
    return value


def _conversion_expectations(
    workspace: Path,
    build_bytes: bytes,
    mpd_bytes: bytes,
    conversion_bytes: bytes | None = None,
) -> tuple[int, str, str]:
    conversion = (
        _decode_json_object(conversion_bytes, "conversion.json")
        if conversion_bytes is not None
        else _read_json_object(
            workspace / "conversion.json", "conversion.json", MAX_INPUT_BYTES
        )
    )
    parts = _json_int(conversion, "parts", MAX_INPUT_PARTS, "conversion.json")
    build_hash = hashlib.sha256(build_bytes).hexdigest()
    mpd_hash = hashlib.sha256(mpd_bytes).hexdigest()
    if (
        parts < 1
        or conversion.get("status") != "ok"
        or conversion.get("mpd_placements_verified") is not True
        or conversion.get("build_sha256") != build_hash
        or conversion.get("mpd_sha256") != mpd_hash
    ):
        raise ConversionError(
            "conversion.json: statut, nombre de pièces ou hash des artefacts incohérent"
        )
    return parts, build_hash, mpd_hash


def _validate_verification_report(
    report: dict[str, Any], expected_parts: int, build_hash: str, mpd_hash: str
) -> tuple[bool, dict[str, Any]]:
    label = "verification.json"
    valid = _json_bool(report, "valid", label)
    parts = _json_int(report, "parts", MAX_INPUT_PARTS, label)
    distinct_parts = _json_int(report, "distinct_parts", parts, label)
    connected_components = _json_int(report, "connected_components", parts, label)
    if (
        parts < 1
        or not 1 <= distinct_parts <= parts
        or not 1 <= connected_components <= parts
        or (valid and parts > MODEL_MAX_PIECES)
    ):
        raise ConversionError(
            f"{label}: compteurs impossibles ou valid=true au-delà de "
            f"{MODEL_MAX_PIECES} pièces"
        )
    geometry = _json_bool(report, "mpd_geometry_reproduced", label)
    byte_for_byte = _json_bool(report, "mpd_reproduced_byte_for_byte", label)
    errors_value = report.get("errors")
    if not isinstance(errors_value, list) or any(
        not isinstance(error, str) for error in errors_value
    ):
        raise ConversionError(f"{label}: errors doit être une liste de chaînes")
    errors = list(errors_value)
    seconds_value = report.get("seconds")
    if isinstance(seconds_value, bool) or not isinstance(seconds_value, (int, float)):
        raise ConversionError(f"{label}: seconds numérique requis")
    try:
        seconds = float(seconds_value)
        tau_value = report.get("collision", {}).get("tau_ldu")
        tau = float(tau_value)
    except (OverflowError, ValueError, TypeError, AttributeError) as exc:
        raise ConversionError(f"{label}: secondes ou collision.tau_ldu invalides") from exc
    full_check = report.get("full_default_check")
    if (
        report.get("split") != "model"
        or parts != expected_parts
        or report.get("build_sha256") != build_hash
        or report.get("mpd_sha256") != mpd_hash
        or not math.isfinite(seconds)
        or seconds < 0
        or not math.isfinite(tau)
        or tau != 1.0
        or isinstance(tau_value, bool)
        or valid != (not errors)
        or not geometry
        or not byte_for_byte
        or (valid and full_check != "passed")
        or (full_check is not None and not isinstance(full_check, str))
    ):
        raise ConversionError(
            f"{label}: schéma, hashes, comptage ou intégrité MPD incohérents"
        )
    return valid, {
        "brickbench_valid": valid,
        "parts": parts,
        "distinct_parts": distinct_parts,
        "connected_components": connected_components,
        "mpd_geometry_reproduced": geometry,
        "mpd_reproduced_byte_for_byte": byte_for_byte,
        "full_default_check": full_check,
        "errors": errors,
        "verify_seconds": seconds,
    }


def _verify_task(workspace: Path, config: BenchmarkConfig) -> dict[str, Any]:
    build = workspace / "build.py"
    mpd = workspace / "model.mpd"
    build_bytes = _read_limited_bytes(build, MAX_INPUT_BYTES, "build.py")
    try:
        source = build_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise ConversionError(f"build.py non UTF-8: {exc}") from exc
    validate_build_python(source)
    mpd_bytes = _read_limited_bytes(mpd, MAX_INPUT_BYTES, "model.mpd")
    conversion_path = workspace / "conversion.json"
    conversion_bytes = _read_limited_bytes(
        conversion_path, MAX_INPUT_BYTES, "conversion.json"
    )
    expected_parts, build_hash, mpd_hash = _conversion_expectations(
        workspace, build_bytes, mpd_bytes, conversion_bytes
    )
    command = [
        sys.executable,
        str(config.repo / "scripts" / "verify.py"),
        str(workspace),
        "--split",
        "model",
    ]
    run_options: dict[str, Any] = {
        "text": True,
        "capture_output": True,
        "timeout": float(config.timeout),
        "check": False,
        "env": _clean_env(),
        "cwd": workspace,
    }
    if os.name == "posix":
        run_options["preexec_fn"] = _verification_limits
    try:
        result = subprocess.run(command, **run_options)
    except subprocess.TimeoutExpired:
        return {
            "verification_status": "timeout",
            "verification_returncode": None,
            "verification_error": f"vérification > {config.timeout:g}s",
            "brickbench_valid": None,
        }
    _write_log(workspace / "verify.stdout.log", result.stdout)
    _write_log(workspace / "verify.stderr.log", result.stderr)
    if (
        _read_limited_bytes(build, MAX_INPUT_BYTES, "build.py") != build_bytes
        or _read_limited_bytes(mpd, MAX_INPUT_BYTES, "model.mpd") != mpd_bytes
        or _read_limited_bytes(
            conversion_path, MAX_INPUT_BYTES, "conversion.json"
        ) != conversion_bytes
    ):
        raise ConversionError(
            "build.py, model.mpd ou conversion.json modifié pendant verify.py"
        )
    report_path = workspace / "verification.json"
    if not report_path.is_file():
        return {
            "verification_status": "error",
            "verification_returncode": result.returncode,
            "verification_error": "verification.json absent",
            "brickbench_valid": None,
        }
    report = _read_json_object(report_path, "verification.json", MAX_VERIFICATION_BYTES)
    valid, row = _validate_verification_report(
        report, expected_parts, build_hash, mpd_hash
    )
    expected_code = 0 if valid else 1
    row.update({
        "verification_status": "valid" if valid else "invalid",
        "verification_returncode": result.returncode,
        "verification_error": None,
    })
    if result.returncode != expected_code:
        row["verification_status"] = "error"
        row["verification_error"] = "code de sortie incohérent avec verification.json"
        row["brickbench_valid"] = None
    return row


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    generated = sum(row.get("generated") is True for row in rows)
    converted = sum(row.get("conversion_status") == "ok" for row in rows)
    verified_rows = [row for row in rows if row.get("verification_status") in {"valid", "invalid"}]
    valid_rows = [row for row in verified_rows if row.get("verification_status") == "valid"]
    verified = len(verified_rows)
    valid = len(valid_rows)

    def mean(values: Iterable[float], count: int) -> float | None:
        materialized = list(values)
        return round(sum(materialized) / count, 6) if count else None

    def parts(row: dict[str, Any]) -> float:
        # Après conversion sans verify, conversion_parts est la seule mesure
        # disponible. Un échec de génération/conversion n'a, lui, aucune pièce.
        # En revanche, une mesure présente mais impossible n'est jamais convertie
        # en zéro : elle doit être corrigée plutôt que masquée dans une moyenne.
        for key in ("parts", "conversion_parts"):
            if key not in row or row[key] is None:
                continue
            value = row[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} doit être un compteur numérique")
            try:
                number = float(value)
            except (OverflowError, ValueError) as exc:
                raise ValueError(f"{key} invalide") from exc
            if (
                not math.isfinite(number)
                or not 0 <= number <= MAX_INPUT_PARTS
                or not number.is_integer()
            ):
                raise ValueError(f"{key} hors bornes ou non entier: {value!r}")
            return number
        if (
            row.get("verification_status") in {"valid", "invalid"}
            or row.get("conversion_status") == "ok"
        ):
            raise ValueError("compteur de pièces absent après conversion/vérification")
        return 0.0

    for row in valid_rows:
        if parts(row) > MODEL_MAX_PIECES:
            raise ValueError("un verdict valid ne peut pas dépasser MODEL_MAX_PIECES")
    all_parts = [parts(row) for row in rows]
    evaluated_parts = [parts(row) for row in verified_rows]
    valid_parts = [parts(row) for row in valid_rows]
    verification_disabled = bool(rows) and all(
        row.get("verification_status") == "disabled" for row in rows
    )
    summary = {
        "total": total,
        "generated": generated,
        "generation_failed": total - generated,
        "converted": converted,
        "conversion_failed": generated - converted,
        "verified": verified,
        "valid": valid,
        "invalid": verified - valid,
        "not_evaluated": total - verified,
        "valid_rate": (
            round(valid / total, 6) if total and not verification_disabled else None
        ),
        "valid_rate_evaluated": round(valid / verified, 6) if verified else None,
        "mean_parts_all_failures_zero": mean(all_parts, total),
        "mean_parts_evaluated": mean(evaluated_parts, verified),
        "mean_parts_valid": mean(valid_parts, valid),
        "generation_statuses": dict(sorted(Counter(
            str(row.get("generation_status")) for row in rows
        ).items())),
        "verification_statuses": dict(sorted(Counter(
            str(row.get("verification_status")) for row in rows
        ).items())),
        "vqa": None,
        "elo": None,
    }
    summary.update(taxonomy_summary(list(rows)))
    return summary


def run_benchmark(config: BenchmarkConfig) -> dict[str, Any]:
    repo = config.repo.resolve()
    verify_script = repo / "scripts" / "verify.py"
    tasks_path = repo / "benchmark" / "model" / "tasks.json"
    if not verify_script.is_file() or not tasks_path.is_file():
        raise ValueError("dépôt BrickAgent incomplet : scripts/verify.py et benchmark/model/tasks.json requis")
    commit = _git_commit(repo)
    if config.expected_commit is not None and commit != config.expected_commit:
        raise ValueError(
            f"commit BrickAgent {commit!r} différent du commit épinglé {config.expected_commit!r}"
        )
    tasks_sha256 = _sha256(tasks_path)
    if (
        config.expected_tasks_sha256 is not None
        and tasks_sha256 != config.expected_tasks_sha256
    ):
        raise ValueError(
            f"tasks.json SHA-256 {tasks_sha256} différent de l'empreinte épinglée "
            f"{config.expected_tasks_sha256}"
        )
    bricknet_repo = repo.parent / "BrickNet"
    bricknet_commit = _git_commit(bricknet_repo) if bricknet_repo.is_dir() else None
    if bricknet_commit is not None and bricknet_commit != BRICKNET_COMMIT:
        raise ValueError(
            f"commit BrickNet {bricknet_commit!r} différent du commit épinglé {BRICKNET_COMMIT!r}"
        )
    source_hashes = _legocad_source_hashes()
    legocad_repo = _legocad_repo()
    legocad_commit = _git_commit(legocad_repo) if legocad_repo is not None else None
    legocad_dirty = _git_worktree_dirty(legocad_repo) if legocad_repo is not None else None
    tasks = load_tasks(tasks_path)
    selected = tasks[: config.limit] if config.limit is not None else tasks
    output = config.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest: dict[str, Any] = {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "metric_schema": "brickbench-model-valid-v2",
        "taxonomy_schema": TAXONOMY_SCHEMA,
        "artifact_layout": "tasks/model-NNN/workspace",
        "benchmark": "BrickBench Model/Valid via legoCAD",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "complete": False,
        "legocad_version": VERSION,
        "legocad_commit": legocad_commit,
        "legocad_worktree_dirty": legocad_dirty,
        "legocad_sources_sha256": source_hashes,
        "python": sys.version.split()[0],
        "brickagent_commit": commit,
        "brickagent_worktree_dirty": _git_worktree_dirty(repo),
        "bricknet_commit_documented": BRICKNET_COMMIT,
        "bricknet_commit_observed": bricknet_commit,
        "bricknet_worktree_dirty": (
            _git_worktree_dirty(bricknet_repo) if bricknet_repo.is_dir() else None
        ),
        "packages": {
            name: _package_version(name)
            for name in ("brickagent", "bricknet", "pybullet", "numpy", "scipy")
        },
        "tasks_sha256": tasks_sha256,
        "verify_sha256": _sha256(verify_script),
        "suite_total": len(tasks),
        "question_count": sum(task.question_count for task in tasks),
        "configuration": {
            "candidates": config.candidates,
            "seed": config.seed,
            "use_llm": False,
            "max_pieces": MODEL_MAX_PIECES,
            "timeout_seconds": config.timeout,
            "allow_aliases": config.allow_aliases,
            "verify": config.verify,
            "limit": config.limit,
        },
        "oracle": "BrickAgent scripts/verify.py --split model",
        "limits": {
            "vqa": "non exécuté",
            "elo": "non exécuté",
            "input": ".ldr plat legoCAD uniquement ; aucune ligne/pièce ignorée",
            "security": "verify.py exécuté seulement sur les build.py générés et validés AST",
            "comparison": "Ne pas comparer ce taux aux métriques internes sans protocole identique",
        },
    }
    rows: list[dict[str, Any]] = []
    for task in selected:
        task_root = resolve_inside(output, "tasks")
        workspace = resolve_inside(task_root, task.identifier)
        home = resolve_inside(output, "homes") / task.identifier
        workspace.mkdir(parents=True, exist_ok=False)
        home.mkdir(parents=True, exist_ok=False)
        row: dict[str, Any] = {
            "id": task.identifier,
            "workspace_path": f"tasks/{task.identifier}/workspace",
            "generated": False,
            "generation_status": "not_run",
            "conversion_status": "not_run",
            "verification_status": "not_run" if config.verify else "disabled",
            "brickbench_valid": None,
        }
        try:
            row.update(_generate_task(task, workspace, home, config))
            if row.get("generated"):
                conversion_workspace = resolve_inside(workspace, "workspace")
                try:
                    conversion = export_workspace(
                        workspace / "legocad.ldr",
                        conversion_workspace,
                        task.identifier,
                        allow_aliases=config.allow_aliases,
                    )
                except Exception as exc:  # isole les erreurs du convertisseur externe
                    row["conversion_status"] = "error"
                    row["conversion_error"] = f"{type(exc).__name__}: {exc}"
                else:
                    row["conversion_status"] = "ok"
                    row["conversion_parts"] = conversion["parts"]
                    row["conversion_aliases"] = conversion["aliases"]
                    if config.verify:
                        try:
                            row.update(_verify_task(conversion_workspace, config))
                        except Exception as exc:  # erreur verify.py distincte de la conversion
                            row["verification_status"] = "error"
                            row["verification_error"] = f"{type(exc).__name__}: {exc}"
            else:
                row["conversion_status"] = "skipped"
        except Exception as exc:  # une tâche externe ne doit pas perdre tout le run
            row["generation_status"] = "error"
            row["generation_error"] = f"{type(exc).__name__}: {exc}"
            row["conversion_status"] = "skipped"
        rows.append(row)
        summary = summarize(rows)
        write_json(output / "summary.json", summary)
        write_json(
            output / "results.json",
            {"manifest": manifest, "summary": summary, "results": rows},
        )
        print(
            f"{task.identifier}: generation={row.get('generation_status')} "
            f"conversion={row.get('conversion_status')} "
            f"verification={row.get('verification_status')}",
            file=sys.stderr,
            flush=True,
        )
    summary = summarize(rows)
    manifest["complete"] = True
    manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json(output / "summary.json", summary)
    write_json(
        output / "results.json",
        {"manifest": manifest, "summary": summary, "results": rows},
    )
    write_json(output / "manifest.json", manifest)
    return {"manifest": manifest, "summary": summary, "results": rows}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Adaptateur legoCAD → BrickAgent et benchmark BrickBench Model/Valid"
    )
    parser.add_argument("--repo", type=Path, required=True, help="clone BrickAgent épinglé")
    parser.add_argument("--out", type=Path, required=True, help="nouveau répertoire de résultats")
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--limit", type=int, help="limiter aux N premiers prompts (1–100)")
    parser.add_argument("--timeout", type=float, default=120.0, help="timeout par étape en secondes")
    parser.add_argument(
        "--allow-aliases",
        action="store_true",
        help="autoriser les alias « Moved to » legoCAD à transformation identité",
    )
    parser.add_argument("--no-verify", action="store_true", help="convertir sans exécuter verify.py")
    parser.add_argument("--expected-commit", default=BRICKAGENT_COMMIT)
    parser.add_argument("--expected-tasks-sha256", default=BRICKBENCH_TASKS_SHA256)
    parser.add_argument("--strict", action="store_true", help="échoue si une tâche n'est pas valide BrickBench")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.strict and args.no_verify:
        raise SystemExit("--strict est incompatible avec --no-verify")
    try:
        config = BenchmarkConfig(
            repo=args.repo,
            output=args.out,
            candidates=args.candidates,
            seed=args.seed,
            limit=args.limit,
            timeout=args.timeout,
            allow_aliases=args.allow_aliases,
            verify=not args.no_verify,
            expected_commit=args.expected_commit,
            expected_tasks_sha256=args.expected_tasks_sha256,
        )
        result = run_benchmark(config)
    except (OSError, ValueError, ConversionError, json.JSONDecodeError) as exc:
        print(f"erreur: {exc}", file=sys.stderr)
        return 2
    summary = result["summary"]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.strict and (
        summary["valid"] != summary["total"] or summary["not_evaluated"]
    ):
        return 1
    return 0


__all__ = [
    "APPROVED_PART_ALIASES",
    "BENCHMARK_SCHEMA_VERSION",
    "BRICKAGENT_COMMIT",
    "BRICKBENCH_TASKS_SHA256",
    "BRICKNET_COMMIT",
    "BenchmarkConfig",
    "ConversionError",
    "LEGOCAD_SOURCE_FILES",
    "Placement",
    "Task",
    "build_python",
    "export_workspace",
    "load_tasks",
    "main",
    "read_ldraw",
    "run_benchmark",
    "summarize",
    "validate_build_python",
]


if __name__ == "__main__":
    raise SystemExit(main())
