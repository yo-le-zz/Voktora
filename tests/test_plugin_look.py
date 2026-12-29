"""Apparence des plugins et réinstallation après un index périmé."""

from __future__ import annotations

import dataclasses
import hashlib
import json

import pytest
from plugins import look, market, runtime
from PySide6.QtWidgets import QApplication, QGroupBox, QLabel, QVBoxLayout, QWidget


def test_names_lose_underscores_but_dunder_files_stay():
    assert look.pretty("mon_super_plugin") == "mon super plugin"
    assert look.pretty("__init__.py") == "__init__.py"
    assert look.pretty("en snake_case : mon_nom") == "en snake_case : mon nom"
    assert look.accent("a") == look.accent("a") and look.accent("a") in look.ACCENTS


def test_frame_has_a_colored_header_and_polishes_titles():
    QApplication.instance() or QApplication([])
    content = QWidget()
    QVBoxLayout(content).addWidget(QGroupBox("mes_réglages"))
    info = runtime.PluginInfo(name="mon_plugin", version="1.0.0", author="a", path=None, id="mon-plugin")
    box = look.frame(info, "mon_onglet", content)
    assert [label.text() for label in box.findChildren(QLabel)][1] == "mon onglet"
    assert content.findChild(QGroupBox).title() == "mes réglages"
    assert look.accent("mon-plugin") in box.styleSheet()


def entry_for(files: dict[str, bytes], version: str, permissions=("ui",)) -> market.MarketEntry:
    raw = {"id": "demo", "name": "Demo", "version": version, "author": "a", "api": 5, "lang": "python",
           "entry": "main.py", "permissions": list(permissions), "path": "plugins/demo", "tier": "official",
           "files": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
    return market.parse_entry(raw)


def published(version: str) -> dict[str, bytes]:
    meta = {"id": "demo", "name": "Demo", "version": version, "author": "a", "api": 5, "entry": "main.py",
            "permissions": ["ui"], "lang": "python"}
    return {"plugin.json": json.dumps(meta).encode(), "main.py": f"def on_load(api):\n    pass  # {version}\n".encode()}


def test_stale_index_is_refreshed_once(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "plugins_dir", lambda: tmp_path / "plugins")
    old, new = published("1.0.0"), published("1.1.0")
    monkeypatch.setattr(market, "_fetch", lambda url, **_: new[url.split("plugins/demo/")[1].split("?")[0]])
    monkeypatch.setattr(market, "fetch_index", lambda *a, **k: ([entry_for(new, "1.1.0")], False))
    target = market.install(entry_for(old, "1.0.0"), base="https://example.org/m")
    assert b"1.1.0" in (target / "main.py").read_bytes()
    # permissions différentes : rien n'est installé sans un nouvel accord
    changed = dataclasses.replace(entry_for(new, "1.1.0"), permissions=["shell", "ui"])
    monkeypatch.setattr(market, "fetch_index", lambda *a, **k: ([changed], False))
    with pytest.raises(market.MarketError, match="Actualiser"):
        market.install(entry_for(old, "1.0.0"), base="https://example.org/m")
    # toujours faux après relecture : refus
    monkeypatch.setattr(market, "fetch_index", lambda *a, **k: ([entry_for(old, "1.0.0")], False))
    with pytest.raises(market.MarketError, match="Empreinte"):
        market.install(entry_for(old, "1.0.0"), base="https://example.org/m")
