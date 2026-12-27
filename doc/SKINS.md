# Voktora skins

Un skin assemble une **disposition** de l'écran des projets, un **thème**, quelques **couleurs** et la place de la
**barre latérale**. Menu Paramètres → « Skins… », ou le bouton « Skins » de l'écran des projets.

| Skin | Principe |
|---|---|
| Sobre | cartes ou liste (par défaut) |
| Galaxie | étoiles en 3D avec logo : glisser pour tourner, molette, flèches ; en mode sélection on déplace les étoiles ; fiche à gauche, à droite ou masquée ; fond étoilé aucun, léger, normal ou dense |
| Bureau | fenêtres déplaçables et superposables, places mémorisées |
| Ville | un bâtiment par projet : hauteur selon le nombre de fichiers (plafonné à 400), lumières selon l'activité |
| Cockpit | clavier : ↑↓, Entrée, Espace, fiche du projet visé |
| Frise | du plus récemment modifié au plus ancien |

Chaque partie se retouche avant « Appliquer » : disposition, barre latérale, thème, style (doux, net, compact), pack
d'icônes (standard, contour, plein) et teinte, couleurs, mise en évidence du meilleur résultat de recherche.
« Catalogue en ligne… » installe les skins publiés dans `marketplace/skins/index.json` (branche `main`).
 « Enregistrer comme… » crée un skin personnel.

## Partager un skin

Un skin est un fichier JSON, **sans aucun code** : toute clé ou valeur inconnue est refusée.

```json
{"id": "mon-skin", "name": "Mon skin", "layout": "city", "sidebar": "right", "theme": "sobre",
 "style": "doux", "icons": "plein", "tint": "accent", "spotlight": true, "colors": {"blue": "#d9bd7a"}}
```

`layout` : `grid`, `galaxy`, `desk`, `city`, `cockpit`, `timeline`. `sidebar` : `left`, `right`, `hidden`.
`colors` (facultatif) : `blue` (accent), `base`, `mantle`, `text`. Les nouvelles dispositions arrivent avec Voktora.

L'interface classique n'a pas de dispositions : seuls le thème, les couleurs et la barre latérale s'y appliquent.
