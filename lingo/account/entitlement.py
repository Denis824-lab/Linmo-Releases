"""Authoritative Firebase entitlement client.

The desktop client never decides who receives a trial or paid access.  It only
caches a server response for a bounded offline grace period.
"""

from __future__ import annotations

import time
from typing import Any

import requests

from lingo.account.fingerprint import get_hardware_fingerprint
from lingo.account.license import License, save_license
from lingo.core.logging import get_logger

logger = get_logger(__name__)


class EntitlementClient:
    def __init__(self, auth) -> None:
        self._auth = auth
        cfg = getattr(auth, "_config", {})
        self._project_id = str(cfg.get("project_id", ""))
        self._region = str(cfg.get("functions_region", "us-central1"))

    @property
    def is_configured(self) -> bool:
        return bool(self._project_id and self._auth.is_configured)

    def _call(self, name: str, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
        token = self._auth.get_id_token()
        if not token or not self.is_configured:
            return None
        url = f"https://{self._region}-{self._project_id}.cloudfunctions.net/{name}"
        try:
            response = requests.post(
                url,
                json={"data": data or {}},
                headers={"Authorization": f"Bearer {token}"},
                timeout=15,
            )
            body = response.json()
            if response.ok and isinstance(body, dict):
                return body.get("result", body)
            logger.warning("Entitlement %s rejected: %s", name, body)
        except (requests.RequestException, ValueError) as exc:
            logger.info("Entitlement %s unavailable: %s", name, exc)
        return None

    @staticmethod
    def _to_license(data: dict[str, Any]) -> License | None:
        entitlement = data.get("license", data)
        if not isinstance(entitlement, dict) or not entitlement.get("type"):
            return None
        return License(
            type=str(entitlement.get("type", "none")),
            user_id=str(entitlement.get("uid", "")),
            hwid=str(entitlement.get("hwid", "")),
            expires_at=float(entitlement.get("expires_at", 0) or 0),
            sig=str(entitlement.get("sig", "")),
            validated_at=time.time(),
            device_slots=int(entitlement.get("device_slots", 0) or 0),
        )

    def refresh(self) -> License | None:
        result = self._call("validateEntitlement", {"hwid": get_hardware_fingerprint()})
        if not result or not result.get("valid"):
            return None
        license_ = self._to_license(result)
        if license_:
            save_license(license_)
        return license_

    def claim_trial(self) -> License | None:
        result = self._call("claimTrial", {"hwid": get_hardware_fingerprint()})
        if not result or not result.get("success"):
            return None
        license_ = self._to_license(result)
        if license_:
            save_license(license_)
        return license_

    def beta_access(self) -> License | None:
        """Register verified beta participants without consuming their trial."""
        result = self._call("betaAccess", {"hwid": get_hardware_fingerprint()})
        if not result or not result.get("success"):
            return None
        license_ = self._to_license(result)
        if license_:
            save_license(license_)
        return license_

    def redeem_master_key(self, code: str) -> License | None:
        result = self._call("redeemMasterKey", {"code": code})
        if not result or not result.get("success"):
            return None
        license_ = self._to_license(result)
        if license_:
            save_license(license_)
        return license_
