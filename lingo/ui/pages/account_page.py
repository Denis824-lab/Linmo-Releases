"""Страница «Аккаунт» — профиль, лицензия, подписка, Master Key."""

from __future__ import annotations

import json
import os

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lingo.account.auth import AuthClient
from lingo.account.license import License, days_remaining, license_type_label, load_license
from lingo.account.trial import get_trial_info
from lingo.config.release import is_beta_build
from lingo.i18n import t
from lingo.ui.theme import get_palette

_PRICING_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "config", "pricing.json")


def _load_pricing() -> dict:
    try:
        with open(_PRICING_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"trial_days": 90, "tiers": []}


class AccountPage(QWidget):
    """Single account surface used by the sidebar and Settings."""

    def __init__(self, parent: QWidget | None = None, *, show_title: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("account_page")
        self._auth = AuthClient()
        self._show_title = show_title
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(24, 24, 24, 24)
        self._layout.setSpacing(12)
        self._refresh()
        self._apply_style()

    def _refresh(self) -> None:
        self._clear_layout(self._layout)

        if self._show_title:
            title = QLabel(t("account.title"), self)
            title.setObjectName("account_title")
            self._layout.addWidget(title)

        if self._auth.is_authenticated():
            self._build_profile()
        else:
            self._build_not_authenticated()

        self._layout.addStretch(1)

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

    def _build_not_authenticated(self) -> None:
        hint = QLabel(t("account.no_account"), self)
        hint.setWordWrap(True)
        self._layout.addWidget(hint)

        btn_row = QHBoxLayout()
        login_btn = QPushButton(t("account.login"), self)
        login_btn.clicked.connect(self._on_login)
        btn_row.addWidget(login_btn)
        reg_btn = QPushButton(t("account.register"), self)
        reg_btn.clicked.connect(self._on_register)
        btn_row.addWidget(reg_btn)
        btn_row.addStretch(1)
        self._layout.addLayout(btn_row)

    def _build_profile(self) -> None:
        user = self._auth.current_user()
        email = user.get("email", "") if user else ""

        card = QFrame(self)
        card.setObjectName("account_card")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(16, 16, 16, 16)
        card_lay.setSpacing(8)

        card_lay.addWidget(QLabel(f"📧 {email}", card))

        lic = load_license()
        if is_beta_build():
            beta_note = QLabel(t("account.beta_access_active"), card)
            beta_note.setWordWrap(True)
            card_lay.addWidget(beta_note)
        elif lic and lic.type != "none":
            type_key = license_type_label(lic)
            card_lay.addWidget(QLabel(f"{t('account.license_type')}: {t(type_key)}"))
            if lic.type == "beta" and is_beta_build():
                beta_note = QLabel("Beta-доступ активен: все функции бесплатны. Ваш 90-дневный trial начнётся после официального релиза.", card)
                beta_note.setWordWrap(True)
                card_lay.addWidget(beta_note)
            if lic.type == "trial":
                info = get_trial_info(lic)
                card_lay.addWidget(QLabel(
                    f"{t('account.trial_remaining')}: {info['days_left']} {t('common.days')}"
                ))
                if info["expired"]:
                    buy_btn = QPushButton(t("subscription.buy_btn"), card)
                    buy_btn.clicked.connect(self._on_buy_subscription)
                    card_lay.addWidget(buy_btn)
            elif lic.type == "paid" and lic.expires_at > 0:
                remaining = days_remaining(lic)
                card_lay.addWidget(QLabel(
                    f"{t('account.license_expires')}: {remaining} {t('common.days')}"
                ))
                if remaining <= 0:
                    buy_btn = QPushButton(t("subscription.buy_btn"), card)
                    buy_btn.clicked.connect(self._on_buy_subscription)
                    card_lay.addWidget(buy_btn)
        else:
            card_lay.addWidget(QLabel(t("account.trial_expired")))
            buy_btn = QPushButton(t("subscription.buy_btn"), card)
            buy_btn.clicked.connect(self._on_buy_subscription)
            card_lay.addWidget(buy_btn)

        self._layout.addWidget(card)

        btn_row = QHBoxLayout()
        logout_btn = QPushButton(t("account.logout_btn"), self)
        logout_btn.clicked.connect(self._on_logout)
        btn_row.addWidget(logout_btn)
        mk_btn = QPushButton(t("account.master_key"), self)
        mk_btn.clicked.connect(self._on_master_key)
        btn_row.addWidget(mk_btn)
        btn_row.addStretch(1)
        self._layout.addLayout(btn_row)

        sync_card = QFrame(self)
        sync_card.setObjectName("account_card")
        sync_lay = QVBoxLayout(sync_card)
        sync_lay.setContentsMargins(16, 16, 16, 16)
        sync_lay.setSpacing(8)

        sync_title = QLabel(t("cloud_sync.title"), sync_card)
        sync_title.setObjectName("account_title")
        sync_lay.addWidget(sync_title)

        sync_desc = QLabel(t("cloud_sync.desc"), sync_card)
        sync_desc.setWordWrap(True)
        sync_lay.addWidget(sync_desc)

        sync_btn_row = QHBoxLayout()
        sync_up_btn = QPushButton(t("cloud_sync.upload"), sync_card)
        sync_up_btn.clicked.connect(self._on_sync_up)
        sync_btn_row.addWidget(sync_up_btn)

        sync_down_btn = QPushButton(t("cloud_sync.download"), sync_card)
        sync_down_btn.clicked.connect(self._on_sync_down)
        sync_btn_row.addWidget(sync_down_btn)

        sync_btn_row.addStretch(1)
        sync_lay.addLayout(sync_btn_row)

        self._sync_status = QLabel("", sync_card)
        sync_lay.addWidget(self._sync_status)

        self._layout.addWidget(sync_card)

    def _on_login(self) -> None:
        from lingo.ui.dialogs.login_dialog import LoginDialog
        dlg = LoginDialog(self._auth, parent=self)
        if dlg.exec() == LoginDialog.DialogCode.Accepted:
            self._refresh()

    def _on_register(self) -> None:
        from lingo.ui.dialogs.login_dialog import LoginDialog
        dlg = LoginDialog(self._auth, parent=self)
        dlg._card_stack.setCurrentIndex(1)
        if dlg.exec() == LoginDialog.DialogCode.Accepted:
            self._refresh()

    def _on_logout(self) -> None:
        self._auth.logout()
        self.window().hide()
        from lingo.ui.dialogs.login_dialog import LoginDialog
        dlg = LoginDialog(self._auth, mandatory=True)
        if dlg.exec() != LoginDialog.DialogCode.Accepted:
            import sys
            sys.exit(0)
        self.window().show()
        self._refresh()

    def _on_buy_subscription(self) -> None:
        QMessageBox.information(
            self,
            t("subscription.title"),
            "Покупка подписки скоро будет доступна!\nПодписка будет доступна через Firebase + Stripe."
        )

    def _on_master_key(self) -> None:
        from lingo.ui.dialogs.master_key_dialog import MasterKeyDialog
        dlg = MasterKeyDialog(auth=self._auth, parent=self)
        if dlg.exec() == MasterKeyDialog.DialogCode.Accepted:
            self._refresh()

    def _on_sync_up(self) -> None:
        from lingo.core.cloud_sync import sync_all_up, _is_available
        if not _is_available():
            QMessageBox.warning(self, t("cloud_sync.title"), t("cloud_sync.not_available"))
            return

        self._sync_status.setText(t("cloud_sync.uploading"))
        from PySide6.QtCore import QThread, Signal

        class _SyncWorker(QThread):
            finished = Signal(dict)
            error = Signal(str)

            def run(self):
                try:
                    result = sync_all_up()
                    self.finished.emit(result)
                except Exception as e:
                    self.error.emit(str(e))

        self._sync_worker = _SyncWorker()
        self._sync_worker.finished.connect(self._on_sync_up_done)
        self._sync_worker.error.connect(self._on_sync_error)
        self._sync_worker.start()

    def _on_sync_up_done(self, stats: dict) -> None:
        self._sync_status.setText(
            t("cloud_sync.upload_done",
              history=stats["history"],
              favorites=stats["favorites"],
              glossary=stats["glossary"])
        )

    def _on_sync_down(self) -> None:
        from lingo.core.cloud_sync import sync_all_down, _is_available
        if not _is_available():
            QMessageBox.warning(self, t("cloud_sync.title"), t("cloud_sync.not_available"))
            return

        reply = QMessageBox.question(
            self,
            t("cloud_sync.title"),
            t("cloud_sync.download_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._sync_status.setText(t("cloud_sync.downloading"))
        from PySide6.QtCore import QThread, Signal

        class _SyncWorker(QThread):
            finished = Signal(dict)
            error = Signal(str)

            def run(self):
                try:
                    result = sync_all_down()
                    self.finished.emit(result)
                except Exception as e:
                    self.error.emit(str(e))

        self._sync_worker = _SyncWorker()
        self._sync_worker.finished.connect(self._on_sync_down_done)
        self._sync_worker.error.connect(self._on_sync_error)
        self._sync_worker.start()

    def _on_sync_down_done(self, stats: dict) -> None:
        self._sync_status.setText(
            t("cloud_sync.download_done",
              history=stats["history"],
              favorites=stats["favorites"],
              glossary=stats["glossary"])
        )

    def _on_sync_error(self, msg: str) -> None:
        self._sync_status.setText(t("cloud_sync.error"))
        QMessageBox.warning(self, t("cloud_sync.title"), f"{t('cloud_sync.error')}: {msg}")

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(f"""
            QWidget#account_page {{ background: {p["base"]}; }}
            QLabel#account_title {{ font-size: 26px; font-weight: 700; color: {p["text"]}; }}
            QLabel {{ color: {p["text"]}; font-size: 13px; }}
            QFrame#account_card {{
                background: {p["card"]}; border: 1px solid {p["card_border"]};
                border-radius: 16px;
            }}
            QPushButton {{
                background: {p["btn_bg"]}; color: {p["text"]};
                padding: 8px 16px; border: 1px solid {p["border_default"]}; border-radius: 10px;
            }}
            QPushButton:hover {{ background: {p["btn_hover"]}; }}
        """)
