from __future__ import annotations

import requests

from lingo.account.auth import AuthClient
from lingo.ui.dialogs.login_dialog import _auth_error_key


class _Response:
    status_code = 502
    headers = {"content-type": "text/html"}

    @staticmethod
    def json():
        raise ValueError("not json")


class _JsonResponse:
    headers = {"content-type": "application/json"}

    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


def _client(monkeypatch) -> AuthClient:
    monkeypatch.setattr(
        "lingo.account.auth._get_config",
        lambda: {"api_key": "public-test-key", "environment": "beta"},
    )
    return AuthClient()


def test_non_json_firebase_response_becomes_service_error(monkeypatch) -> None:
    client = _client(monkeypatch)
    monkeypatch.setattr("lingo.account.auth.requests.post", lambda *args, **kwargs: _Response())

    assert client._firebase_post("signUp", {}) == {"error": "SERVICE_UNAVAILABLE"}


def test_firebase_auth_uses_rest_action_separator(monkeypatch) -> None:
    client = _client(monkeypatch)

    def post(url, **kwargs):
        assert "/v1/accounts:signUp?key=" in url
        return _JsonResponse(400, {"error": {"message": "INVALID_EMAIL"}})

    monkeypatch.setattr("lingo.account.auth.requests.post", post)

    assert client._firebase_post("signUp", {}) == {"error": "INVALID_EMAIL"}


def test_firebase_falls_back_to_googleapis_route_after_timeout(monkeypatch) -> None:
    client = _client(monkeypatch)
    urls: list[str] = []

    def post(url, **kwargs):
        urls.append(url)
        if len(urls) == 1:
            raise requests.Timeout("primary route stalled")
        return _JsonResponse(400, {"error": {"message": "INVALID_EMAIL"}})

    monkeypatch.setattr("lingo.account.auth.requests.post", post)

    assert client._firebase_post("signUp", {}) == {"error": "INVALID_EMAIL"}
    assert "/v1/accounts:signUp?key=" in urls[0]
    assert "/v3/relyingparty/signupNewUser?key=" in urls[1]


def test_registration_preserves_backend_error(monkeypatch) -> None:
    client = _client(monkeypatch)
    monkeypatch.setattr(client, "_firebase_post", lambda *args: {"error": "WEAK_PASSWORD : details"})

    assert client.register("person@example.com", "short") == {"error": "WEAK_PASSWORD"}


def test_login_preserves_backend_error(monkeypatch) -> None:
    client = _client(monkeypatch)
    monkeypatch.setattr(client, "_firebase_post", lambda *args: {"error": "TOO_MANY_ATTEMPTS_TRY_LATER"})

    assert client.login("person@example.com", "password") == {
        "error": "TOO_MANY_ATTEMPTS_TRY_LATER"
    }


def test_email_verification_uses_fresh_session_token_before_persistence(monkeypatch) -> None:
    client = _client(monkeypatch)
    responses = iter(
        (
            {
                "localId": "uid-1",
                "email": "person@example.com",
                "idToken": "fresh-id-token",
                "refreshToken": "refresh-token",
                "expiresIn": "3600",
            },
            {"users": [{"emailVerified": True}]},
        )
    )
    monkeypatch.setattr(client, "_firebase_post", lambda *args: next(responses))
    monkeypatch.setattr("lingo.account.auth.save_tokens", lambda *args: None)
    monkeypatch.setattr("lingo.account.auth.load_tokens", lambda: None)

    assert client.login("person@example.com", "password") == {
        "uid": "uid-1",
        "email": "person@example.com",
    }
    assert client.is_email_verified() is True


def test_google_oauth_reports_missing_desktop_client_id(monkeypatch) -> None:
    client = _client(monkeypatch)

    assert client.login_with_google() == {"error": "OAUTH_CLIENT_NOT_CONFIGURED"}


