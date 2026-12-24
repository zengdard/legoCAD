#!/usr/bin/env python3
"""Tests HTTP réels (loopback) du serveur web durci (web/server.py).

Chaque test démarre un vrai serveur sur 127.0.0.1 (port éphémère) et parle
HTTP avec `http.client` ou des sockets bruts. Le pipeline de génération
(make_model / text_to_voxel) est remplacé par des stubs sur les modules du
package `legocad` : ces tests vérifient la couche HTTP, la validation et la
sécurité, pas le compilateur de briques.

Lancer :
    uv run --no-project --with pytest --with pillow python -m pytest tests/test_web.py -v
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import types
import uuid
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "web"))
sys.path.insert(0, str(PROJECT / "tools"))

import config                          # noqa: E402
import server                          # noqa: E402  (web/server.py)
from security import safe_name         # noqa: E402

TOKEN = "s3cret-token-de-test"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
LDR_OK = (b"0 Test model\n0 Name: test.ldr\n"
          b"1 4 0 0 0 1 0 0 0 1 0 0 0 1 3001.dat\n")


# --------------------------------------------------------------------------- #
# Harnais                                                                      #
# --------------------------------------------------------------------------- #

class FakeGrid:
    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")

    def count(self):
        return 8

    def size(self):
        return (2, 2, 2)


class FakePipeline:
    """Stubs de make_model.run et text_to_voxel.generate."""

    def __init__(self):
        self.t2v_meta = {"mode": "heuristique", "rounds": 0,
                         "warning": None, "error": None}
        self.calls: dict = {}
        self.make_model_module = types.ModuleType("make_model")
        self.make_model_module.run = self._run
        self.t2v_module = types.ModuleType("text_to_voxel")
        self.t2v_module.generate = self._t2v_generate

    def _run(self, opts, generation_meta=None):
        self.calls["opts"] = opts
        job = opts.name
        out = server.OUT / job
        out.mkdir(parents=True, exist_ok=True)
        ldr = out / f"{job}.ldr"
        ldr.write_text("0 fake\n")
        return {
            "ok": True, "status": "ok", "name": job, "ldr": str(ldr),
            "preview": None, "notice": None, "pdf": None,
            "bom": {"rows": []}, "bricks": {"pieces": 8},
            "score": {"overall": 1.0, "grade": "A", "checks": []},
            "report": str(out / "report.json"), "warnings": [],
        }

    def _t2v_generate(self, prompt, use_llm=True, name="model",
                      verbose=True, reference=None):
        self.calls["t2v"] = {"prompt": prompt, "use_llm": use_llm,
                             "name": name}
        return FakeGrid(), dict(self.t2v_meta)


class RunningServer:
    def __init__(self, httpd, thread):
        self.httpd = httpd
        self.thread = thread
        self.port = httpd.server_address[1]


@contextlib.contextmanager
def running(monkeypatch, tmp_path, *, token=None, rate_limit=(1000, 60)):
    """Vrai serveur loopback isolé : OUT/UPLOADS dans tmp_path, pipeline stubé."""
    root = tmp_path / "srv" / uuid.uuid4().hex[:8]
    monkeypatch.setattr(server, "OUT", root / "web")
    monkeypatch.setattr(server, "UPLOADS", root / "uploads")
    monkeypatch.setattr(server, "_has_leocad", lambda: False)
    fp = FakePipeline()
    # Le serveur importe legocad.make_model / legocad.text_to_voxel (package
    # src/legocad/) : on stub les fonctions sur les vrais modules, plus les
    # anciens noms plats en sys.modules.
    monkeypatch.setattr("legocad.make_model.run", fp.make_model_module.run)
    monkeypatch.setattr("legocad.text_to_voxel.generate", fp.t2v_module.generate)
    httpd = server.create_server("127.0.0.1", 0, token=token,
                                 rate_limit=rate_limit)
    thread = threading.Thread(
        target=lambda: httpd.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()
    try:
        yield RunningServer(httpd, thread), fp
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def http_request(port, method, path, body=None, headers=None, timeout=10):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def post_json(port, path, payload, token=None, headers=None):
    hdrs = {"Content-Type": "application/json"}
    if token is not None:
        hdrs["Authorization"] = "Bearer " + token
    hdrs.update(headers or {})
    return http_request(port, "POST", path,
                        body=json.dumps(payload).encode(), headers=hdrs)


def raw_http(port, request: bytes, timeout=10):
    """Envoie une requête brute et lit la réponse jusqu'à la fermeture."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(request)
        chunks = []
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = int(lines[0].split(b" ", 2)[1])
    headers = {}
    for line in lines[1:]:
        key, _, value = line.partition(b": ")
        headers[key.decode().lower()] = value.decode()
    return status, headers, body


def raw_post(port, path, body=b"", content_type="application/json",
             extra=(), omit_cl=False, cl_value=None):
    lines = [f"POST {path} HTTP/1.1", "Host: 127.0.0.1"]
    if content_type is not None:
        lines.append(f"Content-Type: {content_type}")
    if not omit_cl:
        lines.append(f"Content-Length: "
                     f"{cl_value if cl_value is not None else len(body)}")
    lines.extend(extra)
    request = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
    return raw_http(port, request)


def b64(blob: bytes) -> str:
    return base64.b64encode(blob).decode()


# --------------------------------------------------------------------------- #
# Routes de base, version, en-têtes de sécurité                                #
# --------------------------------------------------------------------------- #

def test_health_version_et_en_tetes_de_securite(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path, token=TOKEN) as (srv, _fp):
        status, headers, body = http_request(srv.port, "GET", "/api/health")
        assert status == 200
        data = json.loads(body)
        assert data["ok"] is True
        assert data["version"] == config.VERSION
        assert data["auth_required"] is True
        assert data["leocad"] is False
        assert headers["server"] == f"legoCAD/{config.VERSION}"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in headers["content-security-policy"]
        assert headers["x-request-id"]


