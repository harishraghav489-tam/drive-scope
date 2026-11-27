#!/usr/bin/env python3
"""DriveScope — Live Storage Activity Monitor (PyQt6).
"""
import sys, os, re, time, json, threading
from collections import deque, defaultdict
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import (Qt, QTimer, QObject, pyqtSignal, QRect, QSize,
                          QPropertyAnimation, QEasingCurve)
from PyQt6.QtGui import (QColor, QFont, QPalette, QPainter, QPen, QBrush,
                         QLinearGradient, QAction, QShortcut, QKeySequence)
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                             QHBoxLayout, QGridLayout, QTableWidget,
                             QTableWidgetItem, QHeaderView, QLabel,
                             QProgressBar, QFrame, QScrollArea, QSizePolicy,
                             QSpacerItem)

APP_NAME = "DriveScope"
APP_VERSION = "v1.4.2"
ACCENT = QColor("#00e5ff")
INK = QColor("#f8faf2")
MUTED = QColor("#a8b2a8")
PANEL = QColor("#0f1720")
PANEL_2 = QColor("#162028")
BORDER = QColor("#1e3a4a")
GREEN = QColor("#10b981")
AMBER = QColor("#f59e0b")
RED = QColor("#ef4444")
BLUE = QColor("#3b82f6")
PURPLE = QColor("#a855f7")

FONT_NAME = "JetBrains Mono, Fira Code, monospace"
HEADER_FONT = QFont(FONT_NAME, 13, QFont.Weight.Bold)
MONO_FONT = QFont(FONT_NAME, 10)
MONO_SMALL = QFont(FONT_NAME, 9)


def human_bytes(n, suffix="B"):
    for unit in ("", "K", "M", "G", "T", "P"):
        if abs(n) < 1024:
            return f"{n:.1f} {unit}{'i' if unit else ''}{suffix}"
        n /= 1024
    return f"{n:.1f}E{suffix}"


def human_sec(s):
    m, s = divmod(int(s), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class DiskStats:
    """Read /proc/diskstats and compute per-device deltas."""
    def __init__(self):
        self.prev = {}
        self.prev_time = time.monotonic()

    def snapshot(self):
        now = time.monotonic()
        dt = max(now - self.prev_time, 0.001)
        self.prev_time = now
        result = {}
        try:
            with open("/proc/diskstats") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) < 14:
                        continue
                    major, minor, name = parts[0], parts[1], parts[2]
                    if int(minor) != 0:
                        continue
                    rd_sectors = int(parts[5]) * 512
                    wr_sectors = int(parts[7]) * 512
                    cur = {
                        "name": name,
                        "rd_bytes": rd_sectors,
                        "wr_bytes": wr_sectors,
                    }
                    prev = self.prev.get(name)
                    if prev:
                        cur["rd_bps"] = (cur["rd_bytes"] - prev["rd_bytes"]) / dt
                        cur["wr_bps"] = (cur["wr_bytes"] - prev["wr_bytes"]) / dt
                    else:
                        cur["rd_bps"] = 0.0
                        cur["wr_bps"] = 0.0
                    result[name] = cur
        except Exception:
            pass
        self.prev = result
        return result


