"""legoCAD — génération de sets LEGO constructibles.

Le cœur est ce package (``src/legocad/``) ; les scripts ``tools/*.py`` et
``web/server.py`` à la racine du clone sont des wrappers de compatibilité.
La version unique est portée par :data:`legocad.config.VERSION`.
"""
from __future__ import annotations

__all__ = ["__version__"]


def __getattr__(name: str) -> str:
    """``legocad.__version__`` paresseux : aucun import à l'initialisation."""
    if name == "__version__":
        from legocad.config import VERSION

        return VERSION
    raise AttributeError(f"module {__name__!r} n'a pas d'attribut {name!r}")
