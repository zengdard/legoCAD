# Adaptateur legoCAD → BrickAgent / BrickBench

Cet adaptateur évalue des sets **générés hors ligne par legoCAD** avec le
validateur physique amont de BrickBench, split **Model / Valid**. Il ne simule
ni le VQA ni l'ELO et ne produit pas un classement officiel.

## Périmètre et références épinglées

| Élément | Référence |
| --- | --- |
| BrickAgent | `b3df55e36c669b22ef089b13db1ee841907d09b3` |
| BrickNet | `23ddd7b1b8759d4c0b20b2a920beef4f8129f82d` |
| `benchmark/model/tasks.json` | SHA-256 `137dddc6147c9e16adac1e81211fbda9a897b3813403b1375fd5086a8150f347` |
| Suite Model | 100 prompts, 1 719 questions, 400 pièces maximum |
| Oracle | `scripts/verify.py <workspace> --split model` |

Le commit BrickAgent, le hash des tâches et, lorsqu'il est présent, le commit
du clone sibling BrickNet sont vérifiés avant le run. Le manifeste schéma 3
enregistre aussi les états dirty, le commit du clone sibling observé, le hash de
`verify.py`, les versions des paquets et, dans le runner actuel, les SHA-256 de
55 fichiers Python/JSON du package legoCAD (hors caches), y compris les modules
de stabilité, qualité, pentes et formes. Les artefacts anciens conservent leur
nombre initial de sources. `bricknet_commit_documented` reste la référence
attendue ; si aucun sibling n'est disponible, `bricknet_commit_observed` vaut `null` et le
checkout doit être vérifié manuellement. Le commit legoCAD n'est déduit que si
le package importé appartient bien à ce clone, jamais d'un répertoire courant
sans rapport.

**Model/Valid mesure la validité physique, pas l'alignement sémantique au
prompt.** Les 1 719 questions appartiennent au protocole VQA, qui n'est pas
exécuté ici. Pour ce split, `verify.py` exige `build.py` et `model.mpd`, 1 à
400 pièces feuilles, `collision.TAU == 1.0` et le `brickagent.check` amont
(collisions, connexions et stabilité). La reproduction géométrique/octet par
octet du MPD et le nombre de composants sont **enregistrés**, mais ne constituent
pas des conditions de validité supplémentaires dans ce script. Le gate de
génération legoCAD peut séparément imposer `max_components` et bloquer la
livraison sans modifier le verdict amont. L'adaptateur schéma 3 ajoute son
propre gate d'intégrité : hashes et nombre de pièces
identiques à `conversion.json`, reproduction géométrique **et** octet par octet
requises, rapport schéma-validé. Tout écart devient `verification_status=error`,
jamais un verdict valide ou invalide compté dans les taux.

## Installation isolée

BrickAgent et BrickNet sont des dépendances optionnelles, non installées par le
projet legoCAD. Prévoir environ 1 Go pour les colliders extraits, en plus de
l'environnement Python. Les commandes suivantes utilisent `uv`, mais un venv et
`pip` conviennent également.

```bash
cd /chemin/vers/legoCAD
WORK=$(mktemp -d /tmp/legocad-brickbench.XXXXXX)

git clone https://github.com/kulits/BrickAgent.git "$WORK/BrickAgent"
git -C "$WORK/BrickAgent" checkout b3df55e36c669b22ef089b13db1ee841907d09b3
git clone https://github.com/kulits/BrickNet.git "$WORK/BrickNet"
git -C "$WORK/BrickNet" checkout 23ddd7b1b8759d4c0b20b2a920beef4f8129f82d

uv venv "$WORK/venv"
uv pip install --python "$WORK/venv/bin/python" \
  -e . -e "$WORK/BrickNet" -e "$WORK/BrickAgent" pytest

export BRICKNET_DATA="$WORK/data"
"$WORK/venv/bin/python" -m bricknet fetch-meshes

git -C "$WORK/BrickAgent" rev-parse HEAD
git -C "$WORK/BrickNet" rev-parse HEAD
sha256sum "$WORK/BrickAgent/benchmark/model/tasks.json"
```

`fetch-meshes` télécharge environ 191 Mio et extrait environ 989 Mio de
colliders convexes. Conserver `BRICKNET_DATA` dans tous les shells qui exécutent
la conversion ou `verify.py`. Après cette installation, le benchmark lui-même
ne nécessite ni réseau ni clé de LLM.

Ces dépôts tiers contiennent du code exécuté par Python. L'épinglage rend la
référence explicite ; ce n'est pas une sandbox de sécurité. Ne lancer que des
révisions dont on accepte l'exécution.

## Smoke test puis benchmark complet

Le répertoire de sortie ne doit **pas** exister : cela évite d'écraser un run.

