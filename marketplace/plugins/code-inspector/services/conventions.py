"""Conventions recommandées par langage : ce qui n'est pas suivi, et comment le corriger.

Vérifications volontairement simples (PEP 8, usages courants de JavaScript, Rust, C/C++, shell, HTML) : elles complètent
les outils officiels (ruff, eslint, rustfmt, clippy…) sans les remplacer.
"""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

LANGS = {"py": "Python", "js": "JavaScript", "jsx": "JavaScript", "ts": "TypeScript", "tsx": "TypeScript", "rs": "Rust",
         "c": "C / C++", "h": "C / C++", "cpp": "C / C++", "hpp": "C / C++", "cc": "C / C++", "sh": "Shell", "html": "HTML"}
SKIP = {".git", "node_modules", "target", ".venv", "venv", "__pycache__", "dist", "build", "vendor", ".next"}
MAX_BYTES, MAX_FILES, MAX_LINES_PER_RULE = 512 * 1024, 4000, 5


@dataclass
class Rule:
    ident: str
    lang: str
    title: str
    fix: str
    hits: list[tuple[str, int]] = field(default_factory=list)      # (fichier, ligne)


@dataclass
class Report:
    rules: list[Rule]
    compliance: dict[str, tuple[int, int]]                        # langage -> (fichiers conformes, fichiers)
    project: list[tuple[str, str]]                                # (manque, comment corriger)

    def percent(self, lang: str) -> int:
        good, total = self.compliance[lang]
        return round(100 * good / total) if total else 100


def _rule(ident, lang, title, fix):
    return ident, (lang, title, fix)


