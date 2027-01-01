<div align="center">

<img src="assets/Voktora.png" alt="Voktora" width="80"/>

# Voktora

**Project Manager** — Gérez, lancez et automatisez vos projets de développement.

par [**yolezz**](https://github.com/yo-le-zz)

[![Version](https://img.shields.io/badge/version-1.13.1-89b4fa?style=flat-square)](https://github.com/yo-le-zz/Voktora/releases)
[![Python](https://img.shields.io/badge/python-3.13+-cba6f7?style=flat-square)](https://python.org)
[![PySide6](https://img.shields.io/badge/PySide6-6.x-a6e3a1?style=flat-square)](https://pypi.org/project/PySide6/)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-fab387?style=flat-square)](#installation)
[![License](https://img.shields.io/badge/license-MIT-f38ba8?style=flat-square)](LICENSE)

[**Télécharger**](https://github.com/yo-le-zz/Voktora/releases/latest) · [**Documentation**](doc/) · [**Changelog**](CHANGELOG.md)

</div>

---

- [Mode live](doc/LIVE.md) — essayer sans installer

## Présentation

Voktora est un gestionnaire de projets de développement avec interface graphique (Qt, skins et thèmes interchangeables). Il centralise tous vos projets Git — classés par catégories que vous créez, ou par organisation GitHub — avec profils de lancement, hooks d'automatisation, vault de secrets, snapshots, analytics et plugins.

---

## Installation

**Une seule commande par système** (vérifie le SHA-256 avant d'installer) :

```sh
# Linux (distribution détectée) et macOS
curl -fsSL https://raw.githubusercontent.com/yo-le-zz/Voktora/main/Installers/install.sh | sh
```
```powershell
# Windows (non testé)
irm https://raw.githubusercontent.com/yo-le-zz/Voktora/main/Installers/install.ps1 | iex
```

**Essayer sans installer (mode live, tout est supprimé à la fermeture)** : `curl -fsSL https://raw.githubusercontent.com/yo-le-zz/Voktora/main/Installers/live/install-live.sh | sh` — Windows : `irm https://raw.githubusercontent.com/yo-le-zz/Voktora/main/Installers/live/install-live.ps1 | iex` ([détails](doc/LIVE.md)).

Manuellement :

| Plateforme | Téléchargement | Commande |
|-----------|---------------|---------|
| 🐧 Linux (Debian/Ubuntu) | `voktora_1.13.1_amd64.deb` | `sudo apt install ./voktora_*.deb` |
| 🐧 Linux (Fedora/RHEL/openSUSE) | `voktora-1.13.1-1.x86_64.rpm` | `sudo dnf install ./voktora-*.rpm` |
| 🐧 Linux (Arch, Omarchy, EndeavourOS, Manjaro) | `voktora-1.13.1-1-x86_64.pkg.tar.zst` | `sudo pacman -U ./voktora-*.pkg.tar.zst` |
| 🪟 Windows 10/11 x64 | `Voktora_1.13.1_x64.msi` | Double-cliquer |
| 🍎 macOS Apple Silicon | `Voktora_1.13.1_arm64.dmg` | Glisser dans Applications (non notarisé : Réglages → Confidentialité et sécurité → Ouvrir quand même) |
| 🍎 macOS Intel (jusqu'à fin 2027) | `Voktora_1.13.1_x86_64.dmg` | Idem |

→ [Guide d'installation complet](doc/INSTALL.md)

---

## Fonctionnalités

| Fonctionnalité | Description |
|---------------|-------------|
| 🗂 Vue liste / grille | Projets en liste compacte ou cartes visuelles, regroupés par catégorie, organisation GitHub, langage ou statut |
| 📂 Catégories | Créez les vôtres (nom, emoji, couleur), glissez-y vos projets, ou générez-les depuis vos organisations GitHub |
| 📥 Import | Dossier (déplacé, copié ou ajouté sur place) ou archive ZIP, avec progression et annulation — glisser-déposer accepté |
| 🐙 Clone GitHub | Choisissez parmi vos dépôts et ceux de vos organisations, ou collez une URL |
| 🔐 Vault chiffré (Fernet) | Stockage chiffré de tokens, clés SSH, API keys |
| ⚡ Profils d'exécution | Commande, env vars, scripts pre/post run par projet |
| 🪝 Hooks | Automatisations shell/Python sur 7 événements Git/projet |
| 📸 Snapshots | Capture, restauration, diff entre états d'un projet |
| 🧱 Templates | Python, C++, Web, Discord Bot, Minecraft Mod |
| 📊 Dashboard | Score de santé 0–100, stats d'usage, .gitignore check |
| 🧩 Plugins & marketplace | API v2 (onglets, menus, panneaux, styles, thèmes, événements), installation en un clic, plugins communautaires par sous-module Git épinglé (fork → PR), intégrité vérifiée à chaque démarrage |
| 🎨 Thèmes | Plus de 25 thèmes intégrés (Sobre par défaut, Catppuccin, Dracula, Nord, Tokyo Night, Gruvbox, OLED, clairs…) + thèmes de plugins |
| 📦 Sandbox et zone de test | Plugins : exécuter un projet isolé, ou l'essayer sur une copie jetable |
| 👋 Accueil guidé | Assistant de premier lancement et visite de l'interface |
| ⏳ Time machine | Revenir à un projet tel qu'il était à une date, avec ou sans Git ([`doc/TIME_MACHINE.md`](doc/TIME_MACHINE.md)) |
| 🧪 CI en local | Essayer les workflows GitHub dans Docker avant de pousser ([`doc/CI_LOCAL.md`](doc/CI_LOCAL.md)) |
| 🎨 Voktora skins | Galaxie 3D, bureau flottant, ville, cockpit, frise : dispositions retouchables et partageables ([`doc/SKINS.md`](doc/SKINS.md)) |
| 🗂 Écran des projets | Cartes ou liste en Qt Quick, mode sélection pour agir sur plusieurs projets ; thèmes Sobre et Sobre clair |
| 🧱 Plugins en bac à sable | Plugins WebAssembly en Rust, JavaScript ou Python : mémoire et temps plafonnés ; réseau et fichiers seulement si accordés ([`doc/WASM_PLUGINS.md`](doc/WASM_PLUGINS.md)) |
| ⚡ Python × Rust | Espace de travail de crates Rust (parcours, empreintes, recherche, copie) branchées sur Python, avec repli en Python pur ; interface sans blocage, même avec des centaines de projets |
| 🐙 GitHub App | JWT RS256, token renouvelé automatiquement |
| 🧠 Smart commit | Messages Conventional Commits sans IA |

---

## Documentation

| Doc | Contenu |
|-----|---------|
| [INSTALL.md](doc/INSTALL.md) | Installation .deb, .rpm, .msi, depuis les sources |
| [BUILD.md](doc/BUILD.md) | Compilation Nuitka, packaging .deb / .rpm / .msi |
| [PLUGINS.md](doc/PLUGINS.md) | Développer des plugins (API v2) |
| [SYNC.md](doc/SYNC.md) | Synchronisation entre PC (config, chef, pause/stop) |
| [DEVMONITOR.md](doc/DEVMONITOR.md) | Moniteur développeur global (fenêtre détachée, 4 modes) |
| [marketplace/README.md](marketplace/README.md) | Proposer un plugin : fork → sous-module → Pull Request |
| [VAULT.md](doc/VAULT.md) | Vault & sécurité |
| [HOOKS.md](doc/HOOKS.md) | Système de hooks |
| [PROFILES.md](doc/PROFILES.md) | Profils d'exécution |
| [SNAPSHOTS.md](doc/SNAPSHOTS.md) | Snapshots de projets |
| [DASHBOARD.md](doc/DASHBOARD.md) | Dashboard santé & usage |
| [TEMPLATES.md](doc/TEMPLATES.md) | Templates de projets |
| [PROJECTS.md](doc/PROJECTS.md) | Projets, catégories, import, clone GitHub |
| [SECURITY.md](doc/SECURITY.md) | Modèle de sécurité et audit |
| [SKINS.md](doc/SKINS.md) | Skins : dispositions, styles, partage |
| [TIME_MACHINE.md](doc/TIME_MACHINE.md) | Revenir à un projet à une date |
| [CI_LOCAL.md](doc/CI_LOCAL.md) | Essayer la CI GitHub dans Docker |
| [WASM_PLUGINS.md](doc/WASM_PLUGINS.md) | Plugins en bac à sable WebAssembly |
| [CHANGELOG.md](CHANGELOG.md) | Historique des versions |

---

## Structure

```
Voktora/
├── voktora/                Code source Python
│   ├── main.py             Point d'entrée
│   ├── core/               Logique métier (package)
│   │   ├── config_store.py   config.json, migrations, entrées normalisées
│   │   ├── projects.py       Création, import (ZIP/dossier/clone), export
│   │   ├── archive.py        Extraction/copie/déplacement/export avec progression
│   │   ├── categories.py     Catégories créées par l'utilisateur
│   │   ├── organize.py       Recherche, tri, regroupement (logique pure)
│   │   ├── github_api.py     Dépôts et organisations GitHub
│   │   ├── github_auth.py    OAuth / GitHub App
│   │   ├── git_ops.py        Opérations Git (authentification sûre)
│   │   └── …                 crypto, diagnostics, drives, paths, system
│   ├── ui_main/            Fenêtre principale et dialogues (import, clone, progression…)
│   ├── ui_dialogs/         Autres dialogues (catégories, personnalisation…)
│   ├── ui_project_view.py  Vues liste (arbre groupé) et grille
│   ├── ui_project_panel.py Panneau projet
│   ├── task_worker.py      Thread de travail (progression, annulation)
│   ├── vault.py · hooks.py · profiles.py · templates.py · snapshots.py
│   ├── plugins/            Plugins : manifeste, API, interface, marketplace
│   ├── dashboard.py · theme_manager.py · theme_presets.py · mc.py · git.py
│   └── themes/             Thèmes personnalisés
│   (aussi : ui_hub.py + qml/ écran des projets, skins.py, timemachine.py, ci_local.py)
├── marketplace/            Catalogue de plugins (index.json + plugins/ officiels + community/ sous-modules)
├── tools/                  plugin_tool.py : création/validation de plugins
├── tests/                  Suite pytest (`uv run pytest`)
├── assets/                 Icônes
├── Installers/             Scripts .deb / .rpm (Linux) et .msi (Windows)
├── docker/                 Compilation reproductible
├── doc/                    Documentation
├── WebSite/                Page de téléchargement
└── .github/workflows/      CI/CD
```

---

## Raccourcis

| Raccourci | Action |
|-----------|--------|
| `F5` | Actualiser |
| `Ctrl+N` | Nouveau projet |
| `Ctrl+I` | Importer un dossier ou un ZIP |
| `Ctrl+F` | Rechercher / switcher projet |
| `Ctrl+Maj+P` | Plugins et marketplace |
| `Escape` | Effacer la recherche |

---

## Développement

```bash
uv sync                       # installe les dépendances (Python 3.13)
uv run pytest                 # tests (QT_QPA_PLATFORM=offscreen pour l'UI sans écran)
uv run ruff check .           # lint
uv run python voktora/main.py # lance l'application
```

---

## Licence

MIT — [LICENSE](LICENSE)

Créé par [yolezz](https://github.com/yo-le-zz)
