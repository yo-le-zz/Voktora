# Écran des projets en Qt Quick : greffons QML et fichiers .qml du projet.
# nuitka-project: --include-qt-plugins=qml
# nuitka-project: --include-data-dir={MAIN_DIRECTORY}/qml=qml
# Options Nuitka du moteur WebAssembly (copié ensuite par tools/bundle_wasm.py).
# nuitka-project: --nofollow-import-to=wasmtime
# nuitka-project: --no-deployment-flag=excluded-module-usage
# nuitka-project: --include-module=ctypes.util
# nuitka-project: --include-package=ctypes
# nuitka-project: --include-module=platform
"""
Voktora — main.py
Point d'entrée de l'application.
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import time

_T0 = time.perf_counter()

# Supprimer les messages Wayland parasites (textinput + grab)
os.environ.setdefault(
    "QT_LOGGING_RULES",
    "qt.qpa.wayland.textinput=false;"
    "qt.qpa.wayland=false;"
    "kf.wayland.client=false"
)

sys.path.insert(0, os.path.dirname(__file__))

if os.environ.get("VOKTORA_JS_WORKER") == "1":       # processus d'un plugin JavaScript (voir plugins/js_worker.py)
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("js_worker", os.path.join(os.path.dirname(__file__), "plugins", "js_worker.py"))
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    _mod.run()
    raise SystemExit(0)

if os.environ.get("VOKTORA_DEVMON_VIEWER"):          # seconde fenêtre du moniteur développeur (voir devmon/), processus détaché
    from devmon import viewer as _viewer
    raise SystemExit(_viewer.run(os.environ["VOKTORA_DEVMON_VIEWER"]))

import live  # noqa: E402

live.prepare_environment()                              # mode live : dossier de données temporaire (avant tout accès aux données)

import core  # noqa: E402
import linux_env  # noqa: E402
from PySide6.QtCore import QByteArray, QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QIcon, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402


def main() -> None:
    if "--diagnostic-report" in sys.argv:           # rapport sans interface : `voktora --diagnostic-report`
        from core import report
        sys.stdout.write(report.build_report())
        return
    if sys.argv[1:2] == ["plugin"]:                 # `voktora plugin build <dossier>`
        from plugins import wasm_build
        raise SystemExit(wasm_build.main(sys.argv[2:]))
    # Indispensable pour les processus de calcul (core.parallel) dans la version compilée ; sans effet sinon.
    multiprocessing.freeze_support()
    from core import shutdown, tls
    shutdown.enable()
    tls.install()                        # certificats HTTPS (version compilée : « CERTIFICATE_VERIFY_FAILED »)
    linux_env.prepare_environment()      # AVANT la création de QApplication (choix Wayland/X11, thème…)
    missing = linux_env.missing_system_libs()
    if missing:
        # Qt va probablement échouer à charger son plugin xcb : on dit quoi installer, au lieu de laisser
        # son message technique (« could not load the Qt platform plugin "xcb" ») sans explication.
        family = linux_env.detect_distro()["family"]
        print(f"Voktora : bibliothèques système manquantes ({', '.join(missing)}). "
              f"Installation : {linux_env.install_hint(family)}", file=sys.stderr)

    from core import gpu, safe_mode
    safe = False if live.active() else safe_mode.begin(core.get_data_dir())   # rien ne doit rester en mode live
    if safe:
        print(f"Voktora : mode sécurisé ({safe_mode.reason()}) — plugins, GPU et image de démarrage désactivés.",
              file=sys.stderr)
    gpu_active = False if (safe or live.active()) else gpu.configure(core.get_data_dir(), core.APP_VERSION)  # AVANT QApplication

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("Voktora")
    app.setApplicationVersion(core.APP_VERSION)
    app.setDesktopFileName("voktora")   # relie la fenêtre à voktora.desktop (icône sous Wayland : GNOME, KDE…)
    app.setStyle("Fusion")

    # Image de la dernière session : visible tout de suite, remplacée par la vraie fenêtre dès qu'elle est prête
    from core import startup_cache
    splash = None
    if not live.active() and not safe:
        snapshot = startup_cache.load(core.get_data_dir())
        if snapshot is not None:
            pixmap = QPixmap(str(snapshot))
            if not pixmap.isNull():
                pixmap.setDevicePixelRatio(app.primaryScreen().devicePixelRatio())
                # QLabel et non QSplashScreen : ce dernier attend l'exposition de la fenêtre (jusqu'à 1 s).
                splash = QLabel(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
                splash.setPixmap(pixmap)
                splash.resize(pixmap.deviceIndependentSize().toSize())
                splash.show()
                app.processEvents()

    if live.active():
        live.main_cleanup_on_exit()
        live.configure_storage()

    # Moniteur développeur global (--dev[=mode], VOKTORA_DEV, ou préférence) : démarré tôt pour voir aussi les plantages du démarrage
    from devmon import core as _dm_core
    from devmon import launcher as _dm_launcher
    _dm_level = _dm_launcher.parse_dev_arg(sys.argv)
    if _dm_level is None and _dm_core.read_prefs().get("autostart"):
        _dm_level = _dm_core.valid_level(_dm_core.read_prefs().get("mode"))
    if _dm_level and not live.active():          # mode live : rien ne doit survivre à la fermeture
        import devmon
        devmon.open_monitor(_dm_level, app, open_window=_dm_core.read_prefs().get("window", True))

    # Icônes vectorielles à la place des emojis (absents de nombreux Linux)
    import icons
    icons.install(app)

    # Icône
    assets = core.get_app_dir() / "assets"
    for name in ("Voktora.ico", "Voktora.png"):
        ico = assets / name
        if ico.is_file():
            app.setWindowIcon(QIcon(str(ico)))
            break

    # Initialisation : dossiers + config
    core.ensure_app_dirs()

    # Master password au premier lancement (ou si vault non initialisé)
    if not core.vault_is_initialized():
        import accessibility
        import theme_manager
        from ui_dialogs.onboarding import OnboardingDialog
        accessibility.apply_font(app)
        theme_manager.apply_theme_to_app(app)
        dlg = OnboardingDialog()
        if dlg.exec() != 1:  # QDialog.Accepted
            sys.exit(0)
        core.vault_init(dlg.get_password())
        dlg.apply_choices()

    # Thème
    import accessibility
    import theme_manager
    accessibility.apply_font(app)
    theme_manager.apply_theme_to_app(app)

    # Fenêtre principale
    # Lire la version depuis version.txt si disponible
    ver_file = core.get_app_dir() / "version.txt"
    if ver_file.is_file():
        v = ver_file.read_text(encoding="utf-8").strip()
        if v:
            core.constants.APP_VERSION = v
            app.setApplicationVersion(v)

    from ui_main import MainWindow
    win = MainWindow(deferred=True)
    geometry = "" if live.active() else startup_cache.read_state(core.get_data_dir()).get("geometry", "")
    if isinstance(geometry, str) and geometry:
        win.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii", "ignore")))
    win.show()
    app.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)   # premier affichage
    if splash is not None:
        splash.close()

    # Vault : propose le déverrouillage seulement s'il contient des secrets (« Plus tard » possible)
    from ui_dialogs import prompt_at_startup
    prompt_at_startup()
    win.finish_startup()
    import ui_dialogs
    QTimer.singleShot(1500, lambda: ui_dialogs.prewarm(lambda fn: QTimer.singleShot(60, fn)))
    if gpu_active:
        QTimer.singleShot(3000, lambda: gpu.confirm(core.get_data_dir()))

    if os.environ.get("VOKTORA_SMOKE_TEST") == "1":          # test de lancement (CI) : se ferme tout seul
        print(f"VOKTORA_SMOKE_OK {(time.perf_counter() - _T0) * 1000:.0f}", flush=True)
        QTimer.singleShot(300, app.quit)
    code = app.exec()
    from devmon import emitter as _dm_emitter
    if _dm_emitter.current():
        _dm_emitter.current().stop(code)
    shutdown.finalize(code)


if __name__ == "__main__":
    main()
