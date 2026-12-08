"""Loop impedance over frequency at every probe: the loop inductance Im(Z)/ω and its
resistance Re(Z), or, with the capacitors' capacitance in the loop, |Z| and R."""

from __future__ import annotations

from typing import Optional

import numpy as np
from qtpy.QtWidgets import QLabel, QVBoxLayout, QWidget

from kipi.ac.gui.plot import COLORS, _eng, _eng_hz, _eng_ohms

EMPTY = "Solve the loop in Loop mode to see its inductance and resistance here."


class LoopPlot(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
        from matplotlib.figure import Figure
        self.figure = Figure(figsize=(6, 4), tight_layout=True)
        self.figure.patch.set_facecolor("#1e1e1e")
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.ax_l = self.figure.add_subplot(211)
        self.ax_r = self.figure.add_subplot(212, sharex=self.ax_l)
        self.lbl = QLabel(EMPTY, self)
        self.lbl.setStyleSheet("color: #999;")
        self.lbl.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(self.lbl)
        lay.addWidget(self.canvas, 1)
        self.result = None
        self._style()
        self.canvas.draw_idle()

    def _style(self):
        for ax in (self.ax_l, self.ax_r):
            ax.set_facecolor("#1e1e1e")
            for s in ax.spines.values():
                s.set_color("#888")
            ax.tick_params(colors="#ccc", which="both")
            ax.xaxis.label.set_color("#ccc")
            ax.yaxis.label.set_color("#ccc")
            ax.title.set_color("#ddd")

    def clear(self):
        self.result = None
        self.lbl.setText(EMPTY)
        for ax in (self.ax_l, self.ax_r):
            ax.clear()
        self._style()
        self.canvas.draw_idle()

    def set_result(self, result):
        from matplotlib.ticker import FuncFormatter
        self.result = result
        for ax in (self.ax_l, self.ax_r):
            ax.clear()
        self._style()
        f = result.freqs
        whole = bool(getattr(getattr(result.solved_setup, "loop", None), "cap_capacitance",
                             False))
        for i, name in enumerate(result.probes):
            color = COLORS[i % len(COLORS)]
            z = result.zii(i)
            if whole:
                self.ax_l.loglog(f, np.abs(z), color=color, lw=1.6, label=name)
            else:
                lh = z.imag / (2 * np.pi * f)
                self.ax_l.semilogx(f, np.where(lh > 0, lh * 1e9, np.nan), color=color, lw=1.6,
                                   label=name)
            self.ax_r.loglog(f, np.maximum(z.real, 1e-9), color=color, lw=1.6, label=name)
            for fs in result.solved_freqs:            # where the copper was solved
                k = int(np.argmin(np.abs(np.log(f / fs))))
                y = abs(z[k]) if whole else z[k].imag / (2 * np.pi * f[k]) * 1e9
                self.ax_l.plot([f[k]], [y], "o", color=color, ms=3)
        self.ax_l.set_ylabel("|Z|" if whole else "L (nH)")
        if whole:
            self.ax_l.yaxis.set_major_formatter(FuncFormatter(_eng_ohms))
        else:
            self.ax_l.set_ylim(bottom=0)
        self.ax_r.set_ylabel("R")
        self.ax_r.yaxis.set_major_formatter(FuncFormatter(_eng_ohms))
        self.ax_r.set_xlabel("Frequency")
        self.ax_r.xaxis.set_major_formatter(FuncFormatter(_eng_hz))
        self.ax_r.set_xlim(f[0], f[-1])
        for ax in (self.ax_l, self.ax_r):
            ax.grid(True, which="major", color="#555", lw=0.6)
            ax.grid(True, which="minor", color="#333", lw=0.4)
        self.ax_l.set_title("Loop " + ("impedance" if whole else "inductance") + " at "
                            + ", ".join(result.probes) + f" ({', '.join(result.nets)})",
                            fontsize=10)
        leg = self.ax_l.legend(loc="best", fontsize=8, facecolor="#2a2a2a", edgecolor="#555")
        for t in leg.get_texts():
            t.set_color("#ddd")
        top = result.solved_freqs[-1]
        self.lbl.setText("Dots: where the copper was solved (PEEC); in between, its R and L "
                         "are interpolated. " + "; ".join(
                             f"{p}: {_eng(result.l_h(i, top), 'H', 3)}, "
                             f"{_eng(result.r_ohm(i, top), 'Ω', 3)} at {_eng_hz(top)}"
                             for i, p in enumerate(result.probes)))
        self.canvas.draw_idle()
