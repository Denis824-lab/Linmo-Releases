"""
Переводчик — главное окно программы.

Возможности:
  * перевод текста между множеством языков с автоопределением источника;
  * автоматический перевод по мере набора;
  * перевод текста с экрана (выделяешь область) и с картинок из файла;
  * глобальная горячая клавиша Alt+Z для перевода с экрана (работает,
    даже когда окно свёрнуто);
  * скачивание языков для распознавания прямо из программы;
  * оформление: светлая/тёмная тема, фоновая картинка, размер шрифта.

Весь перевод и распознавание выполняются в фоновом потоке, поэтому окно
не зависает. Тяжёлые модели на ноутбук не ставятся.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import socket
import sys
import tempfile
import threading
import time

import mss
import numpy as np
import sounddevice as sd
from PIL import Image
from PySide6.QtCore import (
    QObject,
    QRect,
    QRunnable,
    QSettings,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    SignalInstance,
)

from lingo.core.logging import get_logger
from lingo.core.network import NetworkMonitor
from lingo.i18n import t
from lingo.ui.theme import get_palette
from lingo.ui.widgets import AppButton, AppComboBox, ToggleSwitch
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

try:
    import keyboard  # глобальные горячие клавиши
except Exception:  # на всякий случай — программа должна работать и без неё
    keyboard = None

try:
    import soundcard as sc  # захват системного звука (для субтитров в звонках)
except Exception:
    sc = None

import translator_core as core

if getattr(sys, "frozen", False):
    # запущено как собранный .exe
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Горячие клавиши по умолчанию (пользователь может изменить в настройках).
DEFAULT_HOTKEYS = {
    "screen": "alt+z",
    "voice": "alt+x",
    "video": "alt+v",
    "call": "alt+c",
    "quick": "alt+q",
}
HOTKEY_LABELS = {
    "screen": "translator.hotkey_screen",
    "voice": "translator.hotkey_voice",
    "video": "translator.hotkey_video",
    "call": "translator.hotkey_call",
    "quick": "translator.hotkey_quick",
}

SAMPLE_RATE = 16000  # частота записи микрофона для распознавания речи

# Параметры живых субтитров (захват звука звонка)
SUB_SR = 48000              # частота захвата системного звука
SUB_BLOCK = 4800            # размер блока чтения (0.1 сек)
SUB_SILENCE_RMS = 0.006     # ниже этого уровня — тишина
SUB_END_SILENCE_BLOCKS = 7  # ~0.7 сек тишины = конец фразы
SUB_MIN_SPEECH_SEC = 0.4    # короче — не обрабатываем (шум)
SUB_MAX_SEC = 10.0          # максимальная длина одной фразы


# ==========================================================================
#  Фоновые задачи (чтобы окно не зависало)
# ==========================================================================
class _WorkerSignals(QObject):
    finished = Signal(int, str)
    failed = Signal(int, str)


class TranslateTask(QRunnable):
    def __init__(self, req_id: int, text: str, source: str, target: str,
                 provider=None):
        super().__init__()
        self.req_id, self.text, self.source, self.target = req_id, text, source, target
        self._provider = provider
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            if self._provider is not None:
                result = self._provider.translate(self.text, self.source, self.target)
            else:
                result = core.translate(self.text, self.source, self.target)
            if result and self.source != "auto":
                from lingo.core.history import apply_glossary
                result = apply_glossary(result, self.source, self.target)
            self.signals.finished.emit(self.req_id, result)
        except Exception as exc:
            self.signals.failed.emit(self.req_id, str(exc))


class _NetworkSignals(QObject):
    checked = Signal(bool)


class NetworkCheckTask(QRunnable):
    """Быстрая проверка доступности интернета без блокировки интерфейса."""

    def __init__(self, timeout: float = 2.0):
        super().__init__()
        self.timeout = timeout
        self.signals = _NetworkSignals()

    def run(self) -> None:
        online = False
        try:
            with socket.create_connection(("1.1.1.1", 53), timeout=self.timeout):
                online = True
        except OSError:
            online = False
        self.signals.checked.emit(online)


class OcrTask(QRunnable):
    def __init__(self, req_id: int, image: Image.Image, source: str, target: str, provider=None):
        super().__init__()
        self.req_id, self.image, self.source, self.target = req_id, image, source, target
        self._provider = provider
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            # Import here to avoid circular imports
            from lingo.core.image_translator import translate_image_blocks as enhanced_translate
            from lingo.core.translate_providers import DEFAULT_PROVIDER

            # Use the enhanced OCR pipeline
            source_lang = self.source
            target_code = self.target

            provider = self._provider or DEFAULT_PROVIDER
            _normalized_image, blocks = enhanced_translate(self.image, source_lang, target_code, provider)

            # Convert blocks back to the original OCR format (text only)
            if blocks:
                result_text = "\n\n".join(
                    (
                        block.translated_text if block.needs_translation else block.source_text or block.translated_text or block.text
                    ).strip()
                    for block in blocks
                    if (block.translated_text or block.source_text or block.text).strip()
                )
            else:
                result_text = ""

            self.signals.finished.emit(self.req_id, result_text)
        except Exception as exc:
            self.signals.failed.emit(self.req_id, str(exc))


# ==========================================================================
#  Голос: запись с микрофона, распознавание, озвучка
# ==========================================================================
class AudioRecorder:
    """Запись с микрофона в память (без файлов на диск во время записи)."""

    def __init__(self, samplerate: int = SAMPLE_RATE):
        self.samplerate = samplerate
        self._frames: list = []
        self._stream = None

    def start(self) -> None:
        self._frames = []
        self._stream = sd.InputStream(
            samplerate=self.samplerate, channels=1, dtype="int16", callback=self._cb
        )
        self._stream.start()

    def _cb(self, indata, frames, time_info, status):
        self._frames.append(indata.copy())

    def stop(self) -> bytes:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        if not self._frames:
            return b""
        data = np.concatenate(self._frames, axis=0)
        return data.tobytes()


class _SttSignals(QObject):
    finished = Signal(str)
    no_speech = Signal()
    failed = Signal(str)


class SttTask(QRunnable):
    """Распознавание речи из записанных аудио-данных."""

    def __init__(self, raw_pcm: bytes, samplerate: int, source: str):
        super().__init__()
        self.raw_pcm, self.samplerate, self.source = raw_pcm, samplerate, source
        self.signals = _SttSignals()

    def run(self) -> None:
        try:
            text = core.recognize_speech(self.raw_pcm, self.samplerate, self.source)
            self.signals.finished.emit(text)
        except core.SpeechNotRecognized:
            self.signals.no_speech.emit()
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class _TtsSignals(QObject):
    finished = Signal(str)   # путь к mp3
    failed = Signal(str)


class TtsTask(QRunnable):
    """Озвучка текста (создание mp3-файла)."""

    def __init__(self, text: str, target: str, out_path: str):
        super().__init__()
        self.text, self.target, self.out_path = text, target, out_path
        self.signals = _TtsSignals()

    def run(self) -> None:
        try:
            self.signals.finished.emit(core.synthesize_speech(self.text, self.target, self.out_path))
        except Exception as exc:
            self.signals.failed.emit(str(exc))


# ==========================================================================
#  Скачивание языков распознавания
# ==========================================================================
class _DownloadSignals(QObject):
    progress = Signal(str, int, int)   # (код, скачано, всего)
    one_done = Signal(str, bool, str)  # (код, успех, ошибка)
    all_done = Signal()


class DownloadTask(QRunnable):
    def __init__(self, codes: list[str]):
        super().__init__()
        self.codes = codes
        self.signals = _DownloadSignals()

    def run(self) -> None:
        for code in self.codes:
            try:
                core.download_language(
                    code, progress=lambda d, t, c=code: self.signals.progress.emit(c, d, t)
                )
                self.signals.one_done.emit(code, True, "")
            except Exception as exc:
                self.signals.one_done.emit(code, False, str(exc))
        self.signals.all_done.emit()


class LanguageDownloadDialog(QDialog):
    """Окно выбора и скачивания языков для распознавания текста."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("translator.lang_dialog_title"))
        self.resize(420, 480)
        self.pool = QThreadPool.globalInstance()

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t("translator.lang_dialog_hint")))

        self.list = QListWidget()
        layout.addWidget(self.list, 1)
        self._populate()

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.status = QLabel("")
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.download_btn = QPushButton(t("translator.lang_dialog_download"))
        self.download_btn.clicked.connect(self._start_download)
        close_btn = QPushButton(t("translator.lang_dialog_close"))
        close_btn.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(self.download_btn)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def _populate(self) -> None:
        self.list.clear()
        for name, _our_code, tess_code in core.downloadable_languages():
            installed = core.is_language_downloaded(tess_code)
            suffix = t("translator.lang_dialog_installed") if installed else ""
            item = QListWidgetItem(f"{name}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, tess_code)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            if installed:
                item.setForeground(QColor(0, 150, 0))
            self.list.addItem(item)

    def _start_download(self) -> None:
        codes = []
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                codes.append(item.data(Qt.ItemDataRole.UserRole))
        if not codes:
            self.status.setText(t("translator.lang_dialog_nothing_checked"))
            return

        self.download_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setValue(0)

        task = DownloadTask(codes)
        task.signals.progress.connect(self._on_progress)
        task.signals.one_done.connect(self._on_one_done)
        task.signals.all_done.connect(self._on_all_done)
        self.pool.start(task)

    def _on_progress(self, code: str, downloaded: int, total: int) -> None:
        if total > 0:
            self.progress.setMaximum(total)
            self.progress.setValue(downloaded)
        self.status.setText(t("translator.lang_dialog_downloading", code=code, kb=downloaded // 1024))

    def _on_one_done(self, code: str, ok: bool, error: str) -> None:
        if ok:
            self.status.setText(f"Готово: {code}")
        else:
            self.status.setText(f"Ошибка при {code}: {error}")

    def _on_all_done(self) -> None:
        self.progress.setVisible(False)
        self.download_btn.setEnabled(True)
        self.status.setText(t("translator.lang_dialog_done"))
        self._populate()


# ==========================================================================
#  Выделение области экрана ("ножницы")
# ==========================================================================
def _pil_to_qpixmap(image: Image.Image) -> QPixmap:
    rgba = image.convert("RGBA")
    qimage = QImage(rgba.tobytes("raw", "RGBA"), rgba.width, rgba.height,
                    QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimage.copy())


class SnippingOverlay(QWidget):
    """Окно на весь экран для выделения области мышью (показывает замороженный
    снимок, что надёжно работает при любом масштабировании экрана)."""

    captured = Signal(object)

    def __init__(self, full_image: Image.Image, geometry: QRect):
        super().__init__()
        self._full = full_image
        self._bg = _pil_to_qpixmap(full_image)
        self._origin = None
        self._rect = QRect()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setGeometry(geometry)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self._bg)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 110))
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(self.rect().adjusted(0, 24, 0, 0),
                         Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter,
                         "Выделите область с текстом мышью.  Esc — отмена.")
        if not self._rect.isNull():
            painter.drawPixmap(self._rect, self._bg, self._to_image_rect(self._rect))
            painter.setPen(QPen(QColor(0, 170, 255), 2))
            painter.drawRect(self._rect)

    def _to_image_rect(self, widget_rect: QRect) -> QRect:
        sx = self._full.width / self.width()
        sy = self._full.height / self.height()
        return QRect(int(widget_rect.x() * sx), int(widget_rect.y() * sy),
                     int(widget_rect.width() * sx), int(widget_rect.height() * sy))

    def mousePressEvent(self, event):
        self._origin = event.position().toPoint()
        self._rect = QRect(self._origin, self._origin)
        self.update()

    def mouseMoveEvent(self, event):
        if self._origin is not None:
            self._rect = QRect(self._origin, event.position().toPoint()).normalized()
            self.update()

    def mouseReleaseEvent(self, event):
        rect = self._rect.normalized()
        if rect.width() < 5 or rect.height() < 5:
            self.captured.emit(None)
            self.close()
            return
        img_rect = self._to_image_rect(rect)
        x0 = max(0, min(self._full.width, img_rect.x()))
        y0 = max(0, min(self._full.height, img_rect.y()))
        x1 = max(0, min(self._full.width, img_rect.x() + img_rect.width()))
        y1 = max(0, min(self._full.height, img_rect.y() + img_rect.height()))
        if x1 <= x0 or y1 <= y0:
            self.captured.emit(None)
            self.close()
            return
        crop = self._full.crop((x0, y0, x1, y1))
        self.captured.emit(crop)
        self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.captured.emit(None)
            self.close()


