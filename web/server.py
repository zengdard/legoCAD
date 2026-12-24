#!/usr/bin/env python3
"""Compatibilité ``web/server.py`` : wrapper léger vers ``legocad.web.server``.

Le cœur du projet est le package ``src/legocad/`` (voir ``pyproject.toml`` ;
les templates ``index.html``/``gallery.css`` sont embarqués dans
``src/legocad/web/``). Ce fichier préserve les anciennes commandes et imports
depuis un clone non installé :

- ``python3 web/server.py --host ... --port ...`` exécute ``legocad.web.server``
  via ``runpy`` ;
- ``import server`` (avec ``web/`` dans ``sys.path``) réexporte le module
  ``legocad.web.server`` (échange dans ``sys.modules``).

Ne pas ajouter de logique ici : toute évolution va dans ``src/legocad/web/``.
"""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.web.server", run_name="__main__", alter_sys=True)
else:
    from legocad.web import server as _impl

    sys.modules[__name__] = _impl