def test_index_servi_avec_champ_jeton(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, headers, body = http_request(srv.port, "GET", "/")
        assert status == 200
        assert "text/html" in headers["content-type"]
        assert b"legoCAD" in body
        # champ mot de passe pour le jeton (jamais écrit en dur dans le HTML)
        assert b'id="token"' in body
        assert b'type="password"' in body
        assert "x-content-type-options" in headers


def test_examples(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, _, body = http_request(srv.port, "GET", "/api/examples")
        assert status == 200
        examples = json.loads(body)["examples"]
        assert len(examples) >= 10
        assert {e["id"] for e in examples} >= {"house", "rocket", "brick"}


def test_404_405_et_en_tetes_sur_erreurs(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, headers, body = http_request(srv.port, "GET", "/inconnu")
        assert status == 404
        assert json.loads(body)["ok"] is False
        assert headers["x-content-type-options"] == "nosniff"

        status, headers, _ = http_request(srv.port, "GET", "/api/generate")
        assert status == 405
        assert headers["allow"] == "POST"

        status, headers, _ = post_json(srv.port, "/api/health", {})
        assert status == 405
        assert headers["allow"] == "GET"


def test_timeout_socket_configure():
    assert server.Handler.timeout == server.SOCKET_TIMEOUT_S
    assert server.Handler.timeout > 0


# --------------------------------------------------------------------------- #
# Authentification                                                             #
# --------------------------------------------------------------------------- #

def test_auth_exigee_sur_post_quand_jeton_configure(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path, token=TOKEN) as (srv, _fp):
        # sans en-tête
        status, headers, body = post_json(srv.port, "/api/generate",
                                          {"shape": "house"})
        assert status == 401
        assert "www-authenticate" in headers
        assert json.loads(body)["ok"] is False
        # mauvais jeton
        status, _, _ = post_json(srv.port, "/api/generate", {"shape": "house"},
                                 token="mauvais")
        assert status == 401
        # Authorization mal formée
        status, _, _ = post_json(srv.port, "/api/generate", {"shape": "house"},
                                 headers={"Authorization": "Token abc"})
        assert status == 401
        # double en-tête Authorization (brut)
        status, _, _ = raw_post(
            srv.port, "/api/generate", b"{}",
            extra=[f"Authorization: Bearer {TOKEN}",
                   f"Authorization: Bearer {TOKEN}"])
        assert status == 401


def test_auth_bearer_et_x_api_key_acceptes(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path, token=TOKEN) as (srv, _fp):
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"shape": "house", "name": "authok"},
                                    token=TOKEN)
        assert status == 200, body
        assert json.loads(body)["ok"] is True

        status, _, body = post_json(srv.port, "/api/generate",
                                    {"shape": "house", "name": "authkey"},
                                    headers={"X-API-Key": TOKEN})
        assert status == 200, body


def test_post_ouvert_sans_jeton_configure(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"shape": "house", "name": "open"})
        assert status == 200, body
        status, _, body = http_request(srv.port, "GET", "/api/health")
        assert json.loads(body)["auth_required"] is False


# --------------------------------------------------------------------------- #
# Validation des options (GenerateOptions)                                     #
# --------------------------------------------------------------------------- #

INVALID_PAYLOADS = [
    {},                                                # rien indiqué
    {"shape": "nope"},                                 # forme inconnue
    {"shape": "house", "width": "16"},                 # width chaîne
    {"shape": "house", "width": 0},
    {"shape": "house", "width": 97},
    {"shape": "house", "width": True},
    {"shape": "house", "width": 16.5},
    {"shape": "house", "parts_per_step": 0},
    {"shape": "house", "parts_per_step": 101},
    {"shape": "house", "parts_per_step": "12"},
    {"shape": "house", "max_components": 0},
    {"shape": "house", "max_components": 7},
    {"shape": "house", "studs": 1.5},
    {"shape": "house", "studs": "0.5"},
    {"shape": "house", "studs": True},
    {"shape": "house", "video": "oui"},                # booléen strict
    {"shape": "house", "video": 1},
    {"shape": "house", "llm": "yes"},
    {"shape": "house", "name": 42},
    {"prompt": 123},
    {"prompt": "x" * (config.MAX_PROMPT_CHARS + 1)},
]


@pytest.mark.parametrize("payload", INVALID_PAYLOADS)
def test_validation_refusee_400(monkeypatch, tmp_path, payload):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, headers, body = post_json(srv.port, "/api/generate", payload)
        assert status == 400, (payload, body)
        data = json.loads(body)
        assert data["ok"] is False
        assert data["error"]
        assert data["request_id"]
        assert headers["x-request-id"] == data["request_id"]


def test_options_valides_transmises_au_pipeline(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, fp):
        payload = {"shape": "house", "name": "ma maison", "width": 16,
                   "parts_per_step": 20, "max_components": 2, "studs": 0.5,
                   "video": False, "no_tiles": True, "stack": True}
        status, _, body = post_json(srv.port, "/api/generate", payload)
        assert status == 200, body
        data = json.loads(body)
        assert data["ok"] is True
        job = data["job"]
        # job = slug sûr + suffixe uuid
        assert re.search(r"-[0-9a-f]{16}$", job)
        assert len(job) <= 40
        assert safe_name(job) == job
        assert data["files"]["ldr"].startswith(f"/out/web/{job}/")
        assert data["source"]["mode"] == "shape"

        opts = fp.calls["opts"]
        assert opts.width == 16
        assert opts.parts_per_step == 20
        assert opts.max_components == 2
        assert opts.studs == 0.5
        assert opts.video is False
        assert opts.no_tiles is True
        assert opts.stack is True
        assert opts.name == job


