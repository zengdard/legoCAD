# Protocole de benchmark

Deux bancs distincts vivent dans ce dépôt :

- **benchmark de génération** (`legocad-generation-bench`) : compare des modes
  de génération texte → set sur la suite versionnée `tests/prompts.jsonl`
  (37 prompts) ;
- **benchmark du compilateur** (`legocad-bench`, ex-`tools/bench.py`) : mesure
  les formes procédurales (couverture, stabilité, validité).

Aucun de ces bancs n’est une évaluation esthétique humaine ni une construction
physique.

---

## 1. Benchmark de génération sur `tests/prompts.jsonl`

### Commandes et références

```bash
uv sync --frozen --all-extras

# Baseline : ancien classificateur par mots-clés + compilateur actuel.
uv run legocad-generation-bench --mode legacy-heuristic \
  --suite tests/prompts.jsonl --json benchmarks/legacy-heuristic.json

# Hybride hors ligne : gabarits paramétriques + critique déterministe.
uv run legocad-generation-bench --mode hybrid-offline \
  --suite tests/prompts.jsonl --candidates 3 --json benchmarks/hybrid-offline.json
```

Ces commandes régénèrent volontairement les références. Pour un contrôle sans
les écraser, écrire les JSON dans `out/`. Chaque manifeste enregistre la date,
le hash SHA-256 de la suite, les hash des catalogues, la disponibilité de la
bibliothèque LDraw, le runtime, le commit Git et son état *dirty*, la
configuration et le schéma de métriques.

Le contrat courant des deux manifestes de génération est
**`schema_version=2`** : v1 correspond aux mesures initiales ; v2 formalise les
options dynamiques, les compteurs source hors cap, les pertes de reprise et la
distinction `source_loss` / contrôles stricts. Les schémas de provenance et du
benchmark compilateur sont versionnés séparément.

Les options `BrickifyOptions` sont enregistrées dans les deux manifestes. La
baseline fixe `preserve_colors=[]`, `preserve_symmetry_x=false` et
`option_sources={}`. Dans le manifeste hybride, ces deux options valent `null`
parce qu’elles dépendent du prompt ; `option_sources` donne alors leur origine :
`preserve_colors` vient de `brief.colors` et `preserve_symmetry_x` de
`brief.symmetry is True`. Les options effectivement utilisées par le candidat
retenu restent dans ses métadonnées ; les compteurs de compilation sont dans
son `report_summary`. Il s’agit d’une comparaison de pipelines complets,
**pas d’une ablation du routage**. La baseline n’effectue pas de recherche de
candidats ; la configuration hybride (`candidates`, `use_llm`, seed) est
enregistrée séparément.

Les IDs du runtime sont embarqués avec leurs dimensions nominales et les bornes
réelles `bounds_ldu` utilisées par l'export ; la provenance des mesures épinglées
est enregistrée dans le catalogue. Pour une pièce hors catalogue, des dimensions
ou bornes `.dat` manquantes produisent une erreur explicite, jamais une pose
inventée. Les rejeux de référence couvrent les modes legacy ET hybride ; le
workflow CI compare leurs résultats et
résumés aux deux fichiers `benchmarks/legacy-heuristic.json` et
`benchmarks/hybrid-offline.json`.

Validation associée à l’état final de ces artefacts : **639 tests réussis et
2 ignorés**, Ruff vert sur les fichiers touchés et mypy strict vert sur 13
modules. Les deux tests BrickAgent réels passent séparément ; le benchmark
externe et sa baseline sont documentés dans `docs/BRICKBENCH.md`. La wheel
installée depuis `/tmp` rejoue les 37 prompts à l’identique sans LDraw après
normalisation des
métadonnées variables. Le compilateur produit 10/10 modèles valides et des
résultats identiques avec/sans LDraw hors durées. Le parcours Compose réel
valide aussi les options de compilation, la préservation de symétrie et
l’identité candidat / livrable, les réponses 401/200/200/422, le fonctionnement
non-root en lecture seule et la présence des artefacts et de la provenance.

