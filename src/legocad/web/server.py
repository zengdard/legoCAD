#!/usr/bin/env python3
"""Serveur web léger (stdlib) durci : génère un set LEGO depuis le navigateur.

    python3 web/server.py --host 127.0.0.1 --port 8000
    # ou : docker compose up

Routes :
    GET  /                     interface
    GET  /api/health           état (LLM configuré, LeoCAD disponible, auth)
    GET  /api/examples         formes de démonstration
    POST /api/generate         {shape|prompt, name, width, parts_per_step,
                                strategy="legacy"|"hybrid", candidates, ...}
    POST /api/import           {filename, data(base64), kind, name, ...}
    GET  /out/web/<job>/...    .ldr, aperçu, notice.html, BOM, wanted list

Sécurité :
- ``LEGOCAD_API_TOKEN`` optionnel en loopback, **requis au démarrage** si
  ``--host`` n'est pas loopback (sauf accusé explicite
  ``LEGOCAD_ALLOW_INSECURE_BIND=1``). Sur POST, en-tête
  ``Authorization: Bearer <jeton>`` ou ``X-API-Key`` comparé avec
  ``hmac.compare_digest`` quand un jeton est configuré.
- Rate limiting à fenêtre glissante par IP sur les POST, timeout socket,
  en-têtes ``Content-Length``/``Content-Type``/``Transfer-Encoding`` stricts,
  corps bornés (64 Kio generate, 5 Mio import, 3 Mio décodés), erreurs
  400/401/403/404/405/413/422/429, messages 500 génériques avec ``request_id``
  (log détaillé côté serveur, sans prompt ni secret). Un échec de génération
  (``ok=false``, ex. strategie hybride sans candidat valide) est mappé en 422
  avec erreur générique et détails scrubés (secrets et prompt remplacés par
  ``***``, chaînes et conteneurs bornés).
- ``strategy="hybrid"`` (prompt requis) délègue à
  ``generation_cli.build_from_prompt`` : brief, candidats gabarits/LLM,
  critique et sélection du meilleur candidat ; ``candidates`` 1..4,
  ``max_rounds``, ``temperature``, ``seed``, ``max_tokens``, ``timeout`` et
  ``no_template`` sont validés par ``GenerationConfig`` (400 si invalides) ;
  l'option ``width`` est transmise comme ``max_width`` (borne conjunctive
  avec celle éventuelle du prompt, jamais un élargissement).
- Options validées via ``config.GenerateOptions`` (width entier 1..96,
  parts_per_step, max_components, studs, booléens stricts), prompt borné à
  ``MAX_PROMPT_CHARS``, noms/chemins via ``safe_name``/``slugify_name``,
  fichiers servis avec ``resolve()`` + ``relative_to()``, magic bytes
  vérifiés à l'import, jobs suffixés par un uuid.

Aucune dépendance Python obligatoire (http.server). Le rendu LeoCAD est
optionnel : sans Flatpak/LeoCAD, la notice reste générée sans images.
Une seule génération à la fois (verrou) pour éviter de saturer un petit VPS.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections import deque
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse


from legocad import config
from legocad.config import GenerateOptions
from legocad.security import safe_name, slugify_name
from legocad.paths import MODELS_DIR, OUT_DIR

WEB = Path(__file__).resolve().parent
OUT = OUT_DIR / "web"
UPLOADS = OUT_DIR / "uploads"
LOCK = threading.Lock()

MAX_GENERATE_BODY = config.MAX_GENERATE_BODY_BYTES   # 64 Kio
MAX_IMPORT_BODY = config.MAX_IMPORT_BODY_BYTES       # 5 Mio
MAX_UPLOAD_BYTES = config.MAX_UPLOAD_BYTES           # 3 Mio décodés
SOCKET_TIMEOUT_S = float(os.environ.get("LEGOCAD_SOCKET_TIMEOUT_S", "30"))
LEOCAD_FLATPAK_ID = "org.leocad.LeoCAD"
LEOCAD_TIMEOUT_S = 5.0
JOB_SUFFIX_LEN = 16         # 64 bits aléatoires : URL de fichiers non devinables
STREAM_CHUNK = 64 * 1024

log = logging.getLogger("legocad.web")

EXAMPLES = [
    {"id": "house", "label": "Maison", "desc": "Murs, porte, fenêtres, toit et plaque",
     "width": 16},
    {"id": "rocket", "label": "Fusée", "desc": "Corps, nez, ailerons, hublot",
     "width": 26},
    {"id": "car", "label": "Voiture", "desc": "Châssis plein, habitacle, vitres",
     "width": None},
    {"id": "duck", "label": "Canard", "desc": "Forme organique (compilateur)",
     "width": None},
    {"id": "tree", "label": "Sapin", "desc": "Cône constructible + tronc",
     "width": None},
    {"id": "spaceship", "label": "Vaisseau Classic Space",
     "desc": "Gris/bleu, verrière jaune, réacteurs", "width": None},
    {"id": "castle", "label": "Château fort",
     "desc": "Enceinte, tours, donjon, porte, douve", "width": 26},
    {"id": "diorama", "label": "Village (diorama)",
     "desc": "Deux maisons, place, étang, arbres, personnages", "width": 32},
    {"id": "gingerbread", "label": "Pain d'épice contre le château",
     "desc": "Colosse, gardes, cuve de lait, donjon", "width": 48},
    {"id": "brick", "label": "Brique géante", "desc": "Le test minimal",
     "width": 4},
]

POST_ROUTES = ("/api/generate", "/api/import")
GET_API_ROUTES = ("/api/health", "/api/examples")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
LDR_SUFFIXES = {".ldr", ".mpd"}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    # 'unsafe-inline' requis : l'interface embarque son <style>/<script>.
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'"
    ),
}

_CONTENT_TYPES = {
    ".ldr": "text/plain; charset=utf-8",
    ".mpd": "text/plain; charset=utf-8",
    ".dat": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}


# --------------------------------------------------------------------------- #
# Utilitaires                                                                  #
# --------------------------------------------------------------------------- #

def _json_response(handler, obj, status=200, extra_headers=None):
    data = json.dumps(obj, ensure_ascii=False).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    for key, value in (extra_headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(data)


def _llm_configured() -> bool:
    return bool(os.environ.get("DEEPSEEK_API_KEY")
                or os.environ.get("OPENAI_API_KEY"))


def _has_leocad() -> bool:
    """LeoCAD disponible ? Teste org.leocad.LeoCAD via `flatpak info` (timeout)."""
    if shutil.which("flatpak") is None:
        return False
    try:
        proc = subprocess.run(
            ["flatpak", "info", LEOCAD_FLATPAK_ID],
            capture_output=True, timeout=LEOCAD_TIMEOUT_S, check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0


def _loopback_host(host: str) -> bool:
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


def check_bind_security(host: str, token: str | None,
                        allow_insecure: bool) -> None:
    """Lève ValueError si une écoute non-loopback n'est pas protégée."""
    if _loopback_host(host) or token:
        return
    if allow_insecure:
        log.warning(
            "ATTENTION : écoute sur %s SANS LEGOCAD_API_TOKEN "
            "(LEGOCAD_ALLOW_INSECURE_BIND=1). À réserver à une publication "
            "loopback.", host)
        return
    raise ValueError(
        "LEGOCAD_API_TOKEN est requis au démarrage quand --host n'est pas "
        "une adresse loopback (127.0.0.1, ::1, localhost). Définis le jeton "
        "ou accuse explicitement LEGOCAD_ALLOW_INSECURE_BIND=1."
    )


