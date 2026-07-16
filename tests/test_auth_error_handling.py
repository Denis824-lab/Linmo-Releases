from __future__ import annotations

from lingo.account.auth import AuthClient
from lingo.ui.dialogs.login_dialog import _auth_error_key


class _Response:
    status_code = 502
    headers = {"content-type": "text/html"}

    @staticmethod
    def json():
        raise ValueError("not json")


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
        return _Response()

    monkeypatch.setattr("lingo.account.auth.requests.post", post)

    client._firebase_post("signUp", {})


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


def test_error_messages_are_specific_to_auth_operation() -> None:
    assert _auth_error_key("EMAIL_EXISTS", "register") == "login.error_exists"
    assert _auth_error_key("INVALID_EMAIL", "register") == "login.error_invalid_email"
    assert _auth_error_key("NETWORK_ERROR", "register") == "login.error_network"
    assert _auth_error_key("INVALID_SERVER_RESPONSE", "register") == "login.error_server"
    assert _auth_error_key("UNKNOWN_ERROR", "register") == "login.error_register_failed"
    assert _auth_error_key("UNKNOWN_ERROR", "login") == "login.error_login_failed"
