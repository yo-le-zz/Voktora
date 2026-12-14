"""
Voktora — ui_dialogs (package)

Anciennement un unique fichier ui_dialogs.py (3226 lignes). Découpé selon
les marqueurs de section déjà présents dans le fichier d'origine (chaque
dialogue était déjà annoté par son auteur comme "════ x_dialog.py ════",
une intention de découpage jamais finalisée) :

  categories_dialog.py      — CategoriesDialog
  status_dialog.py          — StatusDialog, EditStatusDialog
  config_dialog.py          — ConfigDialog
  customize_dialog.py       — CustomizeProjectDialog
  theme_dialog.py           — CustomThemeDialog, ThemeSettingsDialog
  encrypt_dialog.py         — EncryptWorker, CopyWorker, EncryptProjectDialog
  migrate_dialog.py         — ExportWorker, ImportWorker, MigrateDialog
  master_password_dialog.py — MasterPasswordSetupDialog
  vault_dialog.py           — VaultDialog
  profiles_dialog.py        — ProfilesDialog
  hooks_dialog.py           — HooksDialog
  snapshot_dialog.py        — SnapshotDialog
  dashboard_dialog.py       — DashboardDialog
  plugins_dialog.py         — PluginsDialog
  shop_dialog.py            — ShopDialog (boutiques de thèmes, d'icônes et de styles)

Contrairement à core/, aucune classe de ce package n'en référence une
autre ni ne partage d'état mutable au niveau module : un simple ré-export
statique par nom suffit ici (pas besoin de délégation dynamique).
Tout code existant faisant `from ui_dialogs import NomDeLaClasse` ou
`import ui_dialogs; ui_dialogs.NomDeLaClasse` continue de fonctionner
sans modification.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

# Chaque dialogue n'est importé qu'à sa première utilisation (lancement rapide), puis « préchauffé »
# au repos par `prewarm()`. Les scripts Nuitka incluent le paquet entier (--include-package=ui_dialogs).
_EXPORTS = {
    "AIChatDialog": "ai_chat_dialog",
    "PermissionsDialog": "ai_chat_dialog",
    "CategoriesDialog": "categories_dialog",
    "ConfigDialog": "config_dialog",
    "CustomizeProjectDialog": "customize_dialog",
    "DashboardDialog": "dashboard_dialog",
    "DevConsoleDialog": "dev_console_dialog",
    "DiskUsageDialog": "disk_dialog",
    "EmojiPickerDialog": "emoji_picker_dialog",
    "IconPickerDialog": "emoji_picker_dialog",
    "CopyWorker": "encrypt_dialog",
    "EncryptProjectDialog": "encrypt_dialog",
    "EncryptWorker": "encrypt_dialog",
    "FleetDialog": "fleet_dialog",
    "ForgesDialog": "forges_dialog",
    "HooksDialog": "hooks_dialog",
    "JsonConfigEditorDialog": "json_config_editor_dialog",
    "MasterPasswordSetupDialog": "master_password_dialog",
    "ExportWorker": "migrate_dialog",
    "ImportWorker": "migrate_dialog",
    "MigrateDialog": "migrate_dialog",
    "PaletteDialog": "palette_dialog",
    "collect_actions": "palette_dialog",
    "PluginsDialog": "plugins_dialog",
    "ProfilesDialog": "profiles_dialog",
    "QuickActionEditDialog": "quick_actions_dialog",
    "QuickActionsDialog": "quick_actions_dialog",
    "ShopDialog": "shop_dialog",
    "SnapshotDialog": "snapshot_dialog",
    "EditStatusDialog": "status_dialog",
    "StatusDialog": "status_dialog",
    "SyncBridge": "sync_dialog",
    "SyncDialog": "sync_dialog",
    "ask_source": "sync_dialog",
    "CustomThemeDialog": "theme_dialog",
    "ThemeSettingsDialog": "theme_dialog",
    "VaultDialog": "vault_dialog",
    "VaultUnlockDialog": "vault_unlock_dialog",
    "ensure_unlocked": "vault_unlock_dialog",
    "prompt_at_startup": "vault_unlock_dialog",
}

if TYPE_CHECKING:                                   # pour les analyseurs statiques uniquement
    from .ai_chat_dialog import AIChatDialog, PermissionsDialog
    from .categories_dialog import CategoriesDialog
    from .config_dialog import ConfigDialog
    from .customize_dialog import CustomizeProjectDialog
    from .dashboard_dialog import DashboardDialog
    from .dev_console_dialog import DevConsoleDialog
    from .disk_dialog import DiskUsageDialog
    from .emoji_picker_dialog import EmojiPickerDialog, IconPickerDialog
    from .encrypt_dialog import CopyWorker, EncryptProjectDialog, EncryptWorker
    from .fleet_dialog import FleetDialog
    from .forges_dialog import ForgesDialog
    from .hooks_dialog import HooksDialog
    from .json_config_editor_dialog import JsonConfigEditorDialog
    from .master_password_dialog import MasterPasswordSetupDialog
    from .migrate_dialog import ExportWorker, ImportWorker, MigrateDialog
    from .palette_dialog import PaletteDialog, collect_actions
    from .plugins_dialog import PluginsDialog
    from .profiles_dialog import ProfilesDialog
    from .quick_actions_dialog import QuickActionEditDialog, QuickActionsDialog
    from .shop_dialog import ShopDialog
    from .snapshot_dialog import SnapshotDialog
    from .status_dialog import EditStatusDialog, StatusDialog
    from .sync_dialog import SyncBridge, SyncDialog, ask_source
    from .theme_dialog import CustomThemeDialog, ThemeSettingsDialog
    from .vault_dialog import VaultDialog
    from .vault_unlock_dialog import VaultUnlockDialog, ensure_unlocked, prompt_at_startup


def __getattr__(name: str):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def prewarm(schedule) -> None:
    """Importe les modules restants un par un ; `schedule(fonction)` la lance quand l'interface est au repos."""
    pending = iter(dict.fromkeys(_EXPORTS.values()))

    def step() -> None:
        module = next(pending, None)
        if module is not None:
            importlib.import_module(f".{module}", __name__)
            schedule(step)

    schedule(step)


__all__ = [
    "FleetDialog",
    "PaletteDialog",
    "collect_actions",
    "AIChatDialog",
    "PermissionsDialog",
    "CategoriesDialog",
    "ConfigDialog",
    "CustomizeProjectDialog",
    "DashboardDialog",
    "DiskUsageDialog",
    "ForgesDialog",
    "SyncBridge",
    "SyncDialog",
    "ask_source",
    "EmojiPickerDialog",
    "IconPickerDialog",
    "CopyWorker", "EncryptProjectDialog", "EncryptWorker",
    "HooksDialog",
    "JsonConfigEditorDialog",
    "MasterPasswordSetupDialog",
    "ExportWorker", "ImportWorker", "MigrateDialog",
    "PluginsDialog",
    "ShopDialog",
    "DevConsoleDialog",
    "ProfilesDialog",
    "SnapshotDialog",
    "EditStatusDialog", "StatusDialog",
    "CustomThemeDialog", "ThemeSettingsDialog",
    "QuickActionEditDialog",
    "QuickActionsDialog",
    "VaultDialog",
    "VaultUnlockDialog",
    "ensure_unlocked",
    "prompt_at_startup",
]
