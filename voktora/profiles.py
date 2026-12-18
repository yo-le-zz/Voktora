"""
profiles.py — Runtime Profiles Voktora
Profils d'exécution par projet : env vars, commande de lancement,
dossier de travail, scripts pre/post run.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import core


@dataclass
class RunProfile:
    name:         str
    run_cmd:      str                   = ""
    work_dir:     str                   = ""      # relatif à la racine du projet
    env:          dict[str, str]        = field(default_factory=dict)
    pre_run:      list[str]             = field(default_factory=list)  # scripts / cmds
    post_run:     list[str]             = field(default_factory=list)
    default:      bool                  = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> RunProfile:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# ── Stockage (par projet) ─────────────────────────────────────────────────────

def _profiles_path(project_path: Path) -> Path:
    return core.get_data_dir() / "profiles" / (
        project_path.name + ".json"
    )


def load_profiles(project_path: Path) -> list[RunProfile]:
    p = _profiles_path(project_path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [RunProfile.from_dict(d) for d in data]
    except Exception:
        return []


# ── Confiance (appareil local) ────────────────────────────────────────────────
# Les profils contiennent des commandes shell et se synchronisent entre PC appairés : un profil reçu ou modifié par
# un AUTRE appareil n'est exécuté qu'après confirmation explicite ici. Les profils créés ou modifiés sur cet appareil
# sont de confiance ; à la première utilisation après la mise à jour (1.2.0), les profils existants le deviennent.

def fingerprint(profile: RunProfile) -> str:
    """Empreinte de tout ce qui s'exécute (le nom et l'option « par défaut » n'en font pas partie)."""
    payload = {"run_cmd": profile.run_cmd, "work_dir": profile.work_dir, "env": profile.env,
               "pre_run": profile.pre_run, "post_run": profile.post_run}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _trust_path() -> Path:
    return core.get_data_dir() / "trust" / "profiles.json"      # hors des dossiers synchronisés


def _read_trust() -> dict[str, str] | None:
    try:
        data = json.loads(_trust_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else None


def _write_trust(trust: dict[str, str]) -> None:
    path = _trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(trust, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _key(project_path: Path, profile: RunProfile) -> str:
    return f"{project_path.name}/{profile.name}"


def _trust_map() -> dict[str, str]:
    trust = _read_trust()
    if trust is None:                                   # première utilisation : l'existant est de confiance
        trust = {}
        folder = core.get_data_dir() / "profiles"
        for file in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            try:
                for item in json.loads(file.read_text(encoding="utf-8")):
                    pr = RunProfile.from_dict(item)
                    trust[f"{file.stem}/{pr.name}"] = fingerprint(pr)
            except (OSError, ValueError, TypeError):
                continue
        _write_trust(trust)
    return trust


def is_trusted(project_path: Path, profile: RunProfile) -> bool:
    return _trust_map().get(_key(project_path, profile)) == fingerprint(profile)


def trust(project_path: Path, profile: RunProfile) -> None:
    trusted = _trust_map()
    trusted[_key(project_path, profile)] = fingerprint(profile)
    _write_trust(trusted)


def describe(profile: RunProfile) -> str:
    """Ce qui sera exécuté, lisible, pour la fenêtre de confirmation."""
    lines = [f"Commande : {profile.run_cmd}"]
    if profile.work_dir:
        lines.append(f"Dossier : {profile.work_dir}")
    lines += [f"Avant : {c}" for c in profile.pre_run] + [f"Après : {c}" for c in profile.post_run]
    lines += [f"Variable : {k}={v}" for k, v in sorted(profile.env.items())]
    return "\n".join(lines)


def save_profiles(project_path: Path, profiles: list[RunProfile]) -> None:
    before = {p.name: fingerprint(p) for p in load_profiles(project_path)}
    trusted = _trust_map()
    for pr in profiles:                                 # créé ou modifié ICI → de confiance ; inchangé → statut conservé
        if before.get(pr.name) != fingerprint(pr):
            trusted[_key(project_path, pr)] = fingerprint(pr)
    _write_trust(trusted)
    p = _profiles_path(project_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps([pr.to_dict() for pr in profiles], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def get_default_profile(project_path: Path) -> RunProfile | None:
    profiles = load_profiles(project_path)
    for pr in profiles:
        if pr.default:
            return pr
    return profiles[0] if profiles else None


def add_profile(project_path: Path, profile: RunProfile) -> None:
    profiles = load_profiles(project_path)
    profiles.append(profile)
    save_profiles(project_path, profiles)


def delete_profile(project_path: Path, name: str) -> None:
    profiles = [p for p in load_profiles(project_path) if p.name != name]
    save_profiles(project_path, profiles)


# ── Exécution ─────────────────────────────────────────────────────────────────

def launch(project_path: Path, profile: RunProfile, log_cb=None,
           confirm: Callable[[RunProfile], bool] | None = None) -> subprocess.Popen | None:
    """
    Lance le profil dans un processus séparé.
    Retourne le Popen pour que l'UI puisse suivre ou tuer le process.
    `confirm(profil)` est appelé si le profil n'est pas de confiance sur cet appareil (reçu d'un autre PC ou modifié
    ailleurs) ; sans réponse positive, rien n'est exécuté.
    """
    if not profile.run_cmd:
        return None
    if not is_trusted(project_path, profile):
        if confirm is None or not confirm(profile):
            if log_cb:
                log_cb(f"[profil refusé] « {profile.name} » vient d'un autre appareil ou a été modifié ailleurs : "
                       "non exécuté sans confirmation.")
            return None
        trust(project_path, profile)

    work_dir = project_path / profile.work_dir if profile.work_dir else project_path
    env = {**os.environ, **profile.env}
    env["MERIDIAN_PROJECT_PATH"] = str(project_path)
    env["MERIDIAN_PROFILE"]      = profile.name

    import subprocess as _sp

    # Exécuter scripts pre_run
    for cmd in profile.pre_run:
        try:
            r = _sp.run(cmd, shell=True, cwd=str(work_dir), env=env,
                        capture_output=True, text=True, timeout=30, check=False)
            if log_cb and r.stdout.strip():
                log_cb(f"[pre_run] {r.stdout.strip()}")
        except Exception as e:
            if log_cb:
                log_cb(f"[pre_run error] {e}")

    # Lancer la commande principale
    try:
        proc = _sp.Popen(
            profile.run_cmd, shell=True,
            cwd=str(work_dir), env=env,
            stdout=_sp.PIPE, stderr=_sp.STDOUT, text=True,
        )
        return proc
    except Exception as e:
        if log_cb:
            log_cb(f"[launch error] {e}")
        return None
