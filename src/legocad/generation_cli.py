"""CLI de génération hybride : brief + gabarits + candidats LLM + critique."""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any

from legocad import brickify, make_model, physical_gate as physical_gate_mod
from legocad.config import GenerateOptions
from legocad.generation import GenerationConfig, generate_set
from legocad.paths import MODELS_DIR
from legocad.security import resolve_inside, safe_name, slugify_name, write_json
from legocad.taxonomy import build_generation_taxonomy


def _apply_delivery_gate(result: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Attache le rapport et bloque toute livraison dont un gate dur échoue."""
    result["physical_gate"] = report
    if report.get("ok") is not True:
        status = str(report.get("status") or "error")
        detail = " | ".join(str(error) for error in report.get("errors", []))
        message = f"gate de livraison {status}" + (f" : {detail}" if detail else "")
        result["ok"] = False
        result["status"] = "failed" if status == "invalid" else "error"
        result["error"] = message[:2000]
        result.setdefault("warnings", []).append({
            "code": f"physical_gate_{status}",
            "error": message[:2000],
        })
    return result


def build_from_prompt(
    prompt: str,
    options: GenerateOptions,
    config: GenerationConfig,
) -> dict[str, Any]:
    """Génère, sélectionne puis compile le meilleur candidat.

    Les ``GenerateOptions`` de l'interface priment sur ``config.brickify_options`` ;
    les appelants de ``generate_set`` direct utilisent ce dernier champ.
    """
    # Les options utilisateur pilotent à la fois l'évaluation et la compilation
    # finale ; make_model utilisera la même fonction de conversion.
    config = replace(
        config,
        brickify_options=brickify.options_from_generate(options, None),
    )
    generation = generate_set(prompt, config)
    public = generation.to_dict(include_prompt=False)
    taxonomy = build_generation_taxonomy(generation, prompt)
    best = generation.best
    if best is None or best.grid is None:
        return {
            "ok": False,
            "status": "failed",
            "error": "aucun candidat valide ne satisfait le pipeline",
            "generation": public,
            "taxonomy": taxonomy,
        }

    name = safe_name(options.name) if options.name else slugify_name(generation.brief.category)
    vox = (Path(options.vox) if options.vox else
           resolve_inside(MODELS_DIR, name, ".vox.json"))
    vox.parent.mkdir(parents=True, exist_ok=True)
    best.grid.save(vox)
    best_brickify_options = best.metadata.get("brickify_options", {})
    build_options = replace(
        options,
        name=name,
        vox=str(vox),
        shape=None,
        ldr=None,
        image=None,
        no_tile_cap=not best_brickify_options.get("tile_cap", True),
        preserve_colors=generation.brief.colors,
        preserve_symmetry_x=generation.brief.symmetry is True,
    )
    run_kwargs: dict[str, Any] = {}
    if best_brickify_options:
        run_kwargs["brickify_options"] = brickify.BrickifyOptions(**best_brickify_options)
    result = make_model.run(
        build_options,
        generation_meta={**public, "prompt": prompt},
        **run_kwargs,
    )
    result["source"] = {
        "mode": "hybrid" if config.use_llm else "template",
        "status": generation.status,
        "warning": " ".join(generation.warnings)[:1000] or None,
        "warnings": generation.warnings,
    }
    budget = generation.brief.max_pieces if config.gate_max_pieces else None
    gate_report: dict[str, Any] | None = None
    if result.get("ok") and (config.physical_gate or budget is not None):
        raw_ldr = result.get("ldr")
        if isinstance(raw_ldr, str):
            gate_report = physical_gate_mod.assess_ldr(
                raw_ldr,
                max_pieces=budget,
                physical=config.physical_gate,
                allow_aliases=config.physical_gate_allow_aliases,
                max_components=config.brickify_options.max_components,
            )
        else:
            gate_report = {
                "measured": False,
                "physical_measured": False,
                "parts_measured": False,
                "parts": None,
                "ok": False,
                "status": "error",
                "max_pieces": budget,
                "max_components": config.brickify_options.max_components,
                "collisions": None,
                "connected_components": None,
                "errors": ["LDR final absent du résultat make_model.run"],
            }
        result = _apply_delivery_gate(result, gate_report)
    delivered_parts = gate_report.get("parts") if gate_report is not None else None
    if isinstance(delivered_parts, int) and not isinstance(delivered_parts, bool):
        # Le compte du LDR livré est autoritaire pour le diagnostic de livraison ;
        # ne pas laisser un ancien statut « within » contredire ce nouveau compte.
        taxonomy["pieces_total"] = delivered_parts
        max_pieces = taxonomy.get("max_pieces")
        if isinstance(max_pieces, int) and not isinstance(max_pieces, bool):
            taxonomy["budget_status"] = (
                "within" if delivered_parts <= max_pieces else "over"
            )
    taxonomy["delivery"] = {
        "ok": bool(result.get("ok")),
        "status": str(result.get("status") or "unknown"),
        "gate_status": gate_report.get("status") if gate_report is not None else "not_measured",
    }
    if result.get("ok") is not True:
        taxonomy["status"] = str(result.get("status") or "failed")
        taxonomy["failure_category"] = "delivery_gate" if gate_report is not None else "delivery_error"
        taxonomy["failure_detail"] = str(result.get("error") or "échec de livraison")[:2000]
    result["taxonomy"] = taxonomy
    report_path = result.get("report")
    if isinstance(report_path, str) and Path(report_path).is_file():
        write_json(Path(report_path), result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="texte → brief → candidats → critique → set LEGO"
    )
    parser.add_argument("prompt")
    parser.add_argument("--name", default="modele")
    parser.add_argument("--out", help="chemin du volume .vox.json intermédiaire")
    parser.add_argument("--candidates", type=int, default=1)
    parser.add_argument("--no-llm", action="store_true", help="variantes de gabarits hors ligne")
    parser.add_argument("--no-template", action="store_true")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--temperature", type=float, default=0.4)
    parser.add_argument("--max-rounds", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=1800)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--width", type=int, help="largeur X maximale en studs (borne conjunctive)")
    parser.add_argument("--min-pieces", type=int, help="nombre minimal de pièces (borne conjunctive)")
    parser.add_argument("--max-pieces", type=int, help="nombre maximal de pièces (borne conjunctive)")
    parser.add_argument(
        "--gate-max-pieces", action="store_true",
        help="bloque la sélection et la livraison si le LDR final dépasse le budget",
    )
    parser.add_argument(
        "--physical-gate", action="store_true",
        help="mesure le LDR final avec BrickAgent (dépendance optionnelle)",
    )
    parser.add_argument(
        "--physical-gate-allow-aliases", action="store_true",
        help="autorise les alias LDraw approuvés à transformation identité pour le gate",
    )
    parser.add_argument("--max-components", type=int, default=1)
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--no-notice", action="store_true")
    parser.add_argument("--json", action="store_true", help="JSON compact sur stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = GenerationConfig(
            candidates=args.candidates,
            use_llm=not args.no_llm,
            include_templates=not args.no_template,
            max_rounds=args.max_rounds,
            temperature=args.temperature,
            seed=args.seed,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            max_width=args.width,
            min_pieces=args.min_pieces,
            max_pieces=args.max_pieces,
            physical_gate=args.physical_gate,
            physical_gate_allow_aliases=args.physical_gate_allow_aliases,
            gate_max_pieces=args.gate_max_pieces,
            name=args.name,
        )
        options = GenerateOptions(
            name=args.name,
            vox=args.out,
            width=args.width,
            max_components=args.max_components,
            no_render=args.no_render,
            no_notice=args.no_notice,
            json=args.json,
        )
        if args.json:
            with redirect_stdout(sys.stderr):
                result = build_from_prompt(args.prompt, options, config)
        else:
            result = build_from_prompt(args.prompt, options, config)
    except (ValueError, RuntimeError, OSError) as exc:
        result = {"ok": False, "status": "error", "error": str(exc)}
        print(json.dumps(result, ensure_ascii=False) if args.json else f"erreur : {exc}",
              file=sys.stdout if args.json else sys.stderr)
        return 2

    print(json.dumps(
        result,
        ensure_ascii=False,
        indent=None if args.json else 2,
        separators=(",", ":") if args.json else None,
    ))
    if not result.get("ok"):
        return 4
    if result.get("source", {}).get("status") == "degraded":
        return 3
    return 0 if result["score"]["validity"]["valid"] else 4


if __name__ == "__main__":
    sys.exit(main())
