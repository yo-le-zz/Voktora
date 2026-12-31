"""
Voktora — ui_dialogs.plugins_dialog
Gestionnaire de plugins : onglet « Installés » (activer, désactiver, désinstaller, erreurs) et
onglet « Marketplace » (parcourir, installer, mettre à jour depuis le dépôt GitHub).
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import icons
import plugins
from plugins import look, market
from plugins.manifest import PERMISSIONS
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from task_worker import TaskWorker

CONTRIBUTE_URL = "https://github.com/yo-le-zz/Voktora/blob/main/marketplace/README.md"
WARNING = (
    "Un plugin est du code qui s'exécute avec VOS droits sur cet ordinateur. Les permissions ci-dessus "
    "sont déclarées par l'auteur et relues par le mainteneur, mais ce n'est pas un bac à sable : "
    "n'installez que des plugins dont vous avez confiance en l'auteur."
)


COMMUNITY_WARNING = (
    "PLUGIN COMMUNAUTAIRE : écrit et hébergé par un tiers, pas par le mainteneur de Voktora. Son code est figé "
    "sur le commit indiqué (relu à l'acceptation) ; toute modification ultérieure de son dépôt n'est PAS "
    "installée tant qu'une nouvelle version n'a pas été re-validée."
)


def _permission_lines(permissions: list[str]) -> str:
    if not permissions:
        return "• Aucune permission demandée"
    return "\n".join(f"• {PERMISSIONS.get(p, p)}  ({p})" for p in permissions)


def _escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _sandbox_lines(sandbox: dict) -> list[str]:
    from plugins.sandbox_schema import describe
    return describe(sandbox)


def _wasm_details(info) -> str:
    """Droits, consommation et journal d'un plugin WebAssembly chargé (tout texte du plugin est échappé)."""
    host = getattr(info, "wasm", None)
    if host is None:
        return ""
    s = host.stats()
    lines = "".join(f"<li>{_escape(line)}</li>" for line in _sandbox_lines(host.broker.sandbox))
    journal = "\n".join(text for _time, _level, text in list(host.logs)[-30:])
    return (f"<p><b>Bac à sable WebAssembly</b>{' — arrêté' if s['stopped'] else ''}</p><ul>{lines}</ul>"
            f"<p>{s['calls']} appel(s), {s['traps']} erreur(s) fatale(s), mémoire {s['memory_bytes'] / 1048576:.1f} / "
            f"{s['memory_limit'] >> 20} Mo, dernier appel {s['fuel_last'] / 1e6:.0f} M d'instructions.<br>"
            f"{s['net_requests']} requête(s) réseau, {s['net_bytes'] // 1024} Ko ; {s['write_bytes'] // 1024} Ko écrits.</p>"
            + (f"<p><b>Journal</b></p><pre>{_escape(journal[-3000:])}</pre>" if journal else ""))


