"""Recherche avec index persistant : résultats identiques à une recherche complète, index tenu à jour et résistant."""

from __future__ import annotations

import os
import time

import fleet
import pytest
from core import native

pytestmark = pytest.mark.skipif(not native.index_available(), reason="extension Rust absente")

SKIP = {"node_modules", ".git"}
MAX = 2 * 1024 * 1024


def _tree(root):
    (root / "src").mkdir(parents=True)
    (root / "node_modules").mkdir()
    (root / "README.md").write_text("Bonjour le MONDE\nSecond texte\n", encoding="utf-8")
    (root / "src" / "main.py").write_text("def main():\n    print('Needle ici')\n", encoding="utf-8")
    (root / "src" / "Needle.txt").write_text("rien\n", encoding="utf-8")
    (root / "src" / "été.txt").write_text("Éléphant et café\n", encoding="utf-8")
    (root / "binaire.dat").write_bytes(b"needle\0\1\2")
    (root / "node_modules" / "n.js").write_text("needle", encoding="utf-8")
    return root


def _both(root, query, content=True, limit=500):
    indexed = native.index_search(root, query, SKIP, limit, content, MAX)
    scanned = native.search_tree(root, query, SKIP, limit, content, MAX)
    return sorted(indexed), sorted(scanned)


@pytest.mark.parametrize("query", ["needle", "monde", "éléphant", "café", "ne", "e", "introuvable-xyz", "print('needle"])
@pytest.mark.parametrize("content", [True, False])
def test_same_results_as_full_scan(isolated_data_dir, tmp_path, query, content):
    root = _tree(tmp_path / "projet")
    indexed, scanned = _both(root, query, content)
    assert indexed == scanned
    again_indexed, _ = _both(root, query, content)                 # 2e appel : index rechargé depuis le disque
    assert again_indexed == scanned


def test_index_is_written_privately_and_reused(isolated_data_dir, tmp_path):
    root = _tree(tmp_path / "projet")
    native.index_search(root, "needle", SKIP, 10, True, MAX)
    index_dir = isolated_data_dir / "cache" / "index" if (isolated_data_dir / "cache").exists() else None
    files = list((index_dir or isolated_data_dir).rglob("*.vkidx"))
    assert len(files) == 1
    if os.name == "posix":
        assert files[0].parent.stat().st_mode & 0o077 == 0


def test_edits_additions_and_deletions_are_seen(isolated_data_dir, tmp_path):
    root = _tree(tmp_path / "projet")
    native.index_search(root, "needle", SKIP, 10, True, MAX)
    time.sleep(2.1)                                                # les dates deviennent « de confiance »
    native.index_search(root, "needle", SKIP, 10, True, MAX)
    (root / "README.md").write_text("tout autre texte zébulon\n", encoding="utf-8")
    (root / "nouveau.txt").write_text("zébulon aussi\n", encoding="utf-8")
    (root / "src" / "Needle.txt").unlink()
    indexed, scanned = _both(root, "zébulon")
    assert indexed == scanned and len(indexed) == 2
    assert _both(root, "needle.txt", False)[0] == []


def test_corrupted_index_is_rebuilt(isolated_data_dir, tmp_path):
    root = _tree(tmp_path / "projet")
    native.index_search(root, "needle", SKIP, 10, True, MAX)
    for file in isolated_data_dir.rglob("*.vkidx"):
        file.write_bytes(b"VKIDX\x01 pas un index")
    indexed, scanned = _both(root, "needle")
    assert indexed == scanned and indexed


def test_cancel_and_limit(isolated_data_dir, tmp_path):
    root = _tree(tmp_path / "projet")
    assert native.index_search(root, "needle", SKIP, 10, True, MAX, cancel=lambda: True) == []
    assert len(native.index_search(root, "e", SKIP, 2, True, MAX)) == 2


def test_fleet_search_uses_the_index_for_content_only(isolated_data_dir, tmp_path, monkeypatch):
    root = _tree(tmp_path / "projet")
    calls = []
    real = native.index_search
    monkeypatch.setattr(native, "index_search", lambda *a, **k: calls.append(1) or real(*a, **k))
    deep = fleet._name_search("p", root, "needle", 50, None, content=True, query="needle")
    names = fleet._name_search("p", root, "needle", 50, None, names_only=True, query="needle")
    assert len(calls) == 1
    assert any(h.kind == "contenu" for h in deep) and all(h.kind == "fichier" for h in names)


def test_falls_back_without_the_extension(isolated_data_dir, tmp_path, monkeypatch):
    root = _tree(tmp_path / "projet")
    monkeypatch.setattr(native, "_native", None)
    assert native.index_search(root, "needle", SKIP, 10, True, MAX) is None
    assert fleet._name_search("p", root, "needle", 50, None, content=True, query="needle")


def test_first_search_does_not_wait_for_the_index(isolated_data_dir, tmp_path):
    root = _tree(tmp_path / "projet")
    assert not native.index_ready(root)
    # sans attente : pas d'index → None (l'appelant fait un balayage complet) et la construction démarre en arrière-plan
    assert native.index_search(root, "needle", SKIP, 10, True, MAX, wait_for_build=False) is None
    deadline = time.monotonic() + 15
    while not native.index_ready(root) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert native.index_ready(root)
    while native._building and time.monotonic() < deadline:        # attendre la fin de l'écriture
        time.sleep(0.02)
    time.sleep(2.2)                                                # les dates des fichiers deviennent « de confiance »
    native.index_search(root, "needle", SKIP, 10, True, MAX)
    indexed = native.index_search(root, "needle", SKIP, 10, True, MAX, wait_for_build=False)
    assert indexed is not None and sorted(indexed) == sorted(native.search_tree(root, "needle", SKIP, 10, True, MAX))