```bash
# Six premiers prompts ; model-006 est le premier du split avec un gabarit
# hors ligne reconnu par la classification legoCAD actuelle.
BRICKNET_DATA="$WORK/data" "$WORK/venv/bin/legocad-brickbench" \
  --repo "$WORK/BrickAgent" \
  --out out/brickbench-smoke \
  --limit 6 --candidates 1 --seed 0 --timeout 120 --allow-aliases

# Les 100 prompts, trois variantes hors ligne lorsque le gabarit les permet.
BRICKNET_DATA="$WORK/data" "$WORK/venv/bin/legocad-brickbench" \
  --repo "$WORK/BrickAgent" \
  --out out/brickbench-model-valid \
  --candidates 3 --seed 0 --timeout 120 --allow-aliases
```

Depuis un clone sans installation du package, utiliser le module avec
`PYTHONPATH=src` :

```bash
PYTHONPATH=src BRICKNET_DATA="$WORK/data" "$WORK/venv/bin/python" \
  -m legocad.brickbench --repo "$WORK/BrickAgent" \
  --out out/brickbench-model-valid --candidates 3 --seed 0 \
  --timeout 120 --allow-aliases
```

Options principales :

| Option | Effet |
| --- | --- |
| `--limit N` | Ne sélectionne que les N premiers prompts, pour un smoke test |
| `--candidates N` | 1 à 4 variantes ; les graines sont `seed + i` |
| `--no-verify` | Conversion seule, sans oracle physique ; les taux de validité restent `null` |
| `--allow-aliases` | Autorise seulement les alias legoCAD approuvés à transformation identité |
| `--strict` | Code 1 si une tâche sélectionnée n'est pas valide ou n'est pas évaluée |
| `--expected-commit` | Change le commit BrickAgent attendu, donc crée une autre baseline |
| `--expected-tasks-sha256` | Change le hash des tâches attendu, donc crée une autre baseline |

`--max-pieces 400 --gate-max-pieces` sont transmis à chaque vraie CLI legoCAD
avec `--no-llm`. La borne reste conjunctive avec le prompt, mais devient ici un
gate dur : la sélection utilise `pieces_total` (extras SNOT compris), puis le
fichier final est recompté par lignes type 1. Un candidat hors budget n'est pas
livré en `degraded`. Avec verification active, `--physical-gate` mesure aussi ce
même fichier avec BrickAgent avant conversion ; `--no-verify` désactive ce gate
physique sans désactiver le budget. Le validateur amont reste le juge du verdict
Model/Valid. Les clés `DEEPSEEK_API_KEY`, `OPENAI_API_KEY` et `HF_TOKEN` sont
retirées de l'environnement des sous-processus.

Si aucun candidat valide n'est déjà dans le budget, une recherche opt-in essaie
de le respecter, du moins au plus destructeur. Elle est totalement ignorée sinon,
et sans `gate_max_pieces` elle ne s'exécute pas :

1. **Pavages sur la même grille** : `stack`, `no_tile_cap`,
   `stack_no_tile_cap`, `paving_no_tile_cap`.
2. **Régénération paramétrique** des seuls gabarits `house`, `castle` et
   `rocket`, aux échelles `0.90`, `0.85`, `0.75`, `0.70`, `0.65`. L'échelle
   réduit volontairement le modèle ; ce n'est pas présenté comme une conservation
   des cellules du parent. Les contraintes sont recalculées sur le nouveau modèle.
3. **Dernier recours, rééchantillonnage par zones majoritaires** aux facteurs
   `0.70`, `0.60`, `0.50`, `0.45`, `0.35`, `0.25`, avec rétention voxel ≥ 0,08
   et rétention couleur pondérée ≥ 0,80. Tout candidat retenu par cette phase
   reçoit `source_loss=true` et le statut `degraded`, avec les mesures et un
   avertissement « détails sémantiques non garantis ».

Seuls des parents valides avec conservation source explicitement mesurée à 1
peuvent alimenter cette recherche : une perte héritée ne peut donc pas être
« blanchie » en recompilant une grille déjà réduite. Hors rééchantillonnage, une
variante est acceptée seulement si elle est éligible, dans le budget, avec
`coverage=1`, `coverage_vs_source=1`, zéro gap, zéro cellule supprimée et zéro
perte de reprise ; une mesure absente ou booléenne est refusée, jamais convertie
en zéro. Les erreurs des essais sont conservées dans les warnings bornés. Une
variante dérivée d'un candidat LLM ne compte pas une seconde fois ses tokens.

La livraison rejoue les `BrickifyOptions` exactes du candidat évalué. Dans
`source.json`, `options` conserve les `GenerateOptions` demandées et le bloc
additif `brickify_options` enregistre la compilation réellement exécutée.

