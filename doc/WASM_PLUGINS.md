# 🧩 Plugins WebAssembly (bac à sable) — socle 1.4.0

Les plugins **Rust** actuels sont du code natif **sans aucun bac à sable**. Les plugins **WebAssembly** (`"lang": "wasm"`)
apportent l'isolation : un module ne voit que sa propre mémoire et n'agit sur Voktora que par des appels contrôlés.

> **État : socle.** L'hôte, l'ABI, le manifeste et les limites sont en place et testés ; l'ergonomie (SDK, modèles,
> chaîne de compilation, marketplace) et les permissions les plus fines sont prévues pour la **prochaine version**
> (voir « Reste à faire »). Le moteur (`wasmtime`) est un groupe optionnel : `uv sync --group wasm`.

## Ce qui est garanti dès maintenant

| Garantie | Mécanisme |
|---|---|
| Mémoire isolée et plafonnée | mémoire linéaire du module seule ; `sandbox.memory_mb` (1–512, défaut 64) |
| Pas de boucle infinie | « carburant » par appel (`sandbox.fuel`) **et** délai par appel (`sandbox.timeout_ms`) ; le temps passé dans l'API de Voktora (fenêtres, E/S) n'est pas décompté |
| Pas d'accès au disque par défaut | WASI sans aucun dossier préouvert ; seuls `data` (privé, lecture/écriture) et `assets` (le plugin, lecture seule) peuvent être accordés par `sandbox.fs` |
| Ni réseau, ni processus, ni variables d'environnement | rien n'est exposé au module |
| Imports vérifiés | seuls `wasi_snapshot_preview1` et `voktora.{host_call,log}` ; tout autre import est refusé au chargement |
| Actions sur Voktora | uniquement via `host_call`, donc via `plugins.bridge` : **mêmes permissions** que les plugins Python/JS/Rust, vérifiées par l'API |
| Messages bornés | 4 Mio par message ; journaux du module bornés à 1 Mo |

## `plugin.json`

```json
{
  "id": "mon-plugin", "name": "Mon plugin", "version": "1.0.0", "author": "moi",
  "lang": "wasm", "entry": "plugin.wasm",
  "permissions": ["ui", "projects.read"],
  "sandbox": {
    "memory_mb": 64, "fuel": 2000000000, "timeout_ms": 5000,
    "fs": [{"dir": "data", "mode": "write"}, {"dir": "assets", "mode": "read"}]
  }
}
```

## ABI « wasm1 » (JSON dans les deux sens)

* Le module **exporte** `memory`, `voktora_alloc(len) -> ptr`, `voktora_free(ptr, len)`,
  `voktora_plugin_dispatch(ptr, len) -> i64`.
* Le module **importe** (facultatif) `voktora.host_call(ptr, len) -> i64` et `voktora.log(niveau, ptr, len)`.
* `i64 = (pointeur << 32) | longueur`. La mémoire d'une réponse appartient à l'appelé ; l'appelant la libère avec `voktora_free`.
* Requêtes envoyées au module : `{"op": "load" | "invoke" | "unload", …}`. Requêtes du module : `{"name": "notify", "args": [...]}`.

## Reste à faire (prochaine version — « terminer complètement »)

1. **Les trois langages** : modèles et SDK pour écrire un plugin dans chacun des trois langages des plugins actuels, compilés
   en WebAssembly — **Rust** (`wasm32-wasip1`, crate `voktora-plugin-wasm`), **JavaScript** (moteur QuickJS embarqué dans le
   module) et **Python** (interpréteur CPython/WASI) — avec une commande `voktora plugin build` qui produit `plugin.wasm`.
   *(Interprétation de « 3 langages » : à confirmer.)*
2. **Permissions fines** : accès réseau médiatisé par l'hôte avec liste d'hôtes autorisés ; accès aux fichiers d'un projet par
   chemin et par mode (lecture / écriture, confirmation à chaque écriture) ; quotas (octets écrits, appels par seconde,
   taille des réponses) ; permissions demandées à l'exécution avec mémorisation ; affichage détaillé avant l'installation.
3. **Empaquetage** : embarquer `wasmtime` dans les paquets (Linux/Windows/macOS) et mesurer la taille ajoutée.
4. **Marketplace** : niveau « bac à sable » distinct de « natif », signature des modules, empreinte vérifiée avant chaque chargement.
5. **Rappels synchrones** : aujourd'hui un rappel vers le plugin pendant l'un de ses propres appels est refusé.
6. **Interface** : journal du module dans la fenêtre des plugins, consommation (carburant, mémoire) affichée, arrêt forcé.
7. **Tests** : modules compilés depuis de vrais langages (aujourd'hui des modules WAT écrits à la main), tests de fuzzing de l'ABI.
