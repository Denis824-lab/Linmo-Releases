"""Боковая панель навигации главного окна.

Колонка кнопок-секций («Переводчик», «Субтитры», …). В любой момент активна
ровно одна секция; при смене виджет шлёт сигнал `current_changed(section_id)` —
владелец (главное окно) переключает страницу в QStackedWidget.

Виджет ничего не знает о бизнес-логике приложения: это чистый UI-компонент,
который описывается списком `SidebarSection`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lingo.i18n import t
from lingo.ui.theme import get_palette


@dataclass(frozen=True)
class SidebarSection:
    """Одна кнопка боковой панели.

    `section_id` — идентификатор (по нему переключаются страницы стека),
    `label` — короткая подпись под иконкой, `icon` — символ (emoji или текст),
    `icon_path` — необязательный путь к SVG-иконке (вместо emoji).
    """

    section_id: str
    label: str
    icon: str
    icon_path: str | None = None


_PROJECT_ROOT = Path(__file__).parent.parent.parent
ICONS_DIR = _PROJECT_ROOT / "icons"


def _render_svg_icon(svg_path: str, color: str, size: int) -> QPixmap:
    renderer = QSvgRenderer(svg_path)
    view_box = renderer.viewBoxF()
    if view_box.isValid() and view_box.width() > 0 and view_box.height() > 0:
        aspect = view_box.width() / view_box.height()
    else:
        aspect = 1.0

    w = max(1, int(size * aspect))
    h = size

    source = QPixmap(w, h)
    source.fill(Qt.GlobalColor.transparent)
    painter = QPainter(source)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter, QRectF(0, 0, w, h))
    painter.end()

    result = QPixmap(w, h)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.fillRect(result.rect(), QColor(color))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    painter.drawPixmap(0, 0, source)
    painter.end()

    return result


# Состав боковой панели в одном месте — удобно добавлять и убирать пункты.
# Порядок здесь определяет порядок кнопок сверху вниз.
DEFAULT_SECTIONS: tuple[SidebarSection, ...] = (
    SidebarSection("translator", "sidebar.translator", "📝", icon_path=str(ICONS_DIR / "Переводчик.svg")),
    SidebarSection("subtitles", "sidebar.subtitles", "📺", icon_path=str(ICONS_DIR / "Субтитры.svg")),
    SidebarSection("screen", "sidebar.screen", "🖥", icon_path=str(ICONS_DIR / "Скриншот.svg")),
    SidebarSection("documents", "sidebar.documents", "📄", icon_path=str(ICONS_DIR / "Документы.svg")),
    SidebarSection("history", "sidebar.history", "📚", icon_path=str(ICONS_DIR / "История.svg")),
    SidebarSection("settings", "sidebar.settings", "⚙", icon_path=str(ICONS_DIR / "Настройки.svg")),
    SidebarSection("account", "sidebar.account", "👤", icon_path=str(ICONS_DIR / "Аккаунт.svg")),
)

# Секции, которые визуально прижимаются к нижней части панели (через QStretch).
_BOTTOM_IDS = frozenset({"account"})


class Sidebar(QFrame):
    """Вертикальная навигация с иконкой и подписью на каждой кнопке.

    Кнопки — QToolButton в exclusive QButtonGroup, поэтому одна секция всегда
    остаётся выбранной даже при повторном клике по ней.
    """

    current_changed = Signal(str)

    BUTTON_WIDTH = 110
    BUTTON_HEIGHT = 86
    ICON_FONT_PX = 28
    LABEL_FONT_PX = 11

    def __init__(
        self,
        sections: tuple[SidebarSection, ...] = DEFAULT_SECTIONS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setFixedWidth(self.BUTTON_WIDTH + 8)

        self._buttons: dict[str, QToolButton] = {}
        self._sections: dict[str, SidebarSection] = {section.section_id: section for section in sections}
        self._icon_labels: dict[str, QLabel] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idToggled.connect(self._on_toggled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(4)

        # Делим секции на основные (сверху) и «нижние» (account и т.п.), чтобы
        # вставить между ними QStretch и прижать «Аккаунт» к низу.
        main = [s for s in sections if s.section_id not in _BOTTOM_IDS]
        bottom = [s for s in sections if s.section_id in _BOTTOM_IDS]

        next_id = 0
        for section in main:
            self._add_section(section, next_id, layout)
            next_id += 1

        layout.addStretch(1)

        for section in bottom:
            self._add_section(section, next_id, layout)
            next_id += 1

        self._apply_style()

        if main:
            self.set_current(main[0].section_id)

    def _add_section(
        self, section: SidebarSection, button_id: int, layout: QVBoxLayout
    ) -> None:
        btn = QToolButton(self)
        btn.setCheckable(True)
        btn.setAutoRaise(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(self.BUTTON_WIDTH, self.BUTTON_HEIGHT)
        btn.setProperty("section_id", section.section_id)
        btn.setToolTip(t(section.label))

        # Иконка и подпись — отдельные QLabel внутри кнопки, иначе у
        # QToolButton.text() оба «этажа» делят один font-size и эмодзи
        # выходит слишком мелким.
        inner = QVBoxLayout(btn)
        inner.setContentsMargins(0, 6, 0, 6)
        inner.setSpacing(2)

        icon_label = QLabel(btn)
        icon_label.setObjectName("sidebar_icon")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        if section.icon_path:
            try:
                color = get_palette()["text"]
                pixmap = _render_svg_icon(section.icon_path, color, self.ICON_FONT_PX)
                icon_label.setPixmap(pixmap)
            except Exception:
                icon_label.setText(section.icon)
        else:
            icon_label.setText(section.icon)

        text_label = QLabel(t(section.label), btn)
        text_label.setObjectName("sidebar_label")
        text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text_label.setFixedHeight(24)
        text_label.setWordWrap(False)

        inner.addWidget(icon_label)
        inner.addWidget(text_label)

        self._buttons[section.section_id] = btn
        self._icon_labels[section.section_id] = icon_label
        self._group.addButton(btn, button_id)
        layout.addWidget(btn)

    def _apply_style(self) -> None:
        p = get_palette()
        for section_id, icon_label in self._icon_labels.items():
            section = self._sections.get(section_id)
            if section and section.icon_path:
                try:
                    icon_label.setPixmap(_render_svg_icon(section.icon_path, p["text"], self.ICON_FONT_PX))
                except Exception:
                    icon_label.setText(section.icon)
        self.setStyleSheet(
            f"""
            QFrame#sidebar {{
                background: {p["sidebar_bg"]};
                border-right: 1px solid {p["sidebar_border"]};
            }}
            QToolButton {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: 18px;
                padding: 0;
            }}
            QToolButton:hover {{
                background: {p["surface_alt"]};
                border-color: {p["border_default"]};
            }}
            QToolButton:checked {{
                background: {p["accent_soft"]};
                border-color: {p["accent"]};
            }}
            QToolButton:checked:hover {{
                background: {p["accent_soft"]};
                border-color: {p["accent_hover"]};
            }}
            QLabel#sidebar_icon {{
                color: {p["text"]};
                font-size: {self.ICON_FONT_PX}px;
                background: transparent;
            }}
            QLabel#sidebar_label {{
                color: {p["tab_text"]};
                font-size: {self.LABEL_FONT_PX}px;
                background: transparent;
            }}
            QToolButton:hover QLabel {{
                color: {p["text"]};
            }}
            QToolButton:checked QLabel {{
                color: {p["text"]};
                font-weight: 600;
            }}
            """
        )

    def _on_toggled(self, button_id: int, checked: bool) -> None:
        if not checked:
            return
        btn = self._group.button(button_id)
        if btn is None:
            return
        section_id = btn.property("section_id")
        if isinstance(section_id, str):
            self.current_changed.emit(section_id)

    def current_section(self) -> str | None:
        """Идентификатор активной секции (или None, если ни одна не выбрана)."""
        for sid, btn in self._buttons.items():
            if btn.isChecked():
                return sid
        return None

    def set_current(self, section_id: str) -> None:
        """Программно сделать активной указанную секцию."""
        btn = self._buttons.get(section_id)
        if btn is None or btn.isChecked():
            return
        btn.setChecked(True)

    def section_ids(self) -> list[str]:
        """Все идентификаторы секций в порядке отображения."""
        return list(self._buttons.keys())
