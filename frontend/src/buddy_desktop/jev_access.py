"""Optional personal provider credentials, stored only in the native OS vault."""

import hashlib
from pathlib import Path

from keyring.backend import KeyringBackend
from PySide6.QtCore import QSettings, Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton, QWidget

from buddy_desktop.auth import NativeTokenStore
from buddy_desktop.services import ServiceError
from buddy_desktop.visuals import command


class JevAccess:
    def __init__(self, api_url: str):
        digest = hashlib.sha256(api_url.encode()).hexdigest()
        self.service = "Buddy/Jev/" + digest
        self.setting = "presentation/jev-access/" + digest

    def backend(self) -> KeyringBackend:
        return NativeTokenStore(self.service, Path()).backend()

    def read(self) -> str | None:
        if QSettings().value(self.setting, "managed") != "personal":
            return None
        try:
            key = self.backend().get_password(self.service, "personal-key")
            if not key:
                raise ValueError
            return key
        except Exception:
            raise ServiceError("Personal Jev key unavailable. Update it in Settings.") from None

    def save(self, mode: str, key: str) -> None:
        if mode not in {"managed", "personal"}:
            raise ServiceError("Choose managed access or a personal key.")
        try:
            if mode == "personal":
                if key:
                    if len(key) > 1000 or any(c.isspace() for c in key):
                        raise ValueError
                    self.backend().set_password(self.service, "personal-key", key)
                elif not self.backend().get_password(self.service, "personal-key"):
                    raise ValueError
            QSettings().setValue(self.setting, mode)
        except Exception:
            raise ServiceError(
                "Could not save access. Check the key and OS credential store."
            ) from None

    def remove(self) -> None:
        try:
            backend = self.backend()
            if backend.get_password(self.service, "personal-key"):
                backend.delete_password(self.service, "personal-key")
            QSettings().setValue(self.setting, "managed")
        except Exception:
            raise ServiceError(
                "Could not remove the personal key from the OS credential store."
            ) from None


class JevAccessWidget(QWidget):
    changed = Signal()

    def __init__(self, api_url: str):
        super().__init__()
        self.access = JevAccess(api_url)
        layout = QFormLayout(self)
        self.mode = QComboBox()
        self.mode.addItem("Managed by Buddy (recommended)", "managed")
        self.mode.addItem("Direct access with my Jev key", "personal")
        self.mode.setCurrentIndex(
            1 if QSettings().value(self.access.setting, "managed") == "personal" else 0
        )
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(1000)
        self.key.setPlaceholderText("Enter a new key, or keep the saved key")
        self.key.setAccessibleName("Personal Jev API key")
        self.save = QPushButton("Save access")
        command(self.save, "save")
        self.remove = QPushButton("Remove personal key")
        command(self.remove, "x")
        self.feedback = QLabel("Managed access needs no AWS login or personal Jev key.")
        self.feedback.setWordWrap(True)
        self.feedback.setObjectName("caption")
        layout.addRow("Live decisions", self.mode)
        layout.addRow("Personal key", self.key)
        layout.addRow(self.save)
        layout.addRow(self.remove)
        layout.addRow(self.feedback)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.save.clicked.connect(self._save)
        self.remove.clicked.connect(self._remove)
        self._mode_changed()

    def _mode_changed(self) -> None:
        self.key.setEnabled(self.mode.currentData() == "personal")
        self.key.clear()

    def _save(self) -> None:
        try:
            self.access.save(self.mode.currentData(), self.key.text())
        except ServiceError as exc:
            self.feedback.setText(str(exc))
        else:
            self.key.clear()
            self.feedback.setText("Access saved. Live choices will refresh automatically.")
            self.changed.emit()

    def _remove(self) -> None:
        try:
            self.access.remove()
        except ServiceError as exc:
            self.feedback.setText(str(exc))
        else:
            self.mode.setCurrentIndex(0)
            self.key.clear()
            self.feedback.setText("Personal key removed. Buddy managed access is active.")
            self.changed.emit()
