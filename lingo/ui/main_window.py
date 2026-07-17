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

from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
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
from lingo.ui.mascot import MascotWidget
from lingo.ui.theme import build_application_qss, get_palette, set_palette
from lingo.ui.tray import TrayIcon


class MainWindow(QMainWindow):
    """Каркас приложения: `Sidebar | QStackedWidget`."""

    def __init__(self, icon: QIcon | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Lingo")
        self.resize(1100, 640)
        self.setMinimumSize(820, 520)
        self._app_icon = icon
        self._settings = QSettings("Lingo", "Lingo")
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
        self._sync_responsive_chrome()

        self.sidebar.current_changed.connect(self._on_section_changed)
        initial = self.sidebar.current_section()
        if initial:
            self._on_section_changed(initial)

        self._build_tray(icon)

        self._mini_window: MiniWindow | None = None

        self._apply_theme()
        self._mascot = MascotWidget(settings=self._settings)
        self._connect_mascot_events()

        QGuiApplication.styleHints().colorSchemeChanged.connect(
            self._on_system_color_scheme_changed
        )

    def _connect_mascot_events(self) -> None:
        translator = self._translator_page.window_widget
        translator.mascot_state_requested.connect(self._on_mascot_state)
        translator.screen_capture_requested.connect(self._open_captured_screen_translation)
        screen_page = self._pages.get("screen")
        signal = getattr(screen_page, "mascot_state_requested", None)
        if signal is not None:
            signal.connect(self._on_mascot_state)

    def _on_mascot_state(self, state: str) -> None:
        if self._settings.value("mascot_enabled", True, type=bool):
            self._mascot.set_state(state)

    def set_mascot_enabled(self, enabled: bool) -> None:
        self._settings.setValue("mascot_enabled", bool(enabled))
        self._sync_mascot_visibility()

    def mascot_enabled(self) -> bool:
        return self._settings.value("mascot_enabled", True, type=bool)

    def _default_mascot_position(self) -> QPoint:
        frame = self.frameGeometry()
        return QPoint(frame.right() - self._mascot.width() - 24, frame.top() + 24)

    def _sync_mascot_visibility(self) -> None:
        enabled = self.mascot_enabled()
        should_show = enabled and self.isVisible() and not self.isMinimized() and self._mascot.has_assets()
        if should_show:
            if not self._mascot.isVisible():
                self._mascot.restore_position(self._default_mascot_position())
                self._mascot.show()
        else:
            self._mascot.hide()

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
                sp.device_changed.connect(translator_page.window_widget.set_subtitle_device)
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
            elif section.section_id == "offline":
                from lingo.ui.pages.offline_models_page import OfflineModelsPage
                widget = OfflineModelsPage(parent=self)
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

    def _open_captured_screen_translation(
        self, image, source_lang: str, target_lang: str
    ) -> None:
        """Open the visual screen translator and process an Alt+Z capture."""
        screen_page = self._pages.get("screen")
        if screen_page is None:
            return

        self.sidebar.set_current("screen")
        self.stack.setCurrentWidget(screen_page)
        self.showNormal()
        self.activateWindow()
        self.raise_()

        load_capture = getattr(screen_page, "translate_captured_image", None)
        if callable(load_capture):
            load_capture(image, source_lang, target_lang)

    def _sync_responsive_chrome(self) -> None:
        """Keep navigation from consuming the content area in compact windows."""
        # The content area needs about 760 px at the supported 820 px minimum
        # for forms and the single-image screen preview to stay usable.
        self.sidebar.set_compact(self.width() < 1060)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_responsive_chrome()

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
        self._sync_mascot_visibility()

    def _tray_hide(self) -> None:
        self.hide()
        self._sync_mascot_visibility()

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

    def start_screen_snip(self) -> None:
        """Start the shared capture flow requested by the Windows Jump List."""
        translator_page = self._pages.get("translator")
        if not isinstance(translator_page, TranslatorPage):
            return
        self.showNormal()
        self.activateWindow()
        self.raise_()
        translator_page.window_widget.start_screen_capture()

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

        p = set_palette(mode, has_bg)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_application_qss(p))
        if isinstance(translator_page, TranslatorPage):
            translator_page.window_widget.set_theme_mode(mode)
        # The QApplication stylesheet is the single source of Qt chrome.
        # Clearing a prior per-window sheet prevents stale theme rules winning
        # over the current global palette after a runtime theme switch.
        self.setStyleSheet("")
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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_mascot_visibility()

    def hideEvent(self, event) -> None:
        self._mascot.hide()
        super().hideEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_mascot_visibility()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.tray.isVisible():
            event.ignore()
            self.hide()
        else:
            self._mascot.close()
            translator = self._pages.get("translator")
            if isinstance(translator, TranslatorPage):
                translator.shutdown()
            super().closeEvent(event)
