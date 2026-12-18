"""Le journal (colonne de droite du panneau projet) doit pouvoir être saisi, élargi et mémorisé."""

from __future__ import annotations

import os
import sys

import core
import pytest
from core import startup_cache
from PySide6.QtWidgets import QApplication, QSplitter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_app = QApplication.instance() or QApplication(sys.argv)

from ui_project_panel import JOURNAL_MIN_WIDTH, TABS_MIN_WIDTH, ProjectPanel  # noqa: E402


def _shown(width: int = 1200) -> tuple[ProjectPanel, QSplitter]:
    panel = ProjectPanel()
    panel.resize(width, 700)
    panel.show()
    _app.processEvents()
    return panel, panel._body


def test_handle_is_wide_enough_to_grab(isolated_data_dir):
    panel, splitter = _shown()
    assert splitter.handleWidth() >= 8
    panel.close()


@pytest.mark.parametrize("window", [900, 1200, 1800])
def test_journal_can_be_resized_both_ways(isolated_data_dir, window):
    panel, splitter = _shown(window)
    wide = min(700, window - TABS_MIN_WIDTH - 40)          # place restante une fois les onglets à leur minimum
    splitter.setSizes([window - wide, wide])
    _app.processEvents()
    assert splitter.sizes()[1] >= wide - 30                # élargi
    splitter.setSizes([window - JOURNAL_MIN_WIDTH, JOURNAL_MIN_WIDTH])
    _app.processEvents()
    assert JOURNAL_MIN_WIDTH <= splitter.sizes()[1] <= JOURNAL_MIN_WIDTH + 40
    assert splitter.sizes()[0] >= TABS_MIN_WIDTH
    panel.close()


def test_saved_width_is_restored(isolated_data_dir):
    startup_cache.write_state(core.get_data_dir(), journal_width=520)
    panel, splitter = _shown(1400)
    assert abs(splitter.sizes()[1] - 520) <= 12
    assert panel.journal_width() == splitter.sizes()[1]
    panel.close()


@pytest.mark.parametrize("junk", [-5, 3, "large", None, 10**9, True])
def test_corrupted_saved_width_is_ignored(isolated_data_dir, junk):
    startup_cache.write_state(core.get_data_dir(), journal_width=junk)
    panel, splitter = _shown(1400)
    assert splitter.sizes()[1] >= JOURNAL_MIN_WIDTH
    panel.close()


# ── filtre et export du journal ──────────────────────────────────────────────────────────────────────────────

def _panel_with_logs(isolated_data_dir):
    panel, _ = _shown()
    for message in ("Clonage terminé", "<b>Erreur</b> : push refusé", "Sauvegarde créée", "Erreur réseau"):
        panel.log(message)
    return panel


def test_log_filter_hides_non_matching_lines(isolated_data_dir):
    panel = _panel_with_logs(isolated_data_dir)
    assert "Clonage" in panel._log_area.toPlainText()
    panel._log_filter.setText("erreur")
    text = panel._log_area.toPlainText()
    assert "Erreur" in text and "Clonage" not in text and "Sauvegarde" not in text
    panel._log_filter.setText("")
    assert "Clonage" in panel._log_area.toPlainText()
    panel.close()


def test_new_messages_respect_the_active_filter(isolated_data_dir):
    panel = _panel_with_logs(isolated_data_dir)
    panel._log_filter.setText("push")
    panel.log("autre chose")
    panel.log("push réussi")
    assert panel._log_area.toPlainText().count("push") == 2 and "autre chose" not in panel._log_area.toPlainText()
    panel.close()


def test_export_writes_plain_filtered_text(isolated_data_dir, tmp_path):
    panel = _panel_with_logs(isolated_data_dir)
    panel._log_filter.setText("erreur")
    out = tmp_path / "journal.txt"
    assert panel.export_log(out) == 2
    content = out.read_text(encoding="utf-8")
    assert "<b>" not in content and "Erreur : push refusé" in content and "Clonage" not in content
    assert panel.log_text(filtered=False).count("\n") == 4
    panel.close()


def test_log_memory_is_bounded(isolated_data_dir):
    from ui_project_panel import LOG_MAX_ENTRIES
    panel, _ = _shown()
    for i in range(LOG_MAX_ENTRIES + 50):
        panel.log(f"ligne {i}")
    assert len(panel._log_entries) == LOG_MAX_ENTRIES and panel._log_entries[0][2] == "ligne 50"
    panel._clear_log()
    assert panel._log_entries == [] and panel._log_area.toPlainText() == ""
    panel.close()
