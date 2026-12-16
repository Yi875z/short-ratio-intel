"""日経VIの解析・配置ロジックの決定論テスト（ネットワーク非依存）。"""
import io
import urllib.request

import pytest

from src.macro_context.market_quotes import (
    Quote,
    _fetch_nikkei_vi_quote,
    _insert_nikkei_vi,
    _parse_smd_number,
)


def test_parse_smd_number_handles_comma_percent_and_blank():
    assert _parse_smd_number("29.70") == 29.70
    assert _parse_smd_number("-20.50%") == -20.50
    assert _parse_smd_number("1,234.5") == 1234.5
    assert _parse_smd_number("") is None
    assert _parse_smd_number(None) is None
    assert _parse_smd_number("—") is None
    assert _parse_smd_number("NaN") is None
    assert _parse_smd_number("inf") is None


def _q(label, ticker, category="金利・リスク"):
    return Quote(label=label, ticker=ticker, category=category, unit="", ok=True)


def test_insert_nikkei_vi_goes_right_after_vix():
    vi = _q("日経VI", "NKVI")
    daily = [
        _q("米10年金利", "811"),
        _q("VIX恐怖指数", "^VIX"),
        _q("WTI原油", "921"),
    ]
    out = _insert_nikkei_vi(daily, vi)
    labels = [q.label for q in out]
    assert labels == ["米10年金利", "VIX恐怖指数", "日経VI", "WTI原油"]


def test_insert_nikkei_vi_appends_when_vix_absent():
    vi = _q("日経VI", "NKVI")
    daily = [_q("日経平均(現物)", "111", category="日本株")]
    out = _insert_nikkei_vi(daily, vi)
    assert out[-1].label == "日経VI"
    assert len(out) == 2


@pytest.mark.parametrize("rows, value, change_text", [
    # 未来の日付・休場日（12/13 は日曜）の行は採用しない
    ([("2099年1月5日", "99.0"), ("2026年12月15日", "31.86"), ("2026年12月14日", "32.25"),
      ("2026年12月13日", "10.0")], 31.86, "-0.39 (-1.21%)"),
    # 前営業日の行が無ければ、表の前日比の欄は信用せず未取得にする
    ([("2026年12月15日", "31.86"), ("2026年12月11日", "30.00")], 31.86, "—"),
])
def test_nikkei_vi_uses_only_settled_sessions(monkeypatch, rows, value, change_text):
    head = "".join(f"<th>{h}</th>" for h in ("日付", "日経VI", "前日比", "前日比％"))
    body = "".join(f"<tr><td>{d}</td><td>{v}</td><td>+9.99</td><td>+9.99%</td></tr>" for d, v in rows)
    html = f"<table><tr>{head}</tr>{body}</table>"
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: io.BytesIO(html.encode("utf-8")))
    quote = _fetch_nikkei_vi_quote()
    assert quote.value == value and quote.change_text == change_text and quote.as_of == "2026-12-15"


@pytest.mark.parametrize("bad", ["NaN", "0", "-5.00", "—"])
def test_impossible_nikkei_vi_is_reported_as_missing(monkeypatch, bad):
    head = "".join(f"<th>{h}</th>" for h in ("日付", "日経VI", "前日比", "前日比％"))
    body = "".join(f"<tr><td>{d}</td><td>{v}</td><td></td><td></td></tr>"
                   for d, v in (("2026年12月15日", bad), ("2026年12月14日", "32.25")))
    html = f"<table><tr>{head}</tr>{body}</table>"
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: io.BytesIO(html.encode("utf-8")))
    quote = _fetch_nikkei_vi_quote()
    assert not quote.ok and quote.value is None and "2026-12-15" in quote.error
