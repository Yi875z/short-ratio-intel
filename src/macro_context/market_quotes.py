"""
主要金融市場の気配（先物・為替・指数・金利・商品）と、日経平均・TOPIXの終値時系列を取得する。

取得元（2026-12-16 に nikkei225jp.com から切り替え。日次JSONが 404 になり、
robots.txt も /_data/ の自動取得を禁止しているため、新しいURLは探さない）:
  - 日経平均・米国指数・為替・金利・商品・CME日経先物: Yahoo chart API（UsPriceClient を再利用）
  - 日経平均で Yahoo の終値が欠けた日: stock-marketdata.com（直近30営業日ぶん）
  - TOPIX: 自社DB（日次処理が J-Quants から保存した終値）。Yahoo の ^TPX は別物なので使わない
  - 日経VI: stock-marketdata.com

守ること:
  - 取得できなかった値を 0 や前日の値で埋めない
  - 取引中の値を終値として扱わない（時系列には入れず、気配には時刻を付ける）
  - 前日比は「1つ前の営業日」とだけ比べる。その日の値が無ければ前日比も未取得にする

AIレポートには `build_market_quotes_prompt_block()` 経由で「実測ブロック」として注入する。
"""
from __future__ import annotations

import datetime as _dt
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from loguru import logger

from src.macro_context.exchange_calendar import is_session, with_expected_sessions

_JST = _dt.timezone(_dt.timedelta(hours=9))
_HTTP_TIMEOUT_SECONDS = 10

_NIKKEI_YAHOO_SYMBOL = "^N225"
_VIX_SYMBOL = "^VIX"
_TOPIX_TICKER = "TOPIX"

# (ラベル, Yahooの記号, カテゴリ, 単位)。TOPIX だけは自社DBから読む。
MARKET_INSTRUMENTS: list[tuple[str, str, str, str]] = [
    ("日経225先物(CME円建)", "NIY=F", "日本株", "pt"),
    ("日経平均(現物)", _NIKKEI_YAHOO_SYMBOL, "日本株", "pt"),
    ("TOPIX", _TOPIX_TICKER, "日本株", "pt"),
    ("ナスダック100", "^NDX", "米国株", "pt"),
    ("S&P500", "^GSPC", "米国株", "pt"),
    ("NYダウ", "^DJI", "米国株", "pt"),
    ("SOX半導体指数", "^SOX", "米国株", "pt"),
    ("ドル円", "JPY=X", "為替", "円"),
    ("米10年金利", "^TNX", "金利・リスク", "%"),
    ("米30年金利", "^TYX", "金利・リスク", "%"),
    ("VIX恐怖指数", _VIX_SYMBOL, "金利・リスク", ""),
    ("WTI原油", "CL=F", "金利・リスク", "$"),
    ("金(Gold)", "GC=F", "金利・リスク", "$"),
]

_NT_PERIOD_DAYS = {"1mo": 31, "3mo": 93, "6mo": 186, "1y": 372, "2y": 744}

# 気配に使う日足の長さ。年末年始の連休を挟んでも2本以上残るようにする。
_QUOTE_LOOKBACK_DAYS = 20

# 終了時刻より前で配信が終わる銘柄だけ、何秒前までを「確定した終値」とみなすか。
# 米金利は毎日 13:59（終了は 14:00）で止まる。他の銘柄は終了時刻以降の更新を必ず待つ。
_CLOSE_TOLERANCE_SECONDS = {"^TNX": 2 * 60, "^TYX": 2 * 60}

