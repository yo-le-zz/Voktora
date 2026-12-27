"""
Voktora — ui_hub
Écran des projets en Qt Quick (qml/Hub.qml). `HubBrowser` remplace l'affichage de `ProjectBrowser` en gardant ses
signaux, ses menus et ses actions de plugins ; l'interface classique reste disponible (réglage `ui_mode`).
"""

from __future__ import annotations

import hashlib
import math
import os
import time
from pathlib import Path

import core
import icons
from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, QObject, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QCursor
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtQuickWidgets import QQuickWidget
from ui_project_view import ProjectBrowser, _visible_groups

QML_FILE = Path(__file__).with_name("qml") / "Hub.qml"
_FIELDS = ("path", "name", "where", "initial", "tint", "badge", "group", "picked", "missing", "language", "stamp", "weight", "gx", "gy", "gz", "px", "py", "gkey", "icon", "best")
_TINTS = ("#7aa2f7", "#73b59a", "#c99a6b", "#a995c9", "#6fb3b8", "#c98585")


_SKIPPED = {".git", "node_modules", "target", ".venv", "venv", "__pycache__", "dist", "build"}


def _weigh(path: str, limit: int = 400) -> int:
    """Nombre de fichiers du projet, plafonné : une estimation rapide suffit pour la hauteur d'un bâtiment."""
    count, stack = 0, [path]
    while stack and count < limit:
        try:
            with os.scandir(stack.pop()) as entries:
                for item in entries:
                    if item.is_dir(follow_symlinks=False):
                        if item.name not in _SKIPPED:
                            stack.append(item.path)
                    else:
                        count += 1
                    if count >= limit:
                        break
        except OSError:
            continue
    return count