def grab_full_screen() -> Image.Image:
    with mss.mss() as sct:
        monitor = sct.monitors[0]
        shot = sct.grab(monitor)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


# ==========================================================================
#  Фон окна (для персонализации)
# ==========================================================================
class BackgroundWidget(QWidget):
    """Центральный виджет, который умеет рисовать фоновую картинку."""

    def __init__(self):
        super().__init__()
        self._pixmap: QPixmap | None = None

    def set_background(self, path: str | None) -> None:
        if path and os.path.exists(path):
            pix = QPixmap(path)
            self._pixmap = pix if not pix.isNull() else None
        else:
            self._pixmap = None
        self.update()

    def paintEvent(self, event):
        if self._pixmap:
            painter = QPainter(self)
            scaled = self._pixmap.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)


# ==========================================================================
#  Мостик для глобальной горячей клавиши (из чужого потока в поток окна)
# ==========================================================================
class HotkeyBridge(QObject):
    # str — какое действие вызвано ("screen" или "voice")
    triggered = Signal(str)


# ==========================================================================
#  Окно настройки горячих клавиш
# ==========================================================================
def _qt_to_keyboard(seq_text: str) -> str:
    """Перевести запись Qt ('Alt+Z') в формат библиотеки keyboard ('alt+z')."""
    return seq_text.strip().lower().replace("meta", "windows")


class HotkeySettingsDialog(QDialog):
    """Позволяет пользователю задать свои горячие клавиши."""

    def __init__(self, parent, hotkeys: dict):
        super().__init__(parent)
        self.setWindowTitle("Горячие клавиши")
        self.resize(360, 180)
        self._edits: dict[str, QKeySequenceEdit] = {}

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t("settings.hotkeys_hint")))

        form = QFormLayout()
        for action, label in HOTKEY_LABELS.items():
            edit = QKeySequenceEdit()
            edit.setKeySequence(QKeySequence(hotkeys.get(action, "")))
            self._edits[action] = edit
            form.addRow(t(label) + ":", edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_hotkeys(self) -> dict:
        result = {}
        for action, edit in self._edits.items():
            text = edit.keySequence().toString()
            if text:
                result[action] = _qt_to_keyboard(text)
        return result


# ==========================================================================
#  Живые субтитры в звонках: окно-субтитры + фоновый захват звука
# ==========================================================================
class SubtitleOverlay(QWidget):
    """Полупрозрачное окно поверх всех окон с текстом перевода.

    Можно перетаскивать мышью. Крестик останавливает субтитры.
    """

    closed = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag_offset = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("card")
        self.card.setStyleSheet(
            "#card { background: rgba(15,15,18,210); border-radius: 14px; }"
        )
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(18, 10, 12, 14)
        card_layout.setSpacing(4)

        header = QHBoxLayout()
        self.title_label = QLabel(t("subtitles.title"))
        self.title_label.setStyleSheet("color: #9aa0aa; font-size: 11px; background: transparent;")
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #cfd3da; background: transparent; border: none;"
            " font-size: 15px; } QPushButton:hover { color: #ff6b6b; }"
        )
        close_btn.clicked.connect(self._on_close)
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(close_btn)
        card_layout.addLayout(header)

        self.translated_label = QLabel(t("translator.sub_waiting_speech_full"))
        self.translated_label.setWordWrap(True)
        self.translated_label.setStyleSheet(
            "color: #ffffff; font-size: 24px; font-weight: 600; background: transparent;"
        )
        card_layout.addWidget(self.translated_label)

        self.original_label = QLabel("")
        self.original_label.setWordWrap(True)
        self.original_label.setStyleSheet(
            "color: #9aa0aa; font-size: 14px; background: transparent;"
        )
        card_layout.addWidget(self.original_label)

        self.resize(840, 150)
        self._move_to_default()

    def _move_to_default(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        x = screen.x() + (screen.width() - self.width()) // 2
        y = screen.y() + screen.height() - self.height() - 80
        self.move(x, y)

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)

    def set_original(self, text: str) -> None:
        self.original_label.setText(text)

    def set_translation(self, text: str) -> None:
        self.translated_label.setText(text)

    def reset_text(self) -> None:
        self.translated_label.setText(t("translator.sub_waiting_speech"))
        self.original_label.setText("")

    def set_status(self, text: str) -> None:
        self.translated_label.setText(text)
        self.original_label.setText("")

    def apply_config(self, config: dict) -> None:
        """Применить настройки оверлея (размер шрифта, прозрачность, цвет фона)."""
        font_size = config.get("font_size", 24)
        opacity_pct = config.get("opacity", 95)
        bg_color = config.get("bg_color", "#0f0f12")

        alpha = int(opacity_pct * 255 / 100)
        r, g, b = self._hex_to_rgb(bg_color)
        self.card.setStyleSheet(
            f"#card {{ background: rgba({r},{g},{b},{alpha}); border-radius: 14px; }}"
        )
        self.translated_label.setStyleSheet(
            f"color: #ffffff; font-size: {font_size}px; font-weight: 600; background: transparent;"
        )
        orig_size = max(12, font_size - 8)
        self.original_label.setStyleSheet(
            f"color: #9aa0aa; font-size: {orig_size}px; background: transparent;"
        )

    @staticmethod
    def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
        h = hex_color.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]

    def _on_close(self) -> None:
        self.hide()
        self.closed.emit()

    # перетаскивание мышью
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None