def test_nom_traversal_slugifie(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"shape": "house", "name": "../../etc/passwd"})
        assert status == 200, body
        job = json.loads(body)["job"]
        assert "/" not in job and ".." not in job
        assert safe_name(job) == job


def test_chemins_clients_ignorés_sur_generate(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, fp):
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"shape": "house", "ldr_path": "/etc/passwd",
             "image_path": "/etc/shadow"})
        assert status == 200, body
        opts = fp.calls["opts"]
        assert opts.ldr is None
        assert opts.image is None


# --------------------------------------------------------------------------- #
# Propagation des métadonnées source (modes dégradés)                          #
# --------------------------------------------------------------------------- #

def _no_llm_env(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def test_source_propage_warning_error_mode_degrade(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, fp):
        fp.t2v_meta = {"mode": "heuristique-apres-erreur", "rounds": 4,
                       "warning": "échec du mode LLM : forme de secours",
                       "error": "LLM KO"}
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"prompt": "une fusée rouge"})
        assert status == 200, body
        src = json.loads(body)["source"]
        assert src["mode"] == "heuristique-apres-erreur"
        assert src["error"] == "LLM KO"
        assert src["warning"] == "échec du mode LLM : forme de secours"
        assert src["rounds"] == 4
        assert "prompt" not in src          # le prompt n'est pas renvoyé
        assert fp.calls["t2v"]["use_llm"] is False


def test_source_mode_llm_nominal_sans_avertissement(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    with running(monkeypatch, tmp_path) as (srv, fp):
        fp.t2v_meta = {"mode": "llm", "rounds": 2,
                       "warning": None, "error": None}
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"prompt": "une fusée"})
        assert status == 200, body
        src = json.loads(body)["source"]
        assert src["mode"] == "llm"
        assert "warning" not in src
        assert "error" not in src
        assert fp.calls["t2v"]["use_llm"] is True


def test_source_heuristique_sans_cle_llm_avertit(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, fp):
        fp.t2v_meta = {"mode": "heuristique", "rounds": 0,
                       "warning": None, "error": None}
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"prompt": "une maison"})
        assert status == 200, body
        src = json.loads(body)["source"]
        assert src["mode"] == "heuristique"
        assert "clé LLM" in src["warning"]


def test_source_llm_false_avertit(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    with running(monkeypatch, tmp_path) as (srv, fp):
        fp.t2v_meta = {"mode": "heuristique", "rounds": 0,
                       "warning": None, "error": None}
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"prompt": "une maison", "llm": False})
        assert status == 200, body
        src = json.loads(body)["source"]
        assert "llm=false" in src["warning"]
        assert fp.calls["t2v"]["use_llm"] is False


# --------------------------------------------------------------------------- #
# Rate limiting et verrou global                                               #
# --------------------------------------------------------------------------- #

def test_rate_limiting_glissant_par_ip(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path, rate_limit=(2, 60)) as (srv, _fp):
        for i in range(2):
            status, _, body = post_json(srv.port, "/api/generate",
                                        {"shape": "house", "name": f"rl{i}"})
            assert status == 200, body
        status, headers, body = post_json(srv.port, "/api/generate",
                                          {"shape": "house"})
        assert status == 429
        assert "retry-after" in headers
        assert json.loads(body)["ok"] is False
        # les GET ne sont pas limités
        status, _, _ = http_request(srv.port, "GET", "/api/health")
        assert status == 200


def test_verrou_global_une_generation_a_la_fois(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        server.LOCK.acquire()
        try:
            status, headers, body = post_json(srv.port, "/api/generate",
                                              {"shape": "house"})
            assert status == 429
            assert "déjà en cours" in json.loads(body)["error"]
            assert "retry-after" in headers
        finally:
            server.LOCK.release()
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"shape": "house", "name": "apres"})
        assert status == 200, body


def test_limiter_unitaire_fenetre_glissante():
    now = [1000.0]
    limiter = server.SlidingWindowRateLimiter(2, 60.0, clock=lambda: now[0])
    assert limiter.allow("1.2.3.4") == (True, 0.0)
    assert limiter.allow("1.2.3.4")[0] is True
    ok, retry = limiter.allow("1.2.3.4")
    assert ok is False
    assert 0 < retry <= 60.0
    # une autre IP a son propre compteur
    assert limiter.allow("5.6.7.8")[0] is True
    # après la fenêtre glissante, à nouveau autorisé
    now[0] += 61.0
    assert limiter.allow("1.2.3.4")[0] is True


# --------------------------------------------------------------------------- #
# En-têtes HTTP stricts (sockets bruts)                                        #
# --------------------------------------------------------------------------- #

