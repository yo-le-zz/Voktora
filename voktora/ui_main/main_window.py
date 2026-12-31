"""
Voktora — ui_main.main_window
Fragment de ui_main.py extrait lors du découpage v1.0.2 en package.
Contient la fenêtre principale MainWindow (fichier volumineux : c'est une
seule classe QMainWindow cohérente, pas séparée davantage pour éviter de
fragmenter ses très nombreuses références internes à self.*).
"""

from __future__ import annotations

import contextlib
import html
import json
import sys
import threading
import time
from pathlib import Path

import core
import icons
import plugins
import theme_manager
from plugins.ui_host import UIHost
from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from ui_dialogs import (
    CategoriesDialog,
    ConfigDialog,
    CustomizeProjectDialog,
    EncryptProjectDialog,
    StatusDialog,
    ThemeSettingsDialog,
)
from ui_project_panel import ProjectPanel
from ui_project_view import ProjectBrowser

from . import (
    account_sync_dialog,
    clone_dialog,
    create_dialog,
    diagnostic_dialog,
    git_dialog,
    github_dialog,
    github_login_dialog,
    import_dialog,
    push_dialog,
    storage_dialog,
    task_dialog,
    token_password_dialog,
    uninstall_dialog,
    workers,
)


def _make_browser() -> ProjectBrowser:
    """Écran des projets : Qt Quick par défaut, classique sur demande ou si Qt Quick est indisponible."""
    if core.get_app_config().get("ui_mode") != "classic":
        try:
            from ui_hub import HubBrowser
            browser = HubBrowser()
            if browser.view.rootObject() is not None:
                return browser
            reason = "; ".join(error.toString() for error in browser.view.errors())
            browser.deleteLater()
        except ImportError as exc:
            reason = str(exc)
        print(f"Voktora : Qt Quick indisponible, interface classique ({reason}).", file=sys.stderr)
    return ProjectBrowser()


class _SyncEvents(QObject):
    """Passe les événements de synchronisation (fils de travail) au fil de l'interface."""
    fired = Signal(str, dict)


