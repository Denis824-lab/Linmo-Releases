"""Точка входа Lingo.

Тонкий файл: настраивает QApplication, грузит иконку (она лежит рядом
с этим скриптом в корне проекта) и запускает `MainWindow` — каркас
с сайдбаром слева и переключаемыми страницами справа.

Вся прикладная логика — в пакете `lingo/`.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import sys

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from lingo.core.logging import setup_logging
from lingo.core.screen_snip import (
    ScreenSnipCommandServer,
    enable_windows_dpi_awareness,
    install_windows_jump_list,
    is_screen_snip_request,
    send_screen_snip_request,
    set_windows_app_user_model_id,
)
from lingo.i18n import init_i18n
from lingo.ui.main_window import MainWindow


class UpdateCheckThread(QThread):
    """Keep startup responsive while checking the public release manifest."""

    update_found = Signal(object)

    def run(self) -> None:
        from lingo.core.updates import fetch_update

        release = fetch_update()
        if release is not None:
            self.update_found.emit(release)

if getattr(sys, "frozen", False):
    # In PyInstaller's one-folder mode bundled data lives under ``_internal``
    # and ``sys._MEIPASS`` points at that directory.
    APP_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_app_icon() -> QIcon | None:
    assets_dir = os.path.join(APP_DIR, "assets")
    for name in ("icon.ico", "Icon.svg"):
        path = os.path.join(assets_dir, name)
        if os.path.exists(path):
            return QIcon(path)
    return None


def main() -> None:
    setup_logging(level=logging.INFO)
    logger = logging.getLogger("lingo.startup")

    screen_snip_requested = is_screen_snip_request()
    enable_windows_dpi_awareness()
    set_windows_app_user_model_id()
    app = QApplication(sys.argv)
    app.setApplicationName("Lingo")

    from PySide6.QtCore import QSettings
    _s = QSettings("Lingo", "Lingo")
    init_i18n(_s.value("language", "auto"))

    if screen_snip_requested and send_screen_snip_request():
        logger.info("Screen snip request forwarded to the running Lingo instance")
        return

    logger.info("Запуск Lingo (язык: %s)", _s.value("language", "auto"))

    icon = _load_app_icon()
    if icon:
        app.setWindowIcon(icon)

    from lingo.i18n import t
    install_windows_jump_list(t("screen.snip_task"), t("screen.snip_task_description"))

    # Check before authentication as well: a broken sign-in flow must never
    # prevent an installed client from receiving the fix that resolves it.
    from lingo.config.distribution import is_store_distribution

    if not is_store_distribution():
        def show_update(release) -> None:
            from lingo.core.updates import current_version, launch_installer_after_exit
            from lingo.ui.dialogs.update_dialog import UpdateDialog

            dialog = UpdateDialog(release, current_version(), app.activeWindow())

            def install(path: str) -> None:
                try:
                    launch_installer_after_exit(Path(path))
                except OSError as exc:
                    logger.exception("Could not start updater")
                    from PySide6.QtWidgets import QMessageBox

                    QMessageBox.warning(dialog, "Lingo", f"Не удалось запустить обновление: {exc}")
                    return
                # The installer waits briefly for the app to release its files.
                # This also closes the sign-in dialog when an update is found
                # before the user has an account or can log in.
                app.quit()

            dialog.installer_ready.connect(install)
            dialog.exec()

        update_check = UpdateCheckThread(app)
        update_check.update_found.connect(show_update)
        QTimer.singleShot(600, update_check.start)
        app._lingo_update_check = update_check
    else:
        logger.info("Microsoft Store distribution detected; EXE updater is disabled")

    from lingo.account.auth import AuthClient
    from lingo.account.license import load_license, is_license_valid
    from lingo.account.anti_debug import check_debugger

    if check_debugger():
        logger.warning("Debugger detected!")

    auth = AuthClient()

    if not auth.is_configured and not auth.is_mock:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, "Lingo", auth.configuration_error)
        sys.exit(1)

    # The Spark beta has no callable backend.  A confirmed Firebase Auth
    # identity is therefore the only gate; beta functionality itself remains
    # fully free and does not consume a future trial.
    from lingo.config.release import is_beta_build
    beta_build = is_beta_build()
    if not auth.is_authenticated() or (beta_build and not auth.is_email_verified()):
        from lingo.ui.dialogs.login_dialog import LoginDialog
        dlg = LoginDialog(auth, mandatory=True)
        if dlg.exec() != LoginDialog.DialogCode.Accepted:
            sys.exit(0)

    if not beta_build:
        # The commercial release is intentionally server-authoritative.  It
        # will be moved to the owner's VPS backend before this branch is used.
        from lingo.account.entitlement import EntitlementClient
        entitlement = EntitlementClient(auth)
        cached_license = load_license()
        offline_entitlement = cached_license if cached_license and cached_license.validated_at else None
        if offline_entitlement and offline_entitlement.type == "beta":
            offline_entitlement = None
        lic = (entitlement.refresh() or offline_entitlement) if entitlement.is_configured else offline_entitlement
        if lic is None and entitlement.is_configured and auth.is_email_verified():
            lic = entitlement.claim_trial()
        if lic is None or not is_license_valid(lic):
            window = MainWindow(icon=icon)
            window.show()
            from lingo.ui.dialogs.subscription_overlay import SubscriptionOverlay
            overlay = SubscriptionOverlay(window)
            overlay.exec()
            sys.exit(0)

    window = MainWindow(icon=icon)
    screen_snip_server = ScreenSnipCommandServer(app)
    if screen_snip_server.listen():
        screen_snip_server.screen_snip_requested.connect(window.start_screen_snip)
    else:
        logger.warning("Screen snip IPC server is unavailable; another Lingo process may be starting")
    app._lingo_screen_snip_server = screen_snip_server
    window.show()
    logger.info("Главное окно отображено")

    if not _s.value("onboarding_done", False, type=bool):
        from lingo.ui.pages.onboarding import OnboardingDialog
        dlg = OnboardingDialog(window)
        dlg.exec()
        _s.setValue("onboarding_done", True)

    if screen_snip_requested:
        QTimer.singleShot(450, window.start_screen_snip)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