def test_transfer_encoding_refuse(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, headers, _ = raw_post(
            srv.port, "/api/generate", b"",
            extra=["Transfer-Encoding: chunked"])
        assert status == 400
        assert headers["x-content-type-options"] == "nosniff"


def test_content_length_exige_unique_et_valide(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        # absent
        status, _, _ = raw_post(srv.port, "/api/generate", b"", omit_cl=True)
        assert status == 400
        # deux valeurs
        status, _, _ = raw_post(srv.port, "/api/generate", b"{}",
                               extra=["Content-Length: 2"])
        assert status == 400
        # non numérique
        status, _, _ = raw_post(srv.port, "/api/generate", b"",
                               cl_value="abc")
        assert status == 400
        # zéro
        status, _, _ = raw_post(srv.port, "/api/generate", b"", cl_value=0)
        assert status == 400


def test_corps_trop_gros_413(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        # generate : 64 Kio max
        status, _, body = raw_post(srv.port, "/api/generate", b"",
                                   cl_value=config.MAX_GENERATE_BODY_BYTES + 1)
        assert status == 413
        assert json.loads(body)["ok"] is False
        # import : 5 Mio max
        status, _, _ = raw_post(srv.port, "/api/import", b"",
                                cl_value=config.MAX_IMPORT_BODY_BYTES + 1)
        assert status == 413
        # à la limite exacte, le corps est lu puis refusé comme JSON invalide
        status, _, _ = raw_post(srv.port, "/api/generate",
                                b" " * config.MAX_GENERATE_BODY_BYTES)
        assert status == 400


def test_content_type_json_exige(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, _, _ = raw_post(srv.port, "/api/generate", b"{}",
                                content_type="text/plain")
        assert status == 400
        status, _, _ = raw_post(srv.port, "/api/generate", b"{}",
                                content_type=None)
        assert status == 400


def test_json_invalide_ou_non_objet_400(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, _, body = raw_post(srv.port, "/api/generate", b"{oops")
        assert status == 400
        assert json.loads(body)["ok"] is False
        status, _, _ = raw_post(srv.port, "/api/generate", b"[1, 2]")
        assert status == 400


def test_post_brut_valide_de_bout_en_bout(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        body = json.dumps({"shape": "house", "name": "raw"}).encode()
        status, headers, raw = raw_post(srv.port, "/api/generate", body)
        assert status == 200, raw
        assert json.loads(raw)["ok"] is True
        assert headers["x-content-type-options"] == "nosniff"


# --------------------------------------------------------------------------- #
# Erreur 500 : message générique, request id, log sans secret                  #
# --------------------------------------------------------------------------- #

def test_500_generique_request_id_et_log_sans_secret(monkeypatch, tmp_path,
                                                     caplog, capfd):
    secret_prompt = "prompt-top-secret-7f3a"
    secret_token = "tok-top-secret-9b2c"
    with running(monkeypatch, tmp_path, token=secret_token) as (srv, _fp):
        def boom(payload):
            # valeurs dans des variables : la ligne de source du traceback
            # ne contient pas les secrets (le serveur les scrub de plus)
            raise RuntimeError("leak " + secret_token + " "
                               + str(payload.get("prompt")))

        monkeypatch.setattr(server, "generate", boom)
        with caplog.at_level(logging.ERROR, logger="legocad.web"):
            status, headers, body = post_json(
                srv.port, "/api/generate", {"prompt": secret_prompt},
                token=secret_token)
        assert status == 500
        data = json.loads(body)
        assert data["ok"] is False
        assert data["error"] == "erreur interne du serveur"
        rid = data["request_id"]
        assert re.fullmatch(r"[0-9a-f]{12}", rid)
        assert headers["x-request-id"] == rid
        text = body.decode()
        assert secret_prompt not in text
        assert secret_token not in text

        captured = capfd.readouterr()
        logs = caplog.text + captured.err + captured.out
        assert rid in logs                 # log détaillé côté serveur
        assert secret_prompt not in logs   # jamais de prompt dans les logs
        assert secret_token not in logs    # jamais de secret dans les logs


# --------------------------------------------------------------------------- #
# Fichiers servis : traversal, streaming                                       #
# --------------------------------------------------------------------------- #

def test_streaming_et_traversal(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        out = Path(server.OUT)
        jobdir = out / "job-abc123"
        jobdir.mkdir(parents=True)
        content = bytes(range(256)) * 1200      # 307 Ko > bloc de 64 Kio
        (jobdir / "big.bin").write_bytes(content)

        # streaming intégral
        status, headers, body = http_request(
            srv.port, "GET", "/out/web/job-abc123/big.bin")
        assert status == 200
        assert int(headers["content-length"]) == len(content)
        assert body == content

        # traversal refusé (encodé ou non)
        for path in ("/out/web/..%2f..%2fweb%2fserver.py",
                     "/out/web/%2e%2e/%2e%2e/etc/passwd",
                     "/out/web/../x",
                     "/out%2fweb%2f..%2f..%2fetc%2fpasswd",
                     "/static/..%2fserver.py"):
            status, _, _ = http_request(srv.port, "GET", path)
            assert status == 403, path

        # symlink sortant refusé
        try:
            os.symlink("/etc/passwd", jobdir / "link.txt")
        except (OSError, NotImplementedError):
            pass
        else:
            status, _, _ = http_request(srv.port, "GET",
                                        "/out/web/job-abc123/link.txt")
            assert status == 403

        # fichier absent
        status, _, _ = http_request(srv.port, "GET",
                                    "/out/web/job-abc123/nope.txt")
        assert status == 404

        # statique légitime toujours servi
        status, _, body = http_request(srv.port, "GET", "/static/gallery.css")
        assert status == 200
        assert body


# --------------------------------------------------------------------------- #
# Import : magic bytes, contenu LDraw, limites                                 #
# --------------------------------------------------------------------------- #

def test_import_image_valide(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, fp):
        payload = {"filename": "photo.png", "kind": "image",
                   "data": b64(PNG), "name": "mosaique"}
        status, _, body = post_json(srv.port, "/api/import", payload)
        assert status == 200, body
        data = json.loads(body)
        assert data["source"]["mode"] == "image"
        opts = fp.calls["opts"]
        assert opts.image and opts.image.endswith(".png")
        assert opts.ldr is None
        # upload nettoyé après usage
        uploads = Path(server.UPLOADS)
        assert not uploads.exists() or not list(uploads.glob("*"))


def test_import_image_magic_bytes_invalides(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        # contenu qui n'est pas une image
        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "a.png", "data": b64(b"ceci n'est pas une image")})
        assert status == 400
        assert "magic" in json.loads(body)["error"]
        # extension et magic bytes incohérents
        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "a.jpg", "data": b64(PNG)})
        assert status == 400
        assert "correspondent pas" in json.loads(body)["error"]


def test_import_ldr_valide_et_natif(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, fp):
        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "modele.ldr", "data": b64(LDR_OK)})
        assert status == 200, body
        data = json.loads(body)
        assert data["source"]["mode"] == "ldr"
        assert fp.calls["opts"].ldr.endswith(".ldr")

        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "modele.ldr", "data": b64(LDR_OK), "native": True})
        assert status == 200, body
        assert json.loads(body)["source"]["mode"] == "ldr-native"
        assert fp.calls["opts"].ldr_native is True


