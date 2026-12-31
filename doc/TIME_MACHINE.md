# Time machine

Page d'un projet → onglet **Snapshots** → « Time machine… ».

- Cochez l'enregistrement automatique : Voktora prend un point quand le projet a changé, à l'intervalle choisi (60 min par
  défaut). Rien n'est enregistré quand Voktora est fermé, et rien ne peut être retrouvé d'avant le premier point.
- Les snapshots manuels comptent aussi comme points.
- Choisissez une date : le dernier point **avant** elle est sélectionné, avec les fichiers ajoutés, modifiés ou retirés.
- « Reconstituer dans un dossier… » crée une copie ; l'original n'est jamais modifié.

Chaque point est une archive complète (sans `.git` ni les dossiers exclus des snapshots). Le plafond d'espace (500 Mo par
défaut) supprime les plus anciens points **automatiques** ; le dernier est toujours gardé.
