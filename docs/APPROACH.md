# Approche : génération hybride texte → set LEGO

Ce document décrit l’architecture **actuelle** de la génération par texte.
Le mode d’emploi est dans le README, les mesures et leurs définitions dans
`docs/BENCHMARK.md`. Il remplace les anciennes feuilles de route : seuls les
mécanismes présents et les artefacts réellement produits sont décrits ici.

## Schéma d’ensemble

```text
texte libre
   │
   ▼  A. BRIEF DÉTERMINISTE            src/legocad/brief.py   (sans LLM)
   │     catégorie, couleurs LDraw, dimensions max_width/max_height/max_depth,
   │     min_pieces/max_pieces, symétrie ; features « avec/sans » normalisées
   │     Une dimension n’est jamais convertie en budget de pièces.
   ▼
   B. CANDIDATS                        src/legocad/generation.py
   │     gabarits paramétriques (designs.py) et/ou LLM
   │     le LLM n’écrit que la DSL JSON {version: 1, ops: [...]} (dsl.py),
   │     strictement validée avant allocation ; jamais de code exécuté
   │     échecs visibles, aucun repli silencieux sur « house »
   ▼
   C. COMPILATION → CRITIQUE → SÉLECTION
         options         GenerateOptions → BrickifyOptions partagés avec la livraison
         brickify.py     volume → pièces ; couleurs du brief préservées par clean_colors
         voxel.from_model
         │               grille du MODÈLE COMPILÉ pour couleurs, dimensions, symétrie
         critic.py       valid, objective_checks, objective_score, design_score,
         │               semantic_score = null
         ▼
         meilleur selection_score parmi les candidats éligibles ;
         sinon degraded avec les contraintes du candidat retenu visibles ;
         sinon failed. Un candidat invalide n’est jamais présenté comme succès.
   │
   ▼
set LEGO : .ldr, notice, nomenclature, aperçus (make_model.py)
```

## Règles qui structurent le pipeline

1. **Le brief est déterministe et borné.** `Brief.from_prompt` est une
   heuristique de parsing sans LLM. Les contraintes objectives alimentent les
   checks du critique. Un nombre associé à une largeur, une hauteur ou une
   profondeur reste une dimension, même sans unité répétée ; il ne devient pas
   `min_pieces` ou `max_pieces`. Les features sémantiques ne sont pas des
   preuves géométriques : `semantic_score` reste `null`.
2. **Création et validation sont séparées, avec le même compilateur.** Les
   gabarits et le LLM produisent des volumes, pas des pièces. La conversion
   `GenerateOptions` → `BrickifyOptions` via `brickify.options_from_generate`
   est partagée entre l’évaluation des candidats et la livraison. Les couleurs
   explicites du brief sont exemptées de `clean_colors`, puis leur présence est
   revérifiée sur `voxel.from_model(model)` : une transformation ne peut pas
   créditer une contrainte que le `.ldr` final ne satisfait plus.
3. **Les écarts et échecs restent explicites.** Une catégorie sans gabarit,
   une clé provider absente, une erreur LLM ou de compilation est visible. Une
   feature structurelle interdite par le gabarit fait échouer le candidat au
   lieu d’être réintroduite silencieusement. Si la palette réelle écrase une
   couleur demandée, un warning le signale et le modèle final est mesuré. Le
   tronc du sapin suit la surface avant/arrière du cône à chaque niveau plutôt
   qu’un plan fixe.

## Modes et symétrie

| Mode | Candidats | Clé provider |
|---|---|---|
| Hors ligne (`--no-llm`) | jusqu’à `candidates` variantes de gabarits ; sans gabarit, échec explicite | non |
| Hybride (défaut) | un gabarit à l’échelle 1 **s’il existe** + `candidates` candidats LLM ; sans gabarit, LLM seul avec warning et aucun template factice | oui (`DEEPSEEK_API_KEY` ou `OPENAI_API_KEY`) ; sinon échecs LLM visibles |
| LLM seul (`--no-template`) | `candidates` candidats LLM | oui |

`--width` est une borne X maximale **conjunctive** avec celle du prompt : la
plus stricte des deux gagne.

`train-v2` est une exception assumée à la réduction de la cible : son enveloppe
reste fixe (24×13×8 seul, 35×13×8 avec wagon) et le module de critique mesure
la borne sur la grille et le modèle compilé. Une locomotive de 24 studs
satisfait ainsi `max_width=30` ; `max_width=20` produit un candidat `degraded`, pas un faux
échec de gabarit. `base`/`boiler`/`cab`/`chimney`/`wheels` sont structurels ;
`face`/`wagon`/`track` sont optionnels ; le wagon a un plancher continu,
quatre parois et un intérieur vide, et `track` est seulement peint sur le
châssis. Les catégories explicites priment sur les indices ambigus `engine`,
`trolley`, `minecart` et `wagon`, qui exigent un contexte ferroviaire. La
palette positionnelle avertit qu'un `color_present` ne lie pas une couleur à
un objet précis.

