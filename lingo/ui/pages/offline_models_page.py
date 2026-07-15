"""Explicit installation surface for verified offline translation packages."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from lingo.core.model_manager import ModelManager, ModelManifest, ModelPackageError
from lingo.i18n import t


class _InstallWorker(QThread):
    progressed = Signal(int, int, float)
    complete = Signal(str)
    failed = Signal(str)

    def __init__(self, manager: ModelManager, manifest: ModelManifest) -> None:
        super().__init__()
        self.manager, self.manifest = manager, manifest

    def run(self) -> None:
        try:
            path = self.manager.install(self.manifest, progress=lambda got, total, rate: self.progressed.emit(got, total, rate))
            self.complete.emit(str(path))
        except Exception as exc:
            self.failed.emit(str(exc))


class OfflineModelsPage(QWidget):
    """No catalogue is embedded until it has a pinned, reviewed artifact SHA."""
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.manager = ModelManager()
        self._worker: _InstallWorker | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 28)
        title = QLabel(t("offline.title")); title.setObjectName("page_title"); layout.addWidget(title)
        self.info = QLabel(); self.info.setWordWrap(True); layout.addWidget(self.info)
        self.packages = QLabel(); self.packages.setWordWrap(True); layout.addWidget(self.packages)
        controls = QHBoxLayout()
        self.import_button = QPushButton(t("offline.install_manifest")); self.import_button.clicked.connect(self._pick_manifest)
        self.verify_button = QPushButton(t("offline.verify")); self.verify_button.clicked.connect(self.refresh)
        self.folder_button = QPushButton(t("offline.folder")); self.folder_button.clicked.connect(self._choose_folder)
        controls.addWidget(self.import_button); controls.addWidget(self.verify_button); controls.addWidget(self.folder_button); controls.addStretch(1)
        layout.addLayout(controls)
        self.progress = QLabel(); layout.addWidget(self.progress); layout.addStretch(1)
        self.refresh()

    def refresh(self) -> None:
        storage = self.manager.storage_info()
        installed = self.manager.list_installed()
        self.info.setText(t("offline.storage", path=str(self.manager.root), free=storage["free"] // (1024 * 1024 * 1024)))
        self.packages.setText(t("offline.packages", packages="\n".join(f"{item.tier}: {item.model_id} ({item.revision}) — {item.license}" for item in installed) or t("offline.none")))

    def _choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, t("offline.folder"), str(self.manager.root))
        if folder:
            self.manager.set_root(folder); self.refresh()

    def _pick_manifest(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, t("offline.install_manifest"), "", "JSON (*.json)")
        if not filename:
            return
        try:
            manifest = ModelManifest.from_mapping(json.loads(Path(filename).read_text(encoding="utf-8")))
        except (OSError, ValueError, ModelPackageError) as exc:
            QMessageBox.warning(self, "Lingo", str(exc)); return
        answer = QMessageBox.question(self, "Lingo", t("offline.confirm", model=manifest.model_id, size=manifest.size // (1024 * 1024)))
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._worker = _InstallWorker(self.manager, manifest)
        self._worker.progressed.connect(lambda got, total, rate: self.progress.setText(t("offline.progress", percent=round(got * 100 / total), speed=round(rate / 1024 / 1024, 1))))
        self._worker.complete.connect(lambda _path: (self.progress.setText(t("offline.complete")), self.refresh()))
        self._worker.failed.connect(lambda error: self.progress.setText(error))
        self._worker.start()
