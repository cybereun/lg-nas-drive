"""Lightweight antialiased PySide6 real-time telemetry graphs & volume bars."""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget


class RealTimeAreaChart(QFrame):
    """Smooth antialiased scrolling area-line graph using native QPainter."""

    def __init__(
        self,
        title: str,
        unit: str = "%",
        accent_hex: str = "#2563EB",
        fixed_max: float | None = 100.0,
        max_points: int = 45,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.title = title
        self.unit = unit
        self.accent_color = QColor(accent_hex)
        self.fixed_max = fixed_max
        self.max_points = max_points
        self._values: deque[float] = deque([0.0] * max_points, maxlen=max_points)
        self._current_value: float = 0.0
        self._peak_value: float = 0.0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet("font-size: 12px; font-weight: 700; color: #475569;")
        header.addWidget(self.lbl_title)
        header.addStretch()

        self.lbl_value = QLabel(f"0{unit}")
        self.lbl_value.setStyleSheet(f"font-size: 18px; font-weight: 800; color: {accent_hex};")
        header.addWidget(self.lbl_value)
        layout.addLayout(header)

        self.canvas = _GraphCanvas(self)
        self.canvas.setMinimumHeight(92)
        layout.addWidget(self.canvas, 1)

        footer = QHBoxLayout()
        self.lbl_sub = QLabel("최근 측정 대기 중")
        self.lbl_sub.setStyleSheet("font-size: 11px; color: #94A3B8;")
        footer.addWidget(self.lbl_sub)
        footer.addStretch()
        layout.addLayout(footer)

    def push_value(self, value: float, subtitle: str | None = None) -> None:
        v = max(0.0, float(value))
        self._values.append(v)
        self._current_value = v
        self._peak_value = max(self._values) if self._values else 0.0

        if self.unit == "%":
            self.lbl_value.setText(f"{v:.0f}%")
        elif v >= 1024.0 and self.unit == "KB/s":
            self.lbl_value.setText(f"{v / 1024.0:.2f} MB/s")
        else:
            self.lbl_value.setText(f"{v:.1f} {self.unit}".strip())

        if subtitle:
            self.lbl_sub.setText(subtitle)
        else:
            peak_txt = (
                f"{self._peak_value / 1024.0:.2f} MB/s"
                if self.unit == "KB/s" and self._peak_value >= 1024.0
                else f"{self._peak_value:.0f}{self.unit}"
            )
            self.lbl_sub.setText(f"최대: {peak_txt}")
        self.canvas.update()

    def values(self) -> list[float]:
        return list(self._values)

    def y_max(self) -> float:
        if self.fixed_max is not None:
            return self.fixed_max
        peak = max(self._values) if self._values else 10.0
        return max(10.0, peak * 1.25)


class _GraphCanvas(QWidget):
    def __init__(self, owner: RealTimeAreaChart) -> None:
        super().__init__(owner)
        self._owner = owner

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = self.rect().adjusted(2, 4, -2, -4)
        w = rect.width()
        h = rect.height()
        if w <= 4 or h <= 4:
            return

        # Subtle horizontal guide lines
        grid_pen = QPen(QColor("#E2E8F0"), 1, Qt.PenStyle.DashLine)
        painter.setPen(grid_pen)
        for frac in (0.25, 0.5, 0.75, 1.0):
            y = rect.top() + h * frac
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))

        vals = self._owner.values()
        if len(vals) < 2:
            return
        ymax = self._owner.y_max()
        step_x = w / (len(vals) - 1)

        points: list[QPointF] = []
        for idx, val in enumerate(vals):
            x = rect.left() + idx * step_x
            ratio = min(1.0, max(0.0, val / ymax))
            y = rect.bottom() - ratio * h
            points.append(QPointF(x, y))

        line_path = QPainterPath()
        line_path.moveTo(points[0])
        for i in range(1, len(points)):
            prev = points[i - 1]
            curr = points[i]
            mid_x = (prev.x() + curr.x()) / 2.0
            line_path.cubicTo(mid_x, prev.y(), mid_x, curr.y(), curr.x(), curr.y())

        # Area fill gradient
        area_path = QPainterPath(line_path)
        area_path.lineTo(rect.right(), rect.bottom())
        area_path.lineTo(rect.left(), rect.bottom())
        area_path.closeSubpath()

        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        c_top = QColor(self._owner.accent_color)
        c_top.setAlpha(70)
        c_bot = QColor(self._owner.accent_color)
        c_bot.setAlpha(4)
        grad.setColorAt(0.0, c_top)
        grad.setColorAt(1.0, c_bot)
        painter.fillPath(area_path, grad)

        # Crisp line stroke
        line_pen = QPen(self._owner.accent_color, 2.2)
        painter.setPen(line_pen)
        painter.drawPath(line_path)

        # Live dot at the newest sample
        last = points[-1]
        painter.setBrush(self._owner.accent_color)
        painter.setPen(QPen(QColor("#FFFFFF"), 1.5))
        painter.drawEllipse(last, 3.8, 3.8)


class VolumeUsageBar(QFrame):
    """Clean visual storage usage bar for one NAS volume."""

    def __init__(self, name: str, used_gb: float, total_gb: float, used_pct: float) -> None:
        super().__init__()
        self.setStyleSheet(
            "QFrame { background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 10px; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        lbl_name = QLabel(name)
        lbl_name.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F172A; border: none;")
        top.addWidget(lbl_name)

        if used_pct >= 90:
            warn = QLabel("⚠ 용량 부족 주의")
            warn.setStyleSheet(
                "background-color: #FEE2E2; color: #B91C1C; padding: 2px 7px; "
                "border-radius: 6px; font-size: 11px; font-weight: 700; border: none;"
            )
            top.addWidget(warn)
        top.addStretch()

        free_gb = max(0.0, total_gb - used_gb)
        lbl_stat = QLabel(f"{used_gb:.1f} GB / {total_gb:.1f} GB  ({used_pct:.1f}% · 여유 {free_gb:.1f} GB)")
        lbl_stat.setStyleSheet("font-size: 12px; color: #475569; font-weight: 600; border: none;")
        top.addWidget(lbl_stat)
        layout.addLayout(top)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(int(round(used_pct)))
        bar.setTextVisible(False)
        bar.setFixedHeight(10)
        chunk_color = "#DC2626" if used_pct >= 90 else "#D97706" if used_pct >= 75 else "#2563EB"
        bar.setStyleSheet(
            f"QProgressBar {{ background-color: #E2E8F0; border-radius: 5px; border: none; }}"
            f"QProgressBar::chunk {{ background-color: {chunk_color}; border-radius: 5px; }}"
        )
        layout.addWidget(bar)
