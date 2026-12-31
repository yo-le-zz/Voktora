# CI en local

Page d'un projet → « CI en local… ». Les fichiers de `.github/workflows` sont lus et les problèmes listés, même sans
Docker. Avec Docker, chaque tâche s'exécute dans un conteneur, sur une **copie** neuve du projet, après confirmation.

| Ce qui est reproduit | Ce qui ne l'est pas |
|---|---|
| étapes `run` (bash, sh, python), `env`, `working-directory`, `needs`, matrice (6 combinaisons au plus) | actions tierces, sauf checkout, setup-python / node / go / java / uv et les chaînes Rust |
| images Linux pour Python, Node, Go, Java, Rust ; Ubuntu sinon | Windows et macOS |
| | secrets, expressions `github.*`, conditions `if`, services (bases de données…) |

Les conteneurs reçoivent seulement la copie du projet : ni votre dossier personnel, ni vos variables d'environnement, ni
le socket Docker. Ils ont accès au réseau sauf si vous décochez l'option. N'exécutez que les workflows de projets de
confiance. Un succès ici ne garantit pas un succès sur GitHub.
