# Galerie de rendus legoCAD

Les images ci-dessous sont des **rendus LeoCAD de fichiers LDraw**, pas des photographies de constructions physiques. Chaque planche présente huit angles ; la bordure jaune marque la vue de référence.

## Wagon ouvert : avant/après

![Comparaison du wagon plein train-v1 et du wagon ouvert train-v2 à 45 degrés](images/legoCAD-gallery/wagon-comparison.png)

Même prompt : `un train rouge avec un wagon et un visage sans rails`.

| Version | Voxels | Pièces | Couverture | Stabilité | Vérification BrickAgent |
| --- | ---: | ---: | ---: | ---: | --- |
| `train-v1`, wagon plein | 2 086 | 368 | 1,0 | 0,90 | valide |
| `train-v2`, wagon ouvert | 1 862 | 367 | 1,0 | 0,90 | valide |

Le wagon v2 a un plancher continu, quatre parois et un intérieur réellement vide. Le volume diminue de **224 voxels (−10,7 %)**, mais le pavage des parois ne fait gagner qu’**une pièce**. Ce n’est donc pas une forte optimisation du nombre de pièces ; c’est avant tout une amélioration de lisibilité.

Preuves : [`benchmarks/train-wagon-open-comparison.json`](../benchmarks/train-wagon-open-comparison.json), SHA-256 `b21e3fcb42c1823ae68d0714135caf3a04fad85f8991b02f3dccff8daa7fee4e`.

## Huit vues du train v2

![Huit vues du train avec wagon ouvert](images/legoCAD-gallery/train-wagon-v2-contact.png)

La version précédente reste disponible pour comparaison :

![Huit vues du train avec wagon plein](images/legoCAD-gallery/train-wagon-v1-contact.png)

## Autres gabarits

### Maison — 773 pièces, génération interne `ok`

![Huit vues de la maison](images/legoCAD-gallery/maison-contact.png)

### Fusée — 239 pièces, génération interne `ok`

![Huit vues de la fusée](images/legoCAD-gallery/fusee-contact.png)

### Voiture — 247 pièces, génération interne `ok`

![Huit vues de la voiture](images/legoCAD-gallery/voiture-contact.png)

Seules les deux versions du wagon ont été comparées avec l’oracle BrickAgent dans le rapport ci-dessus. Les trois autres sets ont une validation interne `ok`, sans verdict externe individuel revendiqué ici.

## Galerie locale complète

Le répertoire ignoré par Git `renders/legoCAD-gallery/` contient **46 PNG**, les LDR, les générations et les métriques de silhouette. Ouvrir :

```text
renders/legoCAD-gallery/index.html
```

Son `manifest.json` référence 69 fichiers avec leurs tailles et SHA-256. Les six images de cette page sont copiées dans `docs/images/legoCAD-gallery/` et incluses dans le sdist ; les 46 PNG complets restent des artefacts locaux.

## Reproduire un rendu

Depuis le clone, avec LeoCAD installé via Flatpak :

```bash
PYTHONPATH=src .venv/bin/python -m legocad.generation_cli \
  "un train rouge avec un wagon et un visage sans rails" \
  --name train-wagon-open --no-llm --candidates 1 \
  --max-pieces 400 --gate-max-pieces --no-render --no-notice --json \
  > /tmp/train-wagon-open.json

LDR=$(python -c 'import json; print(json.load(open("/tmp/train-wagon-open.json"))["ldr"])')
PYTHONPATH=src .venv/bin/python -m legocad.views \
  --ldr "$LDR" --out renders/legoCAD-gallery/train-wagon-v2 \
  --n 8 --size 1024 --lat 20
```

Le lanceur autorise explicitement `/tmp` en plus de `--filesystem=host` : les rendus fonctionnent ainsi depuis un `LEGOCAD_HOME` temporaire.

## Benchmark et limites

Le run complet `train-v2` conserve **19/100 valides**, 0 invalide et 81 `no_template`. Ses lignes sont identiques à `train-v1` hors durées de vérification ; seuls les hashes de `shapes.py`, `designs.py` et `render.py` changent dans le manifeste. Artefact : [`benchmarks/brickbench-model-valid-train-v2.json`](../benchmarks/brickbench-model-valid-train-v2.json), SHA-256 `35498320149a452f065990ca90aa16ca81b5d38400947a044b41e222f4ba2aef`.

Les métriques de silhouette décrivent le cadrage et la forme, pas la beauté ou la fidélité au prompt. VQA, ELO et `semantic_score` ne sont pas exécutés.