def _rate_from_env() -> tuple[int, float]:
    """LEGOCAD_RATE_LIMIT="N/secondes" (défaut 30/60) pour les POST."""
    raw = os.environ.get("LEGOCAD_RATE_LIMIT", "30/60")
    try:
        count, window = raw.split("/", 1)
        return max(1, int(count)), max(1.0, float(window))
    except ValueError:
        return 30, 60.0


class SlidingWindowRateLimiter:
    """Fenêtre glissante par clé (IP) : N requêtes acceptées par période."""

    def __init__(self, max_requests: int, window_s: float, clock=time.monotonic):
        self.max_requests = max(1, int(max_requests))
        self.window_s = float(window_s)
        self._clock = clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, float]:
        """Retourne (autorisé, retry_after_secondes)."""
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window_s:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry = self.window_s - (now - hits[0])
                return False, max(0.05, retry)
            hits.append(now)
            if len(self._hits) > 4096:
                self._purge(now)
            return True, 0.0

    def _purge(self, now: float) -> None:
        expired = [k for k, v in self._hits.items()
                   if not v or now - v[-1] >= self.window_s]
        for key in expired:
            del self._hits[key]


def _auth_candidates(headers) -> list[str]:
    """Jetons présentés (Authorization: Bearer ou X-API-Key), stricts."""
    auth = headers.get_all("Authorization") or []
    keys = headers.get_all("X-API-Key") or []
    if len(auth) > 1 or len(keys) > 1:
        raise ValueError("en-têtes d'authentification multiples")
    candidates: list[str] = []
    if auth:
        scheme, _, value = auth[0].partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            raise ValueError("Authorization attendue au format 'Bearer <jeton>'")
        candidates.append(value.strip())
    for key in keys:
        if key.strip():
            candidates.append(key.strip())
    return candidates


