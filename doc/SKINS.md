# Voktora skins

Un skin assemble une **disposition** de l'écran des projets, un **thème**, quelques **couleurs** et la place de la
**barre latérale**. Menu Paramètres → « Skins… », ou le bouton « Skins » de l'écran des projets.

| Skin | Principe |
|---|---|
| Sobre | cartes ou liste (par défaut) |
| Galaxie | étoiles en 3D regroupées par langage : glisser, molette, flèches |
| Bureau | fenêtres déplaçables et superposables, places mémorisées |
| Ville | un bâtiment par projet : hauteur selon le nombre de fichiers (plafonné à 400), lumières selon l'activité |
| Cockpit | clavier : ↑↓, Entrée, Espace, fiche du projet visé |
| Frise | du plus récemment modifié au plus ancien |

Chaque partie se retouche avant « Appliquer » ; « Enregistrer comme… » crée un skin personnel.

## Partager un skin

Un skin est un fichier JSON, **sans aucun code** : toute clé ou valeur inconnue est refusée.

```json
{"id": "mon-skin", "name": "Mon skin", "layout": "city", "sidebar": "right", "theme": "sobre",
 "colors": {"blue": "#d9bd7a"}}
```

`layout` : `grid`, `galaxy`, `desk`, `city`, `cockpit`, `timeline`. `sidebar` : `left`, `right`, `hidden`.
`colors` (facultatif) : `blue` (accent), `base`, `mantle`, `text`. Les nouvelles dispositions arrivent avec Voktora.

Les skins ne contiennent pas encore de pack d'icônes ni de style de widgets, et il n'y a pas de catalogue en ligne.
L'interface classique n'a pas de dispositions : seuls le thème, les couleurs et la barre latérale s'y appliquent.
