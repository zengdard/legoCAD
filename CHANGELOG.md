# Journal des versions

## 3.0.0 — non publié

### Changements incompatibles

- Le Python généré par un LLM n'est plus exécuté. Le mode texte utilise une
  DSL JSON `{version: 1, ops: [...]}` strictement validée.
- L'outil MCP `build_from_script` est remplacé par `build_from_steps`.
- Un modèle invalide reçoit la note `F`. Une disponibilité non mesurée vaut
  `null` et est exclue du score au lieu de valoir 100 %.
- `LEGOCAD_API_TOKEN` est requis par Docker Compose et par tout bind
  non-loopback. Les anciennes spécifications de jobs à nom fixe sont supprimées.

### Sécurité

- Suppression des `exec`/`eval` et des filtres d'imports contournables.
- Noms de fichiers validés, répertoires temporaires uniques, limites de volume
  avant allocation et resource limits dans les runners.
- Authentification des POST, rate limiting, validation des uploads, streaming,
  erreurs génériques et conteneur non-root en lecture seule.

### Fiabilité et performance

- Charge de basculement limitée aux pièces concernées et compteurs totaux
  distincts des échantillons.
- Index de doublons, graphe d'adjacence mutualisé et cache des couleurs.
- Source unique des règles de pièces, options de génération partagées et
  avertissements d'artefacts dans `report.json`.
- Provenance avec hash des entrées/catalogues/artefacts, commit et métadonnées
  d'exécution ; manifeste de benchmark explicitement interne.
- Export LDraw fondé sur les bornes réelles tournées des 62 pièces embarquées :
  hauteurs mixtes, origines haut/bas et pentes décentrées ne sont plus supposées
  centrées. Les imports et les ancrages SNOT utilisent la même convention.
- Gates opt-in `--gate-max-pieces` et `--physical-gate` mesurés sur le LDR final,
  extras compris ; budget dur pendant la sélection, collisions/composantes/
  stabilité mesurées par BrickAgent, mesures absentes jamais converties en zéro.
- Optimisation budget bornée : pavages sur la même grille, régénération de
  gabarits à échelle réduite, puis rééchantillonnage par zones majoritaires en
  dernier recours. Les parents avec perte sont exclus, les mesures de
  conservation sont exigées et tout rééchantillonnage retenu reste `degraded`
  avec rétentions voxel/couleur et avertissement sémantique. Les options
  exactes sont rejouées à la livraison et consignées dans `source.json` sous
  `brickify_options` ; une variante LLM ne double pas l'usage provider parent.

### Packaging et documentation

- Package `src/legocad`, scripts console, wrappers de compatibilité, `uv.lock`
  et requirements verrouillés. `MANIFEST.in` inclut aussi dans le sdist le
  changelog, les guides, images de galerie, baselines JSON, wrappers `tools/`
  et suites de tests.
- CI multi-Python, tests HTTP/sécurité/CLI, build wheel et Docker.
- README réécrit, guides de contribution, sécurité, benchmark et validation
  physique. Les benchmarks BrickAgent sont distingués de la construction
  physique humaine, qui reste un protocole séparé.

### Génération hybride (texte → set)

- Nouvelle chaîne `legocad-generate` : brief déterministe (`brief.py`, sans
  LLM) → candidats gabarits paramétriques (`designs.py`) et/ou LLM →
  compilation (`brickify`) → critique déterministe (`critic.py`) → sélection
  explicite du meilleur candidat.
- Le LLM ne produit que la DSL JSON `{version: 1, ops: [...]}` validée
  (`dsl.py`) ; les candidats LLM tournent avec `allow_heuristic_fallback=False`.
  Aucun repli silencieux : clé provider absente ou erreur LLM = échec visible,
  jamais `house` par défaut.
- Nouveau gabarit `train-v1` : locomotive 24×13×8, enveloppe 35×13×8 avec
  wagon, features structurelles `base`/`boiler`/`cab`/`chimney`/`wheels` et
  options `face`/`wagon`/`track`. Les rails sont peints sur le châssis ; le
  wagon ne déduit ni cargaison ni personnages. Huit combinaisons d'options
  passent la compilation réelle. La palette positionnelle avertit qu'un check
  de couleur ne prouve pas son association à un objet.
