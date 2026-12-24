"""Manifeste de provenance et métadonnées de reproductibilité."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from legocad.config import VERSION, GenerateOptions
from legocad.paths import DATA_DIR, PROJECT
from legocad.security import write_json


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _git_state() -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            result = subprocess.run(
                ["git", "-C", str(PROJECT), *args],
                capture_output=True,
                text=True,
                timeout=5,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    commit = git("rev-parse", "HEAD")
    if not commit:
        return {"available": False}
    dirty = git("status", "--porcelain")
    return {
        "available": True,
        "commit": commit,
        "dirty": bool(dirty),
    }


def runtime_info() -> dict[str, Any]:
    return {
        "legocad_version": VERSION,
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "platform": platform.system(),
        "machine": platform.machine(),
        "git": _git_state(),
    }


def _file_input(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    path = Path(value)
    return {
        "name": path.name,
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def _catalog_input(name: str) -> dict[str, Any] | None:
    """Empreinte d'un catalogue embarqué dans le package (legocad/data/)."""
    path = DATA_DIR / name
    if not path.is_file():
        return None
    return {"path": f"data/{name}", "sha256": sha256_file(path)}


def _public_options(options: GenerateOptions) -> dict[str, Any]:
    values = dataclasses.asdict(options)
    for key in ("vox", "ldr", "image"):
        if values.get(key):
            values[key] = Path(values[key]).name
    return values


def public_generation(generation: dict[str, Any] | None) -> dict[str, Any]:
    if not generation:
        return {}
    # Copie par sérialisation pour ne pas conserver d'objets Python arbitraires.
    values: dict[str, Any] = json.loads(
        json.dumps(generation, ensure_ascii=False, default=str))
    prompt = values.pop("prompt", None)
    if isinstance(prompt, str):
        values["prompt_sha256"] = sha256_text(prompt)
    return values


def build_source(
    options: GenerateOptions,
    name: str,
    generation: dict[str, Any] | None = None,
    artifacts: Iterable[str | Path] = (),
    brickify_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    inputs = {
        key: value
        for key, value in {
            "vox": _file_input(options.vox),
            "ldr": _file_input(options.ldr),
            "image": _file_input(options.image),
        }.items()
        if value is not None
    }
    artifact_values = []
    for value in artifacts:
        path = Path(value)
        if path.is_file():
            artifact_values.append({
                "name": path.name,
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            })
    source: dict[str, Any] = {
        "schema_version": 1,
        "name": name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "pipeline": "volume-v2",
        "shape": options.shape,
        "width": options.width,
        # Options GenerateOptions demandées ; le bloc brickify_options ci-dessous
        # enregistre séparément la compilation exacte lorsqu'elle est imposée.
        "options": _public_options(options),
        "inputs": inputs,
        "catalogs": [
            value
            for value in (
                _catalog_input("pieces_catalog.json"),
                _catalog_input("part_colors.json"),
                _catalog_input("bricklink_colors.json"),
            )
            if value is not None
        ],
        "generation": public_generation(generation),
        "runtime": runtime_info(),
        "artifacts": sorted(artifact_values, key=lambda item: item["name"]),
    }
    if brickify_options is not None:
        source["brickify_options"] = dict(brickify_options)
    return source


def write_source(
    options: GenerateOptions,
    name: str,
    out: Path,
    generation: dict[str, Any] | None = None,
    artifacts: Iterable[str | Path] = (),
    brickify_options: dict[str, Any] | None = None,
) -> Path:
    path = out / "source.json"
    source = build_source(options, name, generation, artifacts, brickify_options)
    write_json(path, source)
    return path
