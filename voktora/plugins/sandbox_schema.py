"""
Voktora — plugins.sandbox_schema
Schéma et validation du champ `sandbox` d'un plugin WebAssembly (bibliothèque standard uniquement : le manifeste l'importe).

    "sandbox": {
      "memory_mb": 64, "fuel": 2000000000, "timeout_ms": 5000,                      # limites par appel
      "fs":      [{"dir": "data", "mode": "write"}, {"dir": "assets"}],              # dossiers WASI accordés
      "network": {"hosts": ["api.github.com", "*.example.org:8443"], "methods": ["GET"], "https_only": true,
                  "allow_private": false},                                          # accès réseau MÉDIATISÉ par l'hôte
      "files":   [{"scope": "project", "mode": "read",  "paths": ["src/**", "*.md"]},
                  {"scope": "project", "mode": "write", "paths": ["notes/**"], "confirm": true}],
      "quotas":  {"calls_per_second": 100, "net_requests": 200, "net_bytes": 8388608,
                  "write_bytes": 16777216, "response_bytes": 2097152},
      "optional": {"network": {...}, "files": [...]}                                # demandé à l'exécution, avec accord mémorisé
    }
"""

from __future__ import annotations

import re
from typing import Any

SANDBOX_DEFAULTS = {"memory_mb": 64, "fuel": 2_000_000_000, "timeout_ms": 5000}
SANDBOX_BOUNDS = {"memory_mb": (1, 512), "fuel": (1_000_000, 10**12), "timeout_ms": (100, 60_000)}
SANDBOX_FS_DIRS = {"data": "plugin-data", "assets": "plugin"}
SANDBOX_MAX_GRANTS = 4
QUOTA_DEFAULTS = {"calls_per_second": 100, "net_requests": 200, "net_bytes": 8 * 1024 * 1024,
                  "write_bytes": 16 * 1024 * 1024, "response_bytes": 2 * 1024 * 1024}
QUOTA_BOUNDS = {"calls_per_second": (1, 10_000), "net_requests": (0, 100_000), "net_bytes": (0, 2**32),
                "write_bytes": (0, 2**32), "response_bytes": (1024, 64 * 1024 * 1024)}
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
OPTIONAL_KEYS = ("network", "files")
_HOST_RE = re.compile(r"^(\*\.)?[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:\d{1,5})?$")


def _network(spec: Any, where: str, errors: list[str]) -> dict:
    if not isinstance(spec, dict) or set(spec) - {"hosts", "methods", "https_only", "allow_private"}:
        errors.append(f"{where} : objet attendu avec hosts, methods, https_only, allow_private.")
        return {}
    hosts = spec.get("hosts")
    if (not isinstance(hosts, list) or not 1 <= len(hosts) <= 20
            or not all(isinstance(h, str) and _HOST_RE.match(h) and (":" not in h or 0 < int(h.rsplit(":", 1)[1]) < 65536)
                       for h in hosts)):
        errors.append(f"{where}.hosts : 1 à 20 hôtes (nom, « *.domaine » ou adresse, port facultatif).")
        return {}
    methods = spec.get("methods", ["GET"])
    if not isinstance(methods, list) or not methods or not all(m in METHODS for m in methods):
        errors.append(f"{where}.methods : parmi {', '.join(METHODS)}.")
        return {}
    flags = {k: spec.get(k, d) for k, d in (("https_only", True), ("allow_private", False))}
    if not all(isinstance(v, bool) for v in flags.values()):
        errors.append(f"{where} : https_only et allow_private sont des booléens.")
        return {}
    return {"hosts": list(dict.fromkeys(h.lower() for h in hosts)), "methods": sorted(set(methods)), **flags}


def _files(spec: Any, where: str, errors: list[str]) -> list[dict]:
    if not isinstance(spec, list) or len(spec) > 8:
        errors.append(f"{where} : liste de 8 éléments au plus.")
        return []
    out = []
    for grant in spec:
        ok = isinstance(grant, dict) and not set(grant) - {"scope", "mode", "paths", "confirm"}
        paths = grant.get("paths") if ok else None
        if (not ok or grant.get("scope", "project") != "project" or grant.get("mode") not in ("read", "write")
                or not isinstance(paths, list) or not 1 <= len(paths) <= 20
                or not all(isinstance(p, str) and 0 < len(p) <= 200 and not p.startswith(("/", "\\")) and ".." not in p.split("/")
                           and "\\" not in p and "\0" not in p for p in paths)
                or not isinstance(grant.get("confirm", True), bool)):
            errors.append(f"{where} : éléments {{\"scope\": \"project\", \"mode\": \"read\"|\"write\", \"paths\": [motifs relatifs], "
                          "\"confirm\": booléen}.")
            return []
        out.append({"scope": "project", "mode": grant["mode"], "paths": list(dict.fromkeys(paths)),
                    "confirm": grant.get("confirm", grant["mode"] == "write")})   # écrire demande confirmation par défaut
    return out


