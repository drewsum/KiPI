# Portions Copyright (c) 2026 Tomachie LLC.
"""The analysis mode switch at the right end of the toolbar: DC by default, AC shows its
own (placeholder) setup panel and keeps the DC setup for when DC comes back."""

import os

import pytest

pytest.importorskip("qtpy")
pytest.importorskip("pyvistaqt")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtWidgets import QApplication, QLabel, QRadioButton, QToolBar  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, no_3d):
    from kipi.gui.main_window import MainWindow
    w = MainWindow()
    yield w
    w.close()


def _mode(w, key) -> QRadioButton:
    return w.findChild(QRadioButton, f"mode_{key}")


def test_mode_buttons_are_last_on_the_toolbar(window):
    tb = window.findChild(QToolBar)
    widgets = [tb.widgetForAction(a) for a in tb.actions()]
    tail = widgets[-5:]
    assert isinstance(tail[0], QLabel) and tail[0].text().strip() == "Mode:"
    assert [rb.text() for rb in tail[1:]] == ["DC", "AC", "Noise", "Loop impedance"]


def test_dc_is_the_default(window):
    assert window.mode == "dc"
    assert _mode(window, "dc").isChecked() and not _mode(window, "ac").isChecked()
    assert window.setup_stack.currentWidget() is window.solve_panel
    assert window.solve_dock.windowTitle() == "PI setup"


def test_ac_swaps_the_setup_panel_and_dc_brings_it_back(window):
    setup = window.solve_panel.setup
    _mode(window, "ac").setChecked(True)
    assert window.mode == "ac" and not _mode(window, "dc").isChecked()
    assert window.setup_stack.currentWidget() is window.ac_panel
    assert window.solve_dock.windowTitle() == "AC setup"
    assert "AC" in window.act_open_results.toolTip()       # opens AC results here
    _mode(window, "dc").setChecked(True)
    assert window.mode == "dc"
    assert window.setup_stack.currentWidget() is window.solve_panel
    assert window.solve_panel.setup is setup          # the DC setup was kept
    assert "DC" in window.act_open_results.toolTip()


def test_loop_mode_has_its_own_panel_and_plot(window):
    """Loop impedance: its setup panel (capacitors shared, no VRMs), its plot tab, and
    Ctrl+4."""
    _mode(window, "loop").setChecked(True)
    assert window.mode == "loop"
    assert window.setup_stack.currentWidget() is window.loop_panel
    assert window.solve_dock.windowTitle() == "Loop impedance setup"
    tabs = window.loop_panel.tabs
    assert [tabs.tabText(i) for i in range(tabs.count())] == [
        "Probes", "Loop parts", "Capacitors", "Sweep", "PEEC"]
    views = window.views
    shown = [views.tabText(i) for i in range(views.count())
             if not hasattr(views, "isTabVisible") or views.isTabVisible(i)]
    assert "Loop impedance" in shown and "Impedance" not in shown
    assert "Ctrl+4" in _mode(window, "loop").toolTip()
    _mode(window, "dc").setChecked(True)


def test_mode_does_not_change_while_a_task_runs(window, monkeypatch):
    from qtpy.QtWidgets import QMessageBox
    monkeypatch.setattr(window, "_busy", lambda: True)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    _mode(window, "ac").setChecked(True)
    assert window.mode == "dc"
    assert _mode(window, "dc").isChecked() and not _mode(window, "ac").isChecked()
    assert window.setup_stack.currentWidget() is window.solve_panel


def test_mode_import_and_save_are_greyed_out_while_a_task_runs(app, window):
    import threading
    from tree_boards import board
    assert not window.setup_bar.isEnabled()                  # no board yet
    window.snapshot = board()
    release = threading.Event()
    task = window._run(lambda progress: release.wait(10), lambda _r: None, "Test task")
    try:
        assert not _mode(window, "ac").isEnabled() and not _mode(window, "dc").isEnabled()
        assert not window.setup_bar.isEnabled()
    finally:
        release.set()
        task.wait(5000)
        app.processEvents()
    assert _mode(window, "ac").isEnabled() and _mode(window, "dc").isEnabled()
    assert window.setup_bar.isEnabled()
    assert window.progress_bar.value() == 0          # idle shows an empty bar, not a full one


def _plot_tab_shown(w) -> bool:
    i = w.views.indexOf(w.plot)
    return w.views.isTabVisible(i) if hasattr(w.views, "isTabVisible") else w.views.isTabEnabled(i)


