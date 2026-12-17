"""市場データのカード表示。前日比が未取得なのに、上昇に見える矢印を出さない。"""
import pytest
from streamlit.proto.Metric_pb2 import Metric
from streamlit.testing.v1 import AppTest

import app.streamlit_app as app_module
from src.macro_context import market_quotes as mq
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


def _cme(**kwargs):
    label, ticker, category, unit = mq.MARKET_INSTRUMENTS[0]
    return Quote(label=label, ticker=ticker, category=category, unit=unit, **kwargs)


@pytest.mark.parametrize("cme, guided", [
    (_cme(value=58050.0, change=1.0, change_pct=1.0, ok=True), True),
    (_cme(error="x"), False),  # 取れていない値は案内しない
])
def test_osaka_futures_is_a_note_instead_of_a_failed_card(monkeypatch, cme, guided):
    """配信停止の大取は、故障に見えるカードを出さずに理由を書く。"""
    topix = Quote("TOPIX", "TOPIX", "日本株", "pt", 3748.34, 1.0, 1.0, True)
    other = Quote("ドル円", "JPY=X", "為替", "円", 160.0, 1.0, 1.0, True)
    monkeypatch.setattr(app_module, "_cached_market_quotes",
                        lambda: ("2026-12-17 01:06", [mq._osaka_futures_unavailable(), cme, topix, other]))
    monkeypatch.setattr(app_module, "_cached_nt_ratio_history", lambda period: None)
    app = AppTest.from_function(_page).run(timeout=30)
    assert not app.exception
    assert [m.label for m in app.metric] == [cme.label, "TOPIX", "ドル円"]
    notes = [c.value for c in app.caption if "大取" in c.value]
    assert len(notes) == 1 and "配信停止のため表示していません" in notes[0]
    assert ("CME円建 を参照" in notes[0]) == guided


def test_osaka_futures_stays_unfetched_for_the_ai_report(monkeypatch):
    """画面から外しても、AIには未取得と伝え続ける。"""
    monkeypatch.setattr(mq, "_quote_from_instrument", lambda item: Quote(*item, error="x"))
    monkeypatch.setattr(mq, "_fetch_nikkei_vi_quote", lambda: Quote("日経VI", "NKVI", "金利・リスク", "", error="x"))
    assert [q.ok for q in mq.fetch_quotes() if q.ticker == app_module._OSAKA_FUTURES_TICKER] == [False]


def test_card_numbers_do_not_follow_the_dark_theme(monkeypatch):
    """背景を白に固定しているので、数字の色も固定する（暗い配色で白地に白になった）。"""
    css = []
    monkeypatch.setattr(app_module.st, "markdown", lambda body, **_: css.append(body))
    app_module._apply_style()
    rule = css[0].split('div[data-testid="stMetricValue"] {')[1].split("}")[0]
    assert "color: #31333f;" in rule


def test_card_delta_and_help_icon_stay_readable_on_white(monkeypatch):
    """Streamlit 1.56 は前日比を淡色、説明マークを白で描き、白いカードの上で読めなかった。"""
    css = []
    monkeypatch.setattr(app_module.st, "markdown", lambda body, **_: css.append(body))
    app_module._apply_style()
    delta = css[0].split('div[data-testid="stMetricDelta"] > * {')[1].split("}")[0]
    assert "filter: brightness(0.55);" in delta
    # 1.68 は背景を濃い色で塗るので、文字だけ暗くすると埋もれる
    chip = css[0].split('div[data-testid="stMetricDelta"] {')[1].split("}")[0]
    assert "background: transparent !important;" in chip
    icon = css[0].split('[data-testid="stTooltipIcon"] svg {')[1].split("}")[0]
    assert "!important" in icon
