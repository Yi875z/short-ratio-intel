"""ログインの入口が、設定の欠け・別人・未ログインのどれでも中身を見せないことを確かめる。"""
from __future__ import annotations

import pytest
from streamlit.testing.v1 import AppTest

import app.streamlit_app as app_module

_AUTH = {
    "redirect_uri": "https://example.streamlit.app/oauth2callback",
    "cookie_secret": "x" * 64,
    "client_id": "dummy-client",
    "client_secret": "dummy-secret-value",
    "server_metadata_url": (
        "https://team.cloudflareaccess.com/cdn-cgi/access/sso/oidc/dummy-client/.well-known/openid-configuration"
    ),
    "allowed_email": "owner@example.com",
}
_OWNER = {"is_logged_in": True, "email": "owner@example.com"}


def _page():
    import app.streamlit_app as app_module

    app_module.main()


@pytest.fixture(autouse=True)
def _inside(monkeypatch):
    """入口より先へ進んだら目印を出す。環境の合図は既定で外しておく。"""
    monkeypatch.delenv(app_module._LOCAL_NO_LOGIN_ENV, raising=False)
    monkeypatch.setattr(app_module, "_sidebar", lambda: app_module.st.text("中身") and None)


def _run(monkeypatch, auth=None, user=None):
    monkeypatch.setattr(app_module.st, "user", user or {})
    app = AppTest.from_function(_page)
    if auth is not None:
        app.secrets["auth"] = auth
    app.run(timeout=30)
    assert not app.exception
    return app


def _opened(app) -> bool:
    return "中身" in [t.value for t in app.text]


def _without(key):
    return {k: v for k, v in _AUTH.items() if k != key}


def test_owner_can_open(monkeypatch):
    assert _opened(_run(monkeypatch, _AUTH, _OWNER))


def test_email_is_compared_ignoring_case_and_spaces(monkeypatch):
    assert _opened(_run(monkeypatch, _AUTH, {**_OWNER, "email": " Owner@Example.com "}))


@pytest.mark.parametrize("user", [{}, {"is_logged_in": False}, {**_OWNER, "is_logged_in": False}])
def test_visitor_sees_only_the_login_button(monkeypatch, user):
    app = _run(monkeypatch, _AUTH, user)
    assert not _opened(app)
    assert [b.label for b in app.button] == ["ログイン"]


@pytest.mark.parametrize("email", ["other@example.com", "", None, "owner@example.com.evil.test"])
def test_other_account_is_refused(monkeypatch, email):
    app = _run(monkeypatch, _AUTH, {"is_logged_in": True, "email": email})
    assert not _opened(app)
    assert app.error


def test_missing_auth_section_stays_closed(monkeypatch):
    app = _run(monkeypatch, None, _OWNER)
    assert not _opened(app)
    assert "[auth]" in app.error[0].value


@pytest.mark.parametrize("key", app_module._LOGIN_SETTING_KEYS)
@pytest.mark.parametrize("value", [None, "", "  ", "(ここに貼る)"])
def test_incomplete_setting_stays_closed(monkeypatch, key, value):
    auth = _without(key) if value is None else {**_AUTH, key: value}
    app = _run(monkeypatch, auth, _OWNER)
    assert not _opened(app)
    assert key in app.error[0].value
    assert not app.button


@pytest.mark.parametrize(
    "key, value",
    [
        ("cookie_secret", "short"),
        ("redirect_uri", "https://example.streamlit.app/"),
        ("server_metadata_url", "https://accounts.google.com/.well-known/openid-configuration"),
        ("server_metadata_url", "http://team.cloudflareaccess.com/x"),
        ("server_metadata_url", "https://team.cloudflareaccess.com.evil.test/x"),
    ],
)
def test_wrong_setting_stays_closed_without_showing_the_value(monkeypatch, key, value):
    app = _run(monkeypatch, {**_AUTH, key: value}, _OWNER)
    assert not _opened(app)
    assert key in app.error[0].value
    assert value not in app.error[0].value


def test_old_password_settings_do_not_open_the_app(monkeypatch):
    assert not _opened(_run(monkeypatch, {"username": "u", "password_hash": "$2b$dummy"}))


def test_local_flag_opens_only_when_auth_is_absent(monkeypatch):
    monkeypatch.setenv(app_module._LOCAL_NO_LOGIN_ENV, "1")
    assert _opened(_run(monkeypatch))
    assert not _opened(_run(monkeypatch, _AUTH))
    assert not _opened(_run(monkeypatch, _without("client_id")))


@pytest.mark.parametrize("value", ["", "0", "true"])
def test_local_flag_needs_the_exact_value(monkeypatch, value):
    monkeypatch.setenv(app_module._LOCAL_NO_LOGIN_ENV, value)
    assert not _opened(_run(monkeypatch))