def _details_html(title: str, version: str, author: str, description: str, permissions: list[str],
                  extra: str = "", color: str = "#4f8ef7") -> str:
    safe = lambda text: (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    risky = {"shell", "network", "files"}
    perms = "".join(f"<li><span style='color:{'#e8703a' if p in risky else '#2fa968'}'>●</span> "
                    f"{PERMISSIONS.get(p, p)} <code>{p}</code></li>" for p in permissions) \
        or "<li><span style='color:#2fa968'>●</span> Aucune permission demandée</li>"
    return (f"<h2 style='margin:0;color:{color}'>{safe(look.pretty(title))} "
            f"<small style='color:#8a8f99'>v{safe(version)}</small></h2>"
            f"<p style='margin:2px 0 8px 0'><i>par <span style='color:{color}'>{safe(author)}</span></i></p>"
            f"<p>{safe(description) or '—'}</p><b style='color:{color}'>Permissions</b>"
            f"<ul style='list-style-type:none'>{perms}</ul>{extra}")


class PluginsDialog(QDialog):
    """Gestionnaire de plugins et marketplace."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Plugins — Voktora")
        self.setMinimumSize(760, 520)
        self.resize(900, 640)
        self._market_entries: list[market.MarketEntry] = []
        self._worker: TaskWorker | None = None
        self._installing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)
        self._tabs = QTabWidget()
        root.addWidget(self._tabs, stretch=1)
        self._tabs.addTab(self._build_installed_tab(), icons.icon("mdi:puzzle-outline"), "Installés")
        self._tabs.addTab(self._build_market_tab(), icons.icon("mdi:storefront-outline"), "Marketplace")
        self._tabs.addTab(self._build_options_tab(), icons.icon("mdi:tune-variant"), "Options")
        self._tabs.currentChanged.connect(self._on_tab)

        self._bar = QProgressBar()
        self._bar.setFixedHeight(8)
        self._bar.setTextVisible(False)
        self._bar.hide()
        root.addWidget(self._bar)
        footer = QHBoxLayout()
        self._status = QLabel("")
        self._status.setWordWrap(True)
        footer.addWidget(self._status, stretch=1)
        btn_close = QPushButton("Fermer")
        btn_close.setMinimumHeight(34)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        root.addLayout(footer)

        self._refresh_installed()

    # ── Onglet Installés ──────────────────────────────────────────────────────────
    def _build_installed_tab(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(4, 12, 4, 4)
        v.setSpacing(10)
        hint = QLabel(f"Dossier : <code>{plugins.plugins_dir()}</code>")
        hint.setTextFormat(Qt.RichText)
        hint.setStyleSheet("font-size: 11px;")
        v.addWidget(hint)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Plugin", "Version", "Auteur", "Statut"])
        self._tree.setRootIsDecorated(False)
        self._tree.setColumnWidth(0, 220)
        self._tree.currentItemChanged.connect(self._on_installed_selected)
        v.addWidget(self._tree, stretch=2)

        self._installed_details = QTextBrowser()
        self._installed_details.setMinimumHeight(140)
        v.addWidget(self._installed_details, stretch=2)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._btn_toggle = QPushButton("Désactiver")
        self._btn_toggle.clicked.connect(self._toggle_selected)
        self._btn_remove = QPushButton("Désinstaller")
        self._btn_remove.clicked.connect(self._remove_selected)
        self._btn_stop = QPushButton("Arrêter")
        self._btn_stop.setToolTip("Interrompt immédiatement un plugin WebAssembly (jusqu'au prochain rechargement)")
        self._btn_stop.clicked.connect(self._stop_selected)
        self._btn_stop.setVisible(False)
        btn_reload = QPushButton("Recharger")
        btn_reload.clicked.connect(self._reload)
        btn_local = QPushButton("Installer depuis un fichier…")
        btn_local.clicked.connect(self._install_local)
        btn_open = QPushButton("Ouvrir le dossier")
        btn_open.clicked.connect(self._open_dir)
        for button in (self._btn_toggle, self._btn_remove, self._btn_stop, btn_reload, btn_local, btn_open):
            button.setMinimumHeight(34)
            row.addWidget(button)
        row.addStretch()
        v.addLayout(row)
        from PySide6.QtWidgets import QCheckBox
        self._auto_update = QCheckBox("Mettre à jour automatiquement les plugins du marketplace "
                                      "(jamais si une nouvelle permission est demandée)")
        self._auto_update.setChecked(market.auto_update_enabled())
        self._auto_update.toggled.connect(market.set_auto_update)
        v.addWidget(self._auto_update)
        self._on_installed_selected(None, None)
        return page

    def _refresh_installed(self, select: str = "") -> None:
        self._tree.clear()
        for info in plugins.get_all():
            if info.error:
                status = "Erreur"
            elif not info.enabled:
                status = "Désactivé"
            elif getattr(info, "wasm", None) is not None and info.wasm.stats()["stopped"]:
                status = "Arrêté"
            else:
                status = "Actif" + (" (ancien format)" if info.legacy else "") \
                + (" · communauté" if info.tier == "community" else "")
            item = QTreeWidgetItem([look.pretty(info.name), info.version, info.author, status])
            item.setForeground(0, QColor(look.accent(info.id)))
            item.setForeground(3, QColor({"Actif": "#2fa968", "Erreur": "#e2556b", "Arrêté": "#e8703a"}.get(
                status.split(" ")[0], "#8a8f99")))
            item.setData(0, Qt.UserRole, info.id)
            if info.error:
                item.setIcon(0, icons.icon("mdi:alert-circle-outline", color="#e07c82"))
            elif not info.enabled:
                item.setIcon(0, icons.icon("mdi:pause-circle-outline"))
            else:
                item.setIcon(0, look.tile_icon(info.id, info.name))
            self._tree.addTopLevelItem(item)
            if select and info.id == select:
                self._tree.setCurrentItem(item)
        if not plugins.get_all():
            self._installed_details.setHtml(
                "<p>Aucun plugin installé. Ouvrez l'onglet <b>Marketplace</b> pour en découvrir.</p>")

    def _selected_info(self) -> plugins.PluginInfo | None:
        item = self._tree.currentItem()
        return plugins.find(item.data(0, Qt.UserRole)) if item else None

    def _on_installed_selected(self, _current, _previous) -> None:
        info = self._selected_info()
        self._btn_toggle.setEnabled(info is not None)
        self._btn_remove.setEnabled(info is not None)
        host = getattr(info, "wasm", None)
        self._btn_stop.setVisible(host is not None and info.loaded)
        self._btn_stop.setEnabled(host is not None and not host.stats()["stopped"])
        if info is None:
            return
        self._btn_toggle.setText("Activer" if not info.enabled else "Désactiver")
        extra = ""
        if info.legacy:
            extra += ("<p><b>Ancien format (fichier .py)</b> : toutes les permissions. "
                      "Préférez un dossier avec <code>plugin.json</code>.</p>")
        if info.origin == "market":
            where = f" — <a href='{info.repo}'>{info.repo}</a> @ <code>{info.commit[:7]}</code>" if info.repo else ""
            extra += ("<p><b>" + ("Communauté" if info.tier == "community" else "Officiel")
                      + f"</b> : fichiers verrouillés (SHA-256 vérifié à chaque démarrage){where}</p>")
        elif not info.legacy:
            extra += "<p><b>Installé localement</b> : non vérifié par le marketplace.</p>"
        extra += _wasm_details(info)
        if info.slow:
            extra += "<p><b>Lent :</b> " + ", ".join(info.slow) + "</p>"
        if info.error:
            extra += f"<p><b>Erreur de chargement :</b></p><pre>{_escape(info.error)}</pre>"
        elif info.errors:
            extra += f"<p><b>Dernière erreur :</b></p><pre>{_escape(info.errors[-1][-900:])}</pre>"
        self._installed_details.setHtml(_details_html(
            info.name, info.version, info.author, info.description,
            ["ui", "projects.read", "files", "network", "shell"] if info.legacy else info.permissions, extra,
            look.accent(info.id)))

    def _stop_selected(self) -> None:
        info = self._selected_info()
        host = getattr(info, "wasm", None)
        if host is not None:
            host.stop()
            self._refresh_installed(info.id)
            self._status.setText(f"« {info.name} » arrêté. « Recharger » le relance.")

    def _toggle_selected(self) -> None:
        info = self._selected_info()
        if info is None:
            return
        plugins.set_enabled(info.id, not info.enabled)
        self._refresh_installed(select=info.id)
        self._status.setText(f"« {info.name} » {'activé' if info.enabled else 'désactivé'}.")

    def _remove_selected(self) -> None:
        info = self._selected_info()
        if info is None:
            return
        purge = QMessageBox.question(
            self, "Désinstaller",
            f"Désinstaller « {info.name} » ?\n\nSes données (réglages) seront supprimées aussi.")
        if purge != QMessageBox.Yes:
            return
        try:
            if info.legacy:
                plugins.unload(info)
                Path(info.path).unlink(missing_ok=True)
            else:
                market.uninstall(info.id, purge_data=True)
        except (OSError, market.MarketError) as exc:
            QMessageBox.warning(self, "Plugins", f"Impossible de désinstaller : {exc}")
            return
        self._reload()
        self._status.setText(f"« {info.name} » désinstallé.")

    def _reload(self) -> None:
        plugins.load_all()
        self._refresh_installed()
        self._refresh_market_states()

    def _install_local(self) -> None:
        choice = QMessageBox(self)
        choice.setWindowTitle("Installer un plugin")
        choice.setText("Que voulez-vous installer ?")
        btn_zip = choice.addButton("Archive .zip", QMessageBox.AcceptRole)
        btn_dir = choice.addButton("Dossier", QMessageBox.AcceptRole)
        choice.addButton("Annuler", QMessageBox.RejectRole)
        choice.exec()
        if choice.clickedButton() is btn_zip:
            name, _ = QFileDialog.getOpenFileName(self, "Archive de plugin", "", "Plugin (*.zip)")
        elif choice.clickedButton() is btn_dir:
            name = QFileDialog.getExistingDirectory(self, "Dossier du plugin")
        else:
            return
        if not name:
            return
        try:
            man = market.read_local_manifest(Path(name))
        except market.MarketError as exc:
            QMessageBox.warning(self, "Plugin invalide", str(exc))
            return
        rights = "\n\n" + "\n".join(_sandbox_lines(man.sandbox)) if man.lang == "wasm" else ""
        if not self._confirm_install(man.name, man.version, man.author, man.permissions, local=True, extra=rights):
            return
        try:
            market.install_from_path(Path(name))
        except market.MarketError as exc:
            QMessageBox.warning(self, "Installation impossible", str(exc))
            return
        self._reload()
        self._refresh_installed(select=man.id)
        self._status.setText(f"« {man.name} » installé.")

    def _open_dir(self) -> None:
        plugins.plugins_dir().mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(plugins.plugins_dir())))

    # ── Onglet Marketplace ────────────────────────────────────────────────────────────
    # ── Onglet Options (réglages de chaque plugin, construits par Voktora) ────────────
    def _build_options_tab(self) -> QWidget:
        from PySide6.QtWidgets import QListWidget, QSplitter, QStackedWidget
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(4, 12, 4, 4)
        intro = QLabel("Les plugins qui déclarent des options apparaissent ici : Voktora construit et enregistre "
                       "leurs réglages (synchronisés entre vos PC avec les réglages de plugins).")
        intro.setWordWrap(True)
        v.addWidget(intro)
        split = QSplitter()
        self._opt_list = QListWidget()
        self._opt_stack = QStackedWidget()
        self._opt_empty = QLabel("Aucun plugin actif ne propose d'options.")
        self._opt_empty.setAlignment(Qt.AlignCenter)
        self._opt_stack.addWidget(self._opt_empty)
        self._opt_panels: dict[str, QWidget] = {}
        self._opt_list.currentItemChanged.connect(self._opt_select)
        split.addWidget(self._opt_list)
        split.addWidget(self._opt_stack)
        split.setSizes([220, 560])
        v.addWidget(split, 1)
        self._fill_options()
        return page

    def _fill_options(self) -> None:
        from .plugin_options_panel import PluginOptionsPanel
        self._opt_list.clear()
        for panel in self._opt_panels.values():
            self._opt_stack.removeWidget(panel)
            panel.deleteLater()
        self._opt_panels.clear()
        for info in plugins.get_all():
            if info.loaded and info.options is not None and (info.options.schema() or info.options.buttons):
                panel = PluginOptionsPanel(info.options)
                self._opt_stack.addWidget(panel)
                self._opt_panels[info.id] = panel
                item = QListWidgetItem(look.tile_icon(info.id, info.name), look.pretty(info.name))
                item.setData(Qt.UserRole, info.id)
                self._opt_list.addItem(item)
        if self._opt_list.count():
            self._opt_list.setCurrentRow(0)
        else:
            self._opt_stack.setCurrentWidget(self._opt_empty)

    def _opt_select(self, current, _previous) -> None:
        if current is not None and current.data(Qt.UserRole) in self._opt_panels:
            self._opt_stack.setCurrentWidget(self._opt_panels[current.data(Qt.UserRole)])

    def _build_market_tab(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(4, 12, 4, 4)
        v.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        from .catalog_search_bar import CatalogSearchBar
        self._search_bar = CatalogSearchBar("Rechercher un plugin (ex. git lang:python -docker is:new)")
        self._search = self._search_bar.edit
        self._search_bar.changed.connect(lambda _t: self._fill_market())
        btn_refresh = QPushButton("Actualiser")
        btn_refresh.setMinimumHeight(34)
        btn_refresh.clicked.connect(self._load_market)
        btn_contrib = QPushButton("Proposer un plugin")
        btn_contrib.setMinimumHeight(34)
        btn_contrib.setToolTip("Ouvre le guide de contribution (fork → Pull Request) sur GitHub")
        btn_contrib.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(CONTRIBUTE_URL)))
        top.addWidget(self._search_bar, stretch=1)
        self._btn_unsafe = QPushButton("Mode non vérifié")
        self._btn_unsafe.setCheckable(True)
        self._btn_unsafe.setMinimumHeight(34)
        self._btn_unsafe.setToolTip("« Download unsafe » : télécharge et installe SANS vérifier ni empreinte SHA-256, ni signature, ni analyse de sécurité")
        self._btn_unsafe.clicked.connect(self._toggle_unsafe)
        top.addWidget(btn_refresh)
        top.addWidget(self._btn_unsafe)
        top.addWidget(btn_contrib)
        v.addLayout(top)

        self._market_tree = QTreeWidget()
        self._market_tree.setHeaderLabels(["Plugin", "Version", "Auteur", "Origine", "État"])
        self._market_tree.setRootIsDecorated(False)
        self._market_tree.setColumnWidth(0, 220)
        self._market_tree.currentItemChanged.connect(self._on_market_selected)
        v.addWidget(self._market_tree, stretch=2)

        self._market_details = QTextBrowser()
        self._market_details.setMinimumHeight(140)
        v.addWidget(self._market_details, stretch=2)

        row = QHBoxLayout()
        self._btn_install = QPushButton("Installer")
        self._btn_install.setObjectName("primary")
        self._btn_install.setMinimumHeight(34)
        self._btn_install.setEnabled(False)
        self._btn_install.clicked.connect(self._install_selected)
        row.addStretch()
        self._btn_upd = QPushButton("Tout mettre à jour")
        self._btn_upd.setToolTip("Met à jour tous les plugins du marketplace qui ont une nouvelle version (jamais si de nouvelles permissions sont demandées)")
        self._btn_upd.clicked.connect(self._update_all)
        row.addWidget(self._btn_upd)
        self._btn_all = QPushButton("Tout installer")
        self._btn_all.setToolTip("Installe tous les plugins affichés par le filtre actuel qui ne sont pas installés (avec leurs dépendances)")
        self._btn_all.clicked.connect(self._install_all)
        row.addWidget(self._btn_all)
        row.addWidget(self._btn_install)
        v.addLayout(row)
        return page

    def _on_tab(self, index: int) -> None:
        if index == 1 and not self._market_entries and self._worker is None:
            self._load_market()
        elif index == 2:
            self._fill_options()

    def _busy(self, active: bool, message: str = "") -> None:
        self._bar.setRange(0, 0)
        self._bar.setVisible(active)
        if message:
            self._status.setText(message)

    _unsafe = False

    def _toggle_unsafe(self, checked: bool) -> None:
        if checked:
            answer = QMessageBox.warning(
                self, "Mode non vérifié",
                "Ce mode télécharge et installe SANS vérifier :\n• l'empreinte SHA-256 des fichiers\n• la signature de l'index\n"
                "• la concordance avec l'index et l'analyse de sécurité.\n\nUn serveur compromis ou une copie modifiée serait installé tel quel. "
                "À réserver à un marketplace que vous contrôlez (ex. index périmé pendant une re-signature).\n\nActiver ?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                self._btn_unsafe.setChecked(False)
                return
        self._unsafe = bool(self._btn_unsafe.isChecked())
        self._status.setText("Mode non vérifié ACTIVÉ : rien n'est vérifié." if self._unsafe else "Vérifications rétablies.")
        self._load_market()

    def _update_all(self) -> None:
        if self._installing or (self._worker is not None and self._worker.isRunning()):
            return
        todo = [e for e in self._market_entries if market.status(e) == "update" and e.compatible]
        if not todo:
            self._status.setText("Tous les plugins sont à jour.")
            return
        self._installing = True
        self._btn_install.setEnabled(False)
        self._busy(True, f"Mise à jour de {len(todo)} plugin(s)…")
        entries, unsafe = list(self._market_entries), self._unsafe
        self._worker = TaskWorker(lambda _ctx: market.auto_update(entries, force=True, unsafe=unsafe))
        self._worker.succeeded.connect(self._on_updated_all)
        self._worker.failed.connect(self._on_install_failed)
        self._worker.start()

    def _on_updated_all(self, report) -> None:
        self._installing = False
        text = f"{len(report.updated)} plugin(s) mis à jour."
        if report.skipped:
            text += " Non mis à jour : " + " ; ".join(f"{k} ({v})" for k, v in list(report.skipped.items())[:3])
        self._busy(False, text)
        plugins.load_all()
        self._refresh_installed()
        self._fill_market()

    def _load_market(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._busy(True, "Chargement du marketplace…")
        self._worker = TaskWorker(lambda _ctx, u=self._unsafe: market.fetch_index(unsafe=u))
        self._worker.succeeded.connect(self._on_market_loaded)
        self._worker.failed.connect(self._on_market_failed)
        self._worker.cancelled.connect(lambda: self._busy(False))
        self._worker.start()

    def _on_market_loaded(self, result) -> None:
        entries, cached = result
        self._market_entries = entries
        note = "."
        if cached:
            note = (" — ⚠ ANCIENNE COPIE : l'index en ligne est refusé (signature périmée)."
                    if "authentique" in market.last_error else " (copie hors ligne).")
        self._busy(False, f"{len(entries)} plugin(s) disponible(s){note}")
        self._status.setToolTip(market.last_error)
        self._fill_market()

    def _on_market_failed(self, message: str) -> None:
        self._busy(False, "")
        self._market_tree.clear()
        self._market_details.setHtml(
            f"<p><b>Marketplace indisponible.</b></p><p>{message}</p>"
            "<p>Vérifiez votre connexion, ou l'adresse du marketplace dans les réglages.</p>")
        self._status.setText("Marketplace indisponible.")

    _STATE_LABEL: ClassVar[dict[str, str]] = {"new": "", "update": "Mise à jour", "installed": "Installé"}

    def _market_docs(self):
        import catalog_search as cs
        docs = []
        for order, entry in enumerate(self._market_entries):
            state = market.status(entry)
            states = {state, "community" if entry.community else "official"}
            docs.append(cs.make_doc(entry.id, name=entry.name, description=entry.description, tags=entry.tags, author=entry.author,
                                    lang=entry.lang, perms=entry.permissions, states=states, order=order, payload=entry))
        return docs

    def _fill_market(self) -> None:
        import catalog_search as cs
        selected = self._selected_entry()
        index = cs.Index(self._market_docs())
        if getattr(self, "_indexed_count", None) != len(self._market_entries):
            self._indexed_count = len(self._market_entries)
            self._search_bar.set_index(index)
        found = index.search(self._search.text()) if self._search.text().strip() else sorted(index.docs, key=lambda d: d.name_l)
        self._visible_entries = [d.payload for d in found]
        self._search_bar.show_count(len(found), len(index.docs))
        todo = [e for e in self._visible_entries if market.status(e) == "new" and e.compatible]
        self._btn_all.setText(f"Tout installer ({len(todo)})")
        self._btn_all.setEnabled(bool(todo) and not self._installing)
        upd = [e for e in self._visible_entries if market.status(e) == "update" and e.compatible]
        self._btn_upd.setText(f"Tout mettre à jour ({len(upd)})")
        self._btn_upd.setEnabled(bool(upd) and not self._installing)
        self._market_tree.clear()
        for entry in self._visible_entries:
            state = market.status(entry)
            label = self._STATE_LABEL[state] if entry.compatible else "Incompatible"
            origin = "Communauté" if entry.community else "Officiel"
            item = QTreeWidgetItem([look.pretty(entry.name), entry.version, entry.author, origin, label])
            item.setForeground(0, QColor(look.accent(entry.id)))
            item.setForeground(4, QColor({"Installé": "#2fa968", "Mise à jour": "#c98a12"}.get(
                label.split(" (")[0].split(" →")[0], "#4f8ef7")))
            item.setData(0, Qt.UserRole, entry.id)
            item.setIcon(0, icons.icon("mdi:check-circle-outline", color="#7cc096") if state == "installed"
                         else look.tile_icon(entry.id, entry.name))
            self._market_tree.addTopLevelItem(item)
            if selected is not None and selected.id == entry.id:
                self._market_tree.setCurrentItem(item)
        if self._market_tree.currentItem() is None and self._market_tree.topLevelItemCount():
            self._market_tree.setCurrentItem(self._market_tree.topLevelItem(0))
        self._on_market_selected(self._market_tree.currentItem(), None)

    def _install_all(self) -> None:
        if self._installing or (self._worker is not None and self._worker.isRunning()):
            return
        todo = [e for e in getattr(self, "_visible_entries", []) if market.status(e) == "new" and e.compatible]
        if not todo:
            return
        permissions = sorted(set().union(*[set(e.permissions) for e in todo]))
        community = [e.name for e in todo if e.community]
        native = [e.name for e in todo if e.lang == "rust"]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Tout installer")
        box.setText(f"Installer {len(todo)} plugin(s) ?")
        box.setInformativeText(
            "Plugins : " + ", ".join(e.name for e in todo[:12]) + ("…" if len(todo) > 12 else "")
            + f"\n\nPermissions demandées au total :\n{_permission_lines(permissions)}"
            + (f"\n\nCOMMUNAUTÉ (non écrits par le mainteneur) : {', '.join(community)}" if community else "")
            + (f"\n\nCODE NATIF (Rust, non restreint) : {', '.join(native)}" if native else "") + f"\n\n{WARNING}")
        box.addButton("Tout installer", QMessageBox.AcceptRole)
        cancel = box.addButton("Annuler", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is cancel:
            return
        self._installing = True
        self._btn_install.setEnabled(False)
        self._btn_all.setEnabled(False)
        self._busy(True, f"Installation de {len(todo)} plugin(s)…")
        entries, unsafe = list(self._market_entries), self._unsafe

        def work(ctx):
            failed = []
            for n, entry in enumerate(todo, 1):
                try:
                    if market.status(entry) == "new":
                        market.install_with_dependencies(entry, entries, on_progress=None, unsafe=unsafe)
                except Exception as exc:  # noqa: BLE001
                    failed.append(f"{entry.name} : {exc}")
                ctx.progress(n, len(todo), entry.name)
            return failed

        self._worker = TaskWorker(work)
        self._worker.progress.connect(self._on_install_progress)
        self._worker.succeeded.connect(self._on_all_installed)
        self._worker.failed.connect(self._on_install_failed)
        self._worker.start()

    def _on_all_installed(self, failed) -> None:
        self._installing = False
        self._busy(False, "Installation terminée." if not failed else f"{len(failed)} échec(s) : " + " ; ".join(failed[:3]))
        try:
            import plugins
            plugins.load_all()
        except Exception:  # noqa: BLE001
            pass
        self._fill_market()

    def _refresh_market_states(self) -> None:
        if self._market_entries:
            self._fill_market()

    def _selected_entry(self) -> market.MarketEntry | None:
        item = self._market_tree.currentItem()
        if item is None:
            return None
        wanted = item.data(0, Qt.UserRole)
        return next((e for e in self._market_entries if e.id == wanted), None)

    def _on_market_selected(self, _current, _previous) -> None:
        entry = self._selected_entry()
        if entry is None:
            self._btn_install.setEnabled(False)
            return
        state = market.status(entry)
        extra = f"<p><a href='{entry.homepage}'>{entry.homepage}</a></p>" if entry.homepage else ""
        if entry.community:
            extra += (f"<p><b>Communauté</b> — dépôt <a href='{entry.repo}'>{entry.repo}</a><br>"
                      f"commit épinglé <code>{entry.short_commit}</code> (code figé, vérifié à chaque démarrage)</p>")
        else:
            extra += "<p><b>Officiel</b> — écrit par le mainteneur.</p>"
        added = market.permission_changes(market.installed_permissions(entry.id) or entry.permissions,
                                          entry.permissions) if state == "update" else []
        if added:
            extra += ("<p style='color:#e07c82'><b>Cette mise à jour demande de NOUVELLES permissions : "
                      + ", ".join(added) + "</b></p>")
        if entry.dependencies:
            extra += "<p>Dépend de : " + ", ".join(f"{k} {v}" for k, v in entry.dependencies.items()) + "</p>"
        if entry.requires:
            extra += "<p>Bibliothèques Python : " + ", ".join(entry.requires) + "</p>"
        if entry.lang != "python":
            level = {"wasm": " — 🧱 bac à sable", "rust": " — ⚠ code natif, sans bac à sable"}.get(entry.lang, "")
            extra += f"<p>Langage : <b>{entry.lang}</b>{level}</p>"
        if entry.tags:
            extra += "<p>" + " ".join(
                f"<span style='color:{look.accent(tag)}'><b>#{_escape(tag)}</b></span>" for tag in entry.tags) + "</p>"
        if not entry.compatible:
            extra += "<p><b>Ce plugin nécessite une version plus récente de Voktora.</b></p>"
        self._market_details.setHtml(_details_html(
            entry.name, entry.version, entry.author, entry.description, entry.permissions, extra,
            look.accent(entry.id)))
        self._btn_install.setText({"new": "Installer", "update": "Mettre à jour", "installed": "Réinstaller"}[state])
        self._btn_install.setEnabled(entry.compatible and not self._installing)

    def _confirm_install(self, name: str, version: str, author: str, permissions: list[str],
                         local: bool = False, entry: market.MarketEntry | None = None, extra: str = "") -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Installer un plugin")
        box.setText(f"Installer « {name} » v{version} (par {author}) ?")
        box.setInformativeText(
            f"Ce plugin demande :\n{_permission_lines(permissions)}\n\n{WARNING}"
            + (f"\n\n{COMMUNITY_WARNING}\nDépôt : {entry.repo}\nCommit : {entry.commit}"
               if entry is not None and entry.community else "")
            + (self._new_permissions_text(entry) if entry is not None else "") + extra
            + ("\n\nSource : fichier local (non vérifié par le marketplace)." if local else ""))
        box.addButton("Installer", QMessageBox.AcceptRole)
        cancel = box.addButton("Annuler", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is not cancel

    @staticmethod
    def _requirements_text(entry: market.MarketEntry, needed: list[market.MarketEntry]) -> str:
        parts = []
        if needed:
            parts.append("Plugins installés avec lui (dépendances) :\n" + "\n".join(
                f"  • {d.name} v{d.version} — {', '.join(d.permissions) or 'aucune permission'}" for d in needed))
        if entry.requires:
            parts.append("Bibliothèques Python externes (PyPI, roues uniquement, propres à ce plugin) :\n  • "
                         + "\n  • ".join(entry.requires))
        if entry.lang == "rust":
            parts.append("CODE NATIF (Rust) : Voktora ne peut pas le restreindre.")
        elif entry.lang == "wasm":
            parts.append("BAC À SABLE (WebAssembly) :\n" + "\n".join(_sandbox_lines(entry.sandbox)))
        elif entry.lang == "js":
            parts.append("Plugin JavaScript (moteur isolé, uniquement l'API Voktora).")
        return ("\n\n" + "\n\n".join(parts)) if parts else ""

    @staticmethod
    def _new_permissions_text(entry: market.MarketEntry) -> str:
        old = market.installed_permissions(entry.id)
        added = market.permission_changes(old, entry.permissions) if old is not None else []
        return f"\n\nATTENTION — nouvelles permissions par rapport à la version installée : {', '.join(added)}" if added else ""

    def _install_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or (self._worker is not None and self._worker.isRunning()):
            return
        needed, problems = market.dependencies_to_install(entry, self._market_entries)
        if problems:
            QMessageBox.warning(self, "Dépendances impossibles", "\n".join(problems))
            return
        permissions = sorted(set(entry.permissions).union(*[d.permissions for d in needed]))
        if not self._confirm_install(entry.name, entry.version, entry.author, permissions, entry=entry,
                                     extra=self._requirements_text(entry, needed)):
            return
        self._busy(True, f"Installation de « {entry.name} »…")
        self._installing = True
        self._btn_install.setEnabled(False)
        self._worker = TaskWorker(lambda ctx: market.install_with_dependencies(
            entry, self._market_entries, on_progress=ctx.progress, unsafe=self._unsafe))
        self._worker.progress.connect(self._on_install_progress)
        self._worker.succeeded.connect(lambda _r, e=entry: self._on_installed(e))
        self._worker.failed.connect(self._on_install_failed)
        self._worker.cancelled.connect(lambda: (setattr(self, "_installing", False), self._busy(False)))
        self._worker.start()

    def _on_install_progress(self, done, total, name) -> None:
        if total:
            self._bar.setRange(0, int(total))
            self._bar.setValue(int(done))
        if name:
            self._status.setText(f"Téléchargement de {name}…")

    def _on_installed(self, entry: market.MarketEntry) -> None:
        self._installing = False
        self._busy(False)
        plugins.load_all()
        self._refresh_installed(select=entry.id)
        self._fill_market()
        info = plugins.find(entry.id)
        if info is not None and info.error:
            self._status.setText(f"« {entry.name} » installé mais n'a pas pu démarrer (voir l'onglet Installés).")
        else:
            self._status.setText(f"« {entry.name} » v{entry.version} installé et actif.")

    def _on_install_failed(self, message: str) -> None:
        self._installing = False
        self._busy(False)
        self._on_market_selected(self._market_tree.currentItem(), None)
        QMessageBox.warning(self, "Installation impossible", message)
        self._status.setText("Installation annulée.")
