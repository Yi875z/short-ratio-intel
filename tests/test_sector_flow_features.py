"""
業種別フロー特徴量の算出テスト（ネットワーク・DB非依存）。

Phase 0 の約束を回帰として固定する:
  - 同一日内の指標は生値、騰落率は調整後終値（調整を混ぜない）
  - 時価総額加重の重みは前日の時価総額（当日の値動きを重みに含めない）
  - 欠損は補間せず、分母から外す
  - 母集団は普通株の主要3市場のみ（ETF・REIT・PROを含めない）
  - 将来リターンは先の営業日が足りなければ None（打ち切らない）
"""
import pytest

from src.analyzer.sector_flow_features import (
    SECTOR_UNIVERSE_SCOPE,
    compute_forward_returns,
    compute_sector_features,
)


def _master(*rows):
    """(code, s33, mkt) から銘柄一覧を作る。"""
    return [{"Code": c, "S33": s, "Mkt": m} for c, s, m in rows]


def _bar(code, close, *, open_=None, high=None, low=None, volume=1000.0,
         turnover=None, adj_close=None, market_cap=1000.0):
    """既定では VWAP = close（turnover = close * volume）。"""
    return {
        "Code": code,
        "O": close if open_ is None else open_,
        "H": close if high is None else high,
        "L": close if low is None else low,
        "C": close,
        "Vo": volume,
        "Va": close * volume if turnover is None else turnover,
        "AdjC": close if adj_close is None else adj_close,
        "MktCap": market_cap,
    }


def _only(features, s33="3650"):
    return next(f for f in features if f.s33_code == s33)


# ------------------------------------------------------------------
# 母集団
# ------------------------------------------------------------------
def test_普通株の主要3市場だけを業種の母集団にする():
    """ETF・REIT（0109）と PRO（0105）は業種の値動きを歪めるため除く。"""
    master = _master(
        ("1000", "3650", "0111"), ("2000", "3650", "0112"), ("3000", "3650", "0113"),
        ("4000", "3650", "0109"), ("5000", "3650", "0105"),
    )
    bars = [_bar(c, 100) for c in ("1000", "2000", "3000", "4000", "5000")]

    features = _only(compute_sector_features("2026-08-28", bars, bars, master))

    assert features.constituents == 3
    assert features.scope == SECTOR_UNIVERSE_SCOPE


def test_業種コードが無い銘柄は除外する():
    master = [{"Code": "1000", "S33": "3650", "Mkt": "0111"},
              {"Code": "2000", "S33": None, "Mkt": "0111"}]
    bars = [_bar("1000", 100), _bar("2000", 100)]

    features = compute_sector_features("2026-08-28", bars, bars, master)
    assert len(features) == 1
    assert features[0].constituents == 1


def test_業種ごとに別々の行を返す():
    master = _master(("1000", "3650", "0111"), ("2000", "3200", "0111"))
    bars = [_bar("1000", 110), _bar("2000", 90)]
    prev = [_bar("1000", 100), _bar("2000", 100)]

    features = compute_sector_features("2026-08-28", bars, prev, master)

    assert {f.s33_code for f in features} == {"3650", "3200"}
    assert _only(features, "3650").ret_equal_weighted == pytest.approx(10.0)
    assert _only(features, "3200").ret_equal_weighted == pytest.approx(-10.0)