Quand une symétrie X est demandée, `mirror-union-x-v1` est une transformation
autorisée, pas une preuve de symétrie naturelle. Le brief active aussi
`BrickifyOptions.preserve_symmetry_x` : un nettoyage qui casserait les couleurs
miroir est ignoré, les réparations d’îlots suppriment des paires miroir et une
passe de pentes qui ajouterait une géométrie asymétrique est annulée. Ces
choix sont visibles dans `report_summary` ; le mode ne transforme pas une
grille asymétrique en grille symétrique à lui seul. Préserver les paires ne
garantit pas de préserver tout le volume : si une réparation retire des
voxels source, `removed_cells`, `retained_source_voxels`,
`coverage_vs_source` et `source_loss` le documentent, un warning est émis et
le résultat final est `degraded`, même lorsque ses checks objectifs sont vrais.
Les compteurs `source_voxel_count`, `source_covered_count` et
`source_gap_count` mesurent chaque passe hors cap. Le classement des réparations
prime la réduction des îlots ; à structure égale, il compare les nombres absolus
de voxels source couverts puis conservés, et enfin les gaps, jamais le seul
pourcentage de couverture. Un simple rétrécissement ne peut donc plus gagner ce
classement, tandis qu’une réparation structurelle coûteuse reste possible mais
dégradée.

Le cap de finition est retiré avant toute reprise pour éviter son empilement,
et une plaque est réservée dans la cible source quand `max_height` est fixé ;
`max_height=1` désactive le cap avec un warning. `tile_cap_count` enregistre le
cap réellement produit. Si la compilation dégrade encore la symétrie ou laisse
des gaps, on réapplique la transformation et on recompile, au plus **quatre
compilations au total**, avec arrêt anticipé si un budget de pièces ou de
dimensions est dépassé ou si la grille ne change pas. Les événements
`retry_drop_events` et le compteur `retry_dropped_voxels` rendent les pertes
entre passes visibles. L’échec final reste `degraded`. Un gate
`compile_coverage` de poids zéro rend inéligible une couverture
absente/incomplète, des gaps ou une perte de source pendant une reprise, sans
redéfinir `quality.validity` ni modifier les scores. La perte due aux
réparations de la passe compilée est traitée séparément : elle ne change pas
ce gate, mais impose le statut final `degraded`.

Trois mesures ne doivent pas être confondues :

- `summary` (`compiled-model-v2`) mesure la grille du modèle compilé pour les
  deux modes, avec la métrique historique de symétrie géométrique ≤ 0,05 ;
- `strict_*` mesure la **sortie finale compilée**, après transformations
  autorisées, avec symétrie X exacte couleurs comprises ;
- `natural_strict_*` mesure la **grille source avant mirror-union**, avec
  symétrie exacte. Elle ne décrit pas la sortie livrée après transformation.

La raison de sélection ne cite que les checks non satisfaits du candidat
retenu, jamais une union des échecs de tous les candidats.

## Limites assumées

- **Couverture** : hors ligne, `robot`, `animal` générique et `unknown`
  échouent explicitement. Le mode avec LLM est prévu pour ces cas, mais
  **aucun benchmark LLM réel n’a été exécuté**.
- **Catégorie** : dans le benchmark, `category_accuracy` compare la prédiction
  du classifieur (`legacy_category` pour la baseline, `Brief.category` pour
  l’hybride) à `expected.category`. Le `design_category` éventuellement choisi
  est enregistré séparément et ne participe pas à ce score. Ce n’est toujours
  pas une reconnaissance visuelle du modèle produit.
- **Sémantique** : `semantic_score` vaut toujours `null`. Une feature sans
  correspondant dans le gabarit produit un warning, jamais un faux check
  réussi ; le refus explicite d’une feature structurelle interdite est un échec
  de génération, pas une mesure sémantique.
- **Design** : `design_score` est une heuristique de variété/détails/
  lisibilité, pas une mesure de beauté humaine.
- **Catalogue et physique** : les IDs du runtime sont embarqués avec leurs
  dimensions ; hors catalogue, des dimensions `.dat` manquantes provoquent une
  erreur explicite plutôt qu’une empreinte inventée. Le validateur reste
  interne et simplifié ; charnières, axes, rotules et SNOT porteur ne sont pas
  modélisés. Aucune construction physique ni évaluation humaine n’a été réalisée.
- **Mesures** : les résumés `supported_*` ne remplacent pas les résumés bruts.
  Voir `docs/BENCHMARK.md` pour les périmètres, les chiffres actuels et leurs
  interprétations autorisées.
