"""市場データの取得元切り替え（Yahoo・stock-marketdata.com・DB）の決定論テスト。ネットワーク非依存。

守りたいこと: 取引中の値を終値と言わない／欠損を前日の値で埋めない／
欠けた日をまたいだ差を前日比として出さない。
"""
import datetime as dt

import pandas as pd
import pytest

import src.macro_context.market_quotes as mq

_JST = dt.timezone(dt.timedelta(hours=9))


def _ts(text: str) -> int:
    return int(dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=_JST).timestamp())


def _payload(bars, market, price, start="2026-12-16 09:00", end="2026-12-16 15:30", volumes=None,
             zone="Asia/Tokyo"):
    """bars: [(JST時刻, 終値)]。東京市場の形で chart API の応答を組み立てる。"""
    closes = [c for _, c in bars]
    return {"chart": {"result": [{
        "meta": {
            "gmtoffset": 32400, "exchangeTimezoneName": zone,
            "regularMarketTime": _ts(market), "regularMarketPrice": price,
            "currentTradingPeriod": {"regular": {"start": _ts(start), "end": _ts(end)}},
        },
        "timestamp": [_ts(t) for t, _ in bars],
        "indicators": {"quote": [{"close": closes, "volume": volumes or [1000] * len(bars)}]},
    }]}}


_BARS = [("2026-12-14 09:00", 58683.56), ("2026-12-15 09:00", None), ("2026-12-16 09:00", 58100.0)]
_ITEM = ("日経平均(現物)", "^N225", "日本株", "円")


@pytest.mark.parametrize("market, now, live", [
    ("2026-12-16 13:39", "2026-12-16 13:54", True),   # 取引中
    ("2026-12-16 15:12", "2026-12-16 15:32", True),   # 終了後だが配信が追いついていない
    ("2026-12-16 15:26", "2026-12-16 15:42", True),   # 終了4分前の値は終値ではない
    ("2026-12-16 15:30", "2026-12-16 16:00", False),  # 終値が確定
])
def test_in_session_detection(market, now, live):
    series = mq._parse_yahoo_series(_payload(_BARS, market, 58100.0), "^N225", now=_ts(now))
    assert series.in_session is live


def test_only_treasury_yields_may_stop_before_the_end():
    """米金利は終了1分前の時刻で配信が終わる。同じ時刻でも他の銘柄は終値と言わない。"""
    now = _ts("2026-12-16 17:00")
    early = _payload(_BARS, "2026-12-16 15:26", 58100.0)  # 通常より早く止まった日は終値と言わない
    assert mq._parse_yahoo_series(early, "^TNX", now=now).in_session is True
    payload = _payload(_BARS, "2026-12-16 15:29", 58100.0)
    assert mq._parse_yahoo_series(payload, "^TNX", now=now).in_session is False
    assert mq._parse_yahoo_series(payload, "^GSPC", now=now).in_session is True


def test_before_open_the_last_bar_is_a_close():
    payload = _payload(_BARS[:1], "2026-12-14 15:30", 58683.56,
                       start="2026-12-15 09:00", end="2026-12-15 15:30")
    assert mq._parse_yahoo_series(payload, "^N225", now=_ts("2026-12-15 08:00")).in_session is False


@pytest.mark.parametrize("market, live", [
    ("2026-12-16 15:12", True), ("2026-12-16 15:26", True), ("2026-12-16 15:45", False)])
def test_stalled_feed_is_not_a_close_on_the_next_morning(market, live):
    """取引時間の欄が翌日に進んでも、終了時刻まで届かなかった値は終値ではない。"""
    payload = _payload(_BARS, market, 58100.0, start="2026-12-17 09:00", end="2026-12-17 15:30")
    series = mq._parse_yahoo_series(payload, "^N225", now=_ts("2026-12-17 08:00"))
    assert series.in_session is live


