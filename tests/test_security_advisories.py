"""Garde-fous liés aux avis de dépendances documentés."""
from pathlib import Path

from legocad.web import server


ROOT = Path(__file__).resolve().parent.parent


def test_runtime_n_utilise_pas_imagemath():
    """CVE-2026-137940 requiert ImageMath : ce chemin ne doit pas apparaître."""
    for path in (ROOT / "src" / "legocad").rglob("*.py"):
        source = path.read_text()
        assert "ImageMath" not in source, path
        assert "lambda_eval" not in source, path


def test_upload_web_refuse_les_tiff():
    """Les TIFF mode I ne doivent pas entrer par le serveur (même avis CVE)."""
    assert not {".tif", ".tiff"} & server.IMAGE_SUFFIXES
