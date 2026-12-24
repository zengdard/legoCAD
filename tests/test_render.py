"""Tests du lanceur LeoCAD, sans ouvrir de session graphique."""
from types import SimpleNamespace

from legocad import render


def test_flatpak_expose_aussi_les_fichiers_temporaires(monkeypatch):
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(render.subprocess, "run", fake_run)
    render._run(["model.ldr"])

    assert captured["command"] == [
        "flatpak", "run", "--filesystem=host", "--filesystem=/tmp",
        "org.leocad.LeoCAD", "model.ldr",
    ]
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["timeout"] == 600
