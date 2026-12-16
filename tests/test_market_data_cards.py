"""市場データのカード表示。前日比が未取得なのに、上昇に見える矢印を出さない。"""
import pytest
from streamlit.proto.Metric_pb2 import Metric
from streamlit.testing.v1 import AppTest

import app.streamlit_app as app_module
from src.macro_context.market_quotes import Quote

_NOTE = "前日比は未取得"


def _page():
    import app.streamlit_app as app_module

    app_module._render_market_data_tab()


def _run(monkeypatch, quotes):
    monkeypatch.setattr(app_module, "_cached_market_quotes", lambda: ("2026-12-16 17:20", quotes))
    monkeypatch.setattr(app_module, "_cached_nt_ratio_history", lambda period: None)
    app = AppTest.from_function(_page).run(timeout=30)
    assert not app.exception
    for column in app.columns:  # 注記は、前日比が未取得のカードと同じ列にだけ出す
        noted = _NOTE in [c.value for c in column.caption]
        assert noted == (column.metric[0].value != "取得失敗" and not column.metric[0].delta)
    return [m.proto for m in app.metric], [c.value for c in app.caption].count(_NOTE)


def _quote(**kwargs):
    return Quote(label="x", ticker="x", category="日本株", unit="", **kwargs)


@pytest.mark.parametrize("change", [None, float("nan")])
def test_missing_change_has_no_arrow_and_is_noted(monkeypatch, change):
    cards, notes = _run(monkeypatch, [_quote(value=58135.0, change=change, change_pct=change, ok=True)])
    assert (cards[0].body, cards[0].delta, cards[0].direction) == ("58,135.00", "", Metric.NONE)
    assert notes == 1


def test_known_changes_keep_their_arrow(monkeypatch):
    cards, notes = _run(monkeypatch, [
        _quote(value=100.0, change=1.0, change_pct=1.0, ok=True),
        _quote(value=100.0, change=-1.0, change_pct=-1.0, ok=True),
        _quote(value=100.0, change=0.0, change_pct=0.0, ok=True),
    ])
    assert [c.direction for c in cards] == [Metric.UP, Metric.DOWN, Metric.UP]
    assert [c.color for c in cards] == [Metric.GREEN, Metric.RED, Metric.GREEN]
    assert notes == 0


def test_failed_quote_is_not_described_as_missing_change(monkeypatch):
    cards, notes = _run(monkeypatch, [
        _quote(value=1.0, ok=True, change=1.0, change_pct=1.0), _quote(error="x"), _quote(value=1.0, ok=True),
    ])
    assert (cards[1].body, cards[1].delta, cards[1].direction) == ("取得失敗", "", Metric.NONE)
    assert notes == 1
