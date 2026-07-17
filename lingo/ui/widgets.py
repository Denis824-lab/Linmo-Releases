"""Reusable premium UI controls for Lingo."""

from __future__ import annotations

from PySide6.QtCore import (
    QEvent,
    QEasingCurve,
    QModelIndex,
    QPoint,
    Property,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QIcon, QKeyEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QListView,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from lingo.ui.theme import get_palette


class HoverCard(QFrame):
    """Hover-aware card without raster effects that cause clipped edges in Qt."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hover_card")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def enterEvent(self, event) -> None:
        self.setProperty("hovered", True)
        self.style().unpolish(self)
        self.style().polish(self)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setProperty("hovered", False)
        self.style().unpolish(self)
        self.style().polish(self)
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        """Draw the shared card perimeter independently of Qt's QSS rasterizer."""
        palette = get_palette()
        hovered = bool(self.property("hovered"))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor(palette["surface_alt"] if hovered else palette["card"])
        border = QColor(palette["text"])
        border.setAlpha(42 if hovered else (24 if palette["mode"] == "dark" else 20))
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 16, 16)
        painter.end()


class AppButton(QPushButton):
    """Semantic button drawn with QPainter instead of QSS borders.

    ``variant`` maps directly to global QSS selectors, keeping every call site
    free from hand-written stylesheets.
    """

    _VARIANTS = {
        "primary": "primary_btn",
        "secondary": "secondary_btn",
        "ghost": "ghost_btn",
        "danger": "danger_btn",
        "segment": "segmented_btn",
        "icon": "icon_btn",
    }

    def __init__(self, text: str = "", variant: str = "secondary", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName(self._VARIANTS.get(variant, "secondary_btn"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover_progress = 0.0
        self._hover_animation = QVariantAnimation(self)
        self._hover_animation.setDuration(115)
        self._hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_animation.valueChanged.connect(self._set_hover_progress)

    def _set_hover_progress(self, value) -> None:
        self._hover_progress = float(value)
        self.update()

    def _animate_hover(self, target: float) -> None:
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover_progress)
        self._hover_animation.setEndValue(target)
        self._hover_animation.start()

    def enterEvent(self, event) -> None:
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._animate_hover(0.0)
        super().leaveEvent(event)

    @staticmethod
    def _blend(start: QColor, end: QColor, progress: float) -> QColor:
        progress = max(0.0, min(1.0, progress))
        return QColor(
            round(start.red() + (end.red() - start.red()) * progress),
            round(start.green() + (end.green() - start.green()) * progress),
            round(start.blue() + (end.blue() - start.blue()) * progress),
            round(start.alpha() + (end.alpha() - start.alpha()) * progress),
        )

    def paintEvent(self, _event) -> None:
        palette = get_palette()
        name = self.objectName()
        primary = name in {"primary_btn", "primary_btn_large", "accent_btn", "primary_action_button"}
        ghost = name in {"secondary_btn", "ghost_btn", "pill_btn"}
        danger = name == "danger_btn"
        compact = name in {"compact_action_button", "swap_button", "icon_btn"}

        base = QColor(palette["accent"] if primary else palette["btn_bg"])
        hover = QColor(palette["accent_hover"] if primary else palette["btn_hover"])
        if ghost or danger:
            base.setAlpha(0)
            hover = QColor(palette["btn_hover"] if not danger else palette["danger"])
            hover.setAlpha(34 if not danger else 28)
        if self.isDown():
            fill = QColor(palette["accent_pressed"] if primary else palette["btn_pressed"])
        elif self.isCheckable() and self.isChecked():
            fill = QColor(palette["accent"])
            fill.setAlpha(52 if not primary else 255)
        else:
            fill = self._blend(base, hover, self._hover_progress)

        text_color = QColor("#FFFFFF") if primary else QColor(palette["text"])
        if ghost:
            text_color = QColor(palette["muted"])
            if self._hover_progress > 0.0:
                text_color = self._blend(text_color, QColor(palette["text"]), self._hover_progress)
        if danger:
            text_color = QColor(palette["danger"])
        if not self.isEnabled():
            text_color = QColor(palette["muted_text"])
            fill = QColor(palette["surface_alt"])

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 8.0 if compact else 10.0
        border = QColor(palette["text"])
        border.setAlpha(0 if (primary or ghost or danger) else (28 if palette["mode"] == "dark" else 24))
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, radius, radius)
        painter.setPen(text_color)
        painter.setFont(self.font())
        icon = self.icon()
        text = self.text()
        if icon.isNull():
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)
        else:
            icon_side = min(20, max(16, min(self.width(), self.height()) - 16))
            spacing = 8 if text else 0
            text_width = painter.fontMetrics().horizontalAdvance(text)
            group_width = icon_side + spacing + text_width
            start_x = (self.width() - group_width) // 2
            # Lucide paths have uneven visual bounds inside their 24px viewBox.
            # This small optical correction aligns the visible stroke with text,
            # not merely the invisible SVG canvas.
            # Textless compact buttons need geometric centring.  The optical
            # correction is only appropriate when a glyph is paired with text.
            optical_offset = 2 if text else 0
            icon_rect = QRectF(
                start_x + optical_offset,
                (self.height() - icon_side) / 2 + optical_offset,
                icon_side,
                icon_side,
            )

            device_pixel_ratio = self.devicePixelRatioF()
            pixel_side = max(1, round(icon_side * device_pixel_ratio))
            source = icon.pixmap(QSize(pixel_side, pixel_side), QIcon.Mode.Normal)
            tinted = QPixmap(source.size())
            tinted.fill(Qt.GlobalColor.transparent)
            icon_painter = QPainter(tinted)
            icon_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            icon_painter.drawPixmap(0, 0, source)
            icon_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            icon_painter.fillRect(tinted.rect(), text_color)
            icon_painter.end()
            tinted.setDevicePixelRatio(device_pixel_ratio)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(icon_rect.toRect(), tinted)

            if text:
                text_rect = QRectF(start_x + icon_side + spacing, 0, text_width, self.height())
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.end()


