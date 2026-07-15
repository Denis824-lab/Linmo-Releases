"""Cached pixel-art mascot overlay for the Lingo desktop client."""

from __future__ import annotations

import json
import logging
import random
import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import QLabel, QWidget


_LOGGER = logging.getLogger("lingo.mascot")
_PROJECT_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
_DEFAULT_STATE = "IDLE"


@dataclass(frozen=True)
class SpriteState:
    frames: tuple[int, ...]
    interval_ms: int
    loop: bool


class MascotWidget(QWidget):
    """A draggable, pre-rendered sprite animation with no hidden-work ticks."""

    def __init__(
        self,
        settings: QSettings | None = None,
        asset_dir: str | Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("mascot_overlay")

        self._settings = settings or QSettings("Lingo", "Lingo")
        self._asset_dir = Path(asset_dir) if asset_dir else _PROJECT_ROOT / "assets" / "mascot"
        self._states: dict[str, SpriteState] = {}
        self._cache: dict[str, tuple[QPixmap, ...]] = {}
        self._state = _DEFAULT_STATE
        self._frame_index = 0
        self._drag_offset: QPoint | None = None
        self._dragging = False
        self._display_size = QSize()

        self._label = QLabel(self)
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._advance_frame)
        self._blink_timer = QTimer(self)
        self._blink_timer.setSingleShot(True)
        self._blink_timer.timeout.connect(self._start_blink)
        self._state_timeout = QTimer(self)
        self._state_timeout.setSingleShot(True)
        self._state_timeout.timeout.connect(lambda: self.set_state(_DEFAULT_STATE))

        self._load_assets()

    @property
    def state(self) -> str:
        return self._state

    @property
    def animation_timer(self) -> QTimer:
        """Exposed for lifecycle verification; callers must not start it directly."""
        return self._frame_timer

    def has_assets(self) -> bool:
        return bool(self._cache.get(_DEFAULT_STATE))

    def _load_assets(self) -> None:
        config_path = self._asset_dir / "sprite_config.json"
        sheet_path = self._asset_dir / "sprite_sheet.png"
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            frame_width = int(config["frame_width"])
            frame_height = int(config["frame_height"])
            columns = int(config["columns"])
            scale = int(config.get("display_scale", 1))
            logo_rect_values = config.get("logo_rect", [])
            if frame_width <= 0 or frame_height <= 0 or columns <= 0 or scale <= 0:
                raise ValueError("Sprite dimensions, columns and scale must be positive")
            if len(logo_rect_values) != 4:
                raise ValueError("logo_rect must contain x, y, width and height")
            logo_rect = QRect(*(int(value) for value in logo_rect_values))
            sheet = QPixmap(str(sheet_path))
            if sheet.isNull():
                raise ValueError(f"Unable to load sprite sheet: {sheet_path}")
            if sheet.width() < frame_width * columns or sheet.height() < frame_height:
                raise ValueError("Sprite sheet is smaller than the configured frame grid")
            max_rows = sheet.height() // frame_height
            max_frame_count = max_rows * columns
            states: dict[str, SpriteState] = {}
            for name, entry in config["states"].items():
                frames = tuple(int(index) for index in entry["frames"])
                if not frames or any(index < 0 or index >= max_frame_count for index in frames):
                    raise ValueError(f"Invalid frame index in state {name}")
                states[name.upper()] = SpriteState(
                    frames=frames,
                    interval_ms=max(16, int(entry.get("interval_ms", 120))),
                    loop=bool(entry.get("loop", True)),
                )
            if _DEFAULT_STATE not in states:
                raise ValueError("Sprite configuration must provide IDLE")

            logo = QPixmap(str(_PROJECT_ROOT / "assets" / "Icon.svg"))
            self._states = states
            self._display_size = QSize(frame_width * scale, frame_height * scale)
            self.setFixedSize(self._display_size)
            self._label.setGeometry(self.rect())
            self._cache = self._build_cache(
                sheet, logo, frame_width, frame_height, columns, scale, logo_rect
            )
            self._show_current_frame()
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self._states.clear()
            self._cache.clear()
            self.hide()
            _LOGGER.warning("Mascot assets are unavailable: %s", exc)

    def _build_cache(
        self,
        sheet: QPixmap,
        logo: QPixmap,
        frame_width: int,
        frame_height: int,
        columns: int,
        scale: int,
        logo_rect: QRect,
    ) -> dict[str, tuple[QPixmap, ...]]:
        cache: dict[str, tuple[QPixmap, ...]] = {}
        for name, spec in self._states.items():
            ready_frames: list[QPixmap] = []
            for index in spec.frames:
                x = (index % columns) * frame_width
                y = (index // columns) * frame_height
                source = sheet.copy(x, y, frame_width, frame_height)
                composed = self.draw_logo(source, logo, logo_rect)
                ready_frames.append(
                    composed.scaled(
                        self._display_size,
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.FastTransformation,
                    )
                )
            cache[name] = tuple(ready_frames)
        return cache

    def draw_logo(self, frame: QPixmap, logo: QPixmap, chest_rect: QRect) -> QPixmap:
        """Pre-compose the logo once. Never call this from an animation tick."""
        result = frame.copy()
        if logo.isNull() or chest_rect.width() <= 0 or chest_rect.height() <= 0:
            return result
        scaled_logo = logo.scaled(
            chest_rect.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        x = chest_rect.x() + (chest_rect.width() - scaled_logo.width()) // 2
        y = chest_rect.y() + (chest_rect.height() - scaled_logo.height()) // 2
        painter.drawPixmap(x, y, scaled_logo)
        painter.end()
        return result

    def set_state(self, state_name: str, duration_ms: int | None = None) -> None:
        state = state_name.upper().strip()
        if state not in self._cache:
            _LOGGER.debug("Ignoring unavailable mascot state: %s", state_name)
            return
        self._state_timeout.stop()
        self._state = state
        self._frame_index = 0
        self._show_current_frame()
        if duration_ms is not None and duration_ms > 0:
            self._state_timeout.start(int(duration_ms))
        if self.isVisible():
            self._start_frame_timer()
        self._schedule_blink()

    def _start_frame_timer(self) -> None:
        spec = self._states.get(self._state)
        if spec is not None and len(spec.frames) > 1:
            self._frame_timer.start(spec.interval_ms)
        else:
            self._frame_timer.stop()

    def _show_current_frame(self) -> None:
        frames = self._cache.get(self._state, ())
        if frames:
            self._label.setPixmap(frames[self._frame_index % len(frames)])

    def _advance_frame(self) -> None:
        frames = self._cache.get(self._state, ())
        spec = self._states.get(self._state)
        if not frames or spec is None:
            self._frame_timer.stop()
            return
        if self._frame_index + 1 >= len(frames):
            if not spec.loop:
                self.set_state(_DEFAULT_STATE)
                return
            self._frame_index = 0
        else:
            self._frame_index += 1
        self._show_current_frame()

    def _schedule_blink(self) -> None:
        self._blink_timer.stop()
        if self.isVisible() and self._state == _DEFAULT_STATE and "BLINK" in self._cache:
            self._blink_timer.start(random.randint(3000, 7000))

    def _start_blink(self) -> None:
        if self.isVisible() and self._state == _DEFAULT_STATE:
            self.set_state("BLINK")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._show_current_frame()
        self._start_frame_timer()
        self._schedule_blink()

    def hideEvent(self, event) -> None:
        self._frame_timer.stop()
        self._blink_timer.stop()
        self._state_timeout.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._frame_timer.stop()
        self._blink_timer.stop()
        self._state_timeout.stop()
        self._cache.clear()
        self._states.clear()
        super().closeEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.set_state("DRAGGED")
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and self._drag_offset is not None:
            self.move(self._clamp_position(event.globalPosition().toPoint() - self._drag_offset))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._drag_offset = None
            self.move(self._clamp_position(self.pos()))
            self._settings.setValue("mascot_position", self.pos())
            self.set_state(_DEFAULT_STATE)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _clamp_position(self, point: QPoint) -> QPoint:
        center = point + QPoint(max(1, self.width() // 2), max(1, self.height() // 2))
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        if screen is None:
            return point
        bounds = screen.availableGeometry()
        return QPoint(
            min(max(point.x(), bounds.left()), max(bounds.left(), bounds.right() - self.width() + 1)),
            min(max(point.y(), bounds.top()), max(bounds.top(), bounds.bottom() - self.height() + 1)),
        )

    def restore_position(self, fallback: QPoint) -> None:
        saved = self._settings.value("mascot_position")
        if isinstance(saved, QPoint):
            self.move(self._clamp_position(saved))
        else:
            self.move(self._clamp_position(fallback))
