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

_CACHE_KEY = "hw_fingerprint_v2"
_FINGERPRINT_VERSION = "lingo-device-v2"


def _run_wmic(cmd: str, header: str) -> str:
    """Run a WMI query and discard its header/empty values.

    WMIC is deprecated but still present on many supported Windows installs;
    the fallback is intentionally stable rather than silently changing a
    customer's device identity after an OS update.
    """
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=5, creationflags=0x08000000
        )
        for line in result.stdout.strip().splitlines():
            line = line.strip()
            if line and line.lower() != header.lower() and line.lower() not in {"none", "unknown"}:
                return line
    except Exception:
        logger.debug("wmic failed: %s", cmd)
    return ""


def _compute_fingerprint() -> str:
    """Собрать hardware-идентификаторы и хешировать."""
    parts: list[str] = []

    cpu_id = _run_wmic("wmic cpu get ProcessorId", "ProcessorId")
    if cpu_id:
        parts.append(cpu_id)

    board_uuid = _run_wmic("wmic baseboard get SerialNumber", "SerialNumber")
    if board_uuid:
        parts.append(board_uuid)

    disk_serial = _run_wmic("wmic diskdrive get SerialNumber", "SerialNumber")
    if disk_serial:
        parts.append(disk_serial)

    if not parts:
        node = platform.node()
        mac = str(__import__("uuid").getnode())
        parts = [node, mac]

    raw = _FINGERPRINT_VERSION + "|" + "|".join(sorted(parts))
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
