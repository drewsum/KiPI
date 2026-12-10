"""The Loop impedance setup panel, shown in the setup dock in Loop mode.

It edits the same :class:`~kipi.dc.pi.model.PISetup` as the other panels: the capacitor
models are shared with AC and Coupled Noise; the loop parts, probes and settings are the
setup's ``loop:`` block (:mod:`kipi.loop.model`). There is no VRM: the loop is looked into
from its probes, with every source off.
"""

from __future__ import annotations

import atexit
import copy
import html
from typing import Dict, List, Optional

import numpy as np
from qtpy.QtCore import QThread, QTimer, Qt, Signal
from qtpy.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox,
    QGridLayout, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from kipi.ac.gui.caps import add_file_buttons, describe_cap, models_from_values, new_cap
from kipi.ac.gui.panel import CapEditor
from kipi.ac.gui.plot import _eng, _eng_hz
from kipi.core.model.board import BoardSnapshot
from kipi.core.model.nets import classify_nets, sorted_nets
from kipi.dc.gui.pi_panel import (
    REQUIRED, ItemList, LinkEditor, PartSelection, _Editor, _spin, _unique, new_link,
    parts_on_net, tip,
)
from kipi.dc.pi.model import PinRef, PISetup
from kipi.loop import INSTALL_HINT, available
from kipi.loop.model import PART_STATES, LoopPart, LoopProbe
from kipi.loop.solver import validate_loop

TITLE = "Loop impedance setup"


class LoopPartEditor(LinkEditor):
    """A loop part: a series link's sides and values (the same editor), and its state."""

    def __init__(self, panel, parent=None):
        super().__init__(panel, parent, mode="loop")
        self.part: Optional[LoopPart] = None
        self.cmb_state = QComboBox()
        for key, label in PART_STATES:
            self.cmb_state.addItem(label, key)
        self.form.insertRow(1, "State", self.cmb_state)
        tip(self.form, self.cmb_state,
            "How the solve takes the part. On: its resistance (a FET's Rds(on)) and "
            "inductance (its package's, from the datasheet or its SPICE model) between side A "
            "and side B, as a switch that conducts. Short: 0 Ω. Open: left out of the loop "
            "(kept in the setup).")
        self.cmb_state.currentIndexChanged.connect(self._state_changed)
        hint = QLabel("A part that closes the loop between two nets: the high-side FET that "
                      "is on during the edge (drain pins on side A, source pins on side B), a "
                      "jumper, a snubber's resistor. Capacitors come from their models "
                      "(Capacitors tab).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #999;")
        self.form.addRow(hint)

    def load(self, obj):
        self.part = obj
        self.cmb_state.blockSignals(True)
        self.cmb_state.setCurrentIndex(max(self.cmb_state.findData(obj.state), 0))
        self.cmb_state.blockSignals(False)
        super().load(obj.link)
        self._values_enabled()

    def _values_enabled(self):
        on = self.part is not None and self.part.state == "on"
        self.r.setEnabled(on and not self.part.link.uses_spice)
        for w in (self.esl, self.btn_esl_package, self.btn_esl_bead, self.btn_spice,
                  self.chk_spice):
            w.setEnabled(on)

    def _state_changed(self, _i):
        if self.part is None:
            return
        self.part.state = self.cmb_state.currentData() or "on"
        self._values_enabled()
        self.changed.emit()


# The size of the model is worked out this long after the last change to the setup.
SIZE_DELAY_MS = 600
_JOBS: set = set()


@atexit.register
def _wait_for_jobs():
    for job in list(_JOBS):
        job.wait()


class _SizeJob(QThread):
    """:func:`kipi.loop.solver.estimate_size` off the UI thread. A job has no parent and
    is held in :data:`_JOBS` until it has finished: the panel may go first. Finished
    jobs are dropped in the UI thread, when the next starts (a thread must not drop the
    last reference to itself)."""
    done = Signal(int, object, str)

    def __init__(self, snap, setup, gen: int):
        super().__init__(None)
        self.snap, self.setup, self.gen = snap, setup, gen
        for job in [j for j in _JOBS if j.isFinished()]:
            _JOBS.discard(job)
        _JOBS.add(self)

    def run(self):
        from kipi.loop.solver import LoopError, estimate_size
        try:
            self.done.emit(self.gen, estimate_size(self.snap, self.setup), "")
        except LoopError:
            self.done.emit(self.gen, None, "")  # the preview and the solve say why
        except Exception as e:  # noqa: BLE001 - an estimate must never break the panel
            self.done.emit(self.gen, None, f"could not be worked out ({type(e).__name__})")