class MainWindow(QMainWindow):
    _health_ready = Signal(int, int, int, int)
    _revocations_ready = Signal()
    _hook_log = Signal(str)

    def __init__(self, deferred: bool = False):
        """`deferred` : la fenêtre est construite vide ; l'appelant l'affiche puis appelle `finish_startup()`."""
        super().__init__()
        self._started = False
        self._watcher = None
        self._watch_cooldown: dict[str, float] = {}
        self.setWindowTitle("Voktora — Project Manager")
        import live
        if live.active():
            self.setWindowTitle("Voktora — Project Manager  [MODE LIVE : tout est supprimé à la fermeture]")
        self.setAcceptDrops(True)   # glisser un dossier ou un .zip sur la fenêtre = importer
        self.setMinimumSize(1180, 720)
        
        # Appliquer le thème
        theme_manager.apply_theme_to_app(QApplication.instance())
        
        self._sel_path:   Path | None      = None
        self._stats_generation = 0
        self._health_ready.connect(self._apply_health_stats)
        self._revocations_ready.connect(self._apply_revocations)
        self._hook_log.connect(lambda msg: self._project_panel.log(msg))
        self._worker:     workers.Worker | None    = None
        self._git_worker: workers.GitWorker | None = None
        self._delete_worker: workers.DeleteWorker | None = None
        self._auto_save_timer = QTimer(self)
        self._auto_save_timer.timeout.connect(self._auto_save_note)
        
        # Cache de performances pour la liste des projets
        self._projects_cache: list[dict] | None = None
        self._cache_timestamp: float | None = None
        self._cache_ttl: float = 30.0  # Cache valide pendant 30 secondes

        self._build_ui()
        self._build_menubar()
        self._build_statusbar()
        self._setup_shortcuts()
        self._init_sync()
        import accessibility
        QTimer.singleShot(0, lambda: accessibility.label_icon_only(self))

        # Plugins : chargés juste après l'affichage de la fenêtre (ne retardent pas le démarrage).
        self._ui_host = UIHost(self)
        plugins.set_ui_host(self._ui_host)
        from ui_main.wasm_ask import WasmAsk
        self._wasm_ask = WasmAsk(self)
        self._wasm_ask.install()
        self._time_thread: threading.Thread | None = None
        self._time_timer = QTimer(self)
        self._time_timer.timeout.connect(self._time_machine_tick)
        self._time_timer.start(5 * 60 * 1000)
        self._browser.extra_actions = self._ui_host.context_actions

        if not deferred:
            self.finish_startup()

    def finish_startup(self) -> None:
        """Contenu, plugins et tâches de démarrage (une seule fois)."""
        if self._started or getattr(self, "_closing", False):
            return
        self._started = True
        self._refresh_all()
        QTimer.singleShot(0, self._load_plugins)
        if core.get_app_config().get("tour_pending"):
            QTimer.singleShot(900, self.start_tour)
        from core import shutdown
        if shutdown.is_enabled():                       # application réelle seulement (pas dans les tests)
            QTimer.singleShot(400, self._start_p2p)

        # Fin de l'ancienne séparation Instances / Intents (1.0.5) : avant tout le reste,
        # car la migration peut changer les chemins des projets.
        self._run_legacy_layout_migration()

        # Tente de restaurer la session GitHub OAuth au démarrage
        self._restore_github_session()

        # Contrôle de santé : après l'affichage de la fenêtre
        QTimer.singleShot(0, self._run_startup_health_check)
        
        # Afficher les résumés de migration (v1.0.1)
        self._show_migration_summary()
        self._reload_note_autosave_timer()

        # Vérification des mises à jour au démarrage (v1.0.1)
        self._update_worker: workers.UpdateCheckWorker | None = None
        QTimer.singleShot(3000, self._run_update_check)

    # ──────────────────────────────────────────────
    #  SESSION GITHUB — Restauration au démarrage
    # ──────────────────────────────────────────────

    def _restore_github_session(self) -> None:
        """
        Restaure la session GitHub au démarrage.
        GitHub App d'abord (token auto-renouvelé), puis OAuth (rétrocompat).
        """
        # ── GitHub App ──────────────────────────────────────
        if core.is_using_github_app() and core.is_github_app_configured():
            try:
                ok = core.load_github_app_session()
                if ok:
                    self._update_github_account_card()
                    return
            except Exception:
                pass  # fallback OAuth

        # ── OAuth App (rétrocompat) ──────────────────────────
        info = core.get_github_account_info()
        if not info["connected"]:
            return

        if info["token_protected"]:
            dlg = token_password_dialog.TokenPasswordDialog(mode="get", parent=self)
            dlg.setWindowTitle("🔐  Déverrouiller le compte GitHub — Voktora")
            if dlg.exec() == QDialog.Accepted:
                ok = core.load_github_account_session(dlg.get_password())
                if not ok:
                    QMessageBox.warning(self, "Voktora",
                        "Mot de passe incorrect — le compte GitHub ne sera pas chargé.")
                    return
        else:
            core.load_github_account_session()

        self._update_github_account_card()

    # ──────────────────────────────────────────────
    #  MISES À JOUR — Vérification au démarrage
    # ──────────────────────────────────────────────

    def _build_update_banner(self) -> QFrame:
        """Construit la bannière de notification de mise à jour (cachée par défaut)."""
        banner = QFrame()
        banner.setObjectName("updateBanner")
        banner.setStyleSheet("""
            QFrame#updateBanner {
                background-color: #1e3a5f;
                border-bottom: 1px solid #7c9cf5;
            }
        """)
        h = QHBoxLayout(banner)
        h.setContentsMargins(14, 6, 10, 6)
        h.setSpacing(10)

        self._update_lbl = QLabel()
        self._update_lbl.setStyleSheet("color: #e6e7ea; font-size: 12px;")
        h.addWidget(self._update_lbl)
        h.addStretch()

        self._btn_update_dl = QPushButton("⬇  Télécharger")
        self._btn_update_dl.setStyleSheet(
            "background:#7c9cf5; color:#16171a; font-weight:700;"
            " border-radius:5px; padding:4px 14px; font-size:12px;"
        )
        h.addWidget(self._btn_update_dl)

        btn_ignore = QToolButton()
        btn_ignore.setText("✕")
        btn_ignore.setToolTip("Ignorer cette mise à jour")
        btn_ignore.setStyleSheet(
            "color:#7d828c; background:transparent; border:none;"
            " font-size:14px; padding:2px 6px;"
        )
        btn_ignore.clicked.connect(banner.hide)
        h.addWidget(btn_ignore)

        return banner

    def _run_update_check(self) -> None:
        """Lance la vérification des mises à jour en arrière-plan."""
        self._update_worker = workers.UpdateCheckWorker()
        self._update_worker.result.connect(self._on_update_result)
        self._busy(True, "Recherche de mises à jour…")
        self._update_worker.start()

    def _on_update_result(self, available: bool, latest: str, url: str) -> None:
        self._update_worker = None
        self._busy(False)
        if available:
            self._update_lbl.setText(
                f"🚀  Mise à jour disponible : <b>v{latest}</b>"
                f"  (version actuelle : v{core.APP_VERSION})"
            )
            self._btn_update_dl.clicked.connect(
                lambda: core.open_url_in_browser(url)
            )
            self._update_banner.show()

    # ──────────────────────────────────────────────
    #  CONTRÔLE DE SANTÉ AU DÉMARRAGE (v1.0.1)
    # ──────────────────────────────────────────────

    def _run_legacy_layout_migration(self) -> None:
        """Déplace les anciens dossiers « Instances » / « Intents » dans le dossier des projets."""
        try:
            plan = core.plan_migration()
        except Exception as exc:
            self._log(f"⚠  Détection de l'ancienne arborescence impossible : {html.escape(str(exc))}")
            return
        if plan is None:
            return

        def job(ctx):
            return core.apply_migration(plan, ctx.progress, ctx.is_cancelled)

        done = task_dialog.run_task(
            self, "Mise à jour de l'arborescence", job, show_log=False, cancellable=True,
            headline="Regroupement des anciens dossiers Instances / Intents", unit="percent")
        if done.outcome == task_dialog.OUTCOME_OK:
            result = done.result
            moved = len(result.moved)
            failed = sum(1 for line in result.log if line.startswith("❌"))
            self._invalidate_cache()
            self._refresh_all()
            text = f"{moved} projet(s) déplacé(s) dans {plan.destination}."
            if failed:
                text += f"\n{failed} déplacement(s) ont échoué :\n" + "\n".join(
                    line for line in result.log if line.startswith("❌"))
            if result.leftovers:
                text += "\nDossiers conservés (contiennent encore des fichiers) :\n" + "\n".join(
                    str(p) for p in result.leftovers)
            QMessageBox.information(self, "Voktora — Arborescence mise à jour", text)
        elif done.outcome == task_dialog.OUTCOME_ERROR:
            QMessageBox.warning(self, "Voktora — Migration impossible", done.error)
            self._refresh_all()

    def _run_startup_health_check(self) -> None:
        if getattr(self, "_closing", False):      # fenêtre en cours de fermeture
            return
        try:
            result = core.run_health_check()
        except Exception as exc:
            self._log(f"⚠  Impossible de lancer le diagnostic : {html.escape(str(exc))}")
            return

        for issue in result.issues:
            if issue.level != "error":            # avertissement : noté au journal, sans interrompre
                self._log(f"⚠  {html.escape(issue.title)} — {html.escape(issue.detail)}")
        if any(issue.level == "error" for issue in result.issues):
            dlg = diagnostic_dialog.DiagnosticDialog(result, parent=self)
            dlg.exec()
            self._refresh_all()

    def _show_migration_summary(self) -> None:
        """
        Affiche un résumé des migrations de configuration effectuées au démarrage.
        """
        migrations = core.show_migration_summary()
        if not migrations:
            return
        
        # Créer le message de migration
        title = f"📋 Migration de configuration v{core.APP_VERSION}"
        message = "<b>Les anciens fichiers de configuration ont été migrés automatiquement :</b><br><br>"
        message += "<ul>"
        for migration in migrations:
            if migration.startswith('✅'):
                message += f'<li style="color: #7cc096;">{html.escape(migration)}</li>'
            else:
                message += f'<li style="color: #e07c82;">{html.escape(migration)}</li>'
        message += "</ul><br>"
        message += "Les anciens fichiers ont été sauvegardés avec l'extension <code>.legacy</code>.<br>"
        message += "Consultez le fichier <code>data/migration.log</code> pour plus de détails."
        
        QMessageBox.information(self, title, message)
        
        # Effacer le log après l'avoir affiché
        core.clear_migration_log()

    # ──────────────────────────────────────────────
    #  STATUSBAR
    # ──────────────────────────────────────────────

    def _build_statusbar(self) -> None:
        sb = QStatusBar()
        sb.setSizeGripEnabled(False)
        self.setStatusBar(sb)
        self._status_lbl = QLabel("Prêt")
        self._status_lbl.setObjectName("statusLbl")
        sb.addWidget(self._status_lbl)
        # Barre d'activité (indéterminée) : visible pendant les opérations git et la recherche de mises à jour
        self._busy_bar = QProgressBar()
        self._busy_bar.setRange(0, 0)
        self._busy_bar.setTextVisible(False)
        self._busy_bar.setFixedSize(140, 10)
        self._busy_bar.hide()
        self._busy_count = 0
        sb.addPermanentWidget(self._busy_bar)
        # Indicateur version à droite
        ver = core.APP_VERSION
        ver_lbl = QLabel(f"Voktora v{ver}")
        ver_lbl.setStyleSheet("color: #363a42; font-size: 11px; padding-right: 4px;")
        sb.addPermanentWidget(ver_lbl)

    def _busy(self, active: bool, message: str = "") -> None:
        """Affiche/masque la barre d'activité de la barre d'état (compteur : les appels s'additionnent)."""
        self._busy_count = max(0, self._busy_count + (1 if active else -1))
        self._busy_bar.setVisible(self._busy_count > 0)
        if active and message:
            self._set_status(message)
        elif not self._busy_count:
            self._set_status("Prêt")

    def _set_status(self, msg: str, timeout_ms: int = 0) -> None:
        """Met à jour le message de la statusbar."""
        self._status_lbl.setText(msg)
        if timeout_ms > 0:
            QTimer.singleShot(timeout_ms, self._status_lbl, lambda: self._status_lbl.setText("Prêt"))   # annulé si fermé

    # ──────────────────────────────────────────────
    #  RACCOURCIS CLAVIER
    # ──────────────────────────────────────────────

    def _setup_shortcuts(self) -> None:
        # F5 — Actualiser
        import shortcuts as _sc

        def reg(ident, seq, slot):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(slot)
            _sc.register(ident, sc)
        reg("refresh", "F5", self._refresh_all)
        # Ctrl+N — Nouveau projet
        reg("new_project", "Ctrl+N", self.act_create)
        # Ctrl+I — Importer un dossier ou un ZIP
        reg("import", "Ctrl+I", self.act_import)
        # Ctrl+F — Focus recherche projets
        reg("switch_project", "Ctrl+F", self._show_project_switcher)
        # Escape — Effacer la recherche
        reg("clear_search", "Escape", self._clear_search)

    def _clear_search(self) -> None:
        self._browser.get_search_widget().clear()

    # ──────────────────────────────────────────────
    #  MENUBAR
    # ──────────────────────────────────────────────

    def _build_menubar(self):
        from PySide6.QtGui import QAction
        menubar = self.menuBar()
        menubar.setStyleSheet(
            "QMenuBar { background-color: #1b1d21; color: #e6e7ea; padding: 2px 6px; }"
            "QMenuBar::item:selected { background-color: #2a2d33; border-radius: 4px; }"
            "QMenu { background-color: #1b1d21; color: #e6e7ea; border: 1px solid #2a2d33; }"
            "QMenu::item { padding: 7px 22px; }"
            "QMenu::item:selected { background-color: #2a2d33; }"
            "QMenu::separator { height: 1px; background: #2a2d33; margin: 4px 0; }"
        )

        # Menu Fichier
        menu_file = menubar.addMenu("Fichier")
        act_new      = QAction("📦 Nouveau projet", self)
        act_new.triggered.connect(self.act_create)
        act_import   = QAction("📥 Importer un dossier ou un ZIP...", self)
        act_import.triggered.connect(self.act_import)
        act_clone_repo = QAction("📥 Cloner un dépôt (GitHub, GitLab, Fedora…)...", self)
        act_clone_repo.triggered.connect(self.act_clone_repo)
        act_sync_account = QAction("📚 Ajouter les dépôts de mon compte...", self)
        act_sync_account.setToolTip("Clone automatiquement les dépôts de votre compte GitHub qui ne sont pas encore dans Voktora")
        act_sync_account.triggered.connect(self.act_sync_account)
        act_import_cfg = QAction("🔄 Importer config Meridian / Voktora...", self)
        act_import_cfg.setToolTip("Fusionne un config.json d'une ancienne version Meridian ou Voktora")
        act_import_cfg.triggered.connect(self.act_import_meridian_config)
        act_export   = QAction("📤 Exporter tout en ZIP...", self)
        act_export.triggered.connect(self.act_export_all)
        act_refresh  = QAction("↻ Actualiser", self)
        act_refresh.triggered.connect(self._refresh_all)
        act_quit     = QAction("✕ Quitter", self)
        act_quit.triggered.connect(self.close)
        
        menu_file.addAction(act_new)
        menu_file.addAction(act_import)
        menu_file.addSeparator()
        menu_file.addAction(act_import_cfg)
        menu_file.addAction(act_export)
        menu_file.addSeparator()
        menu_file.addAction(act_refresh)
        menu_file.addSeparator()
        menu_file.addAction(act_quit)

        # Menu Git
        menu_git = menubar.addMenu("Git")
        act_clone    = QAction("📥 Cloner un dépôt...", self)
        act_clone.triggered.connect(self.act_clone_repo)
        act_configure = QAction("🔗 Configurer le repo...", self)
        act_configure.triggered.connect(self.act_git_configure)
        act_init     = QAction("⚙ git init", self)
        act_init.triggered.connect(self.act_git_init)
        act_push     = QAction("🚀 Push initial...", self)
        act_push.triggered.connect(self.act_git_push)
        act_pull     = QAction("⬇ Pull", self)
        act_pull.triggered.connect(self.act_git_pull)
        act_status   = QAction("📋 Status", self)
        act_status.triggered.connect(self.act_git_status)
        act_log      = QAction("📜 Log", self)
        act_log.triggered.connect(self.act_git_log)
        act_checkout = QAction("🌿 Checkout...", self)
        act_checkout.triggered.connect(self.act_git_checkout)
        act_commit_push = QAction("✔ Commit & Push...", self)
        act_commit_push.triggered.connect(self.act_git_commit_push)
        
        menu_git.addAction(act_clone)
        menu_git.addSeparator()
        menu_git.addAction(act_configure)
        menu_git.addAction(act_init)
        menu_git.addAction(act_push)
        menu_git.addSeparator()
        menu_git.addAction(act_pull)
        menu_git.addAction(act_status)
        menu_git.addAction(act_log)
        menu_git.addAction(act_checkout)
        menu_git.addSeparator()
        menu_git.addAction(act_commit_push)

        # Menu Édition
        menu_edit = menubar.addMenu("Édition")
        act_customize = QAction("🎨 Personnaliser la sélection...", self)
        act_customize.triggered.connect(self.act_customize_selection)
        act_encrypt = QAction("🔐 Chiffrer/Déchiffrer...", self)
        act_encrypt.triggered.connect(self.act_encrypt_project)
        act_category = QAction("📂 Gérer les catégories...", self)
        act_category.triggered.connect(self.act_manage_categories)
        act_status = QAction("📊 Gérer les statuts...", self)
        act_status.triggered.connect(self.act_manage_statuses)
        
        menu_edit.addAction(act_customize)
        menu_edit.addSeparator()
        menu_edit.addAction(act_encrypt)
        menu_edit.addAction(act_category)
        menu_edit.addAction(act_status)

        # Menu Outils
        menu_tools = menubar.addMenu("Outils")
        act_builder = QAction("🔨 Projects Builder", self)
        act_builder.triggered.connect(self.act_project_builder)
        act_terminal = QAction("💻 Ouvrir un terminal", self)
        act_terminal.triggered.connect(self.act_open_terminal)
        act_explorer = QAction("📁 Ouvrir l'explorateur", self)
        act_explorer.triggered.connect(self.act_open_explorer)
        
        act_disk = QAction(icons.icon("mdi:harddisk"), "Espace disque des projets...", self)
        act_disk.triggered.connect(self.act_disk_usage)
        menu_tools.addAction(act_builder)
        menu_tools.addAction(act_disk)
        act_sync = QAction("🔄 Synchronisation entre PC...", self)
        act_sync.triggered.connect(self.act_sync)
        menu_tools.addAction(act_sync)
        act_p2p = QAction("🔐 Partage chiffré entre utilisateurs…", self)
        act_p2p.triggered.connect(self.act_p2p)
        menu_tools.addAction(act_p2p)
        act_ai = QAction("💬 Assistant IA…", self)
        import shortcuts as _sc
        _sc.register("ai_chat", act_ai)
        act_ai.triggered.connect(self.act_ai_chat)
        menu_tools.addAction(act_ai)
        act_fleet = QAction("📊 Vue d'ensemble des projets…", self)
        act_fleet.triggered.connect(self.act_fleet)
        menu_tools.addAction(act_fleet)
        act_palette = QAction("⌨️ Palette de commandes…", self)
        _sc.register("palette", act_palette)
        act_palette.triggered.connect(self.act_palette)
        menu_tools.addAction(act_palette)
        act_commit = QAction("✍️ Suggestion de commit (IA)…", self)
        act_commit.triggered.connect(self.act_ai_commit)
        menu_tools.addAction(act_commit)
        act_archives = QAction("🗄️ Archives de projets…", self)
        act_archives.triggered.connect(lambda: self._open_tool("ArchivesDialog"))
        menu_tools.addAction(act_archives)
        menu_tools.addSeparator()
        menu_tools.addAction(act_terminal)
        menu_tools.addAction(act_explorer)

        # Menu Paramètres
        menu_prefs = menubar.addMenu("Paramètres")
        menu_prefs.addAction(icons.icon("mdi:palette-swatch"), "Skins…", self.act_skins)
        classic = menu_prefs.addAction(icons.icon("mdi:monitor"), "Interface classique (au prochain démarrage)")
        classic.setCheckable(True)
        classic.setChecked(core.get_app_config().get("ui_mode") == "classic")
        classic.toggled.connect(lambda on: core.set_app_config(
            {**core.get_app_config(), "ui_mode": "classic" if on else "modern"}))
        act_storage = QAction("📁 Emplacement de stockage...", self)
        act_storage.triggered.connect(self.act_open_storage_settings)
        act_config = QAction("⚙️ Configuration...", self)
        act_config.triggered.connect(self.act_open_config)
        act_theme = QAction("🎨 Thème...", self)
        act_theme.triggered.connect(self.act_theme_settings)
        act_plugins = QAction("🧩 Plugins et marketplace...", self)
        _sc.register("plugins", act_plugins)
        act_plugins.triggered.connect(self.act_plugins)
        act_diag    = QAction("🔍 Diagnostic...", self)
        act_diag.triggered.connect(self.act_run_diagnostic)
        
        menu_prefs.addAction(act_storage)
        menu_prefs.addAction(act_config)
        menu_prefs.addSeparator()
        menu_prefs.addAction(act_theme)
        menu_prefs.addAction(act_plugins)
        act_shops = QAction(icons.icon("mdi:storefront-outline"), "Boutiques d'apparence (thèmes, icônes, styles)...", self)
        act_shops.triggered.connect(self.act_shops)
        menu_prefs.addAction(act_shops)
        act_devc = QAction(icons.icon("mdi:console"), "Console développeur (plugins)...", self)
        act_devc.triggered.connect(self.act_dev_console)
        menu_prefs.addAction(act_devc)
        for _label, _cls in (("🔔 Notifications…", "NotificationsDialog"), ("⌨️ Raccourcis clavier…", "ShortcutsDialog"),
                             ("♿ Accessibilité…", "AccessibilityDialog")):
            _act = QAction(_label, self)
            _act.triggered.connect(lambda _=False, c=_cls: self._open_tool(c))
            menu_prefs.addAction(_act)
        act_devm = QAction(icons.icon("mdi:monitor-eye"), "Moniteur développeur global (fenêtre séparée)...", self)
        act_devm.triggered.connect(self.act_dev_monitor)
        menu_prefs.addAction(act_devm)
        act_upd = QAction(icons.icon("mdi:update"), "Rechercher une mise à jour de Voktora...", self)
        act_upd.triggered.connect(lambda: self.act_check_update(manual=True))
        menu_prefs.addAction(act_upd)
        menu_prefs.addSeparator()
        menu_prefs.addAction(act_diag)

        # Menu Forges : TOUT ce qui touche GitHub / GitLab / Fedora au même endroit (1.0.8)
        menu_gh = menubar.addMenu("Forges")
        act_forges = QAction("🌐 Gérer les forges (GitHub, GitLab, Fedora…)...", self)
        act_forges.triggered.connect(self.act_forges)
        act_gh_login  = QAction("🔑 GitHub : se connecter...", self)
        act_gh_login.triggered.connect(self.act_github_login)
        act_gh_rename = QAction("✏️ GitHub : renommer le compte...", self)
        act_gh_rename.triggered.connect(self.act_github_rename)
        act_gh_logout = QAction("🚪 GitHub : se déconnecter", self)
        act_gh_logout.triggered.connect(self.act_github_logout)
        act_gh_hub = QAction("🐙 GitHub : compte & organisations...", self)
        act_gh_hub.triggered.connect(self.act_github_hub)
        menu_gh.addAction(act_forges)
        menu_gh.addSeparator()
        menu_gh.addAction(act_clone_repo)
        menu_gh.addAction(act_sync_account)
        menu_gh.addSeparator()
        menu_gh.addAction(act_gh_login)
        menu_gh.addAction(act_gh_rename)
        menu_gh.addAction(act_gh_logout)
        menu_gh.addAction(act_gh_hub)

        # Menu Aide
        menu_help = menubar.addMenu("Aide")
        act_docs = QAction("📚 Documentation", self)
        act_docs.triggered.connect(self.act_open_docs)
        act_about = QAction("ℹ️ À propos", self)
        act_about.triggered.connect(self.act_about)
        
        menu_help.addAction(act_docs)
        menu_help.addSeparator()
        menu_help.addAction(icons.icon("mdi:map-marker-path"), "Visite guidée", self.start_tour)
        menu_help.addAction(act_about)
        act_info = QAction(f"ℹ️  Voktora v{core.APP_VERSION}", self)
        act_info.setEnabled(False)
        menu_help.addAction(act_info)

        menu_uninst = menubar.addMenu("Désinstaller")
        act_uninst = QAction("🗑  Désinstaller Voktora...", self)
        act_uninst.triggered.connect(self.act_uninstall)
        menu_uninst.addAction(act_uninst)

    # ──────────────────────────────────────────────
    #  CONSTRUCTION UI
    # ──────────────────────────────────────────────

    def start_tour(self):
        """Visite guidée (premier lancement, ou menu Aide)."""
        from ui_main.tour import Tour, main_window_steps
        if core.get_app_config().get("tour_pending"):
            core.set_app_config({**core.get_app_config(), "tour_pending": False})
        self._show_welcome()
        self._tour = Tour(self, main_window_steps(self))
        self._tour.start()

    def act_skins(self):
        from ui_dialogs.skins_dialog import SkinsDialog
        SkinsDialog(self._apply_skin, self).exec()

    def _apply_skin(self):
        """Thème, disposition et place de la barre latérale du skin actif."""
        import skins
        import theme_manager
        side = skins.current()["sidebar"]
        index = 1 if side == "right" else 0
        if self._main_splitter.indexOf(self._sidebar) != index:
            self._main_splitter.insertWidget(index, self._sidebar)
        self._main_splitter.setStretchFactor(index, 0)
        self._main_splitter.setStretchFactor(1 - index, 1)
        self._main_splitter.setSizes([9999, 220] if index else [220, 9999])
        self._sidebar.setVisible(side != "hidden")
        theme_manager.apply_theme_to_app(QApplication.instance())
        for button in getattr(self, "_nav", {}).values():          # icônes créées avec l'ancienne couleur
            button.setIcon(icons.icon(button.property("vkIcon")))
        if panel := getattr(self, "_project_panel", None):
            panel.restyle_icons()
        if hub := getattr(self._browser, "hub", None):
            hub.refresh_colors()

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)

        # Layout vertical : bannière (haut, cachée) + contenu principal (bas)
        root_v = QVBoxLayout(root)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        # ── Bannière mise à jour (cachée au démarrage) ────────────────────
        self._update_banner = self._build_update_banner()
        self._update_banner.hide()
        root_v.addWidget(self._update_banner)

        # ── Contenu principal ─────────────────────────────────────────────
        _content_w = QWidget()
        h = QHBoxLayout(_content_w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        root_v.addWidget(_content_w, stretch=1)

        # ── Splitter horizontal : sidebar gauche + contenu droit ──
        self._main_splitter = QSplitter(Qt.Horizontal)
        self._main_splitter.setHandleWidth(4)
        self._main_splitter.setChildrenCollapsible(False)

        left = QWidget()
        left.setObjectName("sidebar")
        left.setMinimumWidth(160)
        left.setMaximumWidth(480)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        lv.addWidget(self._build_sidebar_header())
        self._sidebar_layout = lv            # panneaux ajoutés par les plugins (en bas)
        self._main_splitter.addWidget(left)
        self._sidebar = left

        # ── Colonne droite : stack  ──────────────────────────────
        # idx 0 = ProjectBrowser (liste / grille)
        # idx 1 = ProjectPanel   (détail projet)
        self._right_stack = QStackedWidget()

        self._browser = _make_browser()
        self._browser.project_selected.connect(self._on_project_selected)
        self._browser.create_requested.connect(self.act_create)
        self._browser.import_requested.connect(self.act_import)
        self._browser.clone_requested.connect(self.act_clone_repo)
        self._browser.manage_categories_requested.connect(self.act_manage_categories)
        self._browser.projects_modified.connect(self._on_projects_modified)
        self._browser.view_state_changed.connect(self._save_view_state)
        _cfg = core.get_app_config()
        self._browser.set_view_state(_cfg.get("browser_mode", "list"),
                                     _cfg.get("browser_group_by", core.DEFAULT_GROUP),
                                     _cfg.get("browser_sort", core.DEFAULT_SORT))
        self._right_stack.addWidget(self._browser)     # idx 0

        self._project_panel = ProjectPanel()
        self._project_panel.back_requested.connect(self._show_welcome)
        self._right_stack.currentChanged.connect(lambda i: self._nav["projects"].setChecked(i == 0))
        self._project_panel.switch_requested.connect(self._show_project_switcher)
        self._project_panel.project_modified.connect(self._refresh_all)
        self._right_stack.addWidget(self._project_panel)   # idx 1

        self._main_splitter.addWidget(self._right_stack)
        self._main_splitter.setSizes([220, 9999])
        self._main_splitter.setStretchFactor(0, 0)
        self._main_splitter.setStretchFactor(1, 1)
        if hasattr(self._browser, "skins_requested"):
            self._browser.skins_requested.connect(self.act_skins)
        self._apply_skin()

        h.addWidget(self._main_splitter, stretch=1)

    # ── SIDEBAR ──────────────────────────────────

    def _build_sidebar_header(self) -> QWidget:
        """Barre latérale : marque, navigation, compte GitHub, disque et compteurs."""
        sb = QWidget()
        sb.setObjectName("sidebar")
        sb.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        v = QVBoxLayout(sb)
        v.setContentsMargins(12, 14, 12, 12)
        v.setSpacing(6)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        mark = QLabel("V")
        mark.setObjectName("brandMark")
        mark.setFixedSize(34, 34)
        mark.setAlignment(Qt.AlignCenter)
        brand.addWidget(mark)
        names = QVBoxLayout()
        names.setSpacing(0)
        for text, name in (("Voktora", "appTitle"), (f"Version {core.APP_VERSION}", "appSub")):
            label = QLabel(text)
            label.setObjectName(name)
            names.addWidget(label)
        brand.addLayout(names, 1)
        v.addLayout(brand)
        v.addSpacing(8)

        self._nav: dict[str, QPushButton] = {}
        for key, icon_id, text, slot in (
                ("projects", "mdi:view-grid-outline", "Projets", self._show_welcome),
                ("skins", "mdi:palette-swatch-outline", "Skins", self.act_skins),
                ("plugins", "mdi:puzzle-outline", "Plugins", self.act_plugins),
                ("settings", "mdi:cog-outline", "Réglages", self.act_open_config)):
            button = QPushButton(text)
            button.setObjectName("navItem")
            button.setProperty("vkIcon", icon_id)
            button.setIcon(icons.icon(icon_id))
            button.setCheckable(key == "projects")
            button.clicked.connect(lambda _=False, run=slot: run())
            self._nav[key] = button
            v.addWidget(button)
        self._nav["projects"].setChecked(True)
        v.addSpacing(8)

        self._github_card = self._build_github_account_card()
        v.addWidget(self._github_card)
        v.addSpacing(4)

        drives = QHBoxLayout()
        drives.setSpacing(6)
        self.drive_combo = QComboBox()
        self.drive_combo.setToolTip("Disque affiché")
        self.drive_combo.currentTextChanged.connect(self._on_drive_changed)
        drives.addWidget(self.drive_combo, 1)
        refresh = QPushButton()
        refresh.setIcon(icons.icon("mdi:refresh"))
        refresh.setToolTip("Actualiser (F5)")
        refresh.clicked.connect(self._refresh_all)
        drives.addWidget(refresh)
        v.addLayout(drives)
        v.addStretch()

        card = QFrame()
        card.setObjectName("card")
        grid = QGridLayout(card)
        grid.setContentsMargins(8, 10, 8, 10)
        for i, (text, attr) in enumerate((
                ("Projets", "_stat_projects"), ("Catégories", "_stat_categories"), ("Disques", "_stat_drives"),
                ("Sains", "_stat_healthy"), ("Alertes", "_stat_warnings"), ("Cassés", "_stat_broken"))):
            value, name = QLabel("—"), QLabel(text)
            value.setObjectName("statValue")
            name.setObjectName("statName")
            value.setAlignment(Qt.AlignCenter)
            name.setAlignment(Qt.AlignCenter)
            grid.addWidget(value, (i // 3) * 2, i % 3)
            grid.addWidget(name, (i // 3) * 2 + 1, i % 3)
            setattr(self, attr, value)
        v.addWidget(card)
        return sb

    # ── Surveillance des projets (racine + .git) ──────────────────────────────

    WATCH_COOLDOWN_MS = 2500        # temps pendant lequel un projet qu'on vient de rafraîchir n'est pas rafraîchi à nouveau

    def _sync_watcher(self, paths: list[str]) -> None:
        from core import watcher
        if self._watcher is None:
            self._watcher = watcher.ProjectWatcher(self)
            self._watcher.changed.connect(self._on_project_changed)
        self._watcher.set_projects(paths)

    def _on_project_changed(self, path: str) -> None:
        import time as _time
        if getattr(self, "_closing", False):
            return
        now = _time.monotonic()
        if now - self._watch_cooldown.get(path, 0.0) < self.WATCH_COOLDOWN_MS / 1000:
            return                                   # probablement la conséquence de notre propre lecture Git
        self._watch_cooldown[path] = now
        if self._sel_path and str(self._sel_path) == path and self._right_stack.currentIndex() == 1:
            self._project_panel.refresh_status()

    # ── Partage chiffré entre utilisateurs (p2p) ──────────────────────────────

    def _p2p_bridge(self):
        if getattr(self, "_p2p", None) is None:
            from ui_main.p2p_bridge import P2PBridge
            self._p2p = P2PBridge(self)
            self._p2p.notice.connect(lambda text: self._log(f"🔐 {text}"))
        return self._p2p

    def _start_p2p(self) -> None:
        """Au démarrage : écoute si elle est activée, et signale toute synchronisation restée incomplète."""
        from core import safe_mode
        if safe_mode.active() or getattr(self, "_closing", False):
            return
        try:
            bridge = self._p2p_bridge()
            if bridge.store.settings()["enabled"]:
                bridge.start()
            broken = bridge.service.incomplete_shares()
        except Exception as exc:                                  # noqa: BLE001 — le P2P ne doit jamais empêcher de démarrer
            self._log(f"🔐 Partage chiffré indisponible : {exc}")
            return
        if broken:
            names = ", ".join(f"« {s.name} »" for s in broken)
            self._log(f"⚠ Synchronisation chiffrée INCOMPLÈTE : {names}. Ouvrez Outils → Partage chiffré pour reprendre ou restaurer.")
            QTimer.singleShot(1200, lambda: QMessageBox.warning(
                self, "Synchronisation non terminée",
                f"La dernière synchronisation de {names} n'a pas fini : le projet peut être dans un état mixte.\n\n"
                "Ouvrez Outils → Partage chiffré entre utilisateurs pour la reprendre (quand le contact est en ligne) "
                "ou pour restaurer la sauvegarde d'avant."))

    def act_p2p(self) -> None:
        from ui_dialogs.p2p_dialog import P2PDialog
        dialog = P2PDialog(self._p2p_bridge(), self)
        dialog.exec()

    def _refresh_sidebar_stats(self) -> None:
        """Met à jour les compteurs de la zone stats de la sidebar."""
        try:
            self._stat_projects.setText(str(len(core.list_projects())))
            self._stat_categories.setText(str(len(core.list_categories())))
        except Exception:
            self._stat_projects.setText("—")
            self._stat_categories.setText("—")

        try:
            self._stat_drives.setText(str(self.drive_combo.count()))
        except Exception:
            self._stat_drives.setText("—")

        # Derniers compteurs connus tout de suite, remplacés quand l'analyse se termine.
        from core import startup_cache
        cached = startup_cache.read_state(core.get_data_dir()).get("health")
        if startup_cache.valid_counts(cached):
            for attr, value in zip(("_stat_healthy", "_stat_warnings", "_stat_broken"), cached, strict=True):
                getattr(self, attr).setText(str(value))

        # Santé des projets : analyse en arrière-plan (jamais sur le thread de l'interface).
        self._stats_generation = getattr(self, "_stats_generation", 0) + 1
        generation = self._stats_generation
        try:
            paths = [e["path"] for e in core.list_projects() if e.get("path")]
            self._sync_watcher(paths)
        except Exception:
            paths = []
        if not paths:
            self._apply_health_stats(generation, 0, 0, 0)
            return

        def work() -> None:
            try:
                from pathlib import Path as _P

                import dashboard as _dash
                usage = _dash.load_usage()
                scores = [_dash.analyze_project(_P(p), quick=True, usage_map=usage).score for p in paths]
                counts = (sum(1 for x in scores if x >= 80),
                          sum(1 for x in scores if 50 <= x < 80),
                          sum(1 for x in scores if x < 50))
            except Exception:
                counts = (-1, -1, -1)
            with contextlib.suppress(RuntimeError):      # fenêtre fermée entre-temps
                self._health_ready.emit(generation, *counts)

        threading.Thread(target=work, name="voktora-health", daemon=True).start()

    def _apply_health_stats(self, generation: int, healthy: int, warnings: int, broken: int) -> None:
        if generation != self._stats_generation:
            return                                       # résultat périmé
        if healthy >= 0:
            from core import startup_cache
            startup_cache.write_state(core.get_data_dir(), health=[healthy, warnings, broken])
        values = ("—", "—", "—") if healthy < 0 else (str(healthy), str(warnings), str(broken))
        for attr, value in zip(("_stat_healthy", "_stat_warnings", "_stat_broken"), values, strict=True):
            getattr(self, attr).setText(value)

    def _build_welcome(self) -> QWidget:
        """Écran d'accueil quand aucun projet n'est sélectionné."""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setAlignment(Qt.AlignCenter)
        v.setSpacing(16)

        lbl_icon = QLabel("✦")
        lbl_icon.setStyleSheet("font-size:48px; color:#2a2d33;")
        lbl_icon.setAlignment(Qt.AlignCenter)
        v.addWidget(lbl_icon)

        lbl = QLabel("Sélectionnez un projet dans le panneau gauche")
        lbl.setObjectName("noSel")
        lbl.setAlignment(Qt.AlignCenter)
        v.addWidget(lbl)

        hint = QLabel("Vue liste ☰ ou grille ⊞ — basculez avec les boutons en haut à gauche")
        hint.setStyleSheet("color:#363a42; font-size:11px;")
        hint.setAlignment(Qt.AlignCenter)
        v.addWidget(hint)

        return w

    def _build_github_account_card(self) -> QWidget:
        """
        Construit la carte de compte GitHub dans la sidebar.
        Affiche soit le compte connecté, soit un bouton de connexion.
        """
        card = QFrame()
        card.setObjectName("githubCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(4)

        # Ligne du haut : icône + statut
        top = QHBoxLayout()
        self._lbl_gh_status = QLabel("🐙  GitHub")
        self._lbl_gh_status.setStyleSheet("font-size: 12px; font-weight: 700; color: #7d828c;")
        top.addWidget(self._lbl_gh_status)
        top.addStretch()
        v.addLayout(top)

        # Sous-ligne : login ou hint
        self._lbl_gh_login = QLabel("Non connecté")
        self._lbl_gh_login.setStyleSheet("font-size: 11px; color: #363a42;")
        v.addWidget(self._lbl_gh_login)

        # Boutons
        btn_row = QHBoxLayout()
        self._btn_gh_connect = QPushButton("🔑  Se connecter")
        self._btn_gh_connect.setObjectName("github")
        self._btn_gh_connect.setFixedHeight(28)
        self._btn_gh_connect.clicked.connect(self.act_github_login)

        self._btn_gh_disconnect = QPushButton("🚪  Déconnecter")
        self._btn_gh_disconnect.setObjectName("subtle")
        self._btn_gh_disconnect.setFixedHeight(28)
        self._btn_gh_disconnect.clicked.connect(self.act_github_logout)
        self._btn_gh_disconnect.setVisible(False)

        self._btn_gh_rename = QPushButton("✏️")
        self._btn_gh_rename.setObjectName("subtle")
        self._btn_gh_rename.setFixedSize(34, 28)
        self._btn_gh_rename.setToolTip("Renommer le compte (nom affiché)")
        self._btn_gh_rename.clicked.connect(self.act_github_rename)
        self._btn_gh_rename.setVisible(False)

        btn_row.addWidget(self._btn_gh_connect)
        btn_row.addWidget(self._btn_gh_rename)
        btn_row.addWidget(self._btn_gh_disconnect)
        v.addLayout(btn_row)

        return card

    def _update_github_account_card(self) -> None:
        """Rafraîchit l'affichage de la carte GitHub selon la session en cours."""
        session = core.get_github_session()
        info    = core.get_github_account_info()

        if session and session.get("login"):
            login = session["login"]
            name  = session.get("name") or login

            self._github_card.setObjectName("githubCardConnected")
            self._github_card.style().unpolish(self._github_card)
            self._github_card.style().polish(self._github_card)

            self._lbl_gh_status.setText("🐙  GitHub  ✅")
            self._lbl_gh_status.setStyleSheet("font-size: 12px; font-weight: 700; color: #7cc096;")
            self._lbl_gh_login.setText(f"@{login}  —  {name}")
            self._lbl_gh_login.setStyleSheet("font-size: 11px; color: #a7abb4;")

            self._btn_gh_connect.setVisible(False)
            self._btn_gh_disconnect.setVisible(True)
            self._btn_gh_rename.setVisible(True)
        else:
            self._github_card.setObjectName("githubCard")
            self._github_card.style().unpolish(self._github_card)
            self._github_card.style().polish(self._github_card)

            self._lbl_gh_status.setText("🐙  GitHub")
            self._lbl_gh_status.setStyleSheet("font-size: 12px; font-weight: 700; color: #7d828c;")

            if info["connected"]:
                # Compte sauvegardé mais pas chargé en session (token protégé)
                login = info.get("login", "")
                self._lbl_gh_login.setText(f"@{login}  (verrouillé 🔐)")
                self._lbl_gh_login.setStyleSheet("font-size: 11px; color: #d99f75;")
                self._btn_gh_connect.setText("🔓  Déverrouiller")
            else:
                self._lbl_gh_login.setText("Non connecté")
                self._lbl_gh_login.setStyleSheet("font-size: 11px; color: #363a42;")
                self._btn_gh_connect.setText("🔑  Se connecter")

            self._btn_gh_connect.setVisible(True)
            self._btn_gh_disconnect.setVisible(False)
            self._btn_gh_rename.setVisible(False)

    def act_github_rename(self) -> None:
        """Renomme le compte GitHub affiché (si le nom récupéré n'est pas le bon)."""
        from PySide6.QtWidgets import QInputDialog
        session = core.get_github_session() or {}
        info = core.get_github_account_info()
        current = session.get("name") or info.get("name") or info.get("login", "")
        text, ok = QInputDialog.getText(
            self, "Renommer le compte GitHub",
            f"Nom affiché pour @{info.get('login', '')} (laisser vide = nom de GitHub) :", text=current)
        if not ok:
            return
        try:
            name = core.rename_github_account(text)
        except core.GitHubAPIError as exc:
            self._log(f"⚠️  {exc}")
            return
        self._log(f"✏️  Compte GitHub affiché sous le nom « {name} ».")
        self._update_github_account_card()
        self._refresh_project_panel()

    # ── CONTENT ──────────────────────────────────

    def _log(self, msg: str):
        if not (hasattr(self, "_project_panel") and self._right_stack.currentIndex() == 1):
            import devmon
            devmon.note(msg, src="window")        # le panneau n'est pas affiché : le journal global garde quand même la ligne
        # Déléguer au panneau projet si ouvert
        if hasattr(self, "_project_panel") and self._right_stack.currentIndex() == 1:
            self._project_panel.log(msg)

    def _need_sel(self) -> bool:
        if not self._sel_path:
            QMessageBox.warning(self, "Voktora",
                "Sélectionnez d'abord un projet.")
            return False
        return True

    def _confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(
            self, title, text, QMessageBox.Yes | QMessageBox.No
        ) == QMessageBox.Yes

    def _current_drive(self) -> str:
        return self.drive_combo.currentText()

    def _get_token_for_git(self) -> str:
        """
        Retourne le token le plus approprié pour une opération git.
        Priorité : PAT du projet > OAuth global.
        Demande le mot de passe si le PAT est protégé.
        """
        if not self._sel_path:
            return ""

        # Token PAT du projet depuis le vault
        token = core.get_project_token(self._sel_path)
        if token:
            return token

        # Token PAT du projet protégé
        if core.is_token_protected(self._sel_path):
            dlg = token_password_dialog.TokenPasswordDialog(mode="get", parent=self)
            if dlg.exec() == QDialog.Accepted:
                pwd   = dlg.get_password()
                token = core.get_project_token(self._sel_path, pwd)
                if not token:
                    QMessageBox.warning(self, "Voktora",
                        "Mot de passe incorrect — impossible de déchiffrer le token.")
                return token

        # Fallback : token OAuth global
        session = core.get_github_session()
        if session and session.get("token"):
            return session["token"]

        return ""

    def _start_worker(self, fn, *args):
        self._worker = workers.Worker(fn, *args)
        self._worker.finished.connect(
            lambda out: self._log(
                f"<pre style='color:#e6e7ea; margin:0'>{html.escape(out)}</pre>"
            )
        )
        self._worker.start()

    def _start_git_worker(self, fn, *args, **kwargs) -> None:
        if self._git_worker and self._git_worker.isRunning():
            QMessageBox.warning(self, "Voktora",
                "Une opération git est déjà en cours.\n"
                "Attendez qu'elle se termine avant d'en lancer une autre.")
            return

        self._project_panel.set_git_busy(True)
        self._busy(True, "Opération git en cours…")

        self._git_worker = workers.GitWorker(fn, *args, **kwargs)
        self._git_worker.log_line.connect(self._log)
        self._git_worker.finished.connect(self._on_git_worker_finished)
        self._git_worker.start()

    def _on_git_worker_finished(self, success: bool) -> None:
        self._project_panel.set_git_busy(False)
        self._busy(False)
        if success:
            self._log(
                '<span style="color:#7cc096; font-weight:600">✅  Opération git terminée.</span>'
            )

    def _reload_note_autosave_timer(self) -> None:
        app_cfg = core.get_app_config()
        enabled = bool(app_cfg.get("auto_save_notes", False))
        interval = int(app_cfg.get("note_auto_save_interval", 30))
        self._auto_save_timer.setInterval(max(5000, interval * 1000))
        if enabled:
            self._auto_save_timer.start()
        else:
            self._auto_save_timer.stop()

    def _auto_save_note(self) -> None:
        """Sauvegarde périodique de la note du projet affiché (si activée dans la config)."""
        if self._sel_path and self._right_stack.currentIndex() == 1:
            self._project_panel.autosave_note()

    # ──────────────────────────────────────────────
    #  GESTION DU CACHE DE PERFORMANCES
    # ──────────────────────────────────────────────

    def _is_cache_valid(self) -> bool:
        """Vérifie si le cache est encore valide."""
        if self._cache_timestamp is None:
            return False
        import time
        return (time.time() - self._cache_timestamp) < self._cache_ttl

    def _invalidate_cache(self) -> None:
        """Invalide le cache pour forcer le rechargement."""
        self._projects_cache = None
        self._cache_timestamp = None

    def _get_cached_projects(self) -> list[dict]:
        """Retourne les projets depuis le cache ou les charge si nécessaire."""
        if not self._is_cache_valid() or self._projects_cache is None:
            self._projects_cache = [e for e in core.list_projects() if not e.get("archived")]
            import time
            self._cache_timestamp = time.time()
        return self._projects_cache

    # ──────────────────────────────────────────────
    #  CHARGEMENT / RAFRAÎCHISSEMENT
    # ──────────────────────────────────────────────

    def _refresh_all(self):
        self._refresh_drives()
        self._refresh_lists()
        try:
            self._refresh_sidebar_stats()
        except Exception:
            pass

    def _refresh_drives(self):
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        drives = core.get_available_drives()
        self.drive_combo.addItems(drives if drives else ["(aucun disque externe)"])
        self.drive_combo.blockSignals(False)

    def _refresh_lists(self):
        projects = self._get_cached_projects()
        n = len(projects)
        if hasattr(self, "_status_lbl"):
            self._set_status(f"{n} projet{'s' if n != 1 else ''}")
        self._browser.populate(projects)
        plugins.fire_hook("on_refresh")

    def _on_projects_modified(self) -> None:
        """Un classement (catégorie, ordre, statut) a changé : tout recharger."""
        self._invalidate_cache()
        self._refresh_all()

    def _on_drive_changed(self, _):
        pass

    def _refresh_project_panel(self) -> None:
        """Recharge le panneau projet s'il est affiché (après un changement de configuration)."""
        if self._sel_path and self._right_stack.currentIndex() == 1:
            self._project_panel.show_project(str(self._sel_path), on_action=self._dispatch_action)

    def _on_project_selected(self, path: str) -> None:
        """Appelé par ProjectBrowser quand l'utilisateur clique sur un projet."""
        self._sel_path = Path(path)
        self._project_panel.show_project(path, on_action=self._dispatch_action)
        self._right_stack.setCurrentIndex(1)   # switcher vers le panneau projet
        # Mettre à jour statusbar
        if hasattr(self, "_status_lbl"):
            self._set_status(f"Projet : {self._sel_path.name}")
        # Hook on_open + usage tracking
        import dashboard as _d
        import hooks as _h
        opened = self._sel_path

        def after_open() -> None:      # hooks (processus externes) et usage : hors thread d'interface
            with contextlib.suppress(Exception):
                _d.record_open(opened)
            _h.fire("on_open", opened, log_cb=self._hook_log.emit)

        threading.Thread(target=after_open, name="voktora-on-open", daemon=True).start()
        self._ui_host.project_changed()
        plugins.fire_hook("on_open", opened, log_cb=self._log)

    def _load_plugins(self) -> None:
        if getattr(self, "_closing", False):      # fenêtre en cours de fermeture
            return
        from core import safe_mode
        if safe_mode.active():
            self._log(f"🛟  Mode sécurisé ({safe_mode.reason()}) : plugins désactivés pour cette session. "
                      "Fermez Voktora normalement pour revenir au démarrage habituel.")
            self.setWindowTitle(f"{self.windowTitle()} — mode sécurisé")
            return
        if core.get_app_config().get("plugins", {}).get("developer_mode"):
            from plugins import devtools
            devtools.enable(True)
        import live
        if not live.active():
            QTimer.singleShot(8000, self.act_check_update)
        plugins.load_all()
        plugins.fire_hook("on_start", log_cb=self._log)
        if any(p.origin == "market" for p in plugins.get_all()):
            # Liste de retraits du mainteneur : téléchargée en arrière-plan (24 h max), appliquée ici.
            from plugins import market as plugin_market

            def fetch() -> None:
                with contextlib.suppress(Exception):
                    if plugin_market.refresh_revocations():
                        self._revocations_ready.emit()
            threading.Thread(target=fetch, daemon=True, name="voktora-revocations").start()

            def update() -> None:            # mises à jour automatiques (sans nouvelle permission), au plus toutes les 12 h
                try:
                    report = plugin_market.auto_update(
                        apply=lambda ids: self._ui_host.post(lambda: self._plugins_updated(ids)))
                except Exception:  # noqa: BLE001 — hors ligne, index illisible… : silencieux
                    return
                if report.skipped:
                    self._ui_host.post(lambda: self._log("[plugins] mises à jour à valider : " + " ; ".join(
                        f"{k} ({v})" for k, v in report.skipped.items())))
            threading.Thread(target=update, daemon=True, name="voktora-plugin-update").start()

    def _plugins_updated(self, ids: list[str]) -> None:
        for plugin_id in ids:
            plugins.runtime.reload_plugin(plugin_id)
        self._set_status("Plugins mis à jour : " + ", ".join(ids), 6000)

    def _apply_revocations(self) -> None:
        removed = plugins.runtime.enforce_revocations()
        if removed:
            self._set_status("Plugin(s) retiré(s) par le mainteneur : " + ", ".join(removed))

    def act_disk_usage(self) -> None:
        from ui_dialogs import DiskUsageDialog
        DiskUsageDialog(self).exec()
        self._refresh_project_panel()

    # ──────────────────────────────────────────────
    #  SYNCHRONISATION ENTRE PC (1.0.7)
    # ──────────────────────────────────────────────

    def _init_sync(self) -> None:
        from sync import get_service
        from ui_dialogs import SyncBridge
        self._sync_prompted: set[str] = set()
        self._sync_seen: dict[str, float] = {}
        self._sync_lbl = QLabel("")
        self._sync_lbl.setStyleSheet("font-size: 11px; padding-right: 8px;")
        self._sync_lbl.hide()
        self.statusBar().insertPermanentWidget(0, self._sync_lbl)
        self._sync_changed: dict[str, float] = {}
        self._sync_refresh_at = 0.0
        self._sync_bridge = SyncBridge(get_service())
        # événements de synchro → plugins (dans le fil de l'interface : un plugin peut toucher à l'UI)
        self._sync_events = _SyncEvents()
        self._sync_events.fired.connect(lambda name, data: plugins.runtime.fire_hook(name, data=data))
        get_service().event_hook = lambda name, data: self._sync_events.fired.emit(name, data)
        self._sync_bridge.changed.connect(self._on_sync_changed)
        import notifications
        self._sync_watcher = notifications.SyncWatcher()
        self._sync_bridge.changed.connect(self._sync_watcher.feed)
        import live
        if not live.active():                       # mode live : pas de synchronisation (rien ne doit survivre)
            QTimer.singleShot(1500, get_service().start)

    def _on_sync_changed(self, snap: dict) -> None:
        peers = snap.get("peers", {})
        if not snap.get("enabled") or not peers:
            self._sync_lbl.hide()
            return
        parts, busy = [], False
        for pid, st in peers.items():
            state = st.get("state")
            remote = st.get("remote") or {}
            if state == "syncing":
                busy = True
                step = str(st.get("detail", ""))[:60]
                text = f"{st.get('name', '?')} : {step} · ce PC {st.get('percent', 0)} %"
                if remote.get("state") == "syncing":
                    text += f" · lui {remote.get('percent', 0)} %"
                parts.append(text)
            elif state == "done":
                parts.append(f"{st.get('name', '?')} 100 %")
            elif state in ("paused", "error", "decision"):
                parts.append(f"{st.get('name', '?')} ⏸")
            elif state == "online":
                parts.append(f"{st.get('name', '?')} 🟢")
            if state == "decision" and pid not in self._sync_prompted:
                self._sync_prompted.add(pid)
                name, summary = st.get("name", ""), st.get("summary", "")
                QTimer.singleShot(0, lambda p=pid, n=name, m=summary: self._prompt_sync_source(p, n, m))
            elif state != "decision":
                self._sync_prompted.discard(pid)
            changed = float(st.get("changed_at", 0) or 0)
            if state == "syncing" and changed > self._sync_changed.get(pid, 0) \
                    and time.monotonic() - self._sync_refresh_at > 5:
                # Projets / réglages déjà reçus : ils apparaissent au fil de l'eau (au plus un rafraîchissement / 5 s)
                self._sync_changed[pid], self._sync_refresh_at = changed, time.monotonic()
                core.invalidate_cache()
                QTimer.singleShot(0, self._refresh_all)
            if state == "done" and st.get("last_sync", 0) > self._sync_seen.get(pid, 0):
                self._sync_seen[pid] = st["last_sync"]
                if st.get("summary") and st["summary"] != "Tout est à jour.":
                    core.invalidate_cache()
                    self._refresh_all()
        self._sync_lbl.setText("🔄 " + "  |  ".join(parts) if parts else "")
        self._sync_lbl.setVisible(bool(parts))
        del busy

    def _prompt_sync_source(self, peer_id: str, name: str, summary: str) -> None:
        from sync import get_service
        from ui_dialogs import ask_source
        choice = ask_source(self, name, summary)
        get_service().resolve(peer_id, choice)

    def act_fleet(self) -> None:
        """État de tous les projets, actions groupées, recherche globale, tickets / CI."""
        from sync import get_service
        from ui_dialogs import FleetDialog
        workers = {"eco": 2, "normal": 4, "fast": 8}.get(get_service().settings.performance_profile()["mode"], 4)
        dlg = FleetDialog(self, workers)
        dlg.open_project.connect(lambda path: (dlg.close(), self._on_project_selected(path)) if path else None)
        dlg.show()
        self._fleet = dlg

    def act_palette(self) -> None:
        """Ctrl+K : lancer une action de menu ou ouvrir un projet en tapant quelques lettres."""
        from ui_dialogs import PaletteDialog, collect_actions
        entries = [(label, action.trigger) for label, action in collect_actions(self.menuBar())]
        for entry in core.list_projects():
            if entry.get("path"):
                entries.append((f"Ouvrir le projet › {entry.get('name') or Path(entry['path']).name}",
                                lambda p=entry["path"]: self._on_project_selected(p)))
        entries += plugins.palette_entries()          # commandes ajoutées par les plugins (api.add_palette_command)
        dlg = PaletteDialog(self, entries)
        dlg.move(self.geometry().center().x() - 280, self.geometry().top() + 90)
        dlg.show()
        dlg.edit.setFocus()
        self._palette = dlg

    def act_ai_chat(self) -> None:
        """Chat IA avec outils (permissions réglables). Fenêtre non modale : on peut continuer à travailler."""
        from ui_dialogs import AIChatDialog
        if getattr(self, "_ai_chat", None) is None:
            self._ai_chat = AIChatDialog(self)
        self._ai_chat.show()
        self._ai_chat.raise_()
        self._ai_chat.activateWindow()

    def act_sync(self) -> None:
        from ui_dialogs import SyncDialog
        SyncDialog(self, self._sync_bridge).exec()
        self._refresh_all()

    def act_dev_console(self) -> None:
        from ui_dialogs import DevConsoleDialog
        DevConsoleDialog(self).exec()

    def _open_tool(self, class_name: str) -> None:
        from ui_dialogs import tools_dialogs
        getattr(tools_dialogs, class_name)(self).exec()
        if class_name == "ArchivesDialog":
            self._invalidate_cache()
            self._refresh_all()

    def act_ai_commit(self) -> None:
        from ui_dialogs.tools_dialogs import AICommitDialog
        AICommitDialog(self, self._sel_path).exec()

    def act_dev_monitor(self) -> None:
        from ui_dialogs.dev_monitor_dialog import DevMonitorDialog
        DevMonitorDialog(self).exec()

    def act_check_update(self, manual: bool = False) -> None:
        """Vérifie les versions GitHub (tags vX.Y.Z) ; téléchargement vérifié par SHA-256, jamais d'auto-remplacement."""
        import self_update

        def work() -> None:
            try:
                release = self_update.check() if manual else self_update.check_if_due()
                error = ""
            except Exception as exc:  # noqa: BLE001
                release, error = None, str(exc)
            self._ui_host.post(lambda: self._update_found(release, error, manual))
        threading.Thread(target=work, daemon=True, name="voktora-self-update").start()

    def _update_found(self, release, error: str, manual: bool) -> None:
        import self_update
        from PySide6.QtWidgets import QMessageBox
        if release is None:
            if manual:
                QMessageBox.information(self, "Mise à jour", error or f"Voktora {core.APP_VERSION} est à jour.")
            return
        self._set_status(f"Voktora {release.version} est disponible", 8000)
        if QMessageBox.question(self, "Mise à jour disponible", f"Voktora {release.version} est disponible "
                                f"(vous avez {core.APP_VERSION}).\n\n{release.notes[:600]}\n\nTélécharger et vérifier le fichier ?"
                                ) != QMessageBox.Yes:
            return
        try:
            path = self_update.download(release)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Mise à jour", str(exc))
            return
        self._offer_install(path)

    def _offer_install(self, path) -> None:
        """Fichier vérifié : installation en arrière-plan par un script détaché (Voktora se ferme puis se rouvre)."""
        import update_install
        from PySide6.QtWidgets import QApplication, QMessageBox
        answer = QMessageBox.question(
            self, "Mise à jour prête",
            f"Fichier vérifié (SHA-256) :\n{path}\n\nInstaller maintenant ? Voktora va se fermer, installer la mise à jour "
            "en arrière-plan (un mot de passe administrateur peut être demandé) puis se rouvrir.\n"
            "En cas d'échec, l'ancienne version est rouverte et le journal est dans le dossier « updates ».")
        if answer != QMessageBox.Yes:
            return
        try:
            script = update_install.prepare(path, Path(path).parent, version=core.APP_VERSION)
            update_install.launch(script)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Mise à jour", f"Installation impossible : {exc}\n\nFichier : {path}")
            return
        QApplication.quit()

    def act_shops(self) -> None:
        try:
            from ui_dialogs import ShopDialog
            dialog = ShopDialog(self)
        except Exception as exc:  # noqa: BLE001 — jamais de clic muet : on montre l'erreur
            import traceback
            QMessageBox.critical(self, "Boutiques d'apparence",
                                 f"Impossible d'ouvrir les boutiques :\n{exc}\n\n{traceback.format_exc()[-800:]}")
            return
        dialog.exec()

    def act_plugins(self) -> None:
        from ui_dialogs import PluginsDialog
        PluginsDialog(self).exec()
        self._refresh_project_panel()

    def _time_machine_tick(self) -> None:
        """Points de la time machine, hors du fil graphique ; une seule passe à la fois."""
        import timemachine
        idle = self._time_thread is None or not self._time_thread.is_alive()
        if idle and timemachine.watched():
            self._time_thread = threading.Thread(target=timemachine.capture_due, daemon=True)
            self._time_thread.start()

    def closeEvent(self, event) -> None:           # noqa: N802 - nom imposé par Qt
        import live
        if live.active() and not live.confirm_exit_dialog(self):
            event.ignore()
            return
        from core import shutdown
        self._closing = True                     # les rappels différés (plugins, diagnostic…) deviennent sans effet
        if self._watcher is not None:
            self._watcher.close()
        if getattr(self, "_p2p", None) is not None:
            self._p2p.stop()
        shutdown.arm()                           # filet de sécurité : le processus se termine toujours
        # Image et taille de fenêtre mémorisées seulement dans l'application réelle (pas dans les tests).
        real_app = shutdown.is_enabled()
        picture = self.grab() if real_app and self.isVisible() and not live.active() else None
        if real_app:
            from core import startup_cache
            geometry = bytes(self.saveGeometry().toBase64()).decode("ascii")
            state = {"geometry": geometry}
            if hasattr(self, "_project_panel"):
                state["tabs"] = self._project_panel.tab_memory()
            width = self._project_panel.journal_width() if hasattr(self, "_project_panel") else 0
            if width:
                state["journal_width"] = width
            startup_cache.write_state(core.get_data_dir(), **state)
        self.hide()                              # disparition immédiate, le nettoyage suit
        if real_app:                             # laisse le système retirer la fenêtre avant le nettoyage
            QApplication.sendPostedEvents(None, QEvent.Type.UpdateRequest)
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
                                       | QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers)
        if picture is not None:
            from core import startup_cache
            startup_cache.save(core.get_data_dir(), picture)
        with contextlib.suppress(Exception):
            from sync import get_service
            get_service().stop()
        with contextlib.suppress(Exception):
            plugins.fire_hook("on_quit", log_cb=None)
        if plugins.get_ui_host() is getattr(self, "_ui_host", None):
            plugins.set_ui_host(None)            # pas de référence à une fenêtre fermée
        self._wasm_ask.uninstall()
        super().closeEvent(event)

    def _show_welcome(self) -> None:
        """Retour à la liste/grille des projets."""
        left = self._sel_path
        self._right_stack.setCurrentIndex(0)
        self._sel_path = None
        if hasattr(self, "_status_lbl"):
            self._set_status("Pret")
        self._ui_host.project_changed()
        if left is not None:
            plugins.fire_hook("on_close", left, log_cb=self._log)

    def _show_project_switcher(self) -> None:
        """Affiche le browser et met le focus sur la recherche."""
        self._right_stack.setCurrentIndex(0)
        self._browser.get_search_widget().setFocus()
        self._browser.get_search_widget().selectAll()

    def _dispatch_action(self, action: str, path: Path) -> None:
        """Pont entre ProjectPanel et les méthodes act_* de MainWindow."""
        self._sel_path = path
        dispatch = {
            "open_explorer":  self.act_open_explorer,
            "open_terminal":  self.act_open_terminal,
            "open_vscode":    self.act_open_vscode,
            "open_with":      self.act_open_with,
            "rename":         self.act_rename,
            "delete":         self.act_delete,
            "export":         self.act_export,
            "export_custom":  self.act_export_custom,
            "import_project": self.act_import,
            "clone_repo":     self.act_clone_repo,
            "run_builder":    self.act_run_builder,
            "git_init":       self.act_git_init,
            "git_configure":  self.act_git_configure,
            "git_status":     self.act_git_status,
            "git_pull":       self.act_git_pull,
            "git_push":       self.act_git_push,
            "git_log":        self.act_git_log,
            "git_checkout":   self.act_git_checkout,
            "git_commit_push": self.act_git_commit_push,
            "git_merge":      self.act_git_merge,
        }
        fn = dispatch.get(action)
        if fn:
            fn()

    # ══════════════════════════════════════════════
    #  ACTIONS — GitHub OAuth (v1.0.1)
    # ══════════════════════════════════════════════

    def act_github_login(self) -> None:
        """Ouvre le dialog de connexion GitHub OAuth."""
        dlg = github_login_dialog.GitHubLoginDialog(parent=self)
        dlg.connected.connect(self._on_github_connected)
        dlg.exec()

    def _on_github_connected(self, login: str, name: str, token: str) -> None:
        """Appelé après connexion OAuth réussie."""
        user_info = {"login": login, "name": name}

        # Proposer de protéger le token par mot de passe
        reply = QMessageBox.question(
            self,
            "🔐  Protéger le token OAuth ?",
            f"Connexion réussie : <b>@{login}</b>\n\n"
            "Voulez-vous protéger le token OAuth avec un mot de passe ?\n"
            "(recommandé si d'autres personnes utilisent cet ordinateur)",
            QMessageBox.Yes | QMessageBox.No,
        )

        if reply == QMessageBox.Yes:
            pwd_dlg = token_password_dialog.TokenPasswordDialog(mode="set", parent=self)
            if pwd_dlg.exec() == QDialog.Accepted:
                password = pwd_dlg.get_password()
                core.save_github_account(token, user_info, password=password)
                self._log(f"🔐  Compte GitHub @{login} connecté et sécurisé.")
            else:
                core.save_github_account(token, user_info)
                self._log(f"🐙  Compte GitHub @{login} connecté (sans protection).")
        else:
            core.save_github_account(token, user_info)
            self._log(f"🐙  Compte GitHub @{login} connecté.")

        self._update_github_account_card()
        self._refresh_project_panel()

    def act_github_logout(self) -> None:
        """Déconnecte le compte GitHub."""
        session = core.get_github_session()
        info    = core.get_github_account_info()

        login = (session.get("login") if session else None) or info.get("login") or "GitHub"

        if not self._confirm(
            "Déconnexion GitHub",
            f"Déconnecter le compte @{login} ?\n\n"
            "Le token OAuth sera supprimé de la configuration.\n"
            "Les tokens PAT spécifiques aux projets ne seront pas affectés.",
        ):
            return

        core.clear_github_account()
        self._log(f"🚪  Compte GitHub @{login} déconnecté.")
        self._update_github_account_card()
        self._refresh_project_panel()

    # ══════════════════════════════════════════════
    #  ACTIONS — Général
    # ══════════════════════════════════════════════

    def _after_project_added(self, path: Path, label: str) -> None:
        """Rafraîchit la liste, sélectionne le nouveau projet et l'annonce dans le journal."""
        self._log(f"{label}  →  <span style='color:#7fbfe0'>{path}</span>")
        self._invalidate_cache()
        self._refresh_all()
        self._browser.select(str(path))
        plugins.fire_hook("on_create", Path(path), log_cb=self._log)
        self._set_status(f"Projet ajouté : {Path(path).name}", 5000)

    def act_create(self, *_args) -> None:
        dlg = create_dialog.CreateDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            path = core.create_project(**dlg.get_data())
        except Exception as e:
            QMessageBox.critical(self, "Erreur", str(e))
            return
        self._after_project_added(path, f"📦  <b>{path.name}</b> créé")

    def act_rename(self):
        if not self._need_sel():
            return
        old_name = self._sel_path.name
        new_name, ok = QInputDialog.getText(
            self, "Renommer", f"Nouveau nom pour « {old_name} » :", text=old_name
        )
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        try:
            new_path = core.rename_project(self._sel_path, new_name.strip())
            self._log(f"✏  Renommé : <b>{old_name}</b> → <b>{new_path.name}</b>")
            old_path = self._sel_path
            self._sel_path = new_path
            plugins.fire_hook("on_rename", new_path, log_cb=self._log, data={"old_path": str(old_path)})
            self._invalidate_cache()  # Invalider le cache pour refléter les changements
            self._refresh_lists()
            self._refresh_project_panel()
        except Exception as e:
            QMessageBox.critical(self, "Erreur renommage", str(e))

    def act_delete(self):
        if not self._need_sel():
            return
        path = self._sel_path
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Supprimer le projet")
        box.setText(f"Que faire de « {path.name} » ?")
        box.setInformativeText(
            f"{path}\n\n"
            "• Retirer de Voktora : le projet disparaît de la liste, ses fichiers restent sur le disque.\n"
            "• Supprimer le dossier : les fichiers sont effacés définitivement (irréversible)."
        )
        btn_forget = box.addButton("📤 Retirer de Voktora", QMessageBox.AcceptRole)
        btn_delete = box.addButton("🗑 Supprimer le dossier", QMessageBox.DestructiveRole)
        box.addButton("Annuler", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_forget:
            core.forget_project(path)
            self._log(f"📤  <b>{path.name}</b> retiré de Voktora (dossier conservé).")
            self._after_project_removed()
        elif clicked is btn_delete:
            if not self._confirm("Supprimer définitivement",
                                 f"Supprimer définitivement :\n\n{path}\n\nCette action est irréversible."):
                return
            done = task_dialog.run_task(
                self, "Suppression du projet",
                lambda ctx: core.delete_project(path, on_progress=ctx.progress, cancel=ctx.is_cancelled),
                headline=f"Suppression de {path.name}")
            if done.outcome == task_dialog.OUTCOME_ERROR:
                QMessageBox.critical(self, "Erreur suppression",
                                     f"Impossible de supprimer entièrement le dossier :\n{done.error}")
                self._log(f"<span style='color:#e07c82;'>[ERREUR] Suppression échouée : {html.escape(done.error)}</span>")
            elif done.outcome == task_dialog.OUTCOME_OK:
                self._log(f"🗑  <b>{path.name}</b> supprimé.")
                self._after_project_removed()

    def _after_project_removed(self) -> None:
        removed = self._sel_path
        if removed is not None:
            plugins.fire_hook("on_delete", removed, log_cb=self._log)
        self._sel_path = None
        self._invalidate_cache()
        self._refresh_all()
        self._show_welcome()

    def _run_export(self, job, title: str, headline: str, success_label: str) -> None:
        """Lance un export dans une fenêtre de progression (l'interface ne se fige pas)."""
        done = task_dialog.run_task(self, title, job, headline=headline)
        if done.outcome == task_dialog.OUTCOME_OK:
            self._log(f"💾  Exporté  →  <span style='color:#7fbfe0'>{done.result}</span>")
            QMessageBox.information(self, "Export réussi", f"{success_label} :\n{done.result}")
        elif done.outcome == task_dialog.OUTCOME_ERROR:
            QMessageBox.critical(self, "Erreur export", done.error)

    def act_export(self):
        if not self._need_sel():
            return
        folder = self._sel_path
        self._run_export(
            lambda ctx: core.export_to_zip(folder, None, on_progress=ctx.progress, cancel=ctx.is_cancelled),
            "Export du projet", f"Export de {folder.name}", "Archive sauvegardée")

    def act_export_custom(self):
        if not self._need_sel():
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choisir le dossier de destination")
        if not out_dir:
            return
        folder = self._sel_path
        self._run_export(
            lambda ctx: core.export_to_zip(folder, Path(out_dir), on_progress=ctx.progress,
                                           cancel=ctx.is_cancelled),
            "Export du projet", f"Export de {folder.name}", "Archive créée")

    # ── Import / clone ───────────────────────────

    def act_import(self, *_args) -> None:
        """Importer un dossier ou une archive ZIP (dialogue avec progression)."""
        self._open_import_dialog()

    def _open_import_dialog(self, source_path: str = "", source_kind: str = import_dialog.SOURCE_FOLDER) -> None:
        dlg = import_dialog.ImportDialog(self._current_drive(), self, source_path, source_kind)
        if dlg.exec() == QDialog.Accepted and dlg.imported_path:
            self._after_project_added(dlg.imported_path, "📥  Import")

    def act_clone_repo(self, *_args) -> None:
        """Cloner un dépôt GitHub (liste de ses dépôts par organisation, ou URL)."""
        dlg = clone_dialog.CloneDialog(self._current_drive(), self)
        if dlg.exec() == QDialog.Accepted and dlg.cloned_path:
            self._after_project_added(dlg.cloned_path, "🐙  Cloné")

    def act_sync_account(self, *_args) -> None:
        """Cloner d'un coup les dépôts du compte GitHub connecté qui ne sont pas encore des projets."""
        dlg = account_sync_dialog.AccountSyncDialog(self._current_drive(), self)
        dlg.exec()
        if dlg.outcomes:
            self._invalidate_cache()
            self._refresh_all()

    @staticmethod
    def _dropped_sources(mime) -> list[tuple[str, str]]:
        """(chemin, type) des dossiers et archives ZIP d'un glisser-déposer externe."""
        found = []
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    local = url.toLocalFile()
                    kind = import_dialog.classify_path(local)
                    if kind:
                        found.append((local, kind))
        return found

    def dragEnterEvent(self, event) -> None:
        if self._dropped_sources(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        sources = self._dropped_sources(event.mimeData())
        if not sources:
            return
        event.acceptProposedAction()
        # Les dialogues sont ouverts après le retour du gestionnaire de dépôt,
        # un par un dans l'ordre : chacun peut être annulé séparément.
        QTimer.singleShot(0, lambda: [self._open_import_dialog(p, k) for p, k in sources])

    def _save_view_state(self, mode: str, group_by: str, sort: str) -> None:
        cfg = core.get_app_config()
        cfg.update(browser_mode=mode, browser_group_by=group_by, browser_sort=sort)
        core.set_app_config(cfg)

    def act_open_explorer(self):
        if not self._need_sel():
            return
        core.open_explorer(self._sel_path)
        self._log(f"🗂  Explorateur ouvert  →  {self._sel_path}")

    def act_open_terminal(self):
        if not self._need_sel():
            return
        core.open_terminal(self._sel_path)
        self._log(f"⬛  Terminal ouvert  →  {self._sel_path}")

    def act_open_vscode(self):
        if not self._need_sel():
            return
        try:
            core.open_vscode(self._sel_path)
            self._log(f"💙  VS Code ouvert  →  {self._sel_path}")
        except Exception as e:
            QMessageBox.critical(self, "Erreur VS Code", str(e))

    # ══════════════════════════════════════════════
    #  ACTIONS — Paramètres (v1.0.1)
    # ══════════════════════════════════════════════

    def act_open_storage_settings(self):
        dlg = storage_dialog.StorageDialog(parent=self)
        if dlg.exec() == QDialog.Accepted:
            self._log("⚙  Emplacements de stockage mis à jour.")

    def act_run_diagnostic(self):
        result = core.run_health_check()
        # La boîte s'ouvre toujours : elle porte aussi « Copier le rapport de diagnostic ».
        diagnostic_dialog.DiagnosticDialog(result, parent=self).exec()
        if not result.is_healthy:
            self._refresh_all()

    # ══════════════════════════════════════════════
    #  ACTIONS — Git
    # ══════════════════════════════════════════════

    def act_git_configure(self):
        if not self._need_sel():
            return
        current_url     = core.get_project_repo(self._sel_path)
        current_branch  = core.get_project_branch(self._sel_path)
        token_protected = core.is_token_protected(self._sel_path)
        session         = core.get_github_session()
        has_global      = bool(session and session.get("token"))
        global_login    = session.get("login", "") if session else ""

        dlg = git_dialog.GitDialog(
            current_url=current_url,
            current_branch=current_branch,
            token_protected=token_protected,
            has_global_account=has_global,
            global_login=global_login,
            parent=self,
        )

        token_in_vault = core.get_project_token(self._sel_path)
        if token_in_vault:
            dlg.token_edit.setText(token_in_vault)
            dlg._token_in_clear = token_in_vault

        if dlg.exec() != QDialog.Accepted:
            return

        data           = dlg.get_data()
        url            = data["url"]
        token          = data["token"]
        branch         = data["branch"]
        do_init        = data["do_init"]
        do_push        = data["do_push"]
        protect        = data["protect"]
        token_password = data["token_password"]

        if url:
            try:
                url = core.validate_clone_url(url)   # retire aussi d'éventuels identifiants de l'URL
            except ValueError as exc:
                QMessageBox.warning(self, "Voktora — Dépôt invalide", str(exc))
                return
            core.set_project_repo(self._sel_path, url)
            self._log(f"🔗  GitHub lié  →  {url}")

        core.set_project_branch(self._sel_path, branch)
        saved = core.get_project_branches(self._sel_path)
        if branch not in saved:
            core.set_project_branches(self._sel_path, [branch])
        self._log(f"🌿  Branche principale  →  <b>{branch}</b>")

        if token:
            if protect and token_password:
                core.set_project_token(self._sel_path, token, token_password)
                algo = "Fernet (AES-128-CBC + HMAC-SHA256, clé dérivée par PBKDF2)"
                self._log(f"🔐  Token PAT chiffré et sauvegardé  (algo : {algo})")
            elif not protect:
                core.set_project_token(self._sel_path, token, "")
                self._log("🔑  Token PAT sauvegardé (non protégé).")

        if do_init:
            out = core.git_init(self._sel_path)
            self._log(f"⚙  git init : {html.escape(out)}")

        if do_push:
            if not url:
                QMessageBox.warning(self, "Voktora", "Configurez d'abord une URL de repo.")
                return
            self._open_push_dialog(mode="initial")
            return

        self._refresh_project_panel()

    def act_git_init(self):
        if not self._need_sel():
            return
        out = core.git_init(self._sel_path)
        self._log(f"⚙  git init : {html.escape(out)}")

    def act_git_push(self):
        if not self._need_sel():
            return
        url = core.get_project_repo(self._sel_path)
        if not url:
            QMessageBox.warning(self, "Voktora",
                "Aucun repo GitHub lié à ce projet.\nConfigurez GitHub d'abord.")
            return
        self._open_push_dialog(mode="initial")

    def act_git_commit_push(self):
        if not self._need_sel():
            return
        url = core.get_project_repo(self._sel_path)
        if not url:
            QMessageBox.warning(self, "Voktora", "Aucun repo GitHub lié à ce projet.")
            return
        self._open_push_dialog(mode="commit")

    def act_git_merge(self):
        if not self._need_sel():
            return
        # Demander la branche à merger
        branch, ok = QInputDialog.getText(
            self, "Git Merge", 
            "Entrez le nom de la branche à merger dans la branche actuelle :",
            text=""
        )
        if not ok or not branch.strip():
            return
        
        if not self._confirm(
            "Git Merge",
            f"Merger la branche <b>{branch.strip()}</b> dans la branche actuelle ?\n\n"
            "Cette action modifiera l'historique Git."
        ):
            return
        
        self._log(f"🔀  Merge de la branche <b>{branch.strip()}</b>...")
        self._start_git_worker(
            core.git_merge,
            self._sel_path,
            branch.strip(),
            token=self._get_token_for_git()
        )

    def _open_push_dialog(self, mode: str = "commit") -> None:
        dlg = push_dialog.PushDialog(instance_path=self._sel_path, mode=mode, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return

        data        = dlg.get_data()
        branches    = data["branches"]
        message     = data["message"]
        description = data["description"]
        force       = data["force"]
        follow_tags = data["follow_tags"]
        no_verify   = data["no_verify"]

        core.set_project_branches(self._sel_path, branches)

        url      = core.get_project_repo(self._sel_path)
        token    = self._get_token_for_git()

        # Log de la source du token utilisé
        pat_raw = core.get_project_token_raw(self._sel_path)
        session = core.get_github_session()
        if pat_raw:
            self._log("🔑  Authentification : token PAT du projet")
        elif session and session.get("token"):
            self._log(f"🐙  Authentification : compte GitHub @{session.get('login', '')}")
        else:
            self._log("⚠  Aucun token — push en mode public")

        br_str = ", ".join(f"<b>{b}</b>" for b in branches)
        verb   = "Push initial" if mode == "initial" else "Commit & Push"
        self._log(f"🚀  {verb} → branches : {br_str}")
        if force:
            self._log('<span style="color:#e07c82">⚠  --force activé</span>')

        self._start_git_worker(
            core.git_push_advanced,
            self._sel_path,
            url,
            branches,
            message=message,
            description=description,
            force=force,
            follow_tags=follow_tags,
            no_verify=no_verify,
            is_initial=(mode == "initial"),
            token=token,   # transmis par l'environnement de git : jamais dans l'URL du remote
        )

        self._refresh_project_panel()

    def act_git_pull(self):
        if not self._need_sel():
            return
        url = core.get_project_repo(self._sel_path)
        if not url:
            QMessageBox.warning(self, "Voktora", "Aucun repo GitHub lié à ce projet.")
            return
        branch = core.get_project_branch(self._sel_path)
        self._log(f"⬇  git pull → branche <b>{branch}</b>…")
        self._start_worker(core.git_pull, self._sel_path, branch, self._get_token_for_git())

    def act_git_status(self):
        if not self._need_sel():
            return
        self._start_worker(core.git_status, self._sel_path)   # peut être long sur un gros dépôt

    def act_git_log(self):
        if not self._need_sel():
            return
        self._start_worker(core.git_log, self._sel_path)

    def act_git_checkout(self):
        if not self._need_sel():
            return
        local_branches = core.git_list_local_branches(self._sel_path)
        current_branch = core.get_project_branch(self._sel_path)

        items  = local_branches if local_branches else ["main", "develop"]
        branch, ok = QInputDialog.getItem(
            self, "Checkout",
            "Sélectionnez ou saisissez une branche :",
            items, editable=True,
            current=items.index(current_branch) if current_branch in items else 0,
        )
        if not ok or not branch.strip():
            return
        branch = branch.strip()
        try:
            out = core.git_checkout(self._sel_path, branch)
        except ValueError as exc:
            QMessageBox.warning(self, "Voktora", str(exc))
            return
        self._log(f"🌿  git checkout <b>{branch}</b> : {html.escape(out)}")
        core.set_project_branch(self._sel_path, branch)
        self._refresh_project_panel()

    def act_run_builder(self):
        if not self._need_sel():
            return
        try:
            core.run_project_builder(self._sel_path)
            self._log(f"▶  Project Builder lancé  →  cwd = {self._sel_path}")
        except Exception as e:
            QMessageBox.critical(self, "Erreur", str(e))

    def act_uninstall(self):
        dlg = uninstall_dialog.UninstallDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return

        do_backup, backup_dir = dlg.get_options()

        if do_backup and backup_dir:
            # Thread de travail + progression annulable : plus de fenêtre figée pendant l'export de tous les projets.
            result = task_dialog.run_task(
                self, "Sauvegarde avant désinstallation",
                lambda ctx: core.uninstall_backup_all(backup_dir, ctx.progress, ctx.is_cancelled),
                headline="Export de toutes les données")
            if result.outcome == task_dialog.OUTCOME_CANCELLED:
                return
            if result.outcome == task_dialog.OUTCOME_ERROR:
                if QMessageBox.critical(
                    self, "Erreur pendant le backup",
                    f"Une erreur s'est produite :\n{result.error}\n\n"
                    "Voulez-vous continuer la désinstallation quand même ?",
                    QMessageBox.Yes | QMessageBox.No,
                ) == QMessageBox.No:
                    return
            else:
                detail = "\n".join(result.result) if result.result else "(aucune donnée trouvée)"
                QMessageBox.information(
                    self, "Backup terminé",
                    f"Export réussi vers :\n{backup_dir}\n\n"
                    f"Éléments sauvegardés :\n{detail}\n\n"
                    "Voktora va maintenant se désinstaller."
                )

        try:
            bat_path = core.create_uninstall_script()
        except Exception as e:
            QMessageBox.critical(self, "Erreur",
                f"Impossible de créer le script de désinstallation :\n{e}")
            return

        QMessageBox.information(
            self, "Voktora — Désinstallation",
            f"Le script de désinstallation a été créé :\n{bat_path}\n\n"
            "Voktora va se fermer maintenant.\n"
            "Une fenêtre de terminal s'ouvrira brièvement pour finaliser\n"
            "la suppression des fichiers, puis disparaîtra."
        )

        core.launch_uninstall_and_quit(bat_path)

    # ──────────────────────────────────────────────
    #  NOUVELLES ACTIONS v1.0.1
    # ──────────────────────────────────────────────

    def act_import_meridian_config(self) -> None:
        """
        Importe un config.json provenant de l'ancienne version Meridian
        (ou d'une autre installation Voktora, ancien ou nouveau format) et
        fusionne les projets sans écraser les données existantes.
        """
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Importer une configuration Meridian / Voktora",
            "",
            "Fichiers JSON (*.json);;Tous les fichiers (*)"
        )
        if not file_path:
            return

        try:
            with open(file_path, encoding="utf-8") as f:
                legacy_cfg = json.load(f)
            if not isinstance(legacy_cfg, dict):
                raise ValueError("la racine du fichier n'est pas un objet JSON")
        except Exception as e:
            QMessageBox.critical(self, "Erreur de lecture",
                                 f"Impossible de lire le fichier :\n{e}")
            return

        projects = core.extract_external_projects(legacy_cfg)
        if not projects:
            QMessageBox.warning(
                self, "Rien à importer",
                "Le fichier ne contient aucun projet ('projects', 'instances' ou 'intents').\n"
                "Vérifiez qu'il s'agit bien d'un config.json Meridian / Voktora."
            )
            return

        preview_lines = [f"  • {len(projects)} projet(s) :"]
        for e in projects[:5]:
            preview_lines.append(f"      - {e.get('name', '?')}  [{e.get('language') or '?'}]")
        if len(projects) > 5:
            preview_lines.append(f"      … +{len(projects) - 5} autres")
        categories = legacy_cfg.get("categories") or []
        if categories:
            preview_lines.append(f"  • {len(categories)} catégorie(s)")
        if legacy_cfg.get("custom_statuses"):
            preview_lines.append(f"  • {len(legacy_cfg['custom_statuses'])} statut(s) personnalisé(s)")

        msg = QMessageBox(self)
        msg.setWindowTitle("Confirmer l'import")
        msg.setIcon(QMessageBox.Question)
        msg.setText(
            f"<b>Fichier :</b> {html.escape(Path(file_path).name)}<br><br>"
            f"Contenu détecté :<br>"
            + "<br>".join(f"<code>{html.escape(ln)}</code>" for ln in preview_lines)
            + "<br><br>Les entrées déjà présentes (même chemin) seront <b>ignorées</b>.<br>"
              "Les nouvelles seront <b>ajoutées</b> sans rien supprimer."
        )
        msg.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        msg.button(QMessageBox.Ok).setText("✅ Importer")
        msg.button(QMessageBox.Cancel).setText("Annuler")
        if msg.exec() != QMessageBox.Ok:
            return

        try:
            added = core.merge_external_config(legacy_cfg)
        except Exception as e:
            QMessageBox.critical(self, "Erreur de fusion",
                                 f"La fusion a échoué :\n{e}")
            return

        self._invalidate_cache()
        self._refresh_all()
        QMessageBox.information(
            self, "Import terminé",
            f"✅ Import réussi !\n\n"
            f"  +{added['projects']} projet(s) ajouté(s)\n"
            f"  +{added['categories']} catégorie(s) ajoutée(s)\n"
            f"  +{added['statuses']} statut(s) ajouté(s)"
        )

    def act_export_all(self):
        """Exporte tous les projets et la configuration (sans secrets) dans un ZIP."""
        self._run_export(
            lambda ctx: core.export_all_to_zip(on_progress=ctx.progress, cancel=ctx.is_cancelled),
            "Export complet", "Export de tous les projets",
            "Tous les projets et la configuration (sans compte GitHub ni tokens) ont été exportés")

    def act_customize_selection(self):
        """Action pour personnaliser la sélection."""
        if not self._need_sel():
            return
            
        dlg = CustomizeProjectDialog(str(self._sel_path), self)
        dlg.exec()
        self._invalidate_cache()
        self._refresh_all()
        self._refresh_project_panel()

    def act_encrypt_project(self):
        """Action pour chiffrer/déchiffrer un projet."""
        if not self._need_sel():
            return
            
        dlg = EncryptProjectDialog(str(self._sel_path), self)
        dlg.exec()
        self._refresh_all()

    def act_manage_categories(self, *_args) -> None:
        """Ouvre la gestion des catégories (création, couleur, ordre, classement GitHub)."""
        dlg = CategoriesDialog(self)
        dlg.exec()
        if dlg.has_changes():
            self._invalidate_cache()
            self._refresh_all()
            self._refresh_project_panel()

    def act_forges(self, *_args) -> None:
        """Hub unique des forges : comptes GitHub / GitLab / Fedora Forge, dépôts et forks."""
        from ui_dialogs import ForgesDialog
        ForgesDialog(self, {"github_login": self.act_github_login, "github_rename": self.act_github_rename,
                            "github_hub": self.act_github_hub, "clone": self.act_clone_repo, "sync_account": self.act_sync_account}).exec()

    def act_github_hub(self, *_args) -> None:
        """Compte GitHub, organisations et classement automatique des projets."""
        dlg = github_dialog.GitHubDialog(self)
        dlg.projects_changed.connect(self._on_projects_modified)
        dlg.exec()

    def act_manage_statuses(self):
        """Action pour gérer les statuts personnalisés."""
        dlg = StatusDialog(self)
        dlg.exec()
        # Les statuts sont sauvegardés automatiquement dans le dialogue
        self._refresh_all()

    def act_project_builder(self):
        """Action pour lancer ProjectsBuilder."""
        if not self._need_sel():
            return
        try:
            core.run_project_builder(self._sel_path)
            self._log(f"🔨 ProjectsBuilder lancé → {self._sel_path}")
        except Exception as e:
            QMessageBox.critical(self, "Erreur", str(e))

    def act_open_with(self):
        """Ouvre le dossier avec une application choisie par l'utilisateur."""
        if not self._need_sel():
            return
            
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Choisir une application", "", 
            "Exécutables (*.exe);;Tous les fichiers (*.*)"
        )
        if not file_path:
            return
            
        try:
            import subprocess
            subprocess.Popen([file_path, str(self._sel_path)])
            self._log(f"📂 Dossier ouvert avec {Path(file_path).name}")
        except Exception as e:
            QMessageBox.critical(self, "Erreur", f"Impossible d'ouvrir l'application :\n{e}")

    def act_open_config(self):
        """Action pour ouvrir la configuration."""
        dlg = ConfigDialog(self)
        dlg.exec()
        self._reload_note_autosave_timer()

    def act_theme_settings(self):
        """Action pour les paramètres de thème."""
        dlg = ThemeSettingsDialog(self)
        dlg.exec()

    def act_open_docs(self):
        """Action pour ouvrir la documentation."""
        core.open_url_in_browser("https://github.com/yo-le-zz/voktora")

    def act_about(self):
        """Action pour afficher à propos."""
        QMessageBox.about(
            self,
            "À propos de Voktora",
            f"""<b>Voktora v{core.APP_VERSION}</b><br><br>
Gestionnaire de projets de développement (Windows et Linux)<br><br>
Auteur : <a href='https://github.com/yo-le-zz'>yolezz</a><br><br>
Intégration GitHub, personnalisation avancée et chiffrement.<br><br>
© 2026 yolezz — distribué sous <a href='https://github.com/yo-le-zz/Voktora/blob/main/LICENSE'>licence MIT</a>.<br>
Logiciel fourni « tel quel », sans garantie. Composants tiers :
PySide6 (LGPLv3), cryptography (Apache-2.0/BSD), Material Design Icons (Apache-2.0),
voir <code>THIRD_PARTY_NOTICES.md</code>."""
        )
