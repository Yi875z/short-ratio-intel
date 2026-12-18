"""需給観測チェックリスト（OBSERVATION_ONLY）のテスト。"""
from datetime import date

from src.ai_engine.report_lint import lint_report_markdown
from src.macro_context.institutional_observations import (
    EVENT_RULES,
    MONTHLY_RULES,
    OBSERVATION_DISCLAIMER,
    build_observation_prompt_block,
    build_observation_set,
    event_rule_key,
    format_observation_lines,
    missing_monthly_rules,
    observation_periods_for_month,
    observation_periods_for_year,
)
from src.macro_context.market_events import MarketEvent
from src.macro_context.pipeline_health import check_observation_rules


def test_every_month_has_complete_rule():
    assert missing_monthly_rules() == []
    for month, rule in MONTHLY_RULES.items():
        assert 1 <= month <= 12
        assert rule.investigate and rule.compare and rule.falsify and rule.evidence


def test_rules_do_not_assert_direction_as_fact():
    """観点の文面に、売買方向の断定（必ず・毎年）を入れない。"""
    rules = list(MONTHLY_RULES.values()) + list(EVENT_RULES.values())
    for rule in rules:
        text = " ".join(rule.lines())
        for banned in ("必ず", "毎年", "確実", "売ってくる", "買ってくる"):
            assert banned not in text, (rule.rule_id, banned)


def test_us_year_turn_counts_us_sessions_across_new_year():
    """2026年末: 米国はクリスマス休場を除いた最後の5営業日＋2027年の最初の2営業日。"""
    period = next(p for p in observation_periods_for_year(2026) if p.kind == "us_year_turn")
    # 12/24(木)・12/28(月)〜12/31(木)。12/25(金)は休場
    assert period.start == date(2026, 12, 24)
    # 1/1(金)は休場、1/4(月)・1/5(火)
    assert period.end == date(2027, 1, 5)


def test_tokyo_year_end_skips_dec31_closure():
    """東証は12/31が休業なので、年末の期末は12/30。"""
    q4 = next(p for p in observation_periods_for_year(2026) if p.kind == "quarter_end" and p.start.month == 12)
    assert q4.start == date(2026, 12, 30)


def test_fiscal_year_start_skips_weekend():
    p = next(p for p in observation_periods_for_year(2027) if p.kind == "jp_fiscal_start")
    assert p.start == date(2027, 4, 1)  # 木曜


def test_unsupported_year_returns_nothing_instead_of_guessing():
    assert observation_periods_for_year(2019) == []


def test_january_view_includes_year_turn_started_in_december():
    kinds = {p.kind for p in observation_periods_for_month(2027, 1)}
    assert "us_year_turn" in kinds


def test_event_rule_mapping_and_cap():
    def ev(kind, category):
        return MarketEvent(date(2026, 12, 18), "x", category, "JP", kind=kind)

    assert event_rule_key(ev("boj", "macro")) == "policy"
    assert event_rule_key(ev("sq", "derivatives")) == "derivatives"
    assert event_rule_key(ev("msci", "index_rebalance")) == "index_rebalance"
    assert event_rule_key(ev("cpi", "macro")) is None

    events = [ev("boj", "macro"), ev("sq", "derivatives"), ev("msci", "index_rebalance"),
              ev("fomc", "macro")]
    obs = build_observation_set(2026, 12, events)
    assert len(obs.event_rules) == 2  # 最大2件
    assert obs.quarter_rule is not None


def test_prompt_block_uses_target_date_and_disclaimer():
    block = build_observation_prompt_block("2026-12-18")
    assert "OBSERVATION_ONLY" in block
    assert OBSERVATION_DISCLAIMER in block
    assert "12月" in block
    assert "保留" in block
    bad = build_observation_prompt_block("not-a-date")
    assert "解釈に失敗" in bad


