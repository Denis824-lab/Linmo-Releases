"""Premium in-app update experience with verified installer downloads."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from lingo.core.updates import UpdateRelease, download_installer


class _InstallerDownload(QThread):
    progress_changed = Signal(int, int)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, release: UpdateRelease, parent=None) -> None:
        super().__init__(parent)
        self._release = release

    def run(self) -> None:
        try:
            path = download_installer(self._release, self.progress_changed.emit)
            self.succeeded.emit(str(path))
        except Exception as exc:
            self.failed.emit(str(exc) or "Не удалось скачать обновление.")


class UpdateDialog(QDialog):
    """Ask for consent, show download progress and hand the installer to the app."""

    installer_ready = Signal(str)

    def __init__(self, release: UpdateRelease, current: str, parent=None) -> None:
        super().__init__(parent)
        self._release = release
        self._worker: _InstallerDownload | None = None
        self.setWindowTitle("Обновление Lingo")
        self.setModal(True)
        self.setMinimumWidth(480)

        shell = QFrame(self)
        shell.setObjectName("update_card")
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(28, 28, 28, 24)
        layout.setSpacing(12)

        eyebrow = QLabel("НОВАЯ ВЕРСИЯ", shell)
        eyebrow.setObjectName("update_eyebrow")
        title = QLabel(f"Lingo {release.version} уже готов", shell)
        title.setObjectName("update_title")
        description = QLabel(
            f"У вас установлена версия {current}. Обновление будет проверено, "
            "установлено и Lingo запустится заново.", shell,
        )
        description.setObjectName("update_description")
        description.setWordWrap(True)
        layout.addWidget(eyebrow)
        layout.addWidget(title)
        layout.addWidget(description)

        if release.notes:
            notes = QLabel("• " + "\n• ".join(release.notes), shell)
            notes.setObjectName("update_notes")
            notes.setWordWrap(True)
            layout.addWidget(notes)

        self._progress = QProgressBar(shell)
        self._progress.setObjectName("update_progress")
        self._progress.setVisible(False)
        self._status = QLabel("", shell)
        self._status.setObjectName("update_status")
        self._status.setVisible(False)
        layout.addWidget(self._progress)
        layout.addWidget(self._status)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self._later = QPushButton("Позже", shell)
        self._later.setObjectName("secondary_btn")
        self._later.clicked.connect(self.reject)
        self._update = QPushButton("Обновить сейчас", shell)
        self._update.setObjectName("primary_btn_large")
        self._update.clicked.connect(self._download)
        actions.addWidget(self._later)
        actions.addWidget(self._update)
        layout.addLayout(actions)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(shell)

    def _download(self) -> None:
        self._later.setEnabled(False)
        self._update.setEnabled(False)
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)
        self._status.setText("Скачиваем и проверяем обновление…")
        self._status.setVisible(True)
        self._worker = _InstallerDownload(self._release, self)
        self._worker.progress_changed.connect(self._set_progress)
        self._worker.succeeded.connect(self._complete)
        self._worker.failed.connect(self._failed)
        self._worker.start()

    def _set_progress(self, received: int, total: int) -> None:
        if total > 0:
            self._progress.setRange(0, total)
            self._progress.setValue(received)
            self._status.setText(f"Скачано {received // (1024 * 1024)} из {total // (1024 * 1024)} МБ…")

    def _complete(self, installer: str) -> None:
        self._status.setText("Готово. Lingo перезапустится через несколько секунд…")
        self.installer_ready.emit(installer)
        self.accept()

    def _failed(self, message: str) -> None:
        self._progress.setVisible(False)
        self._status.setText(f"Не удалось обновиться: {message}")
        self._update.setEnabled(True)
        self._update.setText("Повторить")
        self._later.setEnabled(True)