def test_import_ldr_contenu_invalide(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "a.ldr", "data": b64(b"hello\nworld\n")})
        assert status == 400
        assert "LDraw" in json.loads(body)["error"]
        # binaire avec NUL
        status, _, _ = post_json(
            srv.port, "/api/import",
            {"filename": "a.ldr", "data": b64(b"\x00\x01\x02\x03")})
        assert status == 400


def test_import_limites_et_base64(monkeypatch, tmp_path):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        # décodé > 3 Mio (corps base64 ~4 Mio < 5 Mio : passe la limite corps)
        big = PNG + b"0" * config.MAX_UPLOAD_BYTES
        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "big.png", "data": b64(big)})
        assert status == 400
        assert "trop gros" in json.loads(body)["error"]
        # base64 invalide
        status, _, body = post_json(
            srv.port, "/api/import",
            {"filename": "a.png", "data": "!!!pas-du-base64!!!"})
        assert status == 400
        assert "base64" in json.loads(body)["error"]
        # kind inconnu
        status, _, _ = post_json(
            srv.port, "/api/import",
            {"filename": "a.gif", "data": b64(PNG)})
        assert status == 400
        # booléen strict sur l'import
        status, _, _ = post_json(
            srv.port, "/api/import",
            {"filename": "a.png", "data": b64(PNG), "video": "oui"})
        assert status == 400


# --------------------------------------------------------------------------- #
# Tests unitaires des primitives de sécurité                                   #
# --------------------------------------------------------------------------- #

def test_check_bind_security():
    server.check_bind_security("127.0.0.1", None, False)
    server.check_bind_security("localhost", None, False)
    server.check_bind_security("::1", None, False)
    server.check_bind_security("0.0.0.0", "tok", False)
    with pytest.raises(ValueError):
        server.check_bind_security("0.0.0.0", None, False)
    with pytest.raises(ValueError):
        server.check_bind_security("192.168.1.10", None, False)
    # accusé explicite
    server.check_bind_security("0.0.0.0", None, True)


def test_has_leocad_via_flatpak_info(monkeypatch):
    calls = {}

    class Proc:
        returncode = 0

    monkeypatch.setattr(server.shutil, "which",
                        lambda name: "/usr/bin/flatpak")

    def fake_run(cmd, **kw):
        calls["cmd"] = cmd
        calls["kw"] = kw
        return Proc()

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server._has_leocad() is True
    assert calls["cmd"] == ["flatpak", "info", "org.leocad.LeoCAD"]
    assert calls["kw"]["timeout"] == server.LEOCAD_TIMEOUT_S

    # flatpak absent
    monkeypatch.setattr(server.shutil, "which", lambda name: None)
    assert server._has_leocad() is False

    # application non installée (code retour != 0)
    monkeypatch.setattr(server.shutil, "which",
                        lambda name: "/usr/bin/flatpak")

    class Proc1:
        returncode = 1

    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: Proc1())
    assert server._has_leocad() is False

    # timeout
    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="flatpak", timeout=5)

    monkeypatch.setattr(server.subprocess, "run", boom)
    assert server._has_leocad() is False


def test_magic_bytes_images():
    assert server._image_magic(PNG) == ".png"
    assert server._image_magic(JPEG) == ".jpg"
    assert server._image_magic(b"RIFF\x00\x00\x00\x00WEBP" + b"0") == ".webp"
    assert server._image_magic(b"GIF89a...") is None
    assert server._suffix_matches_magic(".jpeg", ".jpg")
    assert server._suffix_matches_magic(".png", ".png")
    assert not server._suffix_matches_magic(".png", ".jpg")


def test_looks_like_ldraw():
    assert server._looks_like_ldraw(LDR_OK)
    assert not server._looks_like_ldraw(b"hello\nworld\n")
    assert not server._looks_like_ldraw(b"\x00\x01\x02")
    assert not server._looks_like_ldraw(b"")
    assert not server._looks_like_ldraw(b"\xff\xfe invalid utf-8")


def test_unique_job_suffixe_uuid(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "OUT", tmp_path / "out")
    job = server._unique_job("../../etc/passwd")
    assert re.search(r"-[0-9a-f]{16}$", job)
    assert len(job) <= 40
    assert "/" not in job and ".." not in job
    assert safe_name(job) == job
    assert server._unique_job("modele") != server._unique_job("modele")


def test_unique_job_refuse_collisions_repetees(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "OUT", tmp_path / "out")
    fixed = uuid.UUID("12345678-1234-5678-1234-567812345678")
    monkeypatch.setattr(server.uuid, "uuid4", lambda: fixed)
    first = server._unique_job("modele")
    assert first == "modele-1234567812345678"
    (server.OUT / first).mkdir(parents=True)
    with pytest.raises(RuntimeError, match="identifiant de job unique"):
        server._unique_job("modele")


