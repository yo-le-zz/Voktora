"""
ui_project_panel.py — Panneau détaillé d'un projet Voktora
Nouveau panneau centré, plein écran, avec :
  • Header : icône personnalisable, nom, badges, bouton retour
  • 5 onglets : Actions / Git / Outils / Snapshots / Profils
  • Chaque onglet a 5 boutons max par groupe visuel

Le panneau est instancié une fois dans MainWindow et affiché via show_project().
"""

from __future__ import annotations

import warnings
from pathlib import Path

import core
import git as git_module
import icons
import profiles
import snapshots
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from task_worker import TaskWorker
from ui_dialogs import (
    DashboardDialog,
    HooksDialog,
    ProfilesDialog,
    SnapshotDialog,
    VaultDialog,
)

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _sep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setStyleSheet("color:#2a2d33; margin:2px 0;")
    return f


def _group(title: str, *buttons: QPushButton) -> QGroupBox:
    """Crée un QGroupBox avec une rangée de boutons (max 5)."""
    grp = QGroupBox(title)
    row = QHBoxLayout(grp)
    row.setSpacing(8)
    for btn in buttons[:5]:
        row.addWidget(btn)
    row.addStretch()
    return grp


def _btn(label: str, obj_name: str = "", tooltip: str = "") -> QPushButton:
    b = QPushButton(label)
    if obj_name:
        b.setObjectName(obj_name)
    if tooltip:
        b.setToolTip(tooltip)
    b.setFixedHeight(32)
    return b


# ─────────────────────────────────────────────────────────────────────────────
# ProjectPanel
# ─────────────────────────────────────────────────────────────────────────────

LOG_MAX_ENTRIES = 2000       # au-delà, les plus anciens messages sont oubliés (mémoire bornée)
TAB_MEMORY_MAX = 200         # nombre de projets dont l'onglet actif est mémorisé
JOURNAL_MIN_WIDTH = 180
JOURNAL_DEFAULT_WIDTH = 360
TABS_MIN_WIDTH = 320

