# Avis de sécurité des dépendances

## CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 — Pillow

Constat vérifié le **2026-12-23** via l'API OSV officielle :

- versions affectées : jusqu'à Pillow 13.0.0 incluses ;
- problème : division ou modulo `ImageMath` sur un entier `INT32_MIN` avec
  `-1`, pouvant provoquer un SIGFPE avec une image mode `I` malveillante ;
- correctif amont : PR python-pillow/Pillow#10641 et commit
  `f1d7ae17507a9131ee5f7599dd045a6ef4d40e08` ;
- au 2026-12-23, PyPI indique toujours 13.0.0 comme dernière version et ne
  propose aucun fichier 13.1.0. `pip-audit` ne connaît donc aucune version
  corrective installable.

Sources : [OSV](https://osv.dev/vulnerability/GHSA-rr9w-vmjp-9cg9),
[avis GitHub](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9),
[PR amont](https://github.com/python-pillow/Pillow/pull/10641).

### Applicabilité à legoCAD

Le chemin vulnérable n'est pas utilisé par le code actuel :

- aucun appel à `PIL.ImageMath` ou `lambda_eval` dans le runtime ;
- les uploads Web acceptent uniquement PNG, JPEG et WebP, pas TIFF ;
- le conteneur est non-root et borné en CPU/mémoire.

Cela réduit l'exposition mais ne supprime pas le CVE de la dépendance. Une
future utilisation d'`ImageMath` ou l'acceptation de TIFF mode `I` devra
réévaluer ce document.

### Contrôles et suivi

- `tests/test_security_advisories.py` verrouille l'absence d'`ImageMath` et
  le refus des suffixes TIFF dans le serveur.
- La CI exécute `pip-audit` avec une exception **nominative** pour ce GHSA,
  jamais une désactivation globale. Tout autre CVE fait échouer le job.
- À la prochaine release Pillow, mettre à jour `uv.lock`, relancer les tests
  et supprimer l'exception lorsque l'avis indique une version corrective.