def test_short_next_session_does_not_settle_a_stalled_value():
    """次の取引日が短縮取引（3.5時間）でも、前の日の終了時刻を早めて終値と言わない。"""
    bars = [("2026-11-24 23:30", 6700.0), ("2026-11-25 23:30", 6800.0)]
    payload = _payload(bars, "2026-11-26 04:00", 6800.0,  # 14:00 ET で配信停止
                       start="2026-11-27 23:30", end="2026-11-28 03:00", zone="America/New_York")
    now = _ts("2026-11-27 22:00")
    assert mq._parse_yahoo_series(payload, "^GSPC", now=now).in_session is True
    payload["chart"]["result"][0]["meta"]["regularMarketTime"] = _ts("2026-11-26 06:34")
    assert mq._parse_yahoo_series(payload, "^GSPC", now=now).in_session is False


@pytest.mark.parametrize("price, live", [
    (58500.0, True), (58099.98, True),  # 日足は 58,100 のまま。差が小さくても終値と言わない
    (58100.001, False),                 # 丸めの差だけなら終値
])
def test_daily_bar_that_disagrees_with_the_last_price_is_not_a_close(price, live):
    payload = _payload(_BARS, "2026-12-16 15:45", price)
    series = mq._parse_yahoo_series(payload, "^N225", now=_ts("2026-12-16 16:00"))
    assert series.in_session is live and series.bars[-1][1] == (price if live else 58100.0)


def test_small_yield_gap_is_not_rounding():
    """米金利は 0.001 単位で動く。日経平均と同じ幅を許すと上げ下げが逆になる。"""
    bars = [("2026-12-15 09:00", 5.242), ("2026-12-16 09:00", 5.243)]
    payload = _payload(bars, "2026-12-16 15:29", 5.241)
    quote = mq._quote_from_series(_ITEM, mq._parse_yahoo_series(payload, "^TYX", now=_ts("2026-12-16 17:00")))
    assert quote.value == 5.241 and quote.change < 0 and quote.as_of == "12-16 15:29"


@pytest.mark.parametrize("bars, change", [
    ([("2026-12-14 09:00", 58000.0), ("2026-12-15 09:00", 58100.0)], -600.0),
    ([("2026-12-11 09:00", 58000.0), ("2026-12-14 09:00", 58100.0)], None),  # 12/15 も無い
])
@pytest.mark.parametrize("market, now", [
    ("2026-12-16 13:39", "2026-12-16 13:54"), ("2026-12-16 15:45", "2026-12-16 16:00")])
def test_last_price_is_used_when_todays_row_is_missing(bars, change, market, now):
    """当日の日足が行ごと無いとき、前日の終値（+100）を最新の値として出さない。"""
    series = mq._parse_yahoo_series(_payload(bars, market, 57500.0), "^N225", now=_ts(now))
    quote = mq._quote_from_series(_ITEM, series)
    assert (quote.value, quote.change, quote.as_of) == (57500.0, change, market[5:])


def test_bar_newer_than_the_last_trade_is_not_paired_with_its_time():
    bars = [("2026-12-14 09:00", 58000.0), ("2026-12-15 09:00", 58100.0), ("2026-12-16 09:00", 58300.0)]
    payload = _payload(bars, "2026-12-15 15:45", 58100.0)
    series = mq._parse_yahoo_series(payload, "^N225", now=_ts("2026-12-16 09:10"))
    assert series.bars[-1] == ("2026-12-15", 58100.0) and not series.in_session


def test_weekend_fx_quote_compares_with_friday():
    """月曜の早朝（ロンドンはまだ日曜）は、金曜の終値と比べた取引値を出す。"""
    bars = [("2026-12-10 09:00", 161.0), ("2026-12-11 09:00", 162.0)]
    payload = _payload(bars, "2026-12-14 07:30", 161.5, zone="Europe/London")
    quote = mq._quote_from_series(_ITEM, mq._parse_yahoo_series(payload, "JPY=X", now=_ts("2026-12-14 07:31")))
    assert quote.change == -0.5 and quote.as_of == "12-14 07:30"


