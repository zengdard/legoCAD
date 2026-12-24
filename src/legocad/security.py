"""Primitives de sécurité partagées par les points d'entrée."""
from __future__ import annotations

import json
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from legocad.config import MAX_NAME_CHARS
from legocad.paths import OUT_DIR

_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,38}[A-Za-z0-9])?$")


def safe_name(value: Any, default: str = "model") -> str:
    """Valide un nom utilisé dans un chemin, sans le transformer silencieusement.

    Les séparateurs, ``..``, les caractères de contrôle et les noms de plus de
    40 caractères sont refusés. Les interfaces qui acceptent une phrase comme
    nom doivent d'abord produire un identifiant avec ``slugify_name``.
    """
    if value is None or not str(value).strip():
        return default
    name = str(value).strip()
    if len(name) > MAX_NAME_CHARS or not _NAME_RE.fullmatch(name):
        raise ValueError(
            "nom invalide : 1 à 40 caractères alphanumériques, '_' ou '-', "
            "sans séparateur de chemin"
        )
    if name in {".", ".."}:
        raise ValueError("nom invalide")
    return name


def slugify_name(value: Any, default: str = "model") -> str:
    """Transforme un libellé libre en identifiant puis le valide."""
    raw = str(value or "").strip() or default
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")[:MAX_NAME_CHARS]
    slug = slug.strip("_-") or default
    return safe_name(slug, default)


def resolve_inside(root: Path, name: str, suffix: str = "") -> Path:
    """Construit ``root / name`` et vérifie qu'il reste dans ``root``."""
    safe = safe_name(name)
    root = root.resolve()
    target = (root / f"{safe}{suffix}").resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("chemin interdit") from exc
    return target


@contextmanager
def job_tempdir(prefix: str = "legocad-") -> Iterator[Path]:
    """Répertoire unique nettoyé automatiquement, jamais partagé entre jobs."""
    with tempfile.TemporaryDirectory(prefix=prefix) as directory:
        yield Path(directory)


def write_json(path: Path, value: Any) -> None:
    """Écrit du JSON UTF-8 de manière atomique dans le même répertoire."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def ensure_project_out() -> Path:
    out = OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    return out