- **`train-v2`, wagon ouvert** : plancher continu, quatre parois et intérieur
  réellement vide, sans perdre l’attelage ni les appuis. Sur le prompt
  personnalisé wagon + visage, les deux LDR sont validés par BrickAgent ;
  le volume passe de 2 086 à 1 862 voxels (−10,738255 %) et le nombre de
  pièces de 368 à 367 (−0,271739 %). Le run complet conserve 19/100 valides,
  avec des lignes identiques à `train-v1` hors durées. Artefacts :
  `benchmarks/brickbench-model-valid-train-v2.json` et
  `benchmarks/train-wagon-open-comparison.json`.
- **Rendus LeoCAD** : `--filesystem=/tmp` s’ajoute à `--filesystem=host` pour
  rendre les LDR des répertoires temporaires. `docs/GALLERY.md` et
  `docs/images/legoCAD-gallery/` documentent la comparaison et huit vues de
  quatre sets ; la galerie locale `renders/legoCAD-gallery/index.html`
  contient 46 PNG et un manifeste de 69 fichiers avec hashes.
- Validation finale de ce chantier : **697 tests réussis**, Ruff global vert,
  mypy strict sur 14 modules, artefacts et rendus revérifiés, puis wheel et
  sdist reconstruits avec smoke test de la wheel installée.
- Le brief ferroviaire distingue alias explicites et indices contextuels :
  `engine` exige deux co-indices, les autres mots ambigus en exigent un, et une catégorie
  explicite (`robot`, `château`, `maison`...) n'est pas reroutée. La stratégie
  legacy partage cette désambiguïsation au lieu de replier un train sur
  `house`. À échelle 1, les bornes `max_*` sont mesurées sur le modèle réel au
  lieu de déformer l'enveloppe fixe ; `--width` refuse explicitement les formes
  fixes au lieu de produire un `TypeError`.
- Critère de sélection : `selection_score` (0,60 objectif + 0,40 design) parmi
  les candidats éligibles (`valid`, couverture compilée complète sans gap, aucun
  voxel source perdu pendant une reprise et aucun check objectif faux) ; sinon
  statut `degraded` avec contraintes non satisfaites visibles. Le gate
  `compile_coverage` pèse zéro et ne redéfinit pas `valid`. `semantic_score`
  reste `null` et `design_score` est une heuristique interne, pas une beauté
  humaine.
- `--width` est une borne X maximale conjunctive avec le prompt (la plus
  stricte gagne). Codes de sortie CLI : 0 valide, 3 dégradé, 4 échec/invalide.
- `legocad-generation-bench` rejoue `legacy-heuristic` et `hybrid-offline`.
  Pour les deux modes, `summary` utilise le schéma `compiled-model-v2` sur la
  grille du modèle compilé. Le mode hybride distingue aussi la symétrie X
  exacte couleurs comprises de la sortie finale (`strict_*`) de celle de la
  grille source avant mirror-union (`natural_strict_*`), ainsi que les résumés
  bruts et `supported`.
- Dans ce benchmark, `category_accuracy` compare `legacy_category` ou
  `Brief.category` à `expected.category` ; `design_category` est enregistré
  séparément et ne participe pas au score. Il n’y a toujours pas de
  reconnaissance visuelle.
- Le Web expose `strategy="hybrid"` (prompt requis). `docs/APPROACH.md` décrit
  l'architecture et `docs/BENCHMARK.md` le protocole et les mesures.

### Adaptateur BrickBench externe

- Nouvelle commande `legocad-brickbench` : vraie génération CLI hors ligne,
  conversion d'un `.ldr` plat vers `build.py` + `model.mpd`, puis oracle amont
  `scripts/verify.py --split model`. Les résultats sont écrits incrémentalement
  avec des statuts génération, conversion et validité physique distincts.
- Conversion sans pièce ignorée : poses LDraw natives préservées, MPD et
  géométries non type 0/1 refusés, matrices finies orthogonales de déterminant
  +1. Le MPD écrit est relu et comparé pièce par pièce (ID, couleur, pose et
  ordre). Les quatre alias `~Moved to` du catalogue ne sont acceptés sur option
  que si BrickNet confirme une transformation identité ; chacun est journalisé.
- `build.py` ne contient que des literals et les appels `Assembly`/`Pose`/
  `model.add`. Un gate AST en impose la structure exacte avant l'exécution du
  vérificateur sur les workspaces générés, absents ou vides avant tout import
  BrickAgent. Timeouts, homes isolés, retrait des clés provider et limite
  mémoire POSIX encadrent les sous-processus ; `preexec_fn` est absent ailleurs.