Le rapport `physical_gate` de `generation.json` expose `measured`,
`physical_measured`, `parts_measured`, `ok`, `status`
(`valid|invalid|error|not_measured`), `parts`, `collisions` et
`connected_components`. Les mesures non effectuées valent `null`, jamais zéro.
`ok` ne couvre que les gates demandés : un contrôle de budget seul n'est pas une
certification physique. En cas d'échec dur, le LDR reste disponible pour le
diagnostic mais le résultat passe à `ok=false` et le runner ne le livre pas.
Après ce recomptage, `taxonomy.pieces_total` et `taxonomy.budget_status` sont
alignés sur le LDR réellement livré, jamais sur le seul rapport interne.

## Conversion seule d'un `.ldr` existant

L'API publique peut convertir un `.ldr` **plat** sans lancer la génération :

```bash
PYTHONPATH=src BRICKNET_DATA="$WORK/data" "$WORK/venv/bin/python" - <<'PY'
from legocad.brickbench import export_workspace

report = export_workspace(
    "model.ldr", "out/workspace-model-001", "model-001", allow_aliases=True
)
print(report)
PY
```

Le workspace contient alors `build.py`, `model.mpd` et `conversion.json`.
Son répertoire doit être absent ou **complètement vide** : tout contenu
préexistant, y compris un ancien rapport ou un module Python, est refusé
**avant la lecture de l'entrée et avant tout import BrickAgent**, afin d'empêcher
le masquage des imports et les rapports obsolètes. Après `model.write`, le MPD
est relu et chaque pièce est comparée aux placements résolus : identifiant, couleur,
position, matrice et ordre. `conversion.json` conserve les hashs et
`mpd_placements_verified=true`.

La commande suivante est l'oracle amont **brut**, sans le gate schéma 3 du
runner ; ne l'utiliser que sur ce workspace généré :

```bash
BRICKNET_DATA="$WORK/data" "$WORK/venv/bin/python" \
  "$WORK/BrickAgent/scripts/verify.py" out/workspace-model-001 --split model
```

Ne jamais exécuter `verify.py` sur un `build.py` arbitraire ou fourni par un
tiers : il l'importe comme du code Python.

## Ce que la conversion accepte

- Uniquement un `.ldr` plat legoCAD : commentaires/type 0 et placements/type 1.
  Les MPD (`0 FILE`), sous-fichiers et lignes de type 2 à 5 sont refusés.
- Au maximum 16 Mio et 1 000 pièces en entrée. Toute pièce inconnue, toute
  ligne non reconnue ou toute pose invalide fait échouer la conversion : aucune
  pièce n'est ignorée silencieusement.
- Coordonnées finies, matrices orthogonales de déterminant +1. Les échelles,
  cisaillements, réflexions et valeurs NaN/inf sont refusés.
- Positions LDraw natives en LDU et matrices row-major préservées, sans
  conversion d'unités ni recentrage. Les couleurs et l'ordre des pièces sont
  conservés.
- Le `build.py` produit ne contient que des literals, `Assembly`, `Pose` et
  `model.add`. Un gate AST vérifie sa structure exacte avant exécution.

Les alias sont refusés par défaut. `--allow-aliases` ne les autorise que si les
deux catalogues confirment le renommage **et** si la transformation wrapper
BrickNet est exactement l'identité. Toute autre substitution, y compris une
translation ou rotation de wrapper, est refusée pour ne pas modifier la pose.

| Source legoCAD | Cible BrickAgent | Origine de l'approbation |
| --- | --- | --- |
| `3023` | `3023b` | `~Moved to 3023b` dans le catalogue legoCAD |
| `3063` | `3063b` | `~Moved to 3063b` |
| `3665` | `3665a` | `~Moved to 3665a` |
| `4032` | `4032a` | `~Moved to 4032a` |

Chaque remplacement est journalisé dans `conversion.json` et dans la ligne de
résultat (`conversion_aliases`), avec `transform: identity`.

## Résultats et métriques

```text
out/brickbench-model-valid/
├── manifest.json          # références, versions, configuration, limites
├── summary.json           # compteurs et taux, réécrit après chaque tâche
├── results.json           # manifeste + résultats incrémentaux
├── tasks/model-001/       # artefacts de génération
│   ├── legocad.ldr
│   ├── generation.json
│   ├── generation.stdout.log
│   ├── generation.stderr.log
│   └── workspace/         # dossier de conversion initialement vide
│       ├── conversion.json
│       ├── build.py
│       ├── model.mpd
│       └── verification.json
└── homes/model-001/       # LEGOCAD_HOME isolé de la vraie CLI
```

Les trois statuts ne sont pas interchangeables :