### Résumés et définitions

Le mode `hybrid-offline` écrit six résumés. Dans les deux modes, `summary`
utilise le schéma **`compiled-model-v2`** ; dans l’hybride, `supported_summary`
applique la même mesure au sous-ensemble supported. Les contrôles de couleurs,
dimensions et symétrie utilisent la grille obtenue par `voxel.from_model(model)`,
pas la grille brute avant compilation.

| Clé | Périmètre | Grille et contrôle de symétrie |
|---|---|---|
| `summary` | 37 prompts, **brut** | modèle compilé ; géométrie seule, seuil ≤ 0,05 |
| `supported_summary` | 31 prompts avec gabarit | identique à `summary`, sur le sous-ensemble supported |
| `strict_summary` | 37 prompts, **brut** | **sortie finale compilée**, après transformations autorisées ; X exact, couleurs comprises |
| `strict_supported_summary` | 31 prompts avec gabarit | identique à `strict_summary`, sur le sous-ensemble supported |
| `natural_strict_summary` | 37 prompts, **brut** | **grille source avant mirror-union** ; X exact |
| `natural_strict_supported_summary` | 31 prompts avec gabarit | identique à `natural_strict_summary`, sur le sous-ensemble supported |

Dans `natural_strict_*`, seul le check de symétrie est repris sur la grille
source ; les autres mesures restent celles de la sortie compilée. Ces résumés
ne doivent donc jamais être confondus avec `strict_*`, qui mesure le résultat
final livré.

Pour les prompts dont `Brief.symmetry is True`, l’hybride active
`preserve_symmetry_x` dans `BrickifyOptions`. Le nettoyage qui casserait les
couleurs miroir est ignoré, les réparations suppriment des paires miroir et
les pentes asymétriques sont annulées. Le cap réel est retiré avant une reprise,
réservé dans le budget `max_height` et compté dans `tile_cap_count` ; à
`max_height=1`, il est désactivé avec un warning. Ces options et les compteurs
de réparation sont enregistrés dans les manifestes, les rapports et les
`report_summary` des candidats selon leur périmètre.

Préserver les paires miroir ne garantit pas de préserver tout le volume. Une
réparation d’îlots reste autorisée, mais si elle retire des voxels source, le
résultat n’est pas blanchi : `removed_cells`, `retained_source_voxels`,
`coverage_vs_source` et `source_loss` le documentent, un warning est émis et le
statut final devient `degraded`, même si tous les checks objectifs sont vrais.

Les reprises sont bornées à quatre compilations et s’arrêtent sur budget
dépassé ou grille inchangée. `retry_drop_events` trace chaque passage dans les
métadonnées et le rapport complet ; `retry_dropped_voxels` compte les cellules
uniques de la première source perdues au cours de ces reprises.
`compile_source_voxels` désigne la première grille de compilation après
normalisation et transformation miroir éventuelle. `coverage_vs_source` est la
part de ces cellules encore présente dans la grille finale évaluée : elle est
distincte de `coverage`, qui est le rapport de constructibilité du compilateur.
Les warnings de perte reprécisent que leur référence est post mirror-union
éventuelle.

Pour chaque passe, `source_voxel_count`, `source_covered_count` et
`source_gap_count` mesurent la grille **hors cap** ; les deux derniers compteurs
s’additionnent pour retrouver le premier. Le classement d’une réparation
maximise d’abord la réduction des îlots, puis, à nombre d’îlots égal, le nombre
absolu de voxels source couverts, la source conservée et la réduction des gaps.
Il n’utilise plus le pourcentage `coverage` : rétrécir une grille ne peut donc
pas améliorer ce classement à structure égale. Réduire les îlots peut toutefois
encore coûter des voxels ; cette perte reste visible et impose `degraded`.

Définitions communes :

- `valid` : porte de constructibilité interne (`quality.validity`) — pièces
  connues, zéro collision, appuis et stabilité simplifiés. Oracle
  `legocad-internal`, pas une preuve physique universelle.
