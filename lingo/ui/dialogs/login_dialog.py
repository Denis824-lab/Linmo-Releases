"""Диалог входа / регистрации в Lingo — frameless, QFrame фон, SVG иконки."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt, QSize, QThread, Signal
from PySide6.QtGui import QPixmap, QIcon, QGuiApplication, QPainter, QColor, QPen
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
    QStackedWidget,
)

from lingo.account.auth import AuthClient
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


def _load_icon(name: str) -> QIcon | None:
    path = os.path.join(_assets_dir(), name)
    if not os.path.exists(path):
        return None
    return QIcon(path)


def _bg_css_path() -> str:
    path = os.path.join(_assets_dir(), "auth_bg.png").replace("\\", "/")
    return path


class _TitleBtn(QLabel):
    clicked = Signal()

    def __init__(self, icon_type: str, parent=None):
        super().__init__(parent)
        self.setFixedSize(32, 28)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._icon_type = icon_type
        self._hovered = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(255, 255, 255, 180)
        if self._hovered:
            color = QColor(255, 255, 255, 255)
        p.setPen(QPen(color, 1.6))
        cx, cy = self.width() // 2, self.height() // 2
        if self._icon_type == "min":
            p.drawLine(cx - 5, cy, cx + 5, cy)
        elif self._icon_type == "max":
            p.drawRect(cx - 5, cy - 5, 10, 10)
        elif self._icon_type == "close":
            p.drawLine(cx - 5, cy - 5, cx + 5, cy + 5)
            p.drawLine(cx + 5, cy - 5, cx - 5, cy + 5)
        p.end()

    def enterEvent(self, e):
        self._hovered = True
        self.update()

    def leaveEvent(self, e):
        self._hovered = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class _OAuthWorker(QThread):
    finished = Signal(dict)

    def __init__(self, auth: AuthClient, provider: str, parent=None):
        super().__init__(parent)
        self._auth = auth
        self._provider = provider

    def run(self):
        method = getattr(self._auth, f"login_with_{self._provider}", None)
        if method:
            result = method()
            if result:
                self.finished.emit(result)


class LoginDialog(QDialog):
    def __init__(self, auth: AuthClient, mandatory: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Lingo — Вход")
        self.setMinimumSize(780, 520)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._auth = auth
        self._mandatory = mandatory
        self._result_user: dict | None = None
        self._drag_pos = None
        self._mode = "login"
        self._oauth_worker: _OAuthWorker | None = None

        self._setup_ui()
        self._apply_style()
        self.adjustSize()
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen:
            geo = screen.geometry()
            x = (geo.width() - self.width()) // 2
            y = (geo.height() - self.height()) // 2
            self.move(x, y)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_pos and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    def _on_close_clicked(self) -> None:
        if self._mandatory:
            sys.exit(0)
        else:
            self.reject()

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(0)
        root.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self._main_bg = QFrame()
        self._main_bg.setObjectName("main_bg_frame")

        bg_layout = QVBoxLayout(self._main_bg)
        bg_layout.setContentsMargins(0, 0, 0, 0)
        bg_layout.setSpacing(0)

        title_bar = QWidget()
        title_bar.setObjectName("title_bar")
        title_bar.setFixedHeight(32)
        tb_layout = QHBoxLayout(title_bar)
        tb_layout.setContentsMargins(8, 0, 4, 0)
        tb_layout.addStretch(1)
        min_btn = _TitleBtn("min")
        min_btn.clicked.connect(self.showMinimized)
        tb_layout.addWidget(min_btn)
        max_btn = _TitleBtn("max")
        max_btn.clicked.connect(self._toggle_maximize)
        tb_layout.addWidget(max_btn)
        close_btn = _TitleBtn("close")
        close_btn.clicked.connect(self._on_close_clicked)
        tb_layout.addWidget(close_btn)
        bg_layout.addWidget(title_bar)

        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        left_panel = QWidget()
        left_panel.setObjectName("left_panel")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(60, 10, 50, 0)
        left_layout.setSpacing(6)
        left_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        logo_row = QHBoxLayout()
        logo_row.setSpacing(12)
        logo_row.setAlignment(Qt.AlignmentFlag.AlignLeft)
        logo_pixmap = _load_pixmap("logo.png")
        if logo_pixmap:
            logo_label = QLabel()
            logo_label.setPixmap(logo_pixmap.scaled(
                QSize(64, 64),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
            logo_label.setObjectName("logo_label")
            logo_label.setContentsMargins(0, 2, 0, 0)
            logo_row.addWidget(logo_label)
        app_name = QLabel("Lingo")
        app_name.setObjectName("app_name_label")
        logo_row.addWidget(app_name)
        left_layout.addLayout(logo_row)
        left_layout.addSpacing(6)
        brand_desc = QLabel(t("login.mandatory_hint"))
        brand_desc.setObjectName("brand_desc")
        brand_desc.setWordWrap(True)
        left_layout.addWidget(brand_desc)
        left_layout.addStretch(1)

        right_container = QWidget()
        right_container.setObjectName("right_container")
        rc_layout = QHBoxLayout(right_container)
        rc_layout.setContentsMargins(0, 10, 40, 14)
        rc_layout.setSpacing(0)

        form_card = QWidget()
        form_card.setObjectName("form_card")
        card_layout = QVBoxLayout(form_card)
        card_layout.setContentsMargins(32, 18, 32, 14)
        card_layout.setSpacing(0)

        self._card_stack = QStackedWidget()
        self._card_stack.addWidget(self._build_login_page())
        self._card_stack.addWidget(self._build_register_page())
        self._card_stack.addWidget(self._build_verify_page())
        card_layout.addWidget(self._card_stack)

        rc_layout.addWidget(form_card)
        content_layout.addWidget(left_panel, 1)
        content_layout.addWidget(right_container, 1)
        bg_layout.addLayout(content_layout)

        root.addWidget(self._main_bg)

    def _build_login_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title = QLabel(t("login.login_btn"))
        title.setObjectName("form_title")
        layout.addWidget(title)
        layout.addSpacing(6)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(4)
        sub_text = QLabel("Новый пользователь?")
        sub_text.setObjectName("subtitle_text")
        sub_row.addWidget(sub_text)
        create_link = QPushButton("Создать учётную запись")
        create_link.setObjectName("inline_link")
        create_link.setCursor(Qt.CursorShape.PointingHandCursor)
        create_link.clicked.connect(lambda: self._card_stack.setCurrentIndex(1))
        sub_row.addWidget(create_link)
        sub_row.addStretch(1)
        layout.addLayout(sub_row)
        layout.addSpacing(16)

        email_label = QLabel(t("login.email_label"))
        email_label.setObjectName("field_label")
        layout.addWidget(email_label)
        layout.addSpacing(4)

        self.login_email = QLineEdit()
        self.login_email.setObjectName("input_field")
        self.login_email.setPlaceholderText("Email")
        self.login_email.setFixedHeight(36)
        layout.addWidget(self.login_email)
        layout.addSpacing(16)

        pass_label = QLabel(t("login.password_label"))
        pass_label.setObjectName("field_label")
        layout.addWidget(pass_label)
        layout.addSpacing(4)

        self.login_pass = QLineEdit()
        self.login_pass.setObjectName("input_field")
        self.login_pass.setPlaceholderText(t("login.password_label"))
        self.login_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.login_pass.setFixedHeight(36)
        self.login_pass.returnPressed.connect(self._on_login)
        layout.addWidget(self.login_pass)
        layout.addSpacing(24)

        login_btn = QPushButton(t("login.login_btn"))
        login_btn.setObjectName("primary_btn")
        login_btn.setDefault(True)
        login_btn.setFixedHeight(38)
        login_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        login_btn.clicked.connect(self._on_login)
        layout.addWidget(login_btn)

        layout.addLayout(self._build_divider())

        sso = self._build_sso_buttons()
        layout.addLayout(sso)
        layout.addSpacing(18)

        layout.addLayout(self._build_bottom_links())
        layout.addStretch(1)
        return page

    def _build_register_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title = QLabel(t("login.register_title"))
        title.setObjectName("form_title")
        layout.addWidget(title)
        layout.addSpacing(6)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(4)
        sub_text = QLabel(t("login.login_link"))
        sub_text.setObjectName("subtitle_text")
        sub_row.addWidget(sub_text)
        login_link = QPushButton(t("login.login_btn"))
        login_link.setObjectName("inline_link")
        login_link.setCursor(Qt.CursorShape.PointingHandCursor)
        login_link.clicked.connect(lambda: self._card_stack.setCurrentIndex(0))
        sub_row.addWidget(login_link)
        sub_row.addStretch(1)
        layout.addLayout(sub_row)
        layout.addSpacing(16)

        email_label = QLabel(t("login.email_label"))
        email_label.setObjectName("field_label")
        layout.addWidget(email_label)
        layout.addSpacing(4)

        self.reg_email = QLineEdit()
        self.reg_email.setObjectName("input_field")
        self.reg_email.setPlaceholderText("Email")
        self.reg_email.setFixedHeight(36)
        layout.addWidget(self.reg_email)
        layout.addSpacing(16)

        pass_label = QLabel(t("login.password_label"))
        pass_label.setObjectName("field_label")
        layout.addWidget(pass_label)
        layout.addSpacing(4)

        self.reg_pass = QLineEdit()
        self.reg_pass.setObjectName("input_field")
        self.reg_pass.setPlaceholderText("Минимум 6 символов")
        self.reg_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.reg_pass.setFixedHeight(36)
        layout.addWidget(self.reg_pass)
        layout.addSpacing(16)

        pass2_label = QLabel("Повторите пароль")
        pass2_label.setObjectName("field_label")
        layout.addWidget(pass2_label)
        layout.addSpacing(4)

        self.reg_pass2 = QLineEdit()
        self.reg_pass2.setObjectName("input_field")
        self.reg_pass2.setPlaceholderText("Пароль ещё раз")
        self.reg_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        self.reg_pass2.setFixedHeight(36)
        self.reg_pass2.returnPressed.connect(self._on_register)
        layout.addWidget(self.reg_pass2)
        layout.addSpacing(24)

        reg_btn = QPushButton(t("login.register_btn"))
        reg_btn.setObjectName("primary_btn")
        reg_btn.setFixedHeight(38)
        reg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reg_btn.clicked.connect(self._on_register)
        layout.addWidget(reg_btn)

        layout.addLayout(self._build_divider())

        sso = self._build_sso_buttons()
        layout.addLayout(sso)
        layout.addSpacing(18)

        layout.addLayout(self._build_bottom_links())
        layout.addStretch(1)
        return page

    def _build_verify_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title = QLabel(t("login.verify_title"))
        title.setObjectName("form_title")
        layout.addWidget(title)
        layout.addSpacing(6)

        desc = QLabel(t("login.verify_desc"))
        desc.setObjectName("subtitle_text")
        desc.setWordWrap(True)
        layout.addWidget(desc)
        layout.addSpacing(24)

        code_label = QLabel(t("login.verify_code_label"))
        code_label.setObjectName("field_label")
        layout.addWidget(code_label)
        layout.addSpacing(4)

        self.verify_code = QLineEdit()
        self.verify_code.setObjectName("input_field")
        self.verify_code.setPlaceholderText("000000")
        self.verify_code.setMaxLength(6)
        self.verify_code.setFixedHeight(36)
        self.verify_code.returnPressed.connect(self._on_verify)
        layout.addWidget(self.verify_code)
        layout.addSpacing(24)

        verify_btn = QPushButton(t("login.verify_btn"))
        verify_btn.setObjectName("primary_btn")
        verify_btn.setFixedHeight(38)
        verify_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        verify_btn.clicked.connect(self._on_verify)
        layout.addWidget(verify_btn)

        layout.addSpacing(12)

        resend_row = QHBoxLayout()
        resend_row.setSpacing(4)
        resend_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        resend_text = QLabel(t("login.verify_no_code"))
        resend_text.setObjectName("subtitle_text")
        resend_row.addWidget(resend_text)
        resend_link = QPushButton(t("login.verify_resend"))
        resend_link.setObjectName("inline_link")
        resend_link.setCursor(Qt.CursorShape.PointingHandCursor)
        resend_link.clicked.connect(self._on_resend_code)
        resend_row.addWidget(resend_link)
        layout.addLayout(resend_row)

        layout.addStretch(1)
        return page

    def _build_divider(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(0)
        layout.setContentsMargins(20, 8, 20, 8)
        line1 = QFrame()
        line1.setFrameShape(QFrame.Shape.HLine)
        line1.setObjectName("divider_line")
        line1.setFixedHeight(1)
        layout.addWidget(line1, 1)
        or_label = QLabel(" Или ")
        or_label.setObjectName("or_label")
        layout.addWidget(or_label)
        line2 = QFrame()
        line2.setFrameShape(QFrame.Shape.HLine)
        line2.setObjectName("divider_line")
        line2.setFixedHeight(1)
        layout.addWidget(line2, 1)
        return layout

    def _build_sso_buttons(self) -> QVBoxLayout:
        sso_layout = QVBoxLayout()
        sso_layout.setContentsMargins(0, 0, 0, 0)
        sso_layout.setSpacing(8)

        google_btn = QPushButton("  Продолжить с Google")
        google_btn.setObjectName("sso_btn")
        google_btn.setFixedHeight(36)
        google_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        google_btn.clicked.connect(lambda: self._on_oauth("google"))
        google_icon = _load_icon("google.svg")
        if google_icon:
            google_btn.setIcon(google_icon)
            google_btn.setIconSize(QSize(24, 24))
        sso_layout.addWidget(google_btn)

        facebook_btn = QPushButton("  Продолжить с Facebook")
        facebook_btn.setObjectName("sso_btn")
        facebook_btn.setFixedHeight(36)
        facebook_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        facebook_btn.clicked.connect(lambda: self._on_oauth("facebook"))
        facebook_icon = _load_icon("facebook.svg")
        if facebook_icon:
            facebook_btn.setIcon(facebook_icon)
            facebook_btn.setIconSize(QSize(24, 24))
        sso_layout.addWidget(facebook_btn)

        apple_btn = QPushButton("  Продолжить с Apple")
        apple_btn.setObjectName("sso_btn")
        apple_btn.setFixedHeight(36)
        apple_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apple_btn.clicked.connect(lambda: self._on_oauth("apple"))
        apple_icon = _load_icon("apple.svg")
        if apple_icon:
            apple_btn.setIcon(apple_icon)
            apple_btn.setIconSize(QSize(24, 24))
        sso_layout.addWidget(apple_btn)

        return sso_layout

    def _build_bottom_links(self) -> QVBoxLayout:
        links_layout = QVBoxLayout()
        links_layout.setContentsMargins(0, 0, 0, 0)
        links_layout.setSpacing(6)

        more_options = QLabel("Дополнительные варианты входа в систему")
        more_options.setObjectName("bottom_link")
        more_options.setAlignment(Qt.AlignmentFlag.AlignCenter)
        more_options.setCursor(Qt.CursorShape.PointingHandCursor)
        links_layout.addWidget(more_options)

        forgot = QLabel("Получить помощь при входе")
        forgot.setObjectName("bottom_link")
        forgot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        forgot.setCursor(Qt.CursorShape.PointingHandCursor)
        links_layout.addWidget(forgot)

        return links_layout

    def _on_login(self) -> None:
        email = self.login_email.text().strip()
        password = self.login_pass.text()
        if not email or not password:
            QMessageBox.warning(self, t("common.error"), t("login.error_empty"))
            return

        self.login_pass.setEnabled(False)
        user = self._auth.login(email, password)
        self.login_pass.setEnabled(True)

        if user is None:
            QMessageBox.warning(self, t("common.error"), t("login.error_wrong"))
            return

        if isinstance(user, dict) and user.get("error") == "EMAIL_NOT_FOUND":
            QMessageBox.warning(self, t("common.error"), t("login.error_wrong"))
            return

        self._result_user = user
        self.accept()

    def _on_register(self) -> None:
        email = self.reg_email.text().strip()
        password = self.reg_pass.text()
        password2 = self.reg_pass2.text()

        if not email or not password:
            QMessageBox.warning(self, t("common.error"), t("login.error_empty"))
            return

        if len(password) < 6:
            QMessageBox.warning(self, t("common.error"), t("login.password_short"))
            return

        if password != password2:
            QMessageBox.warning(self, t("common.error"), t("login.password_mismatch"))
            return

        self.reg_pass.setEnabled(False)
        self.reg_pass2.setEnabled(False)
        user = self._auth.register(email, password)
        self.reg_pass.setEnabled(True)
        self.reg_pass2.setEnabled(True)

        if user is None:
            QMessageBox.warning(self, t("common.error"), t("login.error_wrong"))
            return

        if isinstance(user, dict) and user.get("error") == "EMAIL_EXISTS":
            QMessageBox.warning(self, t("common.error"), t("login.error_exists"))
            return

        if self._auth.is_mock:
            self._result_user = user
            self.accept()
            return

        self._verify_email = email
        self._auth.send_verification_code(email)
        self._card_stack.setCurrentIndex(2)
        QMessageBox.information(self, t("login.verify_sent"), t("login.verify_sent", email=email))

    def _on_verify(self) -> None:
        code = self.verify_code.text().strip()
        if len(code) != 6 or not code.isdigit():
            QMessageBox.warning(self, t("common.error"), t("login.verify_wrong"))
            return

        email = getattr(self, "_verify_email", "")
        if self._auth.verify_email_code(email, code):
            user = self._auth.current_user()
            if user:
                self._result_user = user
                self.accept()
                return

        QMessageBox.warning(self, t("common.error"), t("login.verify_wrong"))

    def _on_resend_code(self) -> None:
        email = getattr(self, "_verify_email", "")
        if email:
            self._auth.send_verification_code(email)
            QMessageBox.information(self, t("login.verify_sent"), t("login.verify_sent", email=email))

    def _on_oauth(self, provider: str) -> None:
        if self._auth.is_mock:
            user = self._auth.login(f"oauth_{provider}@mock.com", "mock")
            if user:
                self._result_user = user
                self.accept()
            return

        self._oauth_worker = _OAuthWorker(self._auth, provider, self)
        self._oauth_worker.finished.connect(self._on_oauth_done)
        self._oauth_worker.start()

    def _on_oauth_done(self, user: dict) -> None:
        if user:
            self._result_user = user
            self.accept()
        else:
            QMessageBox.warning(self, t("common.error"), t("login.oauth_error"))

    def get_user(self) -> dict | None:
        return self._result_user

    def closeEvent(self, event):
        if self._mandatory:
            sys.exit(0)
        else:
            super().closeEvent(event)

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _apply_style(self) -> None:
        bg_path = _bg_css_path()
        self.setStyleSheet(f"""
            QDialog {{
                background: transparent;
            }}
            QFrame#main_bg_frame {{
                border-image: url("{bg_path}") 0 0 0 0 stretch stretch;
                border-radius: 16px;
            }}
            QWidget#title_bar {{
                background: transparent;
            }}
            QWidget#left_panel {{
                background: transparent;
            }}
            QWidget#right_container {{
                background: transparent;
            }}
            QWidget#form_card {{
                background: rgba(255, 255, 255, 0.95);
                border-radius: 12px;
            }}
            QLabel#logo_label {{
                background: transparent;
            }}
            QLabel#app_name_label {{
                color: #ffffff;
                font-family: "Ubuntu";
                font-size: 32px;
                font-weight: 800;
                background: transparent;
            }}
            QLabel#brand_desc {{
                color: #ffffff;
                font-family: "Ubuntu";
                font-size: 13px;
                font-weight: 500;
                background: transparent;
            }}
            QLabel#form_title {{
                color: #1a1a2e;
                font-family: "Ubuntu";
                font-size: 20px;
                font-weight: 700;
                background: transparent;
            }}
            QLabel#subtitle_text {{
                color: #666;
                font-family: "Ubuntu";
                font-size: 11px;
                background: transparent;
            }}
            QPushButton#inline_link {{
                background: transparent;
                color: #2ecc71;
                border: none;
                font-family: "Ubuntu";
                font-size: 11px;
                font-weight: 600;
                padding: 0;
            }}
            QPushButton#inline_link:hover {{
                color: #27ae60;
            }}
            QLabel#field_label {{
                color: #333;
                font-family: "Ubuntu";
                font-size: 11px;
                font-weight: 500;
                background: transparent;
            }}
            QLineEdit#input_field {{
                background: #f8f9fa;
                color: #1a1a2e;
                border: 1px solid #e0e0e0;
                border-radius: 6px;
                padding: 0 10px;
                font-family: "Ubuntu";
                font-size: 12px;
            }}
            QLineEdit#input_field:focus {{
                border: 1px solid #2ecc71;
                background: #ffffff;
            }}
            QPushButton#primary_btn {{
                background: #2ecc71;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                font-family: "Ubuntu";
                font-size: 13px;
                font-weight: 700;
            }}
            QPushButton#primary_btn:hover {{
                background: #27ae60;
            }}
            QPushButton#primary_btn:pressed {{
                background: #219a52;
            }}
            QFrame#divider_line {{
                background: #e0e0e0;
                max-height: 1px;
            }}
            QLabel#or_label {{
                color: #999;
                font-family: "Ubuntu";
                font-size: 11px;
                background: transparent;
            }}
            QPushButton#sso_btn {{
                background: #ffffff;
                color: #333333;
                border: 1px solid #dadce0;
                border-radius: 6px;
                padding: 0 12px;
                font-family: "Ubuntu";
                font-size: 12px;
                font-weight: 500;
                height: 36px;
                text-align: center;
            }}
            QPushButton#sso_btn:hover {{
                background: #f5f5f5;
                border-color: #c0c0c0;
            }}
            QPushButton#sso_btn:pressed {{
                background: #eeeeee;
            }}
            QLabel#bottom_link {{
                color: #666666;
                font-family: "Ubuntu";
                font-size: 10px;
                background: transparent;
                padding-top: 2px;
            }}
            QLabel#bottom_link:hover {{
                color: #333333;
            }}
        """)
