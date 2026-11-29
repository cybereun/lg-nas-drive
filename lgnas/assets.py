"""Programmatic crisp app icon and status tray icon generator."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw
from PySide6.QtGui import QIcon, QPixmap


def render_app_image(size: int = 256, status_color: str | None = None) -> Image.Image:
    """Render a clean modern NAS drive icon using Pillow."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(size * 0.06)
    radius = int(size * 0.22)

    # Outer rounded card (LG deep ruby-slate gradient feel)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(165, 0, 52, 255),  # #A50034
    )

    # Inner dark NAS chassis silhouette
    cx1, cy1 = int(size * 0.22), int(size * 0.19)
    cx2, cy2 = int(size * 0.78), int(size * 0.81)
    draw.rounded_rectangle(
        [cx1, cy1, cx2, cy2],
        radius=int(size * 0.08),
        fill=(255, 255, 255, 245),
    )

    # Two vertical drive bays (NC5 is a 2-bay NAS!)
    bay_gap = int(size * 0.04)
    bay_w = int((cx2 - cx1 - int(size * 0.14) - bay_gap) / 2)
    bay_top = int(size * 0.27)
    bay_bot = int(size * 0.63)
    left_x = cx1 + int(size * 0.07)
    right_x = left_x + bay_w + bay_gap

    for bx in (left_x, right_x):
        draw.rounded_rectangle(
            [bx, bay_top, bx + bay_w, bay_bot],
            radius=int(size * 0.03),
            fill=(30, 41, 59, 255),
        )
        # Subtle bay handle strip
        draw.rounded_rectangle(
            [bx + int(bay_w * 0.2), bay_top + int(size * 0.05), bx + int(bay_w * 0.8), bay_top + int(size * 0.085)],
            radius=int(size * 0.015),
            fill=(148, 163, 184, 255),
        )

    # Status LEDs along the bottom front panel
    led_y = int(size * 0.72)
    led_r = max(2, int(size * 0.028))
    led_colors = [(16, 185, 129, 255), (59, 130, 246, 255), (203, 213, 225, 255)]
    for idx, color in enumerate(led_colors):
        lx = left_x + int(size * 0.06) + idx * int(size * 0.09)
        draw.ellipse([lx - led_r, led_y - led_r, lx + led_r, led_y + led_r], fill=color)

    # Optional status badge dot for system tray state
    if status_color:
        dot_r = int(size * 0.19)
        dx = size - pad - dot_r + int(size * 0.02)
        dy = size - pad - dot_r + int(size * 0.02)
        # White ring
        ring = max(2, int(size * 0.04))
        draw.ellipse([dx - dot_r - ring, dy - dot_r - ring, dx + dot_r + ring, dy + dot_r + ring], fill=(255, 255, 255, 255))
        draw.ellipse([dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r], fill=status_color)

    return img


def make_qicon(status: str | None = None) -> QIcon:
    """Create a multi-size QIcon suitable for Window and System Tray."""
    color_map = {
        "lan": "#10B981",       # Emerald green
        "wan": "#2563EB",       # Royal blue
        "connecting": "#F59E0B",# Amber
        "error": "#EF4444",     # Red
        "offline": "#94A3B8",   # Slate
    }
    dot = color_map.get(status or "", None)
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128):
        img = render_app_image(size=sz, status_color=dot)
        buf = BytesIO()
        img.save(buf, format="PNG")
        pix = QPixmap()
        pix.loadFromData(buf.getvalue(), "PNG")
        icon.addPixmap(pix)
    return icon


def save_ico_file(output_path: Path) -> Path:
    """Generate a multi-resolution Windows .ico file for PyInstaller and Inno Setup."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    base = render_app_image(size=256)
    base.save(
        output_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return output_path