class IconButton(AppButton):
    """Square, tooltip-ready icon action preserving QPushButton semantics."""

    def __init__(self, icon_text: str, tooltip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(icon_text, "icon", parent)
        self.setFixedSize(36, 36)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip or icon_text)


class _AnimatedComboDelegate(QStyledItemDelegate):
    """Paints popup rows itself so the pointer, not current selection, leads."""

    def __init__(self, view: QListView) -> None:
        super().__init__(view)
        self._view = view
        self._hover_index = QModelIndex()
        self._previous_index = QModelIndex()
        self._progress = 1.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(120)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.valueChanged.connect(self._on_animation_value)
        view.viewport().installEventFilter(self)

    def _on_animation_value(self, value) -> None:
        self._progress = float(value)
        self._view.viewport().update()

    def _set_hover_index(self, index: QModelIndex) -> None:
        if index == self._hover_index:
            return
        self._previous_index = self._hover_index
        self._hover_index = index
        self._animation.stop()
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.start()

    def eventFilter(self, watched, event) -> bool:
        try:
            viewport = self._view.viewport()
        except RuntimeError:
            return False
        if watched is viewport:
            if event.type() == QEvent.Type.MouseMove:
                self._set_hover_index(self._view.indexAt(event.position().toPoint()))
            elif event.type() == QEvent.Type.Leave:
                self._set_hover_index(QModelIndex())
        return super().eventFilter(watched, event)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        is_current = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = index == self._hover_index
        is_previous = index == self._previous_index

        painter.save()
        rect = QRectF(option.rect.adjusted(5, 2, -5, -2))
        palette = get_palette()
        if is_current:
            selected = QColor(palette["surface_alt"])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(selected)
            painter.drawRoundedRect(rect, 7, 7)
        if is_hovered or is_previous:
            alpha = self._progress if is_hovered else 1.0 - self._progress
            base = QColor(palette["surface_alt"] if is_current else palette["surface_elevated"])
            target = QColor(palette["btn_hover"])
            hover = QColor(
                round(base.red() + (target.red() - base.red()) * alpha),
                round(base.green() + (target.green() - base.green()) * alpha),
                round(base.blue() + (target.blue() - base.blue()) * alpha),
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover)
            painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(QColor(palette["text"]))
        painter.setFont(option.font)
        text = QFontMetrics(option.font).elidedText(
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
            Qt.TextElideMode.ElideRight,
            max(0, option.rect.width() - 28),
        )
        painter.drawText(option.rect.adjusted(14, 0, -12, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(super().sizeHint(option, index).width(), 40)


class _ComboPopup(QFrame):
    """Frameless, antialiased popup surface that replaces Qt's native frame."""

    def __init__(self, combo: "AppComboBox") -> None:
        super().__init__(None)
        self._combo = combo
        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(0)
        self.view = QListView(self)
        self.view.setMouseTracking(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setStyleSheet("QListView { background: transparent; border: none; outline: none; }")
        self.view.setItemDelegate(_AnimatedComboDelegate(self.view))
        layout.addWidget(self.view)

    def paintEvent(self, _event) -> None:
        palette = get_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        background = QColor(palette["surface_elevated"])
        border = QColor(palette["text"])
        border.setAlpha(18 if palette["mode"] == "dark" else 22)
        painter.setBrush(background)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 12, 12)
        painter.end()


class AppComboBox(QComboBox):
    """Combo field with a vector fallback chevron and animated popup rows."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)
        self.setMinimumHeight(36)
        self.setMaxVisibleItems(10)
        self._popup: _ComboPopup | None = None

    def showPopup(self) -> None:
        if self._popup is None:
            self._popup = _ComboPopup(self)
            self._popup.view.clicked.connect(self._select_popup_index)
            self._popup.view.activated.connect(self._select_popup_index)
        popup = self._popup
        popup.view.setModel(self.model())
        popup.view.setCurrentIndex(self.model().index(self.currentIndex(), self.modelColumn()))
        rows = min(max(self.count(), 1), self.maxVisibleItems())
        row_height = 40
        popup.resize(max(self.width(), 180), rows * row_height + 12)
        position = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = QGuiApplication.screenAt(position) or QGuiApplication.primaryScreen()
        if screen is not None and position.y() + popup.height() > screen.availableGeometry().bottom():
            position.setY(self.mapToGlobal(QPoint(0, 0)).y() - popup.height() - 4)
        popup.move(position)
        popup.show()
        popup.view.setFocus(Qt.FocusReason.PopupFocusReason)

    def hidePopup(self) -> None:
        if self._popup is not None:
            try:
                self._popup.hide()
            except RuntimeError:
                self._popup = None

    def _select_popup_index(self, index: QModelIndex) -> None:
        if index.isValid():
            self.setCurrentIndex(index.row())
        self.hidePopup()

    def paintEvent(self, event) -> None:
        # We intentionally do not call QComboBox.paintEvent: its QSS border is
        # rasterized on fractional Windows scaling and produces stair-stepped
        # corners. This surface stays vector-clean at every DPI.
        p = get_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor(p["input_bg"] if self.isEnabled() else p["surface_alt"])
        border = QColor(p["accent"] if self.hasFocus() else p["text"])
        border.setAlpha(190 if self.hasFocus() else (30 if p["mode"] == "dark" else 28))
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 10, 10)
        text_color = QColor(p["text"] if self.isEnabled() else p["muted_text"])
        painter.setPen(text_color)
        painter.setFont(self.font())
        text = QFontMetrics(self.font()).elidedText(
            self.currentText(), Qt.TextElideMode.ElideRight, max(0, self.width() - 52)
        )
        painter.drawText(self.rect().adjusted(12, 0, -36, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        # Qt's stylesheet engine does not load data: SVG URLs on every platform.
        # This vector fallback keeps the chevron sharp at any Windows DPI.
        x = self.width() - 22
        y = self.height() / 2 - 2
        painter.setPen(QPen(QColor(p["muted_text"]), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(x - 4, y, x, y + 4)
        painter.drawLine(x, y + 4, x + 4, y)
        painter.end()


class AppSpinBox(QSpinBox):
    """Compact number field; native arrow buttons are globally removed in QSS."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.setMinimumHeight(36)


class VectorDropFrame(QFrame):
    """A clean drag-and-drop surface with an anti-aliased vector perimeter."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("drop_frame")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def paintEvent(self, _event) -> None:
        palette = get_palette()
        active = self.property("drag_active") in {True, "true"}
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor(palette["surface_elevated"])
        border = QColor(palette["accent"] if active else palette["text"])
        border.setAlpha(210 if active else (30 if palette["mode"] == "dark" else 28))
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, 18, 18)
        painter.end()


class ToggleSwitch(QWidget):
    """Keyboard-accessible animated toggle with an optional text label."""

    toggled = Signal(bool)

    _TRACK_WIDTH = 44
    _TRACK_HEIGHT = 24
    _MARGIN = 3

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = False
        self._text = text
        self._thumb_offset = 0.0
        self._animation = QPropertyAnimation(self, b"thumbOffset", self)
        self._animation.setDuration(160)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text or "Toggle")
        self._sync_thumb(animated=False)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool) -> None:
        checked = bool(checked)
        if self._checked == checked:
            return
        self._checked = checked
        self._sync_thumb(animated=True)
        self.toggled.emit(checked)
        self.update()

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:
        self._text = text
        self.setAccessibleName(text or "Toggle")
        self.updateGeometry()
        self.update()

    def _get_thumb_offset(self) -> float:
        return self._thumb_offset

    def _set_thumb_offset(self, value: float) -> None:
        self._thumb_offset = max(0.0, min(1.0, float(value)))
        self.update()

    thumbOffset = Property(float, _get_thumb_offset, _set_thumb_offset)

    def _sync_thumb(self, *, animated: bool) -> None:
        target = 1.0 if self._checked else 0.0
        self._animation.stop()
        if animated and self.isVisible():
            self._animation.setStartValue(self._thumb_offset)
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self._thumb_offset = target

    def sizeHint(self):
        metrics = self.fontMetrics()
        label_width = metrics.horizontalAdvance(self._text)
        spacing = 8 if self._text else 0
        return QSize(self._TRACK_WIDTH + spacing + label_width, self._TRACK_HEIGHT)

    def minimumSizeHint(self):
        metrics = self.fontMetrics()
        label_width = metrics.horizontalAdvance(self._text)
        spacing = 8 if self._text else 0
        return QSize(self._TRACK_WIDTH + spacing + label_width, self._TRACK_HEIGHT)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.setChecked(not self._checked)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in {Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            self.setChecked(not self._checked)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = get_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        top = (self.height() - self._TRACK_HEIGHT) / 2
        track = QRectF(0.5, top + 0.5, self._TRACK_WIDTH - 1, self._TRACK_HEIGHT - 1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p["accent"] if self._checked else p["surface_alt"]))
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)

        diameter = self._TRACK_HEIGHT - self._MARGIN * 2
        travel = self._TRACK_WIDTH - diameter - self._MARGIN * 2
        x = track.left() + self._MARGIN + travel * self._thumb_offset
        y = track.top() + self._MARGIN
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QRectF(x, y, diameter, diameter))

        if self._text:
            painter.setPen(p["text"])
            painter.drawText(
                self._TRACK_WIDTH + 8,
                0,
                max(0, self.width() - self._TRACK_WIDTH - 8),
                self.height(),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self._text,
            )
        painter.end()
