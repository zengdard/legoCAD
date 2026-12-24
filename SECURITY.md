# Sécurité

## Versions soutenues

La branche de durcissement `prof/production-hardening` prépare la version 3.0.
Les versions 2.x qui exécutent du Python fourni par un LLM ne doivent pas être
exposées à des utilisateurs non fiables.

## Déploiement

- Écouter sur `127.0.0.1` par défaut.
- Définir `LEGOCAD_API_TOKEN` pour protéger les générations ; il est requis
  par le Compose fourni et par tout bind non-loopback.
- Utiliser un reverse proxy avec TLS, authentification et rate limiting pour
  toute exposition externe, y compris sur `/out/` et `/gallery/`. Les URL de
  fichiers sont des capabilities aléatoires, pas un contrôle d'accès complet.
- Conserver le conteneur non-root, `read_only`, `cap_drop: ALL` et
  `no-new-privileges`.
- Ne jamais monter la bibliothèque LDraw ou des secrets en écriture dans le
  conteneur de génération.

## Signaler une vulnérabilité

Ouvrir une issue minimale sans exploit destructeur ni secret, ou contacter le
mainteneur par un canal privé. Inclure la version, le commit, les étapes de
reproduction et l'impact estimé. Ne pas publier de détails tant qu'un correctif
n'est pas disponible.
