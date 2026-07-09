"""
Определение сетевого состояния и уведомления пользователя.

Предоставляет:
  * NetworkMonitor — фоновый мониторинг доступности интернета
  * OfflineDialog — диалог с предложением включить офлайн-режим
"""

from __future__ import annotations

import socket

from PySide6.QtCore import Qt, QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from lingo.core.logging import get_logger
from lingo.i18n import t

logger = get_logger("network")


class _CheckSignals(QObject):
    checked = Signal(bool)


class _NetworkCheckTask(QRunnable):
    """Быстрая проверка доступности интернета."""

    def __init__(self, timeout: float = 3.0):
        super().__init__()
        self.timeout = timeout
        self.signals = _CheckSignals()

    def run(self) -> None:
        online = False
        try:
            with socket.create_connection(("1.1.1.1", 53), timeout=self.timeout):
                online = True
        except OSError:
            online = False
        # The application can close while the socket call is still running.
        # In that case Qt has already destroyed the receiver's signal object.
        try:
            self.signals.checked.emit(online)
        except RuntimeError:
            pass


class NetworkMonitor(QObject):
    """Мониторинг сети с автоматическим уведомлением при потере соединения.

    Сигналы:
      online_changed(bool) — изменилось состояние сети
      offline_detected()   — сеть пропала (для показа диалога)
    """

    online_changed = Signal(bool)
    offline_detected = Signal()

    def __init__(
        self,
        check_interval_ms: int = 30_000,
        timeout: float = 3.0,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._pool = QThreadPool.globalInstance()
        self._check_running = False
        self._is_online = True
        self._timeout = timeout

        self._timer = QTimer(self)
        self._timer.setInterval(check_interval_ms)
        self._timer.timeout.connect(self._check)
        self._timer.start()

        QTimer.singleShot(0, self._check)

    @property
    def is_online(self) -> bool:
        return self._is_online

    def check_now(self) -> None:
        """Запустить проверку немедленно."""
        self._check()

    def _check(self) -> None:
        if self._check_running:
            return
        self._check_running = True
        task = _NetworkCheckTask(self._timeout)
        task.signals.checked.connect(self._on_checked)
        self._pool.start(task)

    def _on_checked(self, online: bool) -> None:
        self._check_running = False
        if online != self._is_online:
            self._is_online = online
            self.online_changed.emit(online)
            if not online:
                logger.warning("Интернет-соединение потеряно")
                self.offline_detected.emit()
            else:
                logger.info("Интернет-соединение восстановлено")

    def stop(self) -> None:
        self._timer.stop()


class OfflineDialog(QDialog):
    """Диалог, показываемый при отсутствии интернета.

    Предлагает:
      * подождать и повторить проверку
      * включить офлайн-режим (Vosk + базовый словарь)
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("offline.title"))
        self.setModal(True)
        self.resize(400, 200)
        self._retry_clicked = False

        layout = QVBoxLayout(self)
        layout.setSpacing(16)

        icon_label = QLabel("🌐")
        icon_label.setStyleSheet("font-size: 48px;")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon_label)

        title = QLabel(t("offline.title"))
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        desc = QLabel(t("offline.desc"))
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(desc)

        buttons = QHBoxLayout()
        buttons.addStretch(1)

        retry_btn = QPushButton(t("offline.retry"))
        retry_btn.clicked.connect(self._on_retry)
        buttons.addWidget(retry_btn)

        offline_btn = QPushButton(t("offline.offline_mode"))
        offline_btn.setToolTip(t("offline.offline_tooltip"))
        offline_btn.clicked.connect(self._on_offline)
        buttons.addWidget(offline_btn)

        close_btn = QPushButton(t("offline.close"))
        close_btn.clicked.connect(self.reject)
        buttons.addWidget(close_btn)

        buttons.addStretch(1)
        layout.addLayout(buttons)

    def _on_retry(self) -> None:
        self._retry_clicked = True
        self.accept()

    def _on_offline(self) -> None:
        self.done(2)  # специальный код для "офлайн-режим"

    def was_retry(self) -> bool:
        return self._retry_clicked
