#!/usr/bin/env python3
"""Pipeline complet : forme/volume → modèle constructible → livrables.

Le LLM ne place jamais de briques : il produit au maximum un volume JSON,
ensuite compilé et validé par ce pipeline déterministe.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable

from legocad.paths import MODELS_DIR, OUT_DIR

from legocad import bom as bmod
from legocad import brickify
from legocad import ldr_io
from legocad import instructions as notice
from legocad import quality
from legocad import shapes
from legocad import voxel
from legocad.config import (
    MAX_DIM,
    MAX_VOXELS,
    VERSION,
    GenerateOptions,
)
from legocad.provenance import public_generation, write_source
from legocad.security import resolve_inside, safe_name, slugify_name, write_json


def _coerce_options(value: GenerateOptions | Any) -> GenerateOptions:
    return value if isinstance(value, GenerateOptions) else GenerateOptions.from_namespace(value)


def _model_name(options: GenerateOptions, default: str) -> str:
    name = safe_name(options.name) if options.name else slugify_name(default)
    options.name = name
    return name


def _output_paths(name: str) -> tuple[Path, Path]:
    models_dir = MODELS_DIR
    models_dir.mkdir(parents=True, exist_ok=True)
    ldr = resolve_inside(models_dir, name, ".ldr")
    out = resolve_inside(OUT_DIR / "web", name)
    out.mkdir(parents=True, exist_ok=True)
    return ldr, out


def _save_model(model: Any, ldr: Path, out: Path) -> None:
    model.save(ldr)
    shutil.copy2(ldr, out / ldr.name)


def _record_warning(warnings: list[dict], code: str, exc: Exception) -> None:
    warnings.append({"code": code, "error": f"{type(exc).__name__}: {exc}"})
    print(f"[avertissement] {code}: {exc}", file=sys.stderr, flush=True)


def _grid_from_args(args: Any) -> tuple[voxel.VoxelGrid, str]:
    if args.shape:
        kwargs = {}
        if args.width and args.shape in ("house", "brick"):
            kwargs["width"] = args.width
        elif args.width and args.shape == "castle":
            kwargs["size"] = args.width
        elif args.width:
            kwargs["height"] = args.width
        if args.shape == "mosaic":
            if not args.image:
                raise ValueError("--shape mosaic nécessite --image")
            kwargs["image"] = args.image
        return shapes.make(args.shape, **kwargs), args.shape
    if args.image:
        return shapes.mosaic(args.image, max_width=args.width or 48), Path(args.image).stem
    if args.ldr:
        return voxel.from_ldr(args.ldr), Path(args.ldr).stem
    if args.vox:
        return voxel.VoxelGrid.load(args.vox), Path(args.vox).stem
    raise ValueError("indique --shape, --vox, --ldr ou --image")


def _artifact_paths(out: Path, name: str, result: dict) -> Iterable[Path]:
    for key in ("ldr", "preview", "notice", "pdf", "report"):
        value = result.get(key)
        if value:
            yield Path(value)
    for suffix in (".bom.csv", ".bom.json", ".wanted_list.xml", ".rebrickable.csv"):
        yield out / f"{name}{suffix}"


def _finalize(
    options: GenerateOptions,
    name: str,
    out: Path,
    model: Any,
    report: dict,
    bom: dict,
    preview: Path | None,
    notice_path: Path | None,
    pdf_path: Path | None,
    warnings: list[dict],
    generation_meta: dict | None = None,
    extra: dict | None = None,
    brickify_options: dict[str, Any] | None = None,
) -> dict:
    availability = bom["meta"].get("availability")
    score = quality.score(model, report, bom["meta"], availability)
    result = {
        "ok": True,
        "status": "degraded" if warnings else "ok",
        "name": name,
        "ldr": str(out / f"{name}.ldr"),
        "preview": str(preview) if preview else None,
        "notice": str(notice_path) if notice_path else None,
        "pdf": str(pdf_path) if pdf_path else None,
        "bom": bom["meta"],
        "bricks": report,
        "score": score,
        "report": str(out / "report.json"),
        "provenance": str(out / "source.json"),
        "warnings": warnings,
    }
    if generation_meta:
        result["generation"] = public_generation(generation_meta)
    if extra:
        result.update(extra)
    write_json(out / "report.json", result)
    write_source(
        options,
        name,
        out,
        generation=generation_meta,
        artifacts=_artifact_paths(out, name, result),
        brickify_options=brickify_options,
    )
    print(f"[score] {quality.summary_line(score)}", flush=True)
    return result


def run(
    args: GenerateOptions | Any,
    generation_meta: dict | None = None,
    *,
    brickify_options: brickify.BrickifyOptions | None = None,
) -> dict:
    """Compile et livre un modèle, avec les options exactes du candidat si fournies."""
    options = _coerce_options(args)
    if brickify_options is not None and not isinstance(
        brickify_options, brickify.BrickifyOptions
    ):
        raise ValueError("brickify_options doit être une instance de BrickifyOptions")
    if options.ldr_native and options.ldr:
        if brickify_options is not None:
            raise ValueError("brickify_options est incompatible avec ldr_native")
        return _run_native(options, generation_meta)

    grid, default_name = _grid_from_args(options)
    name = _model_name(options, default_name)
    grid = grid.normalize()
    sx, sy, sz = grid.size()
    if grid.count() > MAX_VOXELS or max(sx, sy, sz) > MAX_DIM:
        raise ValueError(
            f"volume trop grand ({sx}×{sy}×{sz}, {grid.count()} voxels) : "
            f"limites {MAX_DIM} par côté et {MAX_VOXELS} voxels"
        )
    print(f"[volume] {grid.count()} voxels, taille {(sx, sy, sz)}", flush=True)

    brick_options = brickify_options or brickify.options_from_generate(options, options.shape)
    model, report = brickify.brickify(grid, name, brick_options)
    print(
        f"[briques] {report.get('pieces_total', report['pieces'])} pièces, "
        f"couverture {report['coverage']:.1%}, {report['islands']} amas, "
        f"stabilité {report['min_stability']:.2f}",
        flush=True,
    )

    ldr, out = _output_paths(name)
    _save_model(model, ldr, out)
    bom = bmod.export_all(model, out, name, online=options.rebrickable)
    warnings: list[dict] = []

    preview = None
    try:
        from legocad import preview_svg
        preview = out / "preview.svg"
        preview_svg.save_svg(model, preview, title=name)
        print(f"[aperçu] {preview}", flush=True)
    except Exception as exc:
        _record_warning(warnings, "preview_svg_failed", exc)

    if not options.no_render:
        try:
            from legocad import render as rend
            png = out / "preview.png"
            cam = {
                "castle": (22, 168), "house": (20, 200), "car": (18, 210),
                "spaceship": (26, 210), "diorama": (26, 20),
                "gingerbread": (24, 135),
            }.get(options.shape, (30, 42))
            rend.render_image(ldr, png, width=1100, height=820, lat=cam[0], lon=cam[1])
            preview = png
            print(f"[rendu] {png}", flush=True)
        except Exception as exc:
            _record_warning(warnings, "leocad_render_failed", exc)

    if options.views:
        try:
            from legocad import views as views_mod
            res = views_mod.render_views(ldr, out / "views")
            print(f"[vues] {res['contact']}", flush=True)
        except Exception as exc:
            _record_warning(warnings, "views_failed", exc)

    notice_path = None
    if not options.no_notice:
        notice_path = notice.build(
            model,
            ldr,
            out,
            title=name,
            preview=preview,
            render_steps=not options.no_notice_render,
            use_leocad=not options.no_render,
            availability=bom["meta"]["availability"],
        )
        print(f"[notice] {notice_path}", flush=True)

    pdf_path = None
    if options.pdf:
        try:
            from legocad import pdf_notice
            pdf_path = pdf_notice.build(out / ldr.name, out / f"{name}.pdf")
            print(f"[pdf] {pdf_path}", flush=True)
        except Exception as exc:
            _record_warning(warnings, "pdf_failed", exc)

    if options.video and not options.no_render:
        try:
            from legocad import render as rend
            rend.build_video(ldr, out / f"{name}.mp4", lat=30)
        except Exception as exc:
            _record_warning(warnings, "video_failed", exc)

    return _finalize(
        options, name, out, model, report, bom, preview, notice_path, pdf_path,
        warnings, generation_meta,
        brickify_options=(
            asdict(brickify_options) if brickify_options is not None else None
        ),
    )


def _run_native(options: GenerateOptions, generation_meta: dict | None = None) -> dict:
    src = Path(options.ldr or "")
    name = _model_name(options, src.stem)
    model, stats = ldr_io.load(src, name)
    if not model.bricks:
        raise ValueError("aucune pièce axis-aligned importable dans ce fichier")

    from legocad import build_order as bo
    from legocad import stability
    from legocad import studs

    rep = studs.report(model)
    if not rep["unsupported"] and rep["islands"] == 1:
        steps = bo.plan(model)
        if not bo.validate(model, steps):
            bo.apply(model, steps)

    ldr, out = _output_paths(name)
    _save_model(model, ldr, out)
    bom = bmod.export_all(model, out, name, online=options.rebrickable)
    stab = stability.analyze(model)
    warnings: list[dict] = []
    preview = out / "preview.svg"
    try:
        from legocad import preview_svg
        preview_svg.save_svg(model, preview, title=name)
    except Exception as exc:
        preview = None
        _record_warning(warnings, "preview_svg_failed", exc)

    if options.views:
        try:
            from legocad import views as views_mod
            res = views_mod.render_views(ldr, out / "views")
            print(f"[vues] {res['contact']}", flush=True)
        except Exception as exc:
            _record_warning(warnings, "views_failed", exc)

    pdf_path = None
    if options.pdf:
        try:
            from legocad import pdf_notice
            pdf_path = pdf_notice.build(out / ldr.name, out / f"{name}.pdf")
        except Exception as exc:
            _record_warning(warnings, "pdf_failed", exc)

    notice_path = None
    if not options.no_notice:
        notice_path = notice.build(
            model, ldr, out, title=name, preview=preview,
            render_steps=not options.no_notice_render,
            use_leocad=not options.no_render,
            availability=bom["meta"]["availability"],
        )

    tipping_count = stab.get("tipping_joint_count", len(stab.get("tipping_joints", [])))
    report = {
        "status": "OK" if rep["unsupported"] == [] else "IMPORT_PARTIAL",
        "pieces": len(model.bricks),
        "types": len(model.parts_summary()),
        "coverage": 1.0,
        "gaps": [],
        "gap_count": 0,
        "build_steps": max(1, len(model.steps)),
        "build_errors": [],
        "build_error_count": 0,
        "islands": rep["islands"],
        "connections": rep["connections"],
        "min_stability": stab["min_stability"],
        "unsupported": rep["unsupported"],
        "tipping_joints": stab.get("tipping_joints", []),
        "tipping_joint_count": tipping_count,
        "single_stud": len(stab.get("single_stud", [])),
        "removed_cells": 0,
        "import": stats,
        "collisions": stats.get("collisions", 0),
        "skipped_rotated": stats.get("skipped_rotated", 0),
        "bounds": model.bounds(),
        "max_components": options.max_components,
    }
    print(
        f"[import] {report['pieces']} pièces, {rep['islands']} amas, "
        f"{len(rep['unsupported'])} non attachées",
        flush=True,
    )
    return _finalize(
        options, name, out, model, report, bom, preview, notice_path, pdf_path,
        warnings, generation_meta, {"source": {"mode": "ldr-native"}},
    )


def _slug(name: str) -> str:
    """Compatibilité pour les anciens appelants."""
    return slugify_name(name)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="forme/volume → set LEGO + notice")
    parser.add_argument("--version", action="version", version=VERSION)
    src = parser.add_argument_group("source")
    src.add_argument("--shape", choices=sorted(shapes.SHAPES))
    src.add_argument("--vox", help="fichier .vox.json / .vox.txt")
    src.add_argument("--ldr", help="modèle LDraw à recompiler")
    src.add_argument("--ldr-native", action="store_true", help="importer sans recompiler")
    src.add_argument("--image", help="image → mosaïque")
    parser.add_argument("--name")
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--parts-per-step", type=int, default=12)
    parser.add_argument("--no-tiles", action="store_true")
    parser.add_argument("--no-tile-cap", action="store_true")
    parser.add_argument("--max-components", type=int, default=1)
    parser.add_argument("--studs", type=float, default=0.0)
    parser.add_argument("--no-snot", action="store_true")
    parser.add_argument("--stack", action="store_true")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--views", action="store_true")
    parser.add_argument("--no-notice", action="store_true")
    parser.add_argument("--no-notice-render", action="store_true")
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--pdf", action="store_true")
    parser.add_argument("--rebrickable", action="store_true")
    parser.add_argument("--json", action="store_true", help="JSON compact sur stdout, logs sur stderr")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    namespace = parser.parse_args(argv)
    try:
        options = GenerateOptions.from_namespace(namespace)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        if options.json:
            # Capture aussi les impressions des modules optionnels.
            with redirect_stdout(sys.stderr):
                result = run(options)
        else:
            result = run(options)
    except (ValueError, OSError, RuntimeError) as exc:
        if options.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"erreur : {exc}", file=sys.stderr)
        return 2
    print(json.dumps(
        result,
        ensure_ascii=False,
        indent=None if options.json else 2,
        separators=(",", ":") if options.json else None,
    ))
    return 0 if result["score"]["validity"]["valid"] else 4


if __name__ == "__main__":
    sys.exit(main())