def test_stalled_yahoo_day_is_filled_with_the_settled_close(monkeypatch):
    stalled = mq._YahooSeries([("2026-12-15", 58000.0), ("2026-12-16", 58100.0)], _ts("2026-12-16 15:12"), True)
    monkeypatch.setattr(mq, "_fetch_yahoo_series", lambda *_: stalled)
    monkeypatch.setattr(mq, "_fetch_smd_nikkei", lambda: {"2026-12-15": 58000.0, "2026-12-16": 58500.0})
    series = mq._fetch_nikkei_series(dt.date(2026, 12, 1))
    assert series.bars[-1] == ("2026-12-16", 58500.0) and not series.in_session
    # 重なる日が食い違う表は使わず、取引値のまま残す
    monkeypatch.setattr(mq, "_fetch_smd_nikkei", lambda: {"2026-12-15": 3800.0, "2026-12-16": 3810.0})
    assert mq._fetch_nikkei_series(dt.date(2026, 12, 1)) == stalled


def test_trailing_empty_bars():
    """未来側の空の足は捨てる。最新日の終値だけ抜けたときは meta の最終値を使う。"""
    bars = [("2026-12-14 09:00", 58683.56), ("2026-12-15 09:00", None)]
    before_open = _payload(bars, "2026-12-14 15:30", 58683.56,
                           start="2026-12-15 09:00", end="2026-12-15 15:30")
    series = mq._parse_yahoo_series(before_open, "^N225", now=_ts("2026-12-15 08:00"))
    assert series.bars == [("2026-12-14", 58683.56)]
    assert series.in_session is False

    closed = _payload(bars, "2026-12-15 15:45", 58198.21)
    series = mq._parse_yahoo_series(closed, "^N225", now=_ts("2026-12-16 08:00"))
    assert series.bars[-1] == ("2026-12-15", 58198.21)


def test_change_is_missing_when_the_previous_bar_is_missing():
    """12/15 が欠けているとき、12/14 との差を前日比にしない。"""
    series = mq._parse_yahoo_series(_payload(_BARS, "2026-12-16 13:39", 58100.0), "^N225",
                                    now=_ts("2026-12-16 13:54"))
    quote = mq._quote_from_series(_ITEM, series)
    assert quote.ok and quote.value == 58100.0
    assert quote.change is None and quote.change_pct is None and quote.change_text == "—"
    assert quote.as_of == "12-16 13:39"


def test_change_is_missing_when_the_previous_session_has_no_row():
    """取得元が行ごと落としても、数日前との差を前日比にしない。"""
    payload = _payload([_BARS[0], _BARS[2]], "2026-12-16 15:45", 58100.0)
    series = mq._parse_yahoo_series(payload, "^N225", now=_ts("2026-12-16 16:00"))
    assert series.bars[1] == ("2026-12-15", None)
    assert mq._quote_from_series(_ITEM, series).change is None


def test_missing_latest_close_is_an_error_not_yesterdays_value():
    series = mq._YahooSeries([("2026-12-14", 1.0), ("2026-12-15", None)], 0, False)
    quote = mq._quote_from_series(_ITEM, series)
    assert not quote.ok and quote.value is None and "2026-12-15" in quote.error


def _futures_payload(bars, market, price, volumes):
    """ニューヨーク時間の先物。bars の時刻は JST（14:00 JST = 0:00 ET）。"""
    return _payload(bars, market, price, volumes=volumes, zone="America/New_York")


@pytest.mark.parametrize("bars, market", [
    # 0時ET前: 取引中の値の行が前日の日付で付く
    ([("2026-12-14 14:00", 77.52), ("2026-12-15 14:00", 76.08), ("2026-12-16 13:44", 76.57)], "2026-12-16 13:44"),
    # 0時ETの直後: 当日の行は値なしで、最終値の時刻はまだ0時前（2026-12-16 の実応答の形）
    ([("2026-12-14 14:00", 77.52), ("2026-12-15 14:00", 76.08), ("2026-12-16 14:00", None)], "2026-12-16 13:54"),
    # 当日の日足が出来た後
    ([("2026-12-15 14:00", 76.08), ("2026-12-16 14:00", 76.57)], "2026-12-16 20:00"),
])
def test_futures_are_live_and_compare_with_the_previous_trade_date(bars, market):
    payload = _futures_payload(bars, market, 76.57, [9000] * len(bars))
    quote = mq._quote_from_series(("WTI原油", "CL=F", "", "$"), mq._parse_yahoo_series(payload, "CL=F"))
    assert quote.value == 76.57 and quote.change == pytest.approx(0.49)
    assert quote.as_of == market[5:]  # 終値ではなく時刻を付ける