# 通常日の取引時間の長さ（秒。2026-12-16 の Yahoo の実測）。過ぎた日の終了時刻を求めるのに使う。
# 応答にある取引時間は次の取引日のもので、その日が短縮取引だと前の日の終了を早く見誤る。
# 載っていない銘柄（為替）は24時間とみなし、終値とは呼ばない。
_STOCK_SESSION_SECONDS = 6.5 * 3600
_NORMAL_SESSION_SECONDS = {
    _NIKKEI_YAHOO_SYMBOL: _STOCK_SESSION_SECONDS,
    "^GSPC": _STOCK_SESSION_SECONDS,
    "^DJI": _STOCK_SESSION_SECONDS,
    "^NDX": _STOCK_SESSION_SECONDS,
    "^SOX": _STOCK_SESSION_SECONDS,
    _VIX_SYMBOL: 13.25 * 3600,
    "^TNX": 6 * 3600 + 40 * 60,
    "^TYX": 6 * 3600 + 40 * 60,
}
# 日足の終値と最終取引値（meta）の差がこれを超えたら、日足がまだ更新されていないとみなす。
# 丸めの差だけを許す（日経平均で約0.01円、米金利で約0.000001。2026-12-16 の実測はすべてこの範囲内）。
_BAR_PRICE_MAX_GAP_RATIO = 2e-7

# Yahoo の先物は限月の切り替え時期に、出来高1・四本値が同値の不完全な日足を返す
# （2026-12-11〜15 の NIY=F。前日比が +1,695 と出たが、実際は約 +700）。これ未満は値なしとみなす。
_FUTURES_MIN_VOLUME = 100

# 日経VI（日経平均ボラティリティ指数）。同ページの日次テーブルと公表値を複数日照合済み。
_NIKKEI_VI_URL = "https://stock-marketdata.com/vi.html"
# 日経平均・TOPIX・JPX400 の日次テーブル（直近30営業日）。
_NIKKEI_SMD_URL = "https://stock-marketdata.com/nikkei225.html"
# 重なる日の値がこれ以上食い違えば、別の数値を読んでいるとみなして補完に使わない
# （0.05%＝約30円。実測の差は29日分すべて0.02円以内）。
_SMD_MAX_GAP_RATIO = 0.0005
# 補完元の当日の行は、東証の終了（15:30）から余裕を見てこの時刻（JST）以降だけ終値とみなす。
_SMD_SETTLED_HOUR = 16


@dataclass(frozen=True)
class Quote:
    """1銘柄分のライブ気配（直近終値ベース）。取得失敗時は ok=False。"""

    label: str
    ticker: str
    category: str
    unit: str
    value: float | None = None
    change: float | None = None
    change_pct: float | None = None
    ok: bool = False
    error: str = ""
    as_of: str = ""

    @property
    def value_text(self) -> str:
        if not self.ok or self.value is None:
            return "取得失敗"
        return f"{self.value:,.2f}{self.unit}"

    @property
    def change_text(self) -> str:
        if not self.ok or self.change is None or self.change_pct is None:
            return "—"
        sign = "+" if self.change >= 0 else ""
        return f"{sign}{self.change:,.2f} ({sign}{self.change_pct:.2f}%)"


@dataclass(frozen=True)
class _YahooSeries:
    """Yahoo の日足。bars は (取引所の日付, 終値 or None) を古い順に並べたもの。"""

    bars: list[tuple[str, float | None]]
    market_time: int
    in_session: bool  # 最後の足が取引中（＝まだ終値ではない）


def _now_epoch() -> float:
    return _dt.datetime.now(_dt.timezone.utc).timestamp()


def _calendar_of(symbol: str) -> str:
    if symbol in (_NIKKEI_YAHOO_SYMBOL, _TOPIX_TICKER):
        return "tokyo"
    return "fx" if symbol.endswith("=X") else "us"