| Étape | Statuts principaux | Signification |
| --- | --- | --- |
| Génération | `ok`, `degraded`, `failed`, `timeout`, `error` | Un LDR est livré ou non ; `degraded` reste visible et n'est pas un succès sémantique |
| Conversion | `ok`, `error`, `skipped` | Toutes les pièces ont été converties sans perte ou non |
| Vérification | `valid`, `invalid`, `error`, `timeout`, `not_run`, `disabled` | Verdict amont schéma-validé et intègre, distinct de la validité interne legoCAD ; `error` inclut tout écart de hash/schéma/MPD |

Dans `summary.json` :

- `valid_rate = valid / total` : les tâches absentes, en échec de génération ou
  de conversion comptent comme non valides. C'est le taux principal Model/Valid
  ; avec `--limit`, il porte seulement sur le sous-ensemble sélectionné.
- `valid_rate_evaluated = valid / (valid + invalid)` : exclut les tâches non
  évaluées. Il ne doit pas remplacer le taux principal dans une comparaison.
- `not_evaluated` compte tout ce qui n'a pas reçu de verdict `valid`/`invalid`,
  y compris les erreurs de schéma ou d'intégrité.
- `mean_parts_all_failures_zero` utilise `parts` du vérificateur s'il existe,
  sinon `conversion_parts` après une conversion réussie, sinon zéro. Ainsi un
  `--no-verify` ou un timeout ne transforme pas des pièces converties en zéro.
- `mean_parts_evaluated` et `mean_parts_valid` utilisent les dénominateurs des
  seuls verdicts reçus / valides. Les mesures absentes restent `null`.
- `vqa` et `elo` restent `null`.

Avec `--no-verify`, `valid_rate` et `valid_rate_evaluated` sont `null`, jamais
zéro ou 100 % par défaut ; la moyenne toutes tâches peut utiliser les pièces
converties.

### Taxonomie des échecs — artefact schéma 3

Le manifeste porte `schema_version=3` et `taxonomy_schema=1`. Le
`metric_schema="brickbench-model-valid-v2"` reste inchangé pour préserver la
comparabilité des mesures physiques. Chaque ligne ajoute le hash du prompt, les
catégories de brief et de gabarit, le meilleur candidat, la catégorie principale
d'échec, son détail, le statut budget, le nombre de pièces et les diagnostics
par candidat. Ceux-ci sont bornés à 32 entrées, 600 caractères par erreur et
2 000 pour le détail ; le nombre de candidats omis est compté explicitement.

Le `prompt_sha256` de la taxonomie doit correspondre à celui de `tasks.json` ;
une divergence devient `taxonomy_error` et ne peut pas écraser la référence de
la tâche. `summary.failure_categories` agrège les échecs de génération et
`summary.categories` donne, par catégorie de brief, total, générés, valides et
échecs. Ces champs décrivent les causes sans modifier `parts`, les verdicts
physiques, les taux Model/Valid ou les moyennes de pièces.

## Baseline hors ligne schéma 2 du 2026-12-24

Commande : la commande complète ci-dessus avec `--candidates 3 --seed 0
--timeout 120 --allow-aliases`, exécutée de 13:40:17 à 13:40:58 UTC avec
Python 3.14.7, BrickAgent 0.1.0, BrickNet 0.1.1, PyBullet 3.2.7, NumPy 2.5.5 et
SciPy 1.18.1. Le manifeste épingle le commit legoCAD
`10086d4a14ffc71957c7a9a3d8676d41c763cdca` avec `legocad_worktree_dirty=true`
(travaux non commités), les clones BrickAgent/BrickNet propres et les 13 hashs
de sources. Artefact complet :
`benchmarks/brickbench-model-valid-offline.json` ;
SHA-256 `7643c4877d53003764e3265f3b58a8124f0b066633abefda6d0f8e9cf4a38fd2`.

| Mesure | Résultat |
| --- | ---: |
| Prompts | 100 |
| LDR générés | 11 (`ok` 1, `degraded` 10) |
| Échecs de génération sans gabarit hors ligne reconnu | 89 |
| Conversions réussies / échouées | 10 / 1 |
| Verdicts amont reçus | 10 |
| **Valides / invalides** | **3 / 7** |
| Non évalués | 90 |
| **`valid_rate` principal** | **0,03 (3/100)** |
| `valid_rate_evaluated`, secondaire | 0,30 (3/10) |
| Moyenne de pièces des valides / évalués | 79 / 270,9 |
| VQA / ELO | `null` / `null` |