- Schéma des artefacts 2 : layout `tasks/model-NNN/workspace`, validation des
  rapports (types, bornes, hashes, comptage et intégrité MPD), détection des
  modifications pendant verify et moyennes de pièces avec repli sur
  `conversion_parts`. Tout rapport incohérent devient une erreur isolée.
- BrickAgent et BrickNet sont épinglés par commit ; les tâches Model et
  `verify.py` sont enregistrés par SHA-256, avec un hash de tâches attendu.
  Le manifeste conserve aussi commits/états dirty observés et les hashs de 18
  sources legoCAD déterminantes.
  VQA et ELO restent `null` : aucun score sémantique ou classement officiel
  n'est simulé. Installation, commandes, métriques et limites :
  `docs/BRICKBENCH.md`.
- `--min-pieces` et `--max-pieces` transmettent des bornes conjunctives au
  brief de génération. Elles restent souples par défaut ; `--gate-max-pieces`
  bloque la sélection et la livraison sur le compte réel du LDR. Le runner
  BrickBench active ce gate et, avec verification, `--physical-gate` sur le
  même fichier avant de demander le verdict amont.
- Baseline hors ligne schéma 2 du 2026-12-24
  (`benchmarks/brickbench-model-valid-offline.json`, candidates=3, seed=0) :
  11 LDR générés, 10 conversions réussies (1 échec) et 10 verdicts amont,
  **3 valides / 7 invalides / 90 non évalués**, soit `valid_rate=0,03` sur les
  100 prompts. Les 89 autres prompts n'ont aucun gabarit hors ligne reconnu ;
  les sept invalides ont des collisions et trois dépassent 400 pièces. Les dix
  MPD convertis sont reproduits à l'identique. VQA/ELO non exécutés ; protocole
  et limites détaillés dans `docs/BRICKBENCH.md`. SHA-256 de l'artefact :
  `7643c4877d53003764e3265f3b58a8124f0b066633abefda6d0f8e9cf4a38fd2`.
- **Validation finale de l'adaptateur (2026-12-24)** : 599 tests réussis et
  3 ignorés, Ruff global et mypy strict sur 12 modules verts ; test d'intégration
  BrickAgent réel 1/1 et smoke CLI schéma 2 avec `model-006`/`model-012` valides
  et `model-011` invalide pour collisions. Les artefacts JSON et les hashs ont
  été relus.
- **Correctif géométrie et gates (2026-12-24)** :
  `benchmarks/brickbench-model-valid-offline-physical-gate.json` conserve le
  nouveau run schéma 2, **7 valides / 0 invalide / 93 non évalués**, soit
  `valid_rate=0,07`. Les 7 LDR livrés ont zéro collision et une composante ;
  4 dépassements de budget sont bloqués et les 89 prompts sans gabarit restent
  en échec. SHA-256
  `70c26d5a38b4676df6dba149cdeb8f4c586b179699bf98fec70523b952ea06eb`.
  Validation : 639 tests réussis, 2 ignorés ; les 2 tests BrickAgent réels
  passent séparément, mypy strict vert sur 13 modules et Ruff vert sur les
  fichiers touchés. Le Ruff global signale encore le S310 préexistant de
  `depth_onnx.py`, hors de ce correctif.
- **Optimisation budget + taxonomie (2026-12-24)** : artefact BrickBench
  `schema_version=3`, `taxonomy_schema=1`, sans changer
  `metric_schema="brickbench-model-valid-v2"`. Le run complet obtient **11
  valides / 0 invalide / 89 non évalués**, soit `valid_rate=0,11`. `model-019`
  passe à 370 pièces par preset `stack`, `model-051` à 399 et `model-059` à 389
  par régénération à l'échelle 0,75, `model-053` à 226 par rééchantillonnage
  0,45. Ce dernier reste `degraded` (rétention voxel 0,099073, couleur
  0,849608, détails sémantiques non garantis). Les 89 échecs restants sont
  classés `no_template` (81 `unknown`, 3 `robot`, 5 `animal` non mappé).