def _place(rows: list[dict], desk: dict) -> None:
    """Positions stables : un amas d'étoiles par langage ; fenêtres du bureau en cascade si jamais déplacées."""
    languages = sorted({r["language"] for r in rows})
    for i, row in enumerate(rows):
        seed = hashlib.sha256(row["path"].encode()).digest()
        angle = 2 * math.pi * languages.index(row["language"]) / max(1, len(languages))
        spread = 0 if len(languages) == 1 else 260
        row["gx"] = math.cos(angle) * spread + (seed[0] - 128) * 1.3
        row["gy"] = (seed[1] - 128) * 1.1
        row["gz"] = math.sin(angle) * spread + (seed[2] - 128) * 1.3
        row["px"], row["py"] = desk.get(row["path"], [(i % 4) * 250 + (i // 4) * 14, (i // 4) * 130])


class _Icons(QQuickImageProvider):
    """`image://vk/<identifiant ou emoji>|<rrggbb>` : les icônes du logiciel (et de ses packs) dans la scène QML."""

    def __init__(self):
        super().__init__(QQuickImageProvider.Pixmap)

    def requestPixmap(self, ident, size, requested):
        value, _, color = QUrl.fromPercentEncoding(ident.encode()).rpartition("|")
        side = max(requested.width(), requested.height(), 64)
        tint = QColor("#" + color)
        pixmap = icons.pixmap(value, side, tint.name() if tint.isValid() else None)
        if pixmap.isNull():
            pixmap = icons.pixmap("mdi:folder", side)
        size.setWidth(pixmap.width())
        size.setHeight(pixmap.height())
        return pixmap


def _icon_url(entry: dict, tint: str) -> str:
    """Logo du projet s'il en a un, sinon son icône, sinon un dossier : jamais de case vide."""
    logo = entry.get("icon_path", "")
    if logo and Path(logo).is_file():
        return QUrl.fromLocalFile(logo).toString()
    value = entry.get("emoji", "")
    value = value if icons.resolve_id(value) else "mdi:folder"
    return "image://vk/" + bytes(QUrl.toPercentEncoding(f"{value}|{tint.lstrip('#')}")).decode()


def _score(name: str, needle: str) -> int:
    name = name.lower()
    return 3 if name == needle else 2 if name.startswith(needle) else 1 if needle in name else 0


class ProjectModel(QAbstractListModel):
    """Lignes affichées, dans l'ordre voulu. La vue ne crée que les éléments visibles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []

    def rowCount(self, parent=QModelIndex()) -> int:       # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def roleNames(self) -> dict:
        return {Qt.UserRole + i: name.encode() for i, name in enumerate(_FIELDS)}

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not Qt.UserRole <= role < Qt.UserRole + len(_FIELDS):
            return None
        return self.rows[index.row()][_FIELDS[role - Qt.UserRole]]

    def reset(self, rows: list[dict]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def set_picked(self, picked: set[str]) -> None:
        for i, row in enumerate(self.rows):
            if row["picked"] != (row["path"] in picked):
                row["picked"] = not row["picked"]
                self.dataChanged.emit(self.index(i), self.index(i))


class HubController(QObject):
    """État de l'écran (recherche, tri, sélection), exposé à QML sous le nom « hub »."""

    changed = Signal()
    activated = Signal(str)
    menu_requested = Signal(list)
    create_requested = Signal()
    skins_requested = Signal()
    import_requested = Signal()
    clone_requested = Signal()
    view_changed = Signal()
    drop_requested = Signal(str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = ProjectModel(self)
        self.entries: list[dict] = []
        self.picked: set[str] = set()
        self._search, self._selecting, self._cards = "", False, True
        self.sort_key, self.group_key = core.DEFAULT_SORT, core.DEFAULT_GROUP
        self._colors: dict[str, str] = {}
        self._layout = "grid"
        self._weights: dict[str, int] = {}
        self._radius = 10
        self._collapsed: set[str] = set()
        self._spotlight, self._best = False, -1
        self.refresh_colors()

    # ── données ──────────────────────────────────────────────────────────────
    def set_entries(self, entries: list[dict]) -> None:
        self.entries = list(entries)
        self.picked &= {e["path"] for e in self.entries}
        self.rebuild()

    def rebuild(self) -> None:
        needle = self._search.strip().lower()
        found = [e for e in self.entries if not needle or core.entry_matches(e, needle)]
        groups, ordered = _visible_groups(found, self.group_key, self.sort_key, True)
        pairs = ([(e, "", None) for e in ordered] if groups is None
                 else [(e, g.label, g.key) for g in groups for e in g.entries])
        rows = [{**self._row(e, label), "gkey": key or ""} for e, label, key in pairs]
        if self._layout in ("timeline", "city"):           # ces dispositions imposent leur ordre
            rows.sort(key=(lambda r: -r["stamp"]) if self._layout == "timeline"
                      else (lambda r: (r["language"].lower(), r["name"].lower())))
        config = core.get_app_config()
        _place(rows, config.get("desk_positions", {}))
        for row in rows:
            moved = config.get("galaxy_positions", {}).get(row["path"])
            if moved:
                row["gx"], row["gy"], row["gz"] = moved
        best = max(range(len(rows)), key=lambda i: _score(rows[i]["name"], needle), default=-1) if needle else -1
        if best >= 0:
            rows[best]["best"] = True
        self._best = best
        self.model.reset(rows)
        self.changed.emit()

    def _row(self, entry: dict, group: str) -> dict:
        path = entry["path"]
        name = entry.get("name") or Path(path).name
        status_id = entry.get("status", "")
        status = core.get_project_status_by_id(status_id) if status_id != core.DEFAULT_PROJECT_STATUS else None
        badge = "  ·  ".join(s for s in (entry.get("language", ""), status.name if status else "") if s)
        try:
            stamp = Path(path).stat().st_mtime
        except OSError:
            stamp = 0.0
        if self._layout == "city" and path not in self._weights:
            self._weights[path] = _weigh(path)
        tint = entry.get("color") or _TINTS[sum(name.encode()) % len(_TINTS)]
        return {"icon": _icon_url(entry, tint), "best": False, "language": entry.get("language", ""), "stamp": stamp, "weight": self._weights.get(path, 0),
                "gx": 0.0, "gy": 0.0, "gz": 0.0, "px": 0, "py": 0,
                "path": path, "name": name, "where": str(Path(path).parent),
                "initial": entry.get("emoji") or name[:1].upper(),
                "tint": tint,
                "badge": badge, "group": group, "picked": path in self.picked, "missing": not Path(path).is_dir()}

    def refresh_colors(self) -> None:
        import theme_manager
        name = core.get_app_config().get("theme", theme_manager.DEFAULT_THEME)
        try:
            colors = theme_manager.load_theme(name)["colors"]
        except (KeyError, ValueError):
            colors = theme_manager.load_theme(theme_manager.DEFAULT_THEME)["colors"]
        import skins
        skin = skins.current()
        self._colors = {**colors, **skin["colors"]}
        self._radius = skins.radius()
        self._spotlight = skin["spotlight"]
        if skin["layout"] != self._layout:
            self._layout = skin["layout"]
            self.rebuild()
        self.changed.emit()

    def restore(self, cards: bool, group_by: str, sort: str) -> None:
        """Réaffiche l'état mémorisé, sans le réenregistrer."""
        self._cards = cards
        self.group_key = group_by if group_by in dict(core.GROUP_OPTIONS) else core.DEFAULT_GROUP
        self.sort_key = sort if sort in dict(core.SORT_OPTIONS) else core.DEFAULT_SORT
        self.rebuild()

    # ── propriétés QML ───────────────────────────────────────────────────────
    spotlight = Property(bool, lambda self: self._spotlight and self._best >= 0, notify=changed)
    bestIndex = Property(int, lambda self: self._best, notify=changed)
    prefs = Property("QVariantMap", lambda self: self._prefs(), notify=changed)
    radius = Property(int, lambda self: self._radius, notify=changed)
    collapsed = Property("QStringList", lambda self: sorted(self._collapsed), notify=changed)
    layout = Property(str, lambda self: self._layout, notify=changed)
    colors = Property("QVariantMap", lambda self: self._colors, notify=changed)
    count = Property(int, lambda self: self.model.rowCount(), notify=changed)
    selectedCount = Property(int, lambda self: len(self.picked), notify=changed)
    sortLabels = Property("QStringList", lambda self: [label for _, label in core.SORT_OPTIONS], constant=True)
    groupLabels = Property("QStringList", lambda self: [label for _, label in core.GROUP_OPTIONS], constant=True)

    def _set_search(self, text: str) -> None:
        if text != self._search:
            self._search = text
            self.rebuild()

    def _set_selecting(self, value: bool) -> None:
        self._selecting = value
        if not value:
            self.picked.clear()
            self.model.set_picked(self.picked)
        self.changed.emit()

    def _set_cards(self, value: bool) -> None:
        self._cards = value
        self.changed.emit()
        self.view_changed.emit()

    def _set_sort(self, index: int) -> None:
        self.sort_key = core.SORT_OPTIONS[index][0]
        self.rebuild()
        self.view_changed.emit()

    def _set_group(self, index: int) -> None:
        self.group_key = core.GROUP_OPTIONS[index][0]
        self.rebuild()
        self.view_changed.emit()

    search = Property(str, lambda self: self._search, _set_search, notify=changed)
    selecting = Property(bool, lambda self: self._selecting, _set_selecting, notify=changed)
    cards = Property(bool, lambda self: self._cards, _set_cards, notify=changed)
    sortIndex = Property(int, lambda self: [k for k, _ in core.SORT_OPTIONS].index(self.sort_key),
                         _set_sort, notify=changed)
    groupIndex = Property(int, lambda self: [k for k, _ in core.GROUP_OPTIONS].index(self.group_key),
                          _set_group, notify=changed)

    # ── actions ──────────────────────────────────────────────────────────────
    @Slot(str)
    def activate(self, path: str) -> None:
        """Clic sur un projet : sélectionne en mode sélection, ouvre sinon (même s'il était déjà ouvert)."""
        if self._selecting:
            self.toggle(path)
        else:
            self.activated.emit(path)

    @Slot(str)
    def toggle(self, path: str) -> None:
        self._selecting = True
        self.picked ^= {path}
        self.model.set_picked(self.picked)
        self.changed.emit()

    @Slot()
    def create(self) -> None:
        self.create_requested.emit()

    @Slot()
    def importProject(self) -> None:
        self.import_requested.emit()

    @Slot()
    def openSkins(self) -> None:
        self.skins_requested.emit()

    @Slot()
    def clone(self) -> None:
        self.clone_requested.emit()

    @Slot()
    def selectAll(self) -> None:
        self.picked = {row["path"] for row in self.model.rows}
        self.model.set_picked(self.picked)
        self.changed.emit()

    @Slot(str, int, int)
    def click(self, path: str, button: int, modifiers: int) -> None:
        """Clic commun à toutes les dispositions."""
        if button == Qt.RightButton.value:
            self.menu(path)
        elif modifiers & Qt.ControlModifier.value:
            self.toggle(path)
        else:
            self.activate(path)

    @Slot(str, int, int)
    def move(self, path: str, x: int, y: int) -> None:
        """Mémorise la place d'une fenêtre du bureau flottant."""
        config = core.get_app_config()
        positions = dict(config.get("desk_positions", {}))
        positions[path] = [max(0, x), max(0, y)]
        core.set_app_config({**config, "desk_positions": positions})
        for row in self.model.rows:
            if row["path"] == path:
                row["px"], row["py"] = positions[path]

    @Slot()
    def arrange(self) -> None:
        core.set_app_config({**core.get_app_config(), "desk_positions": {}})
        self.rebuild()

    def _prefs(self) -> dict:
        """Réglages de la Galaxie : côté de la fiche et densité du fond étoilé."""
        saved = core.get_app_config().get("galaxy", {})
        return {"panel": saved.get("panel") if saved.get("panel") in ("left", "right", "hidden") else "left",
                "stars": saved.get("stars") if saved.get("stars") in (0, 80, 300, 1200) else 300}

    @Slot(str, "QVariant")
    def setPref(self, key: str, value) -> None:
        if key in ("panel", "stars"):
            config = core.get_app_config()
            core.set_app_config({**config, "galaxy": {**config.get("galaxy", {}), key: value}})
            self.changed.emit()

    @Slot(str, float, float, float)
    def moveStar(self, path: str, dx: float, dy: float, dz: float) -> None:
        """Déplace une étoile (et toute la sélection si elle en fait partie), en mode sélection seulement."""
        if not self._selecting:
            return
        targets = self.picked if path in self.picked else {path}
        config = core.get_app_config()
        positions = dict(config.get("galaxy_positions", {}))
        for i, row in enumerate(self.model.rows):
            if row["path"] in targets:
                row["gx"], row["gy"], row["gz"] = row["gx"] + dx, row["gy"] + dy, row["gz"] + dz
                positions[row["path"]] = [row["gx"], row["gy"], row["gz"]]
                self.model.dataChanged.emit(self.model.index(i), self.model.index(i))
        core.set_app_config({**config, "galaxy_positions": positions})

    @Slot()
    def resetStars(self) -> None:
        core.set_app_config({**core.get_app_config(), "galaxy_positions": {}})
        self.rebuild()

    @Slot(str, result="QVariantMap")
    def details(self, path: str) -> dict:
        """Fiche d'un projet pour le panneau d'informations."""
        row = next((r for r in self.model.rows if r["path"] == path), None)
        if row is None:
            return {}
        if path not in self._weights:
            self._weights[path] = _weigh(path)
        modified = time.strftime("%d/%m/%Y", time.localtime(row["stamp"])) if row["stamp"] else "—"
        count = self._weights[path]
        return {"path": path, "name": row["name"], "icon": row["icon"], "badge": row["badge"] or "—",
                "modified": modified, "files": "400 ou plus" if count >= 400 else str(count), "missing": row["missing"]}

    @Slot(str)
    def collapse(self, label: str) -> None:
        self._collapsed ^= {label}
        self.changed.emit()

    @Slot(str, str)
    def drop(self, path: str, group_key: str) -> None:
        """Projet lâché sur un autre groupe (catégorie ou statut)."""
        source = next((r["gkey"] for r in self.model.rows if r["path"] == path), None)
        if source is not None and source != group_key and self.group_key in ("category", "status"):
            self.drop_requested.emit(path, self.group_key, group_key)

    @Slot(str)
    def menu(self, path: str) -> None:
        """Menu des actions : la sélection, ou le projet cliqué s'il n'en fait pas partie."""
        if path and path not in self.picked:
            paths = [path]
        else:
            paths = [row["path"] for row in self.model.rows if row["path"] in self.picked]
        if paths:
            self.menu_requested.emit(paths)


class _SearchProxy:
    """Ce que la fenêtre principale attend du champ de recherche (Ctrl+F, effacer)."""

    def __init__(self, browser: HubBrowser):
        self._browser = browser

    def setFocus(self) -> None:
        self._browser.view.setFocus()
        if root := self._browser.view.rootObject():
            root.focusSearch()

    def selectAll(self) -> None:
        pass                                              # fait par focusSearch

    def clear(self) -> None:
        self._browser.hub.search = ""

    def text(self) -> str:
        return self._browser.hub.search


class HubBrowser(ProjectBrowser):
    """Même contrat que `ProjectBrowser`, affichage Qt Quick."""

    skins_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        classic = [self.layout().itemAt(i) for i in range(self.layout().count())]
        for item in classic:                               # les contrôles classiques restent, masqués
            self._hide(item)
        self.view = QQuickWidget(self)
        self.hub = HubController(self.view)        # détruit après la scène QML qui le lit
        self.hub.activated.connect(self.project_selected)
        self.hub.menu_requested.connect(lambda paths: self._show_category_menu(paths, QCursor.pos()))
        self.hub.create_requested.connect(self.create_requested)
        self.hub.import_requested.connect(self.import_requested)
        self.hub.clone_requested.connect(self.clone_requested)
        self.hub.view_changed.connect(self._store_view_state)
        self.hub.skins_requested.connect(self.skins_requested)
        self.hub.drop_requested.connect(self._on_drop)
        self.view.setResizeMode(QQuickWidget.SizeRootObjectToView)
        self.view.engine().addImageProvider("vk", _Icons())
        self.view.rootContext().setContextProperty("hub", self.hub)
        self.view.rootContext().setContextProperty("projects", self.hub.model)
        self.view.setSource(QUrl.fromLocalFile(str(QML_FILE)))
        self.layout().addWidget(self.view, 1)
        self._search_proxy = _SearchProxy(self)

    def _hide(self, item) -> None:
        if item.widget():
            item.widget().hide()
        elif item.layout():
            for i in range(item.layout().count()):
                self._hide(item.layout().itemAt(i))

    # ── contrat de ProjectBrowser ────────────────────────────────────────────
    def populate(self, entries: list[dict]) -> None:
        self._entries = list(entries)
        self.hub.refresh_colors()
        self.hub.set_entries(entries)

    def set_view_state(self, mode: str, group_by: str, sort: str) -> None:
        self.hub.restore(mode != self._MODE_LIST, group_by, sort)

    def _on_drop(self, path: str, group_by: str, key: str) -> None:
        if group_by == "category":
            self.assign_category([path], key or None)
        elif key:
            core.update_project(path, status=key)
            self.projects_modified.emit()

    def _store_view_state(self) -> None:
        mode = self._MODE_GRID if self.hub.cards else self._MODE_LIST
        self._group_by, self._sort = self.hub.group_key, self.hub.sort_key
        self.view_state_changed.emit(mode, self._group_by, self._sort)

    def select(self, path: str) -> None:
        """Rien à surligner : un clic ouvre toujours, la sélection multiple est explicite."""

    def filter(self, text: str) -> None:
        self.hub.search = text

    def get_search_widget(self):
        return self._search_proxy
