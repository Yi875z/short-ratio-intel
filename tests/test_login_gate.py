"""ログインの入口が、設定の欠け・別人・未ログインのどれでも中身を見せないことを確かめる。"""
from __future__ import annotations

import time
from pathlib import Path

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
_OWNER = {"is_logged_in": True, "email": "owner@example.com", "iat": time.time()}
_DAY = 24 * 60 * 60
# 実装の一覧を使い回すと、実装から項目が消えても気づけないため、ここで書き並べる
_REQUIRED = ["redirect_uri", "cookie_secret", "client_id", "client_secret", "server_metadata_url", "allowed_email"]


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
    # 空のままだと AppTest は実行環境の secrets を読むため、必ず1項目は入れる
    app.secrets["unrelated"] = "x"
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


@pytest.mark.parametrize("email", ["other@example.com", "", None, "owner@example.com.evil.test", ["owner@example.com"]])
def test_other_account_is_refused(monkeypatch, email):
    app = _run(monkeypatch, _AUTH, {**_OWNER, "email": email})
    assert not _opened(app)
    assert app.error


@pytest.mark.parametrize("verified", [False, "false"])
def test_unverified_email_is_refused(monkeypatch, verified):
    assert not _opened(_run(monkeypatch, _AUTH, {**_OWNER, "email_verified": verified}))


def test_verified_email_can_open(monkeypatch):
    assert _opened(_run(monkeypatch, _AUTH, {**_OWNER, "email_verified": True}))


@pytest.mark.parametrize("age_days, opened", [(29.9, True), (30.1, False)])
def test_login_ends_30_days_after_identity_check(monkeypatch, age_days, opened):
    """開いたままの画面には Cookie の期限が効かないので、操作のたびに確かめる。"""
    app = _run(monkeypatch, _AUTH, {**_OWNER, "iat": time.time() - age_days * _DAY})
    assert _opened(app) == opened
    assert ([b.label for b in app.button] == ["ログイン"]) != opened


@pytest.mark.parametrize("iat", [None, "", "9999999999", True])
def test_login_without_a_usable_time_is_not_trusted(monkeypatch, iat):
    assert not _opened(_run(monkeypatch, _AUTH, {**_OWNER, "iat": iat}))


def test_missing_auth_section_stays_closed(monkeypatch):
    app = _run(monkeypatch, None, _OWNER)
    assert not _opened(app)
    assert "[auth]" in app.error[0].value


@pytest.mark.parametrize("key", _REQUIRED)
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
        ("redirect_uri", "/oauth2callback"),
        ("redirect_uri", "http://example.streamlit.app/oauth2callback"),
        ("redirect_uri", "https://example.streamlit.app/x/oauth2callback"),
        ("redirect_uri", "https://[broken/oauth2callback"),
        ("server_metadata_url", "http://team.cloudflareaccess.com/a/.well-known/openid-configuration"),
        ("server_metadata_url", "https://team.cloudflareaccess.com.evil.test/a/.well-known/openid-configuration"),
        ("server_metadata_url", "https://team.cloudflareaccess.com/a"),
        ("server_metadata_url", "https://[broken/.well-known/openid-configuration"),
    ],
)
def test_wrong_setting_stays_closed_without_showing_the_value(monkeypatch, key, value):
    app = _run(monkeypatch, {**_AUTH, key: value}, _OWNER)
    assert not _opened(app)
    assert key in app.error[0].value
    assert value not in app.error[0].value


@pytest.mark.parametrize(
    "uri",
    [
        "https://example.streamlit.app/oauth2callback",
        "https://example.streamlit.app/~/+/oauth2callback",
        "http://localhost:8501/oauth2callback",
    ],
)
def test_documented_redirect_uris_are_accepted(monkeypatch, uri):
    assert _opened(_run(monkeypatch, {**_AUTH, "redirect_uri": uri}, _OWNER))


def test_nested_provider_stays_closed(monkeypatch):
    """Streamlit は [auth.default] を優先し、検査していない接続先へ本人確認を頼んでしまう。"""
    other = {"client_id": "c", "client_secret": "s", "server_metadata_url": "https://evil.test/x"}
    app = _run(monkeypatch, {**_AUTH, "default": other}, _OWNER)
    assert not _opened(app)
    assert "auth.default" in app.error[0].value
    assert not app.button


def test_leftover_password_settings_do_not_block_the_new_login(monkeypatch):
    """切り替え中は、元に戻せるよう旧2項目を残しておく。"""
    assert _opened(_run(monkeypatch, {**_AUTH, "username": "u", "password_hash": "$2b$dummy"}, _OWNER))


def test_old_password_settings_do_not_open_the_app(monkeypatch):
    assert not _opened(_run(monkeypatch, {"username": "u", "password_hash": "$2b$dummy"}))


def _start_at(monkeypatch, flag, address):
    monkeypatch.setenv(app_module._LOCAL_NO_LOGIN_ENV, flag)
    original = app_module.st.get_option
    monkeypatch.setattr(
        app_module.st, "get_option", lambda key: address if key == "server.address" else original(key)
    )


def test_local_start_opens_only_when_auth_is_absent(monkeypatch):
    _start_at(monkeypatch, "1", "localhost")
    assert _opened(_run(monkeypatch))
    assert not _opened(_run(monkeypatch, _AUTH))
    assert not _opened(_run(monkeypatch, _without("client_id")))


@pytest.mark.parametrize(
    "flag, address",
    [("", "localhost"), ("0", "localhost"), ("true", "localhost"), ("1", None), ("1", ""), ("1", "0.0.0.0")],
)
def test_local_start_needs_both_the_flag_and_a_local_address(monkeypatch, flag, address):
    """公開側に合図が紛れ込んでも、ほかの端末から届く待受では開かない。"""
    _start_at(monkeypatch, flag, address)
    assert not _opened(_run(monkeypatch))


def test_start_batch_passes_both_conditions():
    batch = next(Path(app_module.__file__).parents[1].glob("*.bat")).read_text(encoding="utf-8")
    assert f"set {app_module._LOCAL_NO_LOGIN_ENV}=1" in batch
    assert "--server.address localhost" in batch
