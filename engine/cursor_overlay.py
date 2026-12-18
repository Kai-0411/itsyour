from __future__ import annotations

from collections import deque
import math
from typing import Deque
from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, Qt, QTimer, Property
from PySide6.QtGui import QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


class GhostCursorOverlay(QWidget):
    """
    Click-through transparent Liquid Glass droplet cursor with a dotted fading
    trail that emerges from under the top-center ItsYour notch, glides to the
    active UI target, and returns under the notch when done.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        screen = QGuiApplication.primaryScreen()
        geo = screen.geometry() if screen else None
        self._sw = geo.width() if geo else 1920
        self._sh = geo.height() if geo else 1080
        if geo:
            self.setGeometry(geo)

        self._home = QPointF(self._sw / 2.0, 14.0)
        self._pos = QPointF(self._home)
        self._trail: Deque[QPointF] = deque(maxlen=22)
        self._active = False
        self._returning = False
        self._pulse = 0.0
        self._guide_rect: tuple[int, int, int, int] | None = None
        self._guide_label: str = ""

        self._anim = QPropertyAnimation(self, b"cursorPos", self)
        self._anim.setDuration(480)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._on_anim_finished)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(55)
        self._pulse_timer.timeout.connect(self._tick_pulse)

    def _get_cursor_pos(self) -> QPointF:
        return self._pos

    def _set_cursor_pos(self, pt: QPointF) -> None:
        if not self._trail or (
            math.hypot(pt.x() - self._trail[-1].x(), pt.y() - self._trail[-1].y()) >= 8.0
        ):
            self._trail.append(QPointF(pt))
        self._pos = pt
        self.update()

    cursorPos = Property(QPointF, _get_cursor_pos, _set_cursor_pos)

    def _tick_pulse(self) -> None:
        self._pulse = (self._pulse + 0.10) % 1.0
        if self._anim.state() != QPropertyAnimation.State.Running and len(self._trail) > 0:
            self._trail.popleft()
        self.update()

    def _to_logical(self, x: int, y: int) -> tuple[int, int]:
        dpr = self.devicePixelRatioF() or 1.0
        return (int(round(x / dpr)), int(round(y / dpr)))

    def _raise_topmost(self) -> None:
        try:
            import ctypes

            hwnd = int(self.winId())
            if hwnd:
                ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0013)
        except Exception:
            pass

    def move_to_target(self, x: int, y: int) -> None:
        lx, ly = self._to_logical(x, y)
        self._returning = False
        self._active = True
        if not self.isVisible():
            self._pos = QPointF(self._home)
            self._trail.clear()
            self.show()
        self._raise_topmost()
        self._pulse_timer.start()
        self._anim.stop()
        self._anim.setEndValue(QPointF(float(lx), float(ly)))
        self._anim.start()

    def show_guide_target(self, x: int, y: int, label: str, w: int = 76, h: int = 64) -> None:
        lx, ly = self._to_logical(x, y)
        self._guide_rect = (lx - w // 2, ly - h // 2, w, h)
        self._guide_label = label
        self.move_to_target(x, y)

    def clear_guide(self) -> None:
        self._guide_rect = None
        self._guide_label = ""
        self.update()

    def return_to_notch(self) -> None:
        self._guide_rect = None
        self._guide_label = ""
        if not self.isVisible():
            return
        self._returning = True
        self._pulse_timer.start()
        self._anim.stop()
        self._anim.setEndValue(QPointF(self._home))
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._returning:
            self._active = False
            self._returning = False
            self._trail.clear()
            self._pulse_timer.stop()
            self.hide()

    def paintEvent(self, _event) -> None:
        if not self._active and not self._returning:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Dotted fading blue trail behind the pointer
        trail_list = list(self._trail)
        total = len(trail_list)
        for idx, pt in enumerate(trail_list):
            t = (idx + 1) / max(1, total)
            radius = 2.4 + t * 3.8
            alpha = int(t * 230)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(56, 189, 248, alpha))
            painter.drawEllipse(pt, radius, radius)

        cx, cy = self._pos.x(), self._pos.y()

        # 1b. Guide mode highlight circle/box + step label pill
        if self._guide_rect is not None and not self._returning:
            gx, gy, gw, gh = self._guide_rect
            painter.setBrush(QColor(56, 189, 248, 28))
            painter.setPen(QPen(QColor(56, 189, 248, 235), 2.5))
            painter.drawRoundedRect(gx, gy, gw, gh, min(gw, gh) / 2.0, min(gw, gh) / 2.0)

            if self._guide_label:
                from PySide6.QtGui import QFont, QFontMetrics

                font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
                painter.setFont(font)
                fm = QFontMetrics(font)
                tw = fm.horizontalAdvance(self._guide_label) + 20
                th = 26
                lx = max(8, min(self._sw - tw - 8, gx + (gw - tw) // 2))
                ly = gy - th - 8 if gy - th - 8 > 30 else gy + gh + 8
                painter.setBrush(QColor(14, 18, 26, 238))
                painter.setPen(QPen(QColor(56, 189, 248, 190), 1.2))
                painter.drawRoundedRect(lx, ly, tw, th, 13, 13)
                painter.setPen(QColor(248, 250, 252))
                painter.drawText(lx, ly, tw, th, Qt.AlignmentFlag.AlignCenter, self._guide_label)

        # 2. Soft outer glow + pulse ring when at target
        if not self._returning and self._anim.state() != QPropertyAnimation.State.Running:
            ring_r = 12.0 + self._pulse * 12.0
            alpha = int(150 * (1.0 - self._pulse))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(56, 189, 248, alpha), 1.8))
            painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

        # 3. Rounded 3D-beveled coral-glass pointer (matching reference, tip at cx, cy)
        ptr = QPainterPath()
        ptr.moveTo(cx + 1.5, cy + 1.5)
        ptr.cubicTo(cx + 9.0, cy + 3.0, cx + 19.0, cy + 8.0, cx + 21.0, cy + 11.5)
        ptr.cubicTo(cx + 22.5, cy + 14.5, cx + 19.5, cy + 17.5, cx + 15.5, cy + 17.0)
        ptr.cubicTo(cx + 12.0, cy + 16.5, cx + 11.5, cy + 19.5, cx + 9.5, cy + 22.0)
        ptr.cubicTo(cx + 6.5, cy + 25.0, cx + 2.0, cy + 23.5, cx + 1.5, cy + 18.0)
        ptr.cubicTo(cx + 1.0, cy + 12.0, cx + 0.5, cy + 5.0, cx + 1.5, cy + 1.5)
        ptr.closeSubpath()

        # Soft outer blue halo
        painter.setPen(QPen(QColor(56, 189, 248, 95), 5.0))
        painter.drawPath(ptr)

        # 3D beveled blue-glass body + crisp deep-blue rim
        bevel = QLinearGradient(cx, cy, cx + 20.0, cy + 22.0)
        bevel.setColorAt(0.0, QColor(186, 230, 253, 245))
        bevel.setColorAt(0.55, QColor(56, 189, 248, 245))
        bevel.setColorAt(1.0, QColor(2, 132, 199, 245))
        painter.setBrush(bevel)
        painter.setPen(QPen(QColor(255, 255, 255, 235), 1.8))
        painter.drawPath(ptr)

        # Frosted inner face highlight
        inner = QPainterPath()
        inner.moveTo(cx + 4.2, cy + 4.2)
        inner.cubicTo(cx + 10.0, cy + 5.8, cx + 16.2, cy + 9.2, cx + 17.2, cy + 11.8)
        inner.cubicTo(cx + 14.0, cy + 13.5, cx + 10.2, cy + 14.2, cx + 7.5, cy + 18.2)
        inner.cubicTo(cx + 5.2, cy + 19.5, cx + 4.0, cy + 16.5, cx + 4.2, cy + 4.2)
        inner.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(240, 249, 255, 190))
        painter.drawPath(inner)
