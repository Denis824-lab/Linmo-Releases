"""Страница «Переводчик» — обёртка над существующим `TranslatorWindow`.

Сейчас (этап 1.1) мы не рефакторим 1500 строк переводчика, а лишь
встраиваем уже работающее окно в страницу стека: создаём `TranslatorWindow`
как обычный дочерний виджет (`Qt.Widget`-флаг убирает у него поведение
top-level окна) и кладём в layout. Меню QMainWindow прячем — все его
пункты («Языки», «Вид», «Субтитры», «Горячие клавиши») переехали в
страницу «Настройки» (см. `SettingsPage`). Статусбар оставляем — он
показывает прогресс перевода, распознавания и т.п.

Метод `shutdown()` явно зовётся `MainWindow.closeEvent`, потому что у
встроенных не-top-level виджетов собственный `closeEvent` не срабатывает,
а в `TranslatorWindow.closeEvent` лежит важная очистка (остановка
субтитров, отвязка глобальных горячих клавиш и т.п.).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QVBoxLayout, QWidget

from lingo.translator_window import TranslatorWindow


class TranslatorPage(QWidget):
    """QWidget, внутри которого живёт `TranslatorWindow`."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("translator_page")

        # `Qt.Widget` снимает с QMainWindow флаги top-level окна, чтобы оно
        # вело себя как обычный дочерний виджет внутри layout-а.
        self.window_widget = TranslatorWindow()
        self.window_widget.setWindowFlags(Qt.WindowType.Widget)
        # Меню теперь живёт в «Настройках» — внутри страницы оно лишнее.
        self.window_widget.menuBar().setVisible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.window_widget)

    def shutdown(self) -> None:
        """Прокинуть закрытие во встроенное окно (см. модульный docstring)."""
        try:
            event = QCloseEvent()
            self.window_widget.closeEvent(event)
        except Exception:
            # В шеле приложения не должны падать на чужой ошибке очистки.
            pass
