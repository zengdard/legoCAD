#!/usr/bin/env python3
"""Compatibilité ``tools/config.py`` : wrapper léger vers ``legocad.config``.

Le cœur du projet est le package ``src/legocad/`` (voir ``pyproject.toml``).
Ce fichier préserve les anciennes commandes et les anciens imports depuis un
clone non installé :

- ``python3 tools/config.py ...`` exécute ``legocad.config`` via ``runpy`` ;
- ``import config`` (avec ``tools/`` dans ``sys.path``) réexporte le module
  ``legocad.config`` (échange dans ``sys.modules``).

Ne pas ajouter de logique ici : toute évolution va dans ``src/legocad/``.
"""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.config", run_name="__main__", alter_sys=True)
else:
    from legocad import config as _impl

    sys.modules[__name__] = _impl
