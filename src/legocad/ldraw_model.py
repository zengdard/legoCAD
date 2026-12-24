#!/usr/bin/env python3
"""Générateur de modèles LDraw : assemble des fichiers .ldr à partir d'un
catalogue de pièces, sur une grille de studs, avec détection de collision.

Repère LDraw : X vers la droite, Y vers le bas, Z vers l'avant.
  - 1 stud = 20 LDU ; hauteur brique = 24 LDU ; hauteur plaque = 8 LDU.
  - Le plan de pose du niveau ``y`` est à Y=-y*8. Les origines natives des
    pièces ne sont ni toutes centrées ni toutes en haut : l'export aligne les
    bornes réelles tournées sur ce plan et sur le coin X/Z de la grille.

L'API publique travaille en coordonnées "briques" :
  place(part_id, x, z, y=0, color="4", rot=0)
    x, z : coin du côté stud le plus petit (coin avant-gauche, avant rotation)
    y    : niveau en PLAQUES (1 brique = 3, 1 plaque = 1)
    rot  : 0 ou 90 (degrés, rotation autour de Y)
"""
from __future__ import annotations

import itertools
import json
import math
from pathlib import Path

from legocad.paths import DATA_DIR, LDRAW_DIR


from legocad.part_rules import (BOTTOM_ORIGIN_PARTS, LEVEL_BRICK,
                        LDU_PER_LEVEL, NOMINAL_H, PART_LEVEL_OVERRIDES,
                        STUD, part_levels)

# Alias historiques conservés : build_order.py, les tests et des scripts
# importent ces noms depuis ldraw_model. La source unique est part_rules.py.
_NOMINAL_H = NOMINAL_H
_PART_LEVELS = PART_LEVEL_OVERRIDES
_BOTTOM_ORIGIN = BOTTOM_ORIGIN_PARTS

_CATALOG_PATH = DATA_DIR / "pieces_catalog.json"
_catalog = json.loads(_CATALOG_PATH.read_text())
PARTS = _catalog["parts"]
COLORS = _catalog["colors"]

# Résolution étendue : une pièce de la bibliothèque LDraw complète (~25 000)
# peut être posée si ses .dat sont disponibles. Sans dimensions réelles, la
# pose échoue explicitement ; les IDs du runtime sont dans le catalogue embarqué.


def _part_data(part_id: str) -> dict | None:
    """Fiche unifiée d'une pièce : catalogue curé d'abord, index complet ensuite."""
    if part_id in PARTS:
        data = dict(PARTS[part_id])
        if part_id in _PART_LEVELS:
            data["levels"] = _PART_LEVELS[part_id]
        return data
    from legocad import parts_index
    from legocad import build_catalog
    info = parts_index.get(part_id)
    if info is None:
        return None
    path = LDRAW_DIR / "parts" / f"{part_id}.dat"
    return build_catalog.runtime_part(path, info)


Vector3 = tuple[float, float, float]
Matrix3 = tuple[
    float, float, float, float, float, float, float, float, float
]


def part_bounds(part: dict) -> tuple[Vector3, Vector3]:
    """Valide et retourne les bornes surfaciques locales ``(lo, hi)``.

    Une dimension seule ne décrit pas une pose : une pente peut avoir son
    origine sur la face supérieure, décentrée par rapport à son empreinte.
    L'absence de bornes est une erreur explicite plutôt qu'une pose inventée.
    """
    raw = part.get("bounds_ldu")
    try:
        lo_raw = raw["lo"]
        hi_raw = raw["hi"]
        if len(lo_raw) != 3 or len(hi_raw) != 3:
            raise ValueError
        values = tuple(float(value) for value in (*lo_raw, *hi_raw))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"Pièce {part.get('id', '?')}: bounds_ldu lo/hi à 3 coordonnées requis"
        ) from exc
    if any(isinstance(value, bool) for value in (*lo_raw, *hi_raw)) or not all(
        math.isfinite(value) for value in values
    ):
        raise ValueError(f"Pièce {part.get('id', '?')}: bounds_ldu non finies")
    lo: Vector3 = (values[0], values[1], values[2])
    hi: Vector3 = (values[3], values[4], values[5])
    if any(hi[axis] <= lo[axis] for axis in range(3)):
        raise ValueError(f"Pièce {part.get('id', '?')}: bornes lo/hi invalides")
    return lo, hi


