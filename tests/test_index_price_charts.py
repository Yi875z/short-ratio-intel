"""
日経平均・TOPIX チャート（空売りチャートの直下に併置）の決定論テスト。ネットワーク非依存。

TOPIX は無料・認証不要の範囲に四本値が存在しない（2026-08-25 調査）。
「TOPIX は必ずライン」「四本値が無ければ日経もラインへ落ちる」を壊さないことを固定する。
"""
import pandas as pd

import src.data_fetcher.us_price_client as us_price_client
import src.macro_context.market_quotes as mq
from app.streamlit_app import (
    add_ema_columns,
    build_nikkei_figure,
    build_topix_figure,
    clip_to_window,
    missing_index_note,
    usable_ema_periods,
)


def _close_frame():
    """_fetch_nikkei_topix() が返す形（date/nikkei/topix/nt_ratio）"""
    return pd.DataFrame({
        "date": pd.to_datetime(["2026-08-18", "2026-08-19", "2026-08-20", "2026-08-21"]),
        "nikkei": [65000.0, 65300.0, 66216.79, 66016.36],
        "topix": [4000.0, 4012.31, 4059.73, 4067.29],
        "nt_ratio": [16.25, 16.27, 16.31, 16.23],
    })


def _ohlc_frame():
    return pd.DataFrame({
        "date": pd.to_datetime(["2026-08-20", "2026-08-21"]),
        "open": [65300.0, 66200.0],
        "high": [66300.0, 66400.0],
        "low": [65200.0, 65900.0],
        "close": [66216.79, 66016.36],
    })


def _trace_types(fig):
    return [type(trace).__name__ for trace in fig.data]


def _stub_yahoo(monkeypatch, bars, market="2026-08-21 15:45"):
    """UsPriceClient を差し替える。bars: [(日付, 始値, 高値, 安値, 終値)]"""
    def ts(text):
        return int(pd.Timestamp(text, tz="Asia/Tokyo").timestamp())

    keys = ("open", "high", "low", "close")
    payload = {"chart": {"result": [{
        "meta": {
            "gmtoffset": 32400, "exchangeTimezoneName": "Asia/Tokyo",
            "regularMarketTime": ts(market), "regularMarketPrice": 66016.36,
            "currentTradingPeriod": {"regular": {
                "start": ts("2026-08-21 09:00"), "end": ts("2026-08-21 15:30")}},
        },
        "timestamp": [ts(f"{bar[0]} 09:00") for bar in bars],
        "indicators": {"quote": [{key: [bar[i + 1] for bar in bars] for i, key in enumerate(keys)}]},
    }]}} if bars else None
    requested = []

    class Client:
        def __init__(self, **_):
            pass

        def get_chart_payload(self, ticker, from_date, to_date):
            requested.append(ticker)
            return payload

    monkeypatch.setattr(us_price_client, "UsPriceClient", Client)
    return requested


_OHLC_BARS = [
    ("2026-08-20", 65300.0, 66300.0, 65200.0, 66216.79),
    ("2026-08-21", 66200.0, 66400.0, 65900.0, 66016.36),
]


# ──────────────────────────────────────────────────────────────
# 終値時系列（日経平均・TOPIX 共通）
# ──────────────────────────────────────────────────────────────
def test_close_history_passes_start_and_clips_end(monkeypatch):
    started = []
    monkeypatch.setattr(
        mq, "_fetch_nikkei_topix", lambda start: started.append(start) or _close_frame()
    )

    out = mq.fetch_nikkei_topix_close_history("2026-08-18", "2026-08-20")

    assert list(out.columns) == ["date", "nikkei", "topix"]
    assert started[0].isoformat() == "2026-08-18"
    assert out["date"].max() == pd.Timestamp("2026-08-20")


def test_close_history_without_range_returns_everything(monkeypatch):
    monkeypatch.setattr(mq, "_fetch_nikkei_topix", lambda start: _close_frame())

    assert len(mq.fetch_nikkei_topix_close_history()) == 4


def test_close_history_returns_none_when_source_fails(monkeypatch):
    monkeypatch.setattr(mq, "_fetch_nikkei_topix", lambda start: None)

    assert mq.fetch_nikkei_topix_close_history("2026-08-01", "2026-08-31") is None


