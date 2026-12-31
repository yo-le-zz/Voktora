"""Onglet « Conventions » : conformité par langage, règles non suivies et façon de les corriger."""

from __future__ import annotations

from html import escape

from PySide6.QtWidgets import QTextBrowser

from ..services import conventions


def to_html(report: conventions.Report) -> str:
    def colour(percent: int) -> str:
        return "#2fa968" if percent >= 80 else "#c98a12" if percent >= 50 else "#e2556b"

    parts = ["<h3>Conformité par langage</h3><p>"]
    parts += [f"<b style='color:{colour(report.percent(lang))}'>{escape(lang)} : {report.percent(lang)} %</b> "
              f"<small>({good}/{total} fichiers sans remarque)</small><br>"
              for lang, (good, total) in report.compliance.items()] or ["Aucun fichier d'un langage pris en charge."]
    parts.append("</p>")
    for rule in report.rules:
        where = "<br>".join(f"{escape(path)} : ligne {line}" for path, line in rule.hits[:conventions.MAX_LINES_PER_RULE])
        more = len(rule.hits) - conventions.MAX_LINES_PER_RULE
        parts.append(f"<p><b style='color:#4f8ef7'>{escape(rule.lang)}</b> · <b>{escape(rule.title)}</b> "
                     f"— {len(rule.hits)} cas<br><i>Correction : {escape(rule.fix)}</i><br><small>{where}"
                     f"{f'<br>… et {more} autre(s)' if more > 0 else ''}</small></p>")
    if report.project:
        parts.append("<h3>Projet</h3>")
        parts += [f"<p><b style='color:#e8703a'>{escape(what)}</b><br><i>{escape(fix)}</i></p>" for what, fix in report.project]
    if not report.rules and not report.project:
        parts.append("<p style='color:#2fa968'><b>Toutes les conventions vérifiées sont suivies.</b></p>")
    parts.append("<p><small>Vérifications simples : elles ne remplacent pas ruff, eslint, rustfmt ou clippy.</small></p>")
    return "".join(parts)


class ConventionsView(QTextBrowser):
    def set_root(self, root) -> None:
        self.setHtml(to_html(conventions.check(root)))