def test_impedance_plot_is_a_tab_beside_the_3d_view_in_ac_only(window):
    assert window.views.indexOf(window.viewer) == 0 and window.views.indexOf(window.plot) == 1
    assert not _plot_tab_shown(window)
    _mode(window, "ac").setChecked(True)
    assert _plot_tab_shown(window)
    window.views.setCurrentWidget(window.plot)
    _mode(window, "dc").setChecked(True)
    assert not _plot_tab_shown(window)
    assert window.views.currentWidget() is window.viewer


def test_the_loop_area_edges_are_set_in_the_peec_tab(window):
    """Move the edges: four boxes saved into the loop setup, and Reset puts them back."""
    lp = window.loop_panel
    lp.setEnabled(True)                    # as with a board loaded
    if lp.setup is None:
        from kipi.dc.pi.model import PISetup
        lp.setup = PISetup()
    for sp, v in zip(lp.spin_edges, (1.0, -2.0, 0.5, 3.0)):
        sp.setValue(v)
    assert lp.setup.loop.extend_mm == [1.0, -2.0, 0.5, 3.0]
    lp.btn_edges.click()
    assert lp.setup.loop.extend_mm == [0.0, 0.0, 0.0, 0.0]
    assert [sp.value() for sp in lp.spin_edges] == [0.0] * 4


def test_the_accuracy_is_set_in_the_peec_tab(window):
    """Accuracy against speed: a choice saved into the loop setup, shown for the
    adaptive bars only."""
    lp = window.loop_panel
    lp.setEnabled(True)
    if lp.setup is None:
        from kipi.dc.pi.model import PISetup
        lp.setup = PISetup()
    lp.cmb_engine.setCurrentIndex(lp.cmb_engine.findData("bars"))
    lp.cmb_accuracy.setCurrentIndex(lp.cmb_accuracy.findData("balanced"))
    assert lp.setup.loop.accuracy == "balanced"
    assert lp._peec_form.isRowVisible(lp.cmb_accuracy)
    lp.cmb_engine.setCurrentIndex(lp.cmb_engine.findData("bars_fixed"))
    assert not lp._peec_form.isRowVisible(lp.cmb_accuracy)
    lp.cmb_engine.setCurrentIndex(lp.cmb_engine.findData("bars"))
    lp.cmb_accuracy.setCurrentIndex(lp.cmb_accuracy.findData("accurate"))


def test_the_loop_panel_shows_the_model_size(app, no_3d, monkeypatch):
    """A moment after the setup changes, the size of the bar model: its bars, the memory
    it needs and the memory free. (The job runs here in this thread: a test that spins
    the event loop would also run what earlier tests left queued.)"""
    import sys
    from pathlib import Path

    from kipi.loop.gui import panel as lpanel
    helpers = Path(__file__).resolve().parents[1] / "helpers"
    sys.path[:0] = [str(helpers), str(helpers.parent / "loop")]
    from noise_boards import buck_board
    from test_loop_peec import _buck_loop
    monkeypatch.setattr(lpanel._SizeJob, "start", lambda self: self.run())
    snap = buck_board()
    lp = lpanel.LoopPanel()
    lp.set_board(snap, _buck_loop(snap))
    lp.set_nets(["VIN", "SW", "GND"])
    assert lp._size_timer.isActive()
    lp._size_timer.stop()
    lp._estimate_size()
    assert "bars" in lp.lbl_size.text() and "GB" in lp.lbl_size.text()
    lp.cmb_engine.setCurrentIndex(lp.cmb_engine.findData("pypeec"))
    assert lp.lbl_size.text() == "" and not lp._size_timer.isActive()


def test_the_current_density_arrows_can_be_hidden(app, monkeypatch):
    """Arrows, beside Current density in 3D: unticked, the map is drawn without them
    (no direction left for the 3D view to draw)."""
    import numpy as np

    from kipi.loop import viz
    from kipi.loop.gui import panel as lpanel
    from kipi.noise.viz import FieldOverlay

    def fake(result, keys):
        return FieldOverlay("J", "A/mm²", np.zeros((4, 3)), 2, 2, np.ones(4),
                            np.ones((4, 3)), (0.1, 1.0))
    monkeypatch.setattr(viz, "field_overlay", fake)
    lp = lpanel.LoopPanel()
    lp.setEnabled(True)
    lp.result = object()
    assert not lp.chk_arrows.isEnabled()
    lp.chk_fields.setChecked(True)
    assert lp.chk_arrows.isEnabled() and lp.chk_arrows.isChecked()
    assert np.linalg.norm(lp.fields_overlay().vectors, axis=1).all()
    seen = []
    lp.fields_changed.connect(lambda: seen.append(1))
    lp.chk_arrows.setChecked(False)
    assert seen and not np.linalg.norm(lp.fields_overlay().vectors, axis=1).any()
