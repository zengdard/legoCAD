#!/usr/bin/env python3
"""Compatibilité ``tools/build_catalog.py`` : wrapper léger vers ``legocad.build_catalog``.

Le cœur du projet est le package ``src/legocad/`` (voir ``pyproject.toml``).
Ce fichier préserve les anciennes commandes et les anciens imports depuis un
clone non installé :

- ``python3 tools/build_catalog.py ...`` exécute ``legocad.build_catalog`` via ``runpy`` ;
- ``import build_catalog`` (avec ``tools/`` dans ``sys.path``) réexporte le module
  ``legocad.build_catalog`` (échange dans ``sys.modules``).

Ne pas ajouter de logique ici : toute évolution va dans ``src/legocad/``.
"""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.build_catalog", run_name="__main__", alter_sys=True)
else:
    from legocad import build_catalog as _impl

    sys.modules[__name__] = _impl