Les trois valides sont `model-006` (116 pièces, génération `degraded`),
`model-012` (116, `ok`) et `model-023` (5, `degraded`). Les sept invalides ont
tous des collisions : `model-011`, `019`, `025`, `051`, `059`, `062` et `066`.
`model-019` (428 pièces), `model-051` (491) et `model-059` (489) dépassent en
outre la limite de 400. Le détail des collisions et des composants est dans le
JSON. `model-053` n'a pas été converti : ses 1 449 pièces dépassent la limite
defensive de l'adaptateur (1 000), et dépasseraient aussi celle du split (400).

Pour les dix conversions abouties, le MPD écrit a été relu et comparé à tous
les placements, puis la géométrie et le MPD sont reproduits à l'identique par
le rebuild amont (`mpd_geometry_reproduced=true` et
`mpd_reproduced_byte_for_byte=true`). Cela valide le chemin de conversion sur
ces artefacts, pas la qualité des gabarits. Le faible taux principal mesure le
pipeline hors ligne complet ; il ne faut ni masquer les 89 échecs de génération
ni présenter le taux secondaire de 30 % comme le résultat Model/Valid. Une
validité physique de `model-023` ne prouve pas non plus son alignement au
prompt.

## Correctif bornes LDraw + gates — nouveau run schéma 2 du 2026-12-24

Commande identique (`--candidates 3 --seed 0 --timeout 120 --allow-aliases`),
exécutée de 14:20:59 à 14:21:44 UTC avec les mêmes versions épinglées. Le correctif
aligne les huit coins des bornes réelles tournées sur la grille à l'export et
active les gates de budget/physique sur le LDR final. Artefact :
`benchmarks/brickbench-model-valid-offline-physical-gate.json` ; SHA-256
`70c26d5a38b4676df6dba149cdeb8f4c586b179699bf98fec70523b952ea06eb`.
L'artefact historique ci-dessus est conservé avec son SHA-256 initial.

| Mesure | Avant | Après correctif |
| --- | ---: | ---: |
| LDR générés | 11 | 7 |
| Conversions réussies / échouées | 10 / 1 | 7 / 0 |
| Verdicts amont reçus | 10 | 7 |
| **Valides / invalides** | **3 / 7** | **7 / 0** |
| Non évalués | 90 | 93 |
| **`valid_rate` principal** | **0,03 (3/100)** | **0,07 (7/100)** |
| `valid_rate_evaluated`, secondaire | 0,30 (3/10) | 1,00 (7/7) |
| Moyenne de pièces des valides | 79 | 185,857143 |
| VQA / ELO | `null` / `null` | `null` / `null` |

Les sept valides sont `model-006` (116 pièces), `011` (249), `012` (116), `023`
(5), `025` (247), `062` (284) et `066` (284). Pour chacun, le gate final, la
conversion et l'oracle comptent le même nombre de pièces ; les collisions sont
nulles, le nombre de composantes vaut 1 et le MPD est reproduit géométriquement
et octet par octet. `model-019`, `051`, `053` et `059` sont bloqués par le budget
dur avant livraison. Avec les 89 prompts sans gabarit, cela explique les 93 non
évalués : le taux secondaire de 100 % ne porte que sur les 7 fichiers livrés et
ne signifie pas que les 100 prompts sont résolus.

## Optimisation budget + taxonomie — run schéma 3 du 2026-12-24

Commande identique (`--candidates 3 --seed 0 --timeout 120 --allow-aliases`),
exécutée de 15:10:17 à 15:11:48 UTC avec les mêmes versions épinglées. Artefact :
`benchmarks/brickbench-model-valid-budget-taxonomy.json` ; SHA-256
`75b852b3993dc24d5fb6d4689735ee23e1352bff162032df477fedb1b60d2a84`.
Les deux artefacts schéma 2 ci-dessus sont conservés sans modification.

| Mesure | Gates schéma 2 | Budget + taxonomie schéma 3 |
| --- | ---: | ---: |
| LDR générés / convertis / vérifiés | 7 / 7 / 7 | 11 / 11 / 11 |
| **Valides / invalides** | **7 / 0** | **11 / 0** |
| Non évalués | 93 | 89 |
| **`valid_rate` principal** | **0,07 (7/100)** | **0,11 (11/100)** |
| `valid_rate_evaluated`, secondaire | 1,00 (7/7) | 1,00 (11/11) |
| Moyenne de pièces des valides | 185,857143 | 244,090909 |
| Statuts génération `ok` / `degraded` / `failed` | 1 / 6 / 93 | 4 / 7 / 89 |
| VQA / ELO | `null` / `null` | `null` / `null` |

La moyenne de pièces ne compare pas un périmètre identique : elle augmente
parce que quatre gros modèles auparavant bloqués sont maintenant évalués. Ce
n'est ni une dégradation ni une amélioration sémantique démontrée.

