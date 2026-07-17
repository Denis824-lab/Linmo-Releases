"""Premium authentication dialog for Lingo.

The window deliberately uses Windows' native title bar.  Authentication is a
critical interaction: native minimise, maximise and snap behaviour are more
valuable here than an imitation title bar that can interfere with hit testing.
"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, QThread, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lingo.account.auth import AuthClient
from lingo.core.logging import get_logger
from lingo.i18n import t

logger = get_logger(__name__)


def _auth_error_key(error_code: str, operation: str) -> str:
    """Map backend errors to an honest, localized message for this action."""
    code = str(error_code or "UNKNOWN_ERROR").split(" : ", 1)[0]
    if code == "INVALID_EMAIL":
        return "login.error_invalid_email"
    if code == "EMAIL_EXISTS":
        return "login.error_exists"
    if code == "WEAK_PASSWORD":
        return "login.password_short"
    if code in {"INVALID_LOGIN_CREDENTIALS", "INVALID_PASSWORD", "EMAIL_NOT_FOUND"}:
        return "login.error_wrong"
    if code == "USER_DISABLED":
        return "login.error_disabled"
    if code in {"TOO_MANY_ATTEMPTS_TRY_LATER", "TOO_MANY_REQUESTS"}:
        return "login.error_too_many"
    if code in {"NETWORK_ERROR", "TIMEOUT"}:
        return "login.error_network"
    if code in {"OPERATION_NOT_ALLOWED", "CONFIGURATION_NOT_FOUND", "API_KEY_INVALID"}:
        return "login.error_unavailable"
    if code in {"INVALID_SERVER_RESPONSE", "SERVICE_UNAVAILABLE", "INTERNAL_ERROR"}:
        return "login.error_server"
    return "login.error_register_failed" if operation == "register" else "login.error_login_failed"


def _assets_dir() -> str:
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    return os.path.join(base, "assets")


def _load_pixmap(name: str) -> QPixmap | None:
    path = os.path.join(_assets_dir(), name)
    pixmap = QPixmap(path)
    return pixmap if not pixmap.isNull() else None


def _load_icon(name: str) -> QIcon | None:
    path = os.path.join(_assets_dir(), name)
    return QIcon(path) if os.path.exists(path) else None


class _BrandHeading(QWidget):
    """Two-line hero heading with a controlled, resolution-independent rhythm."""

    _LINE_HEIGHT_FACTOR = 0.94

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("brandHeading")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._primary = QLabel("Слова —", self)
        self._primary.setObjectName("brandHeadingPrimary")
        self._accent = QLabel("понятны.", self)
        self._accent.setObjectName("brandHeadingAccent")
        self._font_size = 46
        self._line_advance = 0
        self.set_font_size(self._font_size)

    @property
    def font_size(self) -> int:
        return self._font_size

    @property
    def line_advance(self) -> int:
        return self._line_advance

    def set_font_size(self, size: int) -> None:
        if size <= 0:
            raise ValueError("Brand heading font size must be positive")
        self._font_size = size
        font = QFont("Segoe UI")
        font.setPixelSize(size)
        font.setWeight(QFont.Weight.Bold)
        self._primary.setFont(font)
        self._accent.setFont(font)
        metrics = QFontMetrics(font)
        line_height = metrics.height()
        self._line_advance = max(1, round(line_height * self._LINE_HEIGHT_FACTOR))
        self.setFixedHeight(self._line_advance + line_height)
        self._position_lines()
        self.updateGeometry()

    def _position_lines(self) -> None:
        line_height = max(1, self.height() - self._line_advance)
        self._primary.setGeometry(0, 0, self.width(), line_height)
        self._accent.setGeometry(0, self._line_advance, self.width(), line_height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_lines()


def _password_icon(password_visible: bool) -> QIcon:
    """Draw a crisp theme-aware eye without depending on a font glyph."""
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#b8b2c0"), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    eye = QPainterPath()
    eye.moveTo(3.0, 12.0)
    eye.cubicTo(5.4, 7.8, 8.4, 6.0, 12.0, 6.0)
    eye.cubicTo(15.6, 6.0, 18.6, 7.8, 21.0, 12.0)
    eye.cubicTo(18.6, 16.2, 15.6, 18.0, 12.0, 18.0)
    eye.cubicTo(8.4, 18.0, 5.4, 16.2, 3.0, 12.0)
    painter.drawPath(eye)
    painter.drawEllipse(9.2, 9.2, 5.6, 5.6)
    if password_visible:
        painter.drawLine(4.0, 4.0, 20.0, 20.0)
    painter.end()
    return QIcon(pixmap)


class _PasswordField(QLineEdit):
    """Password input with an accessible, independent visibility toggle."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._password_visible = False
        self.setEchoMode(QLineEdit.EchoMode.Password)
        self.setTextMargins(0, 0, 40, 0)

        self.visibility_button = QToolButton(self)
        self.visibility_button.setObjectName("passwordVisibilityButton")
        self.visibility_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.visibility_button.setIconSize(QSize(22, 22))
        self.visibility_button.setFixedSize(34, 34)
        self.visibility_button.clicked.connect(self.toggle_password_visibility)
        self._sync_visibility_button()

    @property
    def password_visible(self) -> bool:
        return self._password_visible

    def toggle_password_visibility(self) -> None:
        self._password_visible = not self._password_visible
        mode = QLineEdit.EchoMode.Normal if self._password_visible else QLineEdit.EchoMode.Password
        self.setEchoMode(mode)
        self._sync_visibility_button()
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def _sync_visibility_button(self) -> None:
        label = "Скрыть пароль" if self._password_visible else "Показать пароль"
        self.visibility_button.setIcon(_password_icon(self._password_visible))
        self.visibility_button.setToolTip(label)
        self.visibility_button.setAccessibleName(label)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        x = self.width() - self.visibility_button.width() - 7
        y = (self.height() - self.visibility_button.height()) // 2
        self.visibility_button.move(x, y)