# ------------------------------------------------------------------
# 騰落率と調整の扱い
# ------------------------------------------------------------------
def test_騰落率は調整後終値どうしで計算する():
    """分割日に生値で比べると暴落と誤認する。"""
    master = _master(("1000", "3650", "0111"))
    # 1:5分割: 生値 27,600 → 5,200 だが調整後は 5,520 → 5,200
    today = [_bar("1000", 5200.0, adj_close=5200.0)]
    prev = [_bar("1000", 27600.0, adj_close=5520.0)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.ret_equal_weighted == pytest.approx(-5.797, abs=0.01)


def test_時価総額加重の重みは前日の時価総額を使う():
    """当日の値動きを重みに含めると、上げた銘柄の影響が二重に効く。"""
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [_bar("1000", 110, market_cap=9999.0), _bar("2000", 90, market_cap=1.0)]
    prev = [_bar("1000", 100, market_cap=100.0), _bar("2000", 100, market_cap=300.0)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    # 前日の時価総額 100:300 で加重 → (+10*100 - 10*300) / 400 = -5.0
    assert features.ret_cap_weighted == pytest.approx(-5.0)
    # 単純平均なら 0.0 になるので、加重が効いていることが分かる
    assert features.ret_equal_weighted == pytest.approx(0.0)


def test_対TOPIX相対はTOPIXが無ければNone():
    master = _master(("1000", "3650", "0111"))
    today, prev = [_bar("1000", 110)], [_bar("1000", 100)]

    with_topix = _only(compute_sector_features("2026-08-28", today, prev, master, 3.0))
    without = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert with_topix.excess_ret_vs_topix == pytest.approx(7.0)
    assert without.excess_ret_vs_topix is None


# ------------------------------------------------------------------
# VWAP・終値位置（同一日内なので生値）
# ------------------------------------------------------------------
def test_VWAPは売買代金を出来高で割って求める():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    # 1000: 終値105 > VWAP100 / 2000: 終値95 < VWAP100
    today = [
        _bar("1000", 105, volume=1000.0, turnover=100_000.0),
        _bar("2000", 95, volume=1000.0, turnover=100_000.0),
    ]

    features = _only(compute_sector_features("2026-08-28", today, today, master))
    assert features.above_vwap_pct == pytest.approx(50.0)


def test_終値位置と高値圏引け比率を計算する():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [
        _bar("1000", 100, high=100, low=90),   # (100-90)/(100-90) = 1.0 高値引け
        _bar("2000", 90, high=100, low=90),    # 0.0 安値引け
    ]

    features = _only(compute_sector_features("2026-08-28", today, today, master))

    assert features.high_close_pct == pytest.approx(50.0)
    assert features.close_location_median == pytest.approx(0.5)


def test_値幅ゼロの銘柄は終値位置の分母から外す():
    """ストップ高安や無風の日にゼロ除算しない。"""
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [
        _bar("1000", 100, high=100, low=100),   # 値幅ゼロ
        _bar("2000", 100, high=100, low=90),    # 1.0
    ]

    features = _only(compute_sector_features("2026-08-28", today, today, master))
    assert features.high_close_pct == pytest.approx(100.0)  # 判定できた1件のうち1件


def test_終値が始値を上回った比率を別に持つ():
    """終値位置だけでは「安値から回復」と「寄りから強い」を区別できない。

    日足しか無い以上そこは原理的に分離できないため、始値比を併記して
    読み手が切り分けられるようにする。
    """
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [
        _bar("1000", 100, open_=90, high=100, low=88),   # 寄りから上げて高値引け
        _bar("2000", 100, open_=110, high=115, low=95),  # 寄り天だが安値からは戻した
    ]

    features = _only(compute_sector_features("2026-08-28", today, today, master))
    assert features.close_above_open_pct == pytest.approx(50.0)


# ------------------------------------------------------------------
# 欠損の扱い
# ------------------------------------------------------------------
@pytest.mark.parametrize("missing", ["prev", "today"])
def test_調整後終値が片側だけ欠けた銘柄は騰落の分母から外す(missing):
    """片側だけ生値 C に置き換えると、1→2分割の日に −50% と誤認する（独立レビュー4）。"""
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    prev_split = _bar("1000", 100.0, adj_close=50.0)
    today_split = _bar("1000", 50.0, adj_close=50.0)
    if missing == "prev":
        prev_split["AdjC"] = None
    else:
        today_split["AdjC"] = None
    today = [today_split, _bar("2000", 110.0)]
    prev = [prev_split, _bar("2000", 100.0)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.compared == 1
    assert features.ret_equal_weighted == pytest.approx(10.0)


def test_大型株の騰落が欠けたら時価総額加重の騰落率を出さない():
    """残りの小型株だけで加重すると業種の符号が逆になる（独立レビュー6）。"""
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    big_today = _bar("1000", 99.0, market_cap=9900.0)
    big_today["AdjC"] = None
    today = [big_today, _bar("2000", 110.0, market_cap=110.0)]
    prev = [_bar("1000", 100.0, market_cap=9900.0), _bar("2000", 100.0, market_cap=100.0)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.compared == 1
    assert features.ret_cap_weighted is None


def test_全銘柄そろえば大型株の重みで符号が決まる():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [_bar("1000", 99.0, market_cap=9801.0), _bar("2000", 110.0, market_cap=110.0)]
    prev = [_bar("1000", 100.0, market_cap=9900.0), _bar("2000", 100.0, market_cap=100.0)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.ret_cap_weighted == pytest.approx(-0.89, abs=0.01)


def test_売買代金の大きい銘柄に時価総額が無ければ時価総額加重の騰落率を出さない():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [_bar("1000", 99.0, turnover=9900.0), _bar("2000", 110.0, turnover=100.0)]
    prev = [_bar("1000", 100.0, market_cap=None), _bar("2000", 100.0, market_cap=100.0)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.compared == 2
    assert features.ret_cap_weighted is None


def test_小型株に時価総額が無いだけなら時価総額加重の騰落率を出す():
    """7銘柄の空運業で小型2銘柄に時価総額が無いだけで止めない（2026-12-18 実測）。"""
    master = _master(*[(str(1000 + i), "3650", "0111") for i in range(7)])
    today = [
        _bar(str(1000 + i), 101.0, turnover=(1.0 if i < 2 else 1000.0),
             market_cap=(None if i < 2 else 1010.0))
        for i in range(7)
    ]
    prev = [
        _bar(str(1000 + i), 100.0, turnover=(1.0 if i < 2 else 1000.0),
             market_cap=(None if i < 2 else 1000.0))
        for i in range(7)
    ]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.ret_cap_weighted == pytest.approx(1.0)


def _two_member_case():
    """独立レビュー7の再現: A（時価総額90・−5%）と B（10・＋10%）。正常なら −3.5%。"""
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = {
        "1000": _bar("1000", 95.0, turnover=90.0, market_cap=85.5),
        "2000": _bar("2000", 110.0, turnover=10.0, market_cap=11.0),
    }
    prev = {
        "1000": _bar("1000", 100.0, market_cap=90.0),
        "2000": _bar("2000", 100.0, market_cap=10.0),
    }
    return master, today, prev


def _cap_ret(master, today, prev):
    features = compute_sector_features("2026-08-28", list(today.values()), list(prev.values()), master)
    return _only(features).ret_cap_weighted


def test_欠けの無い2銘柄は大型株の重みで計算する():
    assert _cap_ret(*_two_member_case()) == pytest.approx(-3.5)


def test_大型株の当日の足が丸ごと欠けたら時価総額加重の騰落率を出さない():
    master, today, prev = _two_member_case()
    del today["1000"]
    assert _cap_ret(master, today, prev) is None


def test_大型株の前日の足が丸ごと欠けたら時価総額加重の騰落率を出さない():
    master, today, prev = _two_member_case()
    del prev["1000"]
    assert _cap_ret(master, today, prev) is None


def test_大型株の時価総額と調整後終値が欠けたら時価総額加重の騰落率を出さない():
    master, today, prev = _two_member_case()
    prev["1000"]["MktCap"] = None
    today["1000"]["MktCap"] = None
    today["1000"]["AdjC"] = None
    assert _cap_ret(master, today, prev) is None


def test_時価総額も売買代金も無く大きさが分からなければ出さない():
    master, today, prev = _two_member_case()
    prev["1000"]["MktCap"] = None
    today["1000"]["MktCap"] = None
    for bars in (today, prev):
        for bar in bars.values():
            bar["Va"] = None
    assert _cap_ret(master, today, prev) is None


def test_売買が成立したのに時価総額も売買代金も無い大型株があれば出さない():
    """出来高・終値があるのに代金0扱いにすると、符号が逆のまま自己点検を通る（独立レビュー8）。"""
    master, today, prev = _two_member_case()
    for bars in (today, prev):
        bars["1000"]["MktCap"] = None
        bars["1000"]["Va"] = None
    assert _cap_ret(master, today, prev) is None


def test_時価総額の無い銘柄の売買代金は日ごとに割合を見る():
    """当日は1%台でも前日に20%を占めていれば、大きさが分からないので出さない（独立レビュー8）。"""
    master, today, prev = _two_member_case()
    for bars in (today, prev):
        bars["1000"]["MktCap"] = None
    today["1000"]["Va"] = 1.2
    today["2000"]["Va"] = 100.0
    prev["1000"]["Va"] = 20.0
    prev["2000"]["Va"] = 80.0
    assert _cap_ret(master, today, prev) is None


def test_両日とも売買の無い時価総額不明の銘柄は代表性の判定から外す():
    """時価総額も出来高も終値も無い足（売買不成立）が毎日数銘柄ある（2026-12-18 実測）。"""
    master, today, prev = _two_member_case()
    master.append({"Code": "3000", "S33": "3650", "Mkt": "0111"})
    today["3000"] = {"Code": "3000", "C": None, "Vo": None, "Va": None, "AdjC": None, "MktCap": None}
    prev["3000"] = {"Code": "3000", "C": None, "Vo": None, "Va": None, "AdjC": None, "MktCap": None}
    assert _cap_ret(master, today, prev) == pytest.approx(-3.5)


def test_時価総額がそろっていれば売買代金が無くても計算する():
    master, today, prev = _two_member_case()
    for bars in (today, prev):
        for bar in bars.values():
            bar["Va"] = None
    assert _cap_ret(master, today, prev) == pytest.approx(-3.5)


def test_前日の足が無い銘柄は騰落の分母から外す():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [_bar("1000", 110), _bar("2000", 110)]
    prev = [_bar("1000", 100)]  # 2000 は新規上場

    features = _only(compute_sector_features("2026-08-28", today, prev, master))

    assert features.constituents == 2
    assert features.compared == 1
    assert features.advancing_pct == pytest.approx(100.0)  # 判定できた1件が上昇


def test_当日の足が無い銘柄でも構成銘柄数には数える():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [_bar("1000", 110)]
    prev = [_bar("1000", 100), _bar("2000", 100)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master))
    assert features.constituents == 2
    assert features.compared == 1


def test_全滅していれば比率はNoneにする():
    master = _master(("1000", "3650", "0111"))
    features = _only(compute_sector_features("2026-08-28", [], [], master))

    assert features.constituents == 1
    assert features.compared == 0
    assert features.above_vwap_pct is None
    assert features.ret_cap_weighted is None


# ------------------------------------------------------------------
# 売買代金上位バスケット
# ------------------------------------------------------------------
def test_売買代金上位Nとそのシェアを算出する():
    master = _master(*[(f"{i}000", "3650", "0111") for i in range(1, 6)])
    today = [
        _bar("1000", 100, volume=1000.0, turnover=500.0),
        _bar("2000", 100, volume=1000.0, turnover=300.0),
        _bar("3000", 100, volume=1000.0, turnover=100.0),
        _bar("4000", 100, volume=1000.0, turnover=60.0),
        _bar("5000", 100, volume=1000.0, turnover=40.0),
    ]

    features = _only(compute_sector_features("2026-08-28", today, today, master, top_n=2))

    assert features.turnover_total == pytest.approx(1000.0)
    assert features.top_n_codes == ("1000", "2000")
    assert features.top_n_turnover_share == pytest.approx(80.0)


def test_上位バスケットの状態を件数で持つ():
    master = _master(("1000", "3650", "0111"), ("2000", "3650", "0111"))
    today = [
        # VWAP=100、終値105で高値引け
        _bar("1000", 105, high=105, low=95, volume=1000.0, turnover=100_000.0),
        # VWAP=100、終値95で安値引け
        _bar("2000", 95, high=105, low=95, volume=1000.0, turnover=100_000.0),
    ]
    prev = [_bar("1000", 100), _bar("2000", 100)]

    features = _only(compute_sector_features("2026-08-28", today, prev, master, top_n=2))

    assert features.top_n_above_vwap == 1
    assert features.top_n_high_close == 1
    assert features.top_n_advancing == 1


# ------------------------------------------------------------------
# 将来リターン（検証専用）
# ------------------------------------------------------------------
def _rows(*returns):
    return [
        {"date": f"2026-08-{i + 1:02d}", "s33_code": "3650",
         "ret_cap_weighted": r, "excess_ret_vs_topix": r / 2}
        for i, r in enumerate(returns)
    ]


def test_将来リターンは翌営業日から複利で積む():
    result = compute_forward_returns(_rows(1.0, 2.0, 3.0, 4.0), horizons=(1, 3))

    first = result["2026-08-01|3650"]
    assert first["fwd_ret_1d"] == pytest.approx(2.0)
    # 1.02 * 1.03 * 1.04 - 1 = 9.2624%
    assert first["fwd_ret_3d"] == pytest.approx(9.2624, abs=0.001)


def test_超過リターンは単純合計で積む():
    """差分は複利にしない（対TOPIXの累積は加算が素直）。"""
    result = compute_forward_returns(_rows(1.0, 2.0, 3.0, 4.0), horizons=(3,))
    # 1.0 + 1.5 + 2.0
    assert result["2026-08-01|3650"]["fwd_excess_3d"] == pytest.approx(4.5)


def test_先の営業日が足りない行はNoneのままにする():
    """直近の行は後日データが増えてから埋まる。打ち切らない。"""
    result = compute_forward_returns(_rows(1.0, 2.0), horizons=(1, 3))

    last = result["2026-08-02|3650"]
    assert last["fwd_ret_1d"] is None
    assert last["fwd_ret_3d"] is None


def test_途中に欠損があればその窓はNoneにする():
    rows = _rows(1.0, 2.0, 3.0)
    rows[1]["ret_cap_weighted"] = None

    result = compute_forward_returns(rows, horizons=(1, 2))
    assert result["2026-08-01|3650"]["fwd_ret_1d"] is None
    assert result["2026-08-01|3650"]["fwd_ret_2d"] is None


def test_業種ごとに独立して計算する():
    rows = [
        {"date": "2026-08-01", "s33_code": "3650", "ret_cap_weighted": 1.0,
         "excess_ret_vs_topix": 0.5},
        {"date": "2026-08-02", "s33_code": "3650", "ret_cap_weighted": 2.0,
         "excess_ret_vs_topix": 1.0},
        {"date": "2026-08-01", "s33_code": "3200", "ret_cap_weighted": -1.0,
         "excess_ret_vs_topix": -0.5},
        {"date": "2026-08-02", "s33_code": "3200", "ret_cap_weighted": -2.0,
         "excess_ret_vs_topix": -1.0},
    ]
    result = compute_forward_returns(rows, horizons=(1,))

    assert result["2026-08-01|3650"]["fwd_ret_1d"] == pytest.approx(2.0)
    assert result["2026-08-01|3200"]["fwd_ret_1d"] == pytest.approx(-2.0)


def test_NaNは欠損として扱い伝播させない():
    """pandas 経由で読むと None は NaN になる。NaN を通すと計算結果まで NaN になり、
    そのまま DB へ書き込まれて欠損が静かに汚染される（2026-09-01 の実障害）。
    """
    rows = _rows(1.0, 2.0, 3.0)
    rows[1]["ret_cap_weighted"] = float("nan")

    result = compute_forward_returns(rows, horizons=(1, 2))

    assert result["2026-08-01|3650"]["fwd_ret_1d"] is None
    assert result["2026-08-01|3650"]["fwd_ret_2d"] is None


def test_日付順が崩れていても並べ替えて計算する():
    rows = list(reversed(_rows(1.0, 2.0, 3.0)))
    result = compute_forward_returns(rows, horizons=(1,))
    assert result["2026-08-01|3650"]["fwd_ret_1d"] == pytest.approx(2.0)