def _parse_yahoo_series(payload: dict, symbol: str, now: float | None = None) -> _YahooSeries | None:
    """chart API のJSONを、最後の足が確定済みかどうかの判定つきで読む。"""
    from zoneinfo import ZoneInfo

    from src.data_fetcher.us_price_client import parse_chart_payload

    records = parse_chart_payload(payload, symbol)
    if not records:
        return None
    result = payload["chart"]["result"][0]
    meta = result.get("meta") or {}
    market_time = int(meta.get("regularMarketTime") or 0)
    price = meta.get("regularMarketPrice")
    if not market_time:
        return None
    # meta.gmtoffset は「今」の時差なので、夏時間の足に使うと0時始まりの先物・為替が1日ずれる
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    opened = [
        _dt.datetime.fromtimestamp(ts, zone) for ts in result["timestamp"] if ts is not None
    ]
    market_local = _dt.datetime.fromtimestamp(market_time, zone)
    market_date = market_local.date().isoformat()

    if symbol.endswith("=F"):
        return _futures_series(records, opened, market_local, price)

    bars = [(t.date().isoformat(), r["Close"]) for t, r in zip(opened, records)]
    # 最終取引より新しい日の足は使わない。休場日や寄り付き前には値の無い足が付き、
    # 値があっても、その値に対応する時刻が分からない
    while bars and bars[-1][0] > market_date:
        bars.pop()
    if not bars:
        return None
    # 最新の足の終値だけが抜けていても、同じ日の最終値が meta にあればそれが実測値
    if bars[-1][1] is None and bars[-1][0] == market_date and price is not None:
        bars[-1] = (market_date, float(price))

    period = ((meta.get("currentTradingPeriod") or {}).get("regular")) or {}
    start, end = period.get("start"), period.get("end")
    last_ts = opened[len(bars) - 1].timestamp()
    if start is None or end is None:
        in_session = True  # 判定できないときは確定値と言わない
    else:
        now = _now_epoch() if now is None else now
        if last_ts < start:
            # 期間は次の取引日に進んでいる。最後の足の終了時刻は、通常日の長さから求める
            # （短縮取引の日は確定と言えず時刻表示になるが、未確定値を終値と呼ぶよりよい）
            end = last_ts + _NORMAL_SESSION_SECONDS.get(symbol, 24 * 3600)
        # 配信が遅れるため、終了時刻を過ぎただけでは確定とみなさない
        in_session = now < end or market_time < end - _CLOSE_TOLERANCE_SECONDS.get(symbol, 0)
    if bars[-1][0] < market_date and price is not None:
        # 当日の日足が行ごと無くても、最終取引値は届いている。前日の終値を最新として出さない
        bars.append((market_date, float(price)))
        in_session = True
    elif bars[-1][0] == market_date and price is not None:
        # 時刻と値は必ず同じ組で使う。日足が最終取引値に追いついていなければ終値ではない
        if abs(bars[-1][1] - price) > price * _BAR_PRICE_MAX_GAP_RATIO:
            in_session = True
        if in_session:
            bars[-1] = (market_date, float(price))
    return _YahooSeries(with_expected_sessions(bars, _calendar_of(symbol)), market_time, in_session)


def _futures_series(records, opened, market_local, price) -> _YahooSeries | None:
    """CME系の先物。値は常に「その時刻の取引値」として扱い、終値とは呼ばない。

    夜間取引はニューヨーク18時から翌営業日の扱いになる。日付だけで比べると、
    0時前後に当日の値と前日の終値を取り違えるため、6時間進めて取引日を決める。
    """
    if price is None:
        return None
    trade_date = (market_local.replace(tzinfo=None) + _dt.timedelta(hours=6)).date().isoformat()
    bars: list[tuple[str, float | None]] = []
    for t, r in zip(opened, records):
        # 日足は0時ちょうどに始まる。末尾に付く取引中の値の行（時刻が半端）は終値ではない
        day = t.date().isoformat()
        if (t.hour, t.minute, t.second) == (0, 0, 0) and day < trade_date:
            thin = (r["MarketVolume"] or 0) < _FUTURES_MIN_VOLUME
            bars.append((day, None if thin else r["Close"]))
    bars.append((trade_date, float(price)))
    return _YahooSeries(with_expected_sessions(bars, "us"), int(market_local.timestamp()), True)