def test_auth_candidates_stricts():
    class Headers:
        def __init__(self, auth=None, keys=None):
            self._auth = auth or []
            self._keys = keys or []

        def get_all(self, name):
            if name == "Authorization":
                return self._auth or None
            if name == "X-API-Key":
                return self._keys or None
            return None

    assert server._auth_candidates(Headers(auth=["Bearer abc"])) == ["abc"]
    assert server._auth_candidates(Headers(keys=["xyz"])) == ["xyz"]
    assert server._auth_candidates(Headers(auth=["bearer  abc "])) == ["abc"]
    with pytest.raises(ValueError):
        server._auth_candidates(Headers(auth=["Token abc"]))
    with pytest.raises(ValueError):
        server._auth_candidates(Headers(auth=["Bearer a", "Bearer b"]))
    with pytest.raises(ValueError):
        server._auth_candidates(Headers(keys=["a", "b"]))


def test_token_ok_compare_digest():
    assert server._token_ok("abc", "abc") is True
    assert server._token_ok("abc", "abd") is False
    assert server._token_ok("", "abc") is False
    assert server._token_ok("éè", "éè") is True   # unicode sans erreur


# --------------------------------------------------------------------------- #
# Strategy "hybrid" : build_from_prompt mocké (aucun appel LLM réel)          #
# --------------------------------------------------------------------------- #

def mock_hybrid(monkeypatch, result):
    """Remplace ``legocad.generation_cli.build_from_prompt`` par un mock.

    ``result`` est un dict ou un callable ``(prompt, options, config) -> dict``.
    Retourne la liste des appels enregistrés (prompt/options/config).
    """
    calls = []

    def fake(prompt, options, config):
        calls.append({"prompt": prompt, "options": options, "config": config})
        return result(prompt, options, config) if callable(result) else result

    monkeypatch.setattr("legocad.generation_cli.build_from_prompt", fake)
    return calls


def _hybrid_success_result(prompt, options, config):
    """Succès simulé de build_from_prompt : écrit les artefacts du job."""
    job = options.name
    out = Path(server.OUT) / job
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{job}.ldr").write_text("0 fake hybrid\n", encoding="utf-8")
    (out / f"{job}.vox.json").write_text("{}", encoding="utf-8")
    (out / "report.json").write_text("{}", encoding="utf-8")
    (out / "source.json").write_text('{"ok": true}', encoding="utf-8")
    return {
        "ok": True, "status": "ok", "name": job,
        "ldr": str(out / f"{job}.ldr"),
        "preview": None, "notice": None, "pdf": None,
        "bom": {"rows": []}, "bricks": {"pieces": 8},
        "score": {"overall": 1.0, "grade": "A", "checks": []},
        "report": str(out / "report.json"),
        "provenance": str(out / "source.json"),
        "warnings": [],
        "generation": {"best_id": "template-0", "status": "ok",
                       "candidates": [{"id": "template-0", "kind": "template"}]},
        "source": {"mode": "hybrid", "status": "ok",
                   "warning": None, "warnings": []},
    }


def test_hybrid_succes_transmet_options_et_provenance(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        payload = {
            "prompt": "une fusée rouge et bleue",
            "strategy": "hybrid",
            "name": "fusee hybride",
            "width": 20,
            "parts_per_step": 10,
            "max_components": 2,
            "studs": 0.5,
            "no_tiles": True,
            "candidates": 2,
            "max_rounds": 3,
            "temperature": 0.7,
            "seed": 42,
            "max_tokens": 900,
            "timeout": 15.0,
        }
        status, _, body = post_json(srv.port, "/api/generate", payload)
        assert status == 200, body
        data = json.loads(body)
        assert data["ok"] is True
        job = data["job"]
        assert re.search(r"-[0-9a-f]{16}$", job)

        # un seul appel au pipeline hybride, prompt transmis tel quel
        assert len(calls) == 1
        call = calls[0]
        assert call["prompt"] == "une fusée rouge et bleue"

        # GenerateOptions transmises au pipeline hybride
        opts = call["options"]
        assert opts.name == job
        assert opts.width == 20
        assert opts.parts_per_step == 10
        assert opts.max_components == 2
        assert opts.studs == 0.5
        assert opts.no_tiles is True
        assert opts.shape is None
        assert opts.vox == str(Path(server.OUT) / job / f"{job}.vox.json")

        # GenerationConfig validée puis transmise
        from legocad.generation import GenerationConfig
        cfg = call["config"]
        assert isinstance(cfg, GenerationConfig)
        assert cfg.candidates == 2
        assert cfg.max_rounds == 3
        assert cfg.temperature == 0.7
        assert cfg.seed == 42
        assert cfg.max_tokens == 900
        assert cfg.timeout == 15.0
        assert cfg.max_width == 20           # width Web transmis en borne
        assert cfg.name == job
        assert cfg.use_llm is False          # aucune clé LLM dans l'env
        assert cfg.include_templates is True

        # résultat, provenance et fichiers exposés
        assert data["source"]["mode"] == "hybrid"
        # llm demandé sans clé : note ajoutée (warning non écrasé, voir test dédié)
        assert "Aucune clé LLM configurée" in data["source"]["warning"]
        assert data["generation"]["best_id"] == "template-0"
        assert data["files"]["ldr"] == f"/out/web/{job}/{job}.ldr"
        assert data["files"]["provenance"] == f"/out/web/{job}/source.json"
        assert data["files"]["vox"] == f"/out/web/{job}/{job}.vox.json"
        assert data["files"]["report"] == f"/out/web/{job}/report.json"
        # la provenance est réellement servie par le serveur
        status, _, provenance = http_request(
            srv.port, "GET", data["files"]["provenance"])
        assert status == 200
        assert json.loads(provenance) == {"ok": True}
        # le prompt n'apparaît nulle part dans la réponse
        assert payload["prompt"] not in body.decode()
        # le pipeline legacy (make_model/text_to_voxel stubés) n'a pas été appelé
        assert fp.calls == {}


def test_hybrid_sans_cle_llm_note_ajoutee_sans_ecraser(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)

    def result(prompt, options, config):
        base = _hybrid_success_result(prompt, options, config)
        base["source"] = {"mode": "template", "status": "degraded",
                          "warning": "avertissement gabarit existant",
                          "warnings": ["avertissement gabarit existant"]}
        return base

    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, result)
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"prompt": "une maison", "strategy": "hybrid"})
        assert status == 200, body
        src = json.loads(body)["source"]
        assert "Aucune clé LLM configurée" in src["warning"]
        # le warning de génération existant est conservé (pas écrasé)
        assert "avertissement gabarit existant" in src["warning"]
        assert src["warnings"] == ["avertissement gabarit existant"]
        assert calls[0]["config"].use_llm is False


