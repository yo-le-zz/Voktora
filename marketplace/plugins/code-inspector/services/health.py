"""Santé d'un projet : recherche de failles par motifs, score sur 100 par fichier et global, dépendances et impact.

Les failles sont des MOTIFS à vérifier, pas des preuves : une analyse statique simple peut se tromper dans les deux sens.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..core.model import Issue

MAX_BYTES = 1024 * 1024
PY, JS, C, RS, SH, ANY = ("py", "pyw"), ("js", "jsx", "ts", "tsx", "mjs", "cjs", "vue"), ("c", "h", "cpp", "cc", "hpp"), \
    ("rs",), ("sh", "bash"), ()


def _rule(code, severity, exts, pattern, title, explain, fix):
    return code, severity, exts, re.compile(pattern), title, explain, fix


RULES = (
    _rule("SEC-SECRET", "error", ANY,
          r"""(?i)\b(password|passwd|secret|api[_-]?key|token|private[_-]?key)\b['"]?\s*[:=]\s*['"][^'"\s]{8,}['"]""",
          "Secret possible écrit en clair", "Un secret versionné reste dans l'historique et se lit par tous.",
          "Lisez-le depuis une variable d'environnement ou un coffre, puis changez le secret exposé."),
    _rule("SEC-PRIVKEY", "error", ANY, r"-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY",
          "Clé privée dans le projet", "Toute personne ayant le dépôt possède la clé.",
          "Retirez le fichier, ajoutez-le au .gitignore et générez une nouvelle clé."),
    _rule("SEC-SHELL", "error", PY, r"subprocess\.\w+\([^)]*shell\s*=\s*True|os\.(system|popen)\(",
          "Commande passée à un shell", "Une donnée extérieure dans la commande permet d'en exécuter une autre.",
          "Passez une liste d'arguments, sans shell=True."),
    _rule("SEC-EXEC", "error", PY + JS, r"(?<![\w.])(eval|exec)\s*\(|new Function\s*\(",
          "Texte exécuté comme du code", "Si le texte vient d'un tiers, il exécute ce qu'il veut.",
          "Utilisez une table de fonctions, json.loads ou ast.literal_eval."),
    _rule("SEC-PICKLE", "warn", PY, r"\bpickle\.loads?\(|yaml\.load\((?![^)]*Safe)",
          "Désérialisation non sûre", "Un fichier piégé peut exécuter du code à la lecture.",
          "Préférez JSON, ou yaml.safe_load."),
    _rule("SEC-TLS", "error", PY + JS, r"verify\s*=\s*False|rejectUnauthorized\s*:\s*false|_create_unverified_context",
          "Vérification TLS désactivée", "La connexion peut être interceptée sans que rien ne le signale.",
          "Laissez la vérification active ; ajoutez le certificat de votre autorité si besoin."),
    _rule("SEC-HASH", "warn", PY, r"hashlib\.(md5|sha1)\(",
          "Empreinte faible", "MD5 et SHA-1 ne résistent pas aux collisions.",
          "Utilisez SHA-256 ; pour un mot de passe, scrypt ou argon2."),
    _rule("SEC-SQL", "error", PY + JS,
          r"""(?i)(execute|query)\s*\(\s*(f['"]|['"`][^'"`]*\b(select|insert|update|delete)\b[^'"`]*(\$\{|['"`]\s*(\+|%)))""",
          "Requête SQL construite par concaténation", "Permet une injection SQL.",
          "Utilisez des paramètres liés (?, %s, $1)."),
    _rule("SEC-XSS", "warn", JS, r"\.innerHTML\s*=(?!\s*['\"`]\s*['\"`])|document\.write\(|dangerouslySetInnerHTML",
          "HTML injecté sans échappement", "Du texte d'utilisateur peut devenir un script.",
          "Utilisez textContent, ou échappez avec une bibliothèque dédiée."),
    _rule("SEC-CBUF", "error", C, r"(?<![\w.])(gets|strcpy|strcat|sprintf)\s*\(",
          "Fonction C sans limite de taille", "Peut déborder du tampon.", "Utilisez fgets, snprintf, strlcpy."),
    _rule("SEC-UNSAFE", "info", RS, r"\bunsafe\s*\{", "Bloc unsafe", "Les garanties du compilateur sont suspendues.",
          "Documentez les invariants avec un commentaire « SAFETY: »."),
    _rule("SEC-CURLSH", "warn", SH + ("yml", "yaml", "dockerfile"), r"(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(ba)?sh\b",
          "Script téléchargé puis exécuté", "Le serveur décide de ce qui s'exécute chez vous.",
          "Téléchargez, vérifiez l'empreinte, puis exécutez."),
)
PENALTY = {"security": {"error": 25, "warn": 10, "info": 2}, "other": {"error": 12, "warn": 4, "info": 1}}


def is_security(issue: Issue) -> bool:
    return issue.code.startswith("SEC") or any(k in issue.code for k in ("SECRET", "EVAL", "EXEC"))


