"""Legacy local trial helpers.

New beta builds use :mod:`lingo.account.entitlement`; keeping these helpers
only preserves migrations for already-issued local licenses.
"""

from __future__ import annotations

import json
import os
import time

from lingo.account.fingerprint import get_hardware_fingerprint
from lingo.account.license import License, save_license
from lingo.core.logging import get_logger

logger = get_logger(__name__)

TRIAL_DAYS = 90
_TRIAL_DB = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Lingo", "trial_hwids.json")


def _load_used_hwids() -> dict[str, float]:
    if not os.path.exists(_TRIAL_DB):
        return {}
    try:
        with open(_TRIAL_DB, "r") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_used_hwids(data: dict[str, float]) -> None:
    os.makedirs(os.path.dirname(_TRIAL_DB), exist_ok=True)
    with open(_TRIAL_DB, "w") as f:
        json.dump(data, f)


def is_trial_available(hwid: str | None = None) -> bool:
    if hwid is None:
        hwid = get_hardware_fingerprint()
    used = _load_used_hwids()
    if hwid in used:
        return False
    return True


def start_trial(user_id: str) -> License:
    hwid = get_hardware_fingerprint()
    now = time.time()
    lic = License(
        type="trial",
        user_id=user_id,
        hwid=hwid,
        expires_at=now + TRIAL_DAYS * 86400,
    )
    save_license(lic)
    used = _load_used_hwids()
    used[hwid] = now
    _save_used_hwids(used)
    logger.info("Trial started for user %s, expires in %d days", user_id, TRIAL_DAYS)
    return lic


def get_trial_info(lic: License) -> dict:
    if lic.type != "trial":
        return {"is_trial": False, "days_left": 0, "expired": True}
    remaining = max(0, int((lic.expires_at - time.time()) / 86400))
    return {"is_trial": True, "days_left": remaining, "expired": remaining <= 0}
