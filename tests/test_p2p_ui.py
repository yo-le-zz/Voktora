"""Interface du partage chiffré : fenêtre, pont vers le thread graphique, signalement des synchronisations incomplètes."""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest
from p2p.identity import Identity
from p2p.store import P2PStore
from PySide6.QtWidgets import QApplication, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_app = QApplication.instance() or QApplication(sys.argv)

from ui_dialogs.p2p_dialog import P2PDialog  # noqa: E402
from ui_main.p2p_bridge import P2PBridge  # noqa: E402


def pump(condition, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        _app.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def bridge(tmp_path):
    b = P2PBridge(None, P2PStore(tmp_path / "data-a"), Identity.generate("Alice"))
    b.service.port_override = None
    yield b
    b.stop()


@pytest.fixture
def two(tmp_path):
    a = P2PBridge(None, P2PStore(tmp_path / "data-a"), Identity.generate("Alice"))
    b = P2PBridge(None, P2PStore(tmp_path / "data-b"), Identity.generate("Bob"))
    for bridge in (a, b):
        bridge.service._port_override = 0
        bridge.service.fast_ping = True
        assert bridge.service.start()
    a.store.add_contact(b.identity.string, "Bob", f"127.0.0.1:{b.service.port}")
    b.store.add_contact(a.identity.string, "Alice", f"127.0.0.1:{a.service.port}")
    yield a, b
    a.stop()
    b.stop()


def test_dialog_shows_identity_and_adds_contacts(bridge, tmp_path):
    other = Identity.generate("Bob")
    dialog = P2PDialog(bridge)
    assert dialog.identity_box.toPlainText() == bridge.identity.string
    assert dialog.add_contact(other.string, "Bob", "127.0.0.1:47830")
    assert dialog.contact_list.count() == 1 and "Bob" in dialog.contact_list.item(0).text()
    assert "non vérifié" in dialog.contact_list.item(0).text() and dialog.contact_list.item(0).text().startswith("○")
    assert not dialog.add_contact(other.string, "Bob 2")                       # doublon
    assert not dialog.add_contact("voktora-id1:nimporte", "X")                 # identité invalide
    assert not dialog.add_contact(bridge.identity.string, "Moi")               # sa propre identité
    assert dialog.contact_list.count() == 1 and dialog.status.text()
    dialog.close()


def test_settings_start_and_stop_listening(bridge):
    dialog = P2PDialog(bridge)
    dialog.listen.setChecked(True)
    dialog.port.setValue(1)                                                    # port privilégié : l'écoute échoue proprement
    bridge.service._port_override = 0
    dialog._apply_settings()
    assert bridge.store.settings()["enabled"] is True
    assert bridge.service.port > 0 or bridge.service.last_error
    dialog.listen.setChecked(False)
    dialog._apply_settings()
    assert "arrêtée" in dialog.status.text() and bridge.service._server is None
    dialog.close()


def test_name_change_is_saved_and_shown_to_contacts(bridge):
    dialog = P2PDialog(bridge)
    dialog.name_edit.setText("Alice Martin")
    dialog._save_name()
    assert bridge.identity.name == "Alice Martin" and bridge.store.settings()["name"] == "Alice Martin"
    assert Identity.load_or_create(bridge.store.dir / "identity.json").name == "Alice Martin"
    dialog.close()


def test_chat_through_the_dialog_and_offline_state(two):
    a, b = two
    dialog = P2PDialog(a)
    dialog.contact_list.setCurrentRow(0)
    assert not dialog.chat_input.isEnabled() and "HORS LIGNE" in dialog.chat_title.text()
    dialog.chat_input.setText("pas envoyé")
    dialog.send_chat()
    assert a.store.chat(a.store.contacts()[0].pub) == []                       # rien n'est mis en attente

    a.service.connect(a.store.contacts()[0])
    assert pump(lambda: b.service.online())
    dialog.refresh()
    dialog._on_contact_selected()
    assert dialog.chat_input.isEnabled() and dialog.contact_list.item(0).text().startswith("●")
    dialog.chat_input.setText("bonjour <b>Bob</b>")
    dialog.send_chat()
    assert pump(lambda: b.store.chat(b.store.contacts()[0].pub))
    text = dialog.chat_view.toPlainText()
    assert "Moi" in text and "bonjour <b>Bob</b>" in text                      # affiché tel quel : pas interprété comme du HTML
    dialog.close()


def test_incoming_message_is_signalled_when_another_contact_is_open(two):
    a, b = two
    dialog = P2PDialog(a)
    a.service.connect(a.store.contacts()[0])
    assert pump(lambda: b.service.online())
    b.service.session(b.store.contacts()[0].pub).send_chat("coucou")
    assert pump(lambda: "Nouveau message de Bob" in dialog.status.text())
    dialog.close()


def test_incomplete_share_is_shown_in_red_with_a_hint(two, tmp_path):
    a, _b = two
    contact = a.store.contacts()[0]
    share = a.store.add_share(contact.pub, str(tmp_path / "p"), "Gros projet")
    a.store.update_share(share.id, status="incomplete")
    dialog = P2PDialog(a)
    text = dialog.share_list.item(0).text()
    assert "INCOMPLÈTE" in text and "Gros projet" in text and "restaurez" in dialog.share_hint.text()        # sans emoji : icons les retire
    dialog.close()


def test_blocking_questions_are_answered_in_the_gui_thread(two, monkeypatch):
    a, _b = two
    monkeypatch.setattr(a, "_dialog_sync_request", lambda share, contact: threading.current_thread() is threading.main_thread())
    monkeypatch.setattr(a, "_dialog_conflict", lambda share, conflict: "keep_both")
    answers = {}

    def ask():
        answers["sync"] = a._ask_gui("sync_request", (object(), object()), False)
        answers["conflict"] = a._ask_gui("conflict", (object(), object()), "skip")

    thread = threading.Thread(target=ask)
    thread.start()
    assert pump(lambda: not thread.is_alive())
    assert answers == {"sync": True, "conflict": "keep_both"}


def test_a_failing_dialog_means_refusal_not_consent(two, monkeypatch):
    a, _b = two
    monkeypatch.setattr(a, "_dialog_confirm", lambda share, plan: 1 / 0)
    out = {}
    thread = threading.Thread(target=lambda: out.setdefault("v", a._ask_gui("confirm", (object(), object()), False)))
    thread.start()
    assert pump(lambda: not thread.is_alive())
    assert out["v"] is False


def test_after_closing_the_bridge_questions_are_refused_immediately(two):
    a, _b = two
    a.stop()
    assert a._ask_gui("offer", (None, "x"), None) is None


def test_main_window_warns_about_incomplete_syncs_and_has_the_menu(tmp_path, isolated_data_dir, monkeypatch):
    import core
    from ui_main import MainWindow
    core.set_storage_config(str(tmp_path / "P"))
    store = P2PStore()
    contact = store.add_contact(Identity.generate("Bob").string, "Bob")
    share = store.add_share(contact.pub, str(tmp_path / "proj"), "Projet cassé")
    store.update_share(share.id, status="incomplete")
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2] if len(a) > 2 else k))
    window = MainWindow()
    logs = []
    monkeypatch.setattr(window, "_log", logs.append)
    window._start_p2p()
    assert any("INCOMPLÈTE" in line and "Projet cassé" in line for line in logs)
    assert pump(lambda: warned, 3.0)
    from PySide6.QtGui import QAction
    assert any("Partage chiffré" in a.text() for a in window.findChildren(QAction))
    window.close()


def test_plain_windows_do_not_start_the_p2p_layer(tmp_path, isolated_data_dir):
    """Dans les tests (et tout contexte sans application réelle), ouvrir une fenêtre ne crée ni identité ni écoute réseau."""
    import core
    from ui_main import MainWindow
    core.set_storage_config(str(tmp_path / "P"))
    window = MainWindow()
    pump(lambda: False, 0.8)                                   # laisse passer les minuteries de démarrage
    assert getattr(window, "_p2p", None) is None
    assert not (core.get_data_dir() / "p2p" / "identity.json").exists()
    window.close()
