"""Точка входа Lingo.

Тонкий файл: настраивает QApplication, грузит иконку (она лежит рядом
с этим скриптом в корне проекта) и запускает `MainWindow` — каркас
с сайдбаром слева и переключаемыми страницами справа.

Вся прикладная логика — в пакете `lingo/`.
"""

from __future__ import annotations

import logging
import os
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from lingo.core.logging import setup_logging
from lingo.i18n import init_i18n
from lingo.ui.main_window import MainWindow

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_app_icon() -> QIcon | None:
    assets_dir = os.path.join(APP_DIR, "assets")
    for name in ("icon.ico", "icon.png"):
        path = os.path.join(assets_dir, name)
        if os.path.exists(path):
            return QIcon(path)
    return None


def main() -> None:
    setup_logging(level=logging.INFO)
    logger = logging.getLogger("lingo.startup")

    app = QApplication(sys.argv)
    app.setApplicationName("Lingo")

    from PySide6.QtCore import QSettings
    _s = QSettings("Lingo", "Lingo")
    init_i18n(_s.value("language", "auto"))
    logger.info("Запуск Lingo (язык: %s)", _s.value("language", "auto"))

    icon = _load_app_icon()
    if icon:
        app.setWindowIcon(icon)

    from lingo.account.auth import AuthClient
    from lingo.account.license import load_license, is_license_valid
    from lingo.account.anti_debug import check_debugger

    if check_debugger():
        logger.warning("Debugger detected!")

    auth = AuthClient()

    if not auth.is_authenticated():
        from lingo.ui.dialogs.login_dialog import LoginDialog
        from lingo.i18n import t
        dlg = LoginDialog(auth, mandatory=True)
        if dlg.exec() != LoginDialog.DialogCode.Accepted:
            sys.exit(0)

    from lingo.account.trial import start_trial, is_trial_available

    lic = load_license()
    if lic is None or not is_license_valid(lic):
        user = auth.current_user()
        if user and is_trial_available():
            start_trial(user.get("uid", ""))
            lic = load_license()

    if lic is None or not is_license_valid(lic):
        window = MainWindow(icon=icon)
        window.show()
        from lingo.ui.dialogs.subscription_overlay import SubscriptionOverlay
        overlay = SubscriptionOverlay(window)
        overlay.exec()
        sys.exit(0)

    window = MainWindow(icon=icon)
    window.show()
    logger.info("Главное окно отображено")

    if not _s.value("onboarding_done", False, type=bool):
        from lingo.ui.pages.onboarding import OnboardingDialog
        dlg = OnboardingDialog(window)
        dlg.exec()
        _s.setValue("onboarding_done", True)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