def rotation_matrix(rot: int) -> Matrix3:
    """Matrice LDraw row-major d'une rotation Y prise en charge."""
    matrices: dict[int, Matrix3] = {
        0: (1, 0, 0, 0, 1, 0, 0, 0, 1),
        90: (0, 0, 1, 0, 1, 0, -1, 0, 0),
        180: (-1, 0, 0, 0, 1, 0, 0, 0, -1),
        270: (0, 0, -1, 0, 1, 0, 1, 0, 0),
    }
    try:
        return matrices[rot]
    except KeyError as exc:
        raise ValueError(f"Rotation {rot} non supportée (0/90/180/270)") from exc


def rotated_part_bounds(
    part: dict, matrix: Matrix3
) -> tuple[Vector3, Vector3]:
    """Tourne les huit coins des bornes locales, sans supposer un centre."""
    lo, hi = part_bounds(part)
    a, b, c, d, e, f, g, h, i = matrix
    points = [
        (
            a * x + b * y + c * z,
            d * x + e * y + f * z,
            g * x + h * y + i * z,
        )
        for x, y, z in itertools.product(*zip(lo, hi))
    ]
    return (
        tuple(min(point[axis] for point in points) for axis in range(3)),
        tuple(max(point[axis] for point in points) for axis in range(3)),
    )


def transformed_part_bounds(
    part: dict, pos: Vector3, matrix: Matrix3
) -> tuple[Vector3, Vector3]:
    """Bornes monde d'une ligne type 1 (translation puis rotation native)."""
    lo, hi = rotated_part_bounds(part, matrix)
    return (
        tuple(pos[axis] + lo[axis] for axis in range(3)),
        tuple(pos[axis] + hi[axis] for axis in range(3)),
    )


def grid_to_ldraw(
    part: dict, x: int, z: int, y: int, rot: int
) -> tuple[Vector3, Matrix3]:
    """Convertit une cellule de grille en pose native LDraw.

    Après transformation, le minimum X/Z est exactement ``x*20``/``z*20`` et
    le maximum Y est ``-y*8``. La hauteur de construction reste celle de la
    grille ; les tenons inclus dans les bornes ne changent pas cette règle.
    """
    matrix = rotation_matrix(rot)
    lo, hi = rotated_part_bounds(part, matrix)
    pos = (
        x * STUD - lo[0],
        -y * LDU_PER_LEVEL - hi[1],
        z * STUD - lo[2],
    )
    return pos, matrix


class CollisionError(ValueError):
    pass


class UnknownPartError(ValueError):
    pass