def _fetch_yahoo_series(symbol: str, from_date: _dt.date) -> _YahooSeries | None:
    from src.data_fetcher.us_price_client import UsPriceClient

    client = UsPriceClient(timeout=_HTTP_TIMEOUT_SECONDS, max_retries=2)
    today = _dt.datetime.now(_JST).date()
    payload = client.get_chart_payload(symbol, from_date.isoformat(), today.isoformat())
    return _parse_yahoo_series(payload, symbol) if payload else None


def _parse_smd_table(html: str, expected_headers: list[str]) -> dict[str, list[str]]:
    """stock-marketdata.com の日次テーブルを {日付: セル文字列のリスト} で返す。

    値の意味は見出しの並びでしか分からないため、見出しが一致する表だけを読む。
    該当する表が1つに決まらない・同じ日の行が重なるときは、空を返して使わない。
    （2026-12 に data-x 属性が消えて、旧方式の読み取りが静かに失敗していた）
    """
    import re

    def text(cell: str) -> str:
        return re.sub(r"<[^>]*>", "", cell).strip()

    tables = []
    for table in re.findall(r"<table[^>]*>.*?</table>", html, re.S):
        headers = [text(c) for c in re.findall(r"<th[^>]*>(.*?)</th>", table, re.S)]
        if headers[: len(expected_headers)] == expected_headers:
            tables.append(table)
    if len(tables) != 1:
        return {}

    rows: dict[str, list[str]] = {}
    for row in re.findall(r"<tr>\s*<td>\d{4}年.*?</tr>", tables[0], re.S):
        cells = [text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        day = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", cells[0])
        if day and len(cells) >= len(expected_headers):
            iso = "{}-{:0>2}-{:0>2}".format(*day.groups())
            if iso in rows:
                return {}
            rows[iso] = cells
    return rows


def _parse_smd_nikkei(html: str) -> dict[str, float]:
    """日次テーブルから {日付: 日経平均の終値} を取り出す。"""
    rows = _parse_smd_table(html, ["日付", "日経平均株価"])
    closes = {day: _parse_smd_number(cells[1]) for day, cells in rows.items()}
    return {day: close for day, close in closes.items() if close and close > 0}


def _drop_unsettled(closes: dict[str, float | None], now: _dt.datetime) -> dict[str, float | None]:
    """確定した営業日の値だけを残す。この表には時刻が無く、当日の値が終値か分からない。"""
    last = now.date() if now.hour >= _SMD_SETTLED_HOUR else now.date() - _dt.timedelta(days=1)
    return {
        day: close for day, close in closes.items()
        if day <= last.isoformat() and is_session(_dt.date.fromisoformat(day), "tokyo")
    }


def _fetch_smd_nikkei() -> dict[str, float]:
    import urllib.request as request

    try:
        req = request.Request(_NIKKEI_SMD_URL, headers={"User-Agent": "Mozilla/5.0"})
        html = request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS).read().decode("utf-8", "replace")
        closes = _parse_smd_nikkei(html)
        if not closes:
            logger.warning("stock-marketdata.com の日経平均テーブルを読み取れません")
        return _drop_unsettled(closes, _dt.datetime.now(_JST))
    except Exception as exc:
        logger.warning(f"stock-marketdata.com の日経平均を取得できません: {exc}")
        return {}


def _fill_nikkei_gaps(
    bars: list[tuple[str, float | None]], smd: dict[str, float]
) -> list[tuple[str, float | None]]:
    """Yahoo で欠けた日だけを補う。Yahoo に値がある日は上書きしない。"""
    known = {day: close for day, close in bars if close is not None}
    overlap = known.keys() & smd.keys()
    if not overlap:
        return bars  # 同じ数値だと確かめられない表では補わない
    for day in overlap:
        if abs(known[day] - smd[day]) / known[day] > _SMD_MAX_GAP_RATIO:
            logger.warning(f"日経平均の値が取得元で食い違うため補完しません: {day}")
            return bars
    merged: dict[str, float | None] = dict(bars)
    first = min(merged, default="")
    for day, close in smd.items():
        if day >= first and merged.get(day) is None:
            merged[day] = close
    # 補完で最終日が延びると、その手前の抜けが新たに内側へ入るため、並びを揃え直す
    return with_expected_sessions(sorted(merged.items()), "tokyo")