# ──────────────────────────────────────────────────────────────
# 日経平均の四本値（Yahoo ^N225。既存 UsPriceClient を再利用する）
# ──────────────────────────────────────────────────────────────
def test_ohlc_history_converts_records_and_uses_n225(monkeypatch):
    requested = _stub_yahoo(monkeypatch, _OHLC_BARS)

    out = mq.fetch_nikkei_ohlc_history("2026-08-20", "2026-08-21")

    assert list(out.columns) == ["date", "open", "high", "low", "close"]
    assert len(out) == 2
    assert requested == ["^N225"]


def test_ohlc_history_excludes_the_unfinished_bar(monkeypatch):
    """取引中の足は終値の時系列に入らないので、ロウソク足にも入れない。"""
    _stub_yahoo(monkeypatch, _OHLC_BARS, market="2026-08-21 13:30")

    out = mq.fetch_nikkei_ohlc_history("2026-08-20", "2026-08-21")

    assert list(out["date"]) == [pd.Timestamp("2026-08-20")]


def test_ohlc_history_excludes_a_bar_newer_than_the_last_trade(monkeypatch):
    _stub_yahoo(monkeypatch, _OHLC_BARS, market="2026-08-20 15:45")

    out = mq.fetch_nikkei_ohlc_history("2026-08-20", "2026-08-21")

    assert out is None or pd.Timestamp("2026-08-21") not in set(out["date"])


def test_ohlc_history_drops_incomplete_bars(monkeypatch):
    """休場・未確定の足は四本値が None で来る。欠けた足でロウソクを描かせない。"""
    _stub_yahoo(monkeypatch, [_OHLC_BARS[0], ("2026-08-21", None, None, None, None)])

    assert len(mq.fetch_nikkei_ohlc_history("2026-08-20", "2026-08-21")) == 1


def test_ohlc_history_returns_none_when_empty(monkeypatch):
    _stub_yahoo(monkeypatch, [])

    assert mq.fetch_nikkei_ohlc_history("2026-08-20", "2026-08-21") is None


# ──────────────────────────────────────────────────────────────
# 図の組み立て
# ──────────────────────────────────────────────────────────────
def test_nikkei_figure_uses_candlestick_when_requested():
    fig = build_nikkei_figure(_close_frame(), _ohlc_frame(), "ロウソク足")

    assert _trace_types(fig) == ["Candlestick"]


def test_nikkei_figure_uses_line_by_default():
    fig = build_nikkei_figure(_close_frame(), _ohlc_frame(), "ライン")

    assert _trace_types(fig) == ["Scatter"]


def test_nikkei_figure_falls_back_to_line_without_ohlc():
    """四本値が取れなかった日にロウソク足を選んでも、空チャートにせずラインへ落とす。"""
    fig = build_nikkei_figure(_close_frame(), None, "ロウソク足")

    assert _trace_types(fig) == ["Scatter"]


def test_topix_figure_is_always_a_line():
    """TOPIX は四本値が存在しない。代理ETFなどでロウソク足化しない担保。"""
    fig = build_topix_figure(_close_frame())

    assert _trace_types(fig) == ["Scatter"]


def test_index_axes_align_with_the_short_ratio_chart():
    """横軸を上の空売りチャートに揃える（同時に見比べるのが目的）。"""
    fig = build_topix_figure(_close_frame(), ("2026-08-18", "2026-08-21"))
    start, end = (pd.to_datetime(value) for value in fig.layout.xaxis.range)

    assert start < pd.Timestamp("2026-08-18")
    assert end > pd.Timestamp("2026-08-21")


def test_latest_candle_is_not_clipped_at_the_right_edge():
    """終端ぴったりに範囲を切ると最新の足が半分で切れる（2026-08-25 に実画面で発生）。

    ロウソク1本は前後0.5日ぶんの幅を持つので、余白は半日より広く1日より狭くする。
    """
    fig = build_nikkei_figure(_close_frame(), _ohlc_frame(), "ロウソク足", ("2026-08-20", "2026-08-21"))
    start, end = (pd.to_datetime(value) for value in fig.layout.xaxis.range)

    assert end - pd.Timestamp("2026-08-21") > pd.Timedelta(hours=12)
    assert end - pd.Timestamp("2026-08-21") < pd.Timedelta(days=1)
    assert pd.Timestamp("2026-08-20") - start > pd.Timedelta(hours=12)


