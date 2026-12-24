import json
from types import SimpleNamespace

import pytest

from legocad import shapes, text_to_voxel


def spec():
    return {
        "version": 1,
        "ops": [
            {"op": "box", "args": {"x": 0, "y": 0, "z": 0, "w": 2, "h": 3, "d": 2, "color": "4"}},
            {"op": "normalize", "args": {}},
        ],
    }


class FakeCompletions:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        content = next(self.replies)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18),
        )


def fake_client(monkeypatch, replies):
    completions = FakeCompletions(replies)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(text_to_voxel, "_client", lambda: client)
    return completions


def test_generation_options_and_usage_are_recorded(monkeypatch):
    completions = fake_client(monkeypatch, [json.dumps(spec())])
    response_meta = {}
    grid, meta = text_to_voxel.generate(
        "une brique rouge",
        guidance="Catégorie cible : brick.",
        allow_heuristic_fallback=False,
        temperature=0.7,
        seed=42,
        max_tokens=123,
        timeout=9,
        max_rounds=1,
        response_meta=response_meta,
        verbose=False,
    )
    assert grid.count() == 12
    assert meta["mode"] == "llm"
    assert meta["seed"] == 42
    assert meta["temperature"] == 0.7
    assert meta["model"] == "deepseek-chat"
    assert meta["usage"]["total_tokens"] == 18
    assert meta["guidance_sha256"]
    # Defaut F7 : mono-round inchangé — un appel tenté, usage = celui du round.
    assert meta["rounds"] == 1
    assert meta["llm_calls"] == 1
    assert meta["usage"] == {"prompt_tokens": 11, "completion_tokens": 7,
                             "total_tokens": 18}
    assert response_meta["llm_calls"] == 1
    assert response_meta["usage"] == meta["usage"]
    assert response_meta["model"] == "deepseek-chat"
    call = completions.calls[0]
    assert call["seed"] == 42
    assert call["temperature"] == 0.7
    assert call["max_tokens"] == 123
    assert call["timeout"] == 9
    assert "BRIEF STRUCTURÉ" in call["messages"][0]["content"]


def test_fallback_can_be_forbidden(monkeypatch):
    fake_client(monkeypatch, ["pas du JSON", "toujours pas"])
    with pytest.raises(text_to_voxel.GenerationError) as caught:
        text_to_voxel.generate(
            "une maison", allow_heuristic_fallback=False,
            max_rounds=2, verbose=False,
        )
    assert caught.value.meta["mode"] == "error"
    assert caught.value.meta["rounds"] == 2
    # Defaut F7 : les deux appels provider sont comptés même sans response_meta
    # fourni (canal usage inactif, mais le comptage des tentatives est interne).
    assert caught.value.meta["llm_calls"] == 2
    assert "usage" not in caught.value.meta
    assert "repli heuristique interdit" in caught.value.meta["warning"]


def test_offline_fallback_can_be_forbidden():
    with pytest.raises(text_to_voxel.GenerationError) as caught:
        text_to_voxel.generate(
            "une maison", use_llm=False, allow_heuristic_fallback=False,
            verbose=False,
        )
    assert caught.value.meta["mode"] == "disabled"


@pytest.mark.parametrize("options", [
    {"temperature": -0.1}, {"temperature": 2.1}, {"seed": -1},
    {"max_tokens": 0}, {"timeout": 0}, {"max_rounds": 0}, {"max_rounds": 5},
])
def test_generation_options_are_validated(options):
    with pytest.raises(ValueError):
        text_to_voxel.generate("une maison", use_llm=False, verbose=False, **options)


@pytest.mark.parametrize("prompt", ["un train rouge", "une locomotive", "un chemin de fer"])
def test_offline_heuristic_ne_replie_pas_un_train_sur_une_maison(prompt):
    grid, meta = text_to_voxel.generate(prompt, use_llm=False, verbose=False)

    assert meta["mode"] == "heuristique"
    assert grid.to_dict() == shapes.train().to_dict()
    assert grid.to_dict() != shapes.house().to_dict()
