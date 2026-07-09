"""Focused behavioural tests for the premium controls and mascot lifecycle."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from lingo.ui.mascot import MascotWidget
from lingo.ui.widgets import ToggleSwitch


class PremiumWidgetsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_toggle_switch_emits_once_for_a_mouse_click(self) -> None:
        toggle = ToggleSwitch("Automatic translation")
        toggle.show()
        observed: list[bool] = []
        toggle.toggled.connect(observed.append)

        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)

        self.assertTrue(toggle.isChecked())
        self.assertEqual(observed, [True])

    def test_toggle_switch_supports_space_key(self) -> None:
        toggle = ToggleSwitch("Automatic translation")
        toggle.show()
        toggle.setFocus()

        QTest.keyClick(toggle, Qt.Key.Key_Space)

        self.assertTrue(toggle.isChecked())

    def test_mascot_reads_dynamic_sprite_config_and_stops_when_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            asset_dir = Path(directory)
            frame_width, frame_height, columns = 8, 8, 2
            sheet = QImage(frame_width * columns, frame_height, QImage.Format.Format_ARGB32)
            sheet.fill(Qt.GlobalColor.transparent)
            for index, color in enumerate((QColor("#ff0000"), QColor("#0000ff"))):
                x = index * frame_width
                for px in range(x, x + frame_width):
                    for py in range(frame_height):
                        sheet.setPixelColor(px, py, color)
            self.assertTrue(sheet.save(str(asset_dir / "sprite_sheet.png")))
            (asset_dir / "sprite_config.json").write_text(
                json.dumps(
                    {
                        "frame_width": frame_width,
                        "frame_height": frame_height,
                        "columns": columns,
                        "display_scale": 2,
                        "logo_rect": [0, 0, 0, 0],
                        "states": {
                            "IDLE": {"frames": [0, 1], "interval_ms": 20, "loop": True},
                            "SUCCESS": {"frames": [1], "interval_ms": 20, "loop": False},
                        },
                    }
                ),
                encoding="utf-8",
            )
            settings = QSettings(str(asset_dir / "settings.ini"), QSettings.Format.IniFormat)
            mascot = MascotWidget(settings=settings, asset_dir=asset_dir)

            self.assertTrue(mascot.has_assets())
            self.assertEqual(len(mascot._cache["IDLE"]), 2)
            mascot.set_state("SUCCESS")
            mascot._advance_frame()
            self.assertEqual(mascot.state, "IDLE")
            mascot.show()
            self.app.processEvents()
            self.assertTrue(mascot.animation_timer.isActive())

            mascot.hide()
            self.app.processEvents()
            self.assertFalse(mascot.animation_timer.isActive())


if __name__ == "__main__":
    unittest.main()
