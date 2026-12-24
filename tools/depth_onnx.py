#!/usr/bin/env python3
"""Compatibilité ``tools/depth_onnx.py`` : wrapper léger vers ``legocad.depth_onnx``.

Le cœur du projet est le package ``src/legocad/`` (voir ``pyproject.toml``).
Ce fichier préserve les anciennes commandes et les anciens imports depuis un
clone non installé :

- ``python3 tools/depth_onnx.py ...`` exécute ``legocad.depth_onnx`` via ``runpy`` ;
- ``import depth_onnx`` (avec ``tools/`` dans ``sys.path``) réexporte le module
  ``legocad.depth_onnx`` (échange dans ``sys.modules``).

Ne pas ajouter de logique ici : toute évolution va dans ``src/legocad/``.
"""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.depth_onnx", run_name="__main__", alter_sys=True)
else:
    from legocad import depth_onnx as _impl

    sys.modules[__name__] = _impl