def scan_text(path: str, text: str) -> list[Issue]:
    name = Path(path).name.lower()
    ext = "dockerfile" if name.startswith("dockerfile") else Path(path).suffix.lstrip(".").lower()
    found: list[Issue] = []
    for code, severity, exts, rx, title, explain, fix in RULES:
        if exts and ext not in exts:
            continue
        for match in rx.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            content = text[text.rfind("\n", 0, match.start()) + 1:].split("\n", 1)[0].strip()
            if content.startswith(("#", "//", "*")) or "nosec" in content:
                continue
            found.append(Issue(path, line, severity, code, title, explain, fix))
            if sum(i.code == code for i in found) >= 20:
                break
    return found


@dataclass
class FileHealth:
    path: str
    lang: str
    loc: int
    score: int = 100
    issues: list[Issue] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    used_by: list[str] = field(default_factory=list)


@dataclass
class Health:
    root: str
    score: int
    grade: str
    parts: dict[str, int]
    files: dict[str, FileHealth]
    links: list[tuple[str, str]]

    def blast_radius(self, path: str) -> list[str]:
        """Fichiers atteints, directement ou non, par une modification de `path`."""
        seen, stack = set(), [path]
        while stack:
            for user in self.files[stack.pop()].used_by:
                if user != path and user not in seen:
                    seen.add(user)
                    stack.append(user)
        return sorted(seen)


def grade(score: int) -> str:
    return next((letter for letter, low in (("A", 90), ("B", 75), ("C", 60), ("D", 45), ("E", 30)) if score >= low), "F")


def score_of(issues: list[Issue], loc: int) -> int:
    """100 moins les pénalités ; les remarques de qualité pèsent moins dans un très gros fichier."""
    security = sum(PENALTY["security"].get(i.severity, 0) for i in issues if is_security(i))
    other = sum(PENALTY["other"].get(i.severity, 0) for i in issues if not is_security(i))
    other *= min(1.0, 400 / max(loc, 1)) ** 0.5
    return max(0, round(100 - security - min(other, 60)))


def file_issues(root: str | Path, path: str, existing: list[Issue]) -> list[Issue]:
    """Remarques du moteur, plus les motifs de sécurité qui ne les répètent pas."""
    target = Path(root) / path
    try:
        if target.stat().st_size > MAX_BYTES:
            return list(existing)
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return list(existing)
    known = {i.line for i in existing if is_security(i)}
    return list(existing) + [i for i in scan_text(path, text) if i.line not in known]


def assess(analysis) -> Health:
    by_file: dict[str, list[Issue]] = {}
    for issue in analysis.issues:
        by_file.setdefault(issue.file, []).append(issue)
    files = {}
    for path, result in analysis.files.items():
        issues = file_issues(analysis.root, path, by_file.get(path, []))
        files[path] = FileHealth(path, result.lang, result.loc, score_of(issues, result.loc), issues)
    links = set()
    graph = analysis.graph
    for edge in graph.edges:
        src, dst = graph.nodes.get(edge.src), graph.nodes.get(edge.dst)
        a, b = getattr(src, "file", ""), getattr(dst, "file", "")
        if a != b and a in files and b in files and edge.kind != "defines":
            links.add((a, b))
    for a, b in sorted(links):
        files[a].imports.append(b)
        files[b].used_by.append(a)
    return summarize(analysis.root, files, sorted(links))


def summarize(root: str, files: dict[str, FileHealth], links: list[tuple[str, str]]) -> Health:
    total = sum(max(f.loc, 10) for f in files.values())
    mean = sum(f.score * max(f.loc, 10) for f in files.values()) / total if total else 100
    every = [i for f in files.values() for i in f.issues]
    flaws = sum(is_security(i) and i.severity == "error" for i in every)
    score = max(0, round(mean - min(20, 2 * flaws)))
    kind = {"Sécurité": [i for i in every if is_security(i)],
            "Fiabilité": [i for i in every if not is_security(i) and i.severity == "error"],
            "Maintenabilité": [i for i in every if not is_security(i) and i.severity != "error"]}
    weight = {"error": 15, "warn": 4, "info": 1}
    scale = max(1.0, len(files) / 10)
    parts = {name: max(0, round(100 - sum(weight.get(i.severity, 0) for i in found) / scale))
             for name, found in kind.items()}
    return Health(root, score, grade(score), parts, files, links)


def rescan(health: Health, analysis_issues: list[Issue], path: str) -> Health:
    """Réexamine UN fichier (après correction), sans relancer toute l'analyse.

    Les motifs de sécurité sont relus sur le disque ; les remarques du moteur datent de la dernière analyse.
    """
    known = [i for i in analysis_issues if i.file == path]
    entry = health.files[path]
    entry.issues = file_issues(health.root, path, known)
    entry.score = score_of(entry.issues, entry.loc)
    return summarize(health.root, health.files, health.links)
