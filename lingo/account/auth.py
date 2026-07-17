"""Клиент аутентификации — Firebase Auth REST API.

Поддерживает:
- Email/Password (регистрация + вход)
- Google OAuth
- Facebook OAuth
- Apple Sign-In

Mock-режим допустим только при явно установленной переменной окружения
``LINGO_ALLOW_MOCK_AUTH=1``. Beta/production никогда не создают фиктивный
аккаунт: это скрывало ошибки конфигурации и позволяло получить trial без
настоящей учётной записи.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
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
_FIREBASE_FALLBACK_API = "https://www.googleapis.com/identitytoolkit/v3/relyingparty"
_FIREBASE_FALLBACK_ENDPOINTS = {
    "signUp": "signupNewUser",
    "signInWithPassword": "verifyPassword",
    "sendOobCode": "getOobConfirmationCode",
    "lookup": "getAccountInfo",
    "signInWithIdp": "verifyAssertion",
}
_FIREBASE_TIMEOUT = (5, 12)

_PROVIDER_MAP = {
    "google.com": "google.com",
    "facebook.com": "facebook.com",
    "apple.com": "apple.com",
}

_AUTH_SUCCESS_FIELDS = ("localId", "idToken", "refreshToken")


def _firebase_error_code(message: object) -> str:
    """Return the stable Firebase code without its optional human detail."""
    text = str(message or "UNKNOWN_ERROR").strip()
    return text.split(" : ", 1)[0] or "UNKNOWN_ERROR"


def _get_config() -> dict:
    try:
        try:
            from lingo.config import secrets as cfg
        except ImportError:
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
            "website_url": getattr(cfg, "APP_WEBSITE_URL", ""),
            "environment": getattr(cfg, "APP_ENV", "development"),
            "functions_region": getattr(cfg, "FIREBASE_FUNCTIONS_REGION", "us-central1"),
        }
    except Exception:
        return {
            "api_key": "", "auth_domain": "", "project_id": "",
            "google_client_id": "", "google_client_secret": "",
            "facebook_app_id": "", "facebook_app_secret": "",
            "apple_client_id": "", "website_url": "",
            "environment": "development", "functions_region": "us-central1",
        }


class AuthClient:
    def __init__(self) -> None:
        self._config = _get_config()
        self._api_key = self._config.get("api_key", "")
        self._environment = str(self._config.get("environment", "development")).lower()
        self._session_email = ""
        self._session_tokens: dict | None = None
        self._is_mock = (
            not self._api_key
            and self._environment == "development"
            and os.environ.get("LINGO_ALLOW_MOCK_AUTH") == "1"
        )

    @property
    def is_configured(self) -> bool:
        """Whether this client can authenticate against a real Firebase project."""
        return bool(self._api_key and self._config.get("project_id") and self._config.get("auth_domain"))

    @property
    def configuration_error(self) -> str:
        if self.is_configured or self.is_mock:
            return ""
        return "Firebase is not configured for this build. Contact Lingo support."

    @property
    def is_mock(self) -> bool:
        return self._is_mock

    def _firebase_urls(self, endpoint: str) -> tuple[str, ...]:
        urls = [f"{_FIREBASE_API}:{endpoint}?key={self._api_key}"]
        fallback_endpoint = _FIREBASE_FALLBACK_ENDPOINTS.get(endpoint)
        if fallback_endpoint:
            urls.append(f"{_FIREBASE_FALLBACK_API}/{fallback_endpoint}?key={self._api_key}")
        return tuple(urls)

    def _firebase_post(self, endpoint: str, data: dict) -> dict | None:
        if self._is_mock:
            return None
        last_error = "NETWORK_ERROR"
        urls = self._firebase_urls(endpoint)
        for index, url in enumerate(urls):
            try:
                resp = requests.post(url, json=data, timeout=_FIREBASE_TIMEOUT)
            except requests.RequestException as error:
                logger.error(
                    "Firebase %s transport %s failed via route %s: %s",
                    endpoint,
                    type(error).__name__,
                    index + 1,
                    error,
                )
                last_error = "NETWORK_ERROR"
                continue
            try:
                body = resp.json()
            except ValueError:
                logger.error(
                    "Firebase %s returned non-JSON (HTTP %s) via route %s",
                    endpoint,
                    resp.status_code,
                    index + 1,
                )
                if resp.status_code == 429:
                    return {"error": "TOO_MANY_ATTEMPTS_TRY_LATER"}
                last_error = "SERVICE_UNAVAILABLE" if resp.status_code >= 500 else "INVALID_SERVER_RESPONSE"
                continue
            if not isinstance(body, dict):
                logger.error("Firebase %s returned unexpected JSON via route %s", endpoint, index + 1)
                last_error = "INVALID_SERVER_RESPONSE"
                continue
            if resp.status_code != 200:
                error = body.get("error", {})
                error_msg = error.get("message", "UNKNOWN_ERROR") if isinstance(error, dict) else error
                error_code = _firebase_error_code(error_msg)
                if resp.status_code >= 500:
                    logger.warning("Firebase %s server error via route %s: %s", endpoint, index + 1, error_code)
                    last_error = "SERVICE_UNAVAILABLE"
                    continue
                logger.warning("Firebase %s error: %s", endpoint, error_code)
                return {"error": error_code}
            return body
        return {"error": last_error}

    def _firebase_get(self, endpoint: str, data: dict) -> dict | None:
        """POST Firebase endpoints whose semantic operation is a lookup."""
        return self._firebase_post(endpoint, data)

    def _save_session(self, email: str, tokens: dict) -> None:
        """Keep fresh credentials available before slower OS persistence catches up."""
        self._session_email = email
        self._session_tokens = dict(tokens)
        save_tokens(email, tokens)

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
        if result is None:
            return {"error": "UNKNOWN_ERROR"}
        if "error" in result:
            return {"error": _firebase_error_code(result["error"])}
        if any(not result.get(field) for field in _AUTH_SUCCESS_FIELDS):
            logger.error("Firebase signInWithPassword response is missing required fields")
            return {"error": "INVALID_SERVER_RESPONSE"}

        user = {"uid": result["localId"], "email": result.get("email", email)}
        tokens = {
            "uid": result["localId"],
            "idToken": result["idToken"],
            "refreshToken": result["refreshToken"],
            "expiresAt": time.time() + int(result.get("expiresIn", "3600")),
        }
        self._save_session(email, tokens)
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
        if result is None:
            return {"error": "UNKNOWN_ERROR"}
        if "error" in result:
            return {"error": _firebase_error_code(result["error"])}
        if any(not result.get(field) for field in _AUTH_SUCCESS_FIELDS):
            logger.error("Firebase signUp response is missing required fields")
            return {"error": "INVALID_SERVER_RESPONSE"}

        user = {"uid": result["localId"], "email": result.get("email", email)}
        tokens = {
            "uid": result["localId"],
            "idToken": result["idToken"],
            "refreshToken": result["refreshToken"],
            "expiresAt": time.time() + int(result.get("expiresIn", "3600")),
        }
        self._save_session(email, tokens)
        logger.info("Registration success: %s", email)
        return user

    def send_email_verification(self) -> bool:
        """Ask Firebase Auth to send its standard verification-link email.

        The Spark beta intentionally does not call a custom mail backend.  The
        ID token identifies the newly registered user, while Firebase keeps
        delivery, abuse controls and the verification action server-side.
        """
        if self._is_mock:
            return True
        token = self._get_id_token()
        if not token:
            return False
        payload: dict[str, str] = {"requestType": "VERIFY_EMAIL", "idToken": token}
        website_url = str(self._config.get("website_url", "")).strip()
        if website_url:
            payload["continueUrl"] = website_url
        result = self._firebase_post("sendOobCode", payload)
        return result is not None and "error" not in result

    def is_email_verified(self) -> bool:
        """Refresh and read the authoritative Firebase email-verification state."""
        if self._is_mock:
            return True
        token = self._get_id_token()
        if not token:
            return False
        result = self._firebase_get("lookup", {"idToken": token})
        users = result.get("users", []) if result else []
        return bool(users and users[0].get("emailVerified"))

    def send_password_reset(self, email: str) -> bool:
        if self._is_mock:
            return True
        result = self._firebase_post("sendOobCode", {"requestType": "PASSWORD_RESET", "email": email})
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

        if provider_id == "google.com" and not self._config.get("google_client_id", "").strip():
            logger.error("Google OAuth cannot start: Desktop OAuth client ID is not configured")
            return {"error": "OAUTH_CLIENT_NOT_CONFIGURED"}

        server_result: dict = {}
        # Let the OS select and reserve the loopback port atomically. Finding a
        # free port first leaves a race window in which another process can take it.
        server = _OAuthServer(0, server_result)
        redirect_uri = f"http://localhost:{server.server_port}"
        verifier = secrets.token_urlsafe(64) if provider_id == "google.com" else ""
        auth_url = self._build_oauth_url(provider_id, redirect_uri, verifier)
        if not auth_url:
            server.server_close()
            return {"error": "OAUTH_CONFIGURATION_ERROR"}

        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            if not webbrowser.open(auth_url, new=1, autoraise=True):
                logger.error("Could not open the system browser for %s OAuth", provider_id)
                return {"error": "OAUTH_BROWSER_UNAVAILABLE"}
            server.wait_for_code(timeout=120)
        finally:
            server.shutdown()
            server.server_close()

        callback_error = server_result.get("error")
        if callback_error:
            logger.warning("OAuth callback failed for %s: %s", provider_id, callback_error)
            return {"error": "OAUTH_CANCELLED"}

        code = server_result.get("code")
        if not code:
            logger.warning("OAuth flow cancelled or timed out for %s", provider_id)
            return {"error": "OAUTH_TIMEOUT"}

        return self._exchange_oauth_code(provider_id, code, redirect_uri, verifier) or {"error": "OAUTH_EXCHANGE_FAILED"}

    def _build_oauth_url(self, provider_id: str, redirect_uri: str, verifier: str = "") -> str | None:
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
            if verifier:
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
                params.update({"code_challenge": challenge, "code_challenge_method": "S256"})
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

    def _exchange_oauth_code(self, provider_id: str, code: str, redirect_uri: str, verifier: str = "") -> dict | None:
        token_data = self._exchange_code_for_token(provider_id, code, redirect_uri, verifier)
        if not token_data:
            return {"error": "OAUTH_TOKEN_EXCHANGE_FAILED"}

        id_token = token_data.get("id_token") or token_data.get("access_token")
        if not id_token:
            logger.warning("No id_token from %s", provider_id)
            return {"error": "OAUTH_ID_TOKEN_MISSING"}

        request_uri = self._firebase_oauth_request_uri()
        if not request_uri:
            logger.error("Firebase Auth domain is unavailable for OAuth exchange")
            return {"error": "OAUTH_AUTH_DOMAIN_NOT_CONFIGURED"}

        # This is the return URI checked by Firebase, rather than the Google
        # loopback callback above.  New Firebase projects do not implicitly
        # authorise localhost, so sending ``http://localhost`` here makes an
        # otherwise successful native Google login fail with UNAUTHORIZED_DOMAIN.
        # The configured Firebase Auth domain is authorised by the project and
        # is stable across every user machine.
        data = {
            "postBody": urllib.parse.urlencode({"id_token": id_token, "providerId": provider_id}),
            "requestUri": request_uri,
            "returnSecureToken": True,
            "returnIdpCredential": True,
        }
        result = self._firebase_post("signInWithIdp", data)
        if result is None or "error" in result:
            error = str((result or {}).get("error", "OAUTH_FIREBASE_EXCHANGE_FAILED"))
            logger.warning("Firebase OAuth sign-in failed for %s: %s", provider_id, error)
            return {"error": _firebase_error_code(error)}

        email = result.get("email", f"oauth_{provider_id}")
        user = {"uid": result["localId"], "email": email}
        tokens = {
            "uid": result["localId"],
            "idToken": result["idToken"],
            "refreshToken": result.get("refreshToken", ""),
            "expiresAt": time.time() + int(result.get("expiresIn", "3600")),
        }
        self._save_session(email, tokens)
        logger.info("OAuth login success: %s via %s", email, provider_id)
        return user

    def _firebase_oauth_request_uri(self) -> str | None:
        """Return Firebase's authorised HTTPS domain for an IdP assertion.

        Google still redirects the browser to a temporary loopback listener.
        Firebase only receives the resulting assertion and requires an
        independently authorised request URI at this stage.
        """
        configured_domain = str(self._config.get("auth_domain", "")).strip()
        if not configured_domain:
            return None

        candidate = configured_domain if "://" in configured_domain else f"https://{configured_domain}"
        parsed = urllib.parse.urlparse(candidate)
        if parsed.scheme != "https" or not parsed.netloc:
            return None
        return urllib.parse.urlunparse(("https", parsed.netloc, "", "", "", ""))

    def _exchange_code_for_token(self, provider_id: str, code: str, redirect_uri: str, verifier: str = "") -> dict | None:
        if provider_id == "google.com":
            client_id = self._config.get("google_client_id", "")
            client_secret = self._config.get("google_client_secret", "").strip()
            token_url = "https://oauth2.googleapis.com/token"
            data = {
                "code": code,
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }
            # PKCE protects the authorization code. Some Google Desktop OAuth
            # clients additionally require their client credential at the
            # token endpoint. It is read only from the ignored local config,
            # never logged, and is sent only to Google's HTTPS endpoint.
            if client_secret:
                data["client_secret"] = client_secret
            if verifier:
                data["code_verifier"] = verifier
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
            resp = requests.post(token_url, data=data, timeout=(10, 30))
            payload = resp.json()
            if not resp.ok or not isinstance(payload, dict):
                logger.warning("OAuth token exchange failed for %s (HTTP %s): %s", provider_id, resp.status_code, payload)
                return None
            return payload
        except (requests.RequestException, ValueError) as e:
            logger.error("Token exchange failed for %s: %s", provider_id, e)
            return None

    # ── Token refresh ─────────────────────────────────────────────

    def _refresh_token(self) -> str | None:
        tokens = self._session_tokens or load_tokens()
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
            email = self._session_email or get_stored_email()
            self._save_session(email, tokens)
            return body["id_token"]
        except requests.RequestException:
            return None

    def _get_id_token(self) -> str | None:
        tokens = self._session_tokens or load_tokens()
        if not tokens:
            return None
        if self._session_tokens is None:
            self._session_tokens = dict(tokens)
        if time.time() < tokens.get("expiresAt", 0) - 60:
            return tokens.get("idToken")
        return self._refresh_token()

    def get_id_token(self) -> str | None:
        """Return a current Firebase ID token for authenticated app services."""
        if self._is_mock:
            return None
        return self._get_id_token()

    # ── Session management ────────────────────────────────────────

    def logout(self) -> None:
        self._session_email = ""
        self._session_tokens = None
        clear_tokens()
        logger.info("Logged out")

    def current_user(self) -> dict | None:
        email = self._session_email or get_stored_email()
        if not email:
            return None
        tokens = load_tokens()
        if not tokens:
            return self._mock_current(email)
        return {"uid": tokens.get("uid", ""), "email": email}

    def is_authenticated(self) -> bool:
        return bool(self._session_email or self._session_tokens or get_stored_email() or load_tokens())

    # ── Mock fallback ─────────────────────────────────────────────

    def _mock_login(self, email: str) -> dict | None:
        if not email:
            return None
        uid = f"uid_{hash(email) % 100000}"
        self._save_session(email, {"uid": uid, "mock": True, "expiresAt": 9999999999})
        logger.info("Mock login: %s", email)
        return {"uid": uid, "email": email}

    def _mock_current(self, email: str) -> dict | None:
        if not email:
            return None
        return {"uid": f"uid_{hash(email) % 100000}", "email": email}


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        code = params.get("code", [None])[0]
        error = params.get("error", [None])[0]
        if code:
            self.server.result["code"] = code  # type: ignore[attr-defined]
            self.server.completed.set()  # type: ignore[attr-defined]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Authorized. Close this tab.</h2></body></html>")
        elif error:
            self.server.result["error"] = error  # type: ignore[attr-defined]
            self.server.completed.set()  # type: ignore[attr-defined]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Authorization was cancelled. You can close this tab.</h2></body></html>")
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Missing code")

    def log_message(self, format, *args):
        pass


class _OAuthServer(HTTPServer):
    """Small loopback callback server for OAuth native-app flow."""
    def __init__(self, port: int, result: dict):
        from threading import Event
        self.result = result
        self.completed = Event()
        super().__init__(("127.0.0.1", port), _OAuthCallbackHandler)

    def wait_for_code(self, timeout: int = 120) -> None:
        self.completed.wait(timeout)
