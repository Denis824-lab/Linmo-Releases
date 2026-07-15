"""Страница «Субтитры» — выбор режима и настройки оверлея.

Две карточки-режима (📺 Видео / 💬 Звонок) с пояснениями и настройками
шрифта/прозрачности/цвета. Пресеты «Кино / Звонок / Стрим».

Делегирует запуск/остановку субтитров методам `TranslatorWindow`,
настройки оверлея хранятся в `QSettings`.
"""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from lingo.i18n import t
from lingo.ui.theme import get_palette

_PRESETS = {
    "Кино": {"font_size": 26, "opacity": 95, "bg_color": "#0f0f12"},
    "Звонок": {"font_size": 18, "opacity": 70, "bg_color": "#1a1a2e"},
    "Стрим": {"font_size": 22, "opacity": 82, "bg_color": "#121218"},
}


class SubtitlesPage(QWidget):
    """Страница субтитров в сайдбаре."""

    toggle_video = Signal()
    toggle_call = Signal()
    device_changed = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("subtitles_page")
        self._settings = QSettings("Lingo", "Lingo")
        self._current_mode = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel(t("subtitles.title"))
        title.setObjectName("subtitles_title")
        layout.addWidget(title)

        subtitle = QLabel(t("subtitles.subtitle"))
        subtitle.setObjectName("subtitles_subtitle")
        layout.addWidget(subtitle)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(12)
        self._card_video = self._build_mode_card(
            "video", "📺", t("subtitles.mode_video"),
            t("subtitles.mode_video_desc"),
        )
        self._card_call = self._build_mode_card(
            "call", "💬", t("subtitles.mode_call"),
            t("subtitles.mode_call_desc"),
        )
        cards_row.addWidget(self._card_video, 1)
        cards_row.addWidget(self._card_call, 1)
        layout.addLayout(cards_row)

        self._device_label = QLabel("Источник звука")
        self._device_label.setObjectName("subtitles_section_label")
        layout.addWidget(self._device_label)
        self._device_combo = QComboBox()
        self._device_combo.setObjectName("subtitle_device_combo")
        self._device_combo.currentIndexChanged.connect(self._on_device_changed)
        layout.addWidget(self._device_combo)

        layout.addSpacing(8)
        settings_label = QLabel(t("subtitles.overlay_settings"))
        settings_label.setObjectName("subtitles_section_label")
        layout.addWidget(settings_label)

        presets_row = QHBoxLayout()
        presets_row.setSpacing(8)
        for name in _PRESETS:
            btn = QPushButton(name)
            btn.setObjectName("preset_button")
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, n=name: self._apply_preset(n))
            presets_row.addWidget(btn)
            setattr(self, f"_preset_{name}", btn)
        presets_row.addStretch(1)
        layout.addLayout(presets_row)

        layout.addSpacing(4)
        layout.addWidget(self._build_slider_row(t("subtitles.font_size"), 14, 36, "font_size"))
        layout.addWidget(self._build_slider_row(t("subtitles.bg_opacity"), 40, 100, "opacity"))

        layout.addStretch(1)
        self._apply_style()
        self._refresh_devices("video")

    def _build_mode_card(
        self, mode: str, icon: str, title: str, description: str
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("subtitle_mode_card")
        card.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        icon_label = QLabel(icon)
        icon_label.setObjectName("subtitle_card_icon")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(icon_label)

        title_label = QLabel(title)
        title_label.setObjectName("subtitle_card_title")
        layout.addWidget(title_label)

        desc_label = QLabel(description)
        desc_label.setObjectName("subtitle_card_desc")
        desc_label.setWordWrap(True)
        layout.addWidget(desc_label)

        status_label = QLabel(t("subtitles.off"))
        status_label.setObjectName("subtitle_card_status")
        layout.addWidget(status_label)

        card.mousePressEvent = lambda e, m=mode: self._on_card_clicked(m)
        card._status_label = status_label  # type: ignore[attr-defined]
        card._mode = mode  # type: ignore[attr-defined]
        return card

    def _on_card_clicked(self, mode: str) -> None:
        if self._current_mode == mode:
            self._stop()
        else:
            if self._current_mode:
                self._stop()
            self._start(mode)

    def _start(self, mode: str) -> None:
        self._current_mode = mode
        self._refresh_devices(mode)
        self._update_cards()
        if mode == "video":
            self.toggle_video.emit()
        elif mode == "call":
            self.toggle_call.emit()

    def _stop(self) -> None:
        self._current_mode = ""
        self._update_cards()

    def set_mode(self, mode: str) -> None:
        """Вызывается извне для синхронизации состояния."""
        self._current_mode = mode
        self._refresh_devices(mode or "video")
        self._update_cards()

    def _update_cards(self) -> None:
        for card in (self._card_video, self._card_call):
            is_active = card._mode == self._current_mode  # type: ignore[attr-defined]
            card._status_label.setText(t("subtitles.on") if is_active else t("subtitles.off"))  # type: ignore[attr-defined]
            card.setProperty("active", is_active)
            card.style().unpolish(card)
            card.style().polish(card)

    def _refresh_devices(self, mode: str) -> None:
        """Populate explicit, user-readable soundcard device choices."""
        self._device_combo.blockSignals(True)
        self._device_combo.clear()
        try:
            import soundcard as soundcard
            devices = soundcard.all_microphones() if mode == "call" else soundcard.all_speakers()
            for device in devices:
                self._device_combo.addItem(device.name, device.name)
        except Exception:
            self._device_combo.addItem("Устройство по умолчанию", "")
        if self._device_combo.count() == 0:
            self._device_combo.addItem("Устройства не найдены", "")
            self._device_combo.setEnabled(False)
        else:
            self._device_combo.setEnabled(True)
            saved = self._settings.value(f"sub_{mode}_device", "", type=str)
            index = self._device_combo.findData(saved)
            self._device_combo.setCurrentIndex(max(0, index))
        self._device_label.setText("Микрофон для звонка" if mode == "call" else "Системный звук для видео")
        self._device_combo.blockSignals(False)

    def _on_device_changed(self, _index: int) -> None:
        mode = self._current_mode or "video"
        self.device_changed.emit(mode, str(self._device_combo.currentData() or ""))

    def _build_slider_row(self, label: str, min_val: int, max_val: int, key: str) -> QWidget:
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(12)

        lbl = QLabel(label)
        lbl.setObjectName("slider_label")
        lbl.setMinimumWidth(110)
        lbl.setWordWrap(True)
        rl.addWidget(lbl)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(min_val, max_val)
        current = self._settings.value(f"sub_{key}", max_val if key == "opacity" else 22, type=int)
        slider.setValue(current)
        slider.setObjectName(f"slider_{key}")
        slider.valueChanged.connect(lambda v, k=key: self._on_slider_changed(k, v))
        rl.addWidget(slider, 1)

        value_lbl = QLabel(str(current))
        value_lbl.setObjectName("slider_value")
        value_lbl.setFixedWidth(30)
        slider._value_label = value_lbl  # type: ignore[attr-defined]
        rl.addWidget(value_lbl)

        return row

    def _on_slider_changed(self, key: str, value: int) -> None:
        self._settings.setValue(f"sub_{key}", value)
        sender = self.sender()
        if hasattr(sender, "_value_label"):
            sender._value_label.setText(str(value))
        self._clear_preset_selection()

    def _apply_preset(self, name: str) -> None:
        preset = _PRESETS[name]
        for key, value in preset.items():
            self._settings.setValue(f"sub_{key}", value)
            slider = self.findChild(QSlider, f"slider_{key}")
            if slider:
                slider.setValue(value)
                if hasattr(slider, "_value_label"):
                    slider._value_label.setText(str(value))
        self._clear_preset_selection()
        btn = getattr(self, f"_preset_{name}", None)
        if btn:
            btn.setChecked(True)

    def _clear_preset_selection(self) -> None:
        for name in _PRESETS:
            btn = getattr(self, f"_preset_{name}", None)
            if btn:
                btn.setChecked(False)

    def get_overlay_config(self) -> dict:
        """Текущие настройки оверлея для SubtitleOverlay."""
        return {
            "font_size": self._settings.value("sub_font_size", 22, type=int),
            "opacity": self._settings.value("sub_opacity", 95, type=int),
            "bg_color": self._settings.value("sub_bg_color", "#0f0f12", type=str),
        }

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(
            f"""
            QWidget#subtitles_page {{ background: {p["base"]}; }}
            QLabel#subtitles_title {{
                font-size: 24px; font-weight: 700; color: {p["text"]};
            }}
            QLabel#subtitles_subtitle {{
                color: {p["muted_text"]}; font-size: 13px;
            }}
            QLabel#subtitles_section_label {{
                color: {p["text"]}; font-size: 14px; font-weight: 600;
            }}
            QFrame#subtitle_mode_card {{
                background: {p["surface_elevated"]};
                border: 1px solid {p["border_default"]};
                border-radius: 18px;
            }}
            QFrame#subtitle_mode_card:hover {{
                border-color: {p["border_strong"]};
            }}
            QFrame#subtitle_mode_card[active="true"] {{
                border-color: {p["accent"]};
                background: {p["accent_soft"]};
            }}
            QLabel#subtitle_card_icon {{ font-size: 28px; background: transparent; color: {p["text"]}; }}
            QLabel#subtitle_card_title {{
                font-size: 15px; font-weight: 600; color: {p["text"]};
                background: transparent;
            }}
            QLabel#subtitle_card_desc {{
                font-size: 11px; color: {p["muted"]};
                background: transparent;
            }}
            QLabel#subtitle_card_status {{
                font-size: 11px; color: {p["muted"]};
                background: transparent; margin-top: 4px;
            }}
            QFrame#subtitle_mode_card[active="true"] QLabel#subtitle_card_status {{
                color: #2f6dd5; font-weight: 600;
            }}
            QPushButton#preset_button {{
                background: {p["btn_bg"]}; color: {p["text"]};
                padding: 7px 16px; border: 1px solid {p["border_default"]};
                border-radius: 12px;
            }}
            QPushButton#preset_button:hover {{ background: {p["btn_hover"]}; }}
            QPushButton#preset_button:checked {{
                background: {p["accent"]}; color: white; border-color: {p["accent"]};
            }}
            QLabel#slider_label {{
                color: {p["text"]}; font-size: 12px; background: transparent;
            }}
            QLabel#slider_value {{
                color: {p["muted"]}; font-size: 12px; background: transparent;
            }}
            QSlider::groove:horizontal {{
                height: 4px; background: {p["btn_bg"]}; border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                width: 14px; height: 14px; margin: -5px 0;
                background: {p["accent"]}; border-radius: 7px;
            }}
            QSlider::sub-page:horizontal {{
                background: {p["accent"]}; border-radius: 2px;
            }}
            QComboBox#subtitle_device_combo {{
                background: {p["input_bg"]}; color: {p["text"]}; border: 1px solid {p["input_border"]};
                border-radius: 10px; padding: 8px 12px;
            }}
            """
        )