- Les lignes schéma 3 ajoutent catégories, meilleur candidat, cause/détail
  d'échec, statut budget et diagnostics bornés par candidat ; les agrégats par
  catégorie sont dans `summary`. Le hash du prompt est vérifié contre la tâche.
  Les parents avec perte sont exclus de l'optimisation et le budget final est
  recalculé sur le LDR livré. Artefact :
  `benchmarks/brickbench-model-valid-budget-taxonomy.json`, SHA-256
  `75b852b3993dc24d5fb6d4689735ee23e1352bff162032df477fedb1b60d2a84`.
  Validation finale : **655 tests réussis, 2 ignorés**, Ruff global vert, mypy
  strict sur 14 modules et 2 tests BrickAgent réels ; les 20 sources hashées,
  les 100 lignes et les 11 triplets LDR/MPD/vérification ont été relus.

- **Gabarit train + durcissement (2026-12-24)** : le run schéma 3 obtient
  **19 valides / 0 invalide / 81 non évalués**, soit `valid_rate=0,19`. Les 11
  anciens valides sont tous préservés, huit prompts sont nouvellement valides
  et les dix prompts `train` passent l'oracle amont. `model-023` et `025` sont
  reroutés sans régression ; exactement dix routages changent (`021` à `030`).
  Les 81 échecs restants sont des `no_template` explicites. `model-022` et
  `026` restent `degraded` (`removed_cells=8`, `coverage_vs_source=0.995019`) ;
  `model-024` reste `degraded` (couleur 26 non mappée, checks 26 et 5 faux).
  VQA/ELO/`semantic_score` restent `null`. Artefact :
  `benchmarks/brickbench-model-valid-train.json`, SHA-256
  `54841466f05dd57f3c781ab017c8b7c2086d02db6ede23baa8b5d9e2cc13cc4e`.
- Le manifeste BrickBench hash désormais les **55 fichiers Python/JSON du
  package hors caches**, liste dérivée automatiquement au lieu d'une liste
  manuelle qui omettait `shapes.py`, la stabilité, la qualité ou les pentes.
  Validation : **695 tests réussis**, y compris les deux intégrations
  BrickAgent réelles, Ruff global vert, mypy strict sur 14 modules ; les 19
  triplets LDR/MPD/vérification, les comptes de pièces et les hashs historiques
  ont été relus indépendamment. Les baselines précédentes sont inchangées.

### Corrections issues de la revue indépendante

- Brief et gabarits : une borne dans un contexte de dimension ne devient plus
  un budget de pièces ; une feature structurelle interdite fait échouer
  explicitement le candidat ; une couleur demandée mais écrasée par la palette
  réelle produit un warning. En hybride sans gabarit, aucun template factice
  n'est planifié : le LLM reste seul avec un warning.
- Compilation et livraison : la conversion `GenerateOptions` →
  `BrickifyOptions` est partagée entre évaluation et livraison ; les couleurs
  du brief sont préservées pendant `clean_colors`, puis mesurées sur le modèle
  final. Le tronc du sapin suit la surface du cône à chaque niveau.
- Symétrie, source et sélection : le brief active `preserve_symmetry_x` ;
  nettoyage, réparations d'îlots et pentes ne doivent pas casser une grille déjà
  symétrique. Préserver les paires miroir ne garantit toutefois pas tout le
  volume : une réparation qui retire des voxels source expose `removed_cells`,
  `coverage_vs_source` et `source_loss`, émet un warning et impose le statut
  `degraded`, même si les checks objectifs passent. Le cap réel est retiré avant
  reprise, réservé dans `max_height` et compté dans `tile_cap_count` ; à hauteur
  1 il est désactivé avec un warning. La reprise reste bornée à quatre
  compilations, s'arrête sur no-op ou budget dépassé et trace
  `retry_drop_events` / `retry_dropped_voxels` ; toute perte de source pendant
  une reprise rend le candidat inéligible. `compile_source_voxels` et
  `retained_source_voxels` distinguent cette mesure de la couverture du
  compilateur. Les mesures source et finale restent distinctes. La raison de
  sélection ne cite que les checks du candidat retenu.
- Réparation et contrat de benchmark : les compteurs `source_voxel_count`,
  `source_covered_count` et `source_gap_count` excluent le cap. À nombre
d'îlots égal, le classement compare les voxels source couverts et conservés en
  valeur absolue avant les gaps, sans utiliser le seul ratio de couverture.
  Réduire les îlots reste possible mais toute perte est dégradée. Les warnings
  précisent que la référence est post mirror-union éventuelle. Les manifestes de
  génération passent à `schema_version=2` pour versionner ces champs et options
  dynamiques.
