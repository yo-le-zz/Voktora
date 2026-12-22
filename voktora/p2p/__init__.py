"""
Voktora — p2p
Synchronisation de projets et discussion entre DEUX UTILISATEURS différents, chiffrées de bout en bout.

  identity     identité à clé publique (Ed25519), chaîne à échanger, « nombre de sécurité » à comparer
  channel      poignée de main authentifiée (X25519 + signatures) et canal AES-256-GCM avec compteurs
  store        contacts, projets partagés, réglages, historique de discussion (fichiers privés 0600)
  projectsync  moteur de synchronisation d'un projet : sauvegarde, fichiers temporaires, reprise, stratégies de conflit
  session      une connexion établie : discussion, propositions de partage, synchronisation
  service      écoute réseau, connexions sortantes, politique d'adresses

Ne remplace pas `sync/` (synchronisation entre VOS PC, secret d'appairage partagé).
"""
