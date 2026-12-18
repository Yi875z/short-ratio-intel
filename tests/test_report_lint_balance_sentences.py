"""残高・建玉の語彙の検査を節単位にする（独立レビュー 2026-12-18 B-2・再レビュー F-1）。

正しい注意書きを high で落とさず、同じ行の別の文にある断定は見逃さない。
"""
import pytest

from src.ai_engine.report_lint import lint_report_markdown


def _balance_issues(text: str) -> list:
    return [i for i in lint_report_markdown(text) if i.code == "flow_as_balance"]


@pytest.mark.parametrize("text", [
    # 12/17 dots の実文（建玉の解消は識別できない、という正しい注意）
    "解釈: 分母の拡大ではなく、分母より分子が縮小した結果。反発と日次空売り代金の減少は併存するが、建玉の解消は識別できない。",
    # 12/18 Gemini の実文（残高の減少と誤認しやすい、という正しい注意）
    "- **Retail Trap**: 全市場の空売り比率が40.51%へ下落したことを「空売り残高の減少・機関投資家の買い戻し完了」と誤認しやすいが、実際は分母膨張の見かけの効果。",
    "空売り比率から空売り残高の変化は判別できない。",
    "空売り残高は未確認のため、残高データで別途確認が必要。",
])
def test_cautionary_sentences_pass(text):
    assert _balance_issues(text) == []


@pytest.mark.parametrize("text", [
    "空売り比率の低下で空売り残高が減少した。",
    # 同じ行の別の文に「確認」があっても、断定の文は見逃さない
    "空売り残高が減少した。翌日も確認する。",
    "価格規制ありの残高が高水準で残っており、下押し圧力が続く。",
    # 独立再レビュー 2026-12-18 F-1: 別の節の否定語で断定を見逃さない
    "空売り残高は減少したが、その原因は分からない。",
    "空売り建玉は解消されたが、主体は識別できない。",
    "空売り残高は増加しており、これを一時的な動きと誤認してはいけない。",
    "空売り残高が減少したが、翌日の方向は判別できない。",
    # 空売りの話かどうかは行で見る（後半の文に主語が無くても逃さない）
    "空売り比率が低下した。残高も減少した。",
])
def test_flow_described_as_balance_is_flagged(text):
    issues = _balance_issues(text)
    assert len(issues) == 1 and issues[0].severity == "high"