class _AuthBackdrop(QFrame):
    """Paint a lightweight branded backdrop instead of loading a large image."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        background = QLinearGradient(0, 0, self.width(), self.height())
        background.setColorAt(0.0, QColor("#08070d"))
        background.setColorAt(0.52, QColor("#0f0c1b"))
        background.setColorAt(1.0, QColor("#0a0812"))
        painter.fillRect(self.rect(), background)

        violet = QRadialGradient(self.width() * 0.86, self.height() * 0.14, self.width() * 0.52)
        violet.setColorAt(0.0, QColor(126, 71, 255, 78))
        violet.setColorAt(0.48, QColor(92, 55, 193, 26))
        violet.setColorAt(1.0, QColor(92, 55, 193, 0))
        painter.fillRect(self.rect(), violet)

        coral = QRadialGradient(self.width() * 0.14, self.height() * 0.88, self.width() * 0.47)
        coral.setColorAt(0.0, QColor(255, 96, 67, 66))
        coral.setColorAt(0.52, QColor(255, 96, 67, 17))
        coral.setColorAt(1.0, QColor(255, 96, 67, 0))
        painter.fillRect(self.rect(), coral)

        painter.save()
        painter.translate(self.width() * 0.34, self.height() * 0.56)
        painter.rotate(-22)
        outer_radius = min(self.width(), self.height()) * 0.43
        for radius, alpha, width, style in (
            (outer_radius, 38, 1.0, Qt.PenStyle.SolidLine),
            (outer_radius * 0.72, 32, 1.0, Qt.PenStyle.DashLine),
            (outer_radius * 0.45, 48, 1.0, Qt.PenStyle.SolidLine),
        ):
            pen = QPen(QColor(216, 255, 95, alpha), width, style)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(int(-radius), int(-radius), int(radius * 2), int(radius * 2))
        painter.restore()

        painter.setPen(QPen(QColor(216, 255, 95, 165), 1.4))
        for x_factor, y_factor, radius in ((0.15, 0.32, 3), (0.38, 0.22, 2), (0.58, 0.76, 2), (0.83, 0.66, 3)):
            painter.setBrush(QColor(216, 255, 95, 110))
            painter.drawEllipse(int(self.width() * x_factor), int(self.height() * y_factor), radius * 2, radius * 2)

        painter.end()


class _OAuthWorker(QThread):
    finished = Signal(object)

    def __init__(self, auth: AuthClient, provider: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._auth = auth
        self._provider = provider

    def run(self) -> None:
        try:
            method = getattr(self._auth, f"login_with_{self._provider}", None)
            result = method() if method else {"error": "OAUTH_PROVIDER_UNSUPPORTED"}
        except Exception:
            logger.exception("OAuth worker failed for provider %s", self._provider)
            result = {"error": "OAUTH_INTERNAL_ERROR"}
        # A missing signal on failure left the dialog visually inert. Always
        # notify the UI so it can restore the button and show an honest error.
        self.finished.emit(result)


class _AuthWorker(QThread):
    completed = Signal(str, object)

    def __init__(self, auth: AuthClient, operation: str, args: tuple[object, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._auth = auth
        self._operation = operation
        self._args = args

    def run(self) -> None:
        try:
            if self._operation == "login":
                user = self._auth.login(str(self._args[0]), str(self._args[1]))
                verified = False
                if isinstance(user, dict) and not user.get("error"):
                    verified = self._auth.is_mock or self._auth.is_email_verified()
                payload = {"user": user, "verified": verified}
            elif self._operation == "register":
                user = self._auth.register(str(self._args[0]), str(self._args[1]))
                email_sent = False
                if isinstance(user, dict) and not user.get("error") and not self._auth.is_mock:
                    email_sent = self._auth.send_email_verification()
                payload = {"user": user, "email_sent": email_sent}
            elif self._operation == "verify":
                verified = self._auth.is_email_verified()
                payload = {"verified": verified, "user": self._auth.current_user() if verified else None}
            elif self._operation == "password_reset":
                payload = {"sent": self._auth.send_password_reset(str(self._args[0]))}
            elif self._operation == "resend_verification":
                payload = {"sent": self._auth.send_email_verification()}
            else:
                payload = {"error": "UNKNOWN_OPERATION"}
        except Exception:
            logger.exception("Authentication worker failed during %s", self._operation)
            payload = {"error": "UNKNOWN_ERROR"}
        self.completed.emit(self._operation, payload)


class LoginDialog(QDialog):
    _LOGIN_PAGE = 0
    _REGISTER_PAGE = 1
    _VERIFY_PAGE = 2

    def __init__(self, auth: AuthClient, mandatory: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("login.title"))
        self.setMinimumSize(780, 560)
        self.resize(980, 640)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        window_icon = _load_icon("icon.ico") or _load_icon("Icon.svg")
        if window_icon is not None and not window_icon.isNull():
            self.setWindowIcon(window_icon)
        self._auth = auth
        self._mandatory = mandatory
        self._result_user: dict | None = None
        self._oauth_worker: _OAuthWorker | None = None
        self._auth_worker: _AuthWorker | None = None
        self._oauth_button: QPushButton | None = None
        self._page_fade: QPropertyAnimation | None = None

        self._setup_ui()
        self._apply_style()
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        target = self.frameGeometry()
        target.moveCenter(available.center())
        self.move(target.topLeft())

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self._main_bg = _AuthBackdrop(self)
        self._main_bg.setObjectName("authBackdrop")
        root.addWidget(self._main_bg)

        content = QHBoxLayout(self._main_bg)
        content.setContentsMargins(46, 42, 46, 42)
        content.setSpacing(42)

        content.addWidget(self._build_brand_panel(), 10)
        content.addWidget(self._build_auth_card(), 8)
        self._update_responsive_layout()

    def _build_brand_panel(self) -> QWidget:
        panel = QWidget(self._main_bg)
        panel.setObjectName("brandPanel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo = _load_pixmap("Icon.svg")
        if logo is not None:
            logo_label = QLabel(panel)
            logo_label.setPixmap(logo.scaledToHeight(38, Qt.TransformationMode.SmoothTransformation))
            logo_label.setFixedSize(42, 42)
            logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            brand_row.addWidget(logo_label)
        brand_name = QLabel("Lingo", panel)
        brand_name.setObjectName("brandName")
        brand_row.addWidget(brand_name)
        beta = QLabel("OPEN BETA", panel)
        beta.setObjectName("betaBadge")
        brand_row.addWidget(beta)
        brand_row.addStretch(1)
        layout.addLayout(brand_row)
        layout.addStretch(4)

        self._brand_eyebrow = QLabel("ПЕРЕВОД БЕЗ ГРАНИЦ", panel)
        self._brand_eyebrow.setObjectName("brandEyebrow")
        layout.addWidget(self._brand_eyebrow)
        layout.addSpacing(16)

        self._brand_heading = _BrandHeading(panel)
        layout.addWidget(self._brand_heading)
        layout.addSpacing(18)

        self._brand_description = QLabel(
            "Войдите в Lingo, чтобы синхронизировать историю, настройки и доступ к beta-функциям на ваших устройствах.",
            panel,
        )
        self._brand_description.setObjectName("brandDescription")
        self._brand_description.setWordWrap(True)
        self._brand_description.setMaximumWidth(390)
        layout.addWidget(self._brand_description)
        layout.addStretch(3)

        self._brand_assurance = QLabel("●  Защищённый вход  ·  Ваши данные — только ваши", panel)
        self._brand_assurance.setObjectName("brandAssurance")
        layout.addWidget(self._brand_assurance)
        return panel

    def _build_auth_card(self) -> QWidget:
        card = QFrame(self._main_bg)
        card.setObjectName("authCard")
        card.setMinimumWidth(390)
        card.setMaximumWidth(430)
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(34, 34, 34, 28)
        layout.setSpacing(0)

        self._card_stack = QStackedWidget(card)
        self._card_stack.setObjectName("authStack")
        self._card_stack.addWidget(self._build_login_page())
        self._card_stack.addWidget(self._build_register_page())
        self._card_stack.addWidget(self._build_verify_page())
        layout.addWidget(self._card_stack)

        footer = QLabel("Продолжая, вы принимаете условия использования Lingo.", card)
        footer.setObjectName("authFooter")
        footer.setWordWrap(True)
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(footer)
        return card

    def _update_responsive_layout(self) -> None:
        """Let the brand message deliberately occupy wide desktop layouts."""
        wide = self.width() >= 1380
        heading_size = min(82, max(54, round(self.width() * 0.043))) if wide else 46
        description_size = 17 if wide else 14
        eyebrow_size = max(13, round(heading_size * 0.17)) if wide else 10
        max_description_width = 610 if wide else 390
        self._brand_heading.set_font_size(heading_size)
        self._brand_eyebrow.setStyleSheet(
            f'color: #d8ff5f; font: 700 {eyebrow_size}px "Segoe UI"; letter-spacing: 1.6px;'
        )
        self._brand_description.setStyleSheet(
            f'color: #aaa5ae; font: 400 {description_size}px "Segoe UI"; line-height: 1.6;'
        )
        self._brand_description.setMaximumWidth(max_description_width)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    def _page_layout(self, page: QWidget) -> QVBoxLayout:
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        return layout

    def _page_header(self, layout: QVBoxLayout, title_text: str, body_text: str, action_text: str, page_index: int) -> None:
        title = QLabel(title_text)
        title.setObjectName("formTitle")
        layout.addWidget(title)
        layout.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(5)
        body = QLabel(body_text)
        body.setObjectName("formSubtitle")
        row.addWidget(body)
        action = QPushButton(action_text)
        action.setObjectName("inlineLink")
        action.setCursor(Qt.CursorShape.PointingHandCursor)
        action.clicked.connect(lambda: self._show_page(page_index))
        row.addWidget(action)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addSpacing(25)

    def _field(self, layout: QVBoxLayout, label_text: str, placeholder: str, *, password: bool = False) -> QLineEdit:
        label = QLabel(label_text)
        label.setObjectName("fieldLabel")
        layout.addWidget(label)
        layout.addSpacing(7)
        field = _PasswordField() if password else QLineEdit()
        field.setObjectName("authInput")
        field.setPlaceholderText(placeholder)
        field.setFixedHeight(46)
        layout.addWidget(field)
        return field

    def _primary_button(self, text: str, callback) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("primaryButton")
        button.setFixedHeight(48)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        return button

    def _build_login_page(self) -> QWidget:
        page = QWidget()
        layout = self._page_layout(page)
        self._page_header(layout, t("login.login_btn"), "Впервые в Lingo?", "Создать аккаунт", self._REGISTER_PAGE)
        self.login_email = self._field(layout, t("login.email_label"), "name@example.com")
        layout.addSpacing(17)
        self.login_pass = self._field(layout, t("login.password_label"), "Введите пароль", password=True)
        self.login_pass.returnPressed.connect(self._on_login)
        layout.addSpacing(23)
        login = self._primary_button(t("login.login_btn"), self._on_login)
        login.setDefault(True)
        layout.addWidget(login)
        layout.addLayout(self._build_divider())
        layout.addWidget(self._build_google_button())
        layout.addSpacing(16)
        reset = QPushButton("Забыли пароль?")
        reset.setObjectName("secondaryLink")
        reset.setCursor(Qt.CursorShape.PointingHandCursor)
        reset.clicked.connect(self._on_password_reset)
        layout.addWidget(reset, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        return page

    def _build_register_page(self) -> QWidget:
        page = QWidget()
        layout = self._page_layout(page)
        self._page_header(layout, t("login.register_title"), "Уже есть аккаунт?", t("login.login_btn"), self._LOGIN_PAGE)
        self.reg_email = self._field(layout, t("login.email_label"), "name@example.com")
        layout.addSpacing(15)
        self.reg_pass = self._field(layout, t("login.password_label"), "Минимум 6 символов", password=True)
        layout.addSpacing(15)
        self.reg_pass2 = self._field(layout, "Повторите пароль", "Ещё раз", password=True)
        self.reg_pass2.returnPressed.connect(self._on_register)
        layout.addSpacing(22)
        layout.addWidget(self._primary_button(t("login.register_btn"), self._on_register))
        layout.addLayout(self._build_divider())
        layout.addWidget(self._build_google_button())
        layout.addStretch(1)
        return page

    def _build_verify_page(self) -> QWidget:
        page = QWidget()
        layout = self._page_layout(page)
        title = QLabel(t("login.verify_title"))
        title.setObjectName("formTitle")
        layout.addWidget(title)
        layout.addSpacing(12)
        self._verify_desc = QLabel()
        self._verify_desc.setObjectName("verifyDescription")
        self._verify_desc.setTextFormat(Qt.TextFormat.PlainText)
        self._verify_desc.setWordWrap(True)
        layout.addWidget(self._verify_desc)
        layout.addSpacing(28)
        layout.addWidget(self._primary_button(t("login.verify_link_check"), self._on_verify))
        layout.addSpacing(16)
        resend = QPushButton(t("login.verify_link_resend"))
        resend.setObjectName("secondaryLink")
        resend.setCursor(Qt.CursorShape.PointingHandCursor)
        resend.clicked.connect(self._on_resend_verification)
        layout.addWidget(resend, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        return page

    def _build_divider(self) -> QHBoxLayout:
        divider = QHBoxLayout()
        divider.setContentsMargins(0, 21, 0, 21)
        divider.setSpacing(11)
        for index in range(2):
            line = QFrame()
            line.setObjectName("dividerLine")
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFixedHeight(1)
            divider.addWidget(line, 1)
            if index == 0:
                label = QLabel("или")
                label.setObjectName("dividerLabel")
                divider.addWidget(label)
        return divider

    def _build_google_button(self) -> QPushButton:
        button = QPushButton("Продолжить с Google")
        button.setObjectName("googleButton")
        button.setFixedHeight(46)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        icon = _load_icon("google.svg")
        if icon is not None:
            button.setIcon(icon)
            button.setIconSize(QSize(19, 19))
        button.clicked.connect(lambda checked=False, source=button: self._on_oauth("google", source))
        return button

    def _show_page(self, index: int) -> None:
        if self._card_stack.currentIndex() == index:
            return
        self._card_stack.setCurrentIndex(index)
        effect = QGraphicsOpacityEffect(self._card_stack)
        self._card_stack.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(220)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(lambda: self._card_stack.setGraphicsEffect(None))
        self._page_fade = animation
        animation.start()

    def _on_login(self) -> None:
        email = self.login_email.text().strip()
        password = self.login_pass.text()
        if not email or not password:
            QMessageBox.warning(self, t("common.error"), t("login.error_empty"))
            return
        self._start_auth_operation("login", email, password)

    def _handle_login_result(self, payload: dict) -> None:
        user = payload.get("user")
        if user is None or (isinstance(user, dict) and user.get("error")):
            error_code = user.get("error", "UNKNOWN_ERROR") if isinstance(user, dict) else "UNKNOWN_ERROR"
            QMessageBox.warning(self, t("common.error"), t(_auth_error_key(error_code, "login")))
            return
        if payload.get("verified"):
            self._result_user = user
            self.accept()
            return
        self._show_email_verification(str(user.get("email", "")))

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
        self._start_auth_operation("register", email, password)

    def _handle_register_result(self, payload: dict) -> None:
        user = payload.get("user")
        if user is None or (isinstance(user, dict) and user.get("error")):
            error_code = user.get("error", "UNKNOWN_ERROR") if isinstance(user, dict) else "UNKNOWN_ERROR"
            QMessageBox.warning(self, t("common.error"), t(_auth_error_key(error_code, "register")))
            return
        if self._auth.is_mock:
            self._result_user = user
            self.accept()
            return
        email = str(user.get("email", ""))
        self._show_email_verification(email)
        if payload.get("email_sent"):
            QMessageBox.information(self, "Lingo", t("login.verify_link_sent", email=email))
        else:
            QMessageBox.warning(self, t("common.error"), t("login.verify_link_send_failed"))

    def _start_auth_operation(self, operation: str, *args: object) -> None:
        if self._auth_worker is not None and self._auth_worker.isRunning():
            return
        self._card_stack.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        worker = _AuthWorker(self._auth, operation, args, self)
        worker.completed.connect(self._on_auth_operation_completed)
        worker.finished.connect(worker.deleteLater)
        self._auth_worker = worker
        worker.start()

    def _on_auth_operation_completed(self, operation: str, payload: object) -> None:
        self._auth_worker = None
        self._card_stack.setEnabled(True)
        if QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        result = payload if isinstance(payload, dict) else {"error": "UNKNOWN_ERROR"}
        if result.get("error"):
            QMessageBox.warning(self, t("common.error"), t(_auth_error_key(str(result["error"]), operation)))
        elif operation == "login":
            self._handle_login_result(result)
        elif operation == "register":
            self._handle_register_result(result)
        elif operation == "verify":
            user = result.get("user")
            if result.get("verified") and isinstance(user, dict):
                self._result_user = user
                self.accept()
            else:
                QMessageBox.information(self, "Lingo", t("login.verify_link_wait"))
        elif operation == "password_reset":
            if result.get("sent"):
                QMessageBox.information(self, "Lingo", "Ссылка для сброса пароля отправлена на ваш email.")
            else:
                QMessageBox.warning(self, t("common.error"), "Не удалось отправить ссылку. Проверьте подключение и адрес email.")
        elif operation == "resend_verification":
            email = getattr(self, "_verify_email", "")
            if result.get("sent"):
                QMessageBox.information(self, "Lingo", t("login.verify_link_sent", email=email))
            else:
                QMessageBox.warning(self, t("common.error"), t("login.verify_link_send_failed"))

    def _show_email_verification(self, email: str) -> None:
        self._verify_email = email
        self._verify_desc.setText(t("login.verify_link_desc", email=email))
        self._show_page(self._VERIFY_PAGE)

    def _on_verify(self) -> None:
        self._start_auth_operation("verify")

    def _on_password_reset(self) -> None:
        email = self.login_email.text().strip()
        if not email:
            QMessageBox.information(self, t("common.error"), "Введите email, чтобы получить ссылку для сброса пароля.")
            return
        self._start_auth_operation("password_reset", email)

    def _on_resend_verification(self) -> None:
        email = getattr(self, "_verify_email", "")
        if not email:
            return
        self._start_auth_operation("resend_verification")

    def _on_oauth(self, provider: str, button: QPushButton | None = None) -> None:
        if self._oauth_worker is not None and self._oauth_worker.isRunning():
            return
        if self._auth.is_mock:
            user = self._auth.login(f"oauth_{provider}@mock.com", "mock")
            if user:
                self._result_user = user
                self.accept()
            return
        self._oauth_button = button
        if self._oauth_button is not None:
            self._oauth_button.setEnabled(False)
            self._oauth_button.setText(t("login.oauth_loading"))
        self._oauth_worker = _OAuthWorker(self._auth, provider, self)
        self._oauth_worker.finished.connect(self._on_oauth_done)
        self._oauth_worker.start()

    def _on_oauth_done(self, result: object) -> None:
        if self._oauth_button is not None:
            self._oauth_button.setEnabled(True)
            self._oauth_button.setText("Продолжить с Google")
            self._oauth_button = None
        if isinstance(result, dict) and result and not result.get("error"):
            self._result_user = result
            self.accept()
        else:
            error_code = result.get("error", "OAUTH_UNKNOWN_ERROR") if isinstance(result, dict) else "OAUTH_UNKNOWN_ERROR"
            setup_errors = {
                "OAUTH_CLIENT_NOT_CONFIGURED",
                "OAUTH_AUTH_DOMAIN_NOT_CONFIGURED",
                "UNAUTHORIZED_DOMAIN",
            }
            message_key = "login.oauth_setup" if error_code in setup_errors else "login.oauth_error"
            QMessageBox.warning(self, t("common.error"), t(message_key))

    def get_user(self) -> dict | None:
        return self._result_user

    def closeEvent(self, event) -> None:
        if self._auth_worker is not None and self._auth_worker.isRunning():
            event.ignore()
            return
        if self._mandatory:
            event.accept()
            app = QApplication.instance()
            if app is not None:
                app.quit()
            return
        super().closeEvent(event)

    def _apply_style(self) -> None:
        self.setStyleSheet("""
            QDialog { background: #09080d; }
            QWidget#brandPanel { background: transparent; }
            QLabel#brandName { color: #f6f2ea; font: 800 29px "Segoe UI"; }
            QLabel#betaBadge { color: #0a090d; background: #d8ff5f; border-radius: 9px; padding: 4px 7px; font: 800 8px "Segoe UI"; }
            QLabel#brandEyebrow { color: #d8ff5f; font: 700 10px "Segoe UI"; letter-spacing: 1.6px; }
            QLabel#brandHeadingPrimary { color: #f6f2ea; background: transparent; }
            QLabel#brandHeadingAccent { color: #d8ff5f; background: transparent; }
            QLabel#brandDescription { color: #aaa5ae; font: 400 14px "Segoe UI"; line-height: 1.6; }
            QLabel#brandAssurance { color: #aaa5ae; font: 600 10px "Segoe UI"; }
            QFrame#authCard { background: rgba(19, 17, 27, 238); border: 1px solid rgba(255, 255, 255, 30); border-radius: 24px; }
            QLabel#formTitle { color: #f6f2ea; font: 700 27px "Segoe UI"; }
            QLabel#formSubtitle, QLabel#verifyDescription { color: #aaa5ae; font: 400 12px "Segoe UI"; }
            QLabel#fieldLabel { color: #ddd7e2; font: 600 11px "Segoe UI"; }
            QLineEdit#authInput { color: #f6f2ea; background: rgba(255, 255, 255, 11); border: 1px solid rgba(255, 255, 255, 32); border-radius: 12px; padding: 0 14px; font: 400 13px "Segoe UI"; }
            QLineEdit#authInput:focus { border: 1px solid #d8ff5f; background: rgba(216, 255, 95, 10); }
            QLineEdit#authInput:disabled { color: #77727e; }
            QToolButton#passwordVisibilityButton { background: transparent; border: 0; border-radius: 8px; padding: 5px; }
            QToolButton#passwordVisibilityButton:hover { background: rgba(255, 255, 255, 15); }
            QToolButton#passwordVisibilityButton:pressed { background: rgba(216, 255, 95, 24); }
            QToolButton#passwordVisibilityButton:focus { border: 1px solid rgba(216, 255, 95, 150); }
            QPushButton#primaryButton { color: #09080d; background: #d8ff5f; border: 0; border-radius: 13px; font: 800 13px "Segoe UI"; }
            QPushButton#primaryButton:hover { background: #e5ff8d; }
            QPushButton#primaryButton:pressed { background: #b9df4b; }
            QPushButton#googleButton { color: #f6f2ea; background: rgba(255, 255, 255, 8); border: 1px solid rgba(255, 255, 255, 34); border-radius: 13px; font: 600 12px "Segoe UI"; }
            QPushButton#googleButton:hover { background: rgba(255, 255, 255, 17); border-color: rgba(216, 255, 95, 145); }
            QPushButton#inlineLink, QPushButton#secondaryLink { color: #d8ff5f; background: transparent; border: 0; padding: 0; font: 700 11px "Segoe UI"; }
            QPushButton#inlineLink:hover, QPushButton#secondaryLink:hover { color: #f0ffb0; text-decoration: underline; }
            QFrame#dividerLine { background: rgba(255, 255, 255, 26); max-height: 1px; }
            QLabel#dividerLabel { color: #77727e; font: 500 10px "Segoe UI"; }
            QLabel#authFooter { color: #77727e; font: 400 9px "Segoe UI"; padding-top: 20px; }
        """)