| Modèle | Méthode retenue | Parent → livrée | Statut |
| --- | --- | ---: | --- |
| `model-019` | options, preset `stack` | 428 → **370** | `ok` |
| `model-051` | échelle 0,75, preset `no_tile_cap` | 768 → **399** | `ok` |
| `model-053` | rééchantillonnage 0,45, preset `stack` | 1 449 → **226** | `degraded` |
| `model-059` | échelle 0,75, preset `no_tile_cap` | 769 → **389** | `ok` |

Le parent indiqué est celui de la variante retenue. `model-051` et `model-059`
avaient aussi des variantes initiales à 491 et 489 pièces, elles aussi hors
budget. Pour `model-053`, la grille passe de `(32,21,32)` à `(14,9,14)` et de
5 612 à 556 voxels : rétention voxel `0,099073`, rétention couleur pondérée
`0,849608`. Le code CLI reste 3 (`degraded` et « détails sémantiques non
garantis »), même si le validateur physique retourne `valid`.

Pour les onze livraisons, le gate final, la conversion et l'oracle comptent le
même nombre de pièces ; collisions nulles, une composante connexe, géométrie
reproduite et MPD reproduit octet par octet. Les 89 non évalués sont maintenant explicitement
classés `no_template` : 81 `unknown`, 3 `robot` et 5 `animal` sans mot-clé de
gabarit supporté. Ils ne sont pas masqués par le taux secondaire de 100 %.

Validation de cette version : **655 tests réussis, 2 ignorés**, mypy strict sur
14 modules, Ruff global vert et 2 tests d'intégration BrickAgent réels réussis.
Les 100 lignes, les triplets LDR/MPD/rapports, les compteurs et les hashs des 20
sources, des tâches et de l'oracle ont été relus dans l'artefact sauvegardé.

## Gabarit train + durcissement — run schéma 3 du 2026-12-24

Commande identique (`--candidates 3 --seed 0 --timeout 120 --allow-aliases`),
exécutée de 15:50:11 à 15:52:08 UTC avec les mêmes versions épinglées. Le
manifeste épingle le commit legoCAD
`b4878650571e347d800aaac8bac809552565a132` avec `legocad_worktree_dirty=true`
(travaux non commités) et les **55** fichiers Python/JSON du package, hors
caches. Artefact : `benchmarks/brickbench-model-valid-train.json` ; SHA-256
`54841466f05dd57f3c781ab017c8b7c2086d02db6ede23baa8b5d9e2cc13cc4e`.
Les baselines historiques antérieures à ce chantier sont conservées sans
modification.

| Mesure | Budget + taxonomie | Train + durcissement |
| --- | ---: | ---: |
| LDR générés / convertis / vérifiés | 11 / 11 / 11 | 19 / 19 / 19 |
| **Valides / invalides** | **11 / 0** | **19 / 0** |
| Non évalués | 89 | 81 |
| **`valid_rate` principal** | **0,11 (11/100)** | **0,19 (19/100)** |
| `valid_rate_evaluated`, secondaire | 1,00 (11/11) | 1,00 (19/19) |
| Moyenne de pièces des valides | 244,090909 | 275,157895 |
| Statuts génération `ok` / `degraded` / `failed` | 4 / 7 / 89 | 11 / 8 / 81 |
| VQA / ELO | `null` / `null` | `null` / `null` |

Les **11 anciens valides sont tous conservés**. Huit prompts deviennent
nouvellement valides : `model-021`, `022`, `024`, `026`, `027`, `028`, `029`
et `030`. `model-023` et `025`, déjà valides mais mal classés, sont reroutés
vers `train` et passent de `degraded` à `ok` (5 → 279 pièces pour `023`,
247 → 279 pour `025`). Exactement dix routages changent, `model-021` à
`model-030` ; `model-016` reste `unknown` et `model-019` reste `spaceship`.
Les 81 échecs restants sont explicites : 73 `unknown`, 3 `robot` et 5
`animal` sans gabarit, tous classés `no_template`.

Les dix prompts de la catégorie `train` sont tous physiquement valides :

| Modèles | Pièces | Statut de génération |
| --- | ---: | --- |
| `021`, `023`, `025`, `027`, `028`, `030` | 279 chacun | `ok` |
| `022`, `026` | 287 chacun | `degraded` |
| `024` | 256 | `degraded` |
| `029` | 291 | `ok` |

Pour les 19 livraisons, le gate final, la conversion et l'oracle comptent le
même nombre de pièces (5 228 au total, toutes dans la limite de 400), et le
MPD est reproduit géométriquement et octet par octet. La hausse de la moyenne
de pièces accompagne l'arrivée de dix locomotives ; elle ne mesure ni une
amélioration esthétique ni une meilleure compréhension du prompt. Le taux
secondaire de 100 % ne porte que sur les 19 fichiers livrés.

### Contrat et limites du gabarit `train-v1`

