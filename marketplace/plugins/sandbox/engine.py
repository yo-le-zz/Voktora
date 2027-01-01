"""Construction des commandes d'isolement. Aucune interface : tout est testable."""

from __future__ import annotations

import re
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

LEVELS = {"docker": "Docker (conteneur)", "bwrap": "Bubblewrap (Linux, léger)", "wasm": "WebAssembly (module .wasm)"}
FILES = {"ro": "Projet en lecture seule", "rw": "Projet modifiable", "copy": "Copie jetable du projet"}
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*\Z")


class SandboxError(ValueError):
    """Réglage refusé (message affichable)."""


@dataclass
class Profile:
    level: str = "docker"
    command: str = "ls -la"
    image: str = "ubuntu:24.04"
    files: str = "ro"
    network: bool = False
    memory_mb: int = 1024
    cpus: float = 1.0
    env: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, data: dict | None) -> Profile:
        known = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def dump(self) -> dict:
        return asdict(self)


def parse_env(text: str) -> dict[str, str]:
    env = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or not _NAME.match(name.strip()):
            raise SandboxError(f"Variables, ligne {number} : écrivez NOM=valeur.")
        env[name.strip()] = value
    return env


def available(level: str) -> str:
    """'' si le niveau est utilisable ici, sinon la raison."""
    if level == "docker":
        return "" if shutil.which("docker") else "Docker n'est pas installé."
    if level == "bwrap":
        if not sys.platform.startswith("linux"):
            return "Bubblewrap n'existe que sous Linux."
        return "" if shutil.which("bwrap") else "Installez le paquet « bubblewrap »."
    return "" if shutil.which("wasmtime") else "Installez la commande « wasmtime » (wasmtime.dev)."


def command(profile: Profile, project: Path, name: str = "voktora-sandbox") -> list[str]:
    """La commande à lancer. Seul le dossier du projet (ou sa copie) est exposé."""
    if profile.level not in LEVELS or profile.files not in FILES:
        raise SandboxError("Niveau ou accès aux fichiers inconnu.")
    if not profile.command.strip():
        raise SandboxError("Aucune commande à exécuter.")
    memory, cpus = max(64, int(profile.memory_mb)), max(0.25, float(profile.cpus))
    path = str(project)
    if profile.level == "docker":
        if ":" in path[len(Path(path).drive):]:               # « : » sépare source et cible dans « -v »
            raise SandboxError("Docker ne peut pas monter un dossier dont le chemin contient « : ».")
        if not _IMAGE.match(profile.image):
            raise SandboxError("Nom d'image invalide.")
        args = ["docker", "run", "--rm", "--name", name, "--memory", f"{memory}m", "--cpus", str(cpus),
                "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "-v", f"{path}:/work" + (":ro" if profile.files == "ro" else ""), "-w", "/work"]
        if not profile.network:
            args += ["--network", "none"]
        for key, value in profile.env.items():
            args += ["-e", f"{key}={value}"]
        return [*args, profile.image, "sh", "-c", profile.command]
    if profile.level == "bwrap":
        args = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session", "--clearenv",
                "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        for system in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ssl", "/etc/resolv.conf",
                       "/etc/ca-certificates"):
            args += ["--ro-bind-try", system, system]
        if profile.network:
            args.append("--share-net")
        args += ["--ro-bind" if profile.files == "ro" else "--bind", path, "/work", "--chdir", "/work"]
        for key, value in {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/tmp", **profile.env}.items():
            args += ["--setenv", key, value]
        return [*args, "sh", "-c", profile.command]
    parts = profile.command.split()
    if not parts[0].endswith(".wasm") or ".." in Path(parts[0]).parts or Path(parts[0]).is_absolute():
        raise SandboxError("WebAssembly : la commande commence par un fichier .wasm du projet.")
    args = ["wasmtime", "run", "-W", f"max-memory-size={memory * 1024 * 1024}", "--dir", f"{path}::/work"]
    for key, value in profile.env.items():
        args += ["--env", f"{key}={value}"]
    return [*args, str(project / parts[0]), *parts[1:]]


def notes(profile: Profile) -> list[str]:
    """Ce que ce niveau ne garantit pas."""
    out = []
    if profile.level == "bwrap":
        out.append("Bubblewrap ne limite ni la mémoire ni le processeur.")
    if profile.level == "wasm":
        out.append("WebAssembly : pas de réseau ; « lecture seule » travaille sur une copie.")
    if profile.files == "rw":
        out.append("Le programme peut modifier ou effacer les fichiers du projet.")
    if profile.network:
        out.append("Réseau autorisé : le programme peut envoyer ce qu'il lit.")
    return out
