"""Tests du comptage cumulatif des appels/tokens LLM (defaut F7).

``generate()`` boucle jusqu'à ``max_rounds`` ; avant le correctif,
``_ask`` écrasait ``response_meta["usage"]`` à chaque appel et
``meta["usage"]`` ne conservait que les tokens du DERNIER round. Ces tests
verrouillent le contrat livré :

- ``meta["llm_calls"]`` / ``response_meta["llm_calls"]`` : nombre d'appels
  provider RÉELLEMENT tentés, y compris ceux en erreur sans usage ;
- ``meta["usage"]`` / ``response_meta["usage"]`` : somme des compteurs rapportés
  par TOUS les appels, sans tokens inventés pour les appels sans usage ;
- ``meta["rounds"]`` : inchangé (rounds de boucle exécutés), distinct de
  ``llm_calls`` lors d'un repli vision→texte (deux appels en un round).

Le provider est mocké via ``_client`` (le vrai ``_ask`` s'exécute, comme dans
``test_generation_options.py``) : aucun appel réseau. Le runner DSL reste réel.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from legocad import text_to_voxel


def spec() -> dict:
    return {
        "version": 1,
        "ops": [
            {"op": "box", "args": {"x": 0, "y": 0, "z": 0, "w": 2, "h": 3, "d": 2,
                                   "color": "4"}},
            {"op": "normalize", "args": {}},
        ],
    }


# Usages distincts par round : toute somme faux se voit immédiatement.
USAGE_ROUND_1 = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
USAGE_ROUND_2 = {"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27}
USAGE_SUM = {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42}


class ScriptedCompletions:
    """``chat.completions.create`` factice : une étape par appel provider.

    Chaque étape est soit une exception (erreur provider sans usage), soit
    ``(content, usage)`` où ``usage`` est un dict de compteurs ou ``None``
    (réponse aboutie sans usage rapporté).
    """

    def __init__(self, steps):
        self.steps = iter(steps)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        step = next(self.steps)
        if isinstance(step, Exception):
            raise step
        content, usage = step
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(**usage) if usage is not None else None,
        )


def scripted_client(monkeypatch, steps):
    completions = ScriptedCompletions(steps)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(text_to_voxel, "_client", lambda: client)
    return completions


def test_succes_round_2_apres_dsl_invalide_agrege_les_usages(monkeypatch):
    """DSL invalide au round 1 puis succès au round 2 : llm_calls=2, tokens sommés."""
    completions = scripted_client(monkeypatch, [
        ("pas du JSON du tout", USAGE_ROUND_1),
        (json.dumps(spec()), USAGE_ROUND_2),
    ])
    response_meta = {}
    grid, meta = text_to_voxel.generate(
        "une brique rouge",
        allow_heuristic_fallback=False,
        max_rounds=4,
        response_meta=response_meta,
        verbose=False,
    )
    assert grid.count() == 12
    assert len(completions.calls) == 2
    assert meta["mode"] == "llm"
    assert meta["rounds"] == 2
    assert meta["llm_calls"] == 2
    # Somme des DEUX rounds (avant le correctif : seul le round 2 survivaît).
    assert meta["usage"] == USAGE_SUM
    assert meta["model"] == "deepseek-chat"
    assert response_meta["llm_calls"] == 2
    assert response_meta["usage"] == USAGE_SUM
    assert response_meta["model"] == "deepseek-chat"


def test_erreur_provider_sans_usage_comptee_sans_tokens_inventes(monkeypatch):
    """Exception provider : l'appel est compté, aucun token n'est inventé."""
    scripted_client(monkeypatch, [RuntimeError("provider indisponible")])
    response_meta = {}
    # L'exception provider se propage (contrat inchangé) ; le response_meta de
    # l'appelant, synchronisé dans un finally, compte la tentative.
    with pytest.raises(RuntimeError, match="provider indisponible"):
        text_to_voxel.generate(
            "une brique rouge",
            allow_heuristic_fallback=False,
            response_meta=response_meta,
            verbose=False,
        )
    assert response_meta["llm_calls"] == 1
    assert response_meta["usage"] == {}
    assert "model" not in response_meta  # aucune réponse, donc aucun modèle


def test_repli_vision_texte_compte_les_deux_appels(monkeypatch, tmp_path):
    """Repli vision→texte : 2 appels tentés en 1 round, usage du retry seul."""
    reference = tmp_path / "ref.png"
    reference.write_bytes(b"\x89PNG\r\n\x1a\nfactice")  # contenu jamais décodé
    scripted_client(monkeypatch, [
        RuntimeError("vision indisponible"),  # appel vision : erreur sans usage
        (json.dumps(spec()), USAGE_ROUND_2),  # retry texte : succès
    ])
    response_meta = {}
    grid, meta = text_to_voxel.generate(
        "une brique rouge",
        reference=str(reference),
        allow_heuristic_fallback=False,
        response_meta=response_meta,
        verbose=False,
    )
    assert grid.count() == 12
    assert meta["mode"] == "llm"
    assert meta["rounds"] == 1  # succès dès le round 1…
    assert meta["llm_calls"] == 2  # …mais deux appels provider tentés
    # Seul l'appel ayant rapporté un usage contribue : rien d'inventé pour
    # l'appel vision en erreur.
    assert meta["usage"] == USAGE_ROUND_2
    assert response_meta["llm_calls"] == 2
    assert response_meta["usage"] == USAGE_ROUND_2


def test_succes_mono_round_inchange(monkeypatch):
    """Mono-round : contrat inchangé, llm_calls=1 et usage du round unique."""
    scripted_client(monkeypatch, [(json.dumps(spec()), USAGE_ROUND_1)])
    response_meta = {}
    grid, meta = text_to_voxel.generate(
        "une brique rouge",
        allow_heuristic_fallback=False,
        response_meta=response_meta,
        verbose=False,
    )
    assert grid.count() == 12
    assert meta["mode"] == "llm"
    assert meta["rounds"] == 1
    assert meta["llm_calls"] == 1
    assert meta["usage"] == USAGE_ROUND_1
    assert response_meta["llm_calls"] == 1
    assert response_meta["usage"] == USAGE_ROUND_1


def test_reponse_sans_usage_comptee_sans_tokens_inventes(monkeypatch):
    """Réponse aboutie sans usage rapporté : comptée dans llm_calls, pas dans usage."""
    scripted_client(monkeypatch, [(json.dumps(spec()), None)])
    response_meta = {}
    grid, meta = text_to_voxel.generate(
        "une brique rouge",
        allow_heuristic_fallback=False,
        response_meta=response_meta,
        verbose=False,
    )
    assert grid.count() == 12
    assert meta["llm_calls"] == 1
    assert meta["usage"] == {}
    assert response_meta["llm_calls"] == 1
    assert response_meta["usage"] == {}


def test_epuisement_rounds_agrege_tous_les_usages(monkeypatch):
    """Tous les rounds en échec DSL : GenerationError porte les totaux cumulés."""
    scripted_client(monkeypatch, [
        ("toujours pas du JSON", USAGE_ROUND_1),
        ("encore invalide", USAGE_ROUND_2),
    ])
    response_meta = {}
    with pytest.raises(text_to_voxel.GenerationError) as caught:
        text_to_voxel.generate(
            "une brique rouge",
            allow_heuristic_fallback=False,
            max_rounds=2,
            response_meta=response_meta,
            verbose=False,
        )
    meta = caught.value.meta
    assert meta["mode"] == "error"
    assert meta["rounds"] == 2
    assert meta["llm_calls"] == 2
    assert meta["usage"] == USAGE_SUM
    assert response_meta["llm_calls"] == 2
    assert response_meta["usage"] == USAGE_SUM


def test_usage_non_numerique_ignore_par_la_fusion(monkeypatch):
    """Les compteurs non numériques d'un usage provider ne polluent pas les totaux."""
    usage_brut = dict(USAGE_ROUND_1)
    usage_brut["prompt_tokens_details"] = {"cached_tokens": 4}  # non numérique

    class DictUsageCompletions(ScriptedCompletions):
        """Variante qui expose l'usage en dict brut (conservé tel quel par _ask)."""

        def create(self, **kwargs):
            self.calls.append(kwargs)
            content, usage = next(self.steps)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                usage=usage,
            )

    completions = DictUsageCompletions([
        ("invalide", usage_brut),
        (json.dumps(spec()), USAGE_ROUND_2),
    ])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(text_to_voxel, "_client", lambda: client)

    response_meta = {}
    _grid, meta = text_to_voxel.generate(
        "une brique rouge",
        allow_heuristic_fallback=False,
        max_rounds=4,
        response_meta=response_meta,
        verbose=False,
    )
    assert meta["llm_calls"] == 2
    assert meta["usage"] == USAGE_SUM
    assert "prompt_tokens_details" not in meta["usage"]