def _fetch_nikkei_series(from_date: _dt.date) -> _YahooSeries | None:
    """日経平均の日足。Yahoo を主とし、欠けた日だけ stock-marketdata.com で補う。"""
    series = None
    try:
        series = _fetch_yahoo_series(_NIKKEI_YAHOO_SYMBOL, from_date)
    except Exception as exc:
        logger.warning(f"日経平均を Yahoo から取得できません: {exc}")

    smd = _fetch_smd_nikkei()
    if series is None:
        bars = sorted((d, v) for d, v in smd.items() if d >= from_date.isoformat())
        bars = with_expected_sessions(bars, "tokyo")
        return _YahooSeries(bars, 0, False) if bars else None
    if not series.in_session:
        return _YahooSeries(_fill_nikkei_gaps(series.bars, smd), series.market_time, False)
    live = series.bars[-1]
    if live[0] in smd:
        # 取引は終わっているのに Yahoo が追いついていない。その日の終値を欠損として補う
        filled = _fill_nikkei_gaps(series.bars[:-1] + [(live[0], None)], smd)
        if dict(filled)[live[0]] is not None:
            return _YahooSeries(filled, series.market_time, False)
    # 取引中の値は終値との照合・補完の対象にしない
    closed = {d: v for d, v in smd.items() if d < live[0]}
    bars = _fill_nikkei_gaps(series.bars[:-1], closed) + [live]
    return _YahooSeries(with_expected_sessions(bars, "tokyo"), series.market_time, True)


def _quote_from_series(item, series: _YahooSeries | None) -> Quote:
    label, symbol, category, unit = item
    if series is None or not series.bars:
        return Quote(label, symbol, category, unit, error="no data")
    day, value = series.bars[-1]
    if value is None:
        return Quote(label, symbol, category, unit, error=f"{day} の値が未取得")
    prev = series.bars[-2][1] if len(series.bars) >= 2 else None
    change = value - prev if prev else None
    as_of = day
    if series.in_session:
        as_of = _dt.datetime.fromtimestamp(series.market_time, _JST).strftime("%m-%d %H:%M")
    return Quote(
        label=label,
        ticker=symbol,
        category=category,
        unit=unit,
        value=value,
        change=change,
        change_pct=change / prev * 100.0 if prev else None,
        ok=True,
        as_of=as_of,
    )


def _load_topix_bars(from_date: _dt.date) -> list[tuple[str, float | None]]:
    """日次処理が保存した TOPIX を (日付, 終値 or None) の古い順で読む。保存値が無ければ空。"""
    import pandas as pd

    from src.storage.db import get_market_breadth_df

    df = get_market_breadth_df(from_date=from_date.isoformat(), market_scope="TSE_PRIME")
    if df is None or df.empty:
        return []
    df = df.sort_values("date")
    bars = [
        (str(day)[:10], float(close) if pd.notna(close) else None)
        for day, close in zip(df["date"], df["topix_close"])
    ]
    return with_expected_sessions(bars, "tokyo")


def _quote_from_instrument(item) -> Quote:
    label, symbol, category, unit = item
    from_date = _dt.datetime.now(_JST).date() - _dt.timedelta(days=_QUOTE_LOOKBACK_DAYS)
    try:
        if symbol == _TOPIX_TICKER:
            return _quote_from_series(item, _YahooSeries(_load_topix_bars(from_date), 0, False))
        if symbol == _NIKKEI_YAHOO_SYMBOL:
            return _quote_from_series(item, _fetch_nikkei_series(from_date))
        return _quote_from_series(item, _fetch_yahoo_series(symbol, from_date))
    except Exception as exc:
        logger.warning(f"{label} を取得できません: {exc}")
        # 画面の診断欄に出るため、接続先などを含みうる例外本文は載せない
        return Quote(label, symbol, category, unit, error=type(exc).__name__)


