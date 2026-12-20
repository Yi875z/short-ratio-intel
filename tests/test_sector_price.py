"""業種騰落率（DB の自前計算値）の読み込みと4象限判定のテスト（ネットワーク非依存）。"""
import pandas as pd
import pytest

from config.sectors import SECTORS_S33
from src.macro_context import sector_price
from src.macro_context.sector_price import (
    SOURCE_LABEL,
    format_quadrant,
    returns_by_sector_code,
    rows_to_returns,
)

_CODES = [c for c in SECTORS_S33 if c != "9999"]


def _rows(date="2026-12-18", value=0.5):
    return [{"date": date, "s33_code": c, "ret_cap_weighted": value} for c in _CODES]


# ------------------------------------------------------------------
# 行 → 騰落率
# ------------------------------------------------------------------

def test_rows_to_returns_maps_all_33_sectors():
    out = rows_to_returns(_rows(), "2026-12-18")

    assert list(out) == _CODES
    assert out["0050"]["sector_name"] == "水産・農林業"
    assert out["0050"]["change_pct"] == 0.5
    assert out["0050"]["as_of"] == "2026-12-18"


def test_rows_to_returns_ignores_other_dates():
    """対象日以外の行を前日・翌日の代わりに使わない。"""
    rows = _rows("2026-12-17", 1.0) + _rows("2026-12-18", -1.0)

    out = rows_to_returns(rows, "2026-12-18")

    assert {r["change_pct"] for r in out.values()} == {-1.0}
    assert rows_to_returns(rows, "2026-12-16") == {}


def test_rows_to_returns_skips_missing_values_without_filling():
    """欠けた業種を0で埋めない（4象限で方向を決めつけないため）。"""
    rows = _rows()
    rows[0]["ret_cap_weighted"] = None
    rows[1]["ret_cap_weighted"] = float("nan")
    rows[2]["ret_cap_weighted"] = "x"

    out = rows_to_returns(rows, "2026-12-18")

    assert len(out) == 30
    assert _CODES[0] not in out and _CODES[1] not in out and _CODES[2] not in out


def test_rows_to_returns_excludes_other_bucket_and_rounds():
    rows = [
        {"date": "2026-12-18", "s33_code": "9999", "ret_cap_weighted": 1.0},
        {"date": "2026-12-18 00:00:00", "s33_code": "3650", "ret_cap_weighted": 0.7581},
    ]

    out = rows_to_returns(rows, "2026-12-18")

    assert list(out) == ["3650"]
    assert out["3650"]["change_pct"] == pytest.approx(0.76)


def test_rows_to_returns_ignores_unknown_codes():
    """未知のコードで33業種そろったように見せかけない（独立レビュー nit）。"""
    rows = _rows()[1:] + [{"date": "2026-12-18", "s33_code": "XXXX", "ret_cap_weighted": 1.0}]

    out = rows_to_returns(rows, "2026-12-18")

    assert len(out) == 32
    assert "XXXX" not in out


def test_system_prompt_describes_self_computed_returns():
    """システム指示が旧取得元（業種別株価指数）の前提を残さない（独立レビュー important）。"""
    from src.ai_engine.prompt_builder import build_system_prompt

    text = build_system_prompt()
    assert "自前計算" in text
    assert "同じ業種の株価指数の前日騰落率" not in text
    assert "両方入っていて" in text


def test_source_label_says_it_is_not_the_official_index():
    assert "自前計算" in SOURCE_LABEL
    assert "そのものではない" in SOURCE_LABEL


def test_no_scraping_of_robots_disallowed_site():
    """nikkei225jp.com は robots.txt が /_data/ を禁止。取得コードを持たない（2026-12-18）。"""
    import inspect

    src = inspect.getsource(sector_price)
    assert "requests" not in src.split('"""', 2)[2]
    assert not hasattr(sector_price, "SOURCE_URL")


# ------------------------------------------------------------------
# DB 読み込みの fail-soft
# ------------------------------------------------------------------