- Catalogue et provenance : les IDs du runtime sont embarqués avec leurs
  dimensions ; des dimensions `.dat` manquantes hors catalogue produisent une
  erreur explicite. Les manifestes enregistrent les hash des catalogues, la
  disponibilité LDraw et les options de compilation. Les options dynamiques par
  prompt sont `null` dans le manifeste hybride, avec leur origine dans
  `option_sources` (`brief.colors` et `brief.symmetry is True`) ; la baseline
  fixe `preserve_colors=[]`, `preserve_symmetry_x=false` et
  `option_sources={}`.
- Références : les rejeux couvrent les modes legacy ET hybride ; la CI compare
  leurs résultats et résumés aux deux références versionnées dans
  `benchmarks/`.

### Mesures : vérifié et non vérifié

- **Vérifié dans les artefacts actuels** (2026-12-24 à 12:42 UTC, suite
  `tests/prompts.jsonl` de 37 prompts, commit `10086d4` dirty, hybride hors
  ligne `candidates=3, use_llm=false, seed=0`, manifestes `schema_version=2`) :
  sur les mêmes 31 prompts supportés, le `summary` `compiled-model-v2` donne
  31/31 checks objectifs contre 6/31 pour la baseline, une catégorie de 1,0
  contre 0,6452 et des couleurs de 1,0 contre 0,3871. Le strict final donne
  31/31 checks et le strict source 24/31. Ces checks ne sont pas des statuts : le brut hybride
  compte 28 `ok`, 3 `degraded` et 6 `failed`. `tree-01`, `tree-02` et
  `tree-03` sont dégradés pour `source_loss=true` (couvertures source
  0,980198, 0,946535 et 0,996078), malgré leurs checks stricts vrais.
  `diorama-02` est `ok` (mismatch final 0, couverture 1,0, 1580 pièces).
  Les six prompts sans gabarit échouent explicitement et aucune reprise n’a
  été nécessaire dans les candidats des références ; les chemins de reprise
  sont couverts par des tests forcés.
- **Aucune réduction de pièces revendiquée** : sur ce sous-ensemble apparié,
  `mean_pieces` augmente de 513,2581 à 539,6452 et la part dominante ne baisse
  que de 0,2075 à 0,2024. Le `mean_pieces` brut hybride de 452,1351 intègre les
  six échecs comme zéro pièce : ce n'est pas un gain. Le gain principal porte
  sur les contraintes, les couleurs et la catégorie.
- **Validation exécutée** : 532 tests réussis et 2 ignorés ; Ruff et mypy
  strict verts ; wheel installée depuis `/tmp` avec rejeu des 37 prompts
  identique à la référence sans LDraw ; compilateur 10/10 valide et identique
  avec/sans LDraw ; image et parcours Compose réel validés (401/200/200/422,
  options de compilation, préservation de symétrie et identité candidat /
  livrable, UID 1000, rootfs en lecture seule, artefacts et provenance
  présents). Audit : aucune autre vulnérabilité
  que l'exception Pillow documentée.
- **Non vérifié dans cette campagne interne** : aucun benchmark avec de vrais
  candidats LLM exécuté ; aucune évaluation humaine ou construction physique.
  La campagne BrickBench externe ultérieure est documentée séparément ci-dessus,
  sans VQA/ELO. Les features sémantiques du brief ne sont pas prouvées
  (`semantic_score=null`).

## 2026-11-14 — pain d'épice contre le château (v2.9)

- `scene.gingerbread_castle` : scène 48×48 avec château 32×32, colosse
  pain d'épice (glaçage, boutons, visage, bras au sol), deux gardes,
  cuve de lait renversée, jet/flaque et petit pain d'épice sur l'épaule.
- `scene.gingerbread`, `gingerbread_mini`, `milk_vat`.
- Modèle : 4 765 pièces, 100 %, 1 amas, stabilité 0,90, score 0,94 A ;
  8 vues + notice + BOM + `source.json`.
- `--shape gingerbread` ; 10/10 formes valides.

## 2026-11-14 — composeur de scènes (v2.8)

- `tools/scene.py` : API `Scene` (sol, cottage, personnage, arbre, étang,
  étal, tonneau, lampe, mur de fond) + `village()`.
- `shapes.diorama` n'est plus codé en dur : il compose via `Scene`.
- Personnages 4 studs (épaules, mains, yeux, bouche) au lieu de 2×2.
- Village 1 453 pièces, 100 %, 1 amas, 8 vues, score 0,93 A.
- `source.json` : provenance du build (forme, options, pipeline) à côté du
  `.ldr`, comme le `.py` de BrickAgent. Steps, notice et BOM restent liés.

