"""First-run welcome and spotlight product tour."""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt, QSettings, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from lingo.i18n import t
from lingo.ui.theme import get_palette

_STEPS = (
    ("translator", "Добро пожаловать в Lingo", "Переводите текст, речь и содержимое экрана в одном рабочем пространстве."),
    ("subtitles", "Живые субтитры", "Выберите видео для системного звука или звонок для речи. Настройки оверлея доступны прямо здесь."),
    ("screen", "Перевод экрана", "Alt+Z распознаёт текст с экрана. Визуальный перевод изображений сохраняет смысловые регионы, а не переводит по одному слову."),
    ("documents", "Перевод документов", "DOCX сохраняет структуру документа. Для PDF beta создаётся отдельный текстовый результат."),
    ("settings", "Настройте Lingo", "Горячие клавиши, тема, язык и повторный запуск этого тура находятся в настройках."),
)


class OnboardingDialog(QDialog):
    """A blocking, skippable spotlight overlay over the real application UI."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._step = 0
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self._build_ui()
        QTimer.singleShot(0, self._sync_geometry)

    def _build_ui(self) -> None:
        self._card = QWidget(self)
        self._card.setObjectName("tour_card")
        layout = QVBoxLayout(self._card)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(10)
        self._counter = QLabel()
        self._counter.setObjectName("tour_counter")
        self._title = QLabel()
        self._title.setObjectName("tour_title")
        self._body = QLabel()
        self._body.setWordWrap(True)
        self._body.setObjectName("tour_body")
        layout.addWidget(self._counter)
        layout.addWidget(self._title)
        layout.addWidget(self._body)
        buttons = QHBoxLayout()
        self._skip = QPushButton(t("onboarding.skip"))
        self._skip.clicked.connect(self.accept)
        self._back = QPushButton(t("onboarding.back"))
        self._back.clicked.connect(self._previous)
        self._next = QPushButton(t("onboarding.next"))
        self._next.setObjectName("tour_primary")
        self._next.clicked.connect(self._next_step)
        buttons.addWidget(self._skip)
        buttons.addStretch(1)
        buttons.addWidget(self._back)
        buttons.addWidget(self._next)
        layout.addLayout(buttons)
        self._apply_style()
        self._refresh()

    def _sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent:
            self.setGeometry(QRect(parent.mapToGlobal(parent.rect().topLeft()), parent.size()))
        self._position_card()

    def _target(self) -> QWidget | None:
        parent = self.parentWidget()
        sidebar = getattr(parent, "sidebar", None)
        buttons = getattr(sidebar, "_buttons", {})
        return buttons.get(_STEPS[self._step][0]) if isinstance(buttons, dict) else None

    def _target_rect(self) -> QRect:
        target = self._target()
        if target:
            top_left = self.mapFromGlobal(target.mapToGlobal(target.rect().topLeft()))
            return QRect(top_left, target.size()).adjusted(-7, -7, 7, 7)
        return QRect()

    def _position_card(self) -> None:
        self._card.adjustSize()
        target = self._target_rect()
        width, height = min(360, self._card.sizeHint().width()), self._card.sizeHint().height()
        x = max(24, min(self.width() - width - 24, target.right() + 22 if target.isValid() else 80))
        y = max(24, min(self.height() - height - 24, target.top() if target.isValid() else 100))
        self._card.setGeometry(x, y, width, height)
        self.update()

    def _refresh(self) -> None:
        _, title, body = _STEPS[self._step]
        self._counter.setText(f"{self._step + 1} / {len(_STEPS)}")
        self._title.setText(title)
        self._body.setText(body)
        self._back.setVisible(self._step > 0)
        last = self._step == len(_STEPS) - 1
        self._skip.setVisible(not last)
        self._next.setText(t("onboarding.start") if last else t("onboarding.next"))
        self._position_card()

    def _next_step(self) -> None:
        if self._step == len(_STEPS) - 1:
            self.accept()
            return
        self._step += 1
        self._refresh()

    def _previous(self) -> None:
        self._step = max(0, self._step - 1)
        self._refresh()

    def accept(self) -> None:
        QSettings("Lingo", "Lingo").setValue("onboarding_done", True)
        super().accept()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_card()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(3, 7, 18, 205))
        hole = self._target_rect()
        if hole.isValid():
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.drawRoundedRect(hole, 12, 12)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setPen(QColor(get_palette()["accent"]))
            painter.drawRoundedRect(hole, 12, 12)
        painter.end()

    def _apply_style(self) -> None:
        p = get_palette()
        self._card.setStyleSheet(f"""
            QWidget#tour_card {{ background: {p['surface_elevated']}; border: 1px solid {p['border_strong']}; border-radius: 18px; }}
            QLabel#tour_counter {{ color: {p['accent']}; font-size: 11px; font-weight: 700; background: transparent; }}
            QLabel#tour_title {{ color: {p['text']}; font-size: 19px; font-weight: 700; background: transparent; }}
            QLabel#tour_body {{ color: {p['muted_text']}; font-size: 13px; background: transparent; }}
            QPushButton {{ background: {p['btn_bg']}; color: {p['text']}; border: 0; border-radius: 9px; padding: 8px 13px; }}
            QPushButton:hover {{ background: {p['btn_hover']}; }}
            QPushButton#tour_primary {{ background: {p['accent']}; color: white; font-weight: 700; }}
        """)