RULES = dict((
    _rule("py-func", "Python", "Fonctions et méthodes en snake_case", "Renommez « monNom » en « mon_nom » (PEP 8)."),
    _rule("py-class", "Python", "Classes en PascalCase", "Renommez « ma_classe » en « MaClasse »."),
    _rule("py-line", "Python", "Lignes de 120 caractères au plus", "Coupez la ligne, ou lancez « ruff format »."),
    _rule("py-tab", "Python", "Indentation par 4 espaces", "Remplacez les tabulations par 4 espaces."),
    _rule("py-except", "Python", "Pas de « except: » nu", "Nommez l'exception : « except ValueError: »."),
    _rule("py-default", "Python", "Pas de valeur par défaut modifiable", "Utilisez None, puis créez la liste dans la fonction."),
    _rule("py-star", "Python", "Pas d'« import * »", "Importez les noms utilisés, un par un."),
    _rule("js-var", "JavaScript", "« let » ou « const » plutôt que « var »", "Utilisez « const », ou « let » si la valeur change."),
    _rule("js-eq", "JavaScript", "Égalité stricte", "Remplacez « == » par « === » et « != » par « !== »."),
    _rule("js-log", "JavaScript", "Pas de console.log oublié", "Retirez-le, ou passez par un journal désactivable."),
    _rule("js-line", "JavaScript", "Lignes de 120 caractères au plus", "Coupez la ligne, ou lancez « prettier »."),
    _rule("rs-func", "Rust", "Fonctions en snake_case", "Renommez en snake_case ; « cargo clippy » le signale aussi."),
    _rule("rs-type", "Rust", "Types en PascalCase", "Renommez la structure ou l'énumération en PascalCase."),
    _rule("rs-unwrap", "Rust", "Éviter « unwrap() » hors des tests", "Propagez l'erreur avec « ? » ou traitez-la."),
    _rule("rs-line", "Rust", "Lignes de 100 caractères au plus", "Lancez « cargo fmt »."),
    _rule("c-guard", "C / C++", "En-tête protégé contre la double inclusion", "Ajoutez « #pragma once » en tête."),
    _rule("c-using", "C / C++", "Pas de « using namespace » dans un en-tête", "Écrivez « std:: » à chaque usage."),
    _rule("sh-bang", "Shell", "Script avec shebang", "Ajoutez « #!/usr/bin/env bash » en première ligne."),
    _rule("sh-strict", "Shell", "Arrêt à la première erreur", "Ajoutez « set -euo pipefail » après le shebang."),
    _rule("html-lang", "HTML", "Langue de la page déclarée", "Écrivez « <html lang=\"fr\"> »."),
    _rule("html-alt", "HTML", "Images avec texte de remplacement", "Ajoutez « alt=\"…\" » (vide si décorative)."),
))
_SNAKE = re.compile(r"_{0,2}[a-z][a-z0-9_]*_{0,2}\Z|_+\Z|_*[A-Z0-9_]+\Z")
_PASCAL = re.compile(r"_*[A-Z][A-Za-z0-9]*\Z")
_IMPOSED = re.compile(r"(?:visit_[A-Z]|[a-z]+[A-Z][A-Za-z]*Event\Z|setUp|tearDown|do_[A-Z])")   # noms imposés par une API
_STRING = re.compile(r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)""")


def _python(text: str):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        tree = None
    for node in ast.walk(tree) if tree else ():
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qt_override = bool(re.match(r"[a-z]+[A-Z]", node.name)) and node.args.args[:1] and node.args.args[0].arg == "self"
            if not _SNAKE.match(node.name) and not _IMPOSED.match(node.name) and not qt_override:
                yield "py-func", node.lineno
            if any(isinstance(d, (ast.List, ast.Dict, ast.Set)) for d in node.args.defaults + node.args.kw_defaults if d):
                yield "py-default", node.lineno
        elif isinstance(node, ast.ClassDef) and not _PASCAL.match(node.name):
            yield "py-class", node.lineno
        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            yield "py-except", node.lineno
        elif isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            yield "py-star", node.lineno
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > 120:
            yield "py-line", number
        if line.startswith("\t"):
            yield "py-tab", number


def _lines(text: str):
    """(numéro, ligne sans chaînes ni commentaire de fin)."""
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith(("//", "*", "/*")):
            yield number, line, _STRING.sub('""', line).split("//")[0]


def _javascript(path: str, text: str):
    tests = "test" in path.lower() or "spec" in path.lower()
    for number, line, code in _lines(text):
        if re.search(r"(?<![\w.])var\s+\w", code):
            yield "js-var", number
        if re.search(r"(?<![=!<>])(==|!=)(?!=)", code) and not re.search(r"[=!]=\s*null\b", code):
            yield "js-eq", number
        if "console.log(" in code and not tests:
            yield "js-log", number
        if len(line) > 120:
            yield "js-line", number


def _rust(path: str, text: str):
    tests = path.startswith("tests/") or "/tests/" in path
    for number, line, code in _lines(text):
        tests = tests or "#[cfg(test)]" in line
        match = re.search(r"\bfn\s+([A-Za-z_]\w*)", code)
        if match and re.search(r"[A-Z]", match.group(1)) and "no_mangle" not in line and "extern" not in code:
            yield "rs-func", number
        match = re.search(r"\b(?:struct|enum|trait)\s+([A-Za-z_]\w*)", code)
        if match and not _PASCAL.match(match.group(1)):
            yield "rs-type", number
        if ".unwrap()" in code and not tests:
            yield "rs-unwrap", number
        if len(line) > 100:
            yield "rs-line", number


def check_text(path: str, text: str) -> list[tuple[str, int]]:
    """[(règle, ligne)] pour un fichier."""
    ext = Path(path).suffix.lstrip(".").lower()
    if ext == "py":
        return list(_python(text))
    if ext in ("js", "jsx", "ts", "tsx"):
        return list(_javascript(path, text))
    if ext == "rs":
        return list(_rust(path, text))
    found = []
    if ext in ("h", "hpp"):
        if "#pragma once" not in text and not re.search(r"#ifndef\s+\w+\s*\n\s*#define", text):
            found.append(("c-guard", 1))
        found += [("c-using", n) for n, _l, code in _lines(text) if re.search(r"\busing\s+namespace\b", code)]
    elif ext == "sh":
        if not text.startswith("#!"):
            found.append(("sh-bang", 1))
        if not re.search(r"^\s*set\s+-[a-z]*e", text, re.M):
            found.append(("sh-strict", 1))
    elif ext == "html":
        match = re.search(r"<html\b[^<>]{0,500}>", text, re.I)
        if match and "lang=" not in match.group().lower():
            found.append(("html-lang", text.count("\n", 0, match.start()) + 1))
        found += [("html-alt", text.count("\n", 0, m.start()) + 1) for m in re.finditer(r"<img\b[^<>]{0,2000}>", text, re.I)
                  if "alt=" not in m.group().lower()]
    return found


def _project(root: Path, names: set[str], langs: set[str]) -> list[tuple[str, str]]:
    lower = {n.lower() for n in names}
    missing = []

    def need(ok: bool, what: str, fix: str) -> None:
        if not ok:
            missing.append((what, fix))

    need(any(n.startswith("readme") for n in lower), "Pas de README", "Décrivez le projet et son lancement dans README.md.")
    need(any(n.startswith(("license", "licence", "copying")) for n in lower), "Pas de licence",
         "Ajoutez un fichier LICENSE (choosealicense.com).")
    need(".gitignore" in lower, "Pas de .gitignore", "Excluez les fichiers générés et les secrets.")
    need(any((root / d).is_dir() for d in ("tests", "test", "__tests__", "spec")) or "Rust" in langs,
         "Pas de dossier de tests", "Créez tests/ avec au moins un test.")
    if "Python" in langs:
        need(bool(lower & {"pyproject.toml", "requirements.txt", "setup.py"}), "Dépendances Python non déclarées",
             "Ajoutez pyproject.toml ou requirements.txt.")
    if "package.json" in lower:
        need(bool(lower & {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb"}), "Pas de fichier de verrouillage",
             "Versionnez package-lock.json (ou équivalent).")
    return missing


def check(root: Path | str, cancel=None) -> Report:
    root = Path(root)
    rules = {ident: Rule(ident, *value) for ident, value in RULES.items()}
    compliance: dict[str, list[int]] = {}
    seen = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in sorted(files):
            lang = LANGS.get(Path(name).suffix.lstrip(".").lower())
            path = Path(folder) / name
            if not lang or seen >= MAX_FILES or path.is_symlink() or (cancel and cancel()):
                continue
            try:
                if path.stat().st_size > MAX_BYTES or name.endswith((".min.js", ".d.ts")):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            seen += 1
            relative = path.relative_to(root).as_posix()
            hits = check_text(relative, text)
            count = compliance.setdefault(lang, [0, 0])
            count[0] += not hits
            count[1] += 1
            for ident, line in hits:
                rules[ident].hits.append((relative, line))
    names = {p.name for p in root.iterdir()} if root.is_dir() else set()
    broken = sorted((r for r in rules.values() if r.hits), key=lambda r: (r.lang, -len(r.hits)))
    return Report(broken, {k: tuple(v) for k, v in sorted(compliance.items())}, _project(root, names, set(compliance)))
