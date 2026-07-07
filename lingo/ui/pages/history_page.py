"""Страница «История» — список переводов + избранное."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from lingo.i18n import t
from lingo.ui.theme import get_palette


def _fmt_ts(ts: float) -> str:
    return time.strftime("%d.%m %H:%M", time.localtime(ts))


class HistoryPage(QWidget):
    """История переводов + избранное."""

    def __init__(self, translator=None, parent=None):
        super().__init__(parent)
        self.setObjectName("history_page")
        self._translator = translator

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel(t("history.title"))
        title.setObjectName("history_title")
        header.addWidget(title)
        header.addStretch(1)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(t("history.search_placeholder"))
        self.search_input.setFixedWidth(200)
        self.search_input.textChanged.connect(self._on_search)
        header.addWidget(self.search_input)

        clear_btn = QPushButton(t("history.clear"))
        clear_btn.clicked.connect(self._clear_history)
        header.addWidget(clear_btn)
        root.addLayout(header)

        tabs = QHBoxLayout()
        self.tab_history = QPushButton(t("history.tab_history"))
        self.tab_favorites = QPushButton(t("history.tab_favorites"))
        self.tab_history.setCheckable(True)
        self.tab_favorites.setCheckable(True)
        self.tab_history.setChecked(True)
        self.tab_history.clicked.connect(lambda: self._show_tab("history"))
        self.tab_favorites.clicked.connect(lambda: self._show_tab("favorites"))
        tabs.addWidget(self.tab_history)
        tabs.addWidget(self.tab_favorites)
        tabs.addStretch(1)
        root.addLayout(tabs)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._list_widget = QWidget()
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(6)
        self._list_layout.addStretch(1)
        scroll.setWidget(self._list_widget)
        root.addWidget(scroll, 1)

        self._current_tab = "history"
        self._apply_style()
        self._load_list()

    def _show_tab(self, tab: str) -> None:
        self._current_tab = tab
        self.tab_history.setChecked(tab == "history")
        self.tab_favorites.setChecked(tab == "favorites")
        self._load_list()

    def _load_list(self) -> None:
        while self._list_layout.count() > 1:
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        if self._current_tab == "history":
            from lingo.core.history import get_history
            entries = get_history(100)
        else:
            from lingo.core.history import get_favorites
            entries = get_favorites(200)

        query = self.search_input.text().strip().lower()
        if query:
            entries = [
                e for e in entries
                if query in e.get("input", "").lower()
                or query in e.get("output", "").lower()
            ]

        if not entries:
            empty = QLabel(t("history.empty"))
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #888f9a; font-size: 14px; padding: 40px;")
            self._list_layout.insertWidget(0, empty)
            return

        for entry in entries:
            card = self._make_card(entry)
            self._list_layout.insertWidget(0, card)

    def _make_card(self, entry: dict) -> QFrame:
        card = QFrame()
        card.setObjectName("history_card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)

        top = QHBoxLayout()
        lang_pair = QLabel(f"{entry.get('source', '')} → {entry.get('target', '')}")
        lang_pair.setStyleSheet("color: #888f9a; font-size: 11px;")
        top.addWidget(lang_pair)
        top.addStretch(1)
        ts = entry.get("ts", 0)
        if ts:
            time_label = QLabel(_fmt_ts(ts))
            time_label.setStyleSheet("color: #666; font-size: 11px;")
            top.addWidget(time_label)
        layout.addLayout(top)

        input_text = entry.get("input", "")
        if input_text:
            in_label = QLabel(input_text[:200])
            in_label.setWordWrap(True)
            in_label.setStyleSheet("color: #b0b5be; font-size: 13px;")
            layout.addWidget(in_label)

        output_text = entry.get("output", "")
        if output_text:
            out_label = QLabel(output_text[:200])
            out_label.setWordWrap(True)
            out_label.setStyleSheet("color: #ffffff; font-size: 14px; font-weight: 500;")
            layout.addWidget(out_label)

        actions = QHBoxLayout()
        if self._current_tab == "history":
            fav_btn = QPushButton(t("history.add_favorite"))
            fav_btn.setFixedHeight(28)
            fav_btn.clicked.connect(lambda _, e=entry: self._add_favorite(e))
            actions.addWidget(fav_btn)
            del_btn = QPushButton(t("history.delete"))
            del_btn.setFixedHeight(28)
            del_btn.clicked.connect(lambda _, eid=entry.get("id"): self._delete_entry(eid))
            actions.addWidget(del_btn)
        else:
            del_btn = QPushButton(t("history.remove_favorite"))
            del_btn.setFixedHeight(28)
            del_btn.clicked.connect(lambda _, eid=entry.get("id"): self._remove_favorite(eid))
            actions.addWidget(del_btn)
        actions.addStretch(1)
        layout.addLayout(actions)

        return card

    def _add_favorite(self, entry: dict) -> None:
        from lingo.core.history import add_favorite
        add_favorite(
            entry.get("source", ""),
            entry.get("target", ""),
            entry.get("input", ""),
            entry.get("output", ""),
        )

    def _delete_entry(self, entry_id: int) -> None:
        from lingo.core.history import delete_history_entry
        delete_history_entry(entry_id)
        self._load_list()

    def _remove_favorite(self, entry_id: int) -> None:
        from lingo.core.history import remove_favorite
        remove_favorite(entry_id)
        self._load_list()

    def _clear_history(self) -> None:
        from lingo.core.history import clear_history
        clear_history()
        self._load_list()

    def _on_search(self, text: str) -> None:
        self._load_list()

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(f"""
            QWidget#history_page {{ background: {p["base"]}; }}
            QLabel#history_title {{
                font-size: 22px; font-weight: 600; color: {p["text"]};
            }}
            QFrame#history_card {{
                background: {p["card"]}; border-radius: 8px;
            }}
            QPushButton {{
                background: {p["btn_bg"]}; color: {p["text"]};
                padding: 4px 10px; border: none; border-radius: 4px;
                font-size: 12px;
            }}
            QPushButton:hover {{ background: {p["btn_hover"]}; }}
            QPushButton:checked {{ background: #2f6dd5; color: #fff; }}
            QLineEdit {{
                background: {p["input_bg"]}; color: {p["text"]};
                border: 1px solid {p["input_border"]}; border-radius: 4px;
                padding: 4px 8px; font-size: 13px;
            }}
            QLabel {{ color: {p["text"]}; }}
        """)
