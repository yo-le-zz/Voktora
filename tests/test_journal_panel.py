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