def _parse_smd_number(text) -> float | None:
    """stock-marketdata のセル文字列を float に変換。空・非数値は None。"""
    if text is None:
        return None
    cleaned = text.replace(",", "").replace("%", "").strip()
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if math.isfinite(value) else None  # float("NaN") は例外にならない


def _fetch_nikkei_vi_quote() -> Quote:
    """日経VIを stock-marketdata.com の日次テーブルから取得する。失敗時 ok=False。

    日本市場のオプション性リスク（恐怖度）指標で、米VIXと対で解釈できる。
    """
    import urllib.request as request

    label, category, unit = "日経VI", "金利・リスク", ""
    try:
        req = request.Request(_NIKKEI_VI_URL, headers={"User-Agent": "Mozilla/5.0"})
        html = request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS).read().decode("utf-8", "replace")
        rows = _parse_smd_table(html, ["日付", "日経VI", "前日比", "前日比％"])
        if not rows:
            return Quote(label, "NKVI", category, unit, error="表を読み取れません")
        closes = {day: _parse_smd_number(cells[1]) for day, cells in rows.items()}
        # 0以下はありえない値。行は残し、その日を未取得として見せる
        closes = {day: v if v is not None and v > 0 else None for day, v in closes.items()}
        bars = sorted(_drop_unsettled(closes, _dt.datetime.now(_JST)).items())
        series = _YahooSeries(with_expected_sessions(bars, "tokyo"), 0, False)
        return _quote_from_series((label, "NKVI", category, unit), series)
    except Exception as exc:
        logger.warning(f"日経VI を取得できません: {exc}")
        return Quote(label, "NKVI", category, unit, error=type(exc).__name__)


def _insert_nikkei_vi(daily: list[Quote], vi: Quote) -> list[Quote]:
    """日経VIをVIX（ticker=^VIX）の直後へ差し込み、金利・リスク群にまとめる。

    VIXが無い場合は末尾に追加する（レンダリングのカテゴリ連続性を保つ）。
    """
    out: list[Quote] = []
    inserted = False
    for q in daily:
        out.append(q)
        if q.ticker == _VIX_SYMBOL:
            out.append(vi)
            inserted = True
    if not inserted:
        out.append(vi)
    return out


def _osaka_futures_unavailable() -> Quote:
    """日経225先物(大取)は代わりの取得元が無い。AIが値を断定しないよう、未取得として残す。

    画面ではカードにせず、注記で伝える（app の _osaka_futures_note）。
    """
    return Quote(
        "日経225先物(大取)", "OSE-NK225", "日本株", "pt",
        error="取得元なし（2026-12 に nikkei225jp.com の配信が停止）",
    )


def fetch_quotes(instruments=None) -> list[Quote]:
    """全銘柄の気配を取得する。失敗は ok=False で返し、例外送出しない。

    取引時間中のものは遅延つきの取引中の値（as_of は JST の時刻）、
    それ以外は直近の終値（as_of は取引所の日付）。
    """
    instruments = instruments or MARKET_INSTRUMENTS
    # 取得元が無応答でも待ち時間が1銘柄ぶんで済むよう、全部を同時に取りに行く
    with ThreadPoolExecutor(max_workers=len(instruments) + 1) as executor:
        vi = executor.submit(_fetch_nikkei_vi_quote)
        daily = list(executor.map(_quote_from_instrument, instruments))
    return [_osaka_futures_unavailable()] + _insert_nikkei_vi(daily, vi.result())


