"""Gates de livraison mesurés sur le fichier LDraw réellement écrit.

Le budget compte les lignes type 1 du fichier (pièces SNOT comprises). Le gate
physique optionnel utilise BrickAgent/BrickNet, pas la grille interne : collisions,
composantes connexes et ``brickagent.check`` sont donc mesurés dans le repère LDU
native. Une dépendance absente ou une lecture impossible produit ``error`` ; une
mesure non demandée produit ``not_measured`` et jamais un faux zéro.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

MAX_LDR_BYTES = 16 * 1024 * 1024
MAX_ADAPTER_PARTS = 1_000


class PhysicalGateError(ValueError):
    """Le fichier ou l'oracle n'a pas pu être mesuré sans perte silencieuse."""


def count_part_lines(path: str | Path) -> int:
    """Compte les lignes type 1 dans un LDR borné à 16 Mio."""
    source = Path(path)
    try:
        with source.open("rb") as stream:
            raw = stream.read(MAX_LDR_BYTES + 1)
    except OSError as exc:
        raise PhysicalGateError(f"LDR illisible: {type(exc).__name__}: {exc}") from exc
    if len(raw) > MAX_LDR_BYTES:
        raise PhysicalGateError(f"LDR trop volumineux (max {MAX_LDR_BYTES} octets)")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise PhysicalGateError(f"LDR non UTF-8: {exc}") from exc
    return sum(
        1 for line in text.splitlines()
        if line.strip().split(maxsplit=1)[:1] == ["1"]
    )


def _dependencies() -> tuple[Any, Any]:
    """Importe les dépendances optionnelles uniquement quand le gate est demandé."""
    from legocad import brickbench

    return brickbench, brickbench._brickagent_module()


def _base_report(parts: int | None, max_pieces: int | None, max_components: int) -> dict[str, Any]:
    return {
        "measured": False,
        "physical_measured": False,
        "parts_measured": parts is not None,
        "parts": parts,
        "ok": False,
        "status": "not_measured",
        "max_pieces": max_pieces,
        "max_components": max_components,
        "collisions": None,
        "connected_components": None,
        "errors": [],
    }


def assess_ldr(
    path: str | Path,
    *,
    max_pieces: int | None = None,
    physical: bool = False,
    allow_aliases: bool = False,
    max_components: int = 1,
) -> dict[str, Any]:
    """Mesure les gates demandés sur ``path`` et retourne un rapport JSON.

    ``measured`` vaut vrai quand toutes les mesures demandées ont abouti. En
    mode budget seul, ``physical_measured`` reste faux et les métriques
    physiques valent ``None``. ``ok`` ne concerne que les gates demandés ; il
    ne transforme pas un budget seul en certification physique.
    """
    if max_pieces is not None and (
        isinstance(max_pieces, bool) or not isinstance(max_pieces, int) or max_pieces < 1
    ):
        raise ValueError("max_pieces doit être un entier strictement positif")
    if not isinstance(physical, bool) or not isinstance(allow_aliases, bool):
        raise ValueError("physical et allow_aliases doivent être des booléens")
    if (
        isinstance(max_components, bool)
        or not isinstance(max_components, int)
        or not 1 <= max_components <= 6
    ):
        raise ValueError("max_components doit être un entier entre 1 et 6")

    try:
        parts = count_part_lines(path)
    except Exception as exc:
        report = _base_report(None, max_pieces, max_components)
        report.update(status="error", errors=[str(exc)])
        return report

    report = _base_report(parts, max_pieces, max_components)
    errors: list[str] = report["errors"]
    if parts < 1:
        errors.append("aucune pièce LDraw type 1 dans le fichier livré")
    budget_ok = max_pieces is None or parts <= max_pieces
    if not budget_ok:
        errors.append(f"{parts} pièces dans le LDR final ; maximum demandé={max_pieces}")
    if not physical:
        if max_pieces is None:
            report["status"] = "not_measured" if parts else "invalid"
            if not parts:
                report["measured"] = True
            return report
        report.update(
            measured=True,
            ok=budget_ok and parts > 0,
            status="valid" if budget_ok and parts > 0 else "invalid",
        )
        return report

    # L'adaptateur borné refuse plus de 1000 pièces. Ne jamais transformer cette
    # absence de mesure physique en collisions=0 ou composants=0.
    if parts > MAX_ADAPTER_PARTS:
        errors.append(
            f"mesure physique non exécutée : adaptateur borné à {MAX_ADAPTER_PARTS} pièces"
        )
        report["status"] = "invalid" if not budget_ok or parts < 1 else "error"
        return report

    try:
        brickbench, brickagent = _dependencies()
        placements = brickbench.read_ldraw(path)
        if len(placements) != parts:
            raise PhysicalGateError(
                f"comptage incohérent : {parts} lignes type 1, {len(placements)} placements lus"
            )
        model = brickagent.Assembly(Path(path).stem)
        for placement in placements:
            stem = str(brickagent.resolve(placement.part_id))
            if stem != placement.part_id:
                if not allow_aliases:
                    raise PhysicalGateError(
                        f"{placement.part_id}: alias vers {stem} refusé sans allow_aliases"
                    )
                brickbench._validate_approved_alias(placement.part_id, stem)
            model.add(
                stem,
                pose=brickagent.Pose(rot=placement.rot, t=placement.pos),
                color=placement.color,
            )
        flat = brickagent.parts(model)
        if len(flat) != parts:
            raise PhysicalGateError(
                f"conversion BrickAgent incohérente : {len(flat)} pièces au lieu de {parts}"
            )
        collisions = len(brickagent.clashes(model))
        graph = brickagent.connections(model)
        components = len(graph.components)
    except Exception as exc:
        errors.append(f"mesure physique impossible: {type(exc).__name__}: {exc}")
        report["status"] = "invalid" if not budget_ok or parts < 1 else "error"
        return report

    check_error: str | None = None
    try:
        brickagent.check(model)
    except Exception as exc:
        # check() a bien mesuré le modèle : son refus est un verdict invalid,
        # pas une mesure absente. Les collisions/composantes restent exposées.
        check_error = f"{type(exc).__name__}: {exc}"
        errors.append(check_error)

    connectivity_ok = 1 <= components <= max_components
    if not connectivity_ok:
        errors.append(
            f"{components} composantes connexes ; maximum demandé={max_components}"
        )
    physical_ok = check_error is None and collisions == 0 and connectivity_ok
    ok = physical_ok and budget_ok and parts > 0
    report.update({
        "measured": True,
        "physical_measured": True,
        "ok": ok,
        "status": "valid" if ok else "invalid",
        "collisions": collisions,
        "connected_components": components,
    })
    return report


__all__ = ["PhysicalGateError", "assess_ldr", "count_part_lines"]