def test_format_lines_start_with_disclaimer():
    obs = build_observation_set(2027, 5)
    lines = format_observation_lines(obs)
    assert lines[0] == OBSERVATION_DISCLAIMER
    assert obs.quarter_rule is None


def test_health_check_quiet_when_complete():
    assert check_observation_rules(date(2026, 12, 18)) == []


def test_lint_flags_entity_flow_assertion():
    issues = lint_report_markdown("年末なのでヘッジファンドが売った。")
    assert any(i.code == "entity_flow_asserted" for i in issues)


def test_lint_allows_hedged_or_confirmed_entity_statements():
    ok = [
        "年末調整でヘッジファンドが売った可能性はあるが、主体の証拠が無く保留。",
        "海外投資家は現物を売り越した（投資部門別）。",
        "年金が買い越したかは推定にとどまる。",
    ]
    for line in ok:
        issues = lint_report_markdown(line)
        assert not any(i.code == "entity_flow_asserted" for i in issues), line


def test_lint_entity_flow_review_cases():
    """独立レビュー（2026-12-18）で見逃し・誤検知だった文。"""
    flagged = [
        "年末なのでHFが売った。年金は保留。",
        "CTAが先物を売り越している。",
        "ヘッジファンドは、先物を売った。",
    ]
    for text in flagged:
        assert any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
    allowed = ["年金が買ったとは限らない。", "年金が買ったとは断定できない。"]
    for text in allowed:
        assert not any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text


def test_missing_month_rule_keeps_screen_and_prompt_working(monkeypatch):
    """月の観点が欠けても、画面・AI は止めずに「未登録」と出し、自己点検が鳴る。"""
    from src.macro_context import institutional_observations as mod

    rules = dict(mod.MONTHLY_RULES)
    rules.pop(10)
    monkeypatch.setattr(mod, "MONTHLY_RULES", rules)
    block = mod.build_observation_prompt_block("2026-10-15")
    assert "未登録" in block
    assert any("10月" in i.message for i in check_observation_rules(date(2026, 10, 15)))


ENTITY_FLOW_FLAGGED = [
    "年末なのでHFが売った。年金は保留。",
    "CTAが先物を売り越している。",
    "ヘッジファンドは、先物を売った。",
    "年金が買ったと断定できる。",
    "ヘッジファンドの一部投資家が売った。",
    "HFは保留だが、CTAが売った。",
    "年金が売ったに違いない。",
]
ENTITY_FLOW_ALLOWED = [
    "年金が買ったとは限らない。",
    "年金が買ったとは断定できない。",
    "年金は売り越していない。",
    "年金は買い越しに転じていない。",
    "年金の買いは不明だが、海外勢は売り越した。",
    "年金の買い需要が意識された",
    "海外投資家は売り越した",
    "HFの売りか個人の売りかは不明",
    "HFが売ったかどうかは未確認。",
    "年金の配分の戻しは買い方向にもなり得る",
]


def test_lint_entity_flow_second_review_cases():
    """2回目の独立レビュー（2026-12-18）の見逃し・誤検知の例。主張ごとに保留・否定を判定する。"""
    for text in ENTITY_FLOW_FLAGGED:
        assert any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
    for text in ENTITY_FLOW_ALLOWED:
        assert not any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text


ENTITY_FLOW_FLAGGED_3RD = [
    "HFが売った一方でCTAは買っていない。",
    "年金が売った後も指数は下げていない。",
    "HFが売った後も下落は止まらなかった。",
    "HFが売った（年金は未確認）。",
    "HFは売り越していないが、引けに現物を買った。",
    "CTA（トレンド追随型の投資家）が売った。",
    "CTAは先物を空売りした。",
    "年金が買ったと報じられた。",
]
ENTITY_FLOW_ALLOWED_3RD = [
    "年金は買い戻しを見送った。",
    "CTAは買い戻しを検討している。",
    "HFは買い戻してはいない。",
    "年金は売り越しに転じず。",
    "年金は買い越しておらず、横ばいだ。",
    "年金は不明、外国人投資家が売り越した。",
    "HFは様子見、証券自己が売った。",
    "年金の動向は不明で、銀行が買った。",
    "CTA（トレンド追随型、推定）が売った。",
    "CTAが売ったとみられる。",
    "HFが売却した模様だ。",
    "年金が売ったとの見方もある。",
]


