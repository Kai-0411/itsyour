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
        self._guide_items: list[dict] = []
        self._enabled = True
        self._drawing_on = True
        self._visible_in_capture = False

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
        if self._drawing_on and (
            not self._trail
            or math.hypot(pt.x() - self._trail[-1].x(), pt.y() - self._trail[-1].y()) >= 8.0
        ):
            self._trail.append(QPointF(pt))
        elif not self._drawing_on:
            self._trail.clear()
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

    def apply_display_options(self, show_buddy: bool, drawing_on: bool, drawings_visible: bool) -> None:
        self._enabled = bool(show_buddy)
        self._drawing_on = bool(drawing_on)
        self._visible_in_capture = bool(drawings_visible)
        if not self._drawing_on:
            self._trail.clear()
            self._guide_items.clear()
        if not self._enabled and self.isVisible():
            self._anim.stop()
            self._pulse_timer.stop()
            self.hide()
        try:
            import ctypes
            hwnd = int(self.winId())
            if hwnd:
                # 0x00 = WDA_NONE (visible in screenshots), 0x11 = WDA_EXCLUDEFROMCAPTURE (hidden)
                ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x00 if self._visible_in_capture else 0x11)
        except Exception:
            pass
        self.update()

    def move_to_target(self, x: int, y: int) -> None:
        if not self._enabled:
            return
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
        if not self._enabled:
            return
        if not self._drawing_on:
            self.move_to_target(x, y)
            return
        lx, ly = self._to_logical(x, y)
        item = {
            "cx": lx,
            "cy": ly,
            "rect": (lx - w // 2, ly - h // 2, w, h),
            "label": label,
            "num": len(self._guide_items) + 1,
        }
        self._guide_items.append(item)
        if len(self._guide_items) > 8:
            self._guide_items.pop(0)
        self.move_to_target(x, y)

    def clear_guide(self) -> None:
        self._guide_items.clear()
        self.update()

    def return_to_notch(self) -> None:
        self._guide_items.clear()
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

        # 1b. Multi-step Guide highlights + numbered badges + connecting arrows
        if self._guide_items and not self._returning:
            from PySide6.QtGui import QFont, QFontMetrics

            font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = QFontMetrics(font)

            # Connecting arrows between consecutive steps
            for idx in range(len(self._guide_items) - 1):
                a = self._guide_items[idx]
                b = self._guide_items[idx + 1]
                ax, ay = float(a["cx"]), float(a["cy"])
                bx, by = float(b["cx"]), float(b["cy"])
                arrow_pen = QPen(QColor(56, 189, 248, 210), 2.4, Qt.PenStyle.DashLine)
                painter.setPen(arrow_pen)
                painter.drawLine(QPointF(ax, ay), QPointF(bx, by))
                # Arrowhead at (bx, by)
                ang = math.atan2(by - ay, bx - ax)
                ah = 11.0
                p1 = QPointF(bx - ah * math.cos(ang - 0.45), by - ah * math.sin(ang - 0.45))
                p2 = QPointF(bx - ah * math.cos(ang + 0.45), by - ah * math.sin(ang + 0.45))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(56, 189, 248, 235))
                from PySide6.QtGui import QPolygonF
                painter.drawPolygon(QPolygonF([QPointF(bx, by), p1, p2]))

            # Step circles, numbered badges, and label pills
            for item in self._guide_items:
                gx, gy, gw, gh = item["rect"]
                painter.setBrush(QColor(56, 189, 248, 28))
                painter.setPen(QPen(QColor(56, 189, 248, 235), 2.4))
                painter.drawRoundedRect(gx, gy, gw, gh, min(gw, gh) / 2.0, min(gw, gh) / 2.0)

                # Numbered circle badge at top-left of highlight
                painter.setBrush(QColor(14, 165, 233, 250))
                painter.setPen(QPen(QColor(255, 255, 255, 230), 1.4))
                painter.drawEllipse(gx - 8, gy - 8, 22, 22)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(gx - 8, gy - 8, 22, 22, Qt.AlignmentFlag.AlignCenter, str(item["num"]))

                lbl = str(item.get("label") or "")
                if lbl:
                    tw = fm.horizontalAdvance(lbl) + 20
                    th = 26
                    lx = max(8, min(self._sw - tw - 8, gx + (gw - tw) // 2))
                    ly = gy - th - 10 if gy - th - 10 > 30 else gy + gh + 10
                    painter.setBrush(QColor(14, 18, 26, 238))
                    painter.setPen(QPen(QColor(56, 189, 248, 190), 1.2))
                    painter.drawRoundedRect(lx, ly, tw, th, 13, 13)
                    painter.setPen(QColor(248, 250, 252))
                    painter.drawText(lx, ly, tw, th, Qt.AlignmentFlag.AlignCenter, lbl)

            # Freefall-style floating Step-by-Step Checklist Card (top-right)
            card_w = 276
            row_h = 26
            card_h = 34 + len(self._guide_items) * row_h + 10
            card_x = max(16, self._sw - card_w - 22)
            card_y = 54
            painter.setBrush(QColor(12, 16, 24, 232))
            painter.setPen(QPen(QColor(56, 189, 248, 175), 1.3))
            painter.drawRoundedRect(card_x, card_y, card_w, card_h, 14, 14)

            hdr_font = QFont("Segoe UI", 9, QFont.Weight.Bold)
            painter.setFont(hdr_font)
            painter.setPen(QColor(125, 211, 252))
            painter.drawText(card_x + 12, card_y + 8, card_w - 24, 20, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "GUIDE STEPS (Esc×2 to clear)")

            row_font = QFont("Segoe UI", 9, QFont.Weight.Normal)
            painter.setFont(row_font)
            for r_idx, item in enumerate(self._guide_items):
                ry = card_y + 32 + r_idx * row_h
                is_last = r_idx == len(self._guide_items) - 1
                if is_last:
                    painter.setBrush(QColor(14, 165, 233, 42))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(card_x + 8, ry, card_w - 16, row_h - 3, 8, 8)
                painter.setBrush(QColor(14, 165, 233, 245) if is_last else QColor(51, 65, 85, 220))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(card_x + 14, ry + 3, 18, 18)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(card_x + 14, ry + 3, 18, 18, Qt.AlignmentFlag.AlignCenter, str(item["num"]))
                painter.setPen(QColor(248, 250, 252) if is_last else QColor(203, 213, 225))
                txt = str(item.get("label") or f"Step {item['num']}")
                if len(txt) > 33:
                    txt = txt[:32] + "…"
                painter.drawText(card_x + 38, ry + 1, card_w - 48, row_h - 4, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, txt)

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
