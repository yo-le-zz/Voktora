# Sandbox

Onglet « Sandbox » d'un projet : une commande, un niveau d'isolement et ses droits, mémorisés par projet.

| Niveau | Isole | À installer |
|---|---|---|
| Docker | système, réseau, mémoire, processeur | Docker |
| Bubblewrap (Linux) | système et réseau ; pas la mémoire | `bubblewrap` |
| WebAssembly | un module `.wasm` du projet ; pas de réseau | la commande `wasmtime` |

Seul le dossier du projet (lecture seule, modifiable, ou copie jetable) est exposé. Les variables de votre machine ne
sont pas transmises avec Docker et Bubblewrap. Aucun isolement n'est parfait : ne lancez pas de programme que vous savez
malveillant. Une exécution est arrêtée après 10 minutes.
