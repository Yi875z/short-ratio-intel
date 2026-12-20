"""比率の低下の定義と、東証全体の値の出所をプロンプトが正しく伝えるか（独立レビュー 2026-12-18 B-4・B-5）。"""
from src.ai_engine import prompt_builder as pb


def test_ratio_decline_is_not_described_as_fewer_new_shorts():
    system = pb.build_system_prompt()
    assert "空売り比率の低下は「新規の空売りが減った」ことであり" not in system
    assert "空売り代金が増えても比率は下がる" in system


def test_official_market_total_keeps_the_label():
    line = pb._market_ratio_line({"market_ratio": 40.51, "market_source": "market_total"})
    assert line == "【東証全体の空売り比率】: 40.51%"


def test_sector_average_is_not_called_the_market_total():
    line = pb._market_ratio_line({"market_ratio": 41.2, "market_source": "sector_average", "sector_count": 33})
    assert "未取得" in line and "33業種の単純平均 41.2%" in line


def test_sector_average_states_the_real_number_of_sectors():
    """欠測があるのに「33業種の平均」と書かない（最終再レビュー 2026-12-18 RR-6）。"""
    line = pb._market_ratio_line({"market_ratio": 41.2, "market_source": "sector_average", "sector_count": 30})
    assert "取得できた30業種の単純平均" in line and "3業種は欠測" in line and "33業種の単純平均" not in line
    line = pb._market_ratio_line({"market_ratio": 41.2, "market_source": "sector_average"})
    assert "業種数は未確認" in line
    line = pb._market_ratio_line({"market_ratio": 41.2, "market_source": "sector_average", "sector_count": 34})
    assert "データの異常の可能性" in line and "33業種の単純平均" not in line  # 再レビュー R5-8
    assert "【東証全体の空売り比率】: 41.2%" not in line
