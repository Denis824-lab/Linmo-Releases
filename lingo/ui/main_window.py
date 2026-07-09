"""Главное окно Lingo: сайдбар слева + переключаемые страницы справа.

Это новый «каркас» приложения, который заменяет прямой запуск
`TranslatorWindow` из `main.py`. Сайдбар (`Sidebar`) шлёт сигнал
`current_changed(section_id)`, окно переключает соответствующую страницу
в `QStackedWidget`.

Пока реальной реализации удостоилась только секция «Переводчик» — она
оборачивает существующий `TranslatorWindow` (см. `TranslatorPage`).
Остальные секции показывают `StubPage` с текстом «Скоро». По мере
переезда фич (субтитры, скриншот, история, настройки, аккаунт) каждая
заглушка заменяется реальной страницей без правок этого файла —
достаточно зарегистрировать новый виджет в `_pages`.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from lingo.ui.mini_window import MiniWindow
from lingo.ui.pages.account_page import AccountPage
from lingo.ui.pages.settings_page import SettingsPage
from lingo.ui.pages.subtitles_page import SubtitlesPage
from lingo.ui.pages.stub_page import StubPage
from lingo.ui.pages.translator_page import TranslatorPage
from lingo.ui.sidebar import DEFAULT_SECTIONS, Sidebar, SidebarSection
from lingo.ui.theme import get_palette, set_palette
from lingo.ui.tray import TrayIcon


class MainWindow(QMainWindow):
    """Каркас приложения: `Sidebar | QStackedWidget`."""

    def __init__(self, icon: QIcon | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Lingo")
        self.resize(1100, 640)
        self.setMinimumSize(820, 520)
        self._app_icon = icon
        if icon is not None:
            self.setWindowIcon(icon)

        self.sidebar = Sidebar(parent=self)
        self.stack = QStackedWidget(self)

        self._pages: dict[str, QWidget] = {}
        self._theme_mode = "dark"
        self._build_pages(DEFAULT_SECTIONS)

        central = QWidget(self)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.sidebar.current_changed.connect(self._on_section_changed)
        initial = self.sidebar.current_section()
        if initial:
            self._on_section_changed(initial)

        self._build_tray(icon)

        self._mini_window: MiniWindow | None = None

        self._apply_theme()

        QGuiApplication.styleHints().colorSchemeChanged.connect(
            self._on_system_color_scheme_changed
        )

    def _build_pages(self, sections: tuple[SidebarSection, ...]) -> None:
        """Создать по странице на каждую секцию сайдбара.

        Сначала создаём `TranslatorPage` — она держит ссылку на встроенный
        `TranslatorWindow`, который нужен `SettingsPage` для вызова уже
        существующих действий (фон, шрифт, языки, горячие клавиши).
        """
        translator_page = TranslatorPage(self)
        self._translator_page = translator_page
        self._subtitles_page: SubtitlesPage | None = None

        for section in sections:
            if section.section_id == "translator":
                widget: QWidget = translator_page
            elif section.section_id == "subtitles":
                sp = SubtitlesPage(parent=self)
                sp.toggle_video.connect(
                    lambda: translator_page.window_widget.toggle_subtitles("video")
                )
                sp.toggle_call.connect(
                    lambda: translator_page.window_widget.toggle_subtitles("call")
                )
                translator_page.window_widget.subtitle_mode_changed.connect(
                    sp.set_mode
                )
                self._subtitles_page = sp
                widget = sp
            elif section.section_id == "settings":
                widget = SettingsPage(
                    translator=translator_page.window_widget, parent=self
                )
            elif section.section_id == "screen":
                from lingo.ui.pages.image_translate_page import ImageTranslatePage
                widget = ImageTranslatePage(
                    translator_window=translator_page.window_widget, parent=self
                )
            elif section.section_id == "documents":
                from lingo.ui.pages.documents_page import DocumentsPage
                widget = DocumentsPage(
                    translator_window=translator_page.window_widget, parent=self
                )
            elif section.section_id == "history":
                from lingo.ui.pages.history_page import HistoryPage
                widget = HistoryPage(
                    translator=translator_page.window_widget, parent=self
                )
            elif section.section_id == "account":
                widget = AccountPage(parent=self)
            else:
                widget = StubPage(
                    title=section.label, icon=section.icon, parent=self
                )
            self._pages[section.section_id] = widget
            self.stack.addWidget(widget)

    def _on_section_changed(self, section_id: str) -> None:
        page = self._pages.get(section_id)
        if page is None:
            return
        self.stack.setCurrentWidget(page)

    def _build_tray(self, icon: QIcon | None) -> None:
        self.tray = TrayIcon(icon=icon, parent=self)
        self.tray.show_requested.connect(self._tray_show)
        self.tray.hide_requested.connect(self._tray_hide)
        self.tray.toggle_video_subtitles.connect(self._tray_toggle_video)
        self.tray.toggle_call_subtitles.connect(self._tray_toggle_call)
        self.tray.toggle_mini_mode.connect(self._tray_toggle_mini)
        self.tray.quit_requested.connect(self._tray_quit)

        translator_page = self._pages.get("translator")
        if isinstance(translator_page, TranslatorPage):
            translator_page.window_widget.subtitle_mode_changed.connect(
                self.tray.set_subtitle_mode
            )

        self.tray.show()

    def _tray_show(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _tray_hide(self) -> None:
        self.hide()

    def _tray_toggle_video(self) -> None:
        translator_page = self._pages.get("translator")
        if isinstance(translator_page, TranslatorPage):
            translator_page.window_widget.toggle_subtitles("video")

    def _tray_toggle_call(self) -> None:
        translator_page = self._pages.get("translator")
        if isinstance(translator_page, TranslatorPage):
            translator_page.window_widget.toggle_subtitles("call")

    def _tray_toggle_mini(self) -> None:
        if self._mini_window is not None and self._mini_window.isVisible():
            self._mini_window.close()
            self._mini_window = None
            self.tray._act_mini.setChecked(False)
        else:
            self._show_mini()

    def _show_mini(self) -> None:
        if self._mini_window is None:
            self._mini_window = MiniWindow()
            self._mini_window.closed.connect(self._on_mini_closed)
        self._mini_window._apply_theme()
        self._mini_window.show()
        self._mini_window.raise_()
        self.tray._act_mini.setChecked(True)

    def _on_mini_closed(self) -> None:
        self._mini_window = None
        self.tray._act_mini.setChecked(False)

    def _tray_quit(self) -> None:
        self.tray.hide()
        translator = self._pages.get("translator")
        if isinstance(translator, TranslatorPage):
            translator.shutdown()
        QApplication.quit()

    # ---------------------------------------------------------- тема
    def _apply_theme(self) -> None:
        mode = self._theme_mode
        if mode == "system":
            scheme = QGuiApplication.styleHints().colorScheme()
            mode = "dark" if scheme == Qt.ColorScheme.Dark else "light"

        translator_page = self._pages.get("translator")
        has_bg = False
        if isinstance(translator_page, TranslatorPage):
            has_bg = bool(translator_page.window_widget._bg_image)
            translator_page.window_widget.set_theme_mode(mode)

        p = set_palette(mode, has_bg)
        self.setStyleSheet(
            f"""
            QMainWindow {{ background: {p["base"]}; }}
            QStackedWidget {{ background: transparent; }}
            QScrollBar:vertical {{
                background: transparent;
                width: 10px;
                margin: 6px 2px 6px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {p["scrollbar"]};
                border-radius: 5px;
                min-height: 36px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {p["scrollbar_hover"]};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,
            QScrollBar:horizontal, QScrollBar::handle:horizontal,
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: transparent;
                border: none;
                height: 0px;
                width: 0px;
            }}
            """
        )
        self.sidebar._apply_style()
        for page in self._pages.values():
            apply_style = getattr(page, "_apply_style", None)
            if callable(apply_style):
                apply_style()

    def set_theme_mode(self, mode: str) -> None:
        if mode not in {"dark", "light", "system"}:
            return
        self._theme_mode = mode
        self._apply_theme()

    def current_theme_mode(self) -> str:
        return self._theme_mode

    def _on_system_color_scheme_changed(self, _scheme: Qt.ColorScheme) -> None:
        if self._theme_mode == "system":
            self._apply_theme()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.tray.isVisible():
            event.ignore()
            self.hide()
        else:
            translator = self._pages.get("translator")
            if isinstance(translator, TranslatorPage):
                translator.shutdown()
            super().closeEvent(event)