## 2026-11-14 — scènes et matières (v2.7)

- **Composants** : `report.components` (taille, rôle socle/module/prop,
  stabilité propre, ancrage) et `--max-components` (1 = objet, 2–6 = scène).
  `quality.validity/score` acceptent une scène si chaque composant est stable.
- **Studs exposés** : `--studs F` remplace une fraction des tuiles de sommet
  par des plaques (même empreinte, même hauteur) ; le village utilise 0,20
  par défaut. Couverture et stabilité inchangées.
- Village 1 279 pièces, 8 vues, score 0,94 A.

## 2026-11-14 — reprise de BrickBench (v2.6)

- Étude de la galerie `?s=set` et du papier arXiv:2610.12452 dans
  `docs/BRICKBENCH_SET_GALLERY.md` (100 prompts, 17 `.mpd` analysés).
- **Banc 8 vues** (`tools/views.py`, `--views`) : planche contact, vue
  frontale, occupation, symétrie, contour, contrôle « dos non vide ».
- **Garde-fous** (`quality.design_flags`) : type dominant > 60 %, 1×1
  > 40 %, tuiles > 50 %, composants > 10, plancher 400, socle vide.
- **Variété** (`quality.variety`) : types, entropie, part du type dominant.
- `quality.validity` accepte `max_components` (préparation des scènes).
- **Village (diorama)** : 1 279 pièces, deux cottages, place, étang,
  marché, arbres, personnages brick-built, mur de fond crénelé ; 8 vues
  et notice. Un « Set » 400–4 000 pièces sur plaque de base.

## 2026-11-14 — remaniement

- Pipeline v1 (solver CP-SAT, blueprint IR, templates, clients LLM) déplacé
  dans `archive/v1/`, avec ses tests et son mode d'emploi.
- Anciens modèles et rendus dans `archive/models/` et `archive/renders/`.
- `tools/` ne contient plus que le pipeline v2 et l'infrastructure partagée.
- `out/` nettoyé (367 Mo → 81 Mo) ; `renders/` vidé et ignoré.
- README recentré sur la v2 ; historique et documentation v1 dans
  `archive/README.md`.

## v2.5 — les deux verrous

- **Cheese slopes 2 plaques** : `54200`/`85984`/`15068` sur les marches de
  2 plaques, complément en 1×1, correction de l'origine LDraw
  (`_BOTTOM_ORIGIN`) et de l'empreinte à 180°.
- **SNOT réel** : bannières 1×2 verticales tenues par le tenon latéral d'une
  `4070`, matrice complète, collision, export LDraw, BOM. Couche de
  décoration ; la structure reste la grille verticale.
- `--no-snot`, rapport `snot_banners` / `snot_extras` / `pieces_total`.

## v2.4 — sets détaillés

- Plaque de base 32×32 (`3811`) quand l'empreinte correspond.
- Corbeaux (`_cover_overhangs`) et re-pavage local (`_repair_gaps`) pour les
  débords, mâchicoulis et tours rondes.
- Pièces rondes 1×1 isolées (`3062b`/`6141`/`98138`).
- Château (3 600+ pièces) et maison (900+ pièces) enrichis.
- Rendu LeoCAD : aplatissement des étapes pour afficher le modèle complet.

## v2.3 — vision et SNOT prototype

- Depth Anything V2 ONNX (`tools/depth_onnx.py`), masque `--mask`.
- Prototype SNOT 3D (`tools/snot.py`), sous-ensembles dans la notice.
- Rebrickable, LPub3D.

## v2.2 — pentes et PDF

- Pentes 45/33, tiles, fondation 2D, réparation des débords.
- LPub3D installé/testé, `--pdf`.
- Hauteurs par pièce (`part_levels`).

## v2.1 — surface

- Pentes et tiles, plaques 2D, sous-ensembles, familles de connecteurs.

## v2 — volume → briques

- Pipeline `voxel.py` → `brickify.py` → `studs.py`/`stability.py` → notice.
- Garanties BrickBench : pièces réelles, zéro collision, zéro pièce
  flottante, un seul composant, stabilité.
- Formes procédurales, BOM, notice HTML, serveur web.

## v1 — blueprint + CP-SAT (archivé)

- Blueprint sémantique, solver OR-Tools CP-SAT, templates, génération LLM
  one-shot/script. Conservé dans `archive/v1/`.
