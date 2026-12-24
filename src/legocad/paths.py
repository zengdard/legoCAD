"""Chemins canoniques du projet, valables depuis un clone ou une wheel installées.

Résolution de ``PROJECT`` (racine de travail) :

1. ``LEGOCAD_HOME`` si la variable d'environnement est définie ;
2. sinon la racine du clone, détectée parce que ``pyproject.toml`` se trouve
   au-dessus du répertoire ``src`` qui contient le package ;
3. sinon le répertoire courant (cas d'une wheel installée dans site-packages).

Les données du catalogue sont TOUJOURS lues dans le package
(``legocad/data/``) : elles sont embarquées dans la wheel et restent
trouvables depuis n'importe quel ``cwd``. Les sorties vont dans
``OUT_DIR`` (``LEGOCAD_OUT`` si défini, sinon ``PROJECT/out``) et la
bibliothèque LDraw optionnelle dans ``LDRAW_DIR`` (``LEGOCAD_LDRAW_PATH``
si défini, sinon ``PROJECT/ldraw/ldraw``).
"""
from __future__ import annotations

import os
from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent
"""Répertoire du package ``legocad`` (clone : ``<clone>/src/legocad``)."""

SRC_DIR = _PACKAGE_DIR.parent
"""Répertoire qui contient le package (clone : ``<clone>/src`` ; wheel : site-packages)."""

DATA_DIR = _PACKAGE_DIR / "data"
"""Données embarquées du package (catalogues JSON), lues en lecture seule."""

WEB_DIR = _PACKAGE_DIR / "web"
"""Templates web embarqués (``index.html``, ``gallery.css``)."""


def _find_project_root() -> Path:
    """Racine de travail : LEGOCAD_HOME, clone détecté, ou cwd."""
    home = os.environ.get("LEGOCAD_HOME")
    if home:
        return Path(home).expanduser().resolve()
    # En clone, le package vit dans <racine>/src/legocad : la racine est le
    # parent de src, reconnaissable à son pyproject.toml.
    if SRC_DIR.name == "src" and (SRC_DIR.parent / "pyproject.toml").is_file():
        return SRC_DIR.parent
    return Path.cwd()


PROJECT = _find_project_root()
"""Racine de travail (modèles, sorties, git) — voir le docstring du module."""

LDRAW_DIR = Path(
    os.environ.get("LEGOCAD_LDRAW_PATH", str(PROJECT / "ldraw" / "ldraw"))
).expanduser()
"""Bibliothèque LDraw optionnelle (contient ``parts/``) ; absente d'une wheel."""

OUT_DIR = Path(os.environ.get("LEGOCAD_OUT", str(PROJECT / "out"))).expanduser()
"""Répertoire de sortie inscriptible (aussi sur un rootfs Docker en lecture seule)."""

MODELS_DIR = PROJECT / "models"
"""Modèles .ldr produits (sous PROJECT, ou LEGOCAD_HOME)."""

RENDERS_DIR = PROJECT / "renders"
"""Rendus PNG/MP4 produits par les outils de rendu optionnels."""


def is_installed() -> bool:
    """Vrai si le package est installé (site-packages/dist-packages), faux en clone."""
    return any(
        part in ("site-packages", "dist-packages") for part in _PACKAGE_DIR.parts
    )


def subprocess_env() -> dict[str, str]:
    """Environnement pour les runners lancés en ``python -m legocad.*``.

    Depuis un clone SANS installation, le ``src/`` du clone est propagé dans
    ``PYTHONPATH`` pour que le sous-processus importe le package ; depuis une
    wheel installée, l'environnement est rendu inchangé.
    """
    env = dict(os.environ)
    if not is_installed():
        src = str(SRC_DIR)
        current = env.get("PYTHONPATH")
        env["PYTHONPATH"] = src if not current else src + os.pathsep + current
    return env