def _token_ok(provided: str, expected: str) -> bool:
    return hmac.compare_digest(provided.encode("utf-8"),
                               expected.encode("utf-8"))


def _strict_bool(payload: dict, key: str, default: bool) -> bool:
    value = payload.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} doit être un booléen (true/false)")
    return value


def _opt(payload: dict, key: str, default):
    """Valeur d'option : absent ou null → défaut, sinon valeur brute."""
    value = payload.get(key, default)
    return default if value is None else value


def _unique_job(base: str) -> str:
    """Nom de job unique : slug validé + suffixe uuid (imprévisible)."""
    slug = slugify_name(base, "modele")
    # 23 + 1 + 16 = 40 caractères max (limite de safe_name).
    slug = slug[:23].rstrip("_-") or "modele"
    for _ in range(8):
        job = safe_name(f"{slug}-{uuid.uuid4().hex[:JOB_SUFFIX_LEN]}")
        if not (OUT / job).exists() \
                and not (MODELS_DIR / f"{job}.ldr").exists():
            return job
    raise RuntimeError("impossible d'allouer un identifiant de job unique")


def _image_magic(blob: bytes) -> str | None:
    """Type d'image détecté par magic bytes (suffixe canonique)."""
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if blob.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return ".webp"
    return None


def _suffix_matches_magic(suffix: str, magic: str) -> bool:
    if magic == ".jpg":
        return suffix in (".jpg", ".jpeg")
    return suffix == magic


_LDRAW_LINE_RE = re.compile(r"^[0-5](?:\s|$)")


def _looks_like_ldraw(blob: bytes) -> bool:
    """Contenu texte LDraw : UTF-8, sans NUL, lignes de type 0 à 5."""
    if b"\x00" in blob:
        return False
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    return all(_LDRAW_LINE_RE.match(line) for line in lines)


_SCRUB_MAX_STRING = 300
_SCRUB_MAX_ITEMS = 16
_SCRUB_MAX_KEYS = 32
_SCRUB_MAX_DEPTH = 6


def _scrub_details(value, secrets: list[str], *, _depth: int = 0):
    """Copie JSON bornée d'un détail d'échec (corps 422).

    Chaque chaîne est débarrassée des secrets (remplacés par ``***``) puis
    tronquée ; listes/dicts bornés en nombre d(items/clés) et en profondeur.
    Aucune donnée brute (prompt, clé, traceback) ne doit en ressortir.
    """
    if _depth >= _SCRUB_MAX_DEPTH:
        return None
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "***")
        return value[:_SCRUB_MAX_STRING]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        return [_scrub_details(item, secrets, _depth=_depth + 1)
                for item in value[:_SCRUB_MAX_ITEMS]]
    if isinstance(value, dict):
        return {
            str(key)[:64]: _scrub_details(item, secrets, _depth=_depth + 1)
            for key, item in list(value.items())[:_SCRUB_MAX_KEYS]
        }
    return str(value)[:_SCRUB_MAX_STRING]


# --------------------------------------------------------------------------- #
# Génération (contrat de generate(payload) inchangé)                           #
# --------------------------------------------------------------------------- #

def _source_from_meta(meta: dict, *, use_llm: bool,
                      llm_allowed: bool) -> dict:
    """Propage mode/warning/error du méta texte→volume pour l'UI.

    Tout mode autre que « llm » est dégradé : l'UI doit l'afficher. Le prompt
    brut n'est jamais renvoyé dans ``source``.
    """
    mode = str(meta.get("mode") or "texte")
    source = {"mode": mode}
    if meta.get("rounds"):
        source["rounds"] = int(meta["rounds"])
    if meta.get("error"):
        source["error"] = str(meta["error"])[:300]
    if meta.get("warning"):
        source["warning"] = str(meta["warning"])[:300]
    if mode != "llm" and "warning" not in source:
        if not llm_allowed:
            source["warning"] = ("Mode texte par IA désactivé (llm=false) : "
                                 "forme choisie par mots-clés.")
        elif not use_llm:
            source["warning"] = (
                "Mode dégradé : aucune clé LLM configurée "
                "(DEEPSEEK_API_KEY/OPENAI_API_KEY) — forme choisie par "
                "mots-clés.")
        else:
            source["warning"] = f"Mode dégradé : {mode}."
    return source