def _fetch_nikkei_topix(from_date: _dt.date):
    """確定した終値だけの DataFrame(date, nikkei, topix, nt_ratio) を返す。失敗時 None。

    値の無い営業日は、両方とも無い日も含めて NaN の行で残す（落とすと欠損が見えなくなる）。
    """
    import pandas as pd

    nikkei: dict[str, float | None] = {}
    series = _fetch_nikkei_series(from_date)
    if series is not None:
        bars = series.bars[:-1] if series.in_session else series.bars
        nikkei = {day: close for day, close in bars if day >= from_date.isoformat()}

    topix: dict[str, float | None] = {}
    try:
        topix = dict(_load_topix_bars(from_date))
    except Exception as exc:
        logger.warning(f"TOPIX を DB から読めません: {type(exc).__name__}")

    known = sorted(nikkei.keys() | topix.keys())
    days = [day for day, _ in with_expected_sessions([(day, None) for day in known], "tokyo")]
    if not days:
        return None
    df = pd.DataFrame({
        "date": pd.to_datetime(days),
        "nikkei": pd.Series([nikkei.get(d) for d in days], dtype="float64"),
        "topix": pd.Series([topix.get(d) for d in days], dtype="float64"),
    })
    df["nt_ratio"] = df["nikkei"] / df["topix"]
    return df


def fetch_nt_ratio_history(period: str = "6mo"):
    """NT倍率（日経平均÷TOPIX）の推移を DataFrame で返す。失敗時は None。

    両端の欠損は落とし、途中の欠損は NaN の行として残す
    （詰めると、数日前との差を「前日比」として出してしまう）。
    """
    days = _NT_PERIOD_DAYS.get(period, 186)
    df = _fetch_nikkei_topix(_dt.datetime.now(_JST).date() - _dt.timedelta(days=days))
    if df is None:
        return None
    first, last = df["nt_ratio"].first_valid_index(), df["nt_ratio"].last_valid_index()
    return df.loc[first:last].reset_index(drop=True) if last is not None else None


def fetch_nikkei_topix_close_history(from_date=None, to_date=None):
    """日経平均・TOPIXの終値時系列を DataFrame(date, nikkei, topix) で返す。失敗時 None。

    取得できなかった日は NaN のまま返す。TOPIX は DB の保存開始（2025-08-28）より前が無い。
    """
    import pandas as pd

    start = (
        pd.to_datetime(from_date).date() if from_date is not None
        else _dt.datetime.now(_JST).date() - _dt.timedelta(days=_NT_PERIOD_DAYS["2y"])
    )
    df = _fetch_nikkei_topix(start)
    if df is None:
        return None
    out = df[["date", "nikkei", "topix"]]
    if to_date is None:
        return out.copy()
    end = pd.to_datetime(to_date)
    out = out[out["date"] <= end]
    if out.empty:
        return None
    # 終了日まで届いていなければ、その間の営業日も欠損の行として見せる
    last = out["date"].iloc[-1]
    later = with_expected_sessions([(str(d.date()), None) for d in (last, end)], "tokyo")[1:]
    missing = [pd.Timestamp(d) for d, _ in later if is_session(_dt.date.fromisoformat(d), "tokyo")]
    days = out["date"].tolist() + [d for d in missing if d > last]
    return out.set_index("date").reindex(days).rename_axis("date").reset_index()


# 日経平均の日足OHLC。Yahoo チャートAPI の `^N225` は open/high/low/close が揃う。
# ⚠️ TOPIX の OHLC は無料・認証不要の範囲に存在しない（2026-08-25 調査）。
#    Yahoo は ^TPX / ^TOPX / 998405.T すべて空、stooq は JS 検証ページ化して死亡、
#    stock-marketdata.com/nikkei225.html は終値のみで始値・高値・安値の列が無い。
#    したがってロウソク足は日経平均だけ。TOPIX は終値ラインで表示する。