- La locomotive seule mesure 24×13×8 voxels ; l'enveloppe maximale avec wagon
  est 35×13×8. `parameters` décrit cette enveloppe maximale, tandis que
  `bounds.size` mesure la variante réelle. La finition `tile_cap` peut ajouter
  une plaque : `max_height` est mesuré sur le modèle compilé.
- `base`, `boiler`, `cab`, `chimney` et `wheels` sont structurels et ne peuvent
  pas être désactivés. `face`, `wagon` et `track` sont optionnels. Le wagon est
  une masse pleine avec attelage, sans cargaison ou personnage déduit ; `face`
  est un détail peint. **`track` peint des rails sur le châssis et ne crée pas
  de rails séparés.**
- Une borne de dimension ne fabrique plus une échelle impossible : à largeur
  maximale 30, la locomotive réelle de 24 studs est acceptée ; à 20, le
  candidat reste visible mais est `degraded` sur `max_width`, au lieu de
  échouer faussement dans le gabarit.
- Les catégories explicites priment sur les indices ambigus `engine`,
  `trolley`, `minecart` ou `wagon`. Le générique `engine` exige deux co-indices
  ferroviaires ; les autres indicateurs contextuels en exigent un. La stratégie
  legacy utilise la même désambiguïsation pour ne pas transformer un train en
  maison. Les couleurs sont attribuées par ordre de rôles : un warning précise
  qu'un `color_present` ne prouve pas leur association au wagon, aux rails ou
  au visage.
- `model-022` et `model-026` restent `degraded` pour perte documentée de
  8 cellules source (`coverage_vs_source=0.995019`). `model-024` reste
  `degraded` : couleur LDraw 26 non mappée et checks `color_present_26` /
  `color_present_5` faux. Les features sémantiques non supportées produisent
  des warnings, jamais de faux checks réussis ; `semantic_score`, VQA et ELO
  restent non mesurés, y compris lorsque la génération est `ok`.

Validation de cette version : **695 tests réussis**, y compris les deux tests
d'intégration BrickAgent réels, Ruff global vert et mypy strict sur 14 modules.
Les 100 lignes, les 19 triplets LDR/MPD/rapports, les comptes recalculés depuis
`build.py` et les MPD, les 55 hashs de sources et les hashs des baselines
historiques ont été relus indépendamment.

## Wagon ouvert et rendus — `train-v2` du 2026-12-24

Le run complet, exécuté de 16:10:43 à 16:12:40 UTC avec la même commande et
les mêmes références, conserve **19 valides / 0 invalide / 81 non évalués**.
Artefact : `benchmarks/brickbench-model-valid-train-v2.json` ; SHA-256
`35498320149a452f065990ca90aa16ca81b5d38400947a044b41e222f4ba2aef`.
Les 100 lignes sont identiques à `train-v1` hors `verify_seconds` ; dans le
manifeste, seuls les hashes de `shapes.py`, `designs.py` et `render.py` changent.
L’artefact `train-v1` et son SHA-256 initial sont conservés.

Le prompt personnalisé `un train rouge avec un wagon et un visage sans rails`
active une option absente des 100 tâches épinglées. Il est donc mesuré
séparément dans `benchmarks/train-wagon-open-comparison.json` ; SHA-256
`b21e3fcb42c1823ae68d0714135caf3a04fad85f8991b02f3dccff8daa7fee4e`.
Les deux LDR ont été convertis puis vérifiés avec le même oracle :

| Mesure | `train-v1`, wagon plein | `train-v2`, wagon ouvert |
| --- | ---: | ---: |
| Voxels | 2 086 | 1 862 |
| Pièces | 368 | 367 |
| Couverture / cellules supprimées | 1,0 / 0 | 1,0 / 0 |
| Stabilité / composantes | 0,90 / 1 | 0,90 / 1 |
| Verdict BrickAgent | valide | valide |

Le wagon v2 a un plancher continu, quatre parois et un intérieur réellement
vide. Le volume diminue de **224 voxels (−10,738255 %)**, mais le nombre de
pièces ne diminue que de **un (−0,271739 %)** : le pavage des parois coûte
presque autant que l’ancien bloc. L’amélioration est donc visuelle et
structurelle, pas une forte optimisation du nombre de pièces.

### Galerie et rendu des fichiers temporaires

[`docs/GALLERY.md`](GALLERY.md) présente la comparaison et huit vues du train,
d’une maison, d’une fusée et d’une voiture. La galerie locale
`renders/legoCAD-gallery/index.html` contient **46 PNG**, les LDR et un manifeste
de 69 fichiers avec hashes ; six images sont aussi copiées dans `docs/images/`
et incluses dans le sdist. Les rendus sont des images LeoCAD, pas des
photographies de constructions physiques ni une mesure sémantique.

