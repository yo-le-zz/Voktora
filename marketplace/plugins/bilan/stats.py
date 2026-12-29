"""Calcul du bilan à partir des historiques Git. Aucune interface, aucun réseau : tout est testable."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

LANGUAGES = {"py": "Python", "rs": "Rust", "js": "JavaScript", "jsx": "JavaScript", "ts": "TypeScript",
             "tsx": "TypeScript", "c": "C", "h": "C", "cpp": "C++", "cc": "C++", "hpp": "C++", "cs": "C#",
             "java": "Java", "kt": "Kotlin", "go": "Go", "lua": "Lua", "rb": "Ruby", "php": "PHP", "sh": "Shell",
             "html": "HTML", "css": "CSS", "scss": "CSS", "qml": "QML", "asm": "Assembleur", "s": "Assembleur",
             "swift": "Swift", "dart": "Dart", "vue": "Vue", "svelte": "Svelte", "sql": "SQL", "ps1": "PowerShell"}
PERIODS = {"month": "Ce mois-ci", "year": "Cette année", "all": "Depuis le début"}
DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MARK = "\x01"


def since(period: str, today: dt.date) -> str | None:
    """Date de début pour `git log --since`, ou None pour tout l'historique."""
    if period == "month":
        return today.replace(day=1).isoformat() + "T00:00:00"
    return today.replace(month=1, day=1).isoformat() + "T00:00:00" if period == "year" else None


def log_command(period: str, today: dt.date) -> list[str]:
    command = ["git", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false", "log", "--all", "--no-merges",
               "--no-ext-diff", "--no-textconv", f"--format={MARK}%at|%ae", "--numstat"]
    if start := since(period, today):
        command.append(f"--since={start}")
    return command


def parse(text: str, emails: set[str]) -> list[tuple[int, list[tuple[str, int, int]]]]:
    """[(horodatage, [(fichier, ajouts, suppressions)])] pour mes commits (tous si aucune adresse connue)."""
    commits, keep = [], False
    for line in text.splitlines():
        if line.startswith(MARK):
            stamp, _, email = line[1:].partition("|")
            keep = stamp.isdigit() and (not emails or email.strip().lower() in emails)
            if keep:
                commits.append((int(stamp), []))
        elif keep and line.count("\t") == 2:
            added, removed, name = line.split("\t")
            commits[-1][1].append((name, int(added) if added.isdigit() else 0, int(removed) if removed.isdigit() else 0))
    return commits


def longest_streak(days: set[dt.date]) -> int:
    best = run = 0
    previous = None
    for day in sorted(days):
        run = run + 1 if previous and (day - previous).days == 1 else 1
        best, previous = max(best, run), day
    return best


def summarize(projects: dict[str, list]) -> dict:
    """`projects` : {nom: commits}. Les heures sont celles de la machine."""
    languages, hours, weekdays, per_project = Counter(), Counter(), Counter(), Counter()
    days: set[dt.date] = set()
    commits = added = removed = 0
    files: set[tuple[str, str]] = set()
    for name, items in projects.items():
        for stamp, changes in items:
            moment = dt.datetime.fromtimestamp(stamp)
            commits += 1
            per_project[name] += 1
            hours[moment.hour] += 1
            weekdays[moment.weekday()] += 1
            days.add(moment.date())
            for path, plus, minus in changes:
                language = LANGUAGES.get(Path(path).suffix.lstrip(".").lower())
                files.add((name, path))
                if language:                                  # les fichiers générés n'ont pas de langage : ignorés
                    languages[language] += plus + minus
                    added += plus
                    removed += minus
    return {"commits": commits, "added": added, "removed": removed, "files": len(files), "active_days": len(days),
            "streak": longest_streak(days), "projects": len(per_project), "languages": languages.most_common(8),
            "hours": [hours[h] for h in range(24)], "weekdays": [weekdays[d] for d in range(7)],
            "top_projects": per_project.most_common(6)}


def personality(s: dict) -> list[tuple[str, str]]:
    """Quelques traits tirés des habitudes. C'est un jeu, pas un jugement."""
    total = s["commits"]
    if total < 5:
        return [("Page blanche", "Pas encore assez de commits pour dessiner un portrait.")]
    night = sum(s["hours"][h] for h in (22, 23, 0, 1, 2, 3, 4)) / total
    morning = sum(s["hours"][5:10]) / total
    weekend = sum(s["weekdays"][5:]) / total
    traits = []
    if night >= 0.3:
        traits.append(("Oiseau de nuit", f"{night:.0%} de vos commits sont faits entre 22 h et 5 h."))
    elif morning >= 0.3:
        traits.append(("Lève-tôt", f"{morning:.0%} de vos commits arrivent avant 10 h."))
    if weekend >= 0.4:
        traits.append(("Codeur du week-end", f"{weekend:.0%} de vos commits tombent samedi ou dimanche."))
    if len(s["languages"]) >= 4:
        traits.append(("Polyglotte", f"{len(s['languages'])} langages différents."))
    elif len(s["languages"]) == 1:
        traits.append(("Spécialiste", f"Fidèle à {s['languages'][0][0]}."))
    if s["projects"] >= 8:
        traits.append(("Explorateur", f"{s['projects']} projets touchés : la curiosité avant tout."))
    elif s["projects"] == 1:
        traits.append(("Tête dans le guidon", "Un seul projet, à fond."))
    if s["streak"] >= 7:
        traits.append(("Marathonien", f"{s['streak']} jours d'affilée."))
    if s["removed"] > s["added"] * 0.6 and s["removed"] > 200:
        traits.append(("Grand nettoyeur", "Vous supprimez presque autant que vous écrivez."))
    return traits or [("Équilibré", "Un rythme régulier, sans excès.")]


def markdown(period: str, s: dict) -> str:
    lines = [f"# Mon bilan — {PERIODS[period]}", "",
             f"- {s['commits']} commits sur {s['projects']} projet(s)", f"- +{s['added']} / −{s['removed']} lignes",
             f"- {s['active_days']} jours actifs, meilleure série : {s['streak']}", "", "## Langages"]
    lines += [f"- {name} : {count} lignes modifiées" for name, count in s["languages"]] or ["- —"]
    lines += ["", "## Profil (pour s'amuser)"] + [f"- **{title}** : {text}" for title, text in personality(s)]
    return "\n".join(lines)
