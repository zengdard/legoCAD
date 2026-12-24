# Serveur Web legoCAD

```bash
python3 web/server.py --host 127.0.0.1 --port 8000
# http://127.0.0.1:8000
```

## Génération

- formes procédurales sans réseau ;
- texte → **DSL JSON de volume**, validée puis interprétée sans exécuter de
  code Python ; sans clé LLM, repli heuristique explicitement signalé ;
- import `.ldr/.mpd` ou image avec validation du contenu ;
- livrables `.ldr`, SVG/PNG, notice HTML, BOM CSV/JSON, wanted list BrickLink,
  rapport et manifeste de provenance.

## API

| Route | Méthode | Corps |
|---|---|---|
| `/api/health` | GET | — |
| `/api/examples` | GET | — |
| `/api/generate` | POST | `{"shape":"house","name":"maison","width":16}`, `{"prompt":"une fusée rouge"}` ou `{"prompt":"une fusée","strategy":"hybrid","candidates":2}` |
| `/api/import` | POST | `{"filename":"m.ldr","data":"<base64>","kind":"ldr"}` |

Options validées : `width` 1..96, `parts_per_step` 1..100,
`max_components` 1..6, `studs` 0..1, booléens stricts et prompt ≤ 4000
caractères. Les réponses d'erreur utilisent 400/401/403/404/405/413/422/429 ;
une erreur 500 est générique et porte un `request_id`.

### Mode hybride (`strategy="hybrid"`)

Sur `POST /api/generate` avec un `prompt`, `strategy` vaut `"legacy"`
(défaut : texte → volume via `text_to_voxel`) ou `"hybrid"` (brief →
candidats gabarits et/ou LLM → critique → meilleur candidat, via
`generation_cli.build_from_prompt`). L'hybride **requiert un prompt** :
`strategy="hybrid"` sans prompt est refusé (400), sans repli silencieux.

Options hybrides, validées par `GenerationConfig` (400 si invalides) :
`candidates` 1..4, `max_rounds` 1..4, `temperature` 0..2, `seed`
0..4294967295, `max_tokens` 1..8192, `timeout` > 0 et `no_template`
(booléen strict). L'option `width` (1..96) est transmise comme `max_width` :
borne **conjunctive** avec celle éventuelle du prompt (la plus stricte
gagne, jamais un élargissement silencieux). Avec `llm=false`, les candidats
LLM sont explicitement désactivés. Sans clé LLM (`DEEPSEEK_API_KEY`/
`OPENAI_API_KEY`), la génération reste hors ligne (gabarits) et une note
l'indique dans `source.warning`, sans écraser les warnings de génération ;
`no_template=true` sans LLM possible est refusé (400). En mode legacy, ces
options sont ignorées (compatibilité).

Réponses hybrides : succès 200 avec `source` (`mode` `"hybrid"`/`"template"`,
`status`, `warning`, `warnings`), `generation` (candidats, `best_id`,
`selection_reason`, usage tokens — le prompt n'y apparaît que sous forme de
`prompt_sha256`) et `files.provenance` (`source.json`). Échec sans candidat
valide : **422** avec `error` générique, `request_id` et détails `generation`
scrubés (secrets et prompt remplacés par `***`, chaînes et conteneurs bornés).

`score.checks[].ok` vaut `true`, `false` ou `null` (non mesuré). Les modes
dégradés sont dans `source.warning`. Les liens `files` ne sont retournés que
si le fichier existe réellement.

## Authentification et fichiers

- En loopback, `LEGOCAD_API_TOKEN` est optionnel pour un usage local.
- Sur toute adresse non-loopback, le jeton est requis au démarrage. Ne pas
  utiliser `LEGOCAD_ALLOW_INSECURE_BIND` hors d'un test isolé.
- Quand le jeton est configuré, tout POST exige `Authorization: Bearer <token>`
  ou `X-API-Key`, comparé avec `hmac.compare_digest`.
- L'interface possède un champ mot de passe ; le jeton reste en mémoire et
  n'est jamais écrit dans le HTML.
- Les GET de fichiers utilisent des URL de capability avec 64 bits aléatoires
  et `Cache-Control: private`. Ce n'est pas un substitut à une authentification
  pour des modèles confidentiels : au proxy, protéger aussi `/out/` et
  `/gallery/`.

```bash
curl -X POST http://127.0.0.1:8000/api/generate \
  -H "Authorization: Bearer $LEGOCAD_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"shape":"house","name":"maison"}'
```

## Limites

| Limite | Valeur |
|---|---|
| Corps generate / import | 64 Kio / 5 Mio |
| Fichier décodé | 3 Mio |
| Volume | 60 000 voxels, 96 par côté |
| Rate limit POST | 30 requêtes / 60 s et par IP |
| Générations simultanées | 1 |
| Timeout socket | 30 s |

Derrière un proxy, le rate limiting par IP directe est global au proxy. Ajoutez
donc aussi une limite au proxy ; ne faites pas confiance à `X-Forwarded-For`
sans configuration explicite.

## Docker

```bash
cp .env.example .env
# Renseigner au minimum LEGOCAD_API_TOKEN dans .env.
docker compose up --build
# http://127.0.0.1:8000
```

Le jeton est requis par Compose, l'image utilise un utilisateur non-root et le
rootfs est en lecture seule avec `cap_drop: ALL`, `no-new-privileges`, `tmpfs`
et limites CPU/mémoire. Seuls `out/` et `models/` sont inscriptibles. L'accès
HTTPS sortant reste nécessaire pour le LLM optionnel.

Sous Podman rootless, utiliser l'override :

```bash
podman compose -f docker-compose.yml -f docker-compose.podman.yml up --build
```

Ajuster `LEGOCAD_UID`/`LEGOCAD_GID` pour les bind mounts. Ne jamais monter de
secrets ou la bibliothèque LDraw en écriture.

## Tests

```bash
uv sync --frozen --all-extras
uv run pytest tests/test_web.py -q
```

Les tests démarrent de vrais serveurs loopback : authentification, validation,
rate limiting, en-têtes HTTP stricts, traversal, streaming et imports. Le
chemin `strategy="hybrid"` est couvert avec `build_from_prompt` mocké (aucun
appel LLM) : transmission des options, provenance, 422 assaini, options
invalides et compatibilité legacy ; la syntaxe du script inline de
`index.html` est vérifiée par `node --check` quand node est disponible.