def test_live_futures_row_is_not_used_as_the_previous_close():
    """前日の日足が無く取引中の行だけがあるとき、自分自身と比べて +0.00 と出さない。"""
    bars = [("2026-12-14 14:00", 77.52), ("2026-12-16 13:44", 76.57)]
    payload = _futures_payload(bars, "2026-12-16 13:44", 76.57, [9000, 9000])
    quote = mq._quote_from_series(_ITEM, mq._parse_yahoo_series(payload, "CL=F"))
    assert quote.value == 76.57 and quote.change is None


def test_futures_dates_across_the_end_of_daylight_saving():
    """夏時間の足（0時EDT＝13時JST）を、冬時間の時差で前日にずらさない。"""
    bars = [("2026-10-30 13:00", 60.0), ("2026-11-02 14:00", 61.0), ("2026-11-03 14:00", 62.0)]
    payload = _futures_payload(bars, "2026-11-03 20:00", 62.0, [9000] * 3)
    series = mq._parse_yahoo_series(payload, "CL=F")
    assert series.bars == [("2026-10-30", 60.0), ("2026-11-02", 61.0), ("2026-11-03", 62.0)]


def test_thin_futures_bar_is_treated_as_missing():
    """限月切り替え期の出来高1の足を前日終値に使わない（2026-12-15 の NIY=F で発生）。"""
    bars = [("2026-12-15 14:00", 56570.0), ("2026-12-16 13:43", 58260.0)]
    payload = _futures_payload(bars, "2026-12-16 13:43", 58260.0, [1, 6371])
    quote = mq._quote_from_series(_ITEM, mq._parse_yahoo_series(payload, "NIY=F"))
    assert quote.value == 58260.0 and quote.change is None


# ── stock-marketdata.com による補完 ─────────────────────────────
_SMD_HTML = """<table><thead><tr><th>\n日付\n</th><th>日経平均株価</th><th>前日比</th></tr></thead><tbody>
<tr><td>2026年12月15日</td><td>58,198.21</td><td><span>-485.35</span></td></tr>
<tr><td>2026年12月4日</td><td>60,000.00</td><td><span>+1.00</span></td></tr></tbody></table>"""


def test_smd_table_parsing_and_header_guard():
    assert mq._parse_smd_nikkei(_SMD_HTML) == {"2026-12-15": 58198.21, "2026-12-04": 60000.0}
    assert mq._parse_smd_nikkei(_SMD_HTML.replace("日経平均株価", "TOPIX")) == {}


def test_smd_reads_only_the_matching_table():
    """後ろに別の表が増えても混ざらない。同じ見出しの表・同じ日が重なれば使わない。"""
    other = _SMD_HTML.replace("日経平均株価", "TOPIX").replace("58,198.21", "3,785.84")
    expected = mq._parse_smd_nikkei(_SMD_HTML)
    assert mq._parse_smd_nikkei(_SMD_HTML + other) == expected
    assert mq._parse_smd_nikkei(other + _SMD_HTML) == expected
    assert mq._parse_smd_nikkei(_SMD_HTML * 2) == {}
    assert mq._parse_smd_nikkei(_SMD_HTML.replace("12月4日", "12月15日")) == {}


def test_filling_needs_a_day_that_confirms_both_sources_agree():
    bars = [("2026-12-14", 58683.56), ("2026-12-15", None)]
    assert mq._fill_nikkei_gaps(bars, {"2026-12-15": 58198.21}) == bars


def test_gaps_are_filled_only_where_yahoo_is_missing():
    bars = [("2026-12-11", 57564.61), ("2026-12-15", None)]
    filled = mq._fill_nikkei_gaps(
        bars, {"2026-12-01": 1.0, "2026-12-11": 57564.6, "2026-12-14": 58683.56, "2026-12-15": 58198.21}
    )
    assert filled == [("2026-12-11", 57564.61), ("2026-12-14", 58683.56), ("2026-12-15", 58198.21)]


