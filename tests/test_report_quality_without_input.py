"""生成時の入力が無い評価で、実在した市場データを「入力にない」と減点しない（独立レビュー 2026-12-18 B-1）。"""
from src.ai_engine.report_quality import evaluate_report_quality

MD = "- **根拠**: SOX指数+8.65%の急騰 / ドル円161.51円への円安進行"


def _codes(quality):
    return [item.check_name for item in quality.items if not item.passed]


def test_saved_report_without_input_is_not_penalised_for_market_data():
    assert "unverified_market_data" not in _codes(evaluate_report_quality(MD, ""))


def test_generation_time_check_still_flags_data_missing_from_input():
    quality = evaluate_report_quality(MD, "", input_text="【ライブ市場気配】 ナスダック100 のみ")
    assert "unverified_market_data" in _codes(quality)


def test_generation_time_check_passes_data_present_in_input():
    quality = evaluate_report_quality(MD, "", input_text="SOX半導体指数 10,180.03pt / ドル円 161.51円")
    assert "unverified_market_data" not in _codes(quality)
