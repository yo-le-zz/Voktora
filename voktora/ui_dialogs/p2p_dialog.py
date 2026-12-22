"""
Voktora — ui_dialogs.p2p_dialog
Partage chiffré entre utilisateurs : identité, contacts, projets partagés, discussion.
"""

from __future__ import annotations

import time

import core
from p2p import projectsync as ps
from p2p.identity import Identity, IdentityError, safety_number
from p2p.session import SessionError
from p2p.store import STRATEGIES, STRATEGY_LABELS, Contact, Share
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

STATUS_LABELS = {"new": "pas encore synchronisé", "synced": "à jour", "differences": "à jour (différences gardées)",
                 "incomplete": "⚠ INCOMPLÈTE — à reprendre ou restaurer", "rolled_back": "restauré (retour arrière)",
                 "error": "erreur"}
MODE_LABELS = {"manual": "Sur demande", "auto": "Automatique"}


class AddContactDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ajouter un contact")
        self.setMinimumWidth(520)
        form = QFormLayout(self)
        self.identity = QPlainTextEdit()
        self.identity.setPlaceholderText("Collez ici l'identité reçue (voktora-id1:…)")
        self.identity.setFixedHeight(70)
        self.label = QLineEdit()
        self.label.setPlaceholderText("Nom pour vous repérer")
        self.address = QLineEdit()
        self.address.setPlaceholderText("hôte:port — ex. 192.168.1.20:47830 ou nom Tailscale (facultatif)")
        self.error = QLabel("")
        self.error.setStyleSheet("color: #f38ba8;")
        form.addRow("Identité :", self.identity)
        form.addRow("Nom :", self.label)
        form.addRow("Adresse :", self.address)
        form.addRow(self.error)
        row = QHBoxLayout()
        ok, cancel = QPushButton("Ajouter"), QPushButton("Annuler")
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        row.addStretch()
        row.addWidget(cancel)
        row.addWidget(ok)
        form.addRow(row)

    def values(self) -> tuple[str, str, str]:
        return self.identity.toPlainText().strip(), self.label.text().strip(), self.address.text().strip()