- `category_accuracy` : comparaison de la **prédiction du classifieur** à
  `expected.category` — `legacy_category(prompt)` pour la baseline,
  `Brief.category` pour l’hybride. Le `design_category` est enregistré
  séparément et ne participe pas à ce score. Ce n’est pas une reconnaissance
  visuelle.
- `color_compliance` : chaque couleur LDraw attendue est présente dans la
  grille mesurée. Les couleurs du brief sont préservées pendant `clean_colors`,
  puis revérifiées sur le modèle final.
- `budget_compliance` : `max_pieces` respecté. Une contrainte absente est
  vacuement satisfaite ; une borne de dimension n’est pas convertie en budget
  de pièces.
- `compile_coverage` : gate d’éligibilité de poids zéro sur le rapport compilé ;
  une couverture absente/inférieure à 1, des `gap_count>0` ou des
  `retry_dropped_voxels>0` rendent le candidat inéligible, sans changer `valid`
  ni les scores. Il ne fait pas partie des checks `summary`/`strict_*` ci-dessus.
  La perte `source_loss` due aux réparations de la passe compilée est un signal
  distinct : elle impose le statut final `degraded`, sans redéfinir ce gate.
- `all_objective_checks` : nombre de prompts dont tous les checks du résumé
  considéré sont vrais. **Ce compteur ne compte pas les statuts `ok`** : un
  résultat `degraded` pour `source_loss` peut donc y être inclus.
- `mean_pieces`, `mean_types`, `mean_dominant_share` : moyennes sur le
  périmètre à partir du modèle et du rapport compilés. **Dans les résumés
  bruts, un échec compte pour zéro pièce et zéro type.**

### Pourquoi `supported_summary` ne remplace pas `summary`

Les résumés `supported_*` excluent les catégories sans gabarit. Retirer ces
échecs d’un seul côté biaise la comparaison avec la baseline. Le résumé **brut**
reste donc la comparaison directe ; le sous-ensemble apparié, constitué des
mêmes 31 prompts des deux côtés, isole ensuite l’effet du mode de génération à
périmètre identique. Les deux lectures sont nécessaires.

La suite figée de 37 prompts ne contient **aucun prompt `train`** : les
`category_accuracy` ci-dessous ne mesurent donc pas cette nouvelle catégorie.
Ses alias et cas ambigus sont couverts par les tests unitaires, et ses dix
prompts BrickBench externes par `benchmarks/brickbench-model-valid-train-v2.json`
(l’artefact `train-v1` est conservé). Le prompt personnalisé avec wagon ouvert,
absent des 100 tâches épinglées, est mesuré séparément dans
`benchmarks/train-wagon-open-comparison.json`. Ces artefacts mesurent uniquement
la validité physique, pas une exactitude sémantique ; les artefacts internes
historiques restent inchangés.

### Mesures dans les artefacts actuels

Contexte : artefacts du 2026-12-24 à 12:42 UTC, suite
`tests/prompts.jsonl` (sha256 `69edaae8…f24d`), commit `10086d4` *dirty*,
configuration hybride `candidates=3, use_llm=false, seed=0`. Les valeurs
hybrides sont celles de `benchmarks/hybrid-offline.json`. La baseline appariée
est recalculée depuis les `results` de `benchmarks/legacy-heuristic.json` en
retirant les six `unsupported_ids` de l’hybride ; la baseline ne possède pas de
résumé `supported` propre.

**Brut, 37 prompts — `summary` `compiled-model-v2` :**

| Métrique | baseline legacy | hybride hors ligne |
|---|---:|---:|
| valid | 37/37 | 31/37 |
| category_accuracy | 0,5405 | 0,8378 |
| color_compliance | 0,3784 | 0,8649 |
| budget_compliance | 0,9189 | 0,8378 |
| all_objective_checks | 6/37 | 31/37 |
| mean_pieces | 584,2432 | 452,1351 ⚠ |
| mean_types | 29,1892 | 23,1622 |
| mean_dominant_share | 0,2134 | 0,1695 |

