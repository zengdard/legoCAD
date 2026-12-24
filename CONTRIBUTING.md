# Contribuer à legoCAD

## Environnement

```bash
uv sync --frozen --all-extras
uv run pytest tests -q
uv run ruff check src tools web tests
uv run mypy
uv run python tools/bench.py --shapes --strict
```

Benchmark de génération (suite versionnée `tests/prompts.jsonl`). Ces
commandes régénèrent volontairement les deux références ; pour un simple
contrôle, écrire les sorties dans `out/` afin de ne pas les écraser :

```bash
uv run legocad-generation-bench --mode legacy-heuristic \
  --suite tests/prompts.jsonl --json benchmarks/legacy-heuristic.json
uv run legocad-generation-bench --mode hybrid-offline \
  --suite tests/prompts.jsonl --candidates 3 --json benchmarks/hybrid-offline.json
```

Les wrappers dans `tools/` restent utilisables depuis un clone. Le package
installable se trouve dans `src/legocad` et expose aussi les commandes
`legocad`, `legocad-generate`, `legocad-bench`, `legocad-generation-bench`,
`legocad-brickbench`, `legocad-web` et `legocad-mcp`. Le benchmark externe
optionnel et ses dépendances lourdes sont documentés dans `docs/BRICKBENCH.md`.

## Règles de changement

- Une correction de sécurité ou de validité doit avoir un test de non-régression.
- Ne pas exécuter de code fourni par un utilisateur ou un LLM. Les générations
  utilisent la DSL JSON validée dans `legocad.dsl`.
- Toute limite de taille doit venir de `legocad.config` et être vérifiée avant
  une allocation coûteuse.
- Les noms utilisés dans des chemins passent par `safe_name` ou `resolve_inside`.
- Les mesures non effectuées restent `null` ; ne jamais les convertir en succès.
- Ne pas figer de métrique dans la documentation ou le CHANGELOG sans baseline
  reproductible : commande exacte, suite versionnée (hash dans le manifeste),
  configuration, hash des catalogues et commit associés. Toute modification du
  pipeline de génération impose de rejouer `legacy-heuristic` ET
  `hybrid-offline` et de comparer chaque rejeu à sa référence versionnée, à
  périmètre identique.
- `summary` suit `compiled-model-v2` sur la grille du modèle compilé pour les
  deux modes. Ne pas confondre `strict_*` (sortie finale compilée, symétrie X
  exacte couleurs comprises) et `natural_strict_*` (grille source avant
  mirror-union, symétrie exacte). Les résumés `supported_*` ne remplacent
  jamais le brut, et un échec compte pour zéro pièce dans les moyennes brutes.
- Ne pas casser une symétrie X demandée pendant le nettoyage, les réparations
  ou les finitions. Le cap compte dans `max_height` ; une couverture incomplète,
  des gaps ou des voxels source perdus pendant une reprise rendent le candidat
  inéligible via `compile_coverage` (poids zéro), sans redéfinir `valid`.
  Une réparation qui retire des voxels source reste autorisée mais doit exposer
  `removed_cells`, `coverage_vs_source` et `source_loss`, émettre un warning et
  produire un statut final `degraded` : ne jamais la présenter comme un succès
  intact parce que les autres checks passent.
- Conserver dans les rapports `compile_source_voxels`,
  `retained_source_voxels`, `retry_drop_events` et `retry_dropped_voxels` ;
  distinguer la couverture du compilateur de `coverage_vs_source`, qui mesure
  la première grille de compilation conservée dans le modèle final. Conserver
  aussi `source_voxel_count`, `source_covered_count` et `source_gap_count` hors
  cap pour chaque passe.
- Ne pas classer une réparation sur le seul pourcentage `coverage` : à nombre
  d’îlots égal, comparer les voxels source couverts et conservés en valeur
  absolue avant les gaps. Un gain obtenu uniquement en rétrécissant le
  dénominateur est un défaut, pas une amélioration.
- Enregistrer les options de compilation et les différences intentionnelles
  entre pipelines dans les manifestes ; ne pas présenter leur comparaison comme
  une ablation du routage. Toute évolution du contrat des artefacts impose de
  mettre à jour `BENCHMARK_SCHEMA_VERSION`, de documenter le changement et de
  régénérer les deux références.
- Pour BrickBench, conserver des compteurs distincts pour génération,
  conversion et validité amont. Ne jamais transformer une mesure VQA/ELO non
  exécutée en zéro ou en succès, et ne pas comparer `valid_rate` aux taux des
  benchmarks internes. Tout changement de commit, de hash des tâches, de
  `verify.py` ou de protocole crée une nouvelle baseline.
- Mettre à jour README, CHANGELOG et les manifestes lorsque le contrat change.
- Ne pas committer de clés, prompts privés, uploads ou artefacts de `out/`.

## Validation avant pull request

- tests unitaires et API ;
- génération CLI en JSON parsable (`legocad-generate ... --json`) ;
- benchmark strict du compilateur ;
- si l'adaptateur BrickBench change, test d'intégration réel optionnel de
  `tests/test_brickbench.py` dans l'environnement épinglé du guide ;
- rejeu des benchmarks legacy ET hybride si le pipeline de génération change,
  avec comparaison aux deux références versionnées dans `benchmarks/` (la CI
  effectue également cette comparaison) et JSON conservés comme artefacts ;
- résultats de validation documentés seulement après l’exécution finale ; tout
  total de tests dans `CHANGELOG.md` ou `docs/BENCHMARK.md` doit être daté,
  associé à l’état exact vérifié et mis à jour après une nouvelle campagne :
- build Docker et démarrage non-root lorsque Docker est disponible ;
- documentation des limites et des validations externes non réalisées.