def test_erreur_de_validation_ne_compte_pas_un_appel_provider(monkeypatch):
    """L4 : les compteurs sont réinitialisés avant les validations d'entrée."""
    response_meta = {
        "llm_calls": 99, "usage": {"total_tokens": 99}, "model": "stale-model",
    }
    monkeypatch.setattr(
        text_to_voxel, "_client",
        lambda: (_ for _ in ()).throw(AssertionError("provider interdit")),
    )
    with pytest.raises(ValueError, match="prompt vide"):
        text_to_voxel.generate(
            "", response_meta=response_meta, verbose=False,
            allow_heuristic_fallback=False,
        )
    assert response_meta["llm_calls"] == 0
    assert response_meta["usage"] == {}
    assert "model" not in response_meta


def test_hors_llm_llm_calls_nul():
    """Sans LLM : aucun appel tenté, llm_calls=0, avec ou sans response_meta."""
    _grid, meta = text_to_voxel.generate("une maison", use_llm=False, verbose=False)
    assert meta["mode"] == "heuristique"
    assert meta["rounds"] == 0
    assert meta["llm_calls"] == 0
    assert "usage" not in meta  # canal response_meta non fourni

    response_meta = {}
    _grid, meta = text_to_voxel.generate(
        "une maison", use_llm=False, verbose=False, response_meta=response_meta
    )
    assert meta["llm_calls"] == 0
    assert meta["usage"] == {}
    assert response_meta["llm_calls"] == 0
    assert response_meta["usage"] == {}
