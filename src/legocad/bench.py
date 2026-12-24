#!/usr/bin/env python3
"""Benchmark reproductible du compilateur et de son validateur interne.

Le manifeste distingue explicitement la validation interne d'une validation
indépendante ou physique. Les durées sont mesurées avec perf_counter.
"""
from __future__ import annotations

import argparse
import dataclasses
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from legocad.paths import DATA_DIR

from legocad import brickify
from legocad import ldr_io
from legocad import quality
from legocad import shapes
from legocad import stability, studs
from legocad import voxel
from legocad.config import MAX_DIM, MAX_VOXELS, VERSION
from legocad.provenance import runtime_info, sha256_file
from legocad.security import write_json


def _row(name: str, model, report: dict, seconds: float,
         extra: dict | None = None) -> dict:
    max_components = int(report.get("max_components", 1) or 1)
    val = quality.validity(
        model, report, collisions=int(report.get("collisions", 0)),
        max_components=max_components,
    )
    flags = quality.design_flags(model, report)
    var = quality.variety(model, report)
    return {
        "name": name,
        "pieces": report.get("pieces", 0),
        "types": report.get("types", 0),
        "coverage": report.get("coverage", 0.0),
        "islands": report.get("islands", 0),
        "stability": report.get("min_stability", 0.0),
        "slopes": report.get("slopes", 0),
        "valid": val["valid"],
        "reasons": val["reasons"],
        "flags": [f["code"] for f in flags],
        "variety": var,
        "seconds": round(seconds, 4),
        **(extra or {}),
    }


def run_shapes() -> list[dict]:
    rows = []
    for name in sorted(shapes.SHAPES):
        if name == "mosaic":
            continue
        started = time.perf_counter()
        try:
            grid = shapes.make(name)
            model, rep = brickify.brickify(grid, name)
            rows.append(_row(name, model, rep, time.perf_counter() - started))
        except Exception as exc:
            rows.append({
                "name": name,
                "valid": False,
                "reasons": [f"{type(exc).__name__}: {exc}"],
                "seconds": round(time.perf_counter() - started, 4),
            })
    return rows


def run_ldr(directory: Path, limit: int, native: bool) -> list[dict]:
    files = sorted(directory.rglob("*.ldr")) + sorted(directory.rglob("*.mpd"))
    files = files[:limit] if limit else files
    rows = []
    for path in files:
        started = time.perf_counter()
        try:
            if native:
                model, stats = ldr_io.load(path)
                rep = studs.report(model)
                rep = {
                    **rep,
                    "pieces": len(model.bricks),
                    "coverage": 1.0,
                    "min_stability": stability.analyze(model)["min_stability"],
                    "build_errors": [],
                    "collisions": stats.get("collisions", 0),
                    "max_components": max(1, rep.get("islands", 1)),
                }
            else:
                grid = voxel.from_ldr(path)
                model, rep = brickify.brickify(grid, path.stem)
            rows.append(_row(
                path.name, model, rep, time.perf_counter() - started,
                {"import": native},
            ))
        except Exception as exc:
            rows.append({
                "name": path.name,
                "valid": False,
                "reasons": [f"{type(exc).__name__}: {exc}"],
                "seconds": round(time.perf_counter() - started, 4),
            })
    return rows


def _print(rows: list[dict]) -> None:
    head = (
        f"{'modèle':28s} {'pièces':>7} {'couv.':>6} {'amas':>5} "
        f"{'stab.':>5} {'valid':>6} {'s':>6}"
    )
    print(head)
    print("-" * len(head))
    for row in rows:
        print(
            f"{str(row['name'])[:28]:28s} {row.get('pieces', 0):7d} "
            f"{row.get('coverage', 0):6.1%} {row.get('islands', 0):5d} "
            f"{row.get('stability', 0):5.2f} "
            f"{('oui' if row.get('valid') else 'NON'):>6} "
            f"{row.get('seconds', 0):6.2f}"
        )
        if not row.get("valid") and row.get("reasons"):
            print(f"  ↳ {', '.join(str(x) for x in row['reasons'])[:100]}")
        if row.get("flags"):
            print(f"  ⚑ {', '.join(row['flags'])[:100]}")
    if rows:
        valid = sum(1 for row in rows if row.get("valid"))
        print(
            f"\n{valid}/{len(rows)} valides · temps médian "
            f"{statistics.median(row.get('seconds', 0) for row in rows):.2f}s"
        )


def build_manifest(rows: list[dict], args: argparse.Namespace) -> dict:
    catalogs = {}
    for name in ("pieces_catalog.json", "part_colors.json",
                 "bricklink_colors.json"):
        path = DATA_DIR / name
        if path.is_file():
            catalogs[f"data/{name}"] = sha256_file(path)
    return {
        "schema_version": 1,
        "benchmark": "legocad-shapes" if args.shapes or not args.ldr else "legocad-ldr",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "legocad_version": VERSION,
        "runtime": runtime_info(),
        "catalog_sha256": catalogs,
        "configuration": {
            "brickify": dataclasses.asdict(brickify.BrickifyOptions()),
            "max_dim": MAX_DIM,
            "max_voxels": MAX_VOXELS,
            "ldr_directory": str(args.ldr) if args.ldr else None,
            "ldr_limit": args.limit,
            "ldr_native": args.native,
        },
        "validation": {
            "oracle": "legocad-internal",
            "independent": False,
            "physical_build": False,
            "note": "Ce score mesure le contrat interne, pas une preuve physique ou une comparaison externe.",
        },
        "summary": {
            "total": len(rows),
            "valid": sum(1 for row in rows if row.get("valid")),
            "median_seconds": round(
                statistics.median(row.get("seconds", 0) for row in rows), 4
            ) if rows else 0.0,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="benchmark legoCAD")
    parser.add_argument("--shapes", action="store_true")
    parser.add_argument("--ldr", metavar="DOSSIER")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--json", default=None, help="écrit manifeste + résultats JSON")
    parser.add_argument("--strict", action="store_true", help="échoue si un modèle est invalide")
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("--limit doit être positif ou nul")

    rows = []
    if args.shapes or not args.ldr:
        rows += run_shapes()
    if args.ldr:
        rows += run_ldr(Path(args.ldr), args.limit, args.native)
    _print(rows)
    if args.json:
        payload = {"manifest": build_manifest(rows, args), "results": rows}
        write_json(Path(args.json), payload)
        print(f"JSON : {args.json}")
    return 1 if args.strict and any(not row.get("valid") for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
