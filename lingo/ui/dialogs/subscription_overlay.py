"""Оверлей «Подписка истекла» — блокирует всю программу."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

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


class SubscriptionOverlay(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)

        screen = QApplication.primaryScreen()
        screen_w = screen.size().width() if screen else 1920
        screen_h = screen.size().height() if screen else 1080

        if screen:
            self.setGeometry(screen.geometry())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._bg_label = QLabel(self)
        self._bg_label.setObjectName("bg_full")
        self._bg_label.setGeometry(0, 0, screen_w, screen_h)
        bg_pixmap = _load_pixmap("auth_bg.png")
        if bg_pixmap:
            self._bg_label.setPixmap(bg_pixmap.scaled(
                QSize(screen_w, screen_h),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            ))
        self._bg_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._bg_label.lower()

        overlay = QWidget(self)
        overlay.setObjectName("overlay_bg")
        overlay.setGeometry(0, 0, screen_w, screen_h)

        left_text = QWidget(self)
        left_text.setObjectName("left_text_panel")
        left_text.setGeometry(0, 0, screen_w // 2, screen_h)
        lt_lay = QVBoxLayout(left_text)
        lt_lay.setContentsMargins(80, 60, 80, 80)
        lt_lay.setSpacing(12)

        lt_lay.addStretch(1)

        logo_row = QHBoxLayout()
        logo_row.setSpacing(14)
        logo_row.setAlignment(Qt.AlignmentFlag.AlignLeft)

        logo_pixmap = _load_pixmap("Icon.svg")
        if logo_pixmap:
            logo_label = QLabel(left_text)
            logo_label.setPixmap(logo_pixmap.scaled(
                QSize(56, 56),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            ))
            logo_label.setObjectName("logo_label")
            logo_row.addWidget(logo_label)

        app_name = QLabel("Lingo", left_text)
        app_name.setObjectName("app_name_label")
        logo_row.addWidget(app_name)

        lt_lay.addLayout(logo_row)

        brand_desc = QLabel(t("subscription.desc"), left_text)
        brand_desc.setObjectName("brand_desc")
        lt_lay.addWidget(brand_desc)

        lt_lay.addStretch(3)

        left_text.raise_()

        form_card = QWidget(self)
        form_card.setObjectName("form_card")
        form_card_w = 380
        form_card_h = 420
        form_card_x = screen_w - form_card_w - 80
        form_card_y = (screen_h - form_card_h) // 2
        form_card.setGeometry(form_card_x, form_card_y, form_card_w, form_card_h)
        form_lay = QVBoxLayout(form_card)
        form_lay.setContentsMargins(36, 36, 36, 36)
        form_lay.setSpacing(14)

        lock_icon = QLabel("🔒", form_card)
        lock_icon.setObjectName("lock_icon")
        lock_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        form_lay.addWidget(lock_icon)

        form_title = QLabel(t("subscription.title"), form_card)
        form_title.setObjectName("form_title")
        form_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        form_lay.addWidget(form_title)

        desc = QLabel(t("subscription.desc"), form_card)
        desc.setObjectName("desc_text")
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setWordWrap(True)
        form_lay.addWidget(desc)

        form_lay.addSpacing(20)

        buy_btn = QPushButton(t("subscription.buy_btn"), form_card)
        buy_btn.setObjectName("primary_btn")
        buy_btn.setFixedHeight(48)
        buy_btn.clicked.connect(self._on_buy)
        form_lay.addWidget(buy_btn)

        close_btn = QPushButton(t("subscription.close_btn"), form_card)
        close_btn.setObjectName("secondary_btn")
        close_btn.setFixedHeight(48)
        close_btn.clicked.connect(self._on_close)
        form_lay.addWidget(close_btn)

        form_lay.addStretch(1)

        form_card.raise_()

        self._apply_style()

    def _on_buy(self) -> None:
        QMessageBox.information(
            self,
            t("subscription.title"),
            "Покупка подписки скоро будет доступна!\nПодписка будет доступна через Firebase + Stripe."
        )

    def _on_close(self) -> None:
        self.reject()
        QApplication.quit()

    def _apply_style(self) -> None:
        self.setStyleSheet("""
            QDialog {
                background: #1a1a2e;
            }
            QLabel#bg_full {
                background: transparent;
            }
            QWidget#overlay_bg {
                background: rgba(0, 0, 0, 0.3);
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
                font-size: 32px;
                font-weight: 700;
                background: transparent;
            }
            QLabel#brand_desc {
                color: rgba(255, 255, 255, 0.9);
                font-size: 16px;
                background: transparent;
            }
            QLabel#lock_icon {
                font-size: 72px;
                background: transparent;
            }
            QLabel#form_title {
                color: #e74c3c;
                font-size: 24px;
                font-weight: 700;
                background: transparent;
            }
            QLabel#desc_text {
                color: #666;
                font-size: 14px;
                background: transparent;
            }
            QPushButton#primary_btn {
                background: #6c5ce7;
                color: #ffffff;
                border: none;
                border-radius: 8px;
                padding: 12px;
                font-size: 15px;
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
                padding: 10px;
                font-size: 13px;
            }
            QPushButton#secondary_btn:hover {
                background: #f5f5f5;
            }
        """)

    def closeEvent(self, event):
        event.ignore()
        self._on_close()