class ProjectPanel(QWidget):
    """
    Panneau plein écran d'un projet.
    Signaux :
      back_requested      — l'utilisateur veut revenir à la liste
      switch_requested    — l'utilisateur veut choisir un autre projet
      project_modified    — une action a modifié le projet (refresh liste)
    """

    back_requested   = Signal()
    switch_requested = Signal()
    project_modified = Signal()
    _forge_ready     = Signal(str, str)      # (chemin, libellé) : résultat de l'API, venu d'un thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self._forge_ready.connect(self._on_forge_ready)
        self._path: Path | None = None
        self._push_worker: TaskWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header ───────────────────────────────────────────────────────────
        self._header = self._build_header()
        root.addWidget(self._header)

        # ── Corps principal : tabs à gauche + log à droite ─────────────────
        splitter = QSplitter(Qt.Horizontal)
        self._body = splitter

        self._tabs  = self._build_tabs()
        self._log   = self._build_log()
        # Largeurs minimales explicites : sans elles, le contenu des onglets impose sa propre largeur et le
        # journal reste coincé dans un coin.
        self._tabs.setMinimumWidth(TABS_MIN_WIDTH)
        self._log.setMinimumWidth(JOURNAL_MIN_WIDTH)

        splitter.addWidget(self._tabs)
        splitter.addWidget(self._log)
        splitter.setSizes([700, JOURNAL_DEFAULT_WIDTH])
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setChildrenCollapsible(False)
        # Poignée large et visible (le thème la rendait de 3 px, quasi impossible à saisir).
        splitter.setHandleWidth(10)
        splitter.setStyleSheet(
            "QSplitter::handle:horizontal { background: #2a2d33; margin: 0 4px; }"
            "QSplitter::handle:horizontal:hover, QSplitter::handle:horizontal:pressed"
            " { background: #7c9cf5; margin: 0 3px; }")
        splitter.handle(1).setCursor(Qt.SplitHCursor)
        splitter.handle(1).setToolTip("Glisser pour redimensionner le journal")
        self._journal_width_wanted = self._saved_journal_width()
        self._tab_memory: dict[str, int] = self._saved_tabs()
        self._tabs.currentChanged.connect(self._remember_tab)

        root.addWidget(splitter, stretch=1)

    # ── Largeur du journal ────────────────────────────────────────────────────

    @staticmethod
    def _saved_journal_width() -> int:
        try:
            from core import startup_cache
            value = startup_cache.read_state(core.get_data_dir()).get("journal_width")
        except Exception:                                    # noqa: BLE001 — jamais bloquant pour l'affichage
            return 0
        return value if type(value) is int and JOURNAL_MIN_WIDTH <= value <= 4000 else 0

    @staticmethod
    def _saved_tabs() -> dict[str, int]:
        try:
            from core import startup_cache
            raw = startup_cache.read_state(core.get_data_dir()).get("tabs")
        except Exception:                                    # noqa: BLE001
            return {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(k, str) and type(v) is int and 0 <= v < 50}

    def _remember_tab(self, index: int) -> None:
        path = getattr(self, "_path", None)
        if path is not None and index >= 0:
            self._tab_memory[str(path)] = index
            while len(self._tab_memory) > TAB_MEMORY_MAX:          # les plus anciens sont oubliés
                self._tab_memory.pop(next(iter(self._tab_memory)))

    def tab_memory(self) -> dict[str, int]:
        return dict(self._tab_memory)

    def refresh_status(self) -> None:
        """Rafraîchit l'en-tête et les détails (état Git…) du projet affiché, sans tout recharger."""
        if getattr(self, "_path", None):
            self._refresh_header()
            self._refresh_details()

    def journal_width(self) -> int:
        return self._log.width() if self._log.isVisible() else 0

    def showEvent(self, event) -> None:           # noqa: N802
        super().showEvent(event)
        wanted, self._journal_width_wanted = getattr(self, "_journal_width_wanted", 0), 0
        total = self._body.width()
        if wanted and total > TABS_MIN_WIDTH + wanted:
            self._body.setSizes([total - wanted, wanted])

    # =========================================================================
    # Header
    # =========================================================================

    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setObjectName("projectPanelHeader")
        w.setAttribute(Qt.WA_StyledBackground, True)
        h = QHBoxLayout(w)
        h.setContentsMargins(16, 14, 16, 14)
        h.setSpacing(12)

        btn_back = _btn("", "subtle", "Retour aux projets")
        btn_back.setIcon(icons.icon("mdi:arrow-left"))
        btn_back.setFixedWidth(36)
        btn_back.clicked.connect(self.back_requested)
        h.addWidget(btn_back)

        self._icon_lbl = QLabel()
        self._icon_lbl.setFixedSize(52, 52)
        self._icon_lbl.setObjectName("projectIcon")      # sans marge intérieure : le logo ne doit pas être rogné
        self._icon_lbl.setAlignment(Qt.AlignCenter)
        self._icon_lbl.setCursor(Qt.PointingHandCursor)
        self._icon_lbl.setToolTip("Cliquer pour changer l'icône")
        self._icon_lbl.mousePressEvent = lambda e: self._change_icon()
        h.addWidget(self._icon_lbl)

        info = QVBoxLayout()
        info.setSpacing(2)
        self._name_lbl = QLabel("—")
        self._name_lbl.setObjectName("projectName")
        self._name_lbl.setTextFormat(Qt.PlainText)
        info.addWidget(self._name_lbl)
        self._sub_lbl = QLabel("—")
        self._sub_lbl.setObjectName("projectPath")
        self._sub_lbl.setTextFormat(Qt.PlainText)
        info.addWidget(self._sub_lbl)
        h.addLayout(info, stretch=1)

        self._badge_category, self._badge_lang, self._badge_status = QLabel(), QLabel(), QLabel()
        for badge, name in ((self._badge_category, "pillAccent"), (self._badge_lang, "pill"),
                            (self._badge_status, "pillStatus")):
            badge.setObjectName(name)
            badge.setTextFormat(Qt.PlainText)
            badge.setFixedHeight(26)
            h.addWidget(badge)

        btn_switch = _btn("Autre projet", "subtle", "Choisir un autre projet sans revenir à la liste")
        btn_switch.setIcon(icons.icon("mdi:swap-horizontal"))
        btn_switch.clicked.connect(self.switch_requested)
        h.addWidget(btn_switch)
        return w

    # =========================================================================
    # Onglets
    # =========================================================================

    def restyle_icons(self) -> None:
        """Après un changement de thème ou de skin : les icônes reprennent la nouvelle teinte."""
        for index, name in enumerate(("lightning-bolt-outline", "source-branch", "tools", "camera-outline",
                                      "information-outline")):
            self._tabs.setTabIcon(index, icons.icon(f"mdi:{name}"))
        current = str(self._path) if self._path else ""
        if entry := next((e for e in core.list_projects() if e["path"] == current), None):
            self._render_icon(entry.get("emoji", ""), entry.get("icon_path", ""), entry.get("color", "#2a2d33"),
                              entry.get("name", ""))

    def _build_tabs(self) -> QTabWidget:
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(self._build_tab_actions(), icons.icon("mdi:lightning-bolt-outline"), "Actions")
        tabs.addTab(self._build_tab_git(), icons.icon("mdi:source-branch"), "Git")
        tabs.addTab(self._build_tab_tools(), icons.icon("mdi:tools"), "Outils")
        tabs.addTab(self._build_tab_snapshots(), icons.icon("mdi:camera-outline"), "Snapshots")
        tabs.addTab(self._build_tab_details(), icons.icon("mdi:information-outline"), "Détails")
        return tabs

    # ── Onglet Actions ────────────────────────────────────────────────────────

    def _build_tab_actions(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        w = QWidget()
        v = QGridLayout(w)                      # cartes sur deux colonnes
        v.setSpacing(14)
        v.setContentsMargins(16, 16, 16, 16)
        v.setColumnStretch(0, 1)
        v.setColumnStretch(1, 1)

        # Groupe : Ouvrir
        self._btn_explorer  = _btn("Explorateur")
        self._btn_terminal  = _btn("Terminal")
        self._btn_vscode    = _btn("VS Code", "teal")
        self._btn_open_with = _btn("Ouvrir avec…", "subtle")
        v.addWidget(_group("Ouvrir",
            self._btn_explorer, self._btn_terminal,
            self._btn_vscode, self._btn_open_with), 0, 0, 1, 2)

        # Groupe : Actions rapides (configurées par l'utilisateur ; reconstruit à chaque ouverture de projet)
        self._quick_layout = QHBoxLayout()
        self._quick_layout.setSpacing(8)
        self._quick_box = QGroupBox("Actions rapides")
        quick_v = QVBoxLayout(self._quick_box)
        quick_v.addLayout(self._quick_layout)
        v.addWidget(self._quick_box, 1, 0, 1, 2)

        # Groupe : Note
        self._note_edit = QTextEdit()
        self._note_edit.setPlaceholderText("Notes, to-do, remarques… (Markdown supporté)")
        self._note_edit.setMinimumHeight(80)
        self._note_edit.setMaximumHeight(140)
        self._note_raw_text = ""
        self._note_preview_active = False
        self._note_is_readme_fallback = False

        self._note_source_lbl = QLabel("")
        self._note_source_lbl.setStyleSheet("font-size: 10px; color:#7d828c;")
        self._note_source_lbl.setVisible(False)

        self._btn_save_note = _btn("Sauvegarder", "subtle")
        self._btn_toggle_note_preview = _btn("Aperçu Markdown", "subtle")

        grp_note = QGroupBox("Note")
        gn = QVBoxLayout(grp_note)
        gn.addWidget(self._note_edit)
        gn.addWidget(self._note_source_lbl)
        note_btn_row = QHBoxLayout()
        note_btn_row.addWidget(self._btn_toggle_note_preview)
        note_btn_row.addStretch()
        note_btn_row.addWidget(self._btn_save_note)
        gn.addLayout(note_btn_row)
        v.addWidget(grp_note, 2, 0, 1, 2)

        # Groupe : Profils d'exécution
        self._btn_profiles  = _btn("⚙ Gérer les profils", "primary")
        self._btn_run_prof  = _btn("▶ Lancer profil par défaut", "success")
        v.addWidget(_group("Profils d\'exécution",
            self._btn_profiles, self._btn_run_prof), 3, 0)

        # Groupe : Hooks
        self._btn_hooks = _btn("🪝 Gérer les hooks")
        ci = _btn("CI en local…", "subtle", "Essayer les workflows GitHub dans Docker, sur une copie")
        ci.setIcon(icons.icon("mdi:play-box-multiple-outline"))
        ci.clicked.connect(self._open_ci)
        v.addWidget(_group("Hooks et CI", self._btn_hooks, ci), 3, 1)

        # Groupe : Gestion
        self._btn_rename   = _btn("✏ Renommer", "subtle")
        self._btn_delete   = _btn("🗑 Supprimer définitivement", "danger")
        self._delete_prog = QProgressBar()
        self._delete_prog.setRange(0, 100)
        self._delete_prog.setVisible(False)

        grp_mgmt = QGroupBox("Gestion")
        gm = QVBoxLayout(grp_mgmt)
        row_mgmt = QHBoxLayout()
        row_mgmt.addWidget(self._btn_rename)
        row_mgmt.addWidget(self._btn_delete)
        row_mgmt.addStretch()
        gm.addLayout(row_mgmt)
        gm.addWidget(self._delete_prog)
        v.addWidget(grp_mgmt, 4, 0, 1, 2)

        v.setRowStretch(5, 1)
        scroll.setWidget(w)
        return scroll

    # ── Onglet Git ────────────────────────────────────────────────────────────

    def _build_tab_git(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        v.setContentsMargins(14, 14, 14, 14)

        # Infos repo
        grp_info = QGroupBox("Dépôt")
        gi = QFormLayout(grp_info)
        self._lbl_repo   = QLabel("—")
        self._lbl_branch = QLabel("—")
        self._lbl_token  = QLabel("—")
        self._lbl_token.setStyleSheet("color:#7d828c; font-size:11px;")
        self._lbl_forge = QLabel("—")
        self._lbl_forge.setWordWrap(True)
        gi.addRow("Forge :",  self._lbl_forge)
        gi.addRow("Repo :",   self._lbl_repo)
        gi.addRow("Branche :", self._lbl_branch)
        gi.addRow("Token :",  self._lbl_token)
        v.addWidget(grp_info)

        # Groupe : Initialisation
        self._btn_git_init  = _btn("⚙ git init")
        self._btn_git_clone = _btn("📥 Clone")
        self._btn_git_cfg   = _btn("🔗 Configurer remote", "subtle")
        v.addWidget(_group("Initialisation",
            self._btn_git_init, self._btn_git_clone, self._btn_git_cfg))

        # Groupe : Quotidien
        self._btn_git_status  = _btn("📋 Status")
        self._btn_git_pull    = _btn("⬇ Pull")
        self._btn_git_push_i  = _btn("⬆ Push initial…")
        self._btn_git_log     = _btn("📜 Log")
        self._btn_git_co      = _btn("🌿 Checkout")
        v.addWidget(_group("Quotidien",
            self._btn_git_status, self._btn_git_pull,
            self._btn_git_push_i, self._btn_git_log, self._btn_git_co))

        # Groupe : Commit & Push
        self._btn_commit_push = _btn("✔ Commit & Push…", "success")
        self._btn_smart_msg   = _btn("🧠 Message auto", "subtle",
                                     "Génère un message Conventional Commits")
        self._btn_auto_push   = _btn("⚡ Auto-push", "subtle",
                                     "Push silencieux sans dialog")
        v.addWidget(_group("Commit & Push",
            self._btn_commit_push, self._btn_smart_msg, self._btn_auto_push))

        # Groupe : Merge
        self._btn_merge   = _btn("🔀 Merge")
        v.addWidget(_group("Merge", self._btn_merge))

        v.addStretch()
        scroll.setWidget(w)
        return scroll

    # ── Onglet Outils ─────────────────────────────────────────────────────────

    def _build_tab_tools(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        v.setContentsMargins(14, 14, 14, 14)

        # Groupe : Export / Import
        self._btn_export_auto   = _btn("💾 Exporter .zip (auto)")
        self._btn_export_custom = _btn("💾 Exporter .zip (choisir dossier)", "subtle")
        self._btn_import        = _btn("📥 Importer un projet (dossier ou .zip)…")
        self._btn_clone_repo    = _btn("🐙 Cloner un dépôt GitHub…")
        v.addWidget(_group("Export / Import",
            self._btn_export_auto, self._btn_export_custom,
            self._btn_import, self._btn_clone_repo))

        # Groupe : Vault
        self._btn_vault = _btn("🔐 Vault — secrets", "subtle")
        v.addWidget(_group("Vault", self._btn_vault))

        # Groupe : Dashboard
        self._btn_dashboard = _btn("📊 Dashboard — santé & usage")
        v.addWidget(_group("Dashboard", self._btn_dashboard))

        # Groupe : Builder externe
        self._btn_builder = _btn("🔨 Project Builder", "success")
        v.addWidget(_group("Builder", self._btn_builder))

        # Groupe : Plugins
        self._plugin_grp_layout = QVBoxLayout()
        grp_plugins = QGroupBox("🧩 Plugins")
        grp_plugins.setLayout(self._plugin_grp_layout)
        v.addWidget(grp_plugins)

        v.addStretch()
        scroll.setWidget(w)
        return scroll

    # ── Onglet Snapshots ──────────────────────────────────────────────────────

    def _build_tab_snapshots(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        v.setContentsMargins(14, 14, 14, 14)

        desc = QLabel(
            "Les snapshots sont de vraies sauvegardes versionnées (fichiers + historique git), vérifiables,\n"
            "restaurables sur place ou fichier par fichier, et comparables (renommages détectés)."
        )
        desc.setStyleSheet("color:#a7abb4; font-size:12px;")
        desc.setWordWrap(True)
        v.addWidget(desc)

        self._btn_snapshot_manage = _btn("📸 Gérer les snapshots", "primary")
        self._btn_snapshot_create = _btn("📸 Créer snapshot rapide", "subtle")
        row = QHBoxLayout()
        row.addWidget(self._btn_snapshot_manage)
        row.addWidget(self._btn_snapshot_create)
        time_machine = _btn("Time machine…", "subtle", "Revenir à une date, avec ou sans Git")
        time_machine.setIcon(icons.icon("mdi:history"))
        time_machine.clicked.connect(self._open_time_machine)
        row.addWidget(time_machine)
        row.addStretch()
        v.addWidget(QWidget())   # spacer
        v.addLayout(row)
        v.addStretch()
        return w

    # ── Onglet Détails ────────────────────────────────────────────────────────

    def _build_tab_details(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(14, 14, 14, 14)

        grp = QGroupBox("Informations du projet")
        form = QFormLayout(grp)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(16)

        def _info_lbl() -> QLabel:
            lbl = QLabel("—")
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lbl.setWordWrap(True)
            return lbl

        self._det_type     = _info_lbl()
        self._det_status   = _info_lbl()
        self._det_lang     = _info_lbl()
        self._det_cat      = _info_lbl()
        self._det_repo     = _info_lbl()
        self._det_branch   = _info_lbl()
        self._det_token_s  = _info_lbl()
        self._det_created  = _info_lbl()
        self._det_path     = _info_lbl()
        self._det_path.setStyleSheet("font-family:Consolas,'DejaVu Sans Mono',monospace; font-size:11px;")

        for label, widget in [
            ("Organisation :",  self._det_type),
            ("Statut :",        self._det_status),
            ("Langage :",       self._det_lang),
            ("Catégorie :",     self._det_cat),
            ("Repo Git :",      self._det_repo),
            ("Branche :",       self._det_branch),
            ("Source token :",  self._det_token_s),
            ("Créé le :",       self._det_created),
            ("Chemin :",        self._det_path),
        ]:
            form.addRow(label, widget)

        v.addWidget(grp)
        v.addStretch()
        scroll.setWidget(w)
        return scroll

    # ── Log ───────────────────────────────────────────────────────────────────

    def _build_log(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        lbl = QLabel("Journal")
        lbl.setObjectName("sectionLbl")
        v.addWidget(lbl)

        self._log_entries: list[tuple[str, str, str]] = []          # (heure, html, texte brut)
        self._log_filter = QLineEdit()
        self._log_filter.setPlaceholderText("Filtrer le journal…")
        self._log_filter.setClearButtonEnabled(True)
        self._log_filter.textChanged.connect(self._render_log)
        v.addWidget(self._log_filter)

        self._log_area = QTextEdit()
        self._log_area.setReadOnly(True)
        self._log_area.setStyleSheet(
            "font-family:Consolas,'DejaVu Sans Mono',monospace; font-size:11px;"
        )
        v.addWidget(self._log_area, stretch=1)

        row = QHBoxLayout()
        btn_export = QPushButton("Exporter…")
        btn_export.setObjectName("subtle")
        btn_export.setToolTip("Enregistrer le journal (filtré) dans un fichier texte, par exemple pour un rapport de bug.")
        btn_export.clicked.connect(self._export_log_dialog)
        btn_clear = QPushButton("Effacer")
        btn_clear.setObjectName("subtle")
        btn_clear.clicked.connect(self._clear_log)
        row.addStretch()
        row.addWidget(btn_export)
        row.addWidget(btn_clear)
        v.addLayout(row)

        return w

    # =========================================================================
    # API publique
    # =========================================================================

    def show_project(self, path: str,
                     on_action: callable | None = None) -> None:
        """
        Charge un projet dans le panneau.
        `on_action` est un callback(action_name, path) fourni par MainWindow
        pour déléguer les actions Git/FS sans dupliquer la logique.
        """
        self._path     = Path(path)
        self._on_action = on_action
        wanted = self._tab_memory.get(str(self._path))          # même onglet qu'à la dernière visite de ce projet
        if wanted is not None and 0 <= wanted < self._tabs.count():
            self._tabs.blockSignals(True)
            self._tabs.setCurrentIndex(wanted)
            self._tabs.blockSignals(False)

        self._refresh_header()
        self._refresh_details()
        self._wire_buttons()
        self._refresh_plugin_buttons()
        self._refresh_quick_actions()

    def _refresh_quick_actions(self) -> None:
        """Boutons des actions rapides de l'utilisateur + bouton « Modifier »."""
        import icons as _icons
        import quick_actions as qa
        while self._quick_layout.count():
            item = self._quick_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for action in qa.load():
            btn = _btn(" " + action.name, "subtle", f"{action.cmd}")
            btn.setIcon(_icons.icon(action.icon))
            btn.clicked.connect(lambda _=False, a=action: self._run_quick_action(a))
            self._quick_layout.addWidget(btn)
        edit = _btn(" Modifier", "subtle", "Ajouter, modifier ou réordonner les actions rapides")
        edit.setIcon(_icons.icon("mdi:pencil"))
        edit.clicked.connect(self._edit_quick_actions)
        self._quick_layout.addWidget(edit)
        self._quick_layout.addStretch()

    def _run_quick_action(self, action) -> None:
        import quick_actions as qa
        if self._path is None:
            return
        error = qa.launch(action, self._path)
        self.log(f"⚡ {action.name} : {error}" if error else f"⚡ {action.name} lancé.")

    def _edit_quick_actions(self) -> None:
        from ui_dialogs.quick_actions_dialog import QuickActionsDialog
        QuickActionsDialog(self).exec()
        self._refresh_quick_actions()

    def log(self, msg: str) -> None:
        import devmon
        devmon.note(msg, src="project")
        from datetime import datetime

        from PySide6.QtGui import QTextDocumentFragment
        ts = datetime.now().strftime("%H:%M:%S")
        plain = QTextDocumentFragment.fromHtml(msg).toPlainText()
        self._log_entries.append((ts, msg, plain))
        del self._log_entries[:-LOG_MAX_ENTRIES]
        if self._log_matches(plain):
            self._log_area.append(f'<span style="color:#7d828c">[{ts}]</span>  {msg}')
        sb = self._log_area.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ── Journal : filtre, effacement, export ──────────────────────────────────

    def _log_matches(self, plain: str) -> bool:
        needle = self._log_filter.text().strip().casefold()
        return not needle or needle in plain.casefold()

    def _render_log(self, *_args) -> None:
        self._log_area.clear()
        for ts, html_msg, plain in self._log_entries:
            if self._log_matches(plain):
                self._log_area.append(f'<span style="color:#7d828c">[{ts}]</span>  {html_msg}')
        sb = self._log_area.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _clear_log(self) -> None:
        self._log_entries.clear()
        self._log_area.clear()

    def log_text(self, filtered: bool = True) -> str:
        """Le journal en texte brut, une ligne par message (filtre actif appliqué si `filtered`)."""
        return "".join(f"[{ts}] {plain}\n" for ts, _html, plain in self._log_entries
                       if not filtered or self._log_matches(plain))

    def export_log(self, destination: str | Path) -> int:
        """Écrit le journal dans un fichier ; renvoie le nombre de lignes."""
        text = self.log_text()
        Path(destination).write_text(text, encoding="utf-8")
        return text.count("\n")

    def _export_log_dialog(self) -> None:
        from datetime import datetime

        default = str(Path.home() / f"voktora-journal-{datetime.now():%Y%m%d-%H%M%S}.txt")
        name, _ = QFileDialog.getSaveFileName(self, "Exporter le journal", default, "Texte (*.txt)")
        if name:
            self.export_log(name)

    # =========================================================================
    # Refresh
    # =========================================================================

    def _refresh_header(self) -> None:
        entry = self._get_entry()
        name  = entry.get("name", self._path.name) if entry else self._path.name
        lang  = (entry.get("language") or
                 core.guess_project_language(self._path) if entry else "")
        em    = entry.get("emoji", "") if entry else ""

        self._name_lbl.setText(name)
        self._sub_lbl.setText(str(self._path))

        # Icône
        icon_p = entry.get("icon_path", "") if entry else ""
        self._render_icon(em, icon_p, entry.get("color","#2a2d33") if entry else "#2a2d33", name)

        # Badges
        category = (entry.get("category") or "") if entry else ""
        self._badge_category.setText(category)
        self._badge_category.setVisible(bool(category))
        self._badge_lang.setText(lang or "—")
        self._badge_lang.setVisible(bool(lang))

        # Statut
        status = ""
        if entry:
            sid = entry.get("status", "")
            so  = core.get_project_status_by_id(sid)
            status = so.name if so else ""
        self._badge_status.setText(status)
        self._badge_status.setVisible(bool(status))

    def _render_icon(self, emoji: str, icon_path: str, color: str, name: str) -> None:
        from ui_project_view import _make_emoji_pixmap
        size = 44
        logo = QPixmap(icon_path) if icon_path and Path(icon_path).is_file() else QPixmap()
        if not logo.isNull():                                   # proportions gardées, image entière, écran HiDPI net
            ratio = self._icon_lbl.devicePixelRatioF()
            pix = logo.scaled(int(size * ratio), int(size * ratio), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pix.setDevicePixelRatio(ratio)
        elif emoji:
            pix = _make_emoji_pixmap(emoji, size)
        else:
            pix = QPixmap(size, size)
            pix.fill(QColor(color))
            painter = QPainter(pix)
            font = QFont()
            font.setPixelSize(22)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor("#e6e7ea"))
            painter.drawText(pix.rect(), Qt.AlignCenter, name[0].upper())
            painter.end()
        self._icon_lbl.setPixmap(pix)

    def _refresh_details(self) -> None:
        if not self._path:
            return
        entry = self._get_entry()

        # Note
        note = core.get_project_note(self._path)

        self._note_preview_active = False
        self._btn_toggle_note_preview.setText("👁 Aperçu Markdown")
        if note:
            self._note_is_readme_fallback = False
            self._note_raw_text = note
            self._note_source_lbl.setVisible(False)
        else:
            readme_path = core.find_readme(self._path)
            if readme_path is not None:
                try:
                    readme_text = readme_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    readme_text = ""
                self._note_is_readme_fallback = True
                self._note_raw_text = readme_text
                self._note_source_lbl.setText(
                    f"📄 Aucune note — contenu affiché depuis {readme_path.name} "
                    "(non sauvegardé tant que vous n'enregistrez pas)."
                )
                self._note_source_lbl.setVisible(True)
            else:
                self._note_is_readme_fallback = False
                self._note_raw_text = ""
                self._note_source_lbl.setVisible(False)
        self._note_edit.setReadOnly(False)
        self._note_edit.setPlainText(self._note_raw_text)

        # Infos git
        repo     = core.get_project_repo(self._path)
        branches = core.get_project_branches(self._path)
        self._lbl_repo.setText(repo or "(non lié)")
        self._lbl_branch.setText(", ".join(branches) if branches else "—")
        session = core.get_github_session()
        pat_raw = core.get_project_token_raw(self._path)
        if pat_raw:
            token_src = "Token PAT spécifique"
        elif session and session.get("token"):
            token_src = f"OAuth @{session.get('login','')}"
        else:
            token_src = "Aucun token"
        self._lbl_token.setText(token_src)
        self._refresh_forge()

        # Détails
        lang  = (entry.get("language") or core.guess_project_language(self._path)) if entry else ""
        cat   = entry.get("category", "—") if entry else "—"
        brs   = branches
        crd   = entry.get("created", "—") if entry else "—"

        sid    = entry.get("status", "") if entry else ""
        so     = core.get_project_status_by_id(sid)
        status = so.name if so else "—"

        self._det_type.setText(core.github_owner(repo) or "—")
        self._det_status.setText(status)
        self._det_lang.setText(lang or "—")
        self._det_cat.setText(cat or "—")
        self._det_repo.setText(repo or "—")
        self._det_branch.setText(brs[0] if brs else "—")
        self._det_token_s.setText(self._lbl_token.text())
        self._det_created.setText(crd)
        self._det_path.setText(str(self._path))

    def _refresh_forge(self) -> None:
        """Forge du projet et distinction des forks : instantané (remotes), puis confirmé par l'API en arrière-plan."""
        import threading

        import forges
        path = self._path
        try:
            info = forges.project_info(path)
        except Exception:  # noqa: BLE001 — l'affichage ne doit jamais casser le panneau
            self._lbl_forge.setText("—")
            return
        self._lbl_forge.setText(info.badge() or "Aucun remote")
        if not info.origin:
            return

        def confirm() -> None:
            try:
                forges.confirm_with_api(info)
            except Exception:  # noqa: BLE001
                return
            self._forge_ready.emit(str(path), info.badge())
        threading.Thread(target=confirm, daemon=True, name="voktora-forge").start()

    def _on_forge_ready(self, path: str, badge: str) -> None:
        if str(self._path) == path and badge:
            self._lbl_forge.setText(badge)

    def _refresh_plugin_buttons(self) -> None:
        import plugins
        # Clear previous plugin buttons
        while self._plugin_grp_layout.count():
            item = self._plugin_grp_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        all_btns = plugins.all_buttons()
        if not all_btns:
            lbl = QLabel("Aucun plugin chargé — ajoutez un .py dans data/plugins/")
            lbl.setStyleSheet("color:#7d828c; font-size:11px;")
            self._plugin_grp_layout.addWidget(lbl)
            return

        row = QHBoxLayout()
        for info, btn_info in all_btns[:5]:
            b = QPushButton(btn_info.label)
            b.setToolTip(btn_info.tooltip or f"Plugin : {info.name}")
            from plugins import PluginContext
            handler = btn_info.handler
            path    = self._path
            b.clicked.connect(
                lambda _checked, h=handler, p=path:
                h(PluginContext(project_path=p, log_cb=self.log))
            )
            row.addWidget(b)
        row.addStretch()
        self._plugin_grp_layout.addLayout(row)

    # =========================================================================
    # Wiring
    # =========================================================================

    def _wire_buttons(self) -> None:
        # Déconnecter tous les signaux avant de reconnecter (évite les doublons)
        _all_btns = [
            self._btn_explorer, self._btn_terminal, self._btn_vscode,
            self._btn_open_with, self._btn_save_note, self._btn_toggle_note_preview,
            self._btn_rename,
            self._btn_delete, self._btn_profiles, self._btn_run_prof,
            self._btn_hooks, self._btn_git_init, self._btn_git_clone,
            self._btn_git_cfg, self._btn_git_status, self._btn_git_pull,
            self._btn_git_push_i, self._btn_git_log, self._btn_git_co,
            self._btn_commit_push, self._btn_merge, self._btn_smart_msg,
            self._btn_auto_push, self._btn_export_auto, self._btn_export_custom,
            self._btn_import, self._btn_clone_repo, self._btn_vault,
            self._btn_dashboard, self._btn_builder,
            self._btn_snapshot_manage, self._btn_snapshot_create,
        ]
        for b in _all_btns:
            # Un bouton encore jamais connecté fait lever RuntimeError / avertir PySide : sans gravité.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                try:
                    b.clicked.disconnect()
                except RuntimeError:
                    pass

        def act(name):
            def _slot(*_):
                if self._on_action:
                    self._on_action(name, self._path)
            return _slot

        # Actions
        self._btn_explorer.clicked.connect(act("open_explorer"))
        self._btn_terminal.clicked.connect(act("open_terminal"))
        self._btn_vscode.clicked.connect(act("open_vscode"))
        self._btn_open_with.clicked.connect(act("open_with"))
        self._btn_save_note.clicked.connect(self._save_note)
        self._btn_toggle_note_preview.clicked.connect(self._toggle_note_preview)
        self._btn_rename.clicked.connect(act("rename"))
        self._btn_delete.clicked.connect(act("delete"))
        self._btn_profiles.clicked.connect(self._open_profiles)
        self._btn_run_prof.clicked.connect(self._run_default_profile)
        self._btn_hooks.clicked.connect(self._open_hooks)

        # Git
        self._btn_git_init.clicked.connect(act("git_init"))
        self._btn_git_clone.clicked.connect(act("clone_repo"))
        self._btn_git_cfg.clicked.connect(act("git_configure"))
        self._btn_git_status.clicked.connect(act("git_status"))
        self._btn_git_pull.clicked.connect(act("git_pull"))
        self._btn_git_push_i.clicked.connect(act("git_push"))
        self._btn_git_log.clicked.connect(act("git_log"))
        self._btn_git_co.clicked.connect(act("git_checkout"))
        self._btn_commit_push.clicked.connect(act("git_commit_push"))
        self._btn_merge.clicked.connect(act("git_merge"))
        self._btn_smart_msg.clicked.connect(self._show_smart_message)
        self._btn_auto_push.clicked.connect(self._auto_push)

        # Outils
        self._btn_export_auto.clicked.connect(act("export"))
        self._btn_export_custom.clicked.connect(act("export_custom"))
        self._btn_import.clicked.connect(act("import_project"))
        self._btn_clone_repo.clicked.connect(act("clone_repo"))
        self._btn_vault.clicked.connect(lambda: VaultDialog(self).exec())
        self._btn_dashboard.clicked.connect(lambda: DashboardDialog(self).exec())
        self._btn_builder.clicked.connect(act("run_builder"))

        # Snapshots
        self._btn_snapshot_manage.clicked.connect(self._open_snapshots)
        self._btn_snapshot_create.clicked.connect(self._quick_snapshot)

    # =========================================================================
    # Slots locaux
    # =========================================================================

    def set_git_busy(self, busy: bool) -> None:
        """Désactive les boutons Git pendant une opération en cours."""
        for btn in (self._btn_git_init, self._btn_git_clone, self._btn_git_cfg, self._btn_git_status,
                    self._btn_git_pull, self._btn_git_push_i, self._btn_git_log, self._btn_git_co,
                    self._btn_commit_push, self._btn_merge):
            btn.setEnabled(not busy)

    def autosave_note(self) -> bool:
        """Enregistre la note si elle a changé depuis son chargement / dernier enregistrement."""
        if not self._path or self._note_preview_active or self._note_is_readme_fallback:
            return False
        text = self._note_edit.toPlainText()
        if text == self._note_raw_text:
            return False
        core.set_project_note(self._path, text)
        self._note_raw_text = text
        self.log("📝 Note sauvegardée automatiquement.")
        return True

    def _save_note(self) -> None:
        if not self._path:
            return
        if self._note_preview_active:
            self._toggle_note_preview()  # revenir en édition avant de sauvegarder
        note = self._note_edit.toPlainText()
        core.set_project_note(self._path, note)
        self._note_raw_text = note
        self._note_is_readme_fallback = False
        self._note_source_lbl.setVisible(False)
        self.log("Note sauvegardée.")

    def _toggle_note_preview(self) -> None:
        if not self._note_preview_active:
            # Passer en aperçu : capturer le texte brut édité, puis rendre.
            self._note_raw_text = self._note_edit.toPlainText()
            self._note_edit.setMarkdown(self._note_raw_text)
            self._note_edit.setReadOnly(True)
            self._btn_toggle_note_preview.setText("✏ Retour à l'édition")
            self._btn_save_note.setEnabled(False)
            self._note_preview_active = True
        else:
            self._note_edit.setReadOnly(False)
            self._note_edit.setPlainText(self._note_raw_text)
            self._btn_toggle_note_preview.setText("👁 Aperçu Markdown")
            self._btn_save_note.setEnabled(True)
            self._note_preview_active = False

    def _change_icon(self) -> None:
        if not self._path:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Choisir une icône",
            str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.ico *.svg *.webp)",
        )
        if not path:
            return
        # Sauvegarder dans la config de l'entrée
        cfg = core._load_config()
        entry = core._find_entry(cfg, self._path)
        if entry:
            entry["icon_path"] = path
            core._save_config(cfg)
        # Rafraîchir l'icône dans le header
        entry2 = self._get_entry()
        em     = entry2.get("emoji", "") if entry2 else ""
        name   = entry2.get("name", self._path.name) if entry2 else self._path.name
        self._render_icon(em, path, entry2.get("color","#2a2d33") if entry2 else "#2a2d33", name)
        self.project_modified.emit()
        self.log(f"Icône mise à jour : {path}")

    def _open_profiles(self) -> None:
        if self._path:
            ProfilesDialog(self._path, self).exec()

    def _run_default_profile(self) -> None:
        if not self._path:
            return
        pr = profiles.get_default_profile(self._path)
        if not pr:
            QMessageBox.information(self, "Profils",
                "Aucun profil par défaut. Créez-en un dans Gérer les profils.")
            return
        from ui_dialogs.profiles_dialog import confirm_untrusted
        proc = profiles.launch(self._path, pr, log_cb=self.log, confirm=lambda p: confirm_untrusted(self, p))
        if proc:
            self.log(f"Profil '{pr.name}' lancé (PID {proc.pid})")

    def _open_hooks(self) -> None:
        HooksDialog(self).exec()

    def _open_snapshots(self) -> None:
        if self._path:
            SnapshotDialog(self._path, self).exec()

    def _open_ci(self) -> None:
        if self._path:
            from ui_dialogs.ci_dialog import CiDialog
            CiDialog(self._path, self).exec()

    def _open_time_machine(self) -> None:
        if self._path:
            from ui_dialogs.timemachine_dialog import TimeMachineDialog
            TimeMachineDialog(self._path, self).exec()

    def _quick_snapshot(self) -> None:
        """Snapshot complet en arrière-plan avec barre de progression (l'interface ne se fige plus)."""
        if not self._path:
            return
        from ui_main import task_dialog
        path = self._path
        keep = int(core.get_app_config().get("snapshot_keep", 0) or 0)
        done = task_dialog.run_task(
            self, "Snapshot rapide",
            lambda ctx: snapshots.create(path, "", on_progress=ctx.progress, cancel=ctx.is_cancelled, keep=keep),
            headline=f"Snapshot de {path.name}")
        if done.outcome == task_dialog.OUTCOME_OK:
            self.log(f"Snapshot créé : {done.result.name} ({done.result.stat().st_size // 1024} Ko)")
        elif done.outcome == task_dialog.OUTCOME_ERROR:
            self.log(f"Erreur snapshot : {done.error}")

    def _show_smart_message(self) -> None:
        if not self._path:
            return
        msg = git_module.smart_commit_message(self._path)
        QMessageBox.information(self, "Message de commit suggéré", msg)
        self.log(f"Message suggéré : {msg}")

    def _auto_push(self) -> None:
        """Push en arrière-plan : l'interface reste utilisable pendant l'envoi réseau."""
        if not self._path or (self._push_worker is not None and self._push_worker.isRunning()):
            return
        path = self._path

        def job(ctx):
            # La résolution du token peut appeler l'API GitHub (GitHub App) : hors thread GUI.
            token = core.get_effective_token(path)
            return git_module.push(path, log_cb=ctx.log, token=token)

        self._btn_auto_push.setEnabled(False)
        self.log("Push en cours…")
        worker = TaskWorker(job)
        worker.log.connect(self.log)
        worker.succeeded.connect(lambda ok: self.log("Push OK" if ok else "Push échoué (voir journal)"))
        worker.failed.connect(lambda message: self.log(f"Erreur de push : {message}"))
        worker.finished.connect(lambda: self._btn_auto_push.setEnabled(True))
        self._push_worker = worker
        worker.start()

    # =========================================================================
    # Helpers
    # =========================================================================

    def _get_entry(self) -> dict | None:
        if not self._path:
            return None
        cfg = core._load_config()
        return core._find_entry(cfg, self._path)