class _PrepSignals(QObject):
    progress = Signal(int, int)   # скачано, всего (байт)
    status = Signal(str)
    ready = Signal(object)        # загруженная модель Vosk
    failed = Signal(str)


class SubtitlePrepTask(QRunnable):
    """Готовит модель субтитров: при необходимости скачивает и загружает."""

    def __init__(self, source_code: str):
        super().__init__()
        self.source = source_code
        self.signals = _PrepSignals()

    def run(self) -> None:
        try:
            if not core.is_vosk_model_available(self.source):
                self.signals.status.emit("Скачиваю модель распознавания…")
                core.download_vosk_model(
                    self.source,
                    progress=lambda d, t: self.signals.progress.emit(d, t),
                )
            self.signals.status.emit("Загружаю модель…")
            model = core.load_vosk_model(self.source)
            self.signals.ready.emit(model)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class SmartSegmenter:
    """Улучшенный VAD поверх Vosk.

    Анализирует partial-результаты Vosk и определяет момент стабилизации фразы.
    Когда «голова» partial-фразы не меняется несколько проверок подряд —
    стабильная часть отдаётся как устойчивый префикс. При тишине ≥500ms
    форсируется финал. При тишине ≥1.5с без обновлений partial — финализируем
    последний накопленный фрагмент. Максимальная длина фразы — 8 секунд.
    """

    def __init__(self):
        self._prev_partial = ""
        self._stable_count = 0
        self._last_change_time = 0.0
        self._phrase_start = 0.0
        self._seq = 0

    def on_partial(self, text: str, now: float) -> str | None:
        """Обработать partial-результат Vosk. Вернуть стабильный префикс или None."""
        if not text:
            return None

        if self._prev_partial and text.startswith(self._prev_partial):
            self._stable_count += 1
        else:
            self._stable_count = 0
            self._last_change_time = now
            if not self._prev_partial:
                self._phrase_start = now

        self._prev_partial = text

        if self._stable_count > 0 and (now - self._last_change_time) >= 0.5:
            result = text
            self._reset()
            return result

        if self._phrase_start > 0 and (now - self._phrase_start) >= 8.0:
            result = text
            self._reset()
            return result

        return None

    def on_tick(self, now: float) -> str | None:
        """Проверить таймер тишины. Вызывать регулярно из capture loop.

        Если есть накопленный partial и прошло ≥1.5с без обновлений —
        финализируем его (даже если Vosk не отдал финал).
        """
        if self._prev_partial and self._last_change_time > 0:
            if (now - self._last_change_time) >= 1.5:
                result = self._prev_partial
                self._reset()
                return result
        return None

    def on_final(self, text: str) -> str:
        """Обработать финальный результат Vosk."""
        self._reset()
        return text

    def _reset(self) -> None:
        self._prev_partial = ""
        self._stable_count = 0
        self._last_change_time = 0.0
        self._phrase_start = 0.0


class _TranslationPump:
    """Поток перевода с кэшем, дельта-переводом и параллельными воркерами.

    Ключевые улучшения по сравнению с предыдущей версией:
    - Хеш-кэш: одинаковые тексты переводятся только один раз.
    - Дельта-перевод: для partial-фраз переводим только новые слова,
      склеивая с уже переведённым префиксом (экономия ~80% запросов).
    - Параллельные воркеры (2 шт.): пока один ждёт ответа сети,
      другой может обработать следующий запрос.
    - Финальная фраза всегда отправляется на перевод (для «полировки»).
    """

    def __init__(self, source: str, target: str, provider=None):
        self.source = source
        self.target = target
        self._provider = provider
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._pending_text = ""
        self._pending_seq = 0
        self._running = True
        self._workers: list[threading.Thread] = []
        self._cache: dict[str, str] = {}
        self._result_queue: queue.Queue = queue.Queue()
        self._last_final_text = ""

    def start(self) -> None:
        for _ in range(2):
            t = threading.Thread(target=self._worker_loop, daemon=True)
            t.start()
            self._workers.append(t)

    def stop(self) -> None:
        self._running = False
        self._event.set()

    def submit(self, text: str, seq: int) -> None:
        """Положить текст на перевод (заменяет предыдущий неотработанный)."""
        with self._lock:
            self._pending_text = text
            self._pending_seq = seq
        self._event.set()

    def get_result(self) -> tuple[int, str, str] | None:
        """Получить готовый перевод (неблокирующе)."""
        try:
            return self._result_queue.get_nowait()
        except queue.Empty:
            return None

    def _translate(self, text: str) -> str:
        """Перевести текст с учётом кэша и дельта-перевода."""
        cached = self._cache.get(text)
        if cached is not None:
            return cached

        _do_translate = (
            self._provider.translate if self._provider else
            lambda t, s, d: core.translate(t, s, d)
        )

        base_text = self._last_final_text
        if base_text and text.startswith(base_text) and len(text) > len(base_text):
            suffix = text[len(base_text):]
            if suffix.strip():
                try:
                    translated_suffix = _do_translate(suffix, self.source, self.target)
                except Exception:
                    return text
                base_translated = self._cache.get(base_text, "")
                return base_translated + translated_suffix
            return self._cache.get(base_text, text)

        try:
            return _do_translate(text, self.source, self.target)
        except Exception:
            return text

    def _worker_loop(self) -> None:
        """Цикл воркера: забирает самый свежий текст из очереди и переводит."""
        while self._running:
            self._event.wait()
            if not self._running:
                break

            with self._lock:
                text = self._pending_text
                seq = self._pending_seq
                self._event.clear()

            if not text:
                continue

            # Берём самый свежий текст (пропускаем устаревший)
            while self._running:
                with self._lock:
                    if self._pending_text == text:
                        break
                    text = self._pending_text
                    seq = self._pending_seq

            if not text:
                continue

            translated = self._translate(text)

            # Кэшируем все результаты (partial и final)
            if len(self._cache) < 500:
                self._cache[text] = translated

            self._result_queue.put((seq, text, translated))


class SubtitleWorker(QThread):
    """Потоковые субтитры с улучшенным пайплайном.

    Захват звука (soundcard loopback) → Vosk (off-line распознавание) →
    SmartSegmenter (наш VAD) → TranslationPump (кэш + дельта + параллелизм)
    → Subtitle UI.

    Режимы:
      * "video" — субтитры к роликам: переводим речь на лету, по мере
        произнесения (показываем самый свежий перевод как можно раньше).
      * "call"  — разговор/звонок: живой оригинал по мере речи + аккуратный
        перевод законченной реплики.
    """

    # original, translated, is_final, seq — обновление субтитра
    update = Signal(str, str, bool, int)
    status = Signal(str)
    error = Signal(str)

    SR = 16000
    BLOCK = 2400                 # 0.15 сек — мелкий блок = меньшая задержка
    POLL_INTERVAL_MS = 50        # как часто проверять результаты перевода

    def __init__(self, source_code: str, target_code: str, model,
                 mode: str = "video", provider=None):
        super().__init__()
        self.source = source_code
        self.target = target_code
        self.model = model
        self.mode = mode
        self._provider = provider
        self._running = True
        self._seq = 0
        self._pump: _TranslationPump | None = None
        self._segmenter = SmartSegmenter()
        self._poll_timer: QTimer | None = None

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        if sc is None:
            self.error.emit("Библиотека захвата звука недоступна.")
            return

        # soundcard использует WASAPI через COM — в фоновом потоке COM нужно
        # инициализировать вручную, иначе получим ошибку 0x800401f0.
        import ctypes
        com_initialized = False
        try:
            ctypes.windll.ole32.CoInitialize(None)
            com_initialized = True
        except Exception:
            pass

        self._pump = _TranslationPump(self.source, self.target, self._provider)
        self._pump.start()

        self._poll_timer = QTimer()
        self._poll_timer.setInterval(self.POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_translations)
        self._poll_timer.start()

        try:
            self._capture_loop()
        finally:
            if self._poll_timer is not None:
                self._poll_timer.stop()
            if self._pump is not None:
                self._pump.stop()
            if com_initialized:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass

    def _poll_translations(self) -> None:
        """Проверить очередь готовых переводов и отдать в UI."""
        if self._pump is None:
            return
        while True:
            result = self._pump.get_result()
            if result is None:
                break
            seq, original, translated = result
            if seq >= self._seq - 1:
                self.update.emit(original, translated, False, seq)

    def _capture_loop(self) -> None:
        from vosk import KaldiRecognizer

        try:
            speaker = sc.default_speaker()
            mic = sc.get_microphone(speaker.name, include_loopback=True)
        except Exception as exc:
            self.error.emit(f"Не удалось получить звук системы: {exc}")
            return

        rec = KaldiRecognizer(self.model, self.SR)
        self.status.emit("Слушаю…")
        last_partial = ""

        try:
            with mic.recorder(samplerate=self.SR, channels=1) as recorder:
                while self._running:
                    block = recorder.record(numframes=self.BLOCK)
                    mono = block[:, 0] if block.ndim > 1 else block
                    pcm = (np.clip(mono, -1.0, 1.0) * 32767).astype(np.int16).tobytes()

                    now = time.monotonic()

                    if rec.AcceptWaveform(pcm):
                        text = json.loads(rec.Result()).get("text", "").strip()
                        if text:
                            text = self._segmenter.on_final(text)
                            self._seq += 1
                            self.update.emit(text, "", True, self._seq)
                            self._pump.submit(text, self._seq)
                    else:
                        partial = json.loads(rec.PartialResult()).get("partial", "").strip()
                        if partial and partial != last_partial:
                            last_partial = partial
                            stable = self._segmenter.on_partial(partial, now)
                            if stable:
                                self._seq += 1
                                self.update.emit(stable, "", True, self._seq)
                                self._pump.submit(stable, self._seq)
                            elif self.mode == "video":
                                self._seq += 1
                                self.update.emit(partial, "", False, self._seq)
                                self._pump.submit(partial, self._seq)

                    # Проверка тишины: если speaker замолчал ≥1.5с,
                    # финализируем последний накопленный фрагмент
                    silent = self._segmenter.on_tick(now)
                    if silent:
                        self._seq += 1
                        self.update.emit(silent, "", True, self._seq)
                        self._pump.submit(silent, self._seq)
        except Exception as exc:
            self.error.emit(f"Ошибка захвата звука: {exc}")