def test_returns_by_sector_code_reads_db(monkeypatch):
    import src.storage.db as db

    calls = []

    def fake(date=None, **k):
        calls.append(date)
        return pd.DataFrame(_rows(date, 0.25))

    monkeypatch.setattr(db, "get_sector_flow_features_df", fake)

    out = returns_by_sector_code("2026-12-18")

    assert calls == ["2026-12-18"]
    assert len(out) == 33


def test_returns_by_sector_code_is_empty_when_db_fails(monkeypatch):
    import src.storage.db as db

    def boom(**k):
        raise RuntimeError("db down")

    monkeypatch.setattr(db, "get_sector_flow_features_df", boom)

    assert returns_by_sector_code("2026-12-18") == {}


def test_returns_by_sector_code_is_empty_without_rows(monkeypatch):
    import src.storage.db as db

    monkeypatch.setattr(db, "get_sector_flow_features_df", lambda **k: pd.DataFrame())

    assert returns_by_sector_code("2026-12-18") == {}
    assert returns_by_sector_code(None) == {}


# ------------------------------------------------------------------
# 4象限
# ------------------------------------------------------------------

def test_quadrants_cover_all_four_combinations():
    assert "売り吸収" in format_quadrant(2.5, 1.2)
    assert "方向性売り優勢" in format_quadrant(2.5, -1.2)
    assert "ショートカバー候補" in format_quadrant(-2.5, 1.2)
    assert "買い不在" in format_quadrant(-2.5, -1.2)


def test_quadrant_does_not_assert_short_covering():
    """比率の低下は売買代金に占める空売りの割合が下がっただけ。「主導」「踏み上げ」と断定しない（2026-09-30）。"""
    for dod, pct in [(2.5, 1.2), (-2.5, 1.2)]:
        label = format_quadrant(dod, pct)
        assert "主導" not in label and "踏み上げ" not in label


def test_quadrant_is_blank_when_either_side_is_missing():
    """株価が取れない業種で象限を断定しない。"""
    assert format_quadrant(None, 1.2) == ""
    assert format_quadrant(2.5, None) == ""
    assert format_quadrant(0.0, 1.2) == ""      # 前日比ゼロは方向を決めない


def test_quadrant_wording_avoids_assertions():
    """すべて可能性・候補の表現で、断定しない。"""
    for dod, pct in [(2.5, 1.2), (2.5, -1.2), (-2.5, 1.2), (-2.5, -1.2)]:
        label = format_quadrant(dod, pct)
        assert "可能性" in label or "候補" in label


# ------------------------------------------------------------------
# プロンプト側の fail-soft
# ------------------------------------------------------------------

def test_prompt_builder_swallows_fetch_errors(monkeypatch):
    """株価が取れなくてもレポート生成を止めない。"""
    from src.ai_engine import prompt_builder

    def boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(sector_price, "returns_by_sector_code", boom)

    assert prompt_builder._safe_sector_returns("2026-08-10") == {}


def test_quadrant_does_not_infer_amounts_from_the_ratio():
    """比率は割合なので、比率の上下だけで空売りの増加・後退を事実として書かない（独立再レビュー 2026-12-18 F-3）。"""
    assert "空売りの増加を買いがこなした" not in format_quadrant(2.5, 1.2)
    assert "実額で要確認" in format_quadrant(2.5, 1.2)
    assert "売り圧力後退でも" not in format_quadrant(-2.5, -1.2)
    assert "実額で要確認" in format_quadrant(-2.5, -1.2)


def test_出力スキーマは象限の無い業種の選択肢を持つ():
    """前日比がN/A・0の業種に、AIが方向性の象限を選ばされないようにする（独立レビュー6）。"""
    from src.ai_engine.output_schema import SectorAnalysis

    description = SectorAnalysis.model_json_schema()["properties"]["quadrant"]["description"]
    assert "前日比未取得・横ばい" in description
    assert "株価未取得" in description


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_有限でない騰落率は使わない(value):
    """「株価+inf%」をAIへ渡し、33件そろったと見なさない（独立レビュー7）。"""
    from src.macro_context.sector_price import rows_to_returns

    rows = [{"date": "2026-12-18", "s33_code": "3650", "ret_cap_weighted": value}]
    assert rows_to_returns(rows, "2026-12-18") == {}
