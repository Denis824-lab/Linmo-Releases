from __future__ import annotations

import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QLineEdit

from lingo.ui.dialogs import login_dialog
from lingo.ui.dialogs.login_dialog import LoginDialog


class _AuthStub:
    pass


class _SlowAuthStub:
    is_mock = False

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def register(self, email: str, password: str) -> dict:
        self.started.set()
        self.release.wait(timeout=5)
        return {"error": "NETWORK_ERROR"}


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_login_dialog_uses_branded_window_icon() -> None:
    _app()
    dialog = LoginDialog(_AuthStub())
    try:
        assert not dialog.windowIcon().isNull()
    finally:
        dialog.close()


def test_frozen_assets_use_pyinstaller_bundle_directory(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(login_dialog.sys, "frozen", True, raising=False)
    monkeypatch.setattr(login_dialog.sys, "_MEIPASS", str(tmp_path), raising=False)

    assert login_dialog._assets_dir() == str(tmp_path / "assets")


def test_maximized_brand_heading_keeps_compact_line_rhythm() -> None:
    app = _app()
    dialog = LoginDialog(_AuthStub())
    try:
        dialog.resize(1920, 1080)
        dialog._update_responsive_layout()
        app.processEvents()
        heading = dialog._brand_heading
        line_height = QFontMetrics(heading._primary.font()).height()

        assert heading.font_size == 82
        assert 0.90 <= heading.line_advance / line_height <= 0.96
        assert heading._accent.geometry().top() == heading.line_advance
        assert dialog._brand_eyebrow.font().pixelSize() >= 13
    finally:
        dialog.close()


def test_all_password_fields_have_independent_visibility_controls() -> None:
    _app()
    dialog = LoginDialog(_AuthStub())
    try:
        password_fields = (dialog.login_pass, dialog.reg_pass, dialog.reg_pass2)
        assert all(field.echoMode() == QLineEdit.EchoMode.Password for field in password_fields)
        assert all(field.visibility_button.toolTip() == "Показать пароль" for field in password_fields)

        dialog.reg_pass.visibility_button.click()

        assert dialog.reg_pass.echoMode() == QLineEdit.EchoMode.Normal
        assert dialog.reg_pass.password_visible is True
        assert dialog.reg_pass.visibility_button.toolTip() == "Скрыть пароль"
        assert dialog.login_pass.echoMode() == QLineEdit.EchoMode.Password
        assert dialog.reg_pass2.echoMode() == QLineEdit.EchoMode.Password

        dialog.reg_pass.visibility_button.click()
        assert dialog.reg_pass.echoMode() == QLineEdit.EchoMode.Password
        assert dialog.reg_pass.password_visible is False
    finally:
        dialog.close()


def test_registration_network_call_does_not_block_ui_thread(monkeypatch) -> None:
    app = _app()
    auth = _SlowAuthStub()
    dialog = LoginDialog(auth)
    monkeypatch.setattr(login_dialog.QMessageBox, "warning", lambda *args, **kwargs: None)
    try:
        dialog.reg_email.setText("person@example.com")
        dialog.reg_pass.setText("secure-password")
        dialog.reg_pass2.setText("secure-password")

        started_at = time.monotonic()
        dialog._on_register()
        elapsed = time.monotonic() - started_at
        worker = dialog._auth_worker

        assert elapsed < 0.2
        assert worker is not None
        assert auth.started.wait(timeout=1)
        assert worker.isRunning()

        auth.release.set()
        assert worker.wait(2000)
        app.processEvents()
        assert dialog._card_stack.isEnabled()
    finally:
        auth.release.set()
        if dialog._auth_worker is not None:
            dialog._auth_worker.wait(2000)
        dialog.close()