def fetch_nikkei_ohlc_history(from_date, to_date):
    """日経平均の日足OHLCを DataFrame(date, open, high, low, close) で返す。失敗時 None。

    確定した足だけを返す（取引中の足は、終値の時系列と同じ判定で外す）。
    日本に夏時間は無いため、parse_chart_payload() の日付をそのまま使える。
    """
    try:
        import pandas as pd

        from src.data_fetcher.us_price_client import UsPriceClient, parse_chart_payload

        client = UsPriceClient(timeout=_HTTP_TIMEOUT_SECONDS, max_retries=2)
        payload = client.get_chart_payload(_NIKKEI_YAHOO_SYMBOL, from_date, to_date)
        series = _parse_yahoo_series(payload, _NIKKEI_YAHOO_SYMBOL) if payload else None
        if series is None:
            return None
        last = series.bars[-1][0]
        records = [
            r for r in parse_chart_payload(payload, _NIKKEI_YAHOO_SYMBOL)
            if str(from_date)[:10] <= r["Date"] <= str(to_date)[:10]
            and (r["Date"] < last or (r["Date"] == last and not series.in_session))
        ]
        if not records:
            return None

        out = pd.DataFrame([
            {
                "date": pd.to_datetime(r["Date"]),
                "open": r["Open"],
                "high": r["High"],
                "low": r["Low"],
                "close": r["Close"],
            }
            for r in records
        ])
        # 休場・未確定の足は None で来る。ロウソク足は4値揃っていないと描けない。
        out = out.dropna(subset=["open", "high", "low", "close"])
        return out if not out.empty else None
    except Exception as exc:
        logger.warning(f"日経平均の日足OHLC取得に失敗: {exc}")
        return None


def _latest_nt_ratio() -> tuple[float, str] | None:
    """直近のNT倍率と、その日付を返す（両指数の終値が揃った日だけ）。"""
    df = fetch_nt_ratio_history("1mo")
    if df is None:
        return None
    row = df.iloc[-1]
    return float(row["nt_ratio"]), row["date"].strftime("%Y-%m-%d")


def _as_of_text(as_of: str) -> str:
    """'2026-12-15' は終値、'12-16 13:44' は取引中など、終値と確認できていない値。"""
    if not as_of:
        return "時点不明"
    return f"{as_of} JST時点・終値ではない" if " " in as_of else f"{as_of} 終値"


def build_market_quotes_prompt_block(quotes=None) -> str:
    """AIレポート用：ライブ市場気配を「実測ブロック」として整形する。"""
    if quotes is None:
        quotes = fetch_quotes()

    observed = [q for q in quotes if q.ok]
    missing = [q for q in quotes if not q.ok]

    if not observed:
        return (
            "【ライブ市場気配（実測）】:\n"
            "  取得失敗。今回は実測の先物・為替・金利・指数の値なし。"
            "数値・方向性を事実として断定しない。"
        )

    lines = ["【ライブ市場気配（実測・時点は項目ごとに異なる）】:"]

    current_cat = None
    for q in observed:
        if q.category != current_cat:
            current_cat = q.category
            lines.append(f"  ＜{current_cat}＞")
        lines.append(f"    - {q.label}: {q.value_text}  前日比 {q.change_text}（{_as_of_text(q.as_of)}）")

    nt = _latest_nt_ratio()
    if nt is not None:
        lines.append("  ＜NT倍率＞")
        lines.append(
            f"    - NT倍率(日経平均÷TOPIX): {nt[0]:.2f}（{nt[1]} 終値。高=値がさ/グロース優位、低=内需/バリュー優位）"
        )
    if missing:
        names = "、".join(q.label for q in missing)
        lines.append(f"  ※未取得（実測扱いせず断定しない）: {names}")
    lines.append("  先物の前日比は、限月交代の時期にはその価格差を含むことがある。")
    lines.append("  注意: 上記は実測値として解釈してよい。これ以外の指標は実測扱いしない。")
    return "\n".join(lines)
