# Voktora — Guide d'installation

> Créé par **yolezz**

---

## ⚡ Une seule commande

```sh
# Linux (distribution détectée : Debian/Ubuntu, Fedora/RHEL/openSUSE, Arch et dérivées) et macOS
curl -fsSL https://raw.githubusercontent.com/yo-le-zz/Voktora/main/Installers/install.sh | sh
```
```powershell
# Windows (script non testé)
irm https://raw.githubusercontent.com/yo-le-zz/Voktora/main/Installers/install.ps1 | iex
```
Le script télécharge le paquet de la dernière release, **vérifie son SHA-256** (fichier `SHA256SUMS` de la release, refus en cas d'écart) puis l'installe. `VOKTORA_VERSION=1.13.0` force une version, `VOKTORA_DRY_RUN=1` affiche le plan sans rien faire.

Mode live (essai sans installation) : voir [LIVE.md](LIVE.md).

## 🐧 Linux (Debian / Ubuntu / Mint / Fedora / openSUSE)

### Via le paquet .deb (recommandé)

```bash
# 1. Télécharger le .deb depuis la dernière release
wget https://github.com/yo-le-zz/Voktora/releases/latest/download/voktora_1.13.0_amd64.deb

# 2. Installer
sudo apt install ./voktora_1.13.0_amd64.deb   # résout aussi les dépendances

# 4. Lancer
voktora
# ou depuis le menu Applications → Développement → Voktora
```

### Via le paquet .rpm (Fedora, RHEL / Rocky / Alma, openSUSE)

```bash
# 1. Télécharger le .rpm depuis la dernière release
wget https://github.com/yo-le-zz/Voktora/releases/latest/download/voktora-1.13.0-1.x86_64.rpm

# 2. Installer (les bibliothèques Qt nécessaires sont résolues automatiquement)
sudo dnf install ./voktora-1.13.0-1.x86_64.rpm        # Fedora / RHEL
sudo zypper install ./voktora-1.13.0-1.x86_64.rpm     # openSUSE

# 3. Lancer
voktora
```
## Arch Linux, Omarchy, EndeavourOS, Manjaro, CachyOS (`.pkg.tar.zst`)

```bash
wget https://github.com/yo-le-zz/Voktora/releases/latest/download/voktora-1.13.0-1-x86_64.pkg.tar.zst
sudo pacman -U ./voktora-1.13.0-1-x86_64.pkg.tar.zst
```

Un `PKGBUILD` de référence (`voktora-bin`) est fourni dans `Installers/Arch installer/`.


Désinstallation : `sudo dnf remove voktora` (ou `sudo zypper remove voktora`).

### Vérifier le téléchargement

Chaque release publie un fichier `SHA256SUMS` :

```bash
sha256sum -c SHA256SUMS --ignore-missing
```

### Désinstallation Linux (.deb)

```bash
sudo dpkg -r voktora
# ou complète (supprime les fichiers de config système)
sudo dpkg --purge voktora
```

Les données utilisateur (`~/.voktora/`) ne sont **pas** supprimées.

---

## 🪟 Windows 10/11

### Via le .msi (recommandé)

1. Télécharger `Voktora_1.13.0_x64.msi` depuis [les releases GitHub](https://github.com/yo-le-zz/Voktora/releases/latest)
2. Double-cliquer sur le `.msi`
3. Suivre l'assistant d'installation (Next → Install → Finish)
4. Voktora est disponible dans le menu Démarrer et sur le Bureau

**Dossier d'installation :** `C:\Program Files\Voktora\`

> ⚠️ **Avertissement Windows SmartScreen / antivirus.** Ce `.msi` n'est
> pas signé numériquement (pas de certificat de signature de code pour
> ce projet), ce qui peut faire apparaître un avertissement « éditeur
> non reconnu ». Ce n'est pas un signe de logiciel malveillant — le
> code source est public — mais restez prudent avec tout exécutable non
> signé et vérifiez la provenance (releases GitHub officielles
> uniquement).

## 💼 Mode portable

Créez un fichier vide `portable.flag` à côté de l'exécutable Voktora (ou lancez avec `VOKTORA_PORTABLE=1`) : les données
sont alors stockées dans `data/` à côté de l'application, sans rien écrire ailleurs. Utile sur une clé USB.

## 🍎 macOS (Apple Silicon et Intel)

1. Télécharger `Voktora_1.13.0_arm64.dmg` (Apple Silicon) ou `Voktora_1.13.0_x86_64.dmg` (Intel, publié jusqu'à fin 2027) depuis [les releases GitHub](https://github.com/yo-le-zz/Voktora/releases/latest)
2. Ouvrir le `.dmg` et glisser **Voktora** dans **Applications**
3. Premier lancement : clic droit → **Ouvrir** (application non signée ni notarisée)

> Pas de version Apple Silicon (arm64). Build non testé sur un vrai Mac au moment de la livraison.

### Désinstallation Windows

- Paramètres → Applications → Voktora → Désinstaller
- ou Panneau de configuration → Programmes → Voktora → Désinstaller

Les données utilisateur (`%LOCALAPPDATA%\Voktora\` ou `~/.voktora/`) ne sont **pas** supprimées.

---

## 📦 Depuis les sources

```bash
git clone https://github.com/yo-le-zz/Voktora.git
cd Voktora
curl -LsSf https://astral.sh/uv/install.sh | sh   # installe uv (une seule fois)
uv sync
uv run python voktora/main.py
```

Voir [BUILD.md](BUILD.md) pour les détails de compilation.

---

## 🔐 Premier lancement

Au premier démarrage, Voktora vous demande de créer un **mot de passe maître**.

Ce mot de passe :
- **n'est jamais stocké** (seul un verifier PBKDF2 est conservé)
- dérive une clé de chiffrement unique pour chaque type de secret
- protège vos tokens GitHub, clés SSH et API keys dans le vault

Vous pouvez cliquer **Passer** pour un vault non chiffré (déconseillé).

---

## 📁 Données utilisateur

Voktora stocke ses données dans `~/.voktora/` :

```
~/.voktora/
├── voktora_config.json   ← Configuration principale
├── vault_meta.json       ← Métadonnées vault (non chiffrées)
├── hooks.json            ← Hooks configurés
├── usage.json            ← Stats d'usage locales
├── profiles/             ← Profils d'exécution par projet
├── snapshots/            ← Snapshots de projets
└── plugins/              ← Plugins installés
```

---

## ✅ Dépendances runtime Linux

Installées automatiquement avec le `.deb` / `.rpm` :

- `libgl1` — OpenGL
- `libglib2.0-0` — GLib
- `libxcb-xinerama0`, `libxcb-icccm4`, `libxcb-image0` — XCB Qt
- `libxcb-keysyms1`, `libxcb-randr0`, `libxcb-render-util0`
- `libxcb-xkb1`, `libxkbcommon-x11-0`