def test_google_oauth_token_exchange_sends_configured_client_secret(monkeypatch) -> None:
    monkeypatch.setattr(
        "lingo.account.auth._get_config",
        lambda: {
            "api_key": "public-test-key",
            "google_client_id": "desktop-client.apps.googleusercontent.com",
            "google_client_secret": "local-desktop-credential",
            "environment": "beta",
        },
    )
    client = AuthClient()
    captured: dict[str, object] = {}

    class _TokenResponse:
        ok = True
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {"id_token": "google-token"}

    def post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return _TokenResponse()

    monkeypatch.setattr("lingo.account.auth.requests.post", post)

    assert client._exchange_code_for_token("google.com", "code", "http://localhost:42100", "verifier") == {
        "id_token": "google-token"
    }
    assert captured["url"] == "https://oauth2.googleapis.com/token"
    assert captured["data"] == {
        "code": "code",
        "client_id": "desktop-client.apps.googleusercontent.com",
        "client_secret": "local-desktop-credential",
        "redirect_uri": "http://localhost:42100",
        "grant_type": "authorization_code",
        "code_verifier": "verifier",
    }


def test_google_oauth_token_exchange_omits_blank_client_secret(monkeypatch) -> None:
    monkeypatch.setattr(
        "lingo.account.auth._get_config",
        lambda: {
            "api_key": "public-test-key",
            "google_client_id": "desktop-client.apps.googleusercontent.com",
            "google_client_secret": "   ",
            "environment": "beta",
        },
    )
    client = AuthClient()
    captured: dict[str, object] = {}

    class _TokenResponse:
        ok = True
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {"id_token": "google-token"}

    monkeypatch.setattr(
        "lingo.account.auth.requests.post",
        lambda _url, **kwargs: captured.update(kwargs) or _TokenResponse(),
    )

    client._exchange_code_for_token("google.com", "code", "http://localhost:42100", "verifier")

    assert "client_secret" not in captured["data"]


def test_google_oauth_uses_authorized_firebase_domain_for_firebase_exchange(monkeypatch) -> None:
    monkeypatch.setattr(
        "lingo.account.auth._get_config",
        lambda: {
            "api_key": "public-test-key",
            "auth_domain": "lingo-production-da31c.firebaseapp.com",
            "environment": "beta",
        },
    )
    client = AuthClient()
    seen: dict[str, object] = {}

    monkeypatch.setattr(client, "_exchange_code_for_token", lambda *args: {"id_token": "google-token"})
    monkeypatch.setattr(client, "_firebase_post", lambda endpoint, data: seen.update(endpoint=endpoint, data=data) or {
        "localId": "uid-1", "idToken": "firebase-token", "refreshToken": "refresh-token", "email": "person@example.com"
    })
    monkeypatch.setattr(client, "_save_session", lambda *args: None)

    assert client._exchange_oauth_code("google.com", "code", "http://localhost:42100", "verifier") == {
        "uid": "uid-1", "email": "person@example.com"
    }
    assert seen["endpoint"] == "signInWithIdp"
    assert seen["data"]["requestUri"] == "https://lingo-production-da31c.firebaseapp.com"
    assert seen["data"]["postBody"] == "id_token=google-token&providerId=google.com"


def test_google_oauth_rejects_invalid_firebase_auth_domain(monkeypatch) -> None:
    client = _client(monkeypatch)

    assert client._firebase_oauth_request_uri() is None


def test_error_messages_are_specific_to_auth_operation() -> None:
    assert _auth_error_key("EMAIL_EXISTS", "register") == "login.error_exists"
    assert _auth_error_key("INVALID_EMAIL", "register") == "login.error_invalid_email"
    assert _auth_error_key("NETWORK_ERROR", "register") == "login.error_network"
    assert _auth_error_key("INVALID_SERVER_RESPONSE", "register") == "login.error_server"
    assert _auth_error_key("UNKNOWN_ERROR", "register") == "login.error_register_failed"
    assert _auth_error_key("UNKNOWN_ERROR", "login") == "login.error_login_failed"
