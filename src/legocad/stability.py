#!/usr/bin/env python3
"""Analyse de stabilité physique d'un modèle LDraw — version « vrais LEGO ».

Le modèle de connexion est celui du jeu réel : une pièce n'est tenue que par
les **studs** de la pièce située juste en dessous (voir tools/studs.py).
Deux briques côte à côte ne sont pas attachées, même si elles se touchent.

Trois contrôles, du plus grave au plus fin :
  1. Chemin de charge — chaque pièce doit être reliée au sol (y=0) par une
     chaîne de connexions étud → tube. C'est éliminatoire : une pièce sans
     chemin tombe dès qu'on soulève le modèle.
  2. Support direct — fraction de l'empreinte réellement posée sur une pièce
     du dessous. Un porte-à-faux est légal, mais il est signalé.
  3. Basculement — à chaque joint horizontal, le centre de gravité de la
     charge descendante doit tomber au-dessus de la zone de contact
     (critère d'équilibre des moments, version discrète).

`min_stability` reste le maillon faible (comme dans BrickGPT) : 1.0 = tout
est tenu, 0.0 = une pièce n'est attachée à rien.
"""
from __future__ import annotations

from legocad import studs


def analyze(model) -> dict:
    """Retourne le rapport de stabilité du modèle."""
    if not model.bricks:
        return {"min_stability": 0.0, "mean_stability": 0.0, "unsupported": [],
                "weak": [], "weak_total": 0, "overhang_cells": 0,
                "tipping_joints": [], "tipping_joint_count": 0,
                "single_stud": [], "islands": 0, "connections": 0,
                "resting": []}

    rep = studs.report(model)
    geoms = rep["geoms"]
    sup = rep["support"]
    unsupported = rep["unsupported"]

    # --- 3 : basculement par joint horizontal -------------------------- #
    # Pour chaque niveau où une pièce commence, on considère uniquement la
    # charge qui repose *via ce joint* : les pièces posées à ce niveau, puis
    # tout ce qui est empilé dessus. Comparer le CoM de TOUT le modèle au
    # contact d'un petit joint produirait des faux positifs (un escalier de
    # toit n'est pas en équilibre sur chaque marche).
    #
    # Deux tours indépendantes posées à la même hauteur forment **deux**
    # joints distincts : les pièces de départ sont groupées par composante
    # connexe du graphe de connexions. Pour un modèle d'un seul bloc, le
    # groupe est unique et le calcul est identique à l'ancien comportement.
    # Et seules les pièces de la **charge** d'un joint qui bascule sont
    # marquées comme touchées — pas toutes celles dont la base est >= y.
    volume = [len(g["footprint"]) * g["height"] for g in geoms]
    up: dict[int, list[int]] = {}
    for e in sup["edges"]:
        up.setdefault(e["below"], []).append(e["above"])

    comp_of: dict[int, int] = {}
    for ci, comp in enumerate(studs.components(model, sup)):
        for i in comp:
            comp_of[i] = ci

    tipping_joints: list[dict] = []      # échantillon (<= 6), voir compteur
    tipping_loads: list[set[int]] = []   # charge de chaque joint qui bascule
    tipping_joint_count = 0
    for y in sorted({g["base"] for g in geoms if g["base"] > 0}):
        seeds = [i for i, g in enumerate(geoms)
                 if g["base"] == y and sup["contact"][i]]
        if not seeds:
            continue
        by_comp: dict[int, list[int]] = {}
        for s in seeds:
            by_comp.setdefault(comp_of.get(s, -1), []).append(s)
        for group_seeds in by_comp.values():
            # charge du joint : les pièces posées à ce niveau dans ce
            # groupe, puis tout ce qui est empilé dessus
            load = set(group_seeds)
            stack = list(group_seeds)
            while stack:
                i = stack.pop()
                for j in up.get(i, ()):
                    if j not in load and geoms[j]["base"] >= y:
                        load.add(j)
                        stack.append(j)
            wsum = sum(volume[i] for i in load)
            if not wsum:
                continue
            com_x = com_z = 0.0
            for i in load:
                sx, sz = model._footprint(geoms[i]["part"],
                                          model.bricks[i]["rot"])
                com_x += volume[i] * (model.bricks[i]["x"] + sx / 2.0)
                com_z += volume[i] * (model.bricks[i]["z"] + sz / 2.0)
            com_x /= wsum
            com_z /= wsum
            contact: set = set()
            for i in group_seeds:
                contact |= sup["contact"][i]
            if not contact:
                continue
            xs = [c[0] for c in contact]
            zs = [c[1] for c in contact]
            # tolérance d'un demi-stud : les studs LEGO encaissent un léger
            # porte-à-faux, un vrai basculement est bien plus franc
            inside = (min(xs) - 0.5 <= com_x <= max(xs) + 1.5
                      and min(zs) - 0.5 <= com_z <= max(zs) + 1.5)
            if inside:
                continue
            tipping_joint_count += 1
            tipping_loads.append(load)
            if len(tipping_joints) < 6:   # échantillon borné, total exact
                tipping_joints.append({"y": y,
                                       "com": [round(com_x, 2),
                                               round(com_z, 2)],
                                       "contact_x": [min(xs), max(xs)],
                                       "contact_z": [min(zs), max(zs)],
                                       "load": len(load),
                                       "pieces": sorted(load)[:12]})

    # seules les pièces de la charge des joints qui basculent sont marquées
    tipping_above: set[int] = set()
    for load in tipping_loads:
        tipping_above |= load

    # --- scores locaux ------------------------------------------------ #
    local: list[float] = []
    weak = []
    for i, g in enumerate(geoms):
        b = model.bricks[i]
        if i in unsupported:
            local.append(0.0)
            reason = ("sans_appui" if not sup["below"].get(i)
                      else "tenue_par_du_lisse")
            weak.append({"index": i, "part": b["part_id"],
                         "pos": [b["x"], b["y"], b["z"]], "reason": reason})
            continue
        score = 1.0
        if g["base"] > 0 and sup["studs"].get(i, 0) == 1:
            # attachée par un seul tenon : légal, mais fragile
            score *= 0.9
            weak.append({"index": i, "part": b["part_id"],
                         "pos": [b["x"], b["y"], b["z"]],
                         "reason": "1 seul stud"})
        elif g["base"] > 0 and sup["fraction"][i] < 0.25:
            score *= 0.85
            weak.append({"index": i, "part": b["part_id"],
                         "pos": [b["x"], b["y"], b["z"]],
                         "reason": f"support {sup['fraction'][i]:.0%}"})
        if i in tipping_above:
            score *= 0.5
        local.append(score)

    min_stability = min(local) if local else 0.0
    mean_stability = sum(local) / len(local) if local else 0.0

    return {
        "min_stability": round(min_stability, 3),
        "mean_stability": round(mean_stability, 3),
        "unsupported": unsupported,
        # listes = échantillons bornés pour l'affichage ; les compteurs
        # *_total/_count donnent le total exact, sans troncature silencieuse
        "weak": weak[:12],
        "weak_total": len(weak),
        "overhang_cells": sum(1 for i, g in enumerate(geoms)
                              if g["base"] > 0 and sup["fraction"][i] < 1.0),
        "tipping_joints": tipping_joints,
        "tipping_joint_count": tipping_joint_count,
        "single_stud": rep["single_stud"],
        "islands": rep["islands"],
        "connections": rep["connections"],
        "resting": rep["resting"],
        "families": rep.get("families", {}),
    }


def summary_line(report: dict) -> str:
    """Résumé court pour les messages d'erreur et les logs."""
    bits = [f"min {report['min_stability']:.2f}",
            f"moy {report['mean_stability']:.2f}"]
    if report.get("islands", 0) > 1:
        bits.append(f"{report['islands']} amas")
    if report.get("unsupported"):
        bits.append(f"{len(report['unsupported'])} non attachées")
    # compteur total (la liste tipping_joints est un échantillon borné)
    n_tipping = report.get("tipping_joint_count")
    if n_tipping is None:
        n_tipping = len(report.get("tipping_joints") or [])
    if n_tipping:
        bits.append(f"{n_tipping} joint(s) instable(s)")
    if report.get("overhang_cells"):
        bits.append(f"{report['overhang_cells']} porte-à-faux")
    if report.get("single_stud"):
        bits.append(f"{len(report['single_stud'])} tenues par 1 stud")
    return " | ".join(bits)