⚠ Le `mean_pieces` brut hybride de **452,1351** n’est **pas un gain** : les six
échecs comptent pour zéro pièce et tirent la moyenne vers le bas. La même
prudence s’applique aux autres moyennes brutes.

**Sous-ensemble apparié : les mêmes 31 prompts supportés des deux côtés —
`summary` `compiled-model-v2` :**

| Métrique | baseline legacy recalculée | hybride `supported_summary` |
|---|---:|---:|
| valid | 31/31 | 31/31 |
| category_accuracy | 0,6452 | 1,0000 |
| color_compliance | 0,3871 | 1,0000 |
| budget_compliance | 0,9677 | 1,0000 |
| all_objective_checks | 6/31 | 31/31 |
| mean_pieces | 513,2581 | 539,6452 |
| mean_types | 27,8710 | 27,6452 |
| mean_dominant_share | 0,2075 | 0,2024 |

**Ne pas confondre les contrôles de symétrie hybride**
(`all_objective_checks`) :

| Résumé | Brut, 37 prompts | Supported, 31 prompts | Sens |
|---|---:|---:|---|
| `summary` | 31/37 | 31/31 | modèle compilé, géométrie ≤ 0,05 |
| `strict_summary` | 31/37 | 31/31 | sortie finale, X exact couleurs comprises |
| `natural_strict_summary` | 24/37 | 24/31 | source avant mirror-union, X exact |

Ainsi, le 31/31 du `summary` supported et le 31/31 du strict final ne
signifient ni 31/31 en symétrie naturelle ni 31 résultats `ok` : sept
transformations miroir sont nécessaires et trois arbres sont dégradés pour
perte de source dans l’artefact courant.

### Statuts, transformations et échecs visibles

Le brut hybride compte **28 `ok`, 3 `degraded` et 6 `failed`**.
`symmetry_transformed_ids` enregistre les transformations `mirror-union`
appliquées, pas une liste d’échecs naturels : `house-03`, `castle-03`,
`spaceship-03`, `car-02`, `tree-02`, `animal-02` et `diorama-02`.
`rocket-03` n’y figure pas : sa grille source est déjà exactement symétrique
dans l’artefact courant.

Les trois résultats dégradés sont les suivants ; leurs checks stricts sont tous
vrais, mais la réparation a retiré une partie de la source :

| ID | Statut | Candidat retenu | `removed_cells` | `coverage_vs_source` |
|---|---|---|---:|---:|
| `tree-01` | `degraded` | `template-0` | 20 | 0,980198 |
| `tree-02` | `degraded` | `template-0` | 54 | 0,946535 |
| `tree-03` | `degraded` | `template-1` | 2 | 0,996078 |

**`diorama-02`**, qui était encore dégradé dans une version précédente, est
maintenant `ok` après **une compilation** : mismatch final **0,0**, couverture
**1,0**, `coverage_vs_source=1,0`, zéro gap, **1580 pièces** dans son budget de
3000 et taille **32×22×32**. Sa symétrie naturelle reste distincte
(`natural_symmetry_mismatch=0,433778`) : le résultat final vient bien de la
transformation miroir, pas d’une prétendue symétrie du gabarit source. Les
finitions qui cassaient la symétrie sont annulées et comptées dans
`slopes_skipped_symmetry`.

Aucun des **53 candidats compilés** des références actuelles ne contient
d’événement de reprise : `retry_drop_events=[]` et `retry_dropped_voxels=0`.
Les candidats en échec avant compilation n’ont pas ces champs. Les chemins de
reprise, leurs budgets, les no-op et les pertes de source sont couverts par des
tests forcés ; la suite de référence ne démontre donc pas ces chemins en
conditions naturelles.

