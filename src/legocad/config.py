"""Configuration partagé entre la CLI, le serveur Web et MCP.

Les limites sont volontairement centralisées : une entrée doit être refusée
avant qu'une grille ou un modèle coûteux ne soit alloué.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

from legocad.paths import PROJECT as PROJECT  # ré-export compatibilité

MAX_DIM = 96
MAX_VOXELS = 60_000
MAX_DSL_OPS = 256
MAX_OPERATION_CELLS = MAX_VOXELS
MAX_ABS_COORDINATE = 10_000
MAX_PROMPT_CHARS = 4_000
MAX_NAME_CHARS = 40
MAX_PARTS_PER_STEP = 100
MAX_COMPONENTS = 6
MAX_UPLOAD_BYTES = 3 * 1024 * 1024
MAX_GENERATE_BODY_BYTES = 64 * 1024
MAX_IMPORT_BODY_BYTES = 5 * 1024 * 1024
RUNNER_TIMEOUT_S = 30
VERSION = "3.0.0"
RUNNER_MEMORY_BYTES = 512 * 1024 * 1024


@dataclass(slots=True)
class GenerateOptions:
    """Options canoniques d'une génération.

    Les interfaces doivent convertir leurs entrées vers cet objet au lieu de
    construire chacune un ``argparse.Namespace`` différent.
    """

    shape: str | None = None
    vox: str | None = None
    ldr: str | None = None
    image: str | None = None
    name: str | None = None
    width: int | None = None
    parts_per_step: int = 12
    no_tiles: bool = False
    no_tile_cap: bool = False
    preserve_symmetry_x: bool = False
    stack: bool = False
    no_render: bool = False
    no_notice: bool = False
    no_notice_render: bool = False
    video: bool = False
    json: bool = False
    ldr_native: bool = False
    rebrickable: bool = False
    views: bool = False
    pdf: bool = False
    max_components: int = 1
    studs: float = 0.0
    preserve_colors: tuple[str, ...] = ()
    no_snot: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.preserve_symmetry_x, bool):
            raise ValueError("preserve_symmetry_x doit être un booléen")
        if self.width is not None and (
            isinstance(self.width, bool)
            or not isinstance(self.width, int)
            or not 1 <= self.width <= MAX_DIM
        ):
            raise ValueError(f"width doit être un entier entre 1 et {MAX_DIM}")
        if (
            isinstance(self.parts_per_step, bool)
            or not isinstance(self.parts_per_step, int)
            or not 1 <= self.parts_per_step <= MAX_PARTS_PER_STEP
        ):
            raise ValueError(
                f"parts_per_step doit être entre 1 et {MAX_PARTS_PER_STEP}"
            )
        if (
            isinstance(self.max_components, bool)
            or not isinstance(self.max_components, int)
            or not 1 <= self.max_components <= MAX_COMPONENTS
        ):
            raise ValueError(
                f"max_components doit être entre 1 et {MAX_COMPONENTS}"
            )
        if (
            isinstance(self.studs, bool)
            or not isinstance(self.studs, (int, float))
            or not 0.0 <= float(self.studs) <= 1.0
        ):
            raise ValueError("studs doit être un nombre entre 0 et 1")
        self.studs = float(self.studs)
        if not isinstance(self.preserve_colors, tuple) or isinstance(
            self.preserve_colors, (str, bytes)
        ):
            raise ValueError("preserve_colors doit être un tuple de codes LDraw")
        colors: list[str] = []
        for code in self.preserve_colors:
            if isinstance(code, bool) or not isinstance(code, (str, int)):
                raise ValueError("chaque couleur à préserver doit être un code LDraw")
            normalized = str(code)
            if not normalized.isdigit():
                raise ValueError(f"code couleur LDraw invalide : {code!r}")
            colors.append(normalized)
        self.preserve_colors = tuple(dict.fromkeys(colors))

    @classmethod
    def from_namespace(cls, value: Any) -> "GenerateOptions":
        """Convertit un ancien Namespace en options validées."""
        names = {field.name for field in fields(cls)}
        values = {name: getattr(value, name) for name in names if hasattr(value, name)}
        return cls(**values)

    def to_namespace(self) -> Any:
        """Fournit une vue compatible pendant la migration des appelants."""
        from argparse import Namespace

        return Namespace(**{field.name: getattr(self, field.name) for field in fields(self)})
