"""Диалог ввода Master Key для активации лицензии на 1 год."""

from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lingo.account.master_key import MASTER_KEY_PATTERN, validate_master_key
from lingo.account.license import License, save_license
from lingo.i18n import t


def _assets_dir() -> str:
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    return os.path.join(base, "assets")


def _load_pixmap(name: str) -> QPixmap | None:
    path = os.path.join(_assets_dir(), name)
    if not os.path.exists(path):
        return None
    pix = QPixmap(path)
    return pix if not pix.isNull() else None


class MasterKeyDialog(QDialog):
    def __init__(self, user_id: str = "local", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("master_key.title"))
        self.setFixedSize(780, 480)
        self._user_id = user_id

        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._bg_label = QLabel(self)
        self._bg_label.setObjectName("bg_full")
        self._bg_label.setGeometry(0, 0, 780, 480)
        bg_pixmap = _load_pixmap("auth_bg.png")
        if bg_pixmap:
            self._bg_label.setPixmap(bg_pixmap.scaled(
                QSize(780, 480),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            ))
        self._bg_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._bg_label.lower()

        left_text = QWidget(self)
        left_text.setObjectName("left_text_panel")
        left_text.setGeometry(0, 0, 450, 480)
        lt_lay = QVBoxLayout(left_text)
        lt_lay.setContentsMargins(50, 40, 50, 50)
        lt_lay.setSpacing(10)

        lt_lay.addStretch(1)

        logo_row = QHBoxLayout()
        logo_row.setSpacing(12)
        logo_row.setAlignment(Qt.AlignmentFlag.AlignLeft)

        logo_pixmap = _load_pixmap("logo.png")
        if logo_pixmap:
            logo_label = QLabel(left_text)
            logo_label.setPixmap(logo_pixmap.scaled(
                QSize(48, 48),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            ))
            logo_label.setObjectName("logo_label")
            logo_row.addWidget(logo_label)

        app_name = QLabel("Lingo", left_text)
        app_name.setObjectName("app_name_label")
        logo_row.addWidget(app_name)

        lt_lay.addLayout(logo_row)

        brand_desc = QLabel(t("master_key.hint"), left_text)
        brand_desc.setObjectName("brand_desc")
        lt_lay.addWidget(brand_desc)

        lt_lay.addStretch(3)

        left_text.raise_()

        form_card = QWidget(self)
        form_card.setObjectName("form_card")
        form_card.setGeometry(460, 60, 290, 360)
        form_lay = QVBoxLayout(form_card)
        form_lay.setContentsMargins(28, 28, 28, 28)
        form_lay.setSpacing(10)

        form_title = QLabel(t("master_key.title"), form_card)
        form_title.setObjectName("form_title")
        form_lay.addWidget(form_title)

        form_lay.addSpacing(12)

        key_label = QLabel("Ключ", form_card)
        key_label.setObjectName("field_label")
        form_lay.addWidget(key_label)

        self.key_input = QLineEdit(form_card)
        self.key_input.setObjectName("input_field")
        self.key_input.setPlaceholderText("LINGO-XXXX-XXXX-XXXX-XXXX")
        self.key_input.setMaxLength(25)
        form_lay.addWidget(self.key_input)

        form_lay.addSpacing(12)

        activate_btn = QPushButton(t("master_key.activate"), form_card)
        activate_btn.setObjectName("primary_btn")
        activate_btn.setDefault(True)
        activate_btn.clicked.connect(self._on_activate)
        form_lay.addWidget(activate_btn)

        cancel_btn = QPushButton(t("common.cancel"), form_card)
        cancel_btn.setObjectName("secondary_btn")
        cancel_btn.clicked.connect(self.reject)
        form_lay.addWidget(cancel_btn)

        form_lay.addStretch(1)

        form_card.raise_()

        self._apply_style()

    def _on_activate(self) -> None:
        key = self.key_input.text().strip().upper()
        if not MASTER_KEY_PATTERN.match(key):
            QMessageBox.warning(self, t("common.error"), t("master_key.invalid"))
            return
        if validate_master_key(key, self._user_id):
            now = time.time()
            lic = License(
                type="paid",
                user_id=self._user_id,
                expires_at=now + 365 * 86400,
            )
            save_license(lic)
            QMessageBox.information(self, t("common.ok"), t("master_key.success"))
            self.accept()
        else:
            QMessageBox.warning(self, t("common.error"), t("master_key.invalid"))

    def _apply_style(self) -> None:
        self.setStyleSheet("""
            QDialog {
                background: #1a1a2e;
            }
            QLabel#bg_full {
                background: transparent;
            }
            QWidget#left_text_panel {
                background: transparent;
            }
            QWidget#form_card {
                background: rgba(255, 255, 255, 0.95);
                border-radius: 16px;
            }
            QLabel#logo_label {
                background: transparent;
            }
            QLabel#app_name_label {
                color: #ffffff;
                font-size: 26px;
                font-weight: 700;
                background: transparent;
            }
            QLabel#brand_desc {
                color: rgba(255, 255, 255, 0.85);
                font-size: 14px;
                background: transparent;
            }
            QLabel#form_title {
                color: #1a1a2e;
                font-size: 20px;
                font-weight: 700;
                background: transparent;
            }
            QLabel#field_label {
                color: #555;
                font-size: 12px;
                background: transparent;
            }
            QLineEdit#input_field {
                background: #ffffff;
                color: #1a1a2e;
                border: 2px solid #e0e0e0;
                border-radius: 8px;
                padding: 10px 12px;
                font-size: 14px;
                font-family: monospace;
            }
            QLineEdit#input_field:focus {
                border: 2px solid #6c5ce7;
            }
            QPushButton#primary_btn {
                background: #6c5ce7;
                color: #ffffff;
                border: none;
                border-radius: 8px;
                padding: 10px;
                font-size: 14px;
                font-weight: 600;
            }
            QPushButton#primary_btn:hover {
                background: #5a4bd1;
            }
            QPushButton#secondary_btn {
                background: transparent;
                color: #888;
                border: 1px solid #e0e0e0;
                border-radius: 8px;
                padding: 8px;
                font-size: 12px;
            }
            QPushButton#secondary_btn:hover {
                background: #f5f5f5;
            }
        """)
