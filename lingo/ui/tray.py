"""Системная (tray) иконка Lingo с контекстным меню быстрых действий.

Иконка живёт в трее ОС и предоставляет:
  - показ / скрытие главного окна (по клику и двойному клику);
  - включение/выключение субтитров (видео / звонок);
  - выход из приложения.

TrayIcon не знает о внутренностях TranslatorWindow — он общается с ним
через публичные методы и сигналы, которые прокидывает MainWindow.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QAction, QCloseEvent, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget

from lingo.i18n import t
from lingo.ui.theme import get_palette


class TrayIcon(QSystemTrayIcon):
    """Системная иконка с контекстным меню."""

    show_requested = Signal()
    hide_requested = Signal()
    toggle_video_subtitles = Signal()
    toggle_call_subtitles = Signal()
    toggle_mini_mode = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        icon: QIcon | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if icon is not None:
            self.setIcon(icon)
        self.setToolTip("Lingo")

        menu = QMenu()

        self._act_show = menu.addAction(t("tray.show"))
        self._act_show.triggered.connect(self.show_requested.emit)

        self._act_hide = menu.addAction(t("tray.hide"))
        self._act_hide.triggered.connect(self.hide_requested.emit)

        menu.addSeparator()

        self._act_video = menu.addAction(t("tray.video_subtitles"))
        self._act_video.setCheckable(True)
        self._act_video.triggered.connect(self.toggle_video_subtitles.emit)

        self._act_call = menu.addAction(t("tray.call_subtitles"))
        self._act_call.setCheckable(True)
        self._act_call.triggered.connect(self.toggle_call_subtitles.emit)

        menu.addSeparator()

        self._act_mini = menu.addAction(t("tray.mini_mode"))
        self._act_mini.setCheckable(True)
        self._act_mini.triggered.connect(self.toggle_mini_mode.emit)

        menu.addSeparator()

        self._act_quit = menu.addAction(t("tray.quit"))
        self._act_quit.triggered.connect(self.quit_requested.emit)

        p = get_palette()
        menu.setStyleSheet(
            f"QMenu {{ background: {p['base']}; color: {p['text']}; border: 1px solid {p['card_border']}; }}"
            f"QMenu::item:selected {{ background: {p['btn_hover']}; }}"
        )
        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def set_subtitle_mode(self, mode: str) -> None:
        """Обновить состояние чекбоксов в меню."""
        self._act_video.setChecked(mode == "video")
        self._act_call.setChecked(mode == "call")

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            if self.isVisible():
                self.show_requested.emit()