def test_conflicting_source_is_not_used_for_filling():
    bars = [("2026-12-14", 58683.56), ("2026-12-15", None)]
    assert mq._fill_nikkei_gaps(bars, {"2026-12-14": 3815.36, "2026-12-15": 3785.84}) == bars


def test_falls_back_to_smd_when_yahoo_is_blocked(monkeypatch):
    def blocked(*_):
        raise ConnectionError
    monkeypatch.setattr(mq, "_fetch_yahoo_series", blocked)
    monkeypatch.setattr(mq, "_fetch_smd_nikkei", lambda: {"2026-12-14": 58683.56, "2026-12-15": 58198.21})
    series = mq._fetch_nikkei_series(dt.date(2026, 12, 1))
    assert series.bars[-1] == ("2026-12-15", 58198.21) and not series.in_session


def test_filling_beyond_the_last_yahoo_day_keeps_the_gap_visible(monkeypatch):
    """補完で最終日が延びても、両方に無い 12/15 をまたいだ差を前日比にしない。"""
    monkeypatch.setattr(mq, "_fetch_yahoo_series", lambda *_: mq._YahooSeries(
        [("2026-12-11", 57000.0), ("2026-12-14", 58000.0)], 0, False))
    monkeypatch.setattr(mq, "_fetch_smd_nikkei", lambda: {"2026-12-14": 58000.0, "2026-12-16": 59000.0})
    quote = mq._quote_from_series(_ITEM, mq._fetch_nikkei_series(dt.date(2026, 12, 1)))
    assert quote.value == 59000.0 and quote.change is None


@pytest.mark.parametrize("now, last", [
    ("2026-12-16 13:30", "2026-12-15"), ("2026-12-16 15:59", "2026-12-15"), ("2026-12-16 16:00", "2026-12-16")])
def test_smd_row_of_today_is_used_only_after_the_close(now, last):
    closes = {"2026-12-13": 1.0, "2026-12-15": 2.0, "2026-12-16": 3.0, "2026-12-17": 4.0}
    settled = mq._drop_unsettled(closes, dt.datetime.strptime(now, "%Y-%m-%d %H:%M"))
    assert max(settled) == last and "2026-12-13" not in settled  # 12/13 は日曜


# ── 日経平均・TOPIX の時系列とNT倍率 ────────────────────────────
def test_history_excludes_live_value_and_keeps_gaps(monkeypatch):
    series = mq._YahooSeries(
        [("2026-12-11", 57000.0), ("2026-12-14", None), ("2026-12-15", 58000.0), ("2026-12-16", 58100.0)],
        _ts("2026-12-16 13:39"), True,
    )
    monkeypatch.setattr(mq, "_fetch_nikkei_series", lambda start: series)
    monkeypatch.setattr(mq, "_load_topix_bars", lambda start: [
        ("2026-12-11", 3800.0), ("2026-12-14", 3815.0), ("2026-12-15", 3785.0)])

    out = mq._fetch_nikkei_topix(dt.date(2026, 12, 1))
    assert out["date"].max() == pd.Timestamp("2026-12-15")  # 取引中の 12/16 は終値ではない
    assert pd.isna(out["nikkei"].iloc[1]) and out["topix"].iloc[1] == 3815.0

    nt = mq.fetch_nt_ratio_history()
    assert len(nt) == 3 and pd.isna(nt["nt_ratio"].iloc[1])  # 詰めない


def test_history_survives_a_database_failure(monkeypatch):
    def broken(_):
        raise RuntimeError("db down")
    monkeypatch.setattr(mq, "_fetch_nikkei_series",
                        lambda start: mq._YahooSeries([("2026-12-15", 58198.21)], 0, False))
    monkeypatch.setattr(mq, "_load_topix_bars", broken)
    out = mq._fetch_nikkei_topix(dt.date(2026, 12, 1))
    assert out["nikkei"].iloc[0] == 58198.21 and pd.isna(out["topix"].iloc[0])
    assert mq.fetch_nt_ratio_history() is None


