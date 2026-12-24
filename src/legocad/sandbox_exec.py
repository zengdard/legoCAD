#!/usr/bin/env python3
"""Lance le runner de construction structurée en sous-processus borné.

Séparé du serveur MCP pour garder chaque fichier lisible : la commande est
une liste d'arguments constante (shell=False), dans un répertoire de job
unique (job_tempdir) avec des fichiers aux noms uniques, timeout wall-clock,
returncode vérifié et parsing du résultat protégé. La spec est de la donnée
(structurée) : toute clé "code" est refusée sans lancer de processus.
"""
from __future__ import annotations

import json
import subprocess
import sys
import uuid

from legocad.paths import PROJECT, subprocess_env

from legocad.config import RUNNER_TIMEOUT_S
from legocad import dsl  # (MAX_RESULT_BYTES)
from legocad.security import job_tempdir, write_json

WALL_TIMEOUT_S = RUNNER_TIMEOUT_S + 10  # marge wall-clock au-dessus du CPU alloué


def run_sandbox(spec: dict) -> dict:
    """Écrit la spec structurée, exécute sandbox_runner.py, retourne son
    résultat JSON. Aucun code n'est exécuté : une spec contenant une clé
    "code" est refusée ici même."""
    if isinstance(spec, dict) and "code" in spec:
        return {"ok": False,
                "error": "clé 'code' refusée : ce sandbox n'exécute aucun code "
                         "Python, fournir des 'steps' structurés (build_from_steps)"}
    with job_tempdir(prefix="legocad-sandbox-") as tmp:
        spec_path = tmp / f"spec-{uuid.uuid4().hex}.json"
        res_path = tmp / f"result-{uuid.uuid4().hex}.json"
        try:
            write_json(spec_path, spec)
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": f"spec non sérialisable : {exc}"}
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "legocad.sandbox_runner",
                 str(spec_path), str(res_path)],
                capture_output=True, text=True, timeout=WALL_TIMEOUT_S,
                cwd=str(PROJECT), shell=False, env=subprocess_env())
        except subprocess.TimeoutExpired:
            return {"ok": False,
                    "error": f"Timeout : construction trop longue (max {WALL_TIMEOUT_S} s)"}
        except OSError as exc:
            return {"ok": False, "error": f"lancement du runner impossible : {exc}"}
        if proc.returncode != 0:
            return {"ok": False,
                    "error": f"runner interrompu (code {proc.returncode})",
                    "sandbox_stderr": (proc.stderr or "")[-800:]}
        if not res_path.exists():
            return {"ok": False, "error": "Le sandbox n'a pas produit de résultat",
                    "sandbox_stderr": (proc.stderr or "")[-800:]}
        try:
            raw = res_path.read_text()
        except OSError as exc:
            return {"ok": False, "error": f"résultat illisible : {exc}"}
        if len(raw) > dsl.MAX_RESULT_BYTES:
            return {"ok": False, "error": "résultat trop volumineux"}
        try:
            out = json.loads(raw)
        except ValueError as exc:
            return {"ok": False, "error": f"résultat JSON invalide : {exc}"}
        if not isinstance(out, dict):
            return {"ok": False, "error": "résultat JSON inattendu"}
        return out
