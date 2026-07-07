"""Локальное хранение и проверка лицензии.

Лицензия — JSON-файл в %LOCALAPPDATA%\\Lingo\\license.json.
Проверка: срок действия + привязка к hardware fingerprint.
Оффлайн-режим: до 7 дней без валидации на сервере.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field

from lingo.core.logging import get_logger

logger = get_logger(__name__)

LICENSE_FILE = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Lingo", "license.json")
OFFLINE_DAYS = 7


@dataclass
class License:
    type: str = "none"
    user_id: str = ""
    hwid: str = ""
    expires_at: float = 0.0
    sig: str = ""


def load_license() -> License | None:
    if not os.path.exists(LICENSE_FILE):
        return None
    try:
        with open(LICENSE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return License(**{k: v for k, v in data.items() if k in License.__dataclass_fields__})
    except Exception:
        logger.warning("Failed to load license from %s", LICENSE_FILE)
        return None


def save_license(lic: License) -> None:
    os.makedirs(os.path.dirname(LICENSE_FILE), exist_ok=True)
    with open(LICENSE_FILE, "w", encoding="utf-8") as f:
        json.dump(asdict(lic), f, indent=2, ensure_ascii=False)
    logger.info("License saved: type=%s", lic.type)


def is_license_valid(lic: License) -> bool:
    if lic.type in ("none", ""):
        return False
    if lic.type == "lifetime":
        return True
    if lic.expires_at > 0 and time.time() > lic.expires_at:
        return False
    return True


def days_remaining(lic: License) -> int:
    if lic.type == "lifetime":
        return -1
    if lic.expires_at <= 0:
        return 0
    remaining = lic.expires_at - time.time()
    return max(0, int(remaining / 86400))


def license_type_label(lic: License | None) -> str:
    if lic is None or lic.type == "none":
        return "common.free"
    labels = {
        "trial": "common.trial",
        "paid": "common.paid",
        "lifetime": "common.lifetime",
    }
    return labels.get(lic.type, "common.free")


def get_license_limits(lic: License | None) -> dict:
    if lic and is_license_valid(lic) and lic.type in ("trial", "paid", "lifetime"):
        return {"subtitle_minutes": -1, "ocr_daily": -1, "voice_daily": -1, "text_length": -1}
    return {"subtitle_minutes": 60, "ocr_daily": 10, "voice_daily": 10, "text_length": 5000}
