"""Generate the Windows ICO artifact from the canonical vector Icon.svg."""

from __future__ import annotations

import os
import sys

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
SRC = os.path.join(ASSETS, "Icon.svg")
DST = os.path.join(ASSETS, "icon.ico")
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
RENDER_SIZE = 1024


def _render_icon() -> Image.Image:
    renderer = QSvgRenderer(SRC)
    if not renderer.isValid():
        raise RuntimeError(f"Invalid SVG icon: {SRC}")

    image = QImage(RENDER_SIZE, RENDER_SIZE, QImage.Format.Format_RGBA8888)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    return Image.frombytes("RGBA", (RENDER_SIZE, RENDER_SIZE), bytes(image.constBits()))


def main() -> None:
    if not os.path.exists(SRC):
        print("Missing canonical vector asset: assets\\Icon.svg")
        sys.exit(1)

    try:
        _render_icon().save(DST, format="ICO", sizes=SIZES)
    except (OSError, RuntimeError) as exc:
        print(f"Unable to create ICO: {exc}")
        sys.exit(1)
    print(f"ICO generated from Icon.svg: {DST}")


if __name__ == "__main__":
    main()