class LoopProbeEditor(_Editor):
    def __init__(self, panel, parent=None):
        super().__init__(panel, parent)
        f = self.form
        self.name = QLineEdit()
        self.plus = self._picker()
        self.minus = self._picker()
        f.addRow("Name", self.name)
        f.addRow("+ pins", self.plus)
        f.addRow("− pins", self.minus)
        tip(f, self.name, "A name for this probe, used in the results and the plot")
        tip(f, self.plus, "The pads the probe drives current into: on any net (the switch "
                          "node's pins of the low-side FET, say)")
        tip(f, self.minus, "The pads the current comes back from: on any net (the low-side "
                           "FET's source pins on ground, say)")
        hint = QLabel("A high-frequency port between two sets of pads, which may be on any "
                      "nets: across the low-side FET for a buck's commutation loop (its "
                      "drain on the switch node to its source on ground, with the high side "
                      "On in Loop parts), or across a gate driver's output for a gate loop. "
                      "With several probes the solve gives their impedance matrix.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #999;")
        f.addRow(hint)
        self._watch(self.name)
        self._mark({self.name: REQUIRED, self.plus: REQUIRED, self.minus: REQUIRED})

    def _load(self, p: LoopProbe):
        self.name.setText(p.name)
        self.plus.set_value(p.plus)
        self.minus.set_value(p.minus)

    def _save(self, p: LoopProbe):
        p.name = self.name.text().strip() or p.name
        p.plus = self.plus.value() or p.plus
        p.minus = self.minus.value() or p.minus


