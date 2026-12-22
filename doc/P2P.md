# 🔐 Partage chiffré entre utilisateurs (P2P)

Deux utilisateurs de Voktora — chacun chez soi — peuvent **discuter** et **synchroniser un projet** de façon chiffrée de
bout en bout, sans serveur intermédiaire. (La synchronisation de VOS propres PC est un autre module : `doc/SYNC.md`.)

Menu **Outils → 🔐 Partage chiffré entre utilisateurs…**

## Mise en route

1. **Mon identité** : copiez votre *identité* (`voktora-id1:…`) et donnez-la à l'autre personne par n'importe quel canal.
   Cochez « Accepter les connexions de mes contacts » (port 47830 par défaut).
2. **Contacts → Ajouter** : collez son identité, donnez-lui un nom, indiquez son adresse `hôte:port`.
   Elle fait de même avec la vôtre.
3. **Contacts → Vérifier** : comparez le **nombre de sécurité** (30 chiffres) de vive voix ou par un autre canal. S'il est
   identique des deux côtés, personne ne s'est glissé dans l'échange de clés.
4. **Contacts → Se connecter** (les deux doivent être en ligne), puis **Projets partagés → Partager un projet…**.

## Ce qui est protégé, et comment

| Sujet | Mécanisme |
|---|---|
| Identité | Clé Ed25519 par utilisateur ; la clé privée reste dans `p2p/identity.json` (droits 0600), jamais envoyée |
| Poignée de main | Clés éphémères X25519 + signatures mutuelles du transcript (confidentialité persistante, identités chiffrées) |
| Messages | AES-256-GCM, une clé par sens, nonce = compteur : pas de rejeu, de réordonnancement ni de modification |
| Qui peut se connecter | Seuls vos contacts (clé publique connue) ; tout autre est refusé pendant la poignée de main |
| Réseau | Adresses privées / Tailscale / locales par défaut ; adresses publiques seulement sur réglage explicite |
| Discussion | Uniquement si les deux sont connectés : rien n'est mis en attente ni stocké ailleurs que chez vous |

Le protocole utilise des primitives standard (`cryptography`) mais **n'a pas été audité** par un tiers.
Aucun relais n'est fourni : les deux machines doivent pouvoir se joindre (même réseau, Tailscale/ZeroTier/WireGuard,
ou redirection de port).

## Synchronisation d'un projet — vos fichiers d'abord

* **Avant toute modification**, vos fichiers touchés sont **sauvegardés** (état d'avant). La sauvegarde précédente est
  **écrasée**, sauf si la synchronisation précédente n'avait pas fini : on la réutilise pour ne jamais perdre l'état d'origine.
* Chaque fichier reçu est écrit dans un **fichier temporaire** du même dossier, vérifié (taille + SHA-256), puis remplace
  l'original d'un seul geste. Jamais de fichier à moitié écrit en place.
* **Avant de commencer**, un résumé du plan s'affiche (fichiers à recevoir, à supprimer, conflits) avec l'avertissement que
  le projet sera temporairement dans un état mixte. Les suppressions massives demandent une confirmation explicite.
* Une synchronisation interrompue (coupure, fermeture) est marquée **INCOMPLÈTE** : signalée en rouge, dans le journal et
  par une fenêtre au démarrage suivant. Relancez-la pour la **reprendre**, ou **Restaurer la sauvegarde** pour tout annuler.
* Un fichier que vous modifiez pendant la synchronisation n'est **jamais écrasé** : il est reporté.
* La sauvegarde contient l'état d'avant des seuls fichiers touchés (copie ou lien), pas une copie complète du projet.

### Mode
* **Sur demande** : vous lancez la synchronisation ; l'autre personne doit l'accepter.
* **Automatique** : à la connexion, puis toutes les 5 minutes, sans demander (un avertissement apparaît dans le journal).

### Stratégies de conflit (par partage, et **personnelles** : chacun choisit pour sa propre copie)
| Stratégie | Effet chez vous |
|---|---|
| Demander | Une boîte de dialogue par fichier en conflit |
| Garder ma version | Votre fichier ne change pas |
| Prendre leur version | Votre fichier est remplacé par le leur |
| La plus récente gagne | Date de modification ; égalité départagée de la même façon des deux côtés |
| Garder les deux | Leur version est ajoutée à côté (`nom.conflit-<pair>-<date>.ext`, jamais renvoyée) |
| Fusionner | Fusion à 3 voies des textes ; si impossible (binaire, lignes qui se chevauchent) : garder les deux |
| Ne pas toucher | Les fichiers en conflit restent tels quels |

Sont exclus par défaut : `.git`, `node_modules`, `target`, `.venv`, `__pycache__`, `dist`, `build`, les liens symboliques,
`*.conflit-*`. Un fichier `.voktoraignore` à la racine ajoute ses propres motifs (`*.log`, `secret/`).

## Limites connues
* Pas de relais ni de traversée de NAT intégrée.
* La clé privée est stockée en clair dans un fichier privé (0600), pas dans le coffre.
* Deux personnes : pas de groupes. Un partage relie exactement deux copies d'un projet.
* Les dépôts Git (`.git`) ne sont pas synchronisés (utilisez Git pour cela).
