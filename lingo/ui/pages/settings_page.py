"""Страница «Настройки» — единое окно с вкладками.

Заменяет разбросанные пункты меню старого `TranslatorWindow`
(«Языки», «Вид», «Субтитры», «Горячие клавиши») и резервирует места под
будущие настройки («Общие», «Перевод», «Аккаунт»).

Вкладки делегируют работу методам уже существующего `TranslatorWindow`
(переданному в конструкторе), а не дублируют логику. Это даёт две вещи:
1) фичи сразу работают из новых настроек, без переписывания;
2) когда соответствующая логика поедет в собственные модули, страница
   почти не изменится — изменятся только импорты.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QSettings
from PySide6.QtGui import QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from lingo.translator_window import (
    DEFAULT_HOTKEYS,
    HOTKEY_LABELS,
    TranslatorWindow,
)

from lingo.i18n import t, set_language, current_language
from lingo.ui.theme import get_palette
from lingo.ui.widgets import AppComboBox, AppSpinBox
from lingo.ui.widgets import ToggleSwitch

_TAB_PADDING = 16


def _qt_to_keyboard(seq_text: str) -> str:
    # Дублируем `translator_window._qt_to_keyboard`, чтобы не тянуть имя
    # с подчёркиванием (модуль-private). Одна строка — не страшно.
    return seq_text.strip().lower().replace("meta", "windows")


def _placeholder(text: str) -> QLabel:
    label = QLabel(f"{text}\n\n{t('settings.placeholder_hint')}")
    label.setWordWrap(True)
    label.setStyleSheet("color: #888f9a; font-size: 12px;")
    return label


class SettingsPage(QWidget):
    """Сама страница: заголовок + QTabWidget с шестью вкладками."""

    def __init__(
        self, translator: TranslatorWindow, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settings_page")
        self._translator = translator

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        title = QLabel(t("settings.title"), self)
        title.setObjectName("settings_title")
        layout.addWidget(title)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_general_tab(), t("settings.tab_general"))
        self.tabs.addTab(self._build_translation_tab(), t("settings.tab_translation"))
        self.tabs.addTab(self._build_hotkeys_tab(), t("settings.tab_hotkeys"))
        self.tabs.addTab(self._build_appearance_tab(), t("settings.tab_appearance"))
        self.tabs.addTab(self._build_account_tab(), t("settings.tab_account"))
        self.tabs.addTab(self._build_help_tab(), t("settings.tab_help"))
        layout.addWidget(self.tabs, 1)

        self._apply_style()

    # ----------------------------------------------------------- вкладки
    def _build_general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(_TAB_PADDING, _TAB_PADDING, _TAB_PADDING, _TAB_PADDING)

        layout.addWidget(QLabel(t("settings.general_language")))
        self.lang_combo = AppComboBox()
        self.lang_combo.addItem(t("settings.language_ru"), "ru")
        self.lang_combo.addItem(t("settings.language_en"), "en")
        self.lang_combo.addItem(t("settings.language_auto"), "auto")
        current_lang = current_language()
        _s = QSettings("Lingo", "Lingo")
        saved = str(_s.value("language", "auto"))
        index = self.lang_combo.findData(saved)
        if index >= 0:
            self.lang_combo.setCurrentIndex(index)
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        lang_row = QHBoxLayout()
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch(1)
        layout.addLayout(lang_row)

        layout.addSpacing(16)

        export_btn = QPushButton(t("settings.general_export"))
        export_btn.clicked.connect(self._on_export_settings)
        import_btn = QPushButton(t("settings.general_import"))
        import_btn.clicked.connect(self._on_import_settings)
        io_row = QHBoxLayout()
        io_row.addWidget(export_btn)
        io_row.addWidget(import_btn)
        io_row.addStretch(1)
        layout.addLayout(io_row)

        layout.addSpacing(18)
        from lingo.core.updates import current_version

        version_card = QLabel(
            f"<b>{t('settings.version_label')}</b><br>"
            f"<span style='font-size:18px; font-weight:700'>{current_version()}</span>",
            page,
        )
        version_card.setObjectName("settings_version_card")
        version_card.setTextFormat(Qt.TextFormat.RichText)
        version_card.setContentsMargins(16, 12, 16, 12)
        layout.addWidget(version_card)

        layout.addStretch(1)
        return page

    def _build_translation_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(_TAB_PADDING, _TAB_PADDING, _TAB_PADDING, _TAB_PADDING)
        layout.addWidget(
            _placeholder(
                "Поставщик перевода (Google / DeepL / OpenAI),\n"
                "тематический режим (IT, медицина, юриспруденция),\n"
                "пользовательский глоссарий."
            )
        )
        layout.addStretch(1)
        return page

    def _build_hotkeys_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(_TAB_PADDING, _TAB_PADDING, _TAB_PADDING, _TAB_PADDING)
        layout.addWidget(
            QLabel(t("settings.hotkeys_hint"))
        )

        form = QFormLayout()
        form.setVerticalSpacing(8)
        self._hotkey_edits: dict[str, QKeySequenceEdit] = {}
        for action, label in HOTKEY_LABELS.items():
            edit = QKeySequenceEdit()
            edit.setKeySequence(
                QKeySequence(self._translator.hotkeys.get(action, ""))
            )
            self._hotkey_edits[action] = edit
            form.addRow(t(label) + ":", edit)
        layout.addLayout(form)

        row = QHBoxLayout()
        apply_btn = QPushButton(t("settings.hotkeys_apply"))
        apply_btn.clicked.connect(self._apply_hotkeys)
        reset_btn = QPushButton(t("settings.hotkeys_reset"))
        reset_btn.clicked.connect(self._reset_hotkeys)
        row.addWidget(apply_btn)
        row.addWidget(reset_btn)
        row.addStretch(1)
        layout.addLayout(row)

        layout.addStretch(1)
        return page

    def _build_appearance_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(_TAB_PADDING, _TAB_PADDING, _TAB_PADDING, _TAB_PADDING)
        layout.setSpacing(10)

        layout.addWidget(QLabel(t("settings.appearance_bg")))
        bg_row = QHBoxLayout()
        choose_bg = QPushButton(t("settings.appearance_choose_bg"))
        choose_bg.clicked.connect(self._translator.choose_background)
        clear_bg = QPushButton(t("settings.appearance_remove_bg"))
        clear_bg.clicked.connect(self._translator.remove_background)
        bg_row.addWidget(choose_bg)
        bg_row.addWidget(clear_bg)
        bg_row.addStretch(1)
        layout.addLayout(bg_row)

        layout.addSpacing(8)
        layout.addWidget(QLabel(t("settings.appearance_font_size")))
        font_row = QHBoxLayout()
        self.font_spin = AppSpinBox()
        self.font_spin.setRange(8, 28)
        self.font_spin.setValue(int(self._translator._font_size))
        self.font_spin.setSuffix(" pt")
        self.font_spin.valueChanged.connect(self._on_font_changed)
        font_row.addWidget(self.font_spin)
        font_row.addStretch(1)
        layout.addLayout(font_row)

        layout.addSpacing(8)
        layout.addWidget(QLabel(t("settings.appearance_theme")))
        theme_row = QHBoxLayout()
        self.theme_combo = AppComboBox()
        self.theme_combo.addItem(t("settings.theme_dark"), "dark")
        self.theme_combo.addItem(t("settings.theme_light"), "light")
        self.theme_combo.addItem(t("settings.theme_system"), "system")
        from lingo.ui.main_window import MainWindow
        main = self.window()
        current_mode = main.current_theme_mode() if isinstance(main, MainWindow) else "dark"
        index = self.theme_combo.findData(current_mode)
        if index >= 0:
            self.theme_combo.setCurrentIndex(index)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        theme_row.addWidget(self.theme_combo)
        theme_row.addStretch(1)
        layout.addLayout(theme_row)

        layout.addSpacing(8)
        self.mascot_toggle = ToggleSwitch(t("settings.appearance_mascot"))
        settings = QSettings("Lingo", "Lingo")
        self.mascot_toggle.setChecked(settings.value("mascot_enabled", True, type=bool))
        self.mascot_toggle.toggled.connect(self._on_mascot_toggled)
        layout.addWidget(self.mascot_toggle)

        layout.addStretch(1)
        return page

    def _build_account_tab(self) -> QWidget:
        # Keep settings and sidebar account data on one authoritative surface.
        from lingo.ui.pages.account_page import AccountPage
        return AccountPage(show_title=False)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(_TAB_PADDING, _TAB_PADDING, _TAB_PADDING, _TAB_PADDING)

        from lingo.account.auth import AuthClient
        from lingo.account.license import load_license, license_type_label, days_remaining
        auth = AuthClient()
        lic = load_license()

        if auth.is_authenticated():
            user = auth.current_user()
            email = user.get("email", "") if user else ""
            layout.addWidget(QLabel(f"📧 {email}"))

            if lic and lic.type != "none":
                type_key = license_type_label(lic)
                layout.addWidget(QLabel(f"{t('account.license_type')}: {t(type_key)}"))
                if lic.type != "lifetime" and lic.expires_at > 0:
                    layout.addWidget(QLabel(
                        f"{t('account.license_expires')}: {int(days_remaining(lic))} дн."
                    ))

            logout_btn = QPushButton(t("account.logout_btn"))
            logout_btn.clicked.connect(lambda: (auth.logout(), self._build_account_tab()))
            layout.addWidget(logout_btn)
        else:
            layout.addWidget(QLabel(t("account.sign_in_hint")))
            login_btn = QPushButton(t("account.login"))
            login_btn.clicked.connect(self._on_account_login)
            layout.addWidget(login_btn)

        layout.addStretch(1)
        return page

    def _on_account_login(self) -> None:
        from lingo.ui.dialogs.login_dialog import LoginDialog
        from lingo.account.auth import AuthClient
        auth = AuthClient()
        dlg = LoginDialog(auth, self)
        if dlg.exec() == LoginDialog.DialogCode.Accepted:
            self.tabs.removeTab(4)
            self.tabs.insertTab(4, self._build_account_tab(), t("settings.tab_account"))
            self.tabs.setCurrentIndex(4)

    def _build_help_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(_TAB_PADDING, _TAB_PADDING, _TAB_PADDING, _TAB_PADDING)

        relaunch_btn = QPushButton(t("settings.general_relaunch_onboarding"))
        relaunch_btn.clicked.connect(self._relaunch_onboarding)
        layout.addWidget(relaunch_btn)

        report_btn = QPushButton("Экспортировать beta-отчёт")
        report_btn.clicked.connect(self._export_beta_report)
        layout.addWidget(report_btn)

        layout.addStretch(1)
        return page

    # ----------------------------------------------------------- действия
    def _on_font_changed(self, value: int) -> None:
        delta = value - int(self._translator._font_size)
        if delta:
            self._translator._change_font(delta)

    def _apply_hotkeys(self) -> None:
        new: dict[str, str] = {}
        for action, edit in self._hotkey_edits.items():
            text = edit.keySequence().toString()
            if text:
                new[action] = _qt_to_keyboard(text)
        self._translator.hotkeys = {a: new.get(a, "") for a in DEFAULT_HOTKEYS}
        for action, combo in self._translator.hotkeys.items():
            self._translator.settings.setValue(f"hk_{action}", combo)
        self._translator._apply_hotkeys()
        self._translator.status.showMessage(t("translator.hotkeys_updated"))

    def _reset_hotkeys(self) -> None:
        for action, edit in self._hotkey_edits.items():
            edit.setKeySequence(QKeySequence(DEFAULT_HOTKEYS[action]))
        self._apply_hotkeys()

    def _on_theme_changed(self) -> None:
        mode = self.theme_combo.currentData()
        from lingo.ui.main_window import MainWindow
        main = self.window()
        if isinstance(main, MainWindow):
            main.set_theme_mode(mode)

    def _on_mascot_toggled(self, enabled: bool) -> None:
        from lingo.ui.main_window import MainWindow

        main = self.window()
        if isinstance(main, MainWindow):
            main.set_mascot_enabled(enabled)
        else:
            QSettings("Lingo", "Lingo").setValue("mascot_enabled", enabled)

    def _on_language_changed(self) -> None:
        lang = self.lang_combo.currentData()
        _s = QSettings("Lingo", "Lingo")
        _s.setValue("language", lang)
        set_language(lang)
        QMessageBox.information(
            self,
            t("common.ok"),
            "Язык изменён. Некоторые элементы обновятся после перезапуска."
            if lang != "en" else
            "Language changed. Some elements will update after restart."
        )

    def _relaunch_onboarding(self) -> None:
        _s = QSettings("Lingo", "Lingo")
        _s.setValue("onboarding_done", False)
        from lingo.ui.main_window import MainWindow
        main = self.window()
        if isinstance(main, MainWindow):
            from lingo.ui.pages.onboarding import OnboardingDialog
            dlg = OnboardingDialog(main)
            dlg.exec()

    def _export_beta_report(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить beta-отчёт", "lingo-beta-report.zip", "ZIP (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            from lingo.core.beta_report import export_beta_report
            export_beta_report(path)
            QMessageBox.information(self, "Lingo", "Отчёт создан. Он не отправляется автоматически.")
        except OSError as exc:
            QMessageBox.warning(self, t("common.error"), f"Не удалось создать отчёт: {exc}")

    def _on_export_settings(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, t("settings.general_export"), "lingo_settings.json",
            "JSON (*.json)"
        )
        if not path:
            return
        from lingo.config.io import export_settings
        try:
            export_settings(path)
            QMessageBox.information(self, t("common.ok"), t("settings.general_export_success"))
        except Exception as exc:
            QMessageBox.warning(self, t("common.error"), f"{t('settings.general_import_error')}: {exc}")

    def _on_import_settings(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, t("settings.general_import"), "",
            "JSON (*.json)"
        )
        if not path:
            return
        from lingo.config.io import import_settings
        try:
            import_settings(path)
            QMessageBox.information(self, t("common.ok"), t("settings.general_import_success"))
        except Exception as exc:
            QMessageBox.warning(self, t("common.error"), f"{t('settings.general_import_error')}: {exc}")

    # ----------------------------------------------------------- оформление
    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(
            f"""
            QWidget#settings_page {{ background: {p["base"]}; }}
            QLabel#settings_title {{
                font-size: 24px; font-weight: 700; color: {p["text"]};
            }}
            QLabel#settings_version_card {{
                background: {p["accent_soft"]}; color: {p["text"]};
                border: 1px solid {p["accent"]}; border-radius: 14px;
            }}
            QTabWidget::pane {{
                border: 1px solid {p["tab_border"]}; background: {p["surface_elevated"]};
                border-radius: 16px;
            }}
            QTabBar::tab {{
                background: transparent; color: {p["tab_text"]};
                padding: 10px 16px; border: none;
            }}
            QTabBar::tab:hover {{ color: {p["tab_active_text"]}; }}
            QTabBar::tab:selected {{
                color: {p["tab_active_text"]}; background: {p["accent_soft"]};
                border-bottom: 2px solid {p["accent"]};
                border-top-left-radius: 12px;
                border-top-right-radius: 12px;
            }}
            QLabel {{ color: {p["text"]}; }}
            QPushButton {{
                background: {p["btn_bg"]}; color: {p["text"]};
                padding: 8px 14px; border: 1px solid {p["border_default"]}; border-radius: 12px;
            }}
            QPushButton:hover {{ background: {p["btn_hover"]}; }}
            QPushButton:checked {{ background: {p["accent"]}; color: white; border-color: {p["accent"]}; }}
            QSpinBox, QKeySequenceEdit {{
                background: {p["input_bg"]}; color: {p["text"]};
                border: 1px solid {p["input_border"]}; border-radius: 10px; padding: 6px 8px;
            }}
            """
        )
