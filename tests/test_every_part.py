"""Filets larges : imports internes (même cachés dans une fonction), fenêtres, liens de la documentation, logo."""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
from pathlib import Path

import pytest
import ui_dialogs
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QDialog

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "voktora"


def local_imports():
    """(fichier, module, nom) pour chaque « from module_de_voktora import nom », où qu'il soit écrit."""
    for path in sorted(SOURCES.rglob("*.py")):
        if "engines" in path.parts or "__pycache__" in path.parts:
            continue
        package = path.relative_to(SOURCES).parts[:-1]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            parts = list(package[:len(package) - node.level + 1]) if node.level else []
            parts += node.module.split(".") if node.module else []
            if parts and ((SOURCES / parts[0]).is_dir() or (SOURCES / f"{parts[0]}.py").is_file()):
                for alias in node.names:
                    if alias.name != "*":
                        yield path.relative_to(ROOT).as_posix(), ".".join(parts), alias.name


def test_every_internal_import_exists():
    QApplication.instance() or QApplication([])
    broken = []
    for where, module_name, name in local_imports():
        module = importlib.import_module(module_name)
        if not hasattr(module, name):
            try:
                importlib.import_module(f"{module_name}.{name}")
            except ImportError:
                broken.append(f"{where} : from {module_name} import {name}")
    assert not broken, "\n".join(broken)


def dialog_classes():
    for info in pkgutil.iter_modules(ui_dialogs.__path__):
        module = importlib.import_module(f"ui_dialogs.{info.name}")
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, QDialog) and cls.__module__ == module.__name__:
                required = [p for p in list(inspect.signature(cls.__init__).parameters.values())[1:]
                            if p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
                if not required:
                    yield pytest.param(cls, id=f"{info.name}.{name}")


@pytest.mark.parametrize("cls", list(dialog_classes()))
def test_every_dialog_without_arguments_opens(cls):
    app = QApplication.instance() or QApplication([])
    dialog = cls()
    dialog.show()
    app.processEvents()
    assert not dialog.grab().isNull()
    dialog.close()
    dialog.deleteLater()


def test_documentation_links_point_to_existing_files():
    broken = []
    for page in [ROOT / "README.md", *sorted((ROOT / "doc").glob("*.md"))]:
        for target in re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", page.read_text(encoding="utf-8")):
            if not (page.parent / target).exists():
                broken.append(f"{page.name} → {target}")
    assert not broken, "\n".join(broken)


def test_every_marketplace_plugin_has_a_readme():
    missing = [d.name for d in (ROOT / "marketplace" / "plugins").iterdir()
               if d.is_dir() and d.name != "__pycache__" and not (d / "README.md").is_file()]
    assert not missing


@pytest.mark.parametrize("width,height", [(200, 300), (300, 200), (16, 16), (1000, 1000)])
def test_project_logo_fits_its_box_and_keeps_proportions(tmp_path, width, height):
    from ui_project_panel import ProjectPanel
    app = QApplication.instance() or QApplication([])
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(tmp_path / "logo.png"))
    panel = ProjectPanel()
    panel.resize(1000, 600)
    panel.show()
    panel._render_icon("", str(tmp_path / "logo.png"), "#000000", "p")
    app.processEvents()
    box, pixmap = panel._icon_lbl, panel._icon_lbl.pixmap()
    size = pixmap.deviceIndependentSize()
    assert size.width() <= box.contentsRect().width() and size.height() <= box.contentsRect().height()
    assert size.width() / size.height() == pytest.approx(width / height, rel=0.05)
    panel.close()
