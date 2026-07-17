"""Premium in-app update experience with verified installer downloads."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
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
        self.setMinimumWidth(540)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        shell = QFrame(self)
        shell.setObjectName("update_card")
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(30, 30, 30, 26)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)
        update_mark = QLabel("↑", shell)
        update_mark.setObjectName("update_mark")
        header.addWidget(update_mark)
        header_text = QVBoxLayout()
        header_text.setSpacing(3)
        eyebrow = QLabel("ДОСТУПНО ОБНОВЛЕНИЕ", shell)
        eyebrow.setObjectName("update_eyebrow")
        title = QLabel(f"Lingo {release.version} уже готов", shell)
        title.setObjectName("update_title")
        header_text.addWidget(eyebrow)
        header_text.addWidget(title)
        header.addLayout(header_text, 1)
        layout.addLayout(header)

        versions = QFrame(shell)
        versions.setObjectName("update_versions")
        version_layout = QHBoxLayout(versions)
        version_layout.setContentsMargins(15, 11, 15, 11)
        version_layout.setSpacing(10)
        current_label = QLabel(f"Сейчас  <b>{current}</b>", versions)
        current_label.setObjectName("update_version_current")
        arrow = QLabel("→", versions)
        arrow.setObjectName("update_version_arrow")
        next_label = QLabel(f"Новая  <b>{release.version}</b>", versions)
        next_label.setObjectName("update_version_next")
        version_layout.addWidget(current_label)
        version_layout.addWidget(arrow)
        version_layout.addWidget(next_label)
        version_layout.addStretch(1)
        layout.addWidget(versions)

        description = QLabel(
            "Скачаем официальный installer, проверим его целостность и бережно "
            "перезапустим Lingo. Ваши настройки и данные останутся на месте.", shell,
        )
        description.setObjectName("update_description")
        description.setWordWrap(True)
        layout.addWidget(description)

        if release.notes:
            notes = QLabel("• " + "\n• ".join(release.notes), shell)
            notes.setObjectName("update_notes")
            notes.setWordWrap(True)
            layout.addWidget(notes)

        self._progress = QProgressBar(shell)
        self._progress.setObjectName("update_progress")
        self._progress.setVisible(False)
        self._progress.setTextVisible(False)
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