def test_lint_entity_flow_third_review_cases():
    """3回目の独立レビュー（2026-12-18）の例。否定は述語に直接続く形だけ、名詞の買い戻しは拾わない。"""
    for text in ENTITY_FLOW_FLAGGED_3RD:
        assert any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
    for text in ENTITY_FLOW_ALLOWED_3RD:
        assert not any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text


ENTITY_FLOW_FLAGGED_4TH = [
    "HFが銀行株を買った。",
    "CTAは投信を売った。",
    "HFは自己勘定で売った。",
    "年金は信託銀行株を買った。",
    "HFは個人向け国債を売った。",
    "CTAが先物を売り越しました。",
    "HFは先物を売却し、撤退した。",
    "年金が売りました。",
    "年金が買った、規模は未確認。",
    "HFは売ったが、規模は未確認。",
    "HFが売った・規模は未確認。",
]
ENTITY_FLOW_ALLOWED_4TH = [
    "HFは推定だが、先物を売った。",
    "HFが売ったとの情報が、まだ未確認だ。",
    "HFが売ったとの見方が、広がった。",
    "HFは売り越してなく、横ばいだ。",
    "HFは売り越しておらぬ。",
    "年金は売り越しておりません。",
    "年金は売りませんでした。",
    "HFは様子見、銀行は買った。",
]


def test_lint_entity_flow_fourth_review_cases():
    """4回目の独立レビュー（2026-12-18）の例。別主体は「名＋が/は」で区切り、保留語は掛かる範囲だけで見る。"""
    for text in ENTITY_FLOW_FLAGGED_4TH:
        assert any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
    for text in ENTITY_FLOW_ALLOWED_4TH:
        assert not any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text


ENTITY_FLOW_FLAGGED_5TH = [
    "HFは現物を売った可能性があるが、先物は買った。",
    "HFは先物を売ったかもしれないが、現物は買った。",
    "CTAは前日の動きが未確認だが、今日は先物を売った。",
    "年金が買ったと報じられたが、規模は未確認だ。",
    "年金は銀行株が下げた局面で先物を買った。",
    "HFも先物を売った。",
]
ENTITY_FLOW_ALLOWED_5TH = [
    "年金は様子見で、海外勢も先物を売った。",
    "年金は様子見で、海外投資家も先物を売った。",
    "年金が買ったとは考えにくい。",
    "HFは先物を売ったという確証はない。",
    "HFは売ったとの情報が、まだ未確認だ。",
]


def test_lint_entity_flow_fifth_review_cases():
    """5回目の独立レビュー（2026-12-18）の例。前の売買の保留語は次の述語へ持ち越さない。"""
    for text in ENTITY_FLOW_FLAGGED_5TH:
        assert any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
    for text in ENTITY_FLOW_ALLOWED_5TH:
        assert not any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text


ENTITY_FLOW_FLAGGED_6TH = [
    "HFは上場投信も売った。",
    "年金は上場投信も買った。",
    "年金は株式に加え、上場投信も買った。",
    "CTAは投信も売った。",
    "HFは売った可能性があるが、先物は買った。",
    "HFは売ったと報じられていますが、規模は未確認です。",
]


def test_lint_entity_flow_sixth_review_cases():
    """6回目の独立レビュー（2026-12-18）の例。上場投信は主体でなく商品。"""
    for text in ENTITY_FLOW_FLAGGED_6TH:
        assert any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
    for text in ["HFは様子見で、海外勢も売った。", "海外投資家も先物を買った。"]:
        assert not any(i.code == "entity_flow_asserted" for i in lint_report_markdown(text)), text
