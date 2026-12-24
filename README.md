# text2legoCAD

Génère des sets LEGO à partir d’un texte, d’une image, d’un volume JSON ou
d’un modèle LDraw, puis produit un `.ldr`, une notice, une nomenclature et des
aperçus. Le compilateur vérifie les collisions, les appuis verticaux, la
stabilité simplifiée et l’ordre de montage.

**Version 3.0 — branche de durcissement.** Le code Python généré par un LLM a
été supprimé : le texte produit une **DSL JSON validée**, jamais du code
exécuté. Les validations internes restent simplifiées ; les runs BrickBench
décrits plus bas mesurent une validité physique externe, pas une construction
humaine ni une qualité sémantique VQA/ELO.

## Démarrage rapide

Prérequis : Python 3.11+ et [uv](https://docs.astral.sh/uv/).

```bash
uv sync --frozen --all-extras
uv run legocad --shape house --name maison --no-render
```

Les fichiers sont écrits dans `out/web/maison/`. Les anciennes commandes restent
disponibles depuis un clone :

```bash
python3 tools/make_model.py --shape brick --name demo --no-render --no-notice
python3 tools/bench.py --shapes --strict
```

Pour une sortie automation, `--json` écrit un JSON compact sur stdout et les
logs sur stderr :

```bash
uv run legocad --shape brick --name demo --no-render --no-notice --json \
  > result.json
```

## Génération depuis un texte (hybride)

`legocad-generate` enchaîne : brief déterministe → candidats (gabarits
paramétriques et/ou LLM à DSL JSON) → compilation → critique déterministe →
sélection du meilleur candidat. Architecture et limites : `docs/APPROACH.md`.

Hors ligne, sans clé (variantes de gabarits) :

```bash
uv run legocad-generate "une maison rouge avec deux fenêtres et moins de 1500 pièces" \
  --no-llm --candidates 3 --no-render --json
```

Sans `--no-llm`, le mode **hybride** ajoute des candidats LLM : une clé
`DEEPSEEK_API_KEY` ou `OPENAI_API_KEY` est alors requise. Il n’y a **aucun
repli silencieux** : sans clé, ou si le provider échoue, les candidats LLM
échouent visiblement et le résultat le signale. Une catégorie sans gabarit
(`robot`, `animal` générique, `unknown`) échoue explicitement hors ligne au
lieu d’être remplacée par `house`.

Le gabarit `train-v2` ajoute une locomotive compacte (24×13×8 voxels, 35×13×8
avec wagon), des features structurelles explicites et les options `face`,
`wagon` et `track`. Le wagon est ouvert : plancher continu, quatre parois et
intérieur vide. **`track` est peint sur le châssis, pas modélisé comme des
rails séparés** ; cargaison, personnages et association des couleurs à chaque
objet ne sont pas déduits. Les mots ambigus (`engine`, `trolley`, `minecart`,
`wagon`) exigent un contexte ferroviaire et ne reroutent pas une catégorie
explicite. Les bornes de dimensions sont mesurées sur le modèle réel : une
contrainte impossible reste `degraded`, sans échelle ni repli inventés.

Options importantes :

- `--candidates N` (1–4) : variantes gabarit hors ligne, ou candidats LLM en
  mode hybride (un gabarit s’y ajoute s’il existe ; sinon LLM seul avec
  warning, sans template factice) ;
- `--no-llm` / `--no-template` : choisir la source des candidats ;
- `--width N` : borne X maximale en studs, **conjunctive** avec le prompt —
  la plus stricte des deux gagne ;
- `--min-pieces` / `--max-pieces` : bornes conjunctives, souples par défaut ;
  `--gate-max-pieces` les rend bloquantes pendant la sélection et sur le LDR
  final, pièces SNOT comprises. Si nécessaire, une recherche bornée essaie des
  pavages puis des échelles réduites ; le rééchantillonnage est un dernier
  recours explicitement `degraded`, avec rétentions voxel/couleur mesurées ;
- `--physical-gate` : mesure le fichier final avec BrickAgent (collisions,
  composantes, stabilité) ; `--physical-gate-allow-aliases` n'accepte que les
  alias approuvés à transformation identité. Une mesure absente reste explicite ;
- `--seed`, `--temperature`, `--max-rounds`, `--max-tokens`, `--timeout` :
  paramètres des candidats ;
- `--no-render`, `--no-notice`, `--json`, `--name`, `--out`.

Codes de sortie : `0` succès valide, `3` résultat dégradé (contraintes non
satisfaites visibles), `4` échec ou modèle invalide, `2` erreur d’entrée.

Mesures réelles et protocole de comparaison : `docs/BENCHMARK.md`. Les
artefacts `schema_version=2` du 2026-12-24 à 12:42 UTC distinguent `summary`
(grille du modèle compilé, `compiled-model-v2`), la symétrie stricte de la sortie finale et celle
de la grille source avant mirror-union. Sur les 31 prompts supportés,
`all_objective_checks` vaut 31/31 dans `summary` et en strict final, et 24/31
en strict source ; cela ne signifie pas 31 résultats « ok » : les trois arbres
sont `degraded` pour perte de source documentée et les 6 prompts sans gabarit
restent des échecs explicites dans le brut. Quand le brief demande la symétrie
X, le compilateur préserve les paires miroir pendant le nettoyage et les
réparations, et annule une finition qui casserait cette symétrie. Une réparation
qui retire pourtant des voxels source n’est pas blanchie : `source_loss`,
`removed_cells` et `coverage_vs_source` restent visibles et le résultat passe
en `degraded`. À nombre d’îlots égal, le classement des réparations compare les
voxels source couverts et conservés en valeur absolue, jamais le seul pourcentage
de couverture. Le cap de finition compte dans les bornes de hauteur ; les
reprises sont bornées et toute perte de source pendant une reprise rend le
candidat inéligible via `compile_coverage`. Sur le même sous-ensemble que la
baseline, `mean_pieces` passe de 513,2581 à 539,6452 : cette hausse est mesurée,
aucune réduction de pièces n’est revendiquée.

L’ancien chemin `tools/text_to_voxel.py` reste disponible depuis un clone ;
son repli local par mots-clés est clairement marqué `heuristique` et ne
prétend pas comprendre le brief.

## Interface Web

```bash
cp .env.example .env
# Renseigner LEGOCAD_API_TOKEN dans .env.
docker compose up --build
# http://127.0.0.1:8000
```

Ou sans Docker :

```bash
uv run legocad-web --host 127.0.0.1 --port 8000
```

L’API accepte `strategy="hybrid"` avec un `prompt` texte pour utiliser la
génération hybride décrite ci-dessus (clé provider requise côté serveur pour
les candidats LLM) ; `strategy="legacy"` reste le défaut.

Le jeton est requis par Compose et par tout bind non-loopback. L’image est
non-root, en lecture seule, avec privilèges retirés et limites de ressources.
Les URL de fichiers contiennent une part aléatoire mais ne remplacent pas une
authentification du proxy pour des modèles confidentiels. Voir `web/README.md`
et `SECURITY.md`.

Sous Podman rootless :

```bash
podman compose -f docker-compose.yml -f docker-compose.podman.yml up --build
```

## MCP

```bash
uv run legocad-mcp
```

L’outil `build_from_steps` accepte des étapes structurées de pièces. L’ancien
outil `build_from_script`, qui exécutait du Python, n’existe plus. `fastmcp` est
une dépendance optionnelle de l’extra `mcp`.

## Validation et limites

Le validateur interne contrôle notamment :

- pièces connues et collisions **sur la grille**, pas sur les colliders LDU ;
- connexions verticales stud → tube et pièces sans chemin vers le sol ;
- stabilité simplifiée et basculement par charge ;
- ordre de montage ;
- couverture du volume et couples pièce/couleur observés dans le corpus local.

L'export LDraw aligne les bornes réelles tournées de chaque pièce sur la grille,
y compris les pentes décentrées et les hauteurs mixtes. Une validité interne ne
certifie donc pas à elle seule la géométrie exportée : `--physical-gate` ou le
runner BrickBench mesure le fichier final avec les colliders externes.

Limites assumées : les règles de pièces sont curées avec exceptions manuelles,
pas entièrement dérivées des `.dat` LDraw ; les charnières, axes, rotules et le
SNOT porteur ne sont pas modélisés par le graphe de stabilité. Les IDs du
runtime sont embarqués avec leurs dimensions dans `pieces_catalog.json` ; pour
une pièce hors catalogue, des dimensions `.dat` manquantes produisent une
erreur explicite, jamais une empreinte inventée. Une mesure non effectuée vaut
`null`, jamais 100 %. Un modèle invalide reçoit la note `F`.

Côté génération : `category_accuracy` compare la prédiction du classifieur
(`legacy_category` ou `Brief.category`) à `expected.category` ;
`design_category` est consigné séparément et ne participe pas à ce score. Il ne
s’agit toujours pas de reconnaissance visuelle. `semantic_score` reste `null`
(features sémantiques non prouvées) et `design_score` est une heuristique
interne, pas une beauté humaine. Le détail est dans `docs/APPROACH.md` et
`docs/BENCHMARK.md`.

Le benchmark enregistre un manifeste avec commit, configuration, hash des
catalogues et disponibilité LDraw. Son oracle reste `legocad-internal`. Les
protocoles de comparaison externe et de construction physique sont dans
`docs/BENCHMARK.md` et `docs/PHYSICAL_VALIDATION.md`. Le benchmark BrickAgent
chiffré ci-dessous ne remplace pas la construction physique humaine documentée
dans le second guide.

### BrickBench externe — Model/Valid

`legocad-brickbench` convertit les `.ldr` plats legoCAD vers BrickAgent sans
ignorer de pièce, puis exécute le vrai `scripts/verify.py --split model` amont.
La génération est hors ligne, les résultats sont incrémentaux et les statuts
génération/conversion/validité physique restent séparés. BrickAgent, BrickNet,
les tâches et l'oracle sont épinglés par commit ou SHA-256.

```bash
# Après l'installation isolée décrite dans le guide :
legocad-brickbench --repo /chemin/BrickAgent \
  --out out/brickbench-model-valid --candidates 3 --seed 0 \
  --timeout 120 --allow-aliases
```

Le guide `docs/BRICKBENCH.md` détaille l'installation des colliders (~1 Go),
la conversion seule, la sécurité du gate AST et le rejeu. **VQA et ELO ne sont
pas exécutés** : aucun score sémantique, classement officiel ou comparaison
directe avec les métriques internes n'est déduit de ce seul validateur physique.

Baseline hors ligne schéma 2 du 2026-12-24 : **3 valides sur 100 prompts**, 11 LDR
générés et 10 verdicts amont (7 invalides, 90 non évalués au total). Le détail,
les causes et le manifeste sont dans
`benchmarks/brickbench-model-valid-offline.json` et `docs/BRICKBENCH.md` ; ce
résultat mesure le pipeline hors ligne, pas la
qualité sémantique des sets.

Après correction des origines/bornes LDraw et activation des gates de livraison,
le nouveau run schéma 2 obtient **7 valides sur 100** : `model-006`, `011`, `012`,
`023`, `025`, `062` et `066`, tous avec zéro collision et une composante connexe.
Quatre modèles au-delà de 400 pièces sont bloqués avant livraison ; les 89 prompts
sans gabarit restent en échec, soit 93 non évalués au total. Le taux secondaire
`valid_rate_evaluated=1,0` ne porte que sur ces 7 livraisons et ne doit pas être
présenté comme un taux global. Artefact :
`benchmarks/brickbench-model-valid-offline-physical-gate.json` ; l'ancienne
baseline est conservée sans modification.

Le run **schéma 3** avec optimisation budget et taxonomie obtient **11 valides
physiques sur 100**, 0 invalide parmi les 11 évalués et 89 non évalués, tous
classés `no_template`. Les quatre modèles précédemment bloqués sont livrés :
`019` 370 pièces, `051` 399, `059` 389, et `053` 226. Ce dernier reste
**`degraded`** : son rééchantillonnage 0,45 ne conserve que 9,9073 % des voxels
(84,9608 % de rétention couleur pondérée) et les détails sémantiques ne sont pas
garantis. Les diagnostics par candidat et les agrégats par catégorie sont dans
`benchmarks/brickbench-model-valid-budget-taxonomy.json` ; les méthodes, limites,
hashs et comparaisons complètes sont dans `docs/BRICKBENCH.md`. Les deux
baselines schéma 2 restent inchangées.

Le run **train + durcissement** obtient **19 valides physiques sur 100**, 0
invalide parmi les 19 évalués et 81 non évalués, tous classés `no_template`.
Les 11 anciens valides sont préservés ; huit prompts sont nouvellement valides
et les dix prompts `train` passent le validateur amont. `model-022` et `026`
restent `degraded` pour 8 cellules source perdues ; `model-024` reste
`degraded` pour couleurs non satisfaites. Cela ne démontre toujours pas
l’alignement sémantique : VQA, ELO et `semantic_score` restent `null`. Artefact
`benchmarks/brickbench-model-valid-train.json`, SHA-256
`54841466f05dd57f3c781ab017c8b7c2086d02db6ede23baa8b5d9e2cc13cc4e` ; les
baselines précédentes sont inchangées et le manifeste hash désormais les 55
fichiers Python/JSON du package hors caches.

Le run **`train-v2`** conserve ces 19 valides et ces 81 échecs explicites ;
ses lignes sont identiques à `train-v1` hors durées de vérification. Nouvel
artefact : `benchmarks/brickbench-model-valid-train-v2.json`, SHA-256
`35498320149a452f065990ca90aa16ca81b5d38400947a044b41e222f4ba2aef`.

## Rendus LeoCAD

[La galerie documentée](docs/GALLERY.md) présente huit vues d’un train, d’une
maison, d’une fusée et d’une voiture, ainsi que la comparaison du wagon :

![Wagon plein train-v1 et wagon ouvert train-v2](docs/images/legoCAD-gallery/wagon-comparison.png)

Le wagon ouvert passe de 2 086 à 1 862 voxels (−10,7 %) avec 368 → 367 pièces ;
les deux versions sont validées par BrickAgent. La galerie locale complète dans
`renders/legoCAD-gallery/index.html` contient 46 PNG, les LDR et les métriques.
Ce répertoire est ignoré par Git ; les six images de la galerie documentée sont
incluses dans le sdist.

## Développement

```bash
uv run pytest tests -q
uv run ruff check src tools web tests
uv run mypy
uv run python tools/bench.py --shapes --strict --json out/bench.json
uv run legocad-generation-bench --mode legacy-heuristic --suite tests/prompts.jsonl \
  --json benchmarks/legacy-heuristic.json
uv run legocad-generation-bench --mode hybrid-offline --suite tests/prompts.jsonl \
  --candidates 3 --json benchmarks/hybrid-offline.json
uv build
```

La CI teste Python 3.11/3.12, le lint, le typage des modules critiques, les
tests, la CLI JSON, la wheel installée et Docker. Elle rejoue aussi les
benchmarks legacy et hybride pour les comparer aux deux références versionnées
dans `benchmarks/`.

Structure :

```text
src/legocad/       package et données
tools/             wrappers de compatibilité
web/               wrapper du serveur
tests/             tests unitaires, sécurité et HTTP
docs/              approche, benchmarks interne/externe et validation physique
```

Voir `CONTRIBUTING.md` pour les règles de contribution.

## Licence et marques

Code original sous licence MIT. LDraw et les corpus tiers conservent leurs
propres licences ; voir `NOTICE.md`. LEGO est une marque de The LEGO Group ;
ce projet indépendant n’est ni patrociné ni approuvé par The LEGO Group.