def generate(payload: dict) -> dict:
    """Point d'entrée unique : payload dict → résultat dict (contrat inchangé).

    Valide strictement les options via ``config.GenerateOptions`` puis délègue
    au pipeline ``tools/make_model.py``.
    """
    if not isinstance(payload, dict):
        raise ValueError("payload JSON objet attendu")

    # --- texte / forme / chemins internes ----------------------------------
    prompt = payload.get("prompt")
    if prompt is not None and not isinstance(prompt, str):
        raise ValueError("prompt doit être une chaîne de caractères")
    prompt = (prompt or "").strip()
    if len(prompt) > config.MAX_PROMPT_CHARS:
        raise ValueError(
            f"prompt trop long (max {config.MAX_PROMPT_CHARS} caractères)")

    shape = payload.get("shape")
    if shape is not None and not isinstance(shape, str):
        raise ValueError("shape doit être une chaîne")
    shape = (shape or "").strip()

    ldr_path = payload.get("ldr_path")      # usage interne (import)
    image_path = payload.get("image_path")  # usage interne (import)
    for key, value in (("ldr_path", ldr_path), ("image_path", image_path)):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{key} doit être une chaîne")

    if not prompt and not shape and not ldr_path and not image_path:
        raise ValueError("indique une forme, un texte ou un fichier")

    from legocad import shapes
    if shape and shape not in shapes.SHAPES:
        raise ValueError("forme inconnue")

    # --- options strictes ---------------------------------------------------
    video = _strict_bool(payload, "video", False)
    llm = _strict_bool(payload, "llm", True)
    native = _strict_bool(payload, "native", False)
    no_tiles = _strict_bool(payload, "no_tiles", False)
    no_notice = _strict_bool(payload, "no_notice", False)
    stack = _strict_bool(payload, "stack", False)

    raw_name = payload.get("name")
    if raw_name is not None and not isinstance(raw_name, str):
        raise ValueError("name doit être une chaîne")
    base = (raw_name or (prompt[:30] if prompt else "")
            or shape or Path(str(ldr_path or image_path or "")).stem
            or "modele")
    job = _unique_job(base)

    # GenerateOptions valide width (entier 1..96), parts_per_step,
    # max_components, studs et refuse les booléens à la place d'entiers.
    opts = GenerateOptions(
        shape=shape or None,
        ldr=str(ldr_path) if ldr_path else None,
        image=str(image_path) if image_path else None,
        name=job,
        width=payload.get("width"),
        parts_per_step=_opt(payload, "parts_per_step", 12),
        max_components=_opt(payload, "max_components", 1),
        studs=_opt(payload, "studs", 0.0),
        no_tiles=no_tiles,
        stack=stack,
        no_render=bool(os.environ.get("LEGOCAD_NO_RENDER")),
        no_notice=no_notice,
        video=video,
        json=True,
        ldr_native=native,
    )

    from legocad import make_model
    from legocad import text_to_voxel

    # --- import LDraw / image (chemins serveur, jamais client) --------------
    if opts.ldr:
        source = {"mode": "ldr-native" if native else "ldr",
                  "file": Path(opts.ldr).name}
        result = make_model.run(opts, generation_meta=source)
        result["source"] = source
        return _with_files(result, job)
    if opts.image:
        source = {"mode": "image", "file": Path(opts.image).name}
        result = make_model.run(opts, generation_meta=source)
        result["source"] = source
        return _with_files(result, job)

    # --- texte → volume ------------------------------------------------------
    source = {"mode": "shape", "shape": shape}
    strategy = _opt(payload, "strategy", "legacy")
    if not isinstance(strategy, str) or strategy not in {"legacy", "hybrid"}:
        raise ValueError("strategy doit être 'legacy' ou 'hybrid'")
    if strategy == "hybrid" and not prompt:
        # Pas de repli silencieux vers le mode legacy : l'hybride est piloté
        # par le prompt (brief -> candidats -> critique).
        raise ValueError("strategy 'hybrid' requiert un prompt texte")
    if strategy == "hybrid":
        from legocad.generation import GenerationConfig
        from legocad.generation_cli import build_from_prompt

        # GenerationConfig valide candidates/max_rounds/temperature/seed/
        # max_tokens/timeout/max_width AVANT toute création de répertoire de
        # job. ``opts.width`` (déjà validé 1..96 par GenerateOptions) devient
        # la borne ``max_width`` conjunctive avec celle éventuelle du prompt.
        generation_config = GenerationConfig(
            candidates=_opt(payload, "candidates", 1),
            use_llm=llm and _llm_configured(),
            include_templates=not _strict_bool(payload, "no_template", False),
            max_rounds=_opt(payload, "max_rounds", 2),
            temperature=_opt(payload, "temperature", 0.4),
            seed=_opt(payload, "seed", 0),
            max_tokens=_opt(payload, "max_tokens", 1800),
            timeout=_opt(payload, "timeout", 60.0),
            max_width=opts.width,
            name=job,
        )
        job_dir = OUT / job
        job_dir.mkdir(parents=True, exist_ok=True)
        opts = replace(opts, vox=str(job_dir / f"{job}.vox.json"), shape=None)
        result = build_from_prompt(prompt, opts, generation_config)
        if not result.get("ok"):
            # Échec sans meilleur candidat : le handler mappe en 422 avec un
            # corps assaini (erreur générique, détails sans secret ni prompt).
            return result
        hybrid_source = result.setdefault("source", {})
        if llm and not _llm_configured():
            # Note ajoutée SANS écraser les warnings de génération existants.
            note = ("Aucune clé LLM configurée : génération par gabarits "
                    "hors ligne.")
            existing = hybrid_source.get("warning")
            hybrid_source["warning"] = (f"{note} {existing}"
                                        if existing else note)
        return _with_files(result, job)

    if prompt:
        use_llm = llm and _llm_configured()
        grid, meta = text_to_voxel.generate(prompt, use_llm=use_llm,
                                            name=job, verbose=False)
        source = _source_from_meta(meta, use_llm=use_llm, llm_allowed=llm)
        generation_meta = {**meta, "prompt": prompt}
        job_dir = OUT / job
        job_dir.mkdir(parents=True, exist_ok=True)
        vox = job_dir / f"{job}.vox.json"
        grid.save(vox)
        opts = replace(opts, vox=str(vox), shape=None)
    else:
        generation_meta = source

    result = make_model.run(opts, generation_meta=generation_meta)
    result["source"] = source
    return _with_files(result, job)