def test_hybrid_echec_sans_candidat_422_erreur_generique_details_surs(
        monkeypatch, tmp_path):
    secret = "sk-test-secret-422"
    prompt = "prompt-confidentiel-422"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    failure = {
        "ok": False,
        "status": "failed",
        "error": "aucun candidat valide ne satisfait le pipeline",
        "generation": {
            "brief": {"category": "rocket"},
            "candidates": [
                {"id": "llm-0", "kind": "llm", "metadata": {},
                 "evaluation": None, "report_summary": None,
                 "error": f"génération LLM échouée : clé {secret} répétée"},
                {"id": "template-0", "kind": "template", "metadata": {},
                 "evaluation": None, "report_summary": None,
                 "error": f"échec gabarit qui echo {prompt}"},
            ],
            "best_id": None,
            "status": "failed",
            "warnings": [f"candidat llm-0 en échec : {secret}"],
            "selection_reason": "aucun candidat valide",
            "usage": {"total_tokens": 0},
        },
    }
    with running(monkeypatch, tmp_path, token=TOKEN) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, failure)
        status, headers, body = post_json(
            srv.port, "/api/generate",
            {"prompt": prompt, "strategy": "hybrid", "candidates": 2},
            token=TOKEN)
        assert status == 422, body
        text = body.decode()
        assert secret not in text          # aucun secret dans le corps
        assert prompt not in text          # ni le prompt
        assert TOKEN not in text           # ni le jeton API
        data = json.loads(body)
        assert data["ok"] is False
        # erreur générique : pas de traceback ni de détail interne
        assert data["error"] == "aucun candidat valide ne satisfait le pipeline"
        assert re.fullmatch(r"[0-9a-f]{12}", data["request_id"])
        assert headers["x-request-id"] == data["request_id"]
        # détails conservés mais scrubés
        assert data["status"] == "failed"
        gen = data["generation"]
        assert gen["best_id"] is None
        assert gen["status"] == "failed"
        errors = [c["error"] for c in gen["candidates"]]
        assert any("***" in e for e in errors)
        assert "files" not in data
        assert "ldr" not in data
        assert len(calls) == 1


@pytest.mark.parametrize("candidates", [0, 5, -1, "2", 1.5, True, [1], {"n": 1}])
def test_hybrid_candidates_invalides_400(monkeypatch, tmp_path, candidates):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"prompt": "une fusée", "strategy": "hybrid",
             "candidates": candidates})
        assert status == 400, (candidates, body)
        data = json.loads(body)
        assert data["ok"] is False
        assert "candidates" in data["error"]
        assert data["request_id"]
        assert calls == []                   # pipeline jamais appelé


@pytest.mark.parametrize("extra,attendu", [
    ({"max_rounds": 0}, "max_rounds"),
    ({"max_rounds": 5}, "max_rounds"),
    ({"temperature": 3}, "temperature"),
    ({"temperature": "chaud"}, "temperature"),
    ({"seed": -1}, "seed"),
    ({"max_tokens": 0}, "max_tokens"),
    ({"max_tokens": 9000}, "max_tokens"),
    ({"timeout": 0}, "timeout"),
    ({"timeout": "long"}, "timeout"),
    ({"no_template": "oui"}, "no_template"),
])
def test_hybrid_options_invalides_400(monkeypatch, tmp_path, extra, attendu):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        payload = {"prompt": "une fusée", "strategy": "hybrid", **extra}
        status, _, body = post_json(srv.port, "/api/generate", payload)
        assert status == 400, (extra, body)
        assert attendu in json.loads(body)["error"]
        assert calls == []


def test_hybrid_no_template_sans_llm_refuse_400(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"prompt": "une fusée", "strategy": "hybrid", "no_template": True})
        assert status == 400, body
        # use_llm=False (pas de clé) + include_templates=False : impossible
        assert "aucun candidat" in json.loads(body)["error"]
        assert calls == []


def test_hybrid_candidates_null_defaut_1(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"prompt": "une fusée", "strategy": "hybrid", "candidates": None})
        assert status == 200, body
        assert calls[0]["config"].candidates == 1


def test_hybrid_width_transmis_comme_max_width(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        # width absent : aucune borne supplémentaire (max_width=None)
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"prompt": "une fusée", "strategy": "hybrid"})
        assert status == 200, body
        assert calls[-1]["config"].max_width is None
        # width Web transmis à GenerationConfig (borne conjunctive du brief)
        status, _, body = post_json(
            srv.port, "/api/generate",
            {"prompt": "une fusée", "strategy": "hybrid", "width": 24})
        assert status == 200, body
        assert calls[-1]["config"].max_width == 24
        assert calls[-1]["options"].width == 24
        # width invalide refusé (400) avant tout appel au pipeline hybride
        for width in (0, 97, "24", True, 24.5):
            status, _, body = post_json(
                srv.port, "/api/generate",
                {"prompt": "une fusée", "strategy": "hybrid", "width": width})
            assert status == 400, (width, body)
            assert "width" in json.loads(body)["error"]
        assert len(calls) == 2               # seuls les deux appels valides


