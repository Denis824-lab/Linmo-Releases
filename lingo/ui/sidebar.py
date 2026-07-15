"""Боковая панель навигации главного окна.

Колонка кнопок-секций («Переводчик», «Субтитры», …). В любой момент активна
ровно одна секция; при смене виджет шлёт сигнал `current_changed(section_id)` —
владелец (главное окно) переключает страницу в QStackedWidget.

Виджет ничего не знает о бизнес-логике приложения: это чистый UI-компонент,
который описывается списком `SidebarSection`.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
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
ICONS_DIR = _PROJECT_ROOT / "assets" / "sidebar"


def _render_svg_icon(svg_path: str, color: str, size: int, dpr: float = 1.0) -> QPixmap:
    """Rasterize an SVG once at native device resolution into a square canvas.

    Sidebar assets have mixed non-square viewBoxes. Rendering each one at its
    raw aspect ratio and then squeezing it into a fixed QLabel clipped wide
    assets and caused a second blurry Qt scale pass. A square HiDPI canvas
    gives every icon the same optical box and preserves vector edges.
    """
    renderer = QSvgRenderer(svg_path)
    view_box = renderer.viewBoxF()
    if view_box.isValid() and view_box.width() > 0 and view_box.height() > 0:
        aspect = view_box.width() / view_box.height()
    else:
        aspect = 1.0

    pixel_size = max(1, ceil(size * max(1.0, dpr)))
    padding = max(1, round(pixel_size * 0.10))
    available = max(1, pixel_size - padding * 2)
    if aspect >= 1.0:
        w = available
        h = max(1, round(available / aspect))
    else:
        h = available
        w = max(1, round(available * aspect))
    x = (pixel_size - w) / 2
    y = (pixel_size - h) / 2

    source = QPixmap(pixel_size, pixel_size)
    source.fill(Qt.GlobalColor.transparent)
    painter = QPainter(source)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter, QRectF(x, y, w, h))
    painter.end()

    result = QPixmap(pixel_size, pixel_size)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.fillRect(result.rect(), QColor(color))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    painter.drawPixmap(0, 0, source)
    painter.end()
    result.setDevicePixelRatio(dpr)

    return result


class _SidebarNavButton(QToolButton):
    """Sidebar hit target with a vector hover/selected surface."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        palette = get_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.isChecked():
            fill = QColor(palette["accent"])
            fill.setAlpha(42)
        elif self._hovered:
            fill = QColor(palette["btn_hover"])
        else:
            fill = QColor(Qt.GlobalColor.transparent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 10, 10)
        painter.end()


# Состав боковой панели в одном месте — удобно добавлять и убирать пункты.
# Порядок здесь определяет порядок кнопок сверху вниз.
DEFAULT_SECTIONS: tuple[SidebarSection, ...] = (
    SidebarSection("translator", "sidebar.translator", "📝", icon_path=str(ICONS_DIR / "Переводчик.svg")),
    SidebarSection("subtitles", "sidebar.subtitles", "📺", icon_path=str(ICONS_DIR / "Субтитры.svg")),
    SidebarSection("screen", "sidebar.screen", "🖥", icon_path=str(ICONS_DIR / "Скриншот.svg")),
    SidebarSection("documents", "sidebar.documents", "📄", icon_path=str(ICONS_DIR / "Документы.svg")),
    SidebarSection("offline", "sidebar.offline", "◉", icon_path=str(ICONS_DIR / "оффлайн.svg")),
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

    BUTTON_WIDTH = 208
    BUTTON_HEIGHT = 44
    COMPACT_WIDTH = 60
    ICON_FONT_PX = 24
    LABEL_FONT_PX = 13

    def __init__(
        self,
        sections: tuple[SidebarSection, ...] = DEFAULT_SECTIONS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setFixedWidth(self.BUTTON_WIDTH + 16)
        self._compact = False

        self._buttons: dict[str, QToolButton] = {}
        self._sections: dict[str, SidebarSection] = {section.section_id: section for section in sections}
        self._icon_labels: dict[str, QLabel] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idToggled.connect(self._on_toggled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 12, 8, 12)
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

    def set_compact(self, compact: bool) -> None:
        """Switch between labelled desktop navigation and icon-only navigation."""
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        self.setFixedWidth(self.COMPACT_WIDTH if compact else self.BUTTON_WIDTH + 16)
        for section_id, button in self._buttons.items():
            button.setFixedSize(
                self.COMPACT_WIDTH - 16 if compact else self.BUTTON_WIDTH,
                self.BUTTON_HEIGHT,
            )
            layout = button.layout()
            if isinstance(layout, QHBoxLayout):
                layout.setContentsMargins(0 if compact else 12, 0, 0 if compact else 12, 0)
                layout.setSpacing(0 if compact else 12)
            label = button.findChild(QLabel, "sidebar_label")
            if label is not None:
                label.setVisible(not compact)
            button.setToolTip(t(self._sections[section_id].label))

    def is_compact(self) -> bool:
        return self._compact

    def _add_section(
        self, section: SidebarSection, button_id: int, layout: QVBoxLayout
    ) -> None:
        btn = _SidebarNavButton(self)
        btn.setCheckable(True)
        btn.setAutoRaise(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(self.BUTTON_WIDTH, self.BUTTON_HEIGHT)
        btn.setProperty("section_id", section.section_id)
        btn.setToolTip(t(section.label))

        # Иконка и подпись — отдельные QLabel внутри кнопки, иначе у
        # QToolButton.text() оба «этажа» делят один font-size и эмодзи
        # выходит слишком мелким.
        inner = QHBoxLayout(btn)
        inner.setContentsMargins(12, 0, 12, 0)
        inner.setSpacing(12)

        icon_label = QLabel(btn)
        icon_label.setObjectName("sidebar_icon")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        icon_label.setFixedSize(28, 28)

        if section.icon_path:
            try:
                color = get_palette()["text"]
                pixmap = _render_svg_icon(
                    section.icon_path, color, self.ICON_FONT_PX, self.devicePixelRatioF()
                )
                icon_label.setPixmap(pixmap)
            except Exception:
                icon_label.setText(section.icon)
        else:
            icon_label.setText(section.icon)

        text_label = QLabel(t(section.label), btn)
        text_label.setObjectName("sidebar_label")
        text_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        text_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text_label.setFixedHeight(28)
        text_label.setWordWrap(False)

        inner.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        inner.addWidget(text_label, 1)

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
                    icon_label.setPixmap(_render_svg_icon(
                        section.icon_path, p["text"], self.ICON_FONT_PX, self.devicePixelRatioF()
                    ))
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
                border-radius: 10px;
                padding: 0;
            }}
            QToolButton:hover {{
                background: {p["btn_hover"]};
                border-color: transparent;
            }}
            QToolButton:checked {{
                background: {p["accent_soft"]};
                border-color: transparent;
            }}
            QToolButton:checked:hover {{
                background: {p["accent_soft"]};
                border-color: transparent;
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
