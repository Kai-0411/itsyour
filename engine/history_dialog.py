"""780x520 History & Diagnostics Dialog with 6-clock timing bars."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from engine.settings_store import StepRecord, TaskRecord

CLOCK_NAMES = ("See", "Send", "Think", "Act", "App", "Check")
CLOCK_COLORS = (
    QColor("#14b8a6"),  # See   - Teal
    QColor("#f59e0b"),  # Send  - Amber
    QColor("#3b82f6"),  # Think - Blue
    QColor("#ef4444"),  # Act   - Red
    QColor("#22c55e"),  # App   - Green
    QColor("#a855f7"),  # Check - Purple
)


class ClockBarWidget(QWidget):
    """Horizontal stacked 6-clock bar for one action step."""

    def __init__(self, step: StepRecord, scale_ms: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.step = step
        self.scale_ms = max(1.0, scale_ms)
        self.setFixedSize(210, 14)
        vals = [step.see or 0.0, step.send or 0.0, step.think or 0.0, step.act or 0.0, step.app or 0.0, step.check or 0.0]
        self.setToolTip("  ".join(f"{name}: {int(v)} ms" for name, v in zip(CLOCK_NAMES, vals)))

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        vals = [self.step.see or 0.0, self.step.send or 0.0, self.step.think or 0.0, self.step.act or 0.0, self.step.app or 0.0, self.step.check or 0.0]
        x = 0.0
        total_w = float(self.width())
        for col, val in zip(CLOCK_COLORS, vals):
            if val <= 0:
                continue
            w = max(2.0, val / self.scale_ms * total_w)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(int(round(x)), 2, int(round(min(w, total_w - x))), 10, 2.0, 2.0)
            x += w + 1.0
            if x >= total_w:
                break
        p.end()


class HistoryDialog(QDialog):
    """Task history viewer with search, 6-clock timing breakdown, errors, and Replay."""

    replay_requested = Signal(str)
    clear_requested = Signal()

    def __init__(self, tasks: list[TaskRecord], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ItsYour History & Diagnostics")
        self.resize(780, 520)
        self._tasks = list(tasks)
        self._filtered: list[TaskRecord] = list(tasks)
        self._build_ui()
        self._apply_theme()
        self.set_tasks(tasks)

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left = QFrame()
        left.setObjectName("HistorySidebar")
        left.setFixedWidth(245)
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(10, 10, 10, 10)
        l_lay.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search tasks / errors...")
        self.search_edit.textChanged.connect(self._apply_filter)
        l_lay.addWidget(self.search_edit)

        self.task_list = QListWidget()
        self.task_list.currentRowChanged.connect(self._on_selected_row)
        l_lay.addWidget(self.task_list, 1)

        clear_btn = QPushButton("Clear History")
        clear_btn.clicked.connect(self.clear_requested.emit)
        l_lay.addWidget(clear_btn)
        root.addWidget(left)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_host = QWidget()
        self.detail_lay = QVBoxLayout(self.detail_host)
        self.detail_lay.setContentsMargins(20, 18, 20, 18)
        self.detail_lay.setSpacing(12)
        scroll.setWidget(self.detail_host)
        root.addWidget(scroll, 1)

    def set_tasks(self, tasks: list[TaskRecord]) -> None:
        self._tasks = list(tasks)
        self._apply_filter()

    def _apply_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        self._filtered = [
            t
            for t in self._tasks
            if not q or q in t.title.lower() or any(q in n.lower() for n in t.notes)
        ]
        self.task_list.blockSignals(True)
        self.task_list.clear()
        for t in self._filtered:
            ts = datetime.fromtimestamp(t.started).strftime("%b %d %H:%M") if t.started else ""
            status = "✓" if t.landed else ("…" if t.state == "active" else "✕")
            item = QListWidgetItem(f"{status}  {t.title[:34]}\n     {ts} · {t.duration:.2f} s · {t.mode}")
            self.task_list.addItem(item)
        self.task_list.blockSignals(False)
        if self._filtered:
            self.task_list.setCurrentRow(0)
            self._render_detail(self._filtered[0])
        else:
            self._render_detail(None)

    def _on_selected_row(self, row: int) -> None:
        if 0 <= row < len(self._filtered):
            self._render_detail(self._filtered[row])

    def _render_detail(self, task: TaskRecord | None) -> None:
        self._clear_layout(self.detail_lay)
        if task is None:
            empty = QLabel("No task runs recorded yet.\nRun any voice or text command from the Notch to see step timings & errors here.")
            empty.setObjectName("Muted")
            empty.setWordWrap(True)
            self.detail_lay.addWidget(empty)
            self.detail_lay.addStretch(1)
            return

        title = QLabel(task.title)
        title.setObjectName("DetailTitle")
        title.setWordWrap(True)
        self.detail_lay.addWidget(title)

        meta = QLabel(f"State: {task.state}  ·  Mode: {task.mode}  ·  Total: {task.duration:.2f} s")
        meta.setObjectName("Muted")
        self.detail_lay.addWidget(meta)

        if task.notes:
            notes_box = QFrame()
            notes_box.setObjectName("SunkenCard")
            n_lay = QVBoxLayout(notes_box)
            n_lay.setContentsMargins(12, 10, 12, 10)
            n_lbl = QLabel("\n".join(task.notes))
            n_lbl.setWordWrap(True)
            n_lbl.setStyleSheet("color: #fecaca;" if not task.landed else "color: #cbd5e1;")
            n_lay.addWidget(n_lbl)
            self.detail_lay.addWidget(notes_box)

        legend_row = QHBoxLayout()
        legend_row.setSpacing(10)
        for name, col in zip(CLOCK_NAMES, CLOCK_COLORS):
            swatch = QFrame()
            swatch.setFixedSize(8, 8)
            swatch.setStyleSheet(f"background: {col.name()}; border-radius: 2px;")
            legend_row.addWidget(swatch)
            lbl = QLabel(name)
            lbl.setObjectName("Muted")
            legend_row.addWidget(lbl)
        legend_row.addStretch(1)
        self.detail_lay.addLayout(legend_row)

        scale_ms = max([s.total_ms for s in task.steps] + [1.0])
        for idx, step in enumerate(task.steps, start=1):
            row = QHBoxLayout()
            row.setSpacing(8)
            num_lbl = QLabel(str(idx))
            num_lbl.setObjectName("Mono")
            num_lbl.setFixedWidth(18)
            row.addWidget(num_lbl)

            text_col = QVBoxLayout()
            text_col.setSpacing(1)
            line_lbl = QLabel(step.line)
            line_lbl.setObjectName("Mono")
            text_col.addWidget(line_lbl)
            sub_lbl = QLabel(step.text)
            sub_lbl.setObjectName("Muted")
            text_col.addWidget(sub_lbl)
            row.addLayout(text_col, 1)

            badge = QLabel("✓" if step.ok else "✕")
            badge.setStyleSheet(f"color: {'#30d158' if step.ok else '#ff453a'}; font-weight: 700;")
            row.addWidget(badge)
            row.addWidget(ClockBarWidget(step, scale_ms))

            tot_lbl = QLabel(f"{step.total_ms:.0f} ms")
            tot_lbl.setObjectName("Mono")
            tot_lbl.setFixedWidth(58)
            tot_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(tot_lbl)

            holder = QWidget()
            holder.setLayout(row)
            self.detail_lay.addWidget(holder)

        actions = QHBoxLayout()
        replay_btn = QPushButton("Replay Command")
        replay_btn.setObjectName("PrimaryBtn")
        replay_btn.clicked.connect(lambda: self.replay_requested.emit(task.title))
        actions.addWidget(replay_btn)

        copy_btn = QPushButton("Copy Log")
        copy_btn.clicked.connect(lambda: self._copy_log(task, copy_btn))
        actions.addWidget(copy_btn)
        actions.addStretch(1)
        self.detail_lay.addLayout(actions)
        self.detail_lay.addStretch(1)

    @staticmethod
    def _clear_layout(lay: Any) -> None:
        while lay.count():
            item = lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                HistoryDialog._clear_layout(item.layout())

    def _copy_log(self, task: TaskRecord, btn: QPushButton | None = None) -> None:
        lines = [
            f"Task: {task.title}",
            f"State: {task.state} | Mode: {task.mode} | Duration: {task.duration:.2f} s",
        ]
        if task.notes:
            lines.append("Notes: " + " | ".join(task.notes))
        for s in task.steps:
            lines.append(f"- {s.line} -> {s.text} ({s.total_ms:.0f} ms)")
        text = "\n".join(lines)
        cb = QApplication.clipboard() or QGuiApplication.clipboard()
        if cb:
            cb.setText(text)
            if btn is not None:
                btn.setText("✓ Copied!")
                QTimer.singleShot(1500, lambda: btn.setText("Copy Log"))

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QDialog { background: #11141c; color: #f1f5f9; }
            QFrame#HistorySidebar {
                background: #0b0d13;
                border-right: 1px solid rgba(255,255,255,0.10);
            }
            QListWidget { background: transparent; border: none; color: #e2e8f0; }
            QListWidget::item { padding: 7px; border-radius: 6px; }
            QListWidget::item:selected { background: rgba(14,165,233,0.28); }
            QLineEdit {
                background: #1a1f2b;
                color: #f8fafc;
                border: 1px solid rgba(255,255,255,0.14);
                border-radius: 6px;
                padding: 5px 8px;
            }
            QFrame#SunkenCard { background: #181c26; border-radius: 10px; border: 1px solid rgba(255,255,255,0.08); }
            QLabel { color: #e2e8f0; }
            QLabel#DetailTitle { font-size: 16px; font-weight: 600; color: #f8fafc; }
            QLabel#Muted { color: #94a3b8; font-size: 11.5px; }
            QLabel#Mono { font-family: Consolas; font-size: 11px; color: #e2e8f0; }
            QPushButton {
                background: rgba(255,255,255,0.09);
                color: #f1f5f9;
                border: 1px solid rgba(255,255,255,0.14);
                border-radius: 7px;
                padding: 6px 12px;
            }
            QPushButton:hover { background: rgba(255,255,255,0.16); }
            QPushButton#PrimaryBtn { background: #0ea5e9; color: #ffffff; border: none; font-weight: 600; }
            """
        )