# ──────────────────────────────────────────────────────────────
# EMA（日経平均に重ねる指数平滑移動平均）
# ──────────────────────────────────────────────────────────────
def test_add_ema_columns_adds_one_column_per_period():
    out = add_ema_columns(_ohlc_frame(), "close", (20, 60, 120))

    assert {"ema20", "ema60", "ema120"} <= set(out.columns)


def test_ema_uses_the_warmup_data_before_the_display_window():
    """表示範囲だけで計算すると窓の先頭が初期値に引きずられ、別の線になる。"""
    long_series = pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=200, freq="D"),
        "close": [60000.0 + i * 10 for i in range(200)],
    })
    window = ("2026-07-01", "2026-07-15")

    with_warmup = clip_to_window(add_ema_columns(long_series, "close", (20,)), *window)
    without_warmup = add_ema_columns(clip_to_window(long_series, *window), "close", (20,))

    assert with_warmup["ema20"].iloc[0] != without_warmup["ema20"].iloc[0]


def test_clip_to_window_keeps_only_the_display_range():
    long_series = pd.DataFrame({
        "date": pd.date_range("2026-08-01", periods=30, freq="D"),
        "close": [60000.0] * 30,
    })

    out = clip_to_window(long_series, "2026-08-10", "2026-08-12")

    assert len(out) == 3
    assert out["date"].min() == pd.Timestamp("2026-08-10")
    assert out["date"].max() == pd.Timestamp("2026-08-12")


def test_nikkei_figure_overlays_selected_emas_on_candles():
    close = add_ema_columns(_close_frame(), "nikkei", (20, 60))

    fig = build_nikkei_figure(close, _ohlc_frame(), "ロウソク足", ema_periods=(20, 60))

    assert _trace_types(fig) == ["Candlestick", "Scatter", "Scatter"]
    assert [t.name for t in fig.data[1:]] == ["EMA20", "EMA60"]
    assert fig.layout.showlegend is True
    # 四本値が無い日も終値から引く（足の有る日だけをつなぐと別の線になる）
    assert len(fig.data[1].x) == len(_close_frame())


def test_nikkei_figure_overlays_emas_on_the_line_too():
    close = add_ema_columns(_close_frame(), "nikkei", (20,))

    fig = build_nikkei_figure(close, None, "ライン", ema_periods=(20,))

    assert _trace_types(fig) == ["Scatter", "Scatter"]
    assert fig.data[1].name == "EMA20"


def test_no_ema_selected_keeps_the_chart_clean():
    fig = build_nikkei_figure(_close_frame(), _ohlc_frame(), "ロウソク足", ema_periods=())

    assert _trace_types(fig) == ["Candlestick"]
    assert fig.layout.showlegend is False


def test_topix_never_gets_an_ema_overlay():
    """EMAは日経平均だけの機能。TOPIX側に混ぜない。"""
    close = add_ema_columns(_close_frame(), "topix", (20,))

    fig = build_topix_figure(close)

    assert _trace_types(fig) == ["Scatter"]


def test_ema_is_not_drawn_without_enough_warmup():
    """補完元（約30営業日）だけに落ちた日に、初期値に引きずられたEMAを出さない。"""
    def frame(n):
        days = pd.bdate_range(end="2026-12-15", periods=n)
        return pd.DataFrame({"date": days, "nikkei": 58000.0, "topix": 3800.0})

    assert usable_ema_periods(frame(30), "2026-12-01", (20, 60, 120)) == []
    assert usable_ema_periods(frame(430), "2026-11-04", (20, 60, 120)) == [20, 60, 120]


def test_missing_days_are_written_out():
    frame = _close_frame()
    assert missing_index_note(frame) == ""
    frame.loc[1, "nikkei"] = None
    frame.loc[3, "topix"] = None
    note = missing_index_note(frame, _ohlc_frame())
    assert "日経平均の終値が未取得: 8/19" in note
    assert "TOPIXの終値が未取得: 8/21" in note
    assert "四本値が未取得（足なし）: 8/18、8/19" in note


def test_ema_leaves_a_gap_where_the_close_is_missing():
    frame = _close_frame()
    frame.loc[2, "nikkei"] = None
    assert pd.isna(add_ema_columns(frame, "nikkei", (20,))["ema20"].iloc[2])
