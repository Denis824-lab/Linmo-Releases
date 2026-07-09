"""History page with typed sections and richer actions."""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from lingo.core.history import (
    ENTRY_DOCUMENTS,
    ENTRY_SCREEN,
    ENTRY_SUBTITLES,
    ENTRY_TRANSLATOR,
    add_favorite_by_entry_id,
    clear_history,
    delete_history_entry,
    get_available_language_pairs,
    get_available_providers,
    get_favorites,
    get_history,
    remove_favorite,
)
from lingo.i18n import t
from lingo.ui.theme import get_palette

_TYPE_ORDER = (
    ENTRY_TRANSLATOR,
    ENTRY_SUBTITLES,
    ENTRY_SCREEN,
    ENTRY_DOCUMENTS,
)


def _fmt_ts(ts: float) -> str:
    return time.strftime("%d.%m %H:%M", time.localtime(ts))


def _since_ts(key: str) -> float | None:
    now = time.time()
    return {
        "today": now - 86400,
        "week": now - 7 * 86400,
        "month": now - 30 * 86400,
    }.get(key)


class HistoryPage(QWidget):
    def __init__(self, translator=None, parent=None):
        super().__init__(parent)
        self.setObjectName("history_page")
        self._translator = translator
        self._current_scope = "history"
        self._current_type = ENTRY_TRANSLATOR

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(12)
        title_block = QVBoxLayout()
        title = QLabel(t("history.title"))
        title.setObjectName("history_title")
        title_block.addWidget(title)
        subtitle = QLabel(t("history.subtitle"))
        subtitle.setObjectName("history_subtitle")
        title_block.addWidget(subtitle)
        header.addLayout(title_block)
        header.addStretch(1)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("history_search")
        self.search_input.setPlaceholderText(t("history.search_placeholder"))
        self.search_input.setFixedWidth(260)
        self.search_input.textChanged.connect(self._load_list)
        header.addWidget(self.search_input)

        self.clear_btn = QPushButton(t("history.clear"))
        self.clear_btn.setObjectName("secondary_btn")
        self.clear_btn.clicked.connect(self._clear_history)
        header.addWidget(self.clear_btn)
        root.addLayout(header)

        scope_row = QHBoxLayout()
        scope_row.setSpacing(8)
        self._scope_buttons: dict[str, QPushButton] = {}
        for scope, key in (("history", "history.tab_history"), ("favorites", "history.tab_favorites")):
            btn = QPushButton(t(key))
            btn.setObjectName("segmented_btn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked=False, s=scope: self._set_scope(s))
            self._scope_buttons[scope] = btn
            scope_row.addWidget(btn)
        scope_row.addStretch(1)
        root.addLayout(scope_row)

        type_row = QHBoxLayout()
        type_row.setSpacing(8)
        self._type_buttons: dict[str, QPushButton] = {}
        for entry_type, key in (
            (ENTRY_TRANSLATOR, "history.type_translator"),
            (ENTRY_SUBTITLES, "history.type_subtitles"),
            (ENTRY_SCREEN, "history.type_screen"),
            (ENTRY_DOCUMENTS, "history.type_documents"),
        ):
            btn = QPushButton(t(key))
            btn.setObjectName("segmented_btn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked=False, et=entry_type: self._set_type(et))
            self._type_buttons[entry_type] = btn
            type_row.addWidget(btn)
        type_row.addStretch(1)
        root.addLayout(type_row)

        filters = QHBoxLayout()
        filters.setSpacing(10)

        self.provider_combo = QComboBox()
        self.provider_combo.currentIndexChanged.connect(self._load_list)
        filters.addWidget(self.provider_combo)

        self.lang_pair_combo = QComboBox()
        self.lang_pair_combo.currentIndexChanged.connect(self._load_list)
        filters.addWidget(self.lang_pair_combo)

        self.date_combo = QComboBox()
        self.date_combo.addItem(t("history.filter_date_all"), "all")
        self.date_combo.addItem(t("history.filter_date_today"), "today")
        self.date_combo.addItem(t("history.filter_date_week"), "week")
        self.date_combo.addItem(t("history.filter_date_month"), "month")
        self.date_combo.currentIndexChanged.connect(self._load_list)
        filters.addWidget(self.date_combo)
        filters.addStretch(1)
        root.addLayout(filters)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("history_scroll")
        self._list_widget = QWidget()
        self._list_widget.setObjectName("history_list_host")
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(10)
        self._list_layout.addStretch(1)
        scroll.setWidget(self._list_widget)
        root.addWidget(scroll, 1)

        self._apply_style()
        self._set_scope("history")
        self._set_type(ENTRY_TRANSLATOR)

    def _set_scope(self, scope: str) -> None:
        self._current_scope = scope
        for key, btn in self._scope_buttons.items():
            btn.setChecked(key == scope)
        self._refresh_filter_options()
        self._load_list()

    def _set_type(self, entry_type: str) -> None:
        self._current_type = entry_type
        for key, btn in self._type_buttons.items():
            btn.setChecked(key == entry_type)
        self._refresh_filter_options()
        self._load_list()

    def _refresh_filter_options(self) -> None:
        table = "favorites" if self._current_scope == "favorites" else "history"
        providers = get_available_providers(table=table, entry_type=self._current_type)
        pairs = get_available_language_pairs(table=table, entry_type=self._current_type)

        current_provider = self.provider_combo.currentData()
        current_pair = self.lang_pair_combo.currentData()

        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        self.provider_combo.addItem(t("history.filter_provider_all"), "")
        for provider in providers:
            self.provider_combo.addItem(provider, provider)
        idx = self.provider_combo.findData(current_provider)
        self.provider_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.provider_combo.blockSignals(False)

        self.lang_pair_combo.blockSignals(True)
        self.lang_pair_combo.clear()
        self.lang_pair_combo.addItem(t("history.filter_language_all"), "")
        for pair in pairs:
            self.lang_pair_combo.addItem(pair, pair)
        idx = self.lang_pair_combo.findData(current_pair)
        self.lang_pair_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.lang_pair_combo.blockSignals(False)

    def _load_list(self) -> None:
        while self._list_layout.count() > 1:
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        getter = get_favorites if self._current_scope == "favorites" else get_history
        entries = getter(
            250,
            entry_type=self._current_type,
            query=self.search_input.text().strip(),
            provider=str(self.provider_combo.currentData() or ""),
            language_pair=str(self.lang_pair_combo.currentData() or ""),
            since_ts=_since_ts(str(self.date_combo.currentData() or "all")),
        )

        if not entries:
            empty = QFrame()
            empty.setObjectName("empty_card")
            empty_layout = QVBoxLayout(empty)
            empty_layout.setContentsMargins(22, 28, 22, 28)
            empty_layout.setSpacing(6)
            title = QLabel(t("history.empty"))
            title.setObjectName("empty_title")
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(title)
            subtitle = QLabel(t("history.empty_hint"))
            subtitle.setObjectName("empty_subtitle")
            subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
            subtitle.setWordWrap(True)
            empty_layout.addWidget(subtitle)
            self._list_layout.insertWidget(self._list_layout.count() - 1, empty)
            return

        for entry in entries:
            self._list_layout.insertWidget(self._list_layout.count() - 1, self._make_card(entry))

    def _make_card(self, entry: dict) -> QFrame:
        meta = entry.get("meta") or {}
        card = QFrame()
        card.setObjectName("history_card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        badge = QLabel(self._entry_type_title(entry["entry_type"]))
        badge.setObjectName("entry_badge")
        top.addWidget(badge)

        pair = f'{entry.get("source", "auto")} -> {entry.get("target", "")}'
        pair_label = QLabel(pair)
        pair_label.setObjectName("meta_label")
        top.addWidget(pair_label)

        provider = entry.get("provider", "")
        if provider:
            provider_label = QLabel(provider)
            provider_label.setObjectName("meta_label")
            top.addWidget(provider_label)

        top.addStretch(1)
        time_label = QLabel(_fmt_ts(entry.get("ts", 0)))
        time_label.setObjectName("meta_label")
        top.addWidget(time_label)
        layout.addLayout(top)

        primary = QLabel(self._primary_text(entry))
        primary.setObjectName("history_primary")
        primary.setWordWrap(True)
        layout.addWidget(primary)

        secondary_text = self._secondary_text(entry)
        if secondary_text:
            secondary = QLabel(secondary_text)
            secondary.setObjectName("history_secondary")
            secondary.setWordWrap(True)
            layout.addWidget(secondary)

        details = self._detail_text(entry)
        if details:
            detail = QLabel(details)
            detail.setObjectName("detail_label")
            detail.setWordWrap(True)
            layout.addWidget(detail)

        actions = QHBoxLayout()
        actions.setSpacing(8)

        if self._current_scope == "history":
            fav_btn = QPushButton(t("history.add_favorite"))
            fav_btn.setObjectName("pill_btn")
            fav_btn.clicked.connect(lambda _checked=False, eid=entry["id"]: self._add_favorite(eid))
            actions.addWidget(fav_btn)
        else:
            remove_btn = QPushButton(t("history.remove_favorite"))
            remove_btn.setObjectName("pill_btn")
            remove_btn.clicked.connect(lambda _checked=False, eid=entry["id"]: self._remove_favorite(eid))
            actions.addWidget(remove_btn)

        repeat_btn = QPushButton(t("history.repeat"))
        repeat_btn.setObjectName("pill_btn")
        repeat_btn.clicked.connect(lambda _checked=False, e=entry: self._repeat_entry(e))
        actions.addWidget(repeat_btn)

        copy_btn = QPushButton(t("history.copy_result"))
        copy_btn.setObjectName("pill_btn")
        copy_btn.clicked.connect(lambda _checked=False, text=entry.get("output", ""): self._copy_text(text))
        actions.addWidget(copy_btn)

        if entry.get("file_path") or entry.get("result_path"):
            open_btn = QPushButton(t("history.open_file"))
            open_btn.setObjectName("pill_btn")
            open_btn.clicked.connect(lambda _checked=False, e=entry: self._open_best_path(e))
            actions.addWidget(open_btn)

            folder_btn = QPushButton(t("history.open_folder"))
            folder_btn.setObjectName("pill_btn")
            folder_btn.clicked.connect(lambda _checked=False, e=entry: self._open_containing_folder(e))
            actions.addWidget(folder_btn)

        delete_btn = QPushButton(t("history.delete"))
        delete_btn.setObjectName("danger_btn")
        if self._current_scope == "history":
            delete_btn.clicked.connect(lambda _checked=False, eid=entry["id"]: self._delete_entry(eid))
        else:
            delete_btn.clicked.connect(lambda _checked=False, eid=entry["id"]: self._remove_favorite(eid))
        actions.addWidget(delete_btn)

        actions.addStretch(1)
        layout.addLayout(actions)
        return card

    def _entry_type_title(self, entry_type: str) -> str:
        mapping = {
            ENTRY_TRANSLATOR: t("history.type_translator"),
            ENTRY_SUBTITLES: t("history.type_subtitles"),
            ENTRY_SCREEN: t("history.type_screen"),
            ENTRY_DOCUMENTS: t("history.type_documents"),
        }
        return mapping.get(entry_type, entry_type)

    def _primary_text(self, entry: dict) -> str:
        if entry["entry_type"] == ENTRY_DOCUMENTS:
            return entry.get("input") or os.path.basename(entry.get("file_path", "")) or t("history.untitled")
        if entry["entry_type"] == ENTRY_SCREEN:
            return entry.get("input") or t("history.screen_ready")
        return entry.get("input") or t("history.untitled")

    def _secondary_text(self, entry: dict) -> str:
        if entry["entry_type"] == ENTRY_DOCUMENTS:
            return entry.get("output") or os.path.basename(entry.get("result_path", ""))
        return entry.get("output", "")

    def _detail_text(self, entry: dict) -> str:
        meta = entry.get("meta") or {}
        parts: list[str] = []
        if entry["entry_type"] == ENTRY_SCREEN:
            size = meta.get("image_size")
            if isinstance(size, (list, tuple)) and len(size) == 2:
                parts.append(f"{size[0]}x{size[1]}")
            if meta.get("ocr_engine"):
                parts.append(f'OCR: {meta["ocr_engine"]}')
            if entry.get("file_path"):
                parts.append(os.path.basename(entry["file_path"]))
        elif entry["entry_type"] == ENTRY_DOCUMENTS:
            if meta.get("extension"):
                parts.append(str(meta["extension"]).upper().replace(".", ""))
            if entry.get("result_path"):
                parts.append(os.path.basename(entry["result_path"]))
        elif entry["entry_type"] == ENTRY_SUBTITLES:
            if meta.get("mode"):
                parts.append(t("history.mode_label", mode=meta["mode"]))
        return " • ".join(part for part in parts if part)

    def _add_favorite(self, entry_id: int) -> None:
        add_favorite_by_entry_id(entry_id)
        self._load_list()

    def _delete_entry(self, entry_id: int) -> None:
        delete_history_entry(entry_id)
        self._load_list()

    def _remove_favorite(self, entry_id: int) -> None:
        remove_favorite(entry_id)
        self._load_list()

    def _clear_history(self) -> None:
        if self._current_scope == "history":
            clear_history(self._current_type)
        else:
            for entry in get_favorites(500, entry_type=self._current_type):
                remove_favorite(entry["id"])
        self._load_list()

    def _copy_text(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text or "")

    def _open_best_path(self, entry: dict) -> None:
        for path in (entry.get("result_path", ""), entry.get("file_path", "")):
            if path and os.path.exists(path):
                os.startfile(path)
                return

    def _open_containing_folder(self, entry: dict) -> None:
        path = entry.get("result_path", "") or entry.get("file_path", "")
        if not path:
            return
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if folder and os.path.exists(folder):
            os.startfile(folder)

    def _repeat_entry(self, entry: dict) -> None:
        main = self.window()
        pages = getattr(main, "_pages", {})
        if entry["entry_type"] == ENTRY_TRANSLATOR and self._translator is not None:
            if hasattr(main, "sidebar"):
                main.sidebar.set_current("translator")
            self._translator.input_edit.setPlainText(entry.get("input", ""))
            self._set_combo_by_code(self._translator.source_lang, entry.get("source", "auto"))
            self._set_combo_by_code(self._translator.target_lang, entry.get("target", "ru"))
            self._translator.translate_now()
            return

        if entry["entry_type"] == ENTRY_SCREEN:
            page = pages.get("screen")
            if page is not None and entry.get("file_path") and hasattr(page, "_load_image_from_path"):
                if hasattr(main, "sidebar"):
                    main.sidebar.set_current("screen")
                self._set_combo_by_code(getattr(page, "_src_combo", None), entry.get("source", "auto"))
                self._set_combo_by_code(getattr(page, "_tgt_combo", None), entry.get("target", "ru"))
                page._load_image_from_path(entry["file_path"], auto_translate=True)
            return

        if entry["entry_type"] == ENTRY_DOCUMENTS:
            page = pages.get("documents")
            if page is not None and entry.get("file_path") and hasattr(page, "_set_file"):
                if hasattr(main, "sidebar"):
                    main.sidebar.set_current("documents")
                self._set_combo_by_code(getattr(page, "_src_combo", None), entry.get("source", "auto"))
                self._set_combo_by_code(getattr(page, "_tgt_combo", None), entry.get("target", "ru"))
                page._set_file(entry["file_path"])
            return

        if entry["entry_type"] == ENTRY_SUBTITLES:
            self._copy_text(entry.get("output", "") or entry.get("input", ""))

    def _set_combo_by_code(self, combo, code: str) -> None:
        if combo is None:
            return
        index = combo.findData(code)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(
            f"""
            QWidget#history_page {{
                background: {p["base"]};
            }}
            QLabel#history_title {{
                font-size: 26px;
                font-weight: 700;
                color: {p["text"]};
            }}
            QLabel#history_subtitle {{
                font-size: 13px;
                color: {p["muted_text"]};
            }}
            QFrame#history_card, QFrame#empty_card {{
                background: {p["surface_elevated"]};
                border: 1px solid {p["border_default"]};
                border-radius: 18px;
            }}
            QLabel#history_primary {{
                color: {p["text"]};
                font-size: 15px;
                font-weight: 600;
            }}
            QLabel#history_secondary {{
                color: {p["muted"]};
                font-size: 13px;
            }}
            QLabel#meta_label, QLabel#detail_label {{
                color: {p["muted_text"]};
                font-size: 12px;
            }}
            QLabel#entry_badge {{
                background: {p["accent_soft"]};
                color: {p["text"]};
                padding: 4px 10px;
                border-radius: 10px;
                font-size: 11px;
                font-weight: 700;
            }}
            QLabel#empty_title {{
                color: {p["text"]};
                font-size: 18px;
                font-weight: 700;
            }}
            QLabel#empty_subtitle {{
                color: {p["muted_text"]};
                font-size: 13px;
            }}
            QLineEdit#history_search, QComboBox {{
                background: {p["input_bg"]};
                color: {p["text"]};
                border: 1px solid {p["input_border"]};
                border-radius: 12px;
                padding: 8px 12px;
                min-height: 20px;
            }}
            QLineEdit#history_search:focus, QComboBox:focus {{
                border: 1px solid {p["input_focus"]};
            }}
            QPushButton#segmented_btn {{
                background: {p["surface_alt"]};
                color: {p["muted_text"]};
                border: 1px solid {p["border_default"]};
                border-radius: 12px;
                padding: 8px 14px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#segmented_btn:hover {{
                color: {p["text"]};
                border-color: {p["border_strong"]};
            }}
            QPushButton#segmented_btn:checked {{
                background: {p["accent_soft"]};
                color: {p["text"]};
                border-color: {p["accent"]};
            }}
            QPushButton#secondary_btn, QPushButton#pill_btn, QPushButton#danger_btn {{
                background: {p["surface_alt"]};
                color: {p["text"]};
                border: 1px solid {p["border_default"]};
                border-radius: 12px;
                padding: 7px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#secondary_btn:hover, QPushButton#pill_btn:hover {{
                background: {p["btn_hover"]};
            }}
            QPushButton#danger_btn {{
                color: {p["danger"]};
            }}
            QPushButton#danger_btn:hover {{
                background: {p["accent_soft"]};
                border-color: {p["danger"]};
            }}
            """
        )
