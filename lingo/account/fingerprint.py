"""Hardware fingerprint для привязки лицензии к устройству.

WMI: CPU ID + Motherboard UUID + Disk Serial → SHA-256.
Результат кэшируется в QSettings.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess

from PySide6.QtCore import QSettings

from lingo.core.logging import get_logger

logger = get_logger(__name__)

_CACHE_KEY = "hw_fingerprint"


def _run_wmic(cmd: str) -> str:
    """Запустить wmic-команду и вернуть первый непустой результат."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=5, creationflags=0x08000000
        )
        for line in result.stdout.strip().splitlines():
            line = line.strip()
            if line:
                return line
    except Exception:
        logger.debug("wmic failed: %s", cmd)
    return ""


def _compute_fingerprint() -> str:
    """Собрать hardware-идентификаторы и хешировать."""
    parts: list[str] = []

    cpu_id = _run_wmic("wmic cpu get ProcessorId")
    if cpu_id:
        parts.append(cpu_id)

    board_uuid = _run_wmic("wmic baseboard get SerialNumber")
    if board_uuid:
        parts.append(board_uuid)

    disk_serial = _run_wmic("wmic diskdrive get SerialNumber")
    if disk_serial:
        parts.append(disk_serial)

    if not parts:
        node = platform.node()
        mac = str(__import__("uuid").getnode())
        parts = [node, mac]

    raw = "|".join(parts)
    return hashlib.sha256(raw.encode()).hexdigest()


def get_hardware_fingerprint() -> str:
    """Вернуть SHA-256 fingerprint текущего устройства.

    Результат кэшируется в QSettings, повторное вычисление не требуется.
    """
    s = QSettings("Lingo", "Lingo")
    cached = s.value(_CACHE_KEY, "")
    if cached:
        return str(cached)

    fp = _compute_fingerprint()
    s.setValue(_CACHE_KEY, fp)
    logger.info("Hardware fingerprint computed: %s", fp[:16])
    return fp
