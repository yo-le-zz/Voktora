# Zone de test

Onglet « Zone de test » d'un projet.

1. **Nouvelle zone** copie le projet (sans `.git`, `node_modules`, environnements) dans les données du plugin.
2. **Ouvrir le dossier** : modifiez, changez une dépendance, cassez ce que vous voulez.
3. **Comparer** liste les fichiers ajoutés, modifiés et supprimés. **Reporter** copie les fichiers cochés dans
   l'original après confirmation ; ceux que l'original a aussi changés sont décochés par défaut. Les anciennes versions
   sont gardées à côté de la zone.
4. **Jeter la zone** la supprime.

La copie n'isole pas l'exécution : pour lancer un programme douteux, utilisez le plugin Sandbox.