class P2PDialog(QDialog):
    def __init__(self, bridge, parent=None):
        super().__init__(parent)
        self.bridge, self.store, self.service = bridge, bridge.store, bridge.service
        self.setWindowTitle("Voktora — Partage chiffré entre utilisateurs")
        self.resize(820, 600)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs.addTab(self._build_identity(), "Mon identité")
        self.tabs.addTab(self._build_contacts(), "Contacts")
        self.tabs.addTab(self._build_shares(), "Projets partagés")
        self.tabs.addTab(self._build_chat(), "Discussion")
        for signal in (bridge.sessions_changed,):
            signal.connect(self.refresh)
        bridge.chat_received.connect(self._on_chat)
        bridge.sync_progress.connect(lambda _id, text: self.status.setText(text))
        bridge.sync_finished.connect(self._on_sync_finished)
        bridge.notice.connect(self.status.setText)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(3000)
        self.refresh()

    # ── onglet identité ──────────────────────────────────────────────────────
    def _build_identity(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        settings = self.store.settings()
        self.name_edit = QLineEdit(self.bridge.identity.name)
        save_name = QPushButton("Enregistrer le nom")
        save_name.clicked.connect(self._save_name)
        row = QHBoxLayout()
        row.addWidget(self.name_edit)
        row.addWidget(save_name)
        form.addRow("Votre nom (vu par vos contacts) :", row)
        self.identity_box = QPlainTextEdit(self.bridge.identity.string)
        self.identity_box.setReadOnly(True)
        self.identity_box.setFixedHeight(70)
        copy = QPushButton("Copier mon identité")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.bridge.identity.string))
        form.addRow("Votre identité à donner :", self.identity_box)
        form.addRow("", copy)
        note = QLabel("Donnez cette identité (par message, mail, en main propre…) aux personnes avec qui vous voulez partager, "
                      "et ajoutez la leur dans « Contacts ». Puis comparez le NOMBRE DE SÉCURITÉ (onglet Contacts → Vérifier) "
                      "de vive voix : c'est ce qui prouve que personne ne s'est glissé entre vous.")
        note.setWordWrap(True)
        form.addRow(note)
        self.listen = QCheckBox("Accepter les connexions de mes contacts (écoute réseau)")
        self.listen.setChecked(settings["enabled"])
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(settings["port"])
        self.public = QCheckBox("Autoriser aussi les adresses publiques (Internet) — non recommandé sans pare-feu ni VPN")
        self.public.setChecked(settings["allow_public"])
        apply = QPushButton("Appliquer")
        apply.clicked.connect(self._apply_settings)
        form.addRow(self.listen)
        form.addRow("Port d'écoute :", self.port)
        form.addRow(self.public)
        form.addRow("", apply)
        return page

    def _save_name(self) -> None:
        name = self.name_edit.text().strip()[:64]
        if name:
            self.bridge.identity.name = name
            self.bridge.identity.save(self.store.dir / "identity.json")
            self.store.set_settings(name=name)

    def _apply_settings(self) -> None:
        self.store.set_settings(enabled=self.listen.isChecked(), port=self.port.value(), allow_public=self.public.isChecked())
        if self.listen.isChecked():
            ok = self.bridge.restart()
            self.status.setText(f"En écoute sur le port {self.service.port}." if ok else self.service.last_error)
        else:
            self.service.stop()
            self.status.setText("Écoute arrêtée : plus personne ne peut se connecter à vous.")

    # ── onglet contacts ──────────────────────────────────────────────────────
    def _build_contacts(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.contact_list = QListWidget()
        self.contact_list.currentItemChanged.connect(lambda *_: self._on_contact_selected())
        layout.addWidget(self.contact_list, 1)
        row = QHBoxLayout()
        for label, slot in (("Ajouter…", self._add_contact_dialog), ("Se connecter", self._connect),
                            ("Vérifier (nombre de sécurité)…", self._verify), ("Adresse…", self._edit_address),
                            ("Supprimer", self._remove_contact)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        return page

    def selected_contact(self) -> Contact | None:
        item = self.contact_list.currentItem()
        return self.store.contact(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _add_contact_dialog(self) -> None:
        dialog = AddContactDialog(self)
        while dialog.exec():
            identity, label, address = dialog.values()
            if self.add_contact(identity, label, address, dialog):
                return

    def add_contact(self, identity: str, label: str, address: str = "", dialog: AddContactDialog | None = None) -> bool:
        try:
            self.store.add_contact(identity, label, address, own_public=self.bridge.identity.public)
        except (IdentityError, ValueError) as exc:
            if dialog is not None:
                dialog.error.setText(str(exc))
            self.status.setText(str(exc))
            return False
        self.refresh()
        return True

    def _connect(self) -> None:
        contact = self.selected_contact()
        if contact is None:
            return
        self.status.setText(f"Connexion à {contact.label}…")
        self.bridge.run_async(lambda: self.service.connect(contact),
                              lambda _r, error: (self.status.setText(f"Impossible de se connecter : {error}") if error
                                                 else self.status.setText(f"Connecté à {contact.label}.")) or self.refresh())

    def _verify(self) -> None:
        contact = self.selected_contact()
        if contact is None:
            return
        number = safety_number(self.bridge.identity.public, contact.public)
        box = QMessageBox(self)
        box.setWindowTitle(f"Vérifier {contact.label}")
        box.setText(f"Nombre de sécurité :\n\n{number}\n\nComparez-le avec {contact.label} de vive voix ou par un autre canal "
                    "que celui qui a servi à échanger les identités. S'il est IDENTIQUE des deux côtés, personne n'a "
                    "intercepté l'échange.")
        yes = box.addButton("Il est identique", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Fermer", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is yes:
            self.store.update_contact(contact.pub, verified=True)
            self.refresh()

    def _edit_address(self) -> None:
        contact = self.selected_contact()
        if contact is None:
            return
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(self, "Adresse", f"Adresse de {contact.label} (hôte:port) :", text=contact.address)
        if ok:
            try:
                self.store.update_contact(contact.pub, address=text.strip())
            except ValueError as exc:
                self.status.setText(str(exc))
            self.refresh()

    def _remove_contact(self) -> None:
        contact = self.selected_contact()
        if contact and QMessageBox.question(self, "Supprimer", f"Supprimer {contact.label} et ses partages ?\n"
                                            "(les fichiers de vos projets ne sont pas touchés)") == QMessageBox.StandardButton.Yes:
            session = self.service.session(contact.pub)
            if session:
                session.close()
            self.store.remove_contact(contact.pub)
            self.refresh()

    # ── onglet projets partagés ──────────────────────────────────────────────
    def _build_shares(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.share_list = QListWidget()
        layout.addWidget(self.share_list, 1)
        row = QHBoxLayout()
        for label, slot in (("Partager un projet…", self._share_dialog), ("Synchroniser", self._sync_selected),
                            ("Restaurer la sauvegarde", self._rollback_selected), ("Mode / stratégie…", self._settings_dialog),
                            ("Retirer le partage", self._remove_share)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self.share_hint = QLabel("")
        self.share_hint.setWordWrap(True)
        layout.addWidget(self.share_hint)
        return page

    def selected_share(self) -> Share | None:
        item = self.share_list.currentItem()
        return self.store.share(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _share_dialog(self) -> None:
        contact = self.selected_contact()
        if contact is None or self.service.session(contact.pub) is None:
            QMessageBox.information(self, "Partager", "Sélectionnez un contact EN LIGNE (onglet Contacts → Se connecter) : "
                                    "il doit être connecté pour accepter le partage.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Partager un projet avec {contact.label}")
        form = QFormLayout(dialog)
        projects = QComboBox()
        for entry in core.list_projects():
            projects.addItem(entry.get("name") or entry["path"], entry["path"])
        mode, strategy = QComboBox(), QComboBox()
        for key, label in MODE_LABELS.items():
            mode.addItem(label, key)
        for key in STRATEGIES:
            strategy.addItem(STRATEGY_LABELS[key], key)
        form.addRow("Projet :", projects)
        form.addRow("Synchronisation :", mode)
        form.addRow("En cas de conflit :", strategy)
        ok = QPushButton("Proposer le partage")
        ok.clicked.connect(dialog.accept)
        form.addRow(ok)
        if dialog.exec() and projects.currentData():
            path, name = projects.currentData(), projects.currentText()
            self.status.setText(f"Proposition envoyée à {contact.label}… (il doit accepter)")
            self.bridge.run_async(lambda: self.service.share_project(contact.pub, path, name, mode.currentData(), strategy.currentData()),
                                  lambda _r, error: (self.status.setText(f"Partage impossible : {error}") if error
                                                     else self.status.setText("Partage accepté.")) or self.refresh())

    def _settings_dialog(self) -> None:
        share = self.selected_share()
        if share is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Réglages — {share.name}")
        form = QFormLayout(dialog)
        mode, strategy = QComboBox(), QComboBox()
        for key, label in MODE_LABELS.items():
            mode.addItem(label, key)
        for key in STRATEGIES:
            strategy.addItem(STRATEGY_LABELS[key], key)
        mode.setCurrentIndex(mode.findData(share.mode))
        strategy.setCurrentIndex(strategy.findData(share.strategy))
        form.addRow("Synchronisation :", mode)
        form.addRow("En cas de conflit (chez moi) :", strategy)
        ok = QPushButton("Enregistrer")
        ok.clicked.connect(dialog.accept)
        form.addRow(ok)
        if dialog.exec():
            self.store.update_share(share.id, mode=mode.currentData(), strategy=strategy.currentData())
            self.refresh()

    def _sync_selected(self) -> None:
        share = self.selected_share()
        if share is None:
            return
        session = self.service.session(share.contact)
        if session is None:
            self.status.setText("Le contact est hors ligne : la synchronisation chiffrée exige que vous soyez connectés tous les deux.")
            return
        self.status.setText(f"Synchronisation de « {share.name} »…")
        self.bridge.run_async(lambda: session.sync(share.id).result(timeout=7200), self._after_sync)

    def _after_sync(self, result, error) -> None:
        if error is not None:
            self.status.setText(f"Synchronisation impossible : {error}")
        elif result is not None:
            self.status.setText(result.message)
        self.refresh()

    def _on_sync_finished(self, share_id: str, status: str, message: str) -> None:
        self.status.setText(message)
        if status in ("incomplete", "error"):
            QMessageBox.warning(self, "Synchronisation non terminée",
                                f"{message}\n\nLe projet peut être dans un état mixte. Relancez la synchronisation pour la "
                                "reprendre, ou utilisez « Restaurer la sauvegarde » pour revenir à l'état d'avant.")
        self.refresh()

    def _rollback_selected(self) -> None:
        share = self.selected_share()
        if share is None:
            return
        if QMessageBox.question(self, "Restaurer la sauvegarde",
                                f"Remettre « {share.name} » dans l'état d'avant la dernière synchronisation ?\n"
                                "Les fichiers reçus ou supprimés par cette synchronisation seront annulés.") != QMessageBox.StandardButton.Yes:
            return
        try:
            restored, removed = self.service.rollback_share(share.id)
        except (SessionError, ps.SyncError) as exc:
            self.status.setText(str(exc))
        else:
            self.status.setText(f"Sauvegarde restaurée : {restored} fichier(s) remis, {removed} supprimé(s).")
        self.refresh()

    def _remove_share(self) -> None:
        share = self.selected_share()
        if share and QMessageBox.question(self, "Retirer", f"Retirer le partage « {share.name} » ? (vos fichiers restent en place)") \
                == QMessageBox.StandardButton.Yes:
            self.store.remove_share(share.id)
            self.refresh()

    # ── onglet discussion ────────────────────────────────────────────────────
    def _build_chat(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.chat_title = QLabel("Sélectionnez un contact dans l'onglet Contacts.")
        self.chat_view = QTextBrowser()
        layout.addWidget(self.chat_title)
        layout.addWidget(self.chat_view, 1)
        row = QHBoxLayout()
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("Message chiffré de bout en bout (le contact doit être en ligne)")
        self.chat_input.returnPressed.connect(self.send_chat)
        send = QPushButton("Envoyer")
        send.clicked.connect(self.send_chat)
        row.addWidget(self.chat_input, 1)
        row.addWidget(send)
        layout.addLayout(row)
        return page

    def send_chat(self) -> None:
        contact = self.selected_contact()
        text = self.chat_input.text().strip()
        if contact is None or not text:
            return
        session = self.service.session(contact.pub)
        if session is None:
            self.status.setText(f"{contact.label} est hors ligne : le message n'est pas envoyé (rien n'est mis en attente).")
            return
        try:
            session.send_chat(text)
        except SessionError as exc:
            self.status.setText(str(exc))
            return
        self.chat_input.clear()
        self._render_chat()

    def _on_chat(self, pub: str, _text: str) -> None:
        contact = self.selected_contact()
        if contact and contact.pub == pub:
            self._render_chat()
        else:
            known = self.store.contact(pub)
            self.status.setText(f"Nouveau message de {known.label if known else 'un contact'}.")

    def _render_chat(self) -> None:
        contact = self.selected_contact()
        if contact is None:
            return
        lines = []
        for message in self.store.chat(contact.pub):
            who = "Moi" if message.get("out") else contact.label
            stamp = time.strftime("%H:%M", time.localtime(message.get("ts", 0)))
            text = str(message["text"]).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            lines.append(f"<p><b>{who}</b> <small>{stamp}</small><br>{text}</p>")
        self.chat_view.setHtml("".join(lines))
        bar = self.chat_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_contact_selected(self) -> None:
        contact = self.selected_contact()
        online = contact is not None and self.service.session(contact.pub) is not None
        self.chat_title.setText("Sélectionnez un contact dans l'onglet Contacts." if contact is None else
                                f"Discussion avec {contact.label} — {'en ligne' if online else 'HORS LIGNE (messages impossibles)'}")
        self.chat_input.setEnabled(online)
        self._render_chat()
        self._refresh_shares()

    # ── rafraîchissement ─────────────────────────────────────────────────────
    def refresh(self) -> None:
        current = self.selected_contact()
        self.contact_list.blockSignals(True)
        self.contact_list.clear()
        for contact in self.store.contacts():
            online = self.service.session(contact.pub) is not None
            text = f"{'●' if online else '○'} {contact.label}  {'✓ vérifié' if contact.verified else '(non vérifié)'}  {contact.address}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, contact.pub)
            self.contact_list.addItem(item)
            if current and contact.pub == current.pub:
                self.contact_list.setCurrentItem(item)
        self.contact_list.blockSignals(False)
        self._refresh_shares()
        contact = self.selected_contact()
        online = contact is not None and self.service.session(contact.pub) is not None
        self.chat_input.setEnabled(online)

    def _refresh_shares(self) -> None:
        current = self.selected_share()
        self.share_list.clear()
        labels = {c.pub: c.label for c in self.store.contacts()}
        incomplete = 0
        for share in self.store.shares():
            incomplete += share.status == "incomplete"
            online = "●" if self.service.session(share.contact) else "○"
            text = (f"{online} {share.name}  ↔ {labels.get(share.contact, '?')}  |  {MODE_LABELS[share.mode]}, "
                    f"{STRATEGY_LABELS[share.strategy]}  |  {STATUS_LABELS.get(share.status, share.status)}  |  {share.path}")
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, share.id)
            if share.status == "incomplete":
                item.setForeground(Qt.GlobalColor.red)
            self.share_list.addItem(item)
            if current and share.id == current.id:
                self.share_list.setCurrentItem(item)
        self.share_hint.setText("⚠ Une synchronisation n'a pas fini : relancez-la (reprise) ou restaurez la sauvegarde."
                                if incomplete else "")

    def closeEvent(self, event) -> None:               # noqa: N802
        self._timer.stop()
        super().closeEvent(event)


__all__ = ["P2PDialog", "Identity"]