def _with_files(result: dict, job: str) -> dict:
    directory = Path(result["ldr"]).parent

    def url(filename: str) -> str | None:
        return (f"/out/web/{job}/{filename}"
                if (directory / filename).is_file() else None)

    result["files"] = {
        "ldr": url(Path(result["ldr"]).name),
        "preview": (url(Path(result["preview"]).name)
                    if result.get("preview") else None),
        "notice": url("notice.html") if result.get("notice") else None,
        "csv": url(f"{job}.bom.csv"),
        "xml": url(f"{job}.wanted_list.xml"),
        "json": url(f"{job}.bom.json"),
        "vox": url(f"{job}.vox.json"),
        "report": url("report.json"),
        "provenance": url("source.json"),
    }
    result["job"] = job
    return result


def import_file(payload: dict) -> dict:
    """Fichier .ldr/.mpd ou image envoyé par le navigateur (base64)."""
    if not isinstance(payload, dict):
        raise ValueError("payload JSON objet attendu")

    kind = payload.get("kind")
    if kind is not None and not isinstance(kind, str):
        raise ValueError("kind doit être une chaîne")
    kind = (kind or "").lower()

    filename = payload.get("filename")
    if filename is not None and not isinstance(filename, str):
        raise ValueError("filename doit être une chaîne")
    # Jamais de chemin client : on ne garde que le nom de fichier.
    filename = Path(str(filename or "upload")).name
    suffix = Path(filename).suffix.lower()

    raw = payload.get("data")
    if not isinstance(raw, str) or not raw:
        raise ValueError("data base64 manquant")
    if "," in raw and raw.startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        blob = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("fichier illisible (base64)") from exc
    if not blob:
        raise ValueError("fichier vide")
    if len(blob) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"fichier trop gros (max {MAX_UPLOAD_BYTES // (1024 * 1024)} Mo "
            "décodés)")

    # --- validation du contenu (magic bytes / texte LDraw) -------------------
    if kind == "ldr" or (not kind and suffix in LDR_SUFFIXES):
        kind = "ldr"
        if suffix not in LDR_SUFFIXES:
            raise ValueError("format attendu : .ldr ou .mpd")
        if not _looks_like_ldraw(blob):
            raise ValueError(
                "contenu LDraw invalide (texte UTF-8 attendu, lignes de "
                "type 0 à 5)")
    elif kind == "image" or (not kind and suffix in IMAGE_SUFFIXES):
        kind = "image"
        if suffix not in IMAGE_SUFFIXES:
            raise ValueError("image attendue : png, jpg, webp")
        magic = _image_magic(blob)
        if magic is None:
            raise ValueError(
                "magic bytes image invalides (png, jpg ou webp attendu)")
        if not _suffix_matches_magic(suffix, magic):
            raise ValueError(
                "l'extension et le contenu de l'image ne correspondent pas")
    else:
        raise ValueError("kind inconnu : 'ldr' ou 'image'")

    video = _strict_bool(payload, "video", False)
    native = _strict_bool(payload, "native", False)
    no_tiles = _strict_bool(payload, "no_tiles", False)
    no_notice = _strict_bool(payload, "no_notice", False)

    raw_name = payload.get("name")
    if raw_name is not None and not isinstance(raw_name, str):
        raise ValueError("name doit être une chaîne")

    UPLOADS.mkdir(parents=True, exist_ok=True)
    path = UPLOADS / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(blob)
    try:
        data = {
            "name": slugify_name(raw_name or Path(filename).stem, "modele"),
            "video": video,
            "native": native,
            "no_tiles": no_tiles,
            "no_notice": no_notice,
        }
        data["ldr_path" if kind == "ldr" else "image_path"] = str(path)
        return generate(data)
    finally:
        path.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# Serveur HTTP                                                                 #
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    server_version = f"legoCAD/{config.VERSION}"
    sys_version = ""
    timeout = SOCKET_TIMEOUT_S     # timeout socket (lecture/écriture)
    # HTTP/1.0 : une requête par connexion (pas de keep-alive à protéger).
    protocol_version = "HTTP/1.0"

    def version_string(self):
        return self.server_version

    def log_message(self, fmt, *args):
        # Journal minimal : IP + ligne de requête + code. Jamais le corps,
        # jamais les en-têtes (prompt et jeton n'y apparaissent pas).
        sys.stderr.write("%s - %s\n" % (self.client_address[0], fmt % args))

    def end_headers(self):
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        super().end_headers()

    # -- helpers ------------------------------------------------------------

    def _api_error(self, status: int, message: str, rid: str,
                   extra_headers=None):
        payload = {"ok": False, "error": message, "request_id": rid}
        headers = {"X-Request-Id": rid}
        headers.update(extra_headers or {})
        return _json_response(self, payload, status, headers)

    def _secrets(self) -> list[str]:
        values = [getattr(self.server, "api_token", None),
                  os.environ.get("DEEPSEEK_API_KEY"),
                  os.environ.get("OPENAI_API_KEY")]
        return [str(v) for v in values if v]

    def _safe_message(self, exc: Exception) -> str:
        """Message d'erreur 400 sans secret, borné."""
        message = str(exc) or "requête invalide"
        for secret in self._secrets():
            if secret in message:
                message = message.replace(secret, "***")
        return message[:300]

    def _safe_unprocessable(self, result: dict, payload, rid: str) -> dict:
        """Corps 422 sûr (échec de génération, ex. aucun candidat valide).

        L'erreur reste générique et bornée ; les détails (``status``,
        ``source``, ``generation``) sont recopiés via ``_scrub_details`` :
        secrets et prompt remplacés par ``***``, chaînes et conteneurs bornés.
        """
        secrets = self._secrets()
        if isinstance(payload, dict):
            prompt = payload.get("prompt")
            if isinstance(prompt, str) and prompt:
                secrets.append(prompt)
        error = _scrub_details(
            str(result.get("error") or "génération impossible"), secrets)
        response = {"ok": False, "error": error, "request_id": rid}
        for key in ("status", "source", "generation"):
            if key in result:
                response[key] = _scrub_details(result[key], secrets)
        return response

    def _log_internal_error(self, rid: str, route: str, payload,
                            exc: Exception) -> None:
        """Log détaillé côté serveur, sans prompt ni secret."""
        details = "".join(traceback.format_exception(
            type(exc), exc, exc.__traceback__))
        secrets = list(self._secrets())
        if isinstance(payload, dict):
            prompt = payload.get("prompt")
            if isinstance(prompt, str) and prompt:
                secrets.append(prompt)
        for secret in secrets:
            if secret:
                details = details.replace(secret, "***")
        log.error("[%s] %s %s -> %s\n%s", rid, self.client_address[0], route,
                  type(exc).__name__, details[-4000:])

    def _serve_inside(self, root: Path, rel: str, rid: str):
        """Sert root/rel en vérifiant resolve() + relative_to() (anti-traversal)."""
        try:
            target = (root / rel).resolve()
            target.relative_to(root.resolve())
        except (ValueError, OSError):
            return self._api_error(403, "chemin interdit", rid)
        return self._send_file(target, rid)

    def _send_file(self, path: Path, rid: str = ""):
        """Fichier servi en streaming (par blocs de 64 Kio)."""
        if not path.is_file():
            return self._api_error(404, "fichier introuvable", rid)
        try:
            size = path.stat().st_size
        except OSError:
            return self._api_error(404, "fichier introuvable", rid)
        ctype = _CONTENT_TYPES.get(path.suffix.lower()) \
            or mimetypes.guess_type(str(path))[0] \
            or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "private, max-age=300")
        self.end_headers()
        try:
            with path.open("rb") as stream:
                shutil.copyfileobj(stream, self.wfile, STREAM_CHUNK)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass  # client parti pendant le streaming
        except OSError as exc:
            log.warning("lecture interrompu pour %s : %s",
                        path.name, type(exc).__name__)

    # -- GET ------------------------------------------------------------------

    def do_GET(self):
        rid = uuid.uuid4().hex[:12]
        try:
            self._route_get(rid)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as exc:  # filet de sécurité
            self._log_internal_error(rid, urlparse(self.path).path, {}, exc)
            try:
                self._api_error(500, "erreur interne du serveur", rid)
            except Exception:
                pass

    def _route_get(self, rid: str):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            return self._send_file(WEB / "index.html", rid)
        if path == "/gallery":
            self.send_response(301)
            self.send_header("Location", "/gallery/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/gallery/":
            return self._send_file(OUT / "gallery" / "index.html", rid)
        if path.startswith("/gallery/"):
            return self._serve_inside(OUT / "gallery",
                                      path[len("/gallery/"):], rid)
        if path == "/api/health":
            return _json_response(self, {
                "ok": True,
                "leocad": _has_leocad(),
                "llm": _llm_configured(),
                "auth_required": bool(getattr(self.server, "api_token", None)),
                "version": config.VERSION,
            }, extra_headers={"X-Request-Id": rid})
        if path == "/api/examples":
            return _json_response(self, {"examples": EXAMPLES},
                                  extra_headers={"X-Request-Id": rid})
        if path in POST_ROUTES:
            return self._api_error(405, "méthode non autorisée", rid,
                                   {"Allow": "POST"})
        if path.startswith("/out/web/"):
            return self._serve_inside(OUT, path[len("/out/web/"):], rid)
        if path.startswith("/static/"):
            return self._serve_inside(WEB, path[len("/static/"):], rid)
        return self._api_error(404, "introuvable", rid)

    # -- POST -----------------------------------------------------------------

    def do_POST(self):
        rid = uuid.uuid4().hex[:12]
        try:
            self._route_post(rid)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as exc:  # filet de sécurité
            self._log_internal_error(rid, urlparse(self.path).path, {}, exc)
            try:
                self._api_error(500, "erreur interne du serveur", rid)
            except Exception:
                pass

    def _route_post(self, rid: str):
        route = urlparse(self.path).path
        if route in GET_API_ROUTES or route in ("/", "/index.html"):
            return self._api_error(405, "méthode non autorisée", rid,
                                   {"Allow": "GET"})
        if route not in POST_ROUTES:
            return self._api_error(404, "introuvable", rid)

        # --- en-têtes stricts (anti-smuggling) ------------------------------
        if self.headers.get_all("Transfer-Encoding"):
            self.close_connection = True
            return self._api_error(400, "Transfer-Encoding non supporté", rid)
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1:
            self.close_connection = True
            return self._api_error(
                400, "Content-Length requis (une seule valeur)", rid)
        try:
            length = int(lengths[0].strip())
        except ValueError:
            self.close_connection = True
            return self._api_error(400, "Content-Length invalide", rid)
        limit = MAX_IMPORT_BODY if route == "/api/import" else MAX_GENERATE_BODY
        if length <= 0:
            self.close_connection = True
            return self._api_error(400, "corps de requête vide", rid)
        if length > limit:
            self.close_connection = True
            return self._api_error(
                413, f"corps trop gros (max {limit} octets)", rid)
        ctype = (self.headers.get("Content-Type") or "")
        if ctype.split(";", 1)[0].strip().lower() != "application/json":
            self.close_connection = True
            return self._api_error(
                400, "Content-Type 'application/json' requis", rid)

        # --- rate limiting glissant par IP -----------------------------------
        allowed, retry_after = self.server.rate_limiter.allow(
            self.client_address[0])
        if not allowed:
            return self._api_error(
                429, "trop de requêtes, réessaie plus tard", rid,
                {"Retry-After": str(max(1, int(retry_after + 0.999)))})

        # --- authentification (si un jeton est configuré) --------------------
        token = getattr(self.server, "api_token", None)
        if token:
            try:
                candidates = _auth_candidates(self.headers)
            except ValueError as exc:
                self.close_connection = True
                return self._api_error(401, str(exc), rid,
                                       {"WWW-Authenticate": "Bearer"})
            if not any(_token_ok(c, token) for c in candidates):
                self.close_connection = True
                return self._api_error(
                    401, "jeton manquant ou invalide", rid,
                    {"WWW-Authenticate": "Bearer"})

        # --- corps ------------------------------------------------------------
        try:
            body = self.rfile.read(length)
        except (socket.timeout, OSError):
            self.close_connection = True
            return self._api_error(400, "lecture du corps impossible", rid)
        if len(body) != length:
            self.close_connection = True
            return self._api_error(400, "corps tronqué", rid)
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError("objet JSON attendu")
        except (ValueError, json.JSONDecodeError) as exc:
            return self._api_error(400, f"JSON invalide : {exc}"[:200], rid)

        if route == "/api/generate":
            # jamais de chemin arbitraire fourni par le client
            payload.pop("ldr_path", None)
            payload.pop("image_path", None)

        # --- dispatch (une génération à la fois) ------------------------------
        if not LOCK.acquire(blocking=False):
            return self._api_error(
                429,
                "une génération est déjà en cours, réessaie dans "
                "quelques secondes", rid, {"Retry-After": "5"})
        try:
            if route == "/api/import":
                result = import_file(payload)
            else:
                result = generate(payload)
            response = {"ok": True, **result}
            status = 200 if response.get("ok") else 422
            if status == 422:
                response = self._safe_unprocessable(result, payload, rid)
            return _json_response(self, response, status,
                                  extra_headers={"X-Request-Id": rid})
        except ValueError as exc:
            # erreur de validation métier : 400, message sans secret
            return self._api_error(400, self._safe_message(exc), rid)
        except Exception as exc:
            self._log_internal_error(rid, route, payload, exc)
            return self._api_error(500, "erreur interne du serveur", rid)
        finally:
            LOCK.release()


class LegoCADServer(ThreadingHTTPServer):
    """Serveur HTTP portant le jeton API et le rate limiter partagés."""

    daemon_threads = True

    def __init__(self, server_address, handler_class=Handler, *,
                 token: str | None = None, rate_limiter=None):
        self.api_token = token
        self.rate_limiter = rate_limiter \
            or SlidingWindowRateLimiter(*_rate_from_env())
        super().__init__(server_address, handler_class)

    def handle_error(self, request, client_address):
        # Erreurs hors do_* (timeout socket, client parti) : log concis.
        exc = sys.exc_info()[1]
        name = type(exc).__name__ if exc is not None else "Error"
        log.warning("connexion %s interrompue (%s)", client_address[0], name)


def create_server(host: str, port: int, *, token: str | None = None,
                  rate_limit: tuple[int, float] | None = None) -> LegoCADServer:
    """Fabrique le serveur HTTP (utilisée par main() et les tests)."""
    limiter = SlidingWindowRateLimiter(*(rate_limit or _rate_from_env()))
    return LegoCADServer((host, port), Handler, token=token,
                         rate_limiter=limiter)


def main() -> int:
    ap = argparse.ArgumentParser(description="serveur web legoCAD (durci)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("LEGOCAD_API_TOKEN") or None
    allow_insecure = bool(os.environ.get("LEGOCAD_ALLOW_INSECURE_BIND"))
    try:
        check_bind_security(args.host, token, allow_insecure)
    except ValueError as exc:
        ap.error(str(exc))

    OUT.mkdir(parents=True, exist_ok=True)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    httpd = create_server(args.host, args.port, token=token)
    print(f"legoCAD {config.VERSION} sur http://{args.host}:{args.port}  "
          f"(LeoCAD: {'oui' if _has_leocad() else 'non'}, "
          f"auth: {'requise' if token else 'ouverte'})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