def test_a_day_missing_from_both_sources_stays_visible(monkeypatch):
    """同じ営業日が両方で欠けても行を残す（消えると欠損の注記も前日差も狂う）。"""
    monkeypatch.setattr(mq, "_fetch_nikkei_series", lambda start: mq._YahooSeries(
        [("2026-12-11", 57000.0), ("2026-12-15", 58000.0)], 0, False))
    monkeypatch.setattr(mq, "_load_topix_bars", lambda start: [("2026-12-11", 3800.0), ("2026-12-15", 3785.0)])
    out = mq._fetch_nikkei_topix(dt.date(2026, 12, 1))
    assert list(out["date"].dt.day) == [11, 14, 15] and out.iloc[1][["nikkei", "topix"]].isna().all()


def test_history_shows_missing_days_up_to_the_requested_end(monkeypatch):
    monkeypatch.setattr(mq, "_fetch_nikkei_series", lambda start: mq._YahooSeries([("2026-12-11", 57000.0)], 0, False))
    monkeypatch.setattr(mq, "_load_topix_bars", lambda start: [("2026-12-11", 3800.0)])
    out = mq.fetch_nikkei_topix_close_history("2026-12-01", "2026-12-15")
    assert list(out["date"].dt.day) == [11, 14, 15] and out["nikkei"].isna().tolist() == [False, True, True]
    out = mq.fetch_nikkei_topix_close_history("2026-12-01", "2026-12-13")  # 終了日が日曜なら増やさない
    assert list(out["date"].dt.day) == [11]


@pytest.mark.parametrize("rows, value, change", [
    ([("2026-12-14", 3815.36), ("2026-12-15", 3785.84)], 3785.84, "-29.52 (-0.77%)"),
    ([("2026-12-11", 3800.0), ("2026-12-15", 3785.84)], 3785.84, "—"),   # 12/14 の行が無い
    ([("2026-12-14", 3815.36), ("2026-12-15", None)], None, "—"),        # 最新日の終値が無い
])
def test_topix_quote_from_the_database(monkeypatch, rows, value, change):
    import src.storage.db as db
    monkeypatch.setattr(db, "get_market_breadth_df",
                        lambda **_: pd.DataFrame(rows, columns=["date", "topix_close"]))
    quote = mq._quote_from_instrument(("TOPIX", "TOPIX", "日本株", "pt"))
    assert quote.value == value and quote.change_text == change


def test_prompt_states_the_time_of_each_value(monkeypatch):
    monkeypatch.setattr(mq, "_latest_nt_ratio", lambda: (15.37, "2026-12-15"))
    block = mq.build_market_quotes_prompt_block([
        mq.Quote("日経平均(現物)", "^N225", "日本株", "円", 58100.0, None, None, True, "", "12-16 13:39"),
        mq.Quote("S&P500", "^GSPC", "米国株", "pt", 6893.46, -91.12, -1.3, True, "", "2026-12-15"),
        mq._osaka_futures_unavailable(),
    ])
    assert "12-16 13:39 JST時点・終値ではない" in block and "2026-12-15 終値" in block
    assert "未取得（実測扱いせず断定しない）: 日経225先物(大取)" in block


def test_nikkei_prices_are_in_yen_and_indices_in_points():
    """日経平均と日経225先物（CME・大取）は円建ての価格、TOPIX と米国指数は指数ポイント。

    画面のカードとAIへの実測ブロックは同じ value_text を使うので、ここで両方の単位が決まる。
    """
    units = {label: unit for label, _symbol, _cat, unit in mq.MARKET_INSTRUMENTS}
    assert units["日経平均(現物)"] == "円"
    assert units["日経225先物(CME円建)"] == "円"
    assert mq._osaka_futures_unavailable().unit == "円"
    for label in ("TOPIX", "ナスダック100", "S&P500", "NYダウ", "SOX半導体指数"):
        assert units[label] == "pt"
    quote = mq.Quote("日経平均(現物)", "^N225", "日本株", units["日経平均(現物)"], 60482.35, 716.39, 1.2, True)
    assert quote.value_text == "60,482.35円"