Le lanceur Flatpak ajoute maintenant `--filesystem=/tmp` à
`--filesystem=host`. Sur la version installée, la commande sans cet accès
supplémentaire refusait les LDR de `/tmp` ; le rendu public de bout en bout depuis
un `LEGOCAD_HOME` temporaire produit maintenant un PNG 768×768 non vide. Un test
unitaire verrouille la commande et le workflow réel a été vérifié avec LeoCAD.

Validation finale de cette version : **697 tests réussis**, Ruff global vert et
mypy strict sur 14 modules. Les artefacts, la galerie et le paquet reconstruit
sont vérifiés séparément ; ces contrôles ne mesurent pas la fidélité sémantique.

## Sécurité et reproductibilité

- La génération appelle la vraie CLI dans un `LEGOCAD_HOME` isolé, sans LLM et
  sans rendu. Le LDR retourné doit rester dans ce répertoire.
- `verify.py` ne tourne que sur le sous-dossier `workspace/` initialement vide
  et produit par le runner, après validation AST exacte du `build.py`. Les logs
  et le LDR de génération restent dans le répertoire parent. Timeout par étape
  et, sous POSIX seulement, `preexec_fn` avec limite d'espace d'adressage
  `RLIMIT_AS` de 2 Gio ; hors POSIX, aucun `preexec_fn` n'est passé.
- `verification.json` est limité à 4 Mio et validé (types, bornes, erreurs,
  hashes, comptage et intégrité MPD). Les octets de `build.py`, `model.mpd` et
  `conversion.json` sont comparés avant/après le sous-processus. Les lectures
  bornées utilisent `read(maximum + 1)` sur un descripteur, sans `stat()` préalable.
- Les écritures JSON sont atomiques et les résultats sont conservés après
  chaque tâche. Une erreur externe isole la tâche au lieu de faire perdre le
  run ; elle reste dans `results.json`.
- Le manifeste schéma 3 enregistre les hashs des tâches, de l'oracle et, dans
  le runner actuel, des 55 fichiers Python/JSON du package legoCAD hors caches,
  les commits/états dirty disponibles, les versions et options nécessaires pour
  rejouer. La liste est dérivée du package plutôt que maintenue manuellement,
  afin qu'un module déterminant ne soit pas omis. PyBullet et les dépendances
  numériques pouvant varier selon la plateforme, conserver le venv et le
  manifeste avec une baseline.
- Ce dispositif n'est pas une sandbox multi-utilisateurs. Les répertoires de
  sortie doivent rester privés et le code amont tiers doit être évalué avant
  exécution.

## Limites non masquées

- Seuls les prompts reconnus par un gabarit hors ligne peuvent produire un
  candidat sans LLM. Les autres échouent explicitement ; il n'y a aucun repli
  silencieux sur `house`.
- Une variante à échelle réduite est un nouveau gabarit paramétrique, pas une
  conservation du volume initial. Un rééchantillonnage budget perd en outre des
  détails : il reste `degraded`, avec rétentions mesurées, même si le LDR est
  physiquement valide.
- Un set physiquement valide peut ne pas représenter le prompt. La qualité
  visuelle et sémantique exige les protocoles VQA/ELO amont.
- Le juge amont utilise huit rendus et un modèle d'environ 62 Go de mémoire
  GPU. Ils ne sont pas exécutés par cet adaptateur ; aucun score VQA/ELO n'est
  estimé ou extrapolé.
- Les benchmarks internes `legocad-internal` et ce protocole externe ont des
  oracles différents. Ne pas comparer leurs pourcentages comme s'ils mesuraient
  la même chose.
- `--strict` est un gate de toutes les tâches sélectionnées, pas une affirmation
  qu'un run hors ligne complet doit nécessairement être valide à 100 %.

## Test d'intégration réel optionnel

Le test par défaut est skipped pour ne pas imposer BrickAgent à la suite
unitaire. Dans l'environnement isolé :

```bash
PYTHONPATH=src BRICKNET_DATA="$WORK/data" \
LEGOCAD_BRICKBENCH_INTEGRATION=1 \
LEGOCAD_BRICKAGENT_REPO="$WORK/BrickAgent" \
  "$WORK/venv/bin/python" -m pytest -q \
  tests/test_brickbench.py::test_real_brickagent_roundtrip_and_verify \
  tests/test_brickbench.py::test_real_brickagent_mixed_height_compiler_roundtrip
```

Le premier convertit deux `3001` empilés. Le second compile avec legoCAD une
pile brique → plaque → brique, puis exécute le vrai `verify.py` : ce cas mixte
détecte l'ancienne erreur d'origine verticale. Les deux vérifient notamment la
connectivité et la reproduction de la géométrie et du MPD.