`unsupported_ids` reste : `robot-01`, `robot-02`, `robot-03`, `animal-03`,
`other-01`, `other-02`. Ces prompts n’ont pas de gabarit hors ligne et échouent
explicitement ; ils ne sont ni remplacés par `house` ni retirés des résumés
bruts. Le mode avec LLM est prévu pour ces cas, mais **aucun benchmark LLM réel
n’a été exécuté**.

### Interprétation prudente

- Le gain principal mesuré sur le sous-ensemble apparié porte sur les
  **checks objectifs**, les **couleurs** et la **catégorie prédite** : 31/31
  contre 6/31 en `summary`, couleurs 1,0000 contre 0,3871 et catégorie 1,0000
  contre 0,6452. Ce n’est pas un facteur 100 et ce 31/31 inclut trois statuts
  `degraded` explicitement documentés.
- **Aucune réduction du nombre de pièces n’est revendiquée** : sur ce même
  sous-ensemble, `mean_pieces` augmente de **513,2581 à 539,6452**.
- La part du type dominant ne baisse que de **0,2075 à 0,2024** sur le
  sous-ensemble apparié. La baisse brute de 0,2134 à 0,1695 inclut les six
  échecs à zéro et ne constitue pas une preuve de variété.
- `budget_compliance` brut baisse de 0,9189 à 0,8378 parce que les six échecs
  comptent comme non satisfaits ; sur le sous-ensemble apparié, il passe de
  0,9677 à 1,0000.
- `category_accuracy` compare des prédictions de classifieurs, pas des
  reconnaissances visuelles. `semantic_score` reste `null` ; `design_score`
  est une heuristique interne, pas une beauté humaine.
- Aucune construction physique, évaluation humaine ou baseline externe n’a été
  réalisée.

---

## 2. Benchmark du compilateur (formes procédurales)

```bash
uv run legocad-bench --shapes --strict --json out/bench.json
# ou depuis un clone : python3 tools/bench.py --shapes --strict
```

Le fichier JSON contient un `manifest` et les `results`. Le manifeste enregistre
la version, le commit Git, l’état dirty, Python, la plateforme, les hash des
catalogues, la configuration du compilateur et les limites.

L’oracle est explicitement nommé `legocad-internal`. Un résultat « valide »
signifie que le modèle satisfait le contrat implémenté dans ce dépôt. Ce n’est
ni une preuve physique universelle, ni une comparaison avec un système externe.

### Reproductibilité

1. Partir d’un commit propre et tagué.
2. Installer l’environnement verrouillé avec `uv sync --frozen --all-extras`.
3. Exécuter deux fois le benchmark et comparer `results` en excluant uniquement
   `seconds`, `created_at` et les métadonnées d’exécution variables.
4. Conserver le JSON comme artefact de CI et l’associer au commit testé.
5. Ne jamais comparer des durées produites sur des machines différentes sans
   enregistrer le matériel et la charge système.

---

## 3. Protocole pour une évaluation externe

Pour publier une affirmation comparative, utiliser un protocole séparé :

- jeu de données versionné, avec licence et hash ;
- ensemble de développement et ensemble de test disjoint ;
- mêmes prompts, catalogue de pièces, limites et métriques pour chaque système ;
- au moins une baseline déterministe et, si pertinent, les systèmes publiés
  dans les papers cités ;
- résultats bruts, pas seulement une moyenne ;
- ablations du compilateur, du validateur et du mode LLM ;
- analyse des échecs et intervalles de confiance lorsque la taille le permet.

Aucune baseline externe n’est fournie par ce dépôt tant que cette expérience
n’a pas réellement été exécutée.

## 4. Revue humaine

Faire évaluer des modèles anonymisés par des constructeurs qui ne connaissent
pas leur origine. Mesurer au minimum :

- resemblance au brief ;
- esthétique et variété des pièces ;
- clarté de la notice ;
- difficulté et durée de construction ;
- défauts structurels observés.

Publier la grille, le nombre d’évaluateurs, les consignes et les désaccords.
Aucune revue humaine de ce type n’a été menée à ce jour.