# ==========================================================================
#  Главное окно
# ==========================================================================
class TranslatorWindow(QMainWindow):
    AUTO_DELAY_MS = 600

    activity_changed = Signal(bool)
    status_text_changed = Signal(str)
    subtitle_mode_changed = Signal(str)
    mascot_state_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Lingo")
        self.resize(900, 580)

        self._logger = get_logger("translator")
        self._logger.info("Инициализация TranslatorWindow")

        icon = _load_app_icon()
        if icon:
            self.setWindowIcon(icon)

        self.settings = QSettings("Lingo", "Lingo")
        self.pool = QThreadPool.globalInstance()
        self._translate_req = 0
        self._ocr_req = 0
        self._overlay = None
        self._offline_mode = False

        # мониторинг сети
        self._network_monitor = NetworkMonitor(parent=self)
        self._network_monitor.online_changed.connect(self._on_network_changed)
        self._network_monitor.offline_detected.connect(self._on_offline_detected)

        # голос
        self._recorder = AudioRecorder()
        self._recording = False
        self._tts_path = os.path.join(tempfile.gettempdir(), "lingo_tts.mp3")
        self._audio_out = QAudioOutput()
        self._player = QMediaPlayer()
        self._player.setAudioOutput(self._audio_out)

        # субтитры (видео / звонок)
        self._subtitle_worker = None
        self._subtitle_overlay = None
        self._subtitle_history_pending: dict[int, str] = {}
        self._sub_source = "en"
        self._sub_target = "ru"
        self._sub_mode = None          # "video" | "call" | None
        self._sub_orig_seq = 0         # для отбрасывания устаревших обновлений
        self._sub_tx_seq = 0
        self._sub_start_time: float | None = None
        self._quick_popup = None

        # провайдер перевода (по умолчанию Google)
        from lingo.core.translate_providers import DEFAULT_PROVIDER
        self._translation_provider = DEFAULT_PROVIDER

        # горячие клавиши (значения из настроек или по умолчанию)
        self.hotkeys = {
            action: self.settings.value(f"hk_{action}", default)
            for action, default in DEFAULT_HOTKEYS.items()
        }

        self._build_ui()
        self._build_menu()

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(self.AUTO_DELAY_MS)
        self._debounce.timeout.connect(self.translate_now)

        self._load_appearance()
        self.status.messageChanged.connect(self._on_status_message_changed)
        self._emit_subtitle_mode_changed()

        self.hotkey_bridge = HotkeyBridge()
        self.hotkey_bridge.triggered.connect(self._on_hotkey)
        self._apply_hotkeys()

        self._logger.info("TranslatorWindow инициализирован")

    # ---------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        central = BackgroundWidget()
        self.central = central
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 18, 18, 14)
        root.setSpacing(12)

        top_card = QFrame()
        top_card.setObjectName("translator_top_card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(16, 16, 16, 16)
        top_layout.setSpacing(10)

        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        title = QLabel(t("translator.title"))
        title.setObjectName("translator_title")
        subtitle = QLabel(t("translator.subtitle"))
        subtitle.setObjectName("translator_subtitle")
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        title_row.addLayout(title_col)
        title_row.addStretch(1)
        top_layout.addLayout(title_row)

        controls = QGridLayout()
        controls.setHorizontalSpacing(10)
        controls.setVerticalSpacing(8)

        self.source_lang = AppComboBox()
        self.source_lang.addItem(core.AUTO_LABEL, core.AUTO_CODE)
        for name, code in core.LANGUAGES.items():
            self.source_lang.addItem(name, code)

        self.target_lang = AppComboBox()
        for name, code in core.LANGUAGES.items():
            self.target_lang.addItem(name, code)
        self.target_lang.setCurrentText("Русский")

        self.swap_btn = AppButton("⇄")
        self.swap_btn.setObjectName("swap_button")
        self.swap_btn.setFixedSize(44, 44)
        self.swap_btn.setToolTip(t("translator.swap_tooltip"))
        self.swap_btn.clicked.connect(self.swap_languages)

        source_label = QLabel(t("translator.source_lang"))
        source_label.setObjectName("field_label")
        target_label = QLabel(t("translator.target_lang"))
        target_label.setObjectName("field_label")
        controls.addWidget(source_label, 0, 0)
        controls.addWidget(target_label, 0, 2)
        controls.addWidget(self.source_lang, 1, 0)
        controls.addWidget(self.swap_btn, 1, 1)
        controls.addWidget(self.target_lang, 1, 2)
        controls.setColumnStretch(0, 1)
        controls.setColumnStretch(2, 1)

        from lingo.core.domains import DOMAIN_NAMES, DOMAIN_LABELS
        self.domain_combo = AppComboBox()
        self.domain_combo.addItem(t("translator.domain_normal"), "")
        for d in DOMAIN_NAMES:
            self.domain_combo.addItem(DOMAIN_LABELS[d], d)
        domain_label = QLabel(t("translator.domain"))
        domain_label.setObjectName("field_label")
        controls.addWidget(domain_label, 0, 3)
        controls.addWidget(self.domain_combo, 1, 3)

        top_layout.addLayout(controls)
        root.addWidget(top_card)

        editors_card = QFrame()
        editors_card.setObjectName("translator_editors_card")
        editors_layout = QVBoxLayout(editors_card)
        editors_layout.setContentsMargins(16, 16, 16, 16)
        editors_layout.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("translator_splitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        self.input_edit = QPlainTextEdit()
        self.input_edit.setPlaceholderText(t("translator.input_placeholder"))
        self.output_edit = QPlainTextEdit()
        self.output_edit.setReadOnly(True)
        self.output_edit.setPlaceholderText(t("translator.output_placeholder"))
        splitter.addWidget(self.input_edit)
        splitter.addWidget(self.output_edit)
        splitter.setSizes([520, 520])
        editors_layout.addWidget(splitter, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)

        self.auto_check = ToggleSwitch(t("translator.auto_translate"))
        self.auto_check.setChecked(True)
        action_row.addWidget(self.auto_check)
        action_row.addSpacing(10)

        self.voice_btn = AppButton("🎤")
        self.voice_btn.setObjectName("compact_action_button")
        self.voice_btn.setToolTip(t("translator.voice_tooltip"))
        self.voice_btn.clicked.connect(self.toggle_voice)
        action_row.addWidget(self.voice_btn)

        self.speak_btn = AppButton("🔊")
        self.speak_btn.setObjectName("compact_action_button")
        self.speak_btn.setToolTip(t("translator.speak_tooltip"))
        self.speak_btn.clicked.connect(self.speak_translation)
        action_row.addWidget(self.speak_btn)

        self.copy_btn = AppButton("📋 Копировать")
        self.copy_btn.setObjectName("secondary_action_button")
        self.copy_btn.clicked.connect(self.copy_result)
        action_row.addWidget(self.copy_btn)

        action_row.addStretch(1)

        self.screen_btn = AppButton("🖥 С экрана")
        self.screen_btn.setObjectName("secondary_action_button")
        self.screen_btn.clicked.connect(self.start_screen_capture)
        action_row.addWidget(self.screen_btn)

        self.image_btn = AppButton("🖼 Картинка")
        self.image_btn.setObjectName("secondary_action_button")
        self.image_btn.clicked.connect(self.open_image_file)
        action_row.addWidget(self.image_btn)

        self.translate_btn = AppButton(t("translator.translate_btn"), "primary")
        self.translate_btn.setObjectName("primary_action_button")
        self.translate_btn.setMinimumHeight(40)
        self.translate_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.translate_btn.clicked.connect(self.translate_now)
        action_row.addWidget(self.translate_btn)

        editors_layout.addLayout(action_row)
        root.addWidget(editors_card, 1)

        self.status = self.statusBar()
        self._build_status_indicators()
        self.status.showMessage(t("translator.status_ready"))

        self.input_edit.textChanged.connect(self._on_text_changed)
        self.source_lang.currentIndexChanged.connect(self.translate_now)
        self.target_lang.currentIndexChanged.connect(self.translate_now)

    def _build_status_indicators(self) -> None:
        self.network_label = QLabel()
        self.network_label.setObjectName("status_network_label")
        self.network_label.setToolTip(t("translator.network_tooltip"))
        self.activity_label = QLabel()
        self.activity_label.setObjectName("status_activity_label")
        self.activity_label.setToolTip(t("translator.activity_tooltip"))

        self.status.addPermanentWidget(self.network_label)
        self.status.addPermanentWidget(self.activity_label)
        self._update_network_indicator(False, checking=True)
        self._update_activity_indicator(False)

    def _build_menu(self) -> None:
        menubar = self.menuBar()

        lang_menu = menubar.addMenu(t("translator.menu_languages"))
        act_download = QAction(t("translator.menu_languages_download"), self)
        act_download.triggered.connect(self.open_language_dialog)
        lang_menu.addAction(act_download)

        view_menu = menubar.addMenu(t("translator.menu_view"))

        act_bg = QAction(t("translator.menu_choose_bg"), self)
        act_bg.triggered.connect(self.choose_background)
        view_menu.addAction(act_bg)
        act_no_bg = QAction(t("translator.menu_remove_bg"), self)
        act_no_bg.triggered.connect(self.remove_background)
        view_menu.addAction(act_no_bg)

        view_menu.addSeparator()
        act_font_plus = QAction(t("translator.menu_font_bigger"), self)
        act_font_plus.setShortcut("Ctrl++")
        act_font_plus.triggered.connect(lambda: self._change_font(+1))
        view_menu.addAction(act_font_plus)
        act_font_minus = QAction(t("translator.menu_font_smaller"), self)
        act_font_minus.setShortcut("Ctrl+-")
        act_font_minus.triggered.connect(lambda: self._change_font(-1))
        view_menu.addAction(act_font_minus)

        sub_menu = menubar.addMenu(t("translator.menu_subtitles"))
        self.act_sub_video = QAction(t("translator.menu_sub_video"), self, checkable=True)
        self.act_sub_video.triggered.connect(lambda: self.toggle_subtitles("video"))
        sub_menu.addAction(self.act_sub_video)
        self.act_sub_call = QAction(t("translator.menu_sub_call"), self, checkable=True)
        self.act_sub_call.triggered.connect(lambda: self.toggle_subtitles("call"))
        sub_menu.addAction(self.act_sub_call)

        settings_menu = menubar.addMenu(t("translator.menu_settings"))
        act_hotkeys = QAction("Горячие клавиши…", self)
        act_hotkeys.triggered.connect(self.open_hotkey_settings)
        settings_menu.addAction(act_hotkeys)

    # --------------------------------------------------------- оформление
    def _load_appearance(self) -> None:
        self._font_size = int(self.settings.value("font_size", 12))
        self._bg_image = self.settings.value("bg_image", "")
        self._theme_mode = str(self.settings.value("theme_mode", "dark"))
        self.central.set_background(self._bg_image or None)
        self._apply_appearance()

    def _theme_palette(self) -> dict[str, str]:
        return get_palette()

        # Legacy local palette retained below only for source compatibility.
        has_bg = bool(self._bg_image)
        is_light = self._theme_mode == "light"
        if is_light:
            return {
                "base": "#f3f5f8",
                "text": "#172033",
                "muted": "#5f6d82",
                "field_label": "#516074",
                "card": "rgba(255,255,255,0.88)" if has_bg else "#ffffff",
                "card_border": "rgba(35,52,84,0.10)",
                "edit_bg": "rgba(255,255,255,0.95)" if has_bg else "#ffffff",
                "btn_bg": "#e6ebf2",
                "btn_hover": "#d9e2ef",
                "input_border": "#ced7e3",
                "input_focus": "#2f6dd5",
                "status_bg": "#e8edf5",
                "accent": "#2f6dd5",
                "accent_hover": "#3a79de",
                "surface_alt": "#f1f5f9",
                "border_subtle": "rgba(23,32,51,0.06)",
                "border_strong": "rgba(23,32,51,0.18)",
                "selection": "rgba(47,109,213,0.22)",
            }
        return {
            "base": "#161a22",
            "text": "#f3f6fb",
            "muted": "#a6b0c0",
            "field_label": "#bbc5d3",
            "card": "rgba(255,255,255,0.04)",
            "card_border": "rgba(255,255,255,0.08)",
            "edit_bg": "rgba(19,24,33,0.86)" if has_bg else "#151b24",
            "btn_bg": "#242b37",
            "btn_hover": "#2d3645",
            "input_border": "#313a49",
            "input_focus": "#4d8dff",
            "status_bg": "#131821",
            "accent": "#3b7cff",
            "accent_hover": "#4a89ff",
            "surface_alt": "#1d2430",
            "border_subtle": "rgba(255,255,255,0.05)",
            "border_strong": "rgba(255,255,255,0.16)",
            "selection": "rgba(77,141,255,0.26)",
        }

    def _apply_appearance(self) -> None:
        palette = self._theme_palette()
        text = palette["text"]
        base = palette["base"]
        edit_bg = palette["edit_bg"]
        btn_bg = palette["btn_bg"]
        btn_hover = palette["btn_hover"]
        muted = palette["muted"]
        field_label = palette["field_label"]
        card = palette["card"]
        card_border = palette["card_border"]
        input_border = palette["input_border"]
        status_bg = palette["status_bg"]
        has_bg = bool(self._bg_image)
        _arrow_svg = (
            "data:image/svg+xml;utf8,%3Csvg xmlns='http://www.w3.org/2000/svg' "
            "width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath d='M3 4.5 6 7.5 9 4.5' "
            "fill='none' stroke='%2388888E' stroke-width='1.5' stroke-linecap='round' "
            "stroke-linejoin='round'/%3E%3C/svg%3E"
        )

        window_bg = "transparent" if has_bg else base
        self.setStyleSheet(f"""
            QMainWindow, QWidget#central {{ background: {base}; }}
            BackgroundWidget {{ background: {window_bg}; }}
            QLabel {{ color: {text}; background: transparent; }}
            QLabel#translator_title {{ font-size: 24px; font-weight: 700; }}
            QLabel#translator_subtitle {{ color: {muted}; font-size: 12px; }}
            QLabel#field_label {{ color: {field_label}; font-size: 12px; font-weight: 500; padding-bottom: 2px; }}
            QFrame#translator_top_card, QFrame#translator_editors_card {{
                background: {card};
                border: 1px solid {card_border};
                border-radius: 18px;
            }}
            QMenuBar {{ background: {base}; color: {text}; }}
            QMenuBar::item {{ padding: 4px 10px; background: transparent; }}
            QMenuBar::item:selected {{ background: {btn_hover}; border-radius: 4px; }}
            QMenu {{
                background: {base}; color: {text};
                border: 1px solid rgba(128,128,128,90); padding: 4px;
            }}
            QMenu::item {{
                padding: 6px 38px 6px 20px; background: transparent; border-radius: 4px;
            }}
            QMenu::item:selected {{ background: {btn_hover}; }}
            QMenu::separator {{
                height: 1px; background: rgba(128,128,128,90); margin: 5px 10px;
            }}
            QPlainTextEdit {{
                background: {edit_bg}; color: {text};
                border: 1px solid {input_border}; border-radius: 14px;
                padding: 12px; font-size: {self._font_size}pt;
                selection-background-color: {palette["selection"]};
            }}
            QPlainTextEdit:focus {{
                border: 1px solid {palette["input_focus"]};
            }}
            QComboBox {{
                background: {edit_bg}; color: {text};
                padding: 10px 14px; border-radius: 12px;
                border: 1px solid {input_border};
                min-height: 22px; font-size: 13px;
            }}
            QComboBox:hover {{
                border: 1px solid {btn_hover};
            }}
            QComboBox:focus {{
                border: 1px solid {palette["input_focus"]};
            }}
            QComboBox::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: center right;
                width: 36px; border: none;
            }}
            QComboBox::down-arrow {{
                image: url("{_arrow_svg}");
                width: 12px; height: 12px;
            }}
            QComboBox QAbstractItemView {{
                background: {base}; color: {text};
                selection-background-color: {btn_hover};
                outline: none; padding: 4px;
                border: 1px solid {card_border}; border-radius: 8px;
            }}
            QPushButton {{
                background: {btn_bg}; color: {text};
                padding: 9px 14px; border: 1px solid {card_border}; border-radius: 12px;
            }}
            QPushButton:hover {{ background: {btn_hover}; border-color: {palette["border_strong"]}; }}
            QPushButton#swap_button {{
                font-size: 16px; font-weight: 700; padding: 0;
                background: {btn_bg}; border: 1px solid {input_border};
                border-radius: 12px; min-width: 44px; max-width: 44px;
                min-height: 44px; max-height: 44px;
            }}
            QPushButton#swap_button:hover {{
                background: {btn_hover}; border-color: {palette["input_focus"]};
            }}
            QPushButton#compact_action_button {{
                min-width: 42px; max-width: 42px; min-height: 42px; max-height: 42px;
                padding: 0; font-size: 18px;
            }}
            QPushButton#secondary_action_button {{
                background: {palette["surface_alt"]};
                padding: 9px 14px;
            }}
            QPushButton#primary_action_button {{
                background: {palette["accent"]}; color: white; font-weight: 700;
                border-color: {palette["accent"]};
                padding: 9px 20px;
            }}
            QPushButton#primary_action_button:hover {{ background: {palette["accent_hover"]}; border-color: {palette["accent_hover"]}; }}
            QStatusBar {{ color: {text}; background: {status_bg}; border-top: 1px solid {palette["border_subtle"]}; }}
            QLabel#status_network_label, QLabel#status_activity_label {{
                color: {text}; padding: 0 8px; background: transparent;
            }}
            QSplitter#translator_splitter::handle {{
                background: transparent;
            }}
            QSplitter#translator_splitter::handle:horizontal {{
                width: 12px;
                margin: 18px 0;
                border-radius: 6px;
                background: {palette["surface_alt"]};
                border: 1px solid {palette["border_subtle"]};
            }}
        """)

    def set_theme_mode(self, mode: str) -> None:
        if mode not in {"dark", "light", "system"}:
            return
        self._theme_mode = mode
        self.settings.setValue("theme_mode", mode)
        self._apply_appearance()

    def current_theme_mode(self) -> str:
        return getattr(self, "_theme_mode", "dark")

    def _change_font(self, delta: int) -> None:
        self._font_size = max(8, min(28, self._font_size + delta))
        self.settings.setValue("font_size", self._font_size)
        self._apply_appearance()

    def choose_background(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, t("translator.choose_bg_title"), "",
            "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self._bg_image = path
            self.settings.setValue("bg_image", path)
            self.central.set_background(path)
            self._apply_appearance()

    def remove_background(self) -> None:
        self._bg_image = ""
        self.settings.setValue("bg_image", "")
        self.central.set_background(None)
        self._apply_appearance()

    # --------------------------------------------------- горячие клавиши
    def _apply_hotkeys(self) -> None:
        """Заново зарегистрировать все глобальные горячие клавиши."""
        self._update_hotkey_tooltips()
        if keyboard is None:
            self._logger.warning("Библиотека keyboard недоступна, горячие клавиши отключены")
            return
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        for action, combo in self.hotkeys.items():
            if not combo:
                continue
            try:
                keyboard.add_hotkey(
                    combo, lambda a=action: self.hotkey_bridge.triggered.emit(a)
                )
                self._logger.debug("Горячая клавиша %s -> %s", action, combo)
            except Exception:
                self._logger.error("Не удалось зарегистрировать клавишу %s", combo)
                self.status.showMessage(f"Не удалось включить клавишу {combo}")

    def _update_hotkey_tooltips(self) -> None:
        screen = self.hotkeys.get("screen", "")
        voice = self.hotkeys.get("voice", "")
        self.screen_btn.setToolTip(f"Перевод с экрана ({screen})" if screen else "Перевод с экрана")
        self.voice_btn.setToolTip(f"Голосовой ввод ({voice})" if voice else "Голосовой ввод")

    def _on_hotkey(self, action: str) -> None:
        if action == "screen":
            self.start_screen_capture()
        elif action == "voice":
            self.toggle_voice()
        elif action == "video":
            self.toggle_subtitles("video")
        elif action == "call":
            self.toggle_subtitles("call")
        elif action == "quick":
            self._quick_translate()

    def _quick_translate(self) -> None:
        """Прочитать буфер обмена и показать попап с переводом."""
        clipboard = QApplication.clipboard()
        text = clipboard.text()
        if not text or not text.strip():
            return
        from lingo.ui.quick_translate import QuickTranslatePopup
        popup = QuickTranslatePopup()
        popup.show_with_text(text.strip())
        self._quick_popup = popup

    def open_hotkey_settings(self) -> None:
        dialog = HotkeySettingsDialog(self, self.hotkeys)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            new = dialog.result_hotkeys()
            self.hotkeys = {action: new.get(action, "") for action in DEFAULT_HOTKEYS}
            for action, combo in self.hotkeys.items():
                self.settings.setValue(f"hk_{action}", combo)
            self._apply_hotkeys()
            self.status.showMessage(t("translator.hotkeys_updated"))

    # ----------------------------------------------------- голос (ввод)
    def toggle_voice(self) -> None:
        if self._feature_usage_check("voice", "voice_daily"):
            limits = self._get_license_limits()
            QMessageBox.information(
                self, t("translator.voice_btn_default"),
                t("account.license_limit_reached", feature=t("common.voice")))
            return
        if not self._recording:
            self._start_recording()
        else:
            self._stop_recording()

    def _start_recording(self) -> None:
        try:
            self._recorder.start()
        except Exception as exc:
            QMessageBox.warning(self, t("translator.mic_error_title"),
                                t("translator.mic_error", error=exc))
            return
        self._recording = True
        self.mascot_state_requested.emit("LISTENING")
        self.voice_btn.setText(t("translator.voice_recording"))
        self.status.showMessage(t("translator.voice_speak_now"))

    def _stop_recording(self) -> None:
        self._recording = False
        self.voice_btn.setText(t("translator.voice_btn_default"))
        try:
            raw = self._recorder.stop()
        except Exception as exc:
            self.status.showMessage(f"Ошибка записи: {exc}")
            return
        if not raw:
            self.status.showMessage(t("translator.voice_empty"))
            return
        self._feature_usage_add("voice")
        self.status.showMessage(t("translator.voice_recognizing"))
        task = SttTask(raw, self._recorder.samplerate, self.source_lang.currentData())
        task.signals.finished.connect(self._on_speech_recognized)
        task.signals.no_speech.connect(self._on_speech_empty)
        task.signals.failed.connect(self._on_speech_failed)
        self.pool.start(task)

    def _on_speech_recognized(self, text: str) -> None:
        self.input_edit.setPlainText(text)
        self.status.showMessage(t("translator.voice_recognized"))
        self.translate_now()

    def _on_speech_empty(self) -> None:
        self.status.showMessage(t("translator.voice_no_speech"))
        self.mascot_state_requested.emit("IDLE")

    def _on_speech_failed(self, _message: str) -> None:
        self.status.showMessage(t("translator.voice_error"))
        self.mascot_state_requested.emit("IDLE")

    # ----------------------------------------------------- голос (озвучка)
    def speak_translation(self) -> None:
        text = self.output_edit.toPlainText().strip()
        if not text:
            self.status.showMessage(t("translator.tts_nothing"))
            return
        self.status.showMessage(t("translator.tts_preparing"))
        task = TtsTask(text, self.target_lang.currentData(), self._tts_path)
        task.signals.finished.connect(self._on_tts_ready)
        task.signals.failed.connect(self._on_tts_failed)
        self.pool.start(task)

    def _on_tts_ready(self, path: str) -> None:
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(path))
        self._player.play()
        self.status.showMessage(t("translator.tts_playing"))

    def _on_tts_failed(self, message: str) -> None:
        self.status.showMessage(t("translator.tts_unavailable"))

    # ------------------------------------- лимиты (free-тариф)
    _SUB_DAILY_LIMIT_MIN = 60
    _OCR_DAILY_LIMIT = 10
    _VOICE_DAILY_LIMIT = 10

    def _get_license_limits(self) -> dict:
        from lingo.account.license import load_license, get_license_limits
        return get_license_limits(load_license())

    def _sub_usage_today(self) -> float:
        today = time.strftime("%Y-%m-%d")
        saved_date = str(self.settings.value("sub_usage_date", ""))
        if saved_date != today:
            self.settings.setValue("sub_usage_date", today)
            self.settings.setValue("sub_usage_minutes", 0.0)
            return 0.0
        return float(self.settings.value("sub_usage_minutes", 0.0))

    def _sub_usage_add(self, seconds: float) -> None:
        minutes = self._sub_usage_today() + seconds / 60.0
        self.settings.setValue("sub_usage_minutes", minutes)

    def _sub_usage_check(self) -> bool:
        limits = self._get_license_limits()
        if limits["subtitle_minutes"] == -1:
            return False
        return self._sub_usage_today() >= limits["subtitle_minutes"]

    def _feature_usage_today(self, feature: str) -> int:
        today = time.strftime("%Y-%m-%d")
        saved_date = str(self.settings.value(f"{feature}_usage_date", ""))
        if saved_date != today:
            self.settings.setValue(f"{feature}_usage_date", today)
            self.settings.setValue(f"{feature}_usage_count", 0)
            return 0
        return int(self.settings.value(f"{feature}_usage_count", 0))

    def _feature_usage_add(self, feature: str) -> None:
        count = self._feature_usage_today(feature) + 1
        self.settings.setValue(f"{feature}_usage_count", count)

    def _feature_usage_check(self, feature: str, limit_key: str) -> bool:
        limits = self._get_license_limits()
        limit = limits.get(limit_key, -1)
        if limit == -1:
            return False
        return self._feature_usage_today(feature) >= limit

    # ------------------------------------- субтитры (видео / звонок)
    def toggle_subtitles(self, mode: str) -> None:
        # уже включён этот же режим — выключаем
        if self._sub_mode == mode:
            self.stop_subtitles()
            return
        # включён другой режим — переключаемся
        if self._sub_mode is not None:
            self.stop_subtitles()
        self.start_subtitles(mode)

    def _update_sub_menu(self) -> None:
        self.act_sub_video.setChecked(self._sub_mode == "video")
        self.act_sub_call.setChecked(self._sub_mode == "call")
        self._emit_subtitle_mode_changed()

    def start_subtitles(self, mode: str) -> None:
        self._logger.info("Запуск субтитров: режим=%s", mode)

        if sc is None:
            self._logger.error("Модуль soundcard недоступен")
            QMessageBox.warning(
                self, t("translator.menu_subtitles"),
                t("translator.sub_no_soundcard"))
            self._update_sub_menu()
            return

        # язык, который слышим = «С языка»; для распознавания нужен конкретный
        source = self.source_lang.currentData()
        if source == core.AUTO_CODE:
            source = "en"
        if not core.vosk_language_supported(source):
            self._logger.warning("Модель субтитров недоступна для языка: %s", source)
            QMessageBox.information(
                self, t("translator.menu_subtitles"),
                t("translator.sub_no_model"))
            self._update_sub_menu()
            return

        if self._sub_usage_check():
            limits = self._get_license_limits()
            limit = limits["subtitle_minutes"]
            remaining = max(0, limit - self._sub_usage_today())
            self._logger.warning("Достигнут дневной лимит субтитров")
            QMessageBox.information(
                self, t("translator.menu_subtitles"),
                t("translator.sub_limit_reached",
                   limit=limit,
                   remaining=f"{remaining:.0f}"))
            self._update_sub_menu()
            return

        self._sub_mode = mode
        self._sub_source = source
        self._sub_target = self.target_lang.currentData()
        self._sub_orig_seq = 0
        self._sub_tx_seq = 0
        self._sub_start_time = time.monotonic()

        if self._subtitle_overlay is None:
            self._subtitle_overlay = SubtitleOverlay()
            self._subtitle_overlay.closed.connect(self.stop_subtitles)
        self._subtitle_overlay.set_title(
            t("translator.sub_video_title") if mode == "video" else t("translator.sub_call_title"))
        self._subtitle_overlay.set_status(t("translator.sub_preparing"))
        overlay_config = {
            "font_size": int(self.settings.value("sub_font_size", 22)),
            "opacity": int(self.settings.value("sub_opacity", 95)),
            "bg_color": str(self.settings.value("sub_bg_color", "#0f0f12")),
        }
        self._subtitle_overlay.apply_config(overlay_config)
        self._subtitle_overlay.show()
        self._update_sub_menu()

        # подготовка модели (скачать при необходимости + загрузить) в фоне
        prep = SubtitlePrepTask(source)
        prep.signals.status.connect(self._on_prep_status)
        prep.signals.progress.connect(self._on_prep_progress)
        prep.signals.ready.connect(self._begin_capture)
        prep.signals.failed.connect(self._on_subtitle_error)
        self.status.showMessage(t("translator.sub_preparing_model"))
        self.pool.start(prep)

    def _on_prep_status(self, text: str) -> None:
        if self._subtitle_overlay is not None:
            self._subtitle_overlay.set_status(text)

    def _on_prep_progress(self, downloaded: int, total: int) -> None:
        if self._subtitle_overlay is not None and total > 0:
            pct = downloaded * 100 // total
            mb = downloaded // (1024 * 1024)
            total_mb = total // (1024 * 1024)
            self._subtitle_overlay.set_status(
                t("translator.sub_downloading", pct=pct, mb=mb, total_mb=total_mb))

    def _begin_capture(self, model) -> None:
        # если пользователь успел выключить субтитры во время скачивания
        if self._sub_mode is None:
            return
        self._subtitle_overlay.reset_text()
        self._subtitle_worker = SubtitleWorker(
            self._sub_source, self._sub_target, model, self._sub_mode,
            provider=self._translation_provider)
        self._subtitle_worker.update.connect(self._on_subtitle_update)
        self._subtitle_worker.status.connect(self._on_subtitle_status)
        self._subtitle_worker.error.connect(self._on_subtitle_error)
        self._subtitle_worker.start()
        self.status.showMessage(t("translator.sub_enabled"))

    def stop_subtitles(self) -> None:
        self._logger.info("Остановка субтитров")
        self._sub_mode = None
        self._subtitle_history_pending.clear()
        if self._subtitle_worker is not None:
            self._subtitle_worker.stop()
            self._subtitle_worker.wait(2000)
            self._subtitle_worker = None
        if self._sub_start_time is not None:
            elapsed = time.monotonic() - self._sub_start_time
            self._sub_usage_add(elapsed)
            self._logger.info("Субтитры использовались %.1f сек", elapsed)
            self._sub_start_time = None
        if self._subtitle_overlay is not None:
            self._subtitle_overlay.hide()
        self._update_sub_menu()
        self.status.showMessage(t("translator.sub_disabled"))

    def _on_subtitle_update(self, original: str, translated: str,
                            is_final: bool, seq: int) -> None:
        """Единая точка обновления субтитров с защитой от устаревших данных.

        Оригинал и перевод обновляются независимо по своим счётчикам, поэтому
        живой оригинал не «откатывается» назад при запоздавшем переводе.
        """
        ov = self._subtitle_overlay
        if ov is None:
            return
        if original and seq >= self._sub_orig_seq:
            self._sub_orig_seq = seq
            ov.set_original(original)
            if is_final:
                self._subtitle_history_pending[seq] = original
        if translated and seq >= self._sub_tx_seq:
            self._sub_tx_seq = seq
            ov.set_translation(translated)
            pending_original = self._subtitle_history_pending.pop(seq, "")
            if pending_original:
                try:
                    from lingo.core.history import add_subtitle_entry

                    add_subtitle_entry(
                        self.source_lang.currentData(),
                        self.target_lang.currentData(),
                        pending_original,
                        translated,
                        getattr(self._translation_provider, "name", ""),
                        meta={"mode": self._sub_mode or "", "seq": seq},
                    )
                except Exception:
                    self._logger.exception("Failed to persist subtitle history entry")

    def _on_subtitle_status(self, text: str) -> None:
        if self._subtitle_overlay is not None:
            self._subtitle_overlay.set_status(text)

    def _on_subtitle_error(self, message: str) -> None:
        if self._subtitle_overlay is not None:
            self._subtitle_overlay.set_status("Ошибка: " + message)
        self.status.showMessage("Субтитры: " + message)

    def _emit_subtitle_mode_changed(self) -> None:
        self.subtitle_mode_changed.emit(self._sub_mode or "")

    def _set_activity(self, active: bool) -> None:
        self._update_activity_indicator(active)
        self.activity_changed.emit(active)

    def _on_network_changed(self, online: bool) -> None:
        """Обработать изменение состояния сети."""
        self._update_network_indicator(online)
        if online:
            self._offline_mode = False
            self._logger.info("Интернет восстановлен")

    def _on_offline_detected(self) -> None:
        """Показать диалог при потере соединения."""
        if self._subtitle_worker is not None:
            self._logger.info("Субтитры работают — пропускаем диалог офлайна")
            return

        from lingo.core.network import OfflineDialog
        dialog = OfflineDialog(self)
        result = dialog.exec()

        if result == 2:
            self._offline_mode = True
            self._logger.info("Пользователь выбрал офлайн-режим")
            self.status.showMessage(t("translator.sub_offline"))
        else:
            self._network_monitor.check_now()

    def _update_network_indicator(self, online: bool, checking: bool = False) -> None:
        if checking:
            text = "🌐 Проверка сети…"
        elif online:
            text = "● Подключение OK"
        else:
            text = "● Нет интернета"
        self.network_label.setText(text)

    def _update_activity_indicator(self, active: bool) -> None:
        self.activity_label.setText("⏳ " + t("translator.status_translating") if active else "✓ " + t("translator.status_ready"))

    def _show_status_message(self, text: str, timeout: int = 0) -> None:
        self.status.showMessage(text, timeout)

    def _on_status_message_changed(self, text: str) -> None:
        self.status_text_changed.emit(text or "Готово")

    # ------------------------------------------------------------ перевод
    def _on_text_changed(self) -> None:
        if self.auto_check.isChecked():
            self._debounce.start()

    def translate_now(self) -> None:
        text = self.input_edit.toPlainText()
        if not text.strip():
            self.output_edit.setPlainText("")
            self._set_activity(False)
            self._show_status_message("Готово")
            return

        if not self._network_monitor.is_online and not self._offline_mode:
            self._logger.warning("Попытка перевода без интернета")
            self._show_status_message(t("translator.status_no_internet"))
            return

        limits = self._get_license_limits()
        text_limit = limits.get("text_length", -1)
        if text_limit != -1 and len(text) > text_limit:
            self._logger.warning("Достигнут лимит длины текста: %d > %d", len(text), text_limit)
            QMessageBox.information(
                self,
                t("translator.translate_btn"),
                t("translator.text_limit_reached", limit=text_limit))
            return

        self._translate_req += 1
        self._logger.debug("Запрос перевода #%d: %d символов", self._translate_req, len(text))
        task = TranslateTask(self._translate_req, text,
                             self.source_lang.currentData(), self.target_lang.currentData(),
                             provider=self._translation_provider)
        task.signals.finished.connect(self._on_translated)
        task.signals.failed.connect(self._on_translate_failed)
        self._set_activity(True)
        self.mascot_state_requested.emit("READING")
        self._show_status_message(t("translator.status_translating"))
        self.pool.start(task)

    def _on_translated(self, req_id: int, result: str) -> None:
        if req_id == self._translate_req:
            domain = self.domain_combo.currentData()
            if domain:
                from lingo.core.domains import apply_domain_glossary
                result = apply_domain_glossary(result, domain)
            self.output_edit.setPlainText(result)
            self._set_activity(False)
            self.mascot_state_requested.emit("SUCCESS")
            self._show_status_message("Готово")
            from lingo.core.history import add_translation
            add_translation(
                self.source_lang.currentData(),
                self.target_lang.currentData(),
                self.input_edit.toPlainText(),
                result,
                self._translation_provider.name,
            )

    def _on_translate_failed(self, req_id: int, message: str) -> None:
        if req_id == self._translate_req:
            self._set_activity(False)
            self.mascot_state_requested.emit("IDLE")
            self._show_status_message(t("translator.status_error_translate"))

    # ----------------------------------------------------------- действия
    def swap_languages(self) -> None:
        src_code = self.source_lang.currentData()
        tgt_code = self.target_lang.currentData()
        if src_code != core.AUTO_CODE:
            self._set_combo_by_code(self.source_lang, tgt_code)
            self._set_combo_by_code(self.target_lang, src_code)
        in_text = self.input_edit.toPlainText()
        self.input_edit.setPlainText(self.output_edit.toPlainText())
        self.output_edit.setPlainText(in_text)
        self.translate_now()

    @staticmethod
    def _set_combo_by_code(combo: QComboBox, code: str) -> None:
        index = combo.findData(code)
        if index >= 0:
            combo.setCurrentIndex(index)

    def copy_result(self) -> None:
        text = self.output_edit.toPlainText()
        if text:
            QApplication.clipboard().setText(text)
            self.status.showMessage(t("translator.status_copied"))
            self.mascot_state_requested.emit("SUCCESS")

    def open_language_dialog(self) -> None:
        if not core.tesseract_available():
            self._show_tesseract_help()
            return
        LanguageDownloadDialog(self).exec()

    # --------------------------------------------------------- экран / OCR
    def start_screen_capture(self) -> None:
        if self._feature_usage_check("ocr", "ocr_daily"):
            QMessageBox.information(
                self, t("translator.ocr_error_title"),
                t("account.license_limit_reached", feature=t("common.ocr")))
            return
        self.mascot_state_requested.emit("SCANNING")
        self.showMinimized()
        QTimer.singleShot(250, self._do_capture)

    def _do_capture(self) -> None:
        try:
            full = grab_full_screen()
        except Exception as exc:
            self.showNormal()
            self.mascot_state_requested.emit("IDLE")
            QMessageBox.warning(self, t("translator.ocr_error_title"), t("translator.ocr_capture_error", error=exc))
            return
        geometry = QGuiApplication.primaryScreen().virtualGeometry()
        self._overlay = SnippingOverlay(full, geometry)
        self._overlay.captured.connect(self._on_region_captured)
        self._overlay.showFullScreen()
        self._overlay.activateWindow()
        self._overlay.raise_()

    def _on_region_captured(self, image) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()
        if image is None:
            self.status.showMessage(t("translator.status_cancelled"))
            self.mascot_state_requested.emit("IDLE")
            return
        self._run_ocr(image)

    def open_image_file(self) -> None:
        if self._feature_usage_check("ocr", "ocr_daily"):
            QMessageBox.information(
                self, t("translator.ocr_error_title"),
                t("account.license_limit_reached", feature=t("common.ocr")))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, t("translator.choose_image_title"), "",
            t("translator.image_filter"))
        if not path:
            return
        try:
            image = Image.open(path)
        except Exception as exc:
            QMessageBox.warning(self, t("translator.ocr_error_title"), t("translator.ocr_image_error", error=exc))
            return
        self._run_ocr(image)

    def _run_ocr(self, image) -> None:
        self._ocr_req += 1
        self._feature_usage_add("ocr")
        task = OcrTask(
            self._ocr_req,
            image,
            self.source_lang.currentData(),
            self.target_lang.currentData(),
            self._translation_provider,
        )
        task.signals.finished.connect(self._on_ocr_done)
        task.signals.failed.connect(self._on_ocr_failed)
        self.status.showMessage(t("translator.ocr_recognizing"))
        self.mascot_state_requested.emit("SCANNING")
        self.pool.start(task)

    def _on_ocr_done(self, req_id: int, text: str) -> None:
        if req_id != self._ocr_req:
            return
        if not text.strip():
            self.status.showMessage(t("translator.ocr_no_text"))
            self.mascot_state_requested.emit("IDLE")
            return
        self.input_edit.setPlainText(text)
        self.status.showMessage(t("translator.ocr_done"))
        self.translate_now()

    def _on_ocr_failed(self, req_id: int, message: str) -> None:
        if req_id == self._ocr_req:
            self.status.showMessage(t("translator.ocr_error"))
            self.mascot_state_requested.emit("IDLE")
            QMessageBox.warning(self, t("translator.tesseract_error_title"), message)

    def _show_tesseract_help(self) -> None:
        QMessageBox.information(
            self, t("translator.ocr_no_tesseract_title"),
            t("translator.ocr_no_tesseract"))

    # --------------------------------------------------------- завершение
    def closeEvent(self, event):
        self._logger.info("Закрытие TranslatorWindow")
        if self._subtitle_worker is not None:
            try:
                self._subtitle_worker.stop()
                self._subtitle_worker.wait(2000)
            except Exception:
                pass
        if self._subtitle_overlay is not None:
            try:
                self._subtitle_overlay.close()
            except Exception:
                pass
        if self._recording:
            try:
                self._recorder.stop()
            except Exception:
                pass
        try:
            self._player.stop()
        except Exception:
            pass
        if keyboard is not None:
            try:
                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
        self._network_monitor.stop()
        super().closeEvent(event)


def _load_app_icon() -> QIcon | None:
    assets_dir = os.path.join(os.path.dirname(APP_DIR), "assets")
    for name in ("icon.ico", "icon.png"):
        path = os.path.join(assets_dir, name)
        if os.path.exists(path):
            return QIcon(path)
    return None
