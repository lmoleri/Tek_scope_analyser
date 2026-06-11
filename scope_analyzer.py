#!/usr/bin/env python3
"""
Tek Scope Analyzer — browse Tektronix .wfm waveforms event by event.

Usage:
    python3 scope_analyzer.py [file1.wfm file2.wfm ...]

With no arguments, all .wfm files found in ./Waveforms_data are loaded.
Each file is shown as one channel; FastFrame acquisitions are browsed one
frame (trigger event) at a time with the arrow keys or the slider.
"""

import datetime
import glob
import os
import re
import sys

import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore, QtWidgets

from tekwfm import TekWfm, WfmReadError

# Tektronix-like channel colors, keyed by channel number found in the filename
CHANNEL_COLORS = {1: '#ffd60a', 2: '#36c5f0', 3: '#ff4fa3', 4: '#3ddc84'}
EXTRA_COLORS = ['#ff8c42', '#b78bff', '#7ad7c4', '#e6e6e6']

pg.setConfigOptions(antialias=False, background='#15191e', foreground='#c9ced4')


class Channel:
    """One loaded .wfm file plus its display state."""

    def __init__(self, path, fallback_color):
        self.path = os.path.abspath(path)
        self.wfm = TekWfm(path)
        base = os.path.basename(path)
        m = re.search(r'ch[ _-]?(\d+)', base, re.IGNORECASE)
        if m:
            self.name = f'ch{m.group(1)}'
            self.color = CHANNEL_COLORS.get(int(m.group(1)), fallback_color)
        else:
            self.name = os.path.splitext(base)[0][:24]
            self.color = fallback_color
        self.t = self.wfm.time()
        self.visible = True
        self.curve = None          # pg.PlotDataItem, recreated on layout changes

        # Baseline window: the first 80 % of the pre-trigger samples, or the
        # first 5 % of the record if there is no usable pre-trigger.
        n_pre = int(np.searchsorted(self.t, 0.0))
        if n_pre >= 50:
            self._base_slice = slice(0, max(int(n_pre * 0.8), 50))
        else:
            self._base_slice = slice(0, max(int(0.05 * len(self.t)), 50))

    def measurements(self, event):
        """Basic per-event numbers: baseline, noise RMS, min, max, amplitude."""
        v = self.wfm.volts(event)
        base = v[self._base_slice]
        baseline = float(base.mean())
        noise = float(base.std())
        vmin, vmax = float(v.min()), float(v.max())
        up, down = vmax - baseline, vmin - baseline
        ampl = up if abs(up) >= abs(down) else down
        return baseline, noise, vmin, vmax, ampl


