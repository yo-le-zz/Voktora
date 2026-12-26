# 🧩 Plugins WebAssembly (bac à sable)

Les plugins **Rust** actuels sont du code natif **sans aucun bac à sable**. Les plugins **WebAssembly** (`"lang": "wasm"`)
apportent l'isolation : un module ne voit que sa propre mémoire et n'agit sur Voktora que par des appels contrôlés.

Ils peuvent être écrits en **Rust, JavaScript ou Python**. Les paquets de Voktora embarquent le moteur ; depuis les sources :
`uv sync --group wasm`.

## Garanties

| Garantie | Mécanisme |
|---|---|
| Mémoire isolée et plafonnée | mémoire linéaire du module seule ; `sandbox.memory_mb` (1–512, défaut 64) |
| Pas de boucle infinie | « carburant » par appel (`sandbox.fuel`) **et** délai par appel (`sandbox.timeout_ms`) ; le temps passé dans l'API de Voktora (fenêtres, E/S) n'est pas décompté |
| Pas d'accès au disque par défaut | WASI sans dossier préouvert hors `sandbox.fs` : `data` (privé) et `assets` (le plugin, lecture seule). Les moteurs JS et Python lisent en plus le code du plugin |
| Ni réseau, ni processus, ni variables d'environnement | rien par défaut ; réseau uniquement par `sandbox.network` |
| Imports vérifiés | seuls `wasi_snapshot_preview1` et `voktora.{host_call,log}` ; tout autre import est refusé au chargement |
| Actions sur Voktora | uniquement via `host_call`, donc via `plugins.bridge` : **mêmes permissions** que les plugins Python/JS/Rust, vérifiées par l'API |
| Messages bornés | 4 Mio par message ; journaux du module bornés à 1 Mo |

## Démarrer

```bash
python tools/plugin_tool.py new mon-plugin --lang wasm-python     # ou wasm-js, wasm-rust
voktora plugin build chemin/vers/mon-plugin                        # Rust : rustup target add wasm32-unknown-unknown
```

| `runtime` | `entry` | API |
|---|---|---|
| `module` (défaut) | `plugin.wasm` | `voktora_plugin::{call, callback, export_plugin}` |
| `quickjs` | `main.js` | global `voktora` (`voktora.notify`, `voktora.net.fetch`…), `require` relatif, `onUnload` |
| `cpython` | `main.py` | `on_load(api)`, `on_unload()`, `import voktora` ; bibliothèque standard en partie (ni sockets, ni processus, ni `ctypes`, ni `sqlite3`) |

Le modèle Rust prend le SDK sur GitHub ; depuis un clone de Voktora, `voktora plugin build` utilise le SDK local.

## Permissions fines (`sandbox`)

```json
"sandbox": {
  "memory_mb": 64, "fuel": 2000000000, "timeout_ms": 5000,
  "network": {"hosts": ["api.example.org", "*.example.org:8443"]},
  "files": [{"mode": "read", "paths": ["src/*", "*.md"]}],
  "quotas": {"calls_per_second": 100},
  "optional": {"files": [{"mode": "write", "paths": ["docs/*"], "confirm": true}]}
}
```

* `net.fetch({url, method, headers, body, timeout})` : seuls les hôtes listés, HTTPS et adresses publiques par défaut
  (`https_only`, `allow_private`), chaque redirection revérifiée, secrets retirés si l'origine change.
* `fs.read / write / list / stat / remove` : motifs relatifs au projet ouvert. `*` traverse les sous-dossiers (`src/*` couvre
  `src/a/b.py`). `.git` est toujours refusé ; un lien symbolique doit viser un fichier lui aussi accordé.
* `permissions.request("network" | "files")` : demande un accord optionnel, refusé par défaut et mémorisé hors du plugin.
* `net.fetch` est le **seul** accès au réseau : `http_get`, `http_request`, `http_download` et `register_shop_source` sont
  refusés aux plugins WebAssembly, même avec la permission `network`. `open_url` reste possible, avec confirmation.

## Signature

`VOKTORA_SIGNING_KEY=… python tools/plugin_tool.py sign <dossier>` écrit `plugin.sig` (identifiant, version et empreinte de
chaque fichier). Vérifiée avant chaque chargement ; `plugins.require_signed_wasm` la rend obligatoire.

## ABI « wasm1 » (JSON dans les deux sens)

* **Exports** : `memory`, `voktora_alloc(len)`, `voktora_free(ptr, len)`, `voktora_plugin_dispatch(ptr, len) -> i64`
  (et `_initialize` pour un réacteur WASI). **Imports** facultatifs : `voktora.host_call`, `voktora.log`.
* `i64 = (pointeur << 32) | longueur`. **Celui qui reçoit un message le libère.**
* Vers le module : `{"op": "load" | "invoke" | "unload", …}`. Du module : `{"name": "notify", "args": [...]}`.
  Une exception est renvoyée par `{"__plugin_error": "…"}`, un refus de l'hôte par `{"__error": "…"}`.

## Reconstruire les moteurs

`WASI_SDK_PATH=… BUILD_PYTHON=python3.14 tools/build_engines.sh quickjs|python|all` (wasi-sdk 27 ; comptez plusieurs minutes
pour CPython).

## Limites connues

* Le premier chargement compile le moteur (quelques secondes), puis le résultat est mis en cache.
* Un moteur JS ou Python interrompu (délai, carburant) doit être rechargé.
* Les moteurs livrés sont des binaires : leur reconstruction n'est pas comparée octet à octet en CI.
