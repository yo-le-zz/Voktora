"""
Voktora — ui_main.p2p_bridge
Pont entre le service P2P (threads réseau) et l'interface (thread graphique).

Les décisions demandées à l'utilisateur (accepter un partage, une synchronisation, trancher un conflit, confirmer un plan)
sont posées par des boîtes de dialogue dans le thread graphique ; le fil réseau attend la réponse. Sans réponse à temps,
ou fenêtre fermée : refus / « passer » (jamais une modification silencieuse).
"""

from __future__ import annotations

import contextlib
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout

from p2p.identity import Identity
from p2p.service import Hooks, P2PService
from p2p.store import P2PStore
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox

ASK_TIMEOUT = 600.0
KIND_LABELS = {"both_modified": "modifié des deux côtés", "both_added": "créé des deux côtés avec un contenu différent",
               "modified_deleted": "modifié chez vous, supprimé chez l'autre",
               "deleted_modified": "supprimé chez vous, modifié chez l'autre"}


class P2PBridge(QObject):
    chat_received = Signal(str, str)           # clé publique du contact, texte
    sessions_changed = Signal()
    sync_progress = Signal(str, str)           # identifiant du partage, texte
    sync_finished = Signal(str, str, str)      # identifiant du partage, statut, message
    notice = Signal(str)
    _ask = Signal(object)

    def __init__(self, window=None, store: P2PStore | None = None, identity: Identity | None = None):
        super().__init__(window)
        self.window = window
        self.store = store or P2PStore()
        settings = self.store.settings()
        self.identity = identity or Identity.load_or_create(self.store.dir / "identity.json", settings["name"])
        self.service = P2PService(self.store, self.identity, self._hooks())
        self._ask.connect(self._on_ask)
        self._closing = False

    # ── cycle de vie ─────────────────────────────────────────────────────────
    def start(self) -> bool:
        if not self.store.settings()["enabled"]:
            return False
        ok = self.service.start()
        if not ok:
            self.notice.emit(self.service.last_error)
        return ok

    def restart(self) -> bool:
        self.service.stop()
        return self.start()

    def stop(self) -> None:
        self._closing = True
        self.service.stop()

    def run_async(self, fn, done=None) -> None:
        """Exécute `fn` hors du thread graphique ; `done(résultat, erreur)` est rappelé via un signal Qt."""
        def work():
            try:
                result, error = fn(), None
            except Exception as exc:                                   # noqa: BLE001 — remis à l'appelant
                result, error = None, exc
            if done is not None and not self._closing:
                self._ask.emit(("callback", (done, result, error), None))
        threading.Thread(target=work, name="p2p-action", daemon=True).start()

    # ── rappels du service (appelés depuis les fils réseau) ──────────────────
    def _hooks(self) -> Hooks:
        return Hooks(
            chat=lambda contact, entry: self.chat_received.emit(contact.pub, entry["text"]),
            offer=lambda contact, share_id, name: self._ask_gui("offer", (contact, name), None),
            sync_request=lambda share, contact: self._ask_gui("sync_request", (share, contact), False),
            conflict=lambda share, conflict: self._ask_gui("conflict", (share, conflict), "skip"),
            confirm=lambda share, plan: self._ask_gui("confirm", (share, plan), False),
            sync_event=self._on_sync_event,
            sync_done=lambda share, result: self.sync_finished.emit(share.id, result.status, result.message),
            session=lambda contact, online: self.sessions_changed.emit(),
            log=self.notice.emit)

    def _ask_gui(self, kind: str, payload, default):
        if self._closing:
            return default
        future: Future = Future()
        self._ask.emit((kind, payload, future))
        try:
            return future.result(timeout=ASK_TIMEOUT)
        except FutureTimeout:
            return default

    def _on_sync_event(self, share, stage: str, info: dict) -> None:
        text = {"scan": "analyse des fichiers…", "manifest": f"{info.get('files', 0)} fichier(s) analysés",
                "receive": f"réception de {info.get('files', 0)} fichier(s)…", "verify": "vérification finale…"}.get(stage)
        if stage == "progress":
            text = f"{info.get('done', 0)} fichier(s) traités"
        if text:
            self.sync_progress.emit(share.id, f"{share.name} : {text}")

    # ── dialogues (thread graphique) ─────────────────────────────────────────
    def _on_ask(self, request) -> None:
        kind, payload, future = request
        if kind == "callback":
            done, result, error = payload
            with contextlib.suppress(Exception):
                done(result, error)
            return
        try:
            answer = getattr(self, f"_dialog_{kind}")(*payload)
        except Exception as exc:                                       # noqa: BLE001 — refus plutôt qu'accord par erreur
            self.notice.emit(f"P2P : erreur d'affichage ({exc})")
            answer = {"offer": None, "sync_request": False, "conflict": "skip", "confirm": False}[kind]
        if future is not None and not future.done():
            future.set_result(answer)

    def _dialog_offer(self, contact, name):
        QMessageBox.information(self.window, "Projet proposé",
                                f"{contact.label} vous propose de partager le projet « {name} ».\n\n"
                                "Choisissez le dossier qui le recevra (un dossier vide est le plus simple ; s'il contient déjà "
                                "des fichiers, les différences seront traitées comme des conflits).")
        folder = QFileDialog.getExistingDirectory(self.window, f"Dossier pour « {name} »")
        return folder or None

    def _dialog_sync_request(self, share, contact):
        reply = QMessageBox.question(self.window, "Synchronisation demandée",
                                     f"{contact.label} veut synchroniser le projet « {share.name} ».\nAccepter ?")
        return reply == QMessageBox.StandardButton.Yes

    def _dialog_conflict(self, share, conflict):
        def describe(entry):
            return "absent" if entry is None else f"{entry.size} octets"
        box = QMessageBox(self.window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Conflit")
        box.setText(f"Conflit sur « {conflict.rel} » ({KIND_LABELS.get(conflict.kind, conflict.kind)}).\n"
                    f"Chez vous : {describe(conflict.local)} — chez l'autre : {describe(conflict.remote)}")
        buttons = {box.addButton(label, QMessageBox.ButtonRole.AcceptRole): choice for label, choice in (
            ("Garder le mien", "mine"), ("Prendre le sien", "theirs"), ("Garder les deux", "keep_both"),
            ("Fusionner (texte)", "merge"), ("Passer", "skip"))}
        box.exec()
        return buttons.get(box.clickedButton(), "skip")

    def _dialog_confirm(self, share, plan):
        if plan.empty and not plan.conflicts:
            return True
        if share.mode == "auto" and not plan.needs_delete_confirmation and not plan.conflicts:
            self.notice.emit(f"Synchronisation automatique de « {share.name} » : {plan.summary()}.")
            return True
        box = QMessageBox(self.window)
        box.setIcon(QMessageBox.Icon.Warning if plan.needs_delete_confirmation else QMessageBox.Icon.Question)
        box.setWindowTitle("Démarrer la synchronisation ?")
        extra = ("\n\n⚠ Suppression massive : plus de fichiers que d'habitude seraient supprimés chez vous."
                 if plan.needs_delete_confirmation else "")
        box.setText(f"Projet « {share.name} » : {plan.summary()}.{extra}\n\n"
                    "Avant de modifier quoi que ce soit, vos fichiers actuels sont sauvegardés (la sauvegarde précédente est "
                    "remplacée). Pendant la synchronisation, le projet est temporairement dans un état mixte : évitez de "
                    "le modifier et de fermer Voktora. Si elle est interrompue, elle sera marquée INCOMPLÈTE : vous pourrez "
                    "la reprendre ou restaurer la sauvegarde.")
        go = box.addButton("Synchroniser", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Annuler", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is go