class MainWindow(QtWidgets.QMainWindow):
    MEAS_COLS = ('Channel', 'Baseline', 'RMS noise', 'Min', 'Max', 'Amplitude')

    def __init__(self, paths=()):
        super().__init__()
        self.setWindowTitle('Tek Scope Analyzer')
        self.resize(1280, 800)
        self.setAcceptDrops(True)

        self.channels = []
        self.event = 0           # current event, 0-based
        self.plots = []
        self.trig_lines = []

        self._build_ui()
        self._build_shortcuts()
        if paths:
            self.load_files(paths)

    # ------------------------------------------------------------------- UI

    def _build_ui(self):
        splitter = QtWidgets.QSplitter()
        self.setCentralWidget(splitter)

        # Left control panel
        panel = QtWidgets.QWidget()
        panel.setMinimumWidth(330)
        panel.setMaximumWidth(420)
        pl = QtWidgets.QVBoxLayout(panel)

        btn_row = QtWidgets.QHBoxLayout()
        open_btn = QtWidgets.QPushButton('Open WFM…')
        open_btn.clicked.connect(self.open_dialog)
        clear_btn = QtWidgets.QPushButton('Clear')
        clear_btn.clicked.connect(self.clear_files)
        btn_row.addWidget(open_btn)
        btn_row.addWidget(clear_btn)
        pl.addLayout(btn_row)

        chan_group = QtWidgets.QGroupBox('Channels')
        cl = QtWidgets.QVBoxLayout(chan_group)
        self.chan_list = QtWidgets.QListWidget()
        self.chan_list.setMaximumHeight(130)
        self.chan_list.itemChanged.connect(self._channel_toggled)
        cl.addWidget(self.chan_list)
        pl.addWidget(chan_group)

        nav_group = QtWidgets.QGroupBox('Event')
        nl = QtWidgets.QGridLayout(nav_group)
        self.prev_btn = QtWidgets.QPushButton('◀')
        self.next_btn = QtWidgets.QPushButton('▶')
        self.prev_btn.clicked.connect(lambda: self.set_event(self.event - 1))
        self.next_btn.clicked.connect(lambda: self.set_event(self.event + 1))
        self.event_spin = QtWidgets.QSpinBox()
        self.event_spin.setRange(1, 1)
        self.event_spin.valueChanged.connect(lambda v: self.set_event(v - 1))
        self.count_label = QtWidgets.QLabel('/ 0')
        nl.addWidget(self.prev_btn, 0, 0)
        nl.addWidget(self.event_spin, 0, 1)
        nl.addWidget(self.count_label, 0, 2)
        nl.addWidget(self.next_btn, 0, 3)
        self.event_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.event_slider.setRange(1, 1)
        self.event_slider.valueChanged.connect(lambda v: self.set_event(v - 1))
        nl.addWidget(self.event_slider, 1, 0, 1, 4)
        self.trig_label = QtWidgets.QLabel('Trigger: —')
        self.dt_label = QtWidgets.QLabel('Δt from previous: —')
        nl.addWidget(self.trig_label, 2, 0, 1, 4)
        nl.addWidget(self.dt_label, 3, 0, 1, 4)
        pl.addWidget(nav_group)

        disp_group = QtWidgets.QGroupBox('Display')
        dl = QtWidgets.QVBoxLayout(disp_group)
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.addWidget(QtWidgets.QLabel('Layout:'))
        self.stacked_radio = QtWidgets.QRadioButton('Stacked')
        self.overlay_radio = QtWidgets.QRadioButton('Overlay')
        self.stacked_radio.setChecked(True)
        self.stacked_radio.toggled.connect(lambda _: self.rebuild_plots())
        mode_row.addWidget(self.stacked_radio)
        mode_row.addWidget(self.overlay_radio)
        mode_row.addStretch(1)
        dl.addLayout(mode_row)
        self.trig_check = QtWidgets.QCheckBox('Show trigger (t = 0)')
        self.trig_check.setChecked(True)
        self.trig_check.toggled.connect(self._toggle_trigger_lines)
        dl.addWidget(self.trig_check)
        self.autoy_check = QtWidgets.QCheckBox('Auto Y scale per event')
        self.autoy_check.setChecked(True)
        dl.addWidget(self.autoy_check)
        reset_btn = QtWidgets.QPushButton('Reset zoom (R)')
        reset_btn.clicked.connect(self.reset_zoom)
        dl.addWidget(reset_btn)
        pl.addWidget(disp_group)

        meas_group = QtWidgets.QGroupBox('Measurements (this event)')
        ml = QtWidgets.QVBoxLayout(meas_group)
        self.meas_table = QtWidgets.QTableWidget(0, len(self.MEAS_COLS))
        self.meas_table.setMinimumHeight(140)
        self.meas_table.setHorizontalHeaderLabels(self.MEAS_COLS)
        self.meas_table.verticalHeader().setVisible(False)
        self.meas_table.setEditTriggers(QtWidgets.QTableWidget.NoEditTriggers)
        self.meas_table.setSelectionMode(QtWidgets.QTableWidget.NoSelection)
        ml.addWidget(self.meas_table)
        pl.addWidget(meas_group)
        pl.setStretchFactor(meas_group, 1)

        # Plot area
        self.glw = pg.GraphicsLayoutWidget()
        splitter.addWidget(panel)
        splitter.addWidget(self.glw)
        splitter.setStretchFactor(1, 1)

        self.statusBar().showMessage(
            'Open .wfm files (or drop them here) to begin')
        self._mouse_proxy = pg.SignalProxy(
            self.glw.scene().sigMouseMoved, rateLimit=30, slot=self._on_mouse)

    def _build_shortcuts(self):
        binds = (
            (QtCore.Qt.Key_Left, lambda: self.set_event(self.event - 1)),
            (QtCore.Qt.Key_Right, lambda: self.set_event(self.event + 1)),
            (QtCore.Qt.Key_PageUp, lambda: self.set_event(self.event - 10)),
            (QtCore.Qt.Key_PageDown, lambda: self.set_event(self.event + 10)),
            (QtCore.Qt.Key_Home, lambda: self.set_event(0)),
            (QtCore.Qt.Key_End, lambda: self.set_event(self.n_events() - 1)),
            (QtCore.Qt.Key_R, self.reset_zoom),
        )
        for key, slot in binds:
            QtWidgets.QShortcut(key, self, activated=slot)

    # ------------------------------------------------------------ file I/O

    def open_dialog(self):
        start = os.path.dirname(self.channels[-1].path) if self.channels \
            else os.path.dirname(os.path.abspath(__file__))
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, 'Open Tektronix waveform(s)', start,
            'Tektronix waveforms (*.wfm);;All files (*)')
        if paths:
            self.load_files(paths)

    def clear_files(self):
        self.channels.clear()
        self.chan_list.clear()
        self.event = 0
        self.rebuild_plots()
        self._update_nav_widgets()
        self.statusBar().showMessage('Cleared')

    def load_files(self, paths):
        loaded, errors = [], []
        for path in paths:
            ap = os.path.abspath(path)
            if any(c.path == ap for c in self.channels):
                continue
            try:
                ch = Channel(path, EXTRA_COLORS[len(self.channels)
                                                % len(EXTRA_COLORS)])
            except (WfmReadError, OSError) as exc:
                errors.append(str(exc))
                continue
            self.channels.append(ch)
            loaded.append(ch)

        for ch in loaded:
            item = QtWidgets.QListWidgetItem(
                f'{ch.name}  —  {ch.wfm.frames} ev × {ch.wfm.record_len:,} pts')
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked)
            item.setForeground(pg.mkColor(ch.color))
            item.setToolTip(f'{ch.path}\n'
                            f'{ch.wfm.sample_rate:.4g} S/s, '
                            f'{ch.wfm.frames} frame(s)')
            item.setData(QtCore.Qt.UserRole, ch.path)
            self.chan_list.addItem(item)

        self.event = min(self.event, max(self.n_events() - 1, 0))
        self.rebuild_plots()
        self._update_nav_widgets()
        msg = f'Loaded {len(loaded)} file(s), {self.n_events()} event(s)'
        if errors:
            msg += f' — {len(errors)} failed'
            QtWidgets.QMessageBox.warning(self, 'Load errors',
                                          '\n\n'.join(errors))
        self.statusBar().showMessage(msg)

    def dragEnterEvent(self, ev):
        if any(u.toLocalFile().lower().endswith('.wfm')
               for u in ev.mimeData().urls()):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        paths = [u.toLocalFile() for u in ev.mimeData().urls()
                 if u.toLocalFile().lower().endswith('.wfm')]
        if paths:
            self.load_files(paths)

    # ------------------------------------------------------------- plotting

    def n_events(self):
        return max((c.wfm.frames for c in self.channels), default=0)

    def visible_channels(self):
        return [c for c in self.channels if c.visible]

    def rebuild_plots(self):
        """Recreate the plot layout (called on load/clear/visibility/mode)."""
        self.glw.clear()
        self.plots = []
        self.trig_lines = []
        for ch in self.channels:
            ch.curve = None
        vis = self.visible_channels()
        if not vis:
            return

        overlay = self.overlay_radio.isChecked()
        if overlay:
            p = self.glw.addPlot()
            p.addLegend(offset=(10, 10))
            p.setLabel('left', 'Voltage', units='V')
            p.setLabel('bottom', 'Time', units='s')
            p.showGrid(x=True, y=True, alpha=0.25)
            self.plots = [p]
            for ch in vis:
                ch.curve = p.plot(pen=pg.mkPen(ch.color, width=1), name=ch.name)
        else:
            for row, ch in enumerate(vis):
                p = self.glw.addPlot(row=row, col=0)
                p.setLabel('left', ch.name, units='V',
                           color=ch.color, **{'font-size': '11pt'})
                p.showGrid(x=True, y=True, alpha=0.25)
                if self.plots:
                    p.setXLink(self.plots[0])
                if row < len(vis) - 1:
                    p.hideAxis('bottom')
                self.plots.append(p)
                ch.curve = p.plot(pen=pg.mkPen(ch.color, width=1))
            self.plots[-1].setLabel('bottom', 'Time', units='s')

        for ch in vis:
            ch.curve.setDownsampling(auto=True, method='peak')
            ch.curve.setClipToView(True)
        for p in self.plots:
            line = pg.InfiniteLine(0.0, angle=90, movable=False,
                                   pen=pg.mkPen('#8a93a0', width=1,
                                                style=QtCore.Qt.DashLine))
            line.setVisible(self.trig_check.isChecked())
            p.addItem(line, ignoreBounds=True)
            self.trig_lines.append(line)

        self.update_event_display()
        self.reset_zoom()

    def reset_zoom(self):
        """Show the full record on X and auto-fit Y.

        autoRange() alone cannot do this: with clipToView the curves report
        bounds of the already-clipped view, so the X range never expands.
        """
        vis = [c for c in self.visible_channels() if c.curve is not None]
        if not vis or not self.plots:
            return
        t0 = min(float(c.t[0]) for c in vis)
        t1 = max(float(c.t[-1]) for c in vis)
        for p in self.plots:
            p.setXRange(t0, t1, padding=0.02)
            p.getViewBox().enableAutoRange(y=True)

    def _toggle_trigger_lines(self, on):
        for line in self.trig_lines:
            line.setVisible(on)

    def _channel_toggled(self, item):
        path = item.data(QtCore.Qt.UserRole)
        for ch in self.channels:
            if ch.path == path:
                ch.visible = item.checkState() == QtCore.Qt.Checked
        self.rebuild_plots()

    # -------------------------------------------------------- event display

    def set_event(self, idx):
        n = self.n_events()
        if n == 0:
            return
        idx = max(0, min(idx, n - 1))
        if idx == self.event:
            self._sync_nav_widgets()
            return
        self.event = idx
        self._sync_nav_widgets()
        self.update_event_display()

    def _sync_nav_widgets(self):
        for w in (self.event_spin, self.event_slider):
            w.blockSignals(True)
            w.setValue(self.event + 1)
            w.blockSignals(False)

    def _update_nav_widgets(self):
        n = max(self.n_events(), 1)
        for w in (self.event_spin, self.event_slider):
            w.blockSignals(True)
            w.setRange(1, n)
            w.setValue(self.event + 1)
            w.blockSignals(False)
        self.count_label.setText(f'/ {self.n_events()}')
        self.update_event_display()

    def update_event_display(self):
        """Push the current event's data into curves, info labels and table."""
        ev = self.event
        for ch in self.visible_channels():
            if ch.curve is None:
                continue
            if ev < ch.wfm.frames:
                ch.curve.setData(ch.t, ch.wfm.volts(ev))
            else:
                ch.curve.setData([], [])
        if self.autoy_check.isChecked():
            for p in self.plots:
                p.getViewBox().enableAutoRange(y=True)
        self._update_info_labels()
        self._update_measurements()

    def _update_info_labels(self):
        ref = next((c for c in self.visible_channels()
                    if self.event < c.wfm.frames), None)
        if ref is None:
            self.trig_label.setText('Trigger: —')
            self.dt_label.setText('Δt from previous: —')
            return
        w, ev = ref.wfm, self.event
        stamp = datetime.datetime.fromtimestamp(int(w.gmt_sec[ev]))
        frac = min(max(float(w.frac_sec[ev]), 0.0), 0.999999)
        self.trig_label.setText(
            f'Trigger: {stamp:%Y-%m-%d %H:%M:%S}.{int(frac * 1e6):06d}')
        if ev > 0 and ev < w.frames:
            dt = w.trigger_epoch(ev) - w.trigger_epoch(ev - 1)
            self.dt_label.setText(f'Δt from previous: {pg.siFormat(dt, suffix="s")}')
        else:
            self.dt_label.setText('Δt from previous: —')

    def _update_measurements(self):
        vis = [c for c in self.visible_channels() if self.event < c.wfm.frames]
        self.meas_table.setRowCount(len(vis))
        for row, ch in enumerate(vis):
            vals = ch.measurements(self.event)
            name_item = QtWidgets.QTableWidgetItem(ch.name)
            name_item.setForeground(pg.mkColor(ch.color))
            self.meas_table.setItem(row, 0, name_item)
            for col, val in enumerate(vals, start=1):
                self.meas_table.setItem(
                    row, col,
                    QtWidgets.QTableWidgetItem(pg.siFormat(val, suffix='V')))
        self.meas_table.resizeColumnsToContents()

    # --------------------------------------------------------------- cursor

    def _on_mouse(self, args):
        pos = args[0]
        for p in self.plots:
            if p.sceneBoundingRect().contains(pos):
                mp = p.getViewBox().mapSceneToView(pos)
                self.statusBar().showMessage(
                    f't = {pg.siFormat(mp.x(), suffix="s")}    '
                    f'V = {pg.siFormat(mp.y(), suffix="V")}')
                return


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName('Tek Scope Analyzer')
    paths = sys.argv[1:]
    if not paths:
        default_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   'Waveforms_data')
        paths = sorted(glob.glob(os.path.join(default_dir, '*.wfm')))
    win = MainWindow(paths)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