def validate_sandbox(sandbox: Any) -> tuple[dict, list[str]]:
    """(sandbox normalisé, erreurs). Une seule définition des règles, utilisée par le manifeste ET l'hôte."""
    errors: list[str] = []
    if sandbox in (None, {}):
        return {}, errors
    if not isinstance(sandbox, dict):
        return {}, ["« sandbox » doit être un objet."]
    clean: dict = {}
    known = {*SANDBOX_DEFAULTS, "fs", "network", "files", "quotas", "optional"}
    for key in sandbox:
        if key not in known:
            errors.append(f"sandbox : option inconnue « {key} ».")
    for key, (low, high) in SANDBOX_BOUNDS.items():
        if key in sandbox:
            value = sandbox[key]
            if type(value) is not int or not low <= value <= high:
                errors.append(f"sandbox.{key} doit être un entier entre {low} et {high}.")
            else:
                clean[key] = value
    grants = sandbox.get("fs", [])
    if not isinstance(grants, list) or len(grants) > SANDBOX_MAX_GRANTS:
        errors.append(f"sandbox.fs doit être une liste de {SANDBOX_MAX_GRANTS} éléments au plus.")
    else:
        seen, normalized = set(), []
        for grant in grants:
            if (not isinstance(grant, dict) or set(grant) - {"dir", "mode"} or grant.get("dir") not in SANDBOX_FS_DIRS
                    or grant.get("mode", "read") not in ("read", "write") or grant.get("dir") in seen):
                errors.append("sandbox.fs : éléments {\"dir\": \"data\"|\"assets\", \"mode\": \"read\"|\"write\"}, sans doublon.")
                break
            if grant["dir"] == "assets" and grant.get("mode") == "write":
                errors.append("sandbox.fs : le dossier « assets » (le plugin lui-même) est en lecture seule.")
                break
            seen.add(grant["dir"])
            normalized.append({"dir": grant["dir"], "mode": grant.get("mode", "read")})
        if normalized and not errors:
            clean["fs"] = normalized
    if "network" in sandbox:
        clean_net = _network(sandbox["network"], "sandbox.network", errors)
        if clean_net:
            clean["network"] = clean_net
    if "files" in sandbox:
        clean_files = _files(sandbox["files"], "sandbox.files", errors)
        if clean_files:
            clean["files"] = clean_files
    if "quotas" in sandbox:
        quotas = sandbox["quotas"]
        if not isinstance(quotas, dict) or set(quotas) - set(QUOTA_DEFAULTS):
            errors.append("sandbox.quotas : objet parmi " + ", ".join(QUOTA_DEFAULTS) + ".")
        else:
            for key, value in quotas.items():
                low, high = QUOTA_BOUNDS[key]
                if type(value) is not int or not low <= value <= high:
                    errors.append(f"sandbox.quotas.{key} doit être un entier entre {low} et {high}.")
            if not errors:
                clean["quotas"] = dict(quotas)
    if "optional" in sandbox:
        optional = sandbox["optional"]
        if not isinstance(optional, dict) or set(optional) - set(OPTIONAL_KEYS):
            errors.append("sandbox.optional : « network » et/ou « files ».")
        else:
            opt: dict = {}
            if "network" in optional:
                if "network" in clean:
                    errors.append("sandbox : « network » ne peut pas être à la fois requis et optionnel.")
                opt["network"] = _network(optional["network"], "sandbox.optional.network", errors)
            if "files" in optional:
                if "files" in clean:
                    errors.append("sandbox : « files » ne peut pas être à la fois requis et optionnel.")
                opt["files"] = _files(optional["files"], "sandbox.optional.files", errors)
            if not errors:
                clean["optional"] = {k: v for k, v in opt.items() if v}
    return ({} if errors else clean), errors


def describe(sandbox: dict, permissions: list[str] | None = None) -> list[str]:
    """Résumé lisible (français) de ce qu'un plugin WebAssembly pourra faire : affiché AVANT l'installation."""
    lines = ["🧱 Exécuté dans un bac à sable WebAssembly : mémoire isolée, sans accès direct au système."]
    limits = {**SANDBOX_DEFAULTS, **{k: v for k, v in sandbox.items() if k in SANDBOX_DEFAULTS}}
    lines.append(f"⏱ Limites par appel : {limits['memory_mb']} Mo de mémoire, {limits['timeout_ms'] / 1000:g} s, "
                 f"{limits['fuel'] / 1e9:g} G d'instructions.")
    for grant in sandbox.get("fs", []):
        lines.append("💾 Dossier privé du plugin (" + ("lecture/écriture" if grant["mode"] == "write" else "lecture") + ")"
                     if grant["dir"] == "data" else "📦 Ses propres fichiers (lecture seule)")

    def net(spec: dict, prefix: str = "") -> str:
        extra = " (adresses privées autorisées)" if spec.get("allow_private") else ""
        return (f"{prefix}🌐 Réseau, {'/'.join(spec['methods'])} vers {', '.join(spec['hosts'])}"
                f"{'' if spec.get('https_only', True) else ' — HTTP non chiffré autorisé'}{extra}")

    def files(grant: dict, prefix: str = "") -> str:
        verb = "Modifier" if grant["mode"] == "write" else "Lire"
        ask = " — confirmation à chaque écriture" if grant["mode"] == "write" and grant.get("confirm") else ""
        return f"{prefix}📁 {verb} dans le projet ouvert : {', '.join(grant['paths'])}{ask}"

    if "network" in sandbox:
        lines.append(net(sandbox["network"]))
    lines += [files(g) for g in sandbox.get("files", [])]
    optional = sandbox.get("optional", {})
    if "network" in optional:
        lines.append(net(optional["network"], "À la demande : "))
    lines += [files(g, "À la demande : ") for g in optional.get("files", [])]
    quotas = {**QUOTA_DEFAULTS, **sandbox.get("quotas", {})}
    lines.append(f"📊 Quotas : {quotas['calls_per_second']} appels/s, {quotas['net_requests']} requêtes réseau, "
                 f"{quotas['net_bytes'] // 1024 // 1024} Mo réseau, {quotas['write_bytes'] // 1024 // 1024} Mo écrits.")
    if permissions:
        lines.append("🔑 API de Voktora demandées : " + ", ".join(permissions))
    return lines