class LDrawModel:
    def __init__(self, name: str = "model"):
        self.name = name
        self.bricks: list[dict] = []      # ordre de pose = ordre de construction
        self.steps: list[int] = []        # indices (dans bricks) où commencer un step
        self._occupied: dict[tuple, int] = {}  # (x_cell, y_level, z_cell) -> index brique
        self._dup_index: dict[tuple, int] = {}  # (part_id, x, z, y, rot, color) -> index
        self._resolved: dict[str, dict] = {}   # cache de fiches de pièces
        self.warnings: list[str] = []
        # pièces hors grille (SNOT) : lignes LDraw complètes, exclues du
        # graphe de stabilité vertical mais incluses dans l'export et le BOM.
        self.extras: list[dict] = []
        # Coordonnées du cap réellement ajouté par la dernière passe brickify.
        # Attribut de travail, non sérialisé dans le LDraw ; il permet aux
        # reprises de retirer exactement ce cap plutôt qu'un cap recalculé.
        self.tile_cap_cells: list[tuple[int, int, int]] = []
        self.autofit = False  # si True, une collision décale la pièce au lieu d'échouer

    def part(self, part_id: str) -> dict:
        if part_id not in self._resolved:
            data = _part_data(part_id)
            if data is None:
                raise UnknownPartError(
                    f"Pièce {part_id} introuvable ou dimensions .dat indisponibles. "
                    "Utilise un ID du catalogue embarqué ; pour une pièce hors "
                    "catalogue, monte la bibliothèque LDraw complète (LDRAW_DIR).")
            self._resolved[part_id] = data
        return self._resolved[part_id]

    # ------------------------------------------------------------------ #
    def place(self, part_id: str, x: int, z: int, y: int = 0,
              color: str = "4", rot: int = 0) -> dict:
        """Pose une pièce. Retourne la brique ajoutée.
        Lève UnknownPartError / CollisionError."""
        part = self.part(part_id)

        # pose idempotente : le doublon exact est ignoré silencieusement.
        # Index de doublons en O(1) au lieu du balayage de toutes les
        # pièces ; reconstruit par reindex() après toute mutation directe
        # de self.bricks.
        existing = self._dup_index.get((part_id, x, z, y, rot, str(color)))
        if existing is not None and existing < len(self.bricks):
            return self.bricks[existing]

        sx, sz = self._footprint(part, rot)
        if abs(part["studs_x"] - round(part["studs_x"])) > 0.05 or \
           abs(part["studs_z"] - round(part["studs_z"])) > 0.05:
            self.warnings.append(
                f"{part_id} ({part['desc']}) a une empreinte non entière "
                f"({part['studs_x']}x{part['studs_z']} studs) : arrondie à {sx}x{sz}.")
        level_h = part_levels(part)
        try:
            self._check_collision(x, z, y, sx, sz, level_h, part)
        except CollisionError:
            if not self.autofit:
                raise
            # auto-réparation : premier emplacement libre voisin (spirale)
            placed = False
            for r in (1, 2, 3):
                for dx in range(-r, r + 1):
                    for dz in range(-r, r + 1):
                        if max(abs(dx), abs(dz)) != r:
                            continue
                        try:
                            self._check_collision(x + dx, z + dz, y, sx, sz,
                                                  level_h, part)
                        except CollisionError:
                            continue
                        x, z = x + dx, z + dz
                        placed = True
                        break
                    if placed:
                        break
                if placed:
                    break
            if not placed:
                self.warnings.append(f"{part_id} en ({x},{z}) rejetée: "
                                     "aucun emplacement libre voisin")
                return {"part_id": part_id, "x": x, "z": z, "y": y,
                        "color": str(color), "rot": rot, "rejected": True}

        brick = {"part_id": part_id, "x": x, "z": z, "y": y,
                 "color": str(color), "rot": rot}
        self.bricks.append(brick)
        index = len(self.bricks) - 1
        for cx in range(x, x + sx):
            for cz in range(z, z + sz):
                for cy in range(y, y + level_h):
                    self._occupied[(cx, cy, cz)] = index
        self._dup_index[(brick["part_id"], brick["x"], brick["z"],
                         brick["y"], brick["rot"], brick["color"])] = index
        return brick

    def subset(self, indices) -> "LDrawModel":
        """Sous-modèle composé de pièces choisies (analyse par composant)."""
        sub = LDrawModel(f"{self.name}_part")
        for i in indices:
            sub.bricks.append(dict(self.bricks[i]))
        sub._rebuild_occupied()
        return sub

    def add_extra(self, part_id: str, pos_ldu, matrix, color: str = "4") -> dict:
        """Ajoute une pièce SNOT hors grille (position + matrice LDraw)."""
        self.part(part_id)          # valide que la pièce existe
        extra = {"part_id": str(part_id), "color": str(color),
                 "pos": tuple(float(v) for v in pos_ldu),
                 "matrix": tuple(float(v) for v in matrix)}
        self.extras.append(extra)
        return extra

    def remove(self, index: int) -> dict:
        """Retire une pièce (utilisé par les passes de détail : pentes)."""
        brick = self.bricks.pop(index)
        self._rebuild_occupied()
        return brick

    def try_place(self, part_id: str, x: int, z: int, y: int = 0,
                  color: str = "4", rot: int = 0) -> bool:
        """Comme place() mais retourne False au lieu de lever une exception
        si la pose est impossible (collision ou pièce inconnue)."""
        try:
            self.place(part_id, x, z, y, color, rot)
            return True
        except (CollisionError, UnknownPartError, ValueError):
            return False

    # ------------------------------------------------------------------ #
    # Primitives de haut niveau : le script décrit des volumes, le moteur
    # choisit les pièces et gère les collisions. C'est ce qui évite au LLM
    # de calculer des coordonnées une par une.
    # ------------------------------------------------------------------ #

    def slab(self, x: int, z: int, w: int, d: int, y: int = 0, color: str = "4",
             layers: int = 1, openings: list | None = None,
             part_override: str | None = None) -> int:
        """Pave un rectangle de w x d studs (coin en x,z) sur `layers` niveaux
        de briques, en choisissant les plus grandes pièces possibles.
        `openings` : liste de (ox, oz, ow, od) en studs, laissées vides à tous
        les niveaux (portes, fenêtres, puits). Retourne le nombre de pièces posées.
        Un mur est un slab de profondeur 1 ; un toit/sol, un slab de layers=1."""
        open_cells = set()
        for (ox, oz, ow, od) in (openings or []):
            for cx in range(ox, ox + ow):
                for cz in range(oz, oz + od):
                    open_cells.add((cx, cz))
        placed = 0
        for layer in range(max(1, layers)):
            ly = y + layer * LEVEL_BRICK
            zz = z
            while zz < z + d:
                band = 2 if zz + 2 <= z + d else 1
                xx = x
                while xx < x + w:
                    for (pw, pd, pid) in ((4, band, "3001" if band == 2 else "3010"),
                                          (2, band, "3003" if band == 2 else "3004"),
                                          (1, band, "3004" if band == 2 else "3005")):
                        if xx + pw > x + w:
                            continue
                        cells = [(cx, cz) for cx in range(xx, xx + pw)
                                 for cz in range(zz, zz + pd)]
                        if any(c in open_cells for c in cells):
                            continue
                        rot = 90 if (band == 2 and pw == 1) else 0
                        if self.try_place(part_override or pid, xx, zz, ly,
                                          color, rot):
                            placed += 1
                            xx += pw
                            break
                    else:
                        xx += 1  # cellule occupée : on avance d'un stud
                zz += band
        return placed

    def column(self, x: int, z: int, layers: int, color: str = "4",
               part: str = "3005") -> int:
        """Empile `layers` briques (ou la pièce `part`) à la verticale."""
        placed = 0
        for i in range(max(1, layers)):
            if self.try_place(part, x, z, i * LEVEL_BRICK, color):
                placed += 1
        return placed

    def clearance(self, x: int, z: int, w: int, d: int, layers: int,
                  y: int = 0) -> bool:
        """Vrai si le volume w x d x layers est entièrement libre."""
        for cx in range(x, x + w):
            for cz in range(z, z + d):
                for cy in range(y, y + layers * LEVEL_BRICK):
                    if (cx, cy, cz) in self._occupied:
                        return False
        return True

    # ------------------------------------------------------------------ #
    def stability(self) -> dict:
        """Rapport de stabilité physique (appui, porte-à-faux, basculement).
        `min_stability` est le maillon faible : 1.0 = tout est stable."""
        from legocad import stability as _st
        return _st.analyze(self)

    def connectivity(self) -> dict:
        """Composantes connexes réelles : deux pièces ne sont connectées que
        par des studs (voir tools/studs.py). Un modèle soulevable n'a qu'un
        seul amas ; des pièces simplement accolées latéralement en forment
        plusieurs."""
        from legocad import studs
        comps = studs.components(self)
        sizes = sorted((len(c) for c in comps), reverse=True)
        return {"islands": len(sizes), "largest": sizes[0] if sizes else 0,
                "sizes": sizes[:8]}

    def add_step(self) -> None:
        """Termine l'étape de construction en cours (visible dans le timelapse)."""
        if self.bricks and len(self.steps) - 1 != len(self.bricks) - 1:
            self.steps.append(len(self.bricks))

    def _voxels(self):
        """Retourne (cellules par brique, index voxel -> brique)."""
        cells_per: list[list[tuple]] = []
        owner: dict[tuple, int] = {}
        for i, b in enumerate(self.bricks):
            part = self.part(b["part_id"])
            sx, sz = self._footprint(part, b["rot"])
            level_h = part_levels(part)
            cells = [(cx, cy, cz)
                     for cx in range(b["x"], b["x"] + sx)
                     for cz in range(b["z"], b["z"] + sz)
                     for cy in range(b["y"], b["y"] + level_h)]
            cells_per.append(cells)
            for c in cells:
                owner[c] = i
        return cells_per, owner

    def floating_bricks(self) -> list[int]:
        """Indices des pièces sans appui réel : aucune chaîne d'étuds ne les
        relie au sol (l'accolement latéral ne compte pas)."""
        if not self.bricks:
            return []
        from legocad import studs
        return studs.report(self)["unsupported"]

    def settle(self) -> int:
        """Repose les briques qui ne tiennent à rien (aucun support vertical,
        aucun accolement à une brique elle-même soutenue). Les briques tenues
        par leurs studs latéraux — planchers, toits, porte-à-faux volontaires —
        restent en place. Retourne le nombre de briques reposées."""
        floating = self.floating_bricks()
        if not floating:
            return 0
        cells_per, _ = self._voxels()
        # sommet atteint par colonne (x, z), en ignorant les flottantes
        tops: dict[tuple, int] = {}
        heights: dict[int, int] = {}
        for i, b in enumerate(self.bricks):
            if i in floating:
                continue
            part = self.part(b["part_id"])
            level_h = part_levels(part)
            heights[i] = level_h
            for (cx, cy, cz) in cells_per[i]:
                if cy == b["y"] + level_h - 1:
                    tops[(cx, cz)] = max(tops.get((cx, cz), 0), cy + 1)
        moved = 0
        for i in sorted(floating):
            b = self.bricks[i]
            part = self.part(b["part_id"])
            sx, sz = self._footprint(part, b["rot"])
            level_h = part_levels(part)
            cols = [(cx, cz) for cx in range(b["x"], b["x"] + sx)
                    for cz in range(b["z"], b["z"] + sz)]
            y_new = max((tops.get(c, 0) for c in cols), default=0)
            if y_new != b["y"]:
                b["y"] = y_new
                moved += 1
            for c in cols:
                tops[c] = y_new + level_h
        self._rebuild_occupied()
        return moved

    def reindex(self) -> None:
        """Reconstruit ``_occupied`` et l'index de doublons ``_dup_index``.

        À appeler après toute mutation directe de ``self.bricks`` qui ne
        passe pas par place()/remove() (suppression, réordonnancement,
        déplacement) — par exemple le ``session_undo`` du serveur MCP.
        Sans cela, les index pointent vers de mauvais indices.

        Délègue à ``_rebuild_occupied`` (implémentation historique) : ainsi
        un espion qui remplacerait ``reindex`` en rappelant
        ``_rebuild_occupied`` ne cause pas de récursion infinie.
        """
        self._rebuild_occupied()

    def _rebuild_occupied(self) -> None:
        """Implémentation de la reconstruction des index (occupancy +
        doublons). Conservée comme point d'entrée historique."""
        self._occupied = {}
        self._dup_index = {}
        for i, b in enumerate(self.bricks):
            part = self.part(b["part_id"])
            sx, sz = self._footprint(part, b["rot"])
            level_h = part_levels(part)
            for cx in range(b["x"], b["x"] + sx):
                for cz in range(b["z"], b["z"] + sz):
                    for cy in range(b["y"], b["y"] + level_h):
                        self._occupied[(cx, cy, cz)] = i
            self._dup_index[(b["part_id"], b["x"], b["z"], b["y"],
                             b["rot"], b["color"])] = i

    # ------------------------------------------------------------------ #
    @staticmethod
    def _footprint(part: dict, rot: int) -> tuple[int, int]:
        """Empreinte au sol en studs après rotation."""
        sx = max(1, round(part["studs_x"]))
        sz = max(1, round(part["studs_z"]))
        # les tuiles rondes etc. ont des empreintes fractionnaires : on
        # n'accepte que des pièces alignées sur la grille
        if rot in (90, 270):
            sx, sz = sz, sx
        return sx, sz

    def _check_collision(self, x, z, y, sx, sz, level_h, part=None):
        for cx in range(x, x + sx):
            for cz in range(z, z + sz):
                for cy in range(y, y + level_h):
                    if (cx, cy, cz) in self._occupied:
                        other = self._occupied[(cx, cy, cz)]
                        b = self.bricks[other]
                        raise CollisionError(
                            f"Collision en ({cx},{cy},{cz}) : ta pièce "
                            f"{part['id']} posée en ({x},{y},{z}) couvre "
                            f"x:{x}..{x+sx-1}, z:{z}..{z+sz-1}, y:{y}..{y+level_h-1} "
                            f"et chevauche {b['part_id']} posée en "
                            f"({b['x']},{b['y']},{b['z']})")

    # ------------------------------------------------------------------ #
    def to_ldraw(self, comments: str | None = None) -> str:
        lines = [
            f"0 {self.name}",
            f"0 Name: {self.name}.ldr",
            "0 Author: text2legoCAD",
            "0 BFC CERTIFY CC-WITEMPORARY",
            "",
        ]
        if comments:
            lines += [f"0 // {c}" for c in comments.splitlines()] + [""]
        step_starts = set(self.steps)
        for i, b in enumerate(self.bricks):
            lines += self._brick_lines(b)
            if (i + 1) in step_starts or i == len(self.bricks) - 1:
                lines.append("0 STEP")
                lines.append("")
        for e in self.extras:
            x, y, z = e["pos"]
            m = " ".join(f"{v:g}" for v in e["matrix"])
            lines.append(f"1 {e['color']} {x:g} {y:g} {z:g} {m} "
                         f"{e['part_id']}.dat")
        return "\n".join(lines) + "\n"

    def brick_pose(self, b: dict) -> tuple[Vector3, Matrix3]:
        """Pose native d'une brique de grille, partagée par export et SNOT."""
        return grid_to_ldraw(
            self.part(b["part_id"]), b["x"], b["z"], b["y"], b["rot"]
        )

    def _brick_lines(self, b: dict) -> list[str]:
        (cx, cy, cz), matrix = self.brick_pose(b)
        mat = " ".join(f"{value:g}" for value in matrix)
        return [f"1 {b['color']} {cx:g} {cy:g} {cz:g} {mat} {b['part_id']}.dat"]

    # ------------------------------------------------------------------ #
    def save(self, path: str | Path, comments: str | None = None) -> Path:
        path = Path(path)
        path.write_text(self.to_ldraw(comments))
        return path

    def parts_summary(self) -> dict:
        """Liste de courses (id -> quantité)."""
        out: dict[str, int] = {}
        for b in self.bricks:
            key = f"{b['part_id']}"
            out[key] = out.get(key, 0) + 1
        for e in self.extras:
            key = f"{e['part_id']}"
            out[key] = out.get(key, 0) + 1
        return out

    def bounds(self) -> tuple[int, int, int, int]:
        """(min_x, min_z, max_x_exclusif, max_z_exclusif) en studs."""
        if not self.bricks:
            return (0, 0, 0, 0)
        xs, zs = [], []
        for b in self.bricks:
            sx, sz = self._footprint(self.part(b["part_id"]), b["rot"])
            xs += [b["x"], b["x"] + sx]
            zs += [b["z"], b["z"] + sz]
        return (min(xs), min(zs), max(xs), max(zs))
