#!/usr/bin/env python3
"""Compatibilité ``tools/sandbox_exec.py`` : wrapper léger vers ``legocad.sandbox_exec``.

Le cœur du projet est le package ``src/legocad/`` (voir ``pyproject.toml``).
Ce fichier préserve les anciennes commandes et les anciens imports depuis un
clone non installé :

- ``python3 tools/sandbox_exec.py ...`` exécute ``legocad.sandbox_exec`` via ``runpy`` ;
- ``import sandbox_exec`` (avec ``tools/`` dans ``sys.path``) réexporte le module
  ``legocad.sandbox_exec`` (échange dans ``sys.modules``).

Ne pas ajouter de logique ici : toute évolution va dans ``src/legocad/``.
"""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.sandbox_exec", run_name="__main__", alter_sys=True)
else:
    from legocad import sandbox_exec as _impl

    sys.modules[__name__] = _impl