class LoopPanel(QWidget, PartSelection):
    solve_requested = Signal(object)               # PISetup
    result_selected = Signal(object)               # LoopResult shown in the plot; None clears
    setup_changed = Signal()
    fields_changed = Signal()                      # the current density to show changed
    # The part, probe or capacitor model selected in the setup (see ACPanel).
    part_selected = Signal(str, str, bool)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.snapshot: Optional[BoardSnapshot] = None
        self.setup = PISetup()
        self._nets: List[str] = []
        self.result = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)

        self.tabs = QTabWidget(self)
        self.cap_list = ItemList(lambda: self.setup.caps, CapEditor(self), self._new_cap,
                                 describe_cap, noun="capacitor model")
        b_values = QPushButton("Models from values")
        b_values.setToolTip("Make one model per distinct value of the capacitors that have "
                            "none yet (capacitance read from the value; enter ESL and ESR)")
        b_values.clicked.connect(self._models_from_values)
        self.cap_list.layout().insertWidget(0, b_values)
        add_file_buttons(self.cap_list, self)
        self.part_list = ItemList(lambda: self.setup.loop.parts, LoopPartEditor(self),
                                  self._new_part, self._describe_part, noun="loop part")
        self.probe_list = ItemList(lambda: self.setup.loop.probes, LoopProbeEditor(self),
                                   self._new_probe, self._describe_probe, noun="probe")
        self.tabs.addTab(self.cap_list, "Capacitors")
        self.tabs.addTab(self.part_list, "Loop parts")
        self.tabs.addTab(self.probe_list, "Probes")
        self.tabs.addTab(self._sweep_tab(), "Sweep")
        self.tabs.addTab(self._peec_tab(), "PEEC")
        for i, text in enumerate((
                "RLC models for the capacitors, shared with AC and Coupled Noise: those on "
                "two of the loop's nets near its pads are in the loop",
                "The parts that close the loop between nets: a FET that is on as its "
                "Rds(on) and package inductance, shorts, and parts left open",
                "Where the loop's impedance is looked into: a + and a − pad set on any nets",
                "Frequency range of the sweep, and how the capacitors are taken",
                "The PEEC model of the copper: cell size, the region and layers modelled")):
            self.tabs.setTabToolTip(i, text)
        for il in self._lists():
            il.changed.connect(self._on_changed)
        self._watch_part_lists()
        lay.addWidget(self.tabs, 3)

        self.lbl_errors = QLabel(self)
        self.lbl_errors.setWordWrap(True)
        self.lbl_errors.setStyleSheet("color: #ff8080;")
        lay.addWidget(self.lbl_errors)
        self.lbl_size = QLabel(self)
        self.lbl_size.setWordWrap(True)
        self.lbl_size.setToolTip("The size of the bar model the solve would build: its bars and "
                                 "mesh currents, the memory it needs against the memory free "
                                 "now, and a rough time. Worked out a moment after each change.")
        lay.addWidget(self.lbl_size)
        self._size_timer = QTimer(self)
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(SIZE_DELAY_MS)
        self._size_timer.timeout.connect(self._estimate_size)
        self._size_job: Optional["_SizeJob"] = None
        self._size_gen = 0
        row = QHBoxLayout()
        self.btn_solve = QPushButton("Solve loop", self)
        self.btn_solve.setStyleSheet("font-weight: bold; padding: 6px;")
        self.btn_solve.setToolTip("Solve the copper of the loop's nets around its parts and "
                                  "probes with PEEC, and the loop's impedance at every probe. "
                                  "Problems that stop the solve are listed above in red.")
        self.btn_solve.clicked.connect(lambda: self.solve_requested.emit(self.setup))
        row.addWidget(self.btn_solve, 1)
        lay.addLayout(row)

        g_res = QGroupBox("Results", self)
        lr = QVBoxLayout(g_res)
        self.tbl = QTableWidget(0, 5, g_res)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tbl.setToolTip("Each probe's loop inductance Im(Z)/ω and resistance Re(Z) at the "
                            "lowest and highest frequency the copper was solved at; with "
                            "several probes, the impedance matrix at the frequency picked")
        row = QHBoxLayout()
        self.cmb_view = QComboBox(g_res)
        self.cmb_view.setToolTip("Per probe, or the probes' impedance matrix at one frequency")
        self.cmb_view.currentIndexChanged.connect(self._fill_table)
        row.addWidget(QLabel("Show"))
        row.addWidget(self.cmb_view, 1)
        lr.addLayout(row)
        lr.addWidget(self.tbl)
        # The current density in the 3D view.
        self.chk_fields = QCheckBox("Current density in 3D", g_res)
        self.chk_fields.setToolTip("Draw the loop's current density on the copper (per ampere "
                                   "into the probe) for the maps ticked below: each cell's "
                                   "strongest through the foil")
        self.chk_fields.toggled.connect(self._fields_toggled)
        self.lst_fields = QListWidget(g_res)
        self.lst_fields.setMaximumHeight(110)
        self.lst_fields.setToolTip("The probe, copper layer and frequency of each map; tick "
                                   "the ones to show")
        self.lst_fields.itemChanged.connect(lambda _: self.fields_changed.emit())
        lr.addWidget(self.chk_fields)
        lr.addWidget(self.lst_fields)
        self.txt_notes = QLabel(g_res)
        self.txt_notes.setWordWrap(True)
        self.txt_notes.setTextFormat(Qt.RichText)
        self.txt_notes.setStyleSheet("color: #bbb;")
        lr.addWidget(self.txt_notes)
        lay.addWidget(g_res, 1)
        self._show_fields_row(False)
        self.setEnabled(False)

    def _lists(self):
        return (self.cap_list, self.part_list, self.probe_list)

    def _part_lists(self):
        return {"cap": self.cap_list, "link": self.part_list, "probe": self.probe_list}

    # ------------------------------------------------------------------ tabs
    def _sweep_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        s = self.setup.loop
        self.spin_fstart = _spin(0.001, 1e6, s.f_start_hz / 1e3, 3, " kHz", 10)
        self.spin_fstop = _spin(0.001, 1e5, s.f_stop_hz / 1e6, 3, " MHz", 10)
        self.spin_ppd = QSpinBox()
        self.spin_ppd.setRange(1, 1000)
        self.spin_spd = QSpinBox()
        self.spin_spd.setRange(1, 20)
        f.addRow("Start", self.spin_fstart)
        f.addRow("Stop", self.spin_fstop)
        f.addRow("Points per decade", self.spin_ppd)
        f.addRow("PEEC solves per decade", self.spin_spd)
        tip(f, self.spin_fstart, "Lowest frequency of the sweep: low enough to see the current "
                                 "spread out over the copper (its DC resistance)")
        tip(f, self.spin_fstop, "Highest frequency of the sweep: where the loop rings, or "
                                "above it")
        tip(f, self.spin_ppd, "Frequencies per decade in the plotted sweep: the parts are "
                              "evaluated at each, the copper's R and L interpolated between "
                              "its solves")
        tip(f, self.spin_spd, "Copper (PEEC) solves per decade, ends included. Each costs a "
                              "solve per terminal: one a decade is usually enough, since the "
                              "copper's R and L change slowly with frequency.")
        self.chk_caps = QCheckBox("Capacitors with a model in the loop")
        self.spin_radius = _spin(0.5, 200, s.cap_radius_mm, 1, " mm", 1)
        self.chk_whole = QCheckBox("Include their capacitance")
        f.addRow(self.chk_caps)
        f.addRow("Within", self.spin_radius)
        f.addRow(self.chk_whole)
        tip(f, self.chk_caps, "Put the capacitors with a model (Capacitors tab) whose pads are "
                              "on two of the loop's nets, within the distance below of the "
                              "loop parts' and probes' pads, in the loop")
        tip(f, self.spin_radius, "How far from the loop parts' and probes' pads a capacitor "
                                 "may be and still be in the loop")
        tip(f, self.chk_whole, "Unticked: each capacitor is its ESR and ESL, as a commutation "
                               "loop's inductance is given (its capacitance a short at the "
                               "edges' frequencies), and the plot shows L(f). Ticked: its "
                               "whole model, capacitance and SPICE model included, and the "
                               "plot shows |Z|, with the decoupling's resonances.")
        for wdg in (self.spin_fstart, self.spin_fstop, self.spin_ppd, self.spin_spd,
                    self.spin_radius):
            wdg.valueChanged.connect(self._settings_changed)
        for chk in (self.chk_caps, self.chk_whole):
            chk.toggled.connect(self._settings_changed)
        return w

    def _peec_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        s = self.setup.loop
        self.cmb_engine = QComboBox()
        self.cmb_engine.addItem("Bars (FastHenry-style, adaptive)", "bars")
        self.cmb_engine.addItem("Bars, fixed grid (classical)", "bars_fixed")
        self.cmb_engine.addItem("Voxels (PyPEEC)", "pypeec")
        self.cmb_engine.setCurrentIndex(max(0, self.cmb_engine.findData(s.engine)))
        self.cmb_skin = QComboBox()
        self.cmb_skin.addItem("Off: current uniform through the copper", 1)
        self.cmb_skin.addItem("On: 3 layers through the copper", 3)
        self.cmb_skin.addItem("On, finer: 5 layers through the copper", 5)
        self._set_skin(s.slices)
        self.spin_max = _spin(0.1, 8.0, s.max_cell_mm, 2, " mm", 0.25)
        self.spin_cell = _spin(0.02, 2.0, s.cell_mm, 3, " mm", 0.05)
        self.spin_margin = _spin(0.0, 50.0, s.margin_mm, 1, " mm", 0.5)
        # Each edge of the area moved by hand: left, right, top, bottom (PCB editor's).
        edges = QWidget()
        g = QGridLayout(edges)
        g.setContentsMargins(0, 0, 0, 0)
        self.spin_edges = []
        for i, (name, v) in enumerate(zip(("Left", "Right", "Top", "Bottom"), s.extend_mm)):
            sp = _spin(-100.0, 100.0, v, 1, " mm", 0.5)
            self.spin_edges.append(sp)
            g.addWidget(QLabel(name), i // 2, 2 * (i % 2))
            g.addWidget(sp, i // 2, 2 * (i % 2) + 1)
        self.btn_edges = QPushButton("Reset")
        g.addWidget(self.btn_edges, 2, 3)
        self.lst_layers = QListWidget()
        self.lst_layers.setMaximumHeight(120)
        self.chk_others = QCheckBox("Other nets' copper too (eddy currents)")
        self.chk_others.setChecked(s.others)
        self._peec_form = f
        f.addRow("Copper model", self.cmb_engine)
        f.addRow("Max cell size", self.spin_max)
        f.addRow("Cell size", self.spin_cell)
        f.addRow("Skin effect", self.cmb_skin)
        f.addRow("Copper around the pads", self.spin_margin)
        f.addRow("Move the edges", edges)
        f.addRow("Layers", self.lst_layers)
        f.addRow(self.chk_others)
        tip(f, self.chk_others, "Model the copper of every other net in the region as well: "
                                "a ground pour round the loop or under it, neighbouring "
                                "traces. The loop induces eddy currents in it, which lower its "
                                "inductance and raise its resistance as the frequency goes up. "
                                "More copper is slower to solve. Unticked: the loop's nets "
                                "only.")
        tip(f, self.cmb_engine, "Bars: each layer's copper as bars on a grid that is fine "
                                "along the loop's copper and coarse away from it, on every "
                                "layer; the board's thickness costs nothing, so a thin core "
                                "between the outer layers is modelled as it is. Bars, "
                                "fixed grid: the same bars on one uniform grid, the "
                                "classical model, to compare with the adaptive one. Voxels "
                                "(PyPEEC, installed separately): a uniform grid through "
                                "the board's thickness too.")
        tip(f, self.spin_max, "Adaptive bars: the largest cell, away from the loop's copper. "
                              "Along its edges (and under and over them on the other layers) "
                              "the cells are an eighth of this, finer still along narrow "
                              "tracks (two cells across) and over a core thinner than that; "
                              "they grow from there up to this size. Smaller is more "
                              "accurate and slower.")
        tip(f, self.spin_cell, "Fixed-grid bars: every cell's side, the same everywhere (the "
                               "classical model, to compare with the adaptive one). Voxels: "
                               "every voxel's side in the board plane, made smaller than the "
                               "narrowest gap between the loop's nets. Smaller is more "
                               "accurate and slower.")
        tip(f, self.cmb_skin, "Bars only: the current's crowding through the copper's "
                              "thickness, to the faces where a trace and the plane under it "
                              "face each other (skin and proximity effect). Each bar is split "
                              "into thin layers at both faces and a core. The skin depth is "
                              "66 µm at 1 MHz and 6.6 µm at 100 MHz, so for 35 µm copper it "
                              "matters from a few MHz up: the resistance rises and, over a "
                              "thin core, the inductance drops by a few per cent. Off, the "
                              "current still crowds across the copper's width and into "
                              "other nets' copper (eddy currents); only its spread through "
                              "the thickness is taken as uniform. On takes about three "
                              "times as long.")
        tip(f, self.spin_margin, "The copper modelled: the box round the loop parts', probes' "
                                 "and capacitors' pads, this much bigger on every side")
        tip(f, edges, "Move each edge of the area solved (drawn in the 3D view) by hand, "
                      "after it is grown to keep the loop's copper joined: left, right, top "
                      "and bottom as in the PCB editor. Positive takes in more copper on "
                      "that side, negative less. An edge that cuts the copper joining the "
                      "loop's pads apart leaves the loop open: the 3D view says so.")
        for sp, side in zip(self.spin_edges, ("left", "right", "top", "bottom")):
            sp.setToolTip(f"Move the area's {side} edge (as in the PCB editor) by this much: "
                          "positive takes in more copper, negative less")
        self.btn_edges.setToolTip("Put the area's edges back where the margin and the "
                                  "loop's copper put them")
        tip(f, self.lst_layers, "The copper layers modelled. None ticked: the outer layers the "
                                "loop's pads are on and the next layer inward from each, "
                                "where a surface loop's return current runs.")
        self.lbl_pypeec = QLabel()
        self.lbl_pypeec.setWordWrap(True)
        self.btn_pypeec = QPushButton("Install PyPEEC…")
        self.btn_pypeec.setToolTip("Install PyPEEC (and the packages it needs) into KiPI's "
                                   "environment with pip")
        self.btn_pypeec.clicked.connect(self._install_pypeec)
        f.addRow(self.lbl_pypeec)
        f.addRow(self.btn_pypeec)
        note = QLabel("PEEC solves the copper between the pads quasi-magnetostatically: "
                      "resistance and inductance, with the couplings between every pair of "
                      "pads and the eddy currents in the copper around, but no capacitance "
                      "between conductors. Bars follow FastHenry (Kamon, Tsuk and White, "
                      "1994); voxels are PyPEEC's (T. Guillod). Unlike AC mode's two-face "
                      "model of one rail against one ground, it takes a loop across any "
                      "number of nets.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #999;")
        f.addRow(note)
        self.spin_cell.valueChanged.connect(self._settings_changed)
        self.spin_max.valueChanged.connect(self._settings_changed)
        self.spin_margin.valueChanged.connect(self._settings_changed)
        for sp in self.spin_edges:
            sp.valueChanged.connect(self._settings_changed)
        self.btn_edges.clicked.connect(self._reset_edges)
        self.lst_layers.itemChanged.connect(self._settings_changed)
        self.chk_others.toggled.connect(self._settings_changed)
        self.cmb_engine.currentIndexChanged.connect(self._settings_changed)
        self.cmb_skin.currentIndexChanged.connect(self._settings_changed)
        self._show_pypeec()
        return w

    def _show_pypeec(self):
        ok = available()
        self.lbl_pypeec.setText("PyPEEC is installed." if ok else
                                f"PyPEEC is not installed. Loop impedance needs it: install "
                                f"it here, tick it in KiPI's setup, or run {INSTALL_HINT}.")
        self.lbl_pypeec.setStyleSheet("color: #999;" if ok else "color: #ff8080;")
        bars = self.setup.loop.engine != "pypeec"
        self.lbl_pypeec.setVisible(not bars)
        self.btn_pypeec.setVisible(not ok and not bars)
        self.cmb_skin.setEnabled(bars)
        adaptive = self.setup.loop.engine == "bars"
        self._peec_form.setRowVisible(self.spin_max, adaptive)
        self._peec_form.setRowVisible(self.spin_cell, not adaptive)

    def _install_pypeec(self):
        import importlib

        from kipi.gui import pardiso_setup
        from kipi.launcher import deps
        error = pardiso_setup._run_pip(
            self, "Installing PyPEEC…",
            lambda inst: inst.install(packages=[deps.PYPEEC], options=pardiso_setup.PIP_OPTIONS))
        importlib.invalidate_caches()
        if error:
            QMessageBox.warning(self, "KiPI", f"PyPEEC could not be installed: {error}")
        self._show_pypeec()
        self._on_changed()

    def _fill_layers(self):
        self.lst_layers.blockSignals(True)
        self.lst_layers.clear()
        if self.snapshot is not None:
            for c in sorted(self.snapshot.stackup.copper, key=lambda c: c.index):
                it = QListWidgetItem(c.name)
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if c.name in self.setup.loop.layers
                                 else Qt.Unchecked)
                self.lst_layers.addItem(it)
        self.lst_layers.blockSignals(False)

    def _settings_changed(self, *_):
        s = self.setup.loop
        s.f_start_hz = self.spin_fstart.value() * 1e3
        s.f_stop_hz = self.spin_fstop.value() * 1e6
        s.points_per_decade = self.spin_ppd.value()
        s.solves_per_decade = self.spin_spd.value()
        s.caps = self.chk_caps.isChecked()
        s.cap_radius_mm = self.spin_radius.value()
        s.cap_capacitance = self.chk_whole.isChecked()
        s.cell_mm = self.spin_cell.value()
        s.max_cell_mm = self.spin_max.value()
        s.margin_mm = self.spin_margin.value()
        s.extend_mm = [sp.value() for sp in self.spin_edges]
        s.others = self.chk_others.isChecked()
        s.engine = self.cmb_engine.currentData() or "bars"
        s.slices = int(self.cmb_skin.currentData() or 1)
        self._show_pypeec()
        s.layers = [self.lst_layers.item(i).text() for i in range(self.lst_layers.count())
                    if self.lst_layers.item(i).checkState() == Qt.Checked]
        self.spin_radius.setEnabled(s.caps)
        self.chk_whole.setEnabled(s.caps)
        self._on_changed()

    def _reset_edges(self):
        """The area's edges back where the margin and the loop's copper put them."""
        for sp in self.spin_edges:
            sp.blockSignals(True)
            sp.setValue(0.0)
            sp.blockSignals(False)
        self._settings_changed()

    def _set_skin(self, slices: int):
        """Show ``slices`` (layers through the copper) in the skin-effect choice; a count
        the choices lack (from a setup file) is added."""
        i = self.cmb_skin.findData(int(slices))
        if i < 0:
            self.cmb_skin.addItem(f"On: {int(slices)} layers through the copper", int(slices))
            i = self.cmb_skin.count() - 1
        self.cmb_skin.setCurrentIndex(i)

    def _load_settings(self):
        s = self.setup.loop
        for wdg, v in ((self.spin_fstart, s.f_start_hz / 1e3),
                       (self.spin_fstop, s.f_stop_hz / 1e6),
                       (self.spin_ppd, s.points_per_decade), (self.spin_spd, s.solves_per_decade),
                       (self.spin_radius, s.cap_radius_mm), (self.spin_cell, s.cell_mm),
                       (self.spin_max, s.max_cell_mm), (self.spin_margin, s.margin_mm),
                       *zip(self.spin_edges, s.extend_mm)):
            wdg.blockSignals(True)
            wdg.setValue(v)
            wdg.blockSignals(False)
        for chk, on in ((self.chk_caps, s.caps), (self.chk_whole, s.cap_capacitance),
                        (self.chk_others, s.others)):
            chk.blockSignals(True)
            chk.setChecked(on)
            chk.blockSignals(False)
        self.cmb_engine.blockSignals(True)
        self.cmb_engine.setCurrentIndex(max(0, self.cmb_engine.findData(s.engine)))
        self.cmb_engine.blockSignals(False)
        self.cmb_skin.blockSignals(True)
        self._set_skin(s.slices)
        self.cmb_skin.blockSignals(False)
        self.spin_radius.setEnabled(s.caps)
        self.chk_whole.setEnabled(s.caps)
        self._show_pypeec()
        self._fill_layers()

    # ------------------------------------------------------------------ data
    def nets(self) -> List[str]:
        return list(self._nets)

    def set_board(self, snap: BoardSnapshot, setup: PISetup):
        self.snapshot = snap
        self.setup = setup
        self._load_settings()
        self.clear_results()
        self.setEnabled(True)
        self.reload()

    def set_nets(self, nets: List[str]):
        """Nets offered in the pin pickers (the ones ticked in the Board panel)."""
        if self.snapshot is None:
            return
        order = {n: i for i, n in enumerate(sorted_nets(self.snapshot))}
        nets = sorted(set(nets), key=lambda n: order.get(n, len(order)))
        if nets == self._nets:
            return
        self._nets = nets
        self.reload()

    def reload(self):
        """Refill everything from the setup (another panel may have edited the shared
        capacitor models)."""
        for il in self._lists():
            il.editor.refresh_nets(self._nets)
        for il in self._lists():
            il.reload()
        self._show_pypeec()
        self._on_changed()

    def _on_changed(self):
        self.setup_changed.emit()
        errors = validate_loop(self.setup)
        self.lbl_errors.setText("\n".join(f"• {e}" for e in errors))
        self.btn_solve.setEnabled(not errors)
        self._size_gen += 1                     # a size worked out before is stale now
        if errors or self.snapshot is None or self.setup.loop.engine == "pypeec":
            self._size_timer.stop()
            self.lbl_size.setText("")
        else:
            self._size_timer.start()

    def _estimate_size(self):
        """The model's size, worked out in a thread on a copy of the setup."""
        if self._size_job is not None and self._size_job.isRunning():
            self._size_timer.start()            # one at a time: try again shortly
            return
        self.lbl_size.setStyleSheet("color: #999;")
        self.lbl_size.setText("Model size: working it out…")
        job = _SizeJob(self.snapshot, copy.deepcopy(self.setup), self._size_gen)
        job.done.connect(self._show_size)
        self._size_job = job
        job.start()

    def _show_size(self, gen: int, est, error: str):
        if gen != self._size_gen:
            return                              # the setup changed meanwhile
        if est is None:
            self.lbl_size.setText(f"Model size: {error}" if error else "")
            self.lbl_size.setStyleSheet("color: #999;")
            return
        self.lbl_size.setText(f"Model size: {est.text()}")
        self.lbl_size.setStyleSheet("" if est.fits else "color: #ff8080;")

    def set_busy(self, busy: bool, queued: bool = False):
        self.btn_solve.setEnabled(not busy and not self.lbl_errors.text())
        self.btn_solve.setText(("Queued…" if queued else "Solving…") if busy else "Solve loop")

    # ------------------------------------------------------------------ new items
    def _first_net(self) -> Optional[str]:
        if not self._nets:
            self.lbl_errors.setText("• Tick nets in the Board panel first")
            return None
        return self._nets[0]

    def _new_cap(self):
        return new_cap(self.setup)

    def _models_from_values(self):
        if self.snapshot is not None and models_from_values(self, self.snapshot, self.setup,
                                                            self._nets):
            self.cap_list.reload()
            self._on_changed()

    def _new_part(self):
        net = self._first_net()
        if net is None:
            return None
        link = new_link(self.snapshot, self.setup, self._nets, net)
        link.name = _unique(link.name, [p.name for p in self.setup.loop.parts])
        return LoopPart(link)

    def _new_probe(self):
        """A probe on the busiest part with pins on a ground and another ticked net (a
        low-side FET, say), from that net to the ground."""
        net = self._first_net()
        if net is None:
            return None
        kinds = classify_nets(self.snapshot)
        gnd = next((n for n in self._nets if kinds.get(n) == "ground"), None)
        others = [n for n in self._nets if n != gnd] or [net]
        plus = minus = None
        if gnd is not None:
            on_gnd = {r for r, _, _ in parts_on_net(self.snapshot, gnd)}
            for n in others:
                ref = next((r for r, _, _ in parts_on_net(self.snapshot, n) if r in on_gnd),
                           None)
                if ref:
                    plus, minus = PinRef(ref, n), PinRef(ref, gnd)
                    break
        if plus is None:
            parts = parts_on_net(self.snapshot, net)
            ref = parts[0][0] if parts else ""
            plus = minus = PinRef(ref, net)
        return LoopProbe(_unique(plus.ref or "P1", [p.name for p in self.setup.loop.probes]),
                         plus, minus)

    @staticmethod
    def _describe_part(k: LoopPart) -> str:
        link = k.link
        if k.state == "on":
            what = (f"SPICE {link.spice.subckt}" if link.uses_spice else
                    f"{link.resistance * 1e3:g} mΩ" + (f", {link.esl_h * 1e9:g} nH"
                                                       if link.esl_h else ""))
        else:
            what = dict(PART_STATES)[k.state].lower()
        return f"{link.name}: {link.side_a.net} ↔ {link.side_b.net} ({what})"

    @staticmethod
    def _describe_probe(p: LoopProbe) -> str:
        plus = f"{p.plus.label()} {p.plus.net}" if p.plus else "?"
        minus = f"{p.minus.label()} {p.minus.net}" if p.minus else "?"
        return f"{p.name}: + {plus}, − {minus}"

    # ------------------------------------------------------------------ results
    def clear_results(self):
        self.result = None
        self.tbl.setRowCount(0)
        self.cmb_view.blockSignals(True)
        self.cmb_view.clear()
        self.cmb_view.blockSignals(False)
        self.txt_notes.clear()
        self._show_fields_row(False)
        self.result_selected.emit(None)
        self.fields_changed.emit()

    def show_error(self, message: str):
        self.txt_notes.setText(f'<span style="color:#ff7070"><b>Cannot solve:</b><br>'
                               f'{html.escape(message).replace(chr(10), "<br>")}</span>')

    def show_result(self, result):
        self.result = result
        self.cmb_view.blockSignals(True)
        self.cmb_view.clear()
        self.cmb_view.addItem("Per probe", None)
        if len(result.probes) > 1:
            for f in result.solved_freqs:
                self.cmb_view.addItem(f"Z matrix at {_eng_hz(f)}", f)
        self.cmb_view.blockSignals(False)
        self._fill_table()
        self.txt_notes.setText("<br>".join(html.escape(n) for n in
                                           [*result.summary_lines(), *result.notes]))
        self._fill_fields()
        self.result_selected.emit(result)

    def _fill_table(self, *_):
        r = self.result
        if r is None:
            return
        f = self.cmb_view.currentData()
        if f is None:
            lo, hi = r.solved_freqs[0], r.solved_freqs[-1]
            heads = ["Probe", f"L at {_eng_hz(lo)}", f"R at {_eng_hz(lo)}",
                     f"L at {_eng_hz(hi)}", f"R at {_eng_hz(hi)}"]
            rows = [[p, _eng(r.l_h(i, lo), "H", 3), _eng(r.r_ohm(i, lo), "Ω", 3),
                     _eng(r.l_h(i, hi), "H", 3), _eng(r.r_ohm(i, hi), "Ω", 3)]
                    for i, p in enumerate(r.probes)]
        else:
            k = int(np.argmin(np.abs(np.log(r.freqs / f))))
            z = r.z[k]
            w = 2 * np.pi * r.freqs[k]
            heads = ["Z (R + jωL)", *r.probes]
            rows = [[p, *(f"{_eng(z[i, j].real, 'Ω', 3)} + jω·{_eng(z[i, j].imag / w, 'H', 3)}"
                          for j in range(len(r.probes)))] for i, p in enumerate(r.probes)]
        self.tbl.setColumnCount(len(heads))
        self.tbl.setHorizontalHeaderLabels(heads)
        self.tbl.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                self.tbl.setItem(i, j, QTableWidgetItem(text))

    # ------------------------------------------------------------------ fields
    def _show_fields_row(self, on: bool):
        self.chk_fields.setVisible(on)
        self.lst_fields.setVisible(on)

    def _fill_fields(self):
        from kipi.loop.viz import field_choices
        choices = field_choices(self.result)
        self._show_fields_row(bool(choices))
        self.lst_fields.blockSignals(True)
        self.lst_fields.clear()
        # The top layer at the highest frequency, of the first probe, to start with.
        first = next((k for k, _ in reversed(choices)
                      if k.split("|")[:2] == choices[0][0].split("|")[:2]), None)
        for key, text in choices:
            it = QListWidgetItem(text)
            it.setData(Qt.UserRole, key)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if key == first else Qt.Unchecked)
            self.lst_fields.addItem(it)
        self.lst_fields.blockSignals(False)
        self.lst_fields.setEnabled(self.chk_fields.isChecked())
        self.fields_changed.emit()

    def _fields_toggled(self, on: bool):
        self.lst_fields.setEnabled(on)
        self.fields_changed.emit()

    def fields_overlay(self):
        """The current density ticked, for the 3D view (None: off)."""
        if self.result is None or not self.chk_fields.isChecked():
            return None
        from kipi.loop.viz import field_overlay
        keys = [self.lst_fields.item(i).data(Qt.UserRole)
                for i in range(self.lst_fields.count())
                if self.lst_fields.item(i).checkState() == Qt.Checked]
        return field_overlay(self.result, keys)

    def held_results(self) -> Dict[str, object]:
        return {} if self.result is None else {"loop": self.result}