@pytest.mark.parametrize("payload,attendu", [
    ({"prompt": "une fusée", "strategy": "turbo"}, "strategy"),
    ({"prompt": "une fusée", "strategy": 42}, "strategy"),
    ({"prompt": "une fusée", "strategy": True}, "strategy"),
    ({"shape": "house", "strategy": "hybrid"}, "requiert un prompt"),
    ({"shape": "house", "strategy": "hybrid", "candidates": 2},
     "requiert un prompt"),
])
def test_strategy_invalide_ou_hybride_sans_prompt_400(
        monkeypatch, tmp_path, payload, attendu):
    with running(monkeypatch, tmp_path) as (srv, _fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        status, _, body = post_json(srv.port, "/api/generate", payload)
        assert status == 400, (payload, body)
        assert attendu in json.loads(body)["error"]
        assert calls == []


def test_mode_legacy_inchange_avec_ou_sans_strategy(monkeypatch, tmp_path):
    _no_llm_env(monkeypatch)
    with running(monkeypatch, tmp_path) as (srv, fp):
        calls = mock_hybrid(monkeypatch, _hybrid_success_result)
        # legacy explicite, défaut (absent), null et options hybrides ignorées
        for payload in ({"prompt": "une maison", "strategy": "legacy"},
                        {"prompt": "une maison"},
                        {"prompt": "une maison", "strategy": None},
                        {"prompt": "une maison", "strategy": "legacy",
                         "candidates": 3, "max_rounds": 9}):
            status, _, body = post_json(srv.port, "/api/generate", payload)
            assert status == 200, (payload, body)
            data = json.loads(body)
            assert data["ok"] is True
            assert data["source"]["mode"] == "heuristique"  # meta du stub t2v
        # le chemin texte legacy passe par text_to_voxel, jamais par l'hybride
        assert calls == []
        assert fp.calls["t2v"]["prompt"] == "une maison"
        assert fp.calls["t2v"]["use_llm"] is False

        # forme seule : legacy également, sans texte→volume
        fp.calls.clear()
        status, _, body = post_json(srv.port, "/api/generate",
                                    {"shape": "house", "strategy": "legacy"})
        assert status == 200, body
        assert json.loads(body)["source"]["mode"] == "shape"
        assert "t2v" not in fp.calls
        assert calls == []


def test_scrub_details_remplace_secrets_et_borne():
    secrets = ["sk-secret", "prompt-prive"]
    nested = current = {}
    for _ in range(10):
        current["n"] = {}
        current = current["n"]
    current["n"] = "fond"
    value = {
        "error": "clé sk-secret et prompt-prive dans le message",
        "long": "x" * 500,
        "liste": ["item"] * 40,
        "imbrique": nested,
        "entier": 42,
        "booleen": True,
        "rien": None,
    }
    out = server._scrub_details(value, secrets)
    dumped = json.dumps(out)
    assert "sk-secret" not in dumped
    assert "prompt-prive" not in dumped
    assert "fond" not in dumped               # profondeur coupée avant le fond
    assert "***" in out["error"]
    assert len(out["long"]) == 300
    assert len(out["liste"]) == 16
    assert out["entier"] == 42
    assert out["booleen"] is True
    assert out["rien"] is None
    node = out["imbrique"]
    for _ in range(10):
        if not isinstance(node, dict):
            break
        node = node.get("n")
    assert node is None                       # coupe à _SCRUB_MAX_DEPTH


# --------------------------------------------------------------------------- #
# Interface (index.html) : strategy/candidates, échappement HTML, syntaxe JS  #
# --------------------------------------------------------------------------- #

def _index_html() -> str:
    return (Path(server.WEB) / "index.html").read_text(encoding="utf-8")


def test_interface_envoie_strategy_et_candidates():
    html = _index_html()
    assert 'id="hybrid"' in html           # case à cocher mode hybride
    assert 'id="candidates"' in html       # nombre de candidats LLM
    # payload POST : strategy hybrid/legacy + candidates transmis
    assert ('strategy: state.tab === "text" && $("#hybrid").checked '
            '? "hybrid" : "legacy"') in html
    assert 'candidates: Number($("#candidates").value || 1)' in html


def test_interface_echappe_warnings_statut_et_details():
    html = _index_html()
    assert "const esc = " in html          # fonction d'échappement HTML
    # warnings / statut / erreurs / URLs passent par esc()
    assert "esc(txt)" in html              # bannières source.warning/error
    assert "esc(src.mode)" in html         # pastille de mode
    assert "esc(generation.best_id)" in html
    assert "esc(e.genStatus)" in html      # statut d'échec 422
    assert "esc(w)" in html                # warnings d'échec 422
    assert "esc(e.message)" in html
    assert "esc(x.count)" in html          # nomenclature
    assert "esc(files.ldr)" in html        # URLs de fichiers
    # aucune interpolation brute de ces données dans du HTML
    for brut in ("${src.warning}", "${src.error}", "${src.mode}",
                 "${e.message}", "${e.genStatus}", "${x.count}",
                 "${files.ldr}", "${files.preview}", "${generation.best_id}",
                 "${w}"):
        assert brut not in html, brut


def test_script_inline_syntaxe_node_hors_repo(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node non disponible")
    scripts = re.findall(r"<script>(.*?)</script>", _index_html(), re.S)
    assert scripts, "au moins un <script> inline attendu"
    for index, script in enumerate(scripts):
        # extraction dans un fichier temporaire HORS du repo, puis node --check
        target = tmp_path / f"inline-{index}.js"
        target.write_text(script, encoding="utf-8")
        proc = subprocess.run([node, "--check", str(target)],
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
