# Validation par construction physique

Ce document est un protocole à exécuter, **pas un rapport de builds déjà
réalisés**. Aucun build physique n'est prétendu dans la CI. Les 7 modèles
validés numériquement par BrickAgent dans
`benchmarks/brickbench-model-valid-offline-physical-gate.json` ne sont pas des
sets effectivement construits et ne remplacent pas les fiches ci-dessous.

## Échantillon minimal

Choisir des modèles qui exercent des mécanismes différents :

- `brick` : cas minimal ;
- `house` : murs, ouvertures et toit ;
- `castle` : tours, corbeaux et pentes ;
- `diorama` : plusieurs modules et plaque de base ;
- un modèle avec SNOT et cheese slopes ;
- un modèle importé depuis un `.ldr` tiers.

Enregistrer le commit, le hash du `.ldr`, la version du catalogue et le hash de
la notice pour chaque exemplaire.

## Fiche par build

1. Vérifier que chaque ligne de la nomenclature correspond à une pièce réelle
   dans la couleur indiquée.
2. Confier la notice à une personne qui n'a pas conçu le modèle.
3. Noter toute pièce manquante, collision, étape impossible ou ambiguïté.
4. Photographier les étapes fautives et le modèle terminé.
5. Soulever le modèle selon l'usage prévu et noter les pièces qui se détachent.
6. Consigner les corrections nécessaires dans un issue avec le hash du modèle.

## Critère de publication

Ne pas écrire « constructible physiquement validé » tant que la fiche n'est pas
remplie. En cas d'échec, corriger le validateur ou le catalogue et ajouter un
test de non-régression avant de renouveler le build.