class StorageModel(QObject):
    updated = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.disk = DiskStats()
        self.mounts = self._read_mounts()
        self.dev_temps = self._read_temps()
        self.proc_prev = {}
        self.proc_prev_time = time.monotonic()
        self.log_entries = deque(maxlen=200)
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _read_mounts(self):
        mounts = {}
        try:
            with open("/proc/mounts") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    dev, mp, fstype = parts[0], parts[1], parts[2]
                    if dev.startswith("/dev/") and mp.startswith("/"):
                        mounts[dev] = mp
        except Exception:
            pass
        return mounts

    def _read_temps(self):
        temps = {}
        tz_dir = Path("/sys/class/thermal")
        if tz_dir.exists():
            for zone in sorted(tz_dir.glob("thermal_zone*")):
                try:
                    ttype = (zone / "type").read_text().strip()
                    temp = int((zone / "temp").read_text().strip()) / 1000.0
                    temps[ttype] = temp
                except Exception:
                    continue
        return temps

    def _temp_for_device(self, dev_name):
        zones = sorted(self.dev_temps.values())
        idx_map = {"nvme0n1": 0, "sda": 1, "sdb": 2, "sdc": 3}
        idx = idx_map.get(dev_name, len(zones) - 1)
        if zones and 0 <= idx < len(zones):
            return zones[idx]
        return None

    def _proc_io_delta(self):
        now = time.monotonic()
        dt = max(now - self.proc_prev_time, 0.001)
        self.proc_prev_time = now
        procs = []
        try:
            for pid_dir in Path("/proc").iterdir():
                if not pid_dir.name.isdigit():
                    continue
                pid = int(pid_dir.name)
                try:
                    io = (pid_dir / "io").read_text()
                    rb = re.search(r"read_bytes:\s+(\d+)", io)
                    wb = re.search(r"write_bytes:\s+(\d+)", io)
                    cmdline = (pid_dir / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore").strip()
                    if not cmdline:
                        cmdline = f"[{pid_dir.name}]"
                    if not rb or not wb:
                        continue
                    cur_rb = int(rb.group(1))
                    cur_wb = int(wb.group(1))
                    prev = self.proc_prev.get(pid, (0, 0))
                    rps = max(0, (cur_rb - prev[0])) / dt
                    wps = max(0, (cur_wb - prev[1])) / dt
                    if rps < 1 and wps < 1:
                        self.proc_prev[pid] = (cur_rb, cur_wb)
                        continue
                    procs.append({
                        "pid": pid,
                        "name": cmdline[:60],
                        "rps": rps,
                        "wps": wps,
                    })
                    self.proc_prev[pid] = (cur_rb, cur_wb)
                except Exception:
                    continue
        except Exception:
            pass
        procs.sort(key=lambda p: p["rps"] + p["wps"], reverse=True)
        return procs[:8]

    def _loop(self):
        while self._running:
            snap = self.disk.snapshot()
            procs = self._proc_io_delta()
            self.updated.emit({"disks": snap, "procs": procs, "time": time.time()})
            time.sleep(1.0)

    def stop(self):
        self._running = False


class ThroughputChart(QWidget):
    """A scrolling sparkline chart for read/write MB/s."""
    def __init__(self, title, color, parent=None):
        super().__init__(parent)
        self.title = title
        self.color = color
        self.values = deque(maxlen=60)
        self.setMinimumHeight(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def push(self, value):
        self.values.append(value)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(10, 10, -10, -30)
        # background
        p.fillRect(rect, PANEL_2)
        p.setPen(BORDER)
        p.drawRect(rect)
        # title
        p.setPen(MUTED)
        p.setFont(MONO_SMALL)
        p.drawText(rect.left(), rect.top() + 14, self.title)
        if not self.values:
            return
        peak = max(self.values)
        ceiling = max(.01, peak)
        left, right = rect.left() + 52, rect.right() - 8
        top, base = rect.top() + 38, rect.bottom() - 8
        for fraction in (0, .5, 1):
            y = round(base - fraction * (base-top))
            p.setPen(BORDER)
            p.drawLine(left, y, right, y)
            p.setPen(MUTED)
            p.drawText(rect.left()+4, y+2, f"{ceiling*fraction:.2g}")
        p.setPen(QPen(self.color, 2))
        previous = None
        for i, value in enumerate(self.values):
            x = right - round((len(self.values)-1-i)*(right-left)/59)
            y = base - round(value/ceiling*(base-top))
            if previous:
                p.drawLine(*previous, x, y)
            previous = (x, y)
        p.setPen(MUTED)
        p.drawText(rect.left(), rect.bottom()+19, f"Current {self.values[-1]:.2f}   Peak {peak:.2f}")


class DriveScope(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — Live Storage Activity Monitor")
        self.resize(1280, 860)
        self.setStyleSheet(f"""
            QMainWindow {{ background-color: #0a0e12; }}
            QScrollArea, QScrollArea > QWidget > QWidget {{ background: {PANEL.name()}; }}
            QLabel {{ border: none; color: {INK.name()}; background: transparent; }}
            QTableWidget {{
                background-color: {PANEL.name()};
                color: {INK.name()};
                gridline-color: {BORDER.name()};
                border: 1px solid {BORDER.name()};
                font-family: {FONT_NAME};
                font-size: 10pt;
            }}
            QHeaderView::section {{
                background-color: {PANEL_2.name()};
                color: {MUTED.name()};
                border: 1px solid {BORDER.name()};
                padding: 4px;
                font-weight: bold;
            }}
            QProgressBar {{
                border: 1px solid {BORDER.name()};
                background: #0c141a;
                text-align: center;
                color: {INK.name()};
                font-size: 8pt;
            }}
            QProgressBar::chunk {{ background-color: {ACCENT.name()}; }}
        """)
        self.model = StorageModel()
        self.model.updated.connect(self._on_update)
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        self._tick()
        self.known = {}
        self.last_tasks = None
        self._log("Monitoring visible external storage")
        self.quit_key = QShortcut(QKeySequence("Q"), self)
        self.quit_key.activated.connect(self.close)
        self.model.start()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 16)
        root.setSpacing(10)

        # ---------- Header ----------
        header = QFrame()
        header.setObjectName("panel")
        header.setStyleSheet(f"QFrame#panel {{ background: {PANEL_2.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        h = QHBoxLayout(header)
        h.setContentsMargins(16, 10, 16, 10)
        title = QLabel(f"{APP_NAME} — Live Storage Activity Monitor")
        title.setFont(HEADER_FONT)
        title.setStyleSheet(f"color: {ACCENT.name()};")
        h.addWidget(title)
        h.addStretch()
        ver = QLabel(APP_VERSION)
        ver.setFont(MONO_SMALL)
        ver.setStyleSheet(f"color: {MUTED.name()};")
        h.addWidget(ver)
        live = QLabel("[ LIVE ]")
        live.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        live.setStyleSheet(f"color: {GREEN.name()}; background: rgba(16,185,129,0.12); border: 1px solid {GREEN.name()}; border-radius: 6px; padding: 2px 10px;")
        self.live = live
        h.addWidget(live)
        self.clock_lbl = QLabel()
        self.clock_lbl.setFont(MONO_SMALL)
        self.clock_lbl.setStyleSheet(f"color: {MUTED.name()};")
        h.addWidget(self.clock_lbl)
        root.addWidget(header)

        # ---------- Devices ----------
        dev_frame = QFrame()
        dev_frame.setObjectName("panel")
        dev_frame.setStyleSheet(f"QFrame#panel {{ background: {PANEL.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        dv = QVBoxLayout(dev_frame)
        dv.setContentsMargins(14, 10, 14, 10)
        dv.setSpacing(8)
        lbl = QLabel("Connected External Storage")
        lbl.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color: {ACCENT.name()};")
        dv.addWidget(lbl)
        self.dev_table = QTableWidget(0, 8)
        self.dev_table.setHorizontalHeaderLabels(
            ["Device", "Model", "Link", "Mount point", "Used / capacity",
             "Read Speed", "Write Speed", "State"])
        self.dev_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.dev_table.verticalHeader().setVisible(False)
        self.dev_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.dev_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.dev_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 5, 6, 7):
            self.dev_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.dev_table.setShowGrid(False)
        dv.addWidget(self.dev_table)
        root.addWidget(dev_frame)

        # ---------- Middle split ----------
        mid = QHBoxLayout()
        mid.setSpacing(10)

        # Live Activity
        act_frame = QFrame()
        act_frame.setObjectName("panel")
        act_frame.setStyleSheet(f"QFrame#panel {{ background: {PANEL.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        av = QVBoxLayout(act_frame)
        av.setContentsMargins(14, 10, 14, 10)
        av.setSpacing(8)
        al = QLabel("Live Activity (Current Tasks)")
        al.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        al.setStyleSheet(f"color: {ACCENT.name()};")
        av.addWidget(al)
        self.activity_table = QTableWidget(0, 3)
        self.activity_table.setHorizontalHeaderLabels(["Activity", "File or directory", "File size"])
        self.activity_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.activity_table.verticalHeader().hide()
        self.activity_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.activity_table.setShowGrid(False)
        av.addWidget(self.activity_table)
        self.act_status = QLabel("Checking open files…")
        av.addWidget(self.act_status)
        mid.addWidget(act_frame, 1)

        # Processes
        proc_frame = QFrame()
        proc_frame.setObjectName("panel")
        proc_frame.setStyleSheet(f"QFrame#panel {{ background: {PANEL.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        pv = QVBoxLayout(proc_frame)
        pv.setContentsMargins(14, 10, 14, 10)
        pv.setSpacing(8)
        pl = QLabel("Processes Using Storage")
        pl.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        pl.setStyleSheet(f"color: {ACCENT.name()};")
        pv.addWidget(pl)
        self.proc_table = QTableWidget(0, 5)
        self.proc_table.setHorizontalHeaderLabels(["PID", "Application", "Device(s)", "Paths", "Activity"])
        self.proc_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.proc_table.verticalHeader().setVisible(False)
        self.proc_table.setShowGrid(False)
        self.proc_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        pv.addWidget(self.proc_table)
        mid.addWidget(proc_frame, 1)

        root.addLayout(mid, 1)

        # ---------- Bottom: bandwidth + throughput ----------
        bot = QHBoxLayout()
        bot.setSpacing(10)

        bw_frame = QFrame()
        bw_frame.setObjectName("panel")
        bw_frame.setStyleSheet(f"QFrame#panel {{ background: {PANEL.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        bv = QVBoxLayout(bw_frame)
        bv.setContentsMargins(14, 10, 14, 10)
        bv.setSpacing(8)
        bl = QLabel("External I/O · share of traffic")
        bl.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        bl.setStyleSheet(f"color: {ACCENT.name()};")
        bv.addWidget(bl)
        self.read_bar = QProgressBar()
        self.read_bar.setFormat("Read : %v MB/s  (%p%)")
        self.read_bar.setRange(0, 1000)
        bv.addWidget(self.read_bar)
        self.write_bar = QProgressBar()
        self.write_bar.setFormat("Write : %v MB/s  (%p%)")
        self.write_bar.setRange(0, 1000)
        bv.addWidget(self.write_bar)
        bv.addStretch()
        bot.addWidget(bw_frame, 1)

        chart_frame = QFrame()
        chart_frame.setObjectName("panel")
        chart_frame.setStyleSheet(f"QFrame#panel {{ background: {PANEL.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        cv = QVBoxLayout(chart_frame)
        cv.setContentsMargins(14, 10, 14, 10)
        cv.setSpacing(8)
        cl = QLabel("Throughput (Last 60 samples)")
        cl.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        cl.setStyleSheet(f"color: {ACCENT.name()};")
        cv.addWidget(cl)
        charts = QHBoxLayout()
        self.read_chart = ThroughputChart("Read (MB/s)", QColor("#10b981"))
        self.write_chart = ThroughputChart("Write (MB/s)", QColor("#ef4444"))
        charts.addWidget(self.read_chart)
        charts.addWidget(self.write_chart)
        cv.addLayout(charts)
        bot.addWidget(chart_frame, 2)

        root.addLayout(bot)

        # ---------- Log ----------
        log_frame = QFrame()
        log_frame.setObjectName("panel")
        log_frame.setStyleSheet(f"QFrame#panel {{ background: {PANEL.name()}; border: 1px solid {BORDER.name()}; border-radius: 8px; }}")
        lv = QVBoxLayout(log_frame)
        lv.setContentsMargins(14, 10, 14, 10)
        ll = QLabel("Recent Events / Log (Live)")
        ll.setFont(QFont(FONT_NAME, 10, QFont.Weight.Bold))
        ll.setStyleSheet(f"color: {ACCENT.name()};")
        lv.addWidget(ll)
        self.log_view = QLabel()
        self.log_view.setFont(MONO_SMALL)
        self.log_view.setStyleSheet(f"color: {MUTED.name()}; line-height: 1.4;")
        self.log_view.setTextFormat(Qt.TextFormat.PlainText)
        self.log_view.setWordWrap(True)
        self.log_view.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        lv.addWidget(self.log_view)
        root.addWidget(log_frame)

        # ---------- Footer ----------
        foot = QFrame()
        foot.setObjectName("panel")
        foot.setStyleSheet(f"QFrame#panel {{ background: {PANEL_2.name()}; border: 1px solid {BORDER.name()}; border-radius: 6px; }}")
        fh = QHBoxLayout(foot)
        fh.setContentsMargins(14, 6, 14, 6)
        shortcuts = QLabel("Q  Quit     •     Refresh  1 s     •     Processes visible to your account")
        shortcuts.setFont(MONO_SMALL)
        shortcuts.setStyleSheet(f"color: {MUTED.name()};")
        fh.addWidget(shortcuts)
        fh.addStretch()
        self.foot_info = QLabel()
        self.foot_info.setFont(MONO_SMALL)
        self.foot_info.setStyleSheet(f"color: {MUTED.name()};")
        fh.addWidget(self.foot_info)
        root.addWidget(foot)

    def _tick(self):
        now = datetime.now()
        self.clock_lbl.setText(now.strftime("%a %b %d, %Y %H:%M:%S"))
        self.foot_info.setText(f"{APP_NAME} {APP_VERSION}   |   {self.dev_table.rowCount()} devices   |   {self.proc_table.rowCount()} processes")

    def _on_update(self, data):
        if "error" in data:
            self.live.setText("[ STALE ]")
            self.act_status.setText("Sampling interrupted · retrying")
            self._log("Sampling failed: " + data["error"])
            return
        self.live.setText("[ LIVE ]")
        disks, tasks = data["disks"], data["activities"]
        current = {name: (disk["seq"], tuple(disk["mounts"])) for name, disk in disks.items()}
        for name in self.known.keys() - current.keys():
            self._log(f"/dev/{name} disconnected")
        for name, identity in current.items():
            if self.known.get(name) != identity:
                self._log(f"/dev/{name} detected · " + (", ".join(identity[1]) or "unmounted"))
        self.known = current
        def fill(table, rows):
            table.setRowCount(len(rows))
            for row, columns in enumerate(rows):
                for col, value in enumerate(columns):
                    value = str(value)
                    item = table.item(row, col)
                    if item is None:
                        item = QTableWidgetItem()
                        table.setItem(row, col, item)
                    if item.text() != value:
                        item.setText(value)
                        item.setToolTip(value)
        drive_rows = []
        for name, d in disks.items():
            used = human_bytes(d["used"]) if d["used"] is not None else "—"
            drive_rows.append(("/dev/"+name, d["model"], d["kind"], ", ".join(d["mounts"]) or "Unmounted",
                               f"{used} / {human_bytes(d['size'])}", human_bytes(d["read"])+"/s",
                               human_bytes(d["write"])+"/s", "Active" if d["read"]+d["write"] else "Idle"))
        fill(self.dev_table, drive_rows)
        reads = sum(d["read"] for d in disks.values())
        writes = sum(d["write"] for d in disks.values())
        for name, amount, bar, chart in (("Read", reads, self.read_bar, self.read_chart),
                                         ("Write", writes, self.write_bar, self.write_chart)):
            bar.setValue(round(1000*amount/(reads+writes)) if reads+writes else 0)
            bar.setFormat(f"{name}   {human_bytes(amount)}/s")
            chart.push(amount / 1_000_000)
        grouped = defaultdict(list)
        for task in tasks:
            grouped[(task["pid"], task["app"])].append(task)
        fill(self.proc_table, [(pid, app, ", ".join(sorted({t["drive"] for t in rows})), len(rows),
                                rows[0]["detail"]) for (pid, app), rows in grouped.items()])
        fill(self.activity_table, [(t["detail"], t["app"] + " · " + t["path"], human_bytes(t["size"]) if t["size"] is not None else "—")
                                   for t in tasks])
        keys = {(t["pid"], t["app"], t["label"], t["path"]) for t in tasks}
        if self.last_tasks is not None:
            for pid, app, label, path in sorted(keys-self.last_tasks):
                self._log(f"{app} · {label} · {os.path.basename(path)}")
            for pid, app, label, path in sorted(self.last_tasks-keys):
                self._log(f"{app} · closed · {os.path.basename(path)}")
        self.last_tasks = keys
        self.act_status.setText(f"{len(tasks)} observed paths" if tasks else
                                "No visible applications using these drives" if disks else
                                "Waiting for an external drive")
        self._tick()

    def _log(self, text):
        ts = datetime.now().strftime("%H:%M:%S")
        self.model.log_entries.appendleft(f"[{ts}] {text}")
        lines = list(self.model.log_entries)[:3]
        self.log_view.setText("\n".join(lines))

    def closeEvent(self, e):
        self.model.stop()
        super().closeEvent(e)


def main():
    if sys.argv[1:] == ["--snapshot"]:
        print(json.dumps(Sampler().sample(), indent=2))
        return
    app = QApplication(sys.argv)
    app.setFont(QFont(FONT_NAME, 10))
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0a0e12"))
    palette.setColor(QPalette.ColorRole.WindowText, INK)
    app.setPalette(palette)
    w = DriveScope()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
