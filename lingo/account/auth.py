"""Клиент аутентификации — Firebase Auth REST API.

Поддерживает:
- Email/Password (регистрация + вход)
- Google OAuth
- Facebook OAuth
- Apple Sign-In

При отсутствии Firebase-конфига работает в mock-режиме.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import webbrowser
from http.server import HTTPServer, BaseHTTPRequestHandler
from threading import Thread
from typing import Optional

import requests

from lingo.core.logging import get_logger
from lingo.account.token_store import (
    save_tokens,
    load_tokens,
    get_stored_email,
    clear_tokens,
)

logger = get_logger(__name__)

_FIREBASE_API = "https://identitytoolkit.googleapis.com/v1/accounts"

_PROVIDER_MAP = {
    "google.com": "google.com",
    "facebook.com": "facebook.com",
    "apple.com": "apple.com",
}


def _get_config() -> dict:
    try:
        from lingo.config import secrets_example as cfg
        return {
            "api_key": getattr(cfg, "FIREBASE_API_KEY", ""),
            "auth_domain": getattr(cfg, "FIREBASE_AUTH_DOMAIN", ""),
            "project_id": getattr(cfg, "FIREBASE_PROJECT_ID", ""),
            "google_client_id": getattr(cfg, "GOOGLE_CLIENT_ID", ""),
            "google_client_secret": getattr(cfg, "GOOGLE_CLIENT_SECRET", ""),
            "facebook_app_id": getattr(cfg, "FACEBOOK_APP_ID", ""),
            "facebook_app_secret": getattr(cfg, "FACEBOOK_APP_SECRET", ""),
            "apple_client_id": getattr(cfg, "APPLE_CLIENT_ID", ""),
        }
    except Exception:
        return {
            "api_key": "", "auth_domain": "", "project_id": "",
            "google_client_id": "", "google_client_secret": "",
            "facebook_app_id": "", "facebook_app_secret": "",
            "apple_client_id": "",
        }


class AuthClient:
    def __init__(self) -> None:
        self._config = _get_config()
        self._api_key = self._config.get("api_key", "")
        self._is_mock = not self._api_key

    @property
    def is_mock(self) -> bool:
        return self._is_mock

    def _firebase_post(self, endpoint: str, data: dict) -> dict | None:
        if self._is_mock:
            return None
        url = f"{_FIREBASE_API}/{endpoint}?key={self._api_key}"
        try:
            resp = requests.post(url, json=data, timeout=15)
            body = resp.json()
            if resp.status_code != 200:
                error_msg = body.get("error", {}).get("message", "Unknown error")
                logger.warning("Firebase %s error: %s", endpoint, error_msg)
                return {"error": error_msg}
            return body
        except requests.RequestException as e:
            logger.error("Firebase request failed: %s", e)
            return {"error": "NETWORK_ERROR"}

    # ── Email/Password ────────────────────────────────────────────

    def login(self, email: str, password: str) -> dict | None:
        if self._is_mock:
            return self._mock_login(email)

        data = {
            "email": email,
            "password": password,
            "returnSecureToken": True,
        }
        result = self._firebase_post("signInWithPassword", data)
        if result is None or "error" in result:
            return None

        user = {"uid": result["localId"], "email": result.get("email", email)}
        tokens = {
            "uid": result["localId"],
            "idToken": result["idToken"],
            "refreshToken": result["refreshToken"],
            "expiresAt": time.time() + int(result.get("expiresIn", "3600")),
        }
        save_tokens(email, tokens)
        logger.info("Login success: %s", email)
        return user

    def register(self, email: str, password: str) -> dict | None:
        if self._is_mock:
            return self._mock_login(email)

        data = {
            "email": email,
            "password": password,
            "returnSecureToken": True,
        }
        result = self._firebase_post("signUp", data)
        if result is None or "error" in result:
            error = result.get("error", {}) if result else {}
            msg = error.get("message", "") if isinstance(error, dict) else ""
            if msg == "EMAIL_EXISTS":
                return {"error": "EMAIL_EXISTS"}
            return None

        user = {"uid": result["localId"], "email": result.get("email", email)}
        tokens = {
            "uid": result["localId"],
            "idToken": result["idToken"],
            "refreshToken": result["refreshToken"],
            "expiresAt": time.time() + int(result.get("expiresIn", "3600")),
        }
        save_tokens(email, tokens)
        logger.info("Registration success: %s", email)
        return user

    def send_verification_code(self, email: str) -> bool:
        if self._is_mock:
            logger.info("Mock verification code sent to %s", email)
            return True
        data = {
            "requestType": "VERIFY_EMAIL",
            "idToken": self._get_id_token() or "",
        }
        result = self._firebase_post("sendOobCode", data)
        return result is not None and "error" not in result

    def verify_email_code(self, email: str, code: str) -> bool:
        if self._is_mock:
            logger.info("Mock verification code %s accepted", code)
            return len(code) == 6 and code.isdigit()
        tokens = load_tokens()
        if not tokens or "idToken" not in tokens:
            return False
        data = {
            "idToken": tokens["idToken"],
            "email": email,
            "returnSecureToken": True,
        }
        result = self._firebase_post("update", data)
        return result is not None and "error" not in result

    # ── OAuth ─────────────────────────────────────────────────────

    def login_with_google(self) -> dict | None:
        return self._oauth_flow("google.com")

    def login_with_facebook(self) -> dict | None:
        return self._oauth_flow("facebook.com")

    def login_with_apple(self) -> dict | None:
        return self._oauth_flow("apple.com")

    def _oauth_flow(self, provider_id: str) -> dict | None:
        if self._is_mock:
            return self._mock_login(f"oauth_{provider_id}")

        port = self._find_free_port()
        redirect_uri = f"http://localhost:{port}"

        auth_url = self._build_oauth_url(provider_id, redirect_uri)
        if not auth_url:
            return None

        server_result: dict = {}
        server = _OAuthServer(port, server_result)
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        webbrowser.open(auth_url)
        server.wait_for_code(timeout=120)

        code = server_result.get("code")
        if not code:
            logger.warning("OAuth flow cancelled or timed out for %s", provider_id)
            return None

        return self._exchange_oauth_code(provider_id, code, redirect_uri)

    def _build_oauth_url(self, provider_id: str, redirect_uri: str) -> str | None:
        if provider_id == "google.com":
            client_id = self._config.get("google_client_id", "")
            if not client_id:
                logger.error("google_client_id not configured")
                return None
            params = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "prompt": "select_account",
            }
            return "https://accounts.google.com/o/oauth2/auth?" + urllib.parse.urlencode(params)

        if provider_id == "facebook.com":
            client_id = self._config.get("facebook_app_id", "")
            if not client_id:
                logger.error("facebook_app_id not configured")
                return None
            params = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "email",
            }
            return "https://www.facebook.com/v19.0/dialog/oauth?" + urllib.parse.urlencode(params)

        if provider_id == "apple.com":
            client_id = self._config.get("apple_client_id", "")
            if not client_id:
                logger.error("apple_client_id not configured")
                return None
            params = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code id_token",
                "scope": "name email",
                "response_mode": "query",
            }
            return "https://appleid.apple.com/auth/authorize?" + urllib.parse.urlencode(params)

        return None

    def _exchange_oauth_code(self, provider_id: str, code: str, redirect_uri: str) -> dict | None:
        token_data = self._exchange_code_for_token(provider_id, code, redirect_uri)
        if not token_data:
            return None

        id_token = token_data.get("id_token") or token_data.get("access_token")
        if not id_token:
            logger.warning("No id_token from %s", provider_id)
            return None

        request_uri = f"https://{self._config.get('auth_domain', '')}"
        data = {
            "postBody": f"id_token={id_token}&providerId={provider_id}",
            "requestUri": request_uri,
            "returnSecureToken": True,
            "returnIdpCredential": True,
        }
        result = self._firebase_post("signInWithIdp", data)
        if result is None or "error" in result:
            return None

        email = result.get("email", f"oauth_{provider_id}")
        user = {"uid": result["localId"], "email": email}
        tokens = {
            "uid": result["localId"],
            "idToken": result["idToken"],
            "refreshToken": result.get("refreshToken", ""),
            "expiresAt": time.time() + int(result.get("expiresIn", "3600")),
        }
        save_tokens(email, tokens)
        logger.info("OAuth login success: %s via %s", email, provider_id)
        return user

    def _exchange_code_for_token(self, provider_id: str, code: str, redirect_uri: str) -> dict | None:
        if provider_id == "google.com":
            client_id = self._config.get("google_client_id", "")
            client_secret = self._config.get("google_client_secret", "")
            token_url = "https://oauth2.googleapis.com/token"
            data = {
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }
        elif provider_id == "facebook.com":
            app_id = self._config.get("facebook_app_id", "")
            app_secret = self._config.get("facebook_app_secret", "")
            token_url = "https://graph.facebook.com/v19.0/oauth/access_token"
            data = {
                "code": code,
                "client_id": app_id,
                "client_secret": app_secret,
                "redirect_uri": redirect_uri,
            }
        elif provider_id == "apple.com":
            logger.warning("Apple token exchange requires JWT signing — not yet implemented")
            return None
        else:
            return None

        try:
            resp = requests.post(token_url, data=data, timeout=15)
            return resp.json()
        except requests.RequestException as e:
            logger.error("Token exchange failed for %s: %s", provider_id, e)
            return None

    @staticmethod
    def _find_free_port() -> int:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    # ── Token refresh ─────────────────────────────────────────────

    def _refresh_token(self) -> str | None:
        tokens = load_tokens()
        if not tokens or "refreshToken" not in tokens:
            return None
        data = {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refreshToken"],
        }
        url = f"https://securetoken.googleapis.com/v1/token?key={self._api_key}"
        try:
            resp = requests.post(url, data=data, timeout=15)
            body = resp.json()
            if "id_token" not in body:
                return None
            tokens["idToken"] = body["id_token"]
            tokens["expiresAt"] = time.time() + int(body.get("expires_in", "3600"))
            tokens["refreshToken"] = body.get("refresh_token", tokens["refreshToken"])
            save_tokens(get_stored_email(), tokens)
            return body["id_token"]
        except requests.RequestException:
            return None

    def _get_id_token(self) -> str | None:
        tokens = load_tokens()
        if not tokens:
            return None
        if time.time() < tokens.get("expiresAt", 0) - 60:
            return tokens.get("idToken")
        return self._refresh_token()

    # ── Session management ────────────────────────────────────────

    def logout(self) -> None:
        clear_tokens()
        logger.info("Logged out")

    def current_user(self) -> dict | None:
        email = get_stored_email()
        if not email:
            return None
        tokens = load_tokens()
        if not tokens:
            return self._mock_current(email)
        return {"uid": tokens.get("uid", ""), "email": email}

    def is_authenticated(self) -> bool:
        return get_stored_email() != "" or load_tokens() is not None

    # ── Mock fallback ─────────────────────────────────────────────

    def _mock_login(self, email: str) -> dict | None:
        if not email:
            return None
        uid = f"uid_{hash(email) % 100000}"
        save_tokens(email, {"uid": uid, "mock": True, "expiresAt": 9999999999})
        logger.info("Mock login: %s", email)
        return {"uid": uid, "email": email}

    def _mock_current(self, email: str) -> dict | None:
        if not email:
            return None
        return {"uid": f"uid_{hash(email) % 100000}", "email": email}


class _OAuthServer(BaseHTTPRequestHandler):
    def __init__(self, port: int, result: dict, *args, **kwargs):
        self._result = result
        self._port = port
        super().__init__(*args, **kwargs)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        code = params.get("code", [None])[0]
        if code:
            self._result["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Authorized. Close this tab.</h2></body></html>")
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Missing code")

    def log_message(self, format, *args):
        pass

    def wait_for_code(self, timeout: int = 120) -> None:
        start = time.time()
        while not self._result.get("code") and time.time() - start < timeout:
            time.sleep(0.1)
