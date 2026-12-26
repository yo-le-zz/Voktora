"""
Voktora — ui_main.wasm_ask
Demandes d'accord des plugins WebAssembly (permission optionnelle, écriture de fichier) : posées dans le thread
graphique, refus par défaut (fermeture, délai dépassé, erreur).
"""

from __future__ import annotations

from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout

from plugins import wasm_host
from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import QMessageBox, QWidget

ASK_TIMEOUT = 600.0


class WasmAsk(QObject):
    _requested = Signal(str, object)

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.window = window
        self._requested.connect(self._answer)

    def install(self) -> None:
        wasm_host.ASK_HANDLER = self.ask

    def uninstall(self) -> None:
        if self.ask == wasm_host.ASK_HANDLER:
            wasm_host.ASK_HANDLER = None

    def ask(self, plugin_id: str, kind: str, text: str) -> bool:
        future: Future = Future()
        if QThread.currentThread() == self.thread():
            self._answer(text, future)
        else:
            self._requested.emit(text, future)
        try:
            return bool(future.result(timeout=ASK_TIMEOUT))
        except FutureTimeout:
            return False

    def _dialog(self, text: str) -> bool:
        box = QMessageBox(self.window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Demande d'un plugin")
        box.setTextFormat(Qt.TextFormat.PlainText)            # le texte contient des chaînes fournies par le plugin
        box.setText(text)
        allow = box.addButton("Autoriser", QMessageBox.ButtonRole.AcceptRole)
        refuse = box.addButton("Refuser", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(refuse)
        box.setEscapeButton(refuse)
        box.exec()
        return box.clickedButton() is allow

    def _answer(self, text: str, future: Future) -> None:
        answer = False
        try:
            answer = self._dialog(text)
        finally:
            future.set_result(answer)
