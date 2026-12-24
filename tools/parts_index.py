#!/usr/bin/env python3
"""Compatibilité ``tools/parts_index.py`` : wrapper léger vers ``legocad.parts_index``.

Le cœur du projet est le package ``src/legocad/`` (voir ``pyproject.toml``).
Ce fichier préserve les anciennes commandes et les anciens imports depuis un
clone non installé :

- ``python3 tools/parts_index.py ...`` exécute ``legocad.parts_index`` via ``runpy`` ;
- ``import parts_index`` (avec ``tools/`` dans ``sys.path``) réexporte le module
  ``legocad.parts_index`` (échange dans ``sys.modules``).

Ne pas ajouter de logique ici : toute évolution va dans ``src/legocad/``.
"""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.parts_index", run_name="__main__", alter_sys=True)
else:
    from legocad import parts_index as _impl

    sys.modules[__name__] = _impl
