"""
AIレポートの品質チェックを画面表示用に集約する。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from src.ai_engine.report_lint import lint_report_markdown
from src.ai_engine.report_renderer import STATIC_GUARDRAILS


@dataclass(frozen=True)
class ReportQualityItem:
    category: str
    check_name: str
    passed: bool
    severity: str
    message: str
    evidence: str = ""


@dataclass(frozen=True)
class ReportQualitySummary:
    items: list[ReportQualityItem]

    @property
    def failed_items(self) -> list[ReportQualityItem]:
        return [item for item in self.items if not item.passed]

    @property
    def high_count(self) -> int:
        return sum(1 for item in self.failed_items if item.severity == "high")

    @property
    def medium_count(self) -> int:
        return sum(1 for item in self.failed_items if item.severity == "medium")

    @property
    def score_pct(self) -> float:
        if not self.items:
            return 100.0
        return round((len(self.items) - len(self.failed_items)) / len(self.items) * 100, 1)

    @property
    def status_label(self) -> str:
        if self.high_count:
            return "要修正"
        if self.medium_count:
            return "要確認"
        if self.failed_items:
            return "軽微な確認"
        return "OK"

    def to_rows(self, include_passed: bool = False) -> list[dict]:
        rows = []
        for item in self.items:
            if item.passed and not include_passed:
                continue
            rows.append({
                "category": item.category,
                "check": item.check_name,
                "result": "OK" if item.passed else "要確認",
                "severity": item.severity,
                "message": item.message,
                "evidence": item.evidence,
            })
        return rows


def build_quality_feedback_prompt_block(
    quality: ReportQualitySummary,
    max_items: int = 8,
) -> str:
    """品質チェック結果を再生成用プロンプトの改善メモに変換する。"""
    failed_items = sorted(
        quality.failed_items,
        key=lambda item: (
            {"high": 0, "medium": 1, "low": 2}.get(item.severity, 9),
            item.category,
            item.check_name,
        ),
    )
    if not failed_items:
        return ""

    lines = [
        "【前回AIレポート品質チェックからの改善メモ】",
        "- 注意: 以下は前回保存レポートの改善指示。今回入力された最新データを優先し、未確認データを事実として断定しない。",
        f"- 前回品質判定: {quality.status_label} / スコア {quality.score_pct:.1f}% / 失敗項目 {len(failed_items)}件",
        "- 修正すべき項目:",
    ]

    for item in failed_items[:max_items]:
        lines.append(
            f"  - [{item.severity}] {item.category}/{item.check_name}: {item.message}"
        )
        if item.evidence:
            lines.append(f"    evidence: {_clip_single_line(item.evidence, 160)}")

    lines.extend([
        "- 再生成時の指示:",
        "  - high項目は必ず解消する。",
        "  - 市場テーマ履歴・転換メモの主要テーマ名と変化状態を `dominant_market_themes` と `theme_shift_analysis` に反映する。",
        "  - 過剰断定表現は条件付き表現へ置き換える。",
        "  - 反証条件と未確認データの区別を明記する。入力に無い数値を作らない。",
    ])
    return "\n".join(lines)


def build_quality_review_markdown(
    quality: ReportQualitySummary,
    report_date: str = "",
    quality_feedback: str = "",
) -> str:
    """品質チェック結果を保存・共有しやすいMarkdownにする。"""
    title_date = f" {report_date}" if report_date else ""
    lines = [
        f"# AIレポート品質レビュー{title_date}",
        "",
        "## サマリー",
        f"- 判定: {quality.status_label}",
        f"- スコア: {quality.score_pct:.1f}%",
        f"- 重大: {quality.high_count}件",
        f"- 要確認: {len(quality.failed_items)}件",
        "",
        "## 未通過項目",
    ]

    if not quality.failed_items:
        lines.append("- 未通過項目はありません。")
    else:
        for item in quality.failed_items:
            lines.extend([
                f"### {item.category} / {item.check_name}",
                f"- severity: {item.severity}",
                f"- message: {item.message}",
            ])
            if item.evidence:
                lines.append(f"- evidence: {_clip_single_line(item.evidence, 300)}")
            lines.append("")

    if quality_feedback:
        lines.extend([
            "",
            "## 再生成用改善メモ",
            "",
            quality_feedback,
        ])

    return "\n".join(lines).strip() + "\n"


def build_quality_history_row(
    report_date: str,
    markdown: str,
    report_json: str | None = "",
    theme_transition_context: str = "",
    model_used: str = "",
    generated_at: Any = None,
) -> dict:
    """保存済みAIレポート1本分の品質履歴行を作る。"""
    quality = evaluate_report_quality(
        markdown,
        report_json,
        theme_transition_context=theme_transition_context,
    )
    total_checks = len(quality.items)
    failed_count = len(quality.failed_items)
    return {
        "date": report_date,
        "status": quality.status_label,
        "score_pct": quality.score_pct,
        "high_count": quality.high_count,
        "medium_count": quality.medium_count,
        "failed_count": failed_count,
        "passed_count": total_checks - failed_count,
        "total_checks": total_checks,
        "model_used": model_used or "",
        "generated_at": _format_generated_at(generated_at),
    }


def build_quality_comparison(
    before: dict | None,
    after: dict,
) -> dict:
    """再生成前後の品質履歴行を比較する。"""
    before_score = _number_or_none(before, "score_pct")
    after_score = float(after.get("score_pct", 0) or 0)
    before_failed = _int_or_none(before, "failed_count")
    after_failed = int(after.get("failed_count", 0) or 0)
    before_high = _int_or_none(before, "high_count")
    after_high = int(after.get("high_count", 0) or 0)

    score_delta = None if before_score is None else round(after_score - before_score, 1)
    failed_delta = None if before_failed is None else after_failed - before_failed
    high_delta = None if before_high is None else after_high - before_high

    has_improvement = (
        (score_delta is not None and score_delta > 0)
        or (failed_delta is not None and failed_delta < 0)
        or (high_delta is not None and high_delta < 0)
    )
    has_worsening = (
        (score_delta is not None and score_delta < 0)
        or (failed_delta is not None and failed_delta > 0)
        or (high_delta is not None and high_delta > 0)
    )

    if before is None:
        result_label = "新規生成"
    elif has_improvement and has_worsening:
        result_label = "一部改善"
    elif has_improvement:
        result_label = "改善"
    elif has_worsening:
        result_label = "悪化"
    else:
        result_label = "横ばい"

    return {
        "date": after.get("date", before.get("date") if before else ""),
        "result": result_label,
        "before_status": before.get("status", "") if before else "",
        "after_status": after.get("status", ""),
        "before_score_pct": before_score,
        "after_score_pct": after_score,
        "score_delta": score_delta,
        "before_failed_count": before_failed,
        "after_failed_count": after_failed,
        "failed_delta": failed_delta,
        "before_high_count": before_high,
        "after_high_count": after_high,
        "high_delta": high_delta,
        "before_generated_at": before.get("generated_at", "") if before else "",
        "after_generated_at": after.get("generated_at", ""),
    }


def build_quality_comparison_markdown(comparison: dict) -> str:
    """再生成前後の品質比較をMarkdownレビューにする。"""
    date_value = comparison.get("date", "")
    title_date = f" {date_value}" if date_value else ""
    lines = [
        f"# AIレポート再生成 品質比較{title_date}",
        "",
        "## サマリー",
        f"- 結果: {comparison.get('result', '')}",
        f"- 再生成前判定: {comparison.get('before_status', '') or 'なし'}",
        f"- 再生成後判定: {comparison.get('after_status', '')}",
        f"- スコア: {_format_optional_number(comparison.get('before_score_pct'), '%')} → {_format_optional_number(comparison.get('after_score_pct'), '%')} ({_format_delta(comparison.get('score_delta'), 'pt')})",
        f"- 未通過項目: {_format_optional_number(comparison.get('before_failed_count'), '件')} → {_format_optional_number(comparison.get('after_failed_count'), '件')} ({_format_delta(comparison.get('failed_delta'), '件')})",
        f"- 重大項目: {_format_optional_number(comparison.get('before_high_count'), '件')} → {_format_optional_number(comparison.get('after_high_count'), '件')} ({_format_delta(comparison.get('high_delta'), '件')})",
        "",
        "## メモ",
        "- この比較はAIレポート再生成直後の品質チェック結果を記録したものです。",
        "- 未通過項目が減っていても、市場データ・ニュース文脈・投資判断ガードレールの人間確認は継続してください。",
    ]
    return "\n".join(lines).strip() + "\n"


# 2026-09-30 の出力再編（31→19項目）に合わせた。旧形式のレポートにも同じ語が
# 含まれるものだけを選び、過去分の採点が再編で崩れないようにしている。
REQUIRED_MARKDOWN_SECTIONS = [
    ("本日の結論", "本日の結論"),
    ("現在の支配的マクロ背景", "現在の支配的マクロ背景"),
    ("需給レジーム", "需給レジーム"),
    ("JPX空売り内訳分析", "JPX空売り内訳分析"),
    ("市場テーマ判定", "市場テーマ判定"),
    ("注目業種", "注目業種"),
    ("シグナル履歴分析", "シグナル履歴分析"),
    ("Retail Trap vs Pro Intent", "Retail Trap vs Pro Intent"),
    ("確認条件", "確認条件"),
    ("投資判断ガードレール", "投資判断ガードレール"),
]

REQUIRED_GUARDRAIL_TERMS = [
    ("日次フロー明記", ["日次フロー", "JPX日次売買代金フロー"]),
    ("売買推奨ではない", ["売買推奨ではなく", "売買推奨ではない"]),
    ("反証条件", ["反証条件", "確認条件"]),
    ("未確認データ区別", ["未確認", "追加で見るべきデータ"]),
]

# investment_guardrails は描画側の固定文になったので AI の出力としては求めない。
REQUIRED_JSON_LIST_FIELDS = [
    ("dominant_market_themes", "市場テーマ候補", 1),
    ("confirmation_conditions", "翌営業日の確認条件", 3),
    ("false_positive_risks", "反証条件・誤判定リスク", 2),
]


# 生成時の入力と照合して初めて判定できる検査。入力が無い評価では採点しない。
UNVERIFIABLE_WITHOUT_INPUT = "unverified_market_data"


def evaluate_report_quality(
    markdown: str,
    report_json: str | None = "",
    input_text: str = "",
    theme_transition_context: str = "",
) -> ReportQualitySummary:
    """保存済みAIレポートの品質を軽量に評価する。"""
    items: list[ReportQualityItem] = []
    markdown = markdown or ""

    # 新形式（2026-09-30〜）は見出しと固定ガードレールを描画側が必ず出すので、それを採点すると
    # 中身が空のレポートでも点が入る（全欄空で75%・実レポートは49〜76%という逆転が起きた）。
    # 新形式ではAIが書いた欄だけを採点し、見出し・ガードレール語の点検は旧形式にだけ使う。
    is_new_format = STATIC_GUARDRAILS[0] in markdown

    if not is_new_format:
        for label, token in REQUIRED_MARKDOWN_SECTIONS:
            passed = token in markdown
            items.append(ReportQualityItem(
                category="構成",
                check_name=label,
                passed=passed,
                severity="medium",
                message="必須セクションがあります。" if passed else "必須セクションが見つかりません。",
            ))

        for label, terms in REQUIRED_GUARDRAIL_TERMS:
            matched = [term for term in terms if term in markdown]
            passed = bool(matched)
            items.append(ReportQualityItem(
                category="ガードレール",
                check_name=label,
                passed=passed,
                severity="high" if label in {"日次フロー明記", "売買推奨ではない"} else "medium",
                message="安全表現を確認しました。" if passed else "安全表現が不足している可能性があります。",
                evidence=", ".join(matched),
            ))

    for issue in lint_report_markdown(markdown, input_text=input_text):
        # 生成時の入力が無いと、実在した市場データまで「入力にない」と判定してしまう。
        # 保存後の画面・品質履歴・再生成の改善メモは入力を持たないので、照合できないものは採点しない
        # （独立レビュー 2026-12-18 B-1。今の市場データで代用すると生成時と食い違うので使わない）。
        if not input_text and issue.code == UNVERIFIABLE_WITHOUT_INPUT:
            continue
        items.append(ReportQualityItem(
            category="表現lint",
            check_name=issue.code,
            passed=False,
            severity=issue.severity,
            message=issue.message,
            evidence=issue.line,
        ))

    data = _parse_report_json(report_json)
    if data is None:
        items.append(ReportQualityItem(
            category="構造化JSON",
            check_name="JSON保存",
            passed=False,
            severity="medium",
            message="構造化JSONが保存されていないか、読み取れません。",
        ))
    else:
        items.append(ReportQualityItem(
            category="構造化JSON",
            check_name="JSON保存",
            passed=True,
            severity="medium",
            message="構造化JSONを確認しました。",
        ))
        items.extend(_evaluate_json_fields(data))

    items.extend(_evaluate_theme_transition_reflection(
        markdown=markdown,
        data=data,
        theme_transition_context=theme_transition_context,
    ))

    return ReportQualitySummary(items=items)


# AIが書く中核の文章欄。空・「未生成」ならその欄を書けていない（新形式の採点の中心）。
# executive_summary が空のレポートは中身が無いに等しいので high。
REQUIRED_JSON_TEXT_FIELDS = [
    ("executive_summary", "本日の結論", "high"),
    ("supply_demand_regime_analysis", "需給レジーム分析", "medium"),
    ("jpx_short_selling_breakdown_analysis", "JPX内訳分析", "medium"),
    ("theme_shift_analysis", "テーマ転換分析", "medium"),
]
REQUIRED_SECTOR_COUNT = 3


def _evaluate_json_fields(data: dict[str, Any]) -> list[ReportQualityItem]:
    items: list[ReportQualityItem] = []

    for field_name, label, severity in REQUIRED_JSON_TEXT_FIELDS:
        value = str(data.get(field_name) or "").strip()
        passed = bool(value) and "未生成" not in value
        items.append(ReportQualityItem(
            category="AI記述",
            check_name=label,
            passed=passed,
            severity=severity,
            message="AIが記述しています。" if passed else "空、または未生成のままです。",
            evidence=field_name,
        ))

    sectors = data.get("top_sectors_analysis")
    sector_count = len(sectors) if isinstance(sectors, list) else 0
    items.append(ReportQualityItem(
        category="AI記述",
        check_name="注目業種の分析",
        passed=sector_count >= REQUIRED_SECTOR_COUNT,
        severity="medium",
        message=f"{sector_count}業種を確認しました。",
        evidence="top_sectors_analysis",
    ))
    for field_name, label, min_count in REQUIRED_JSON_LIST_FIELDS:
        value = data.get(field_name)
        count = len(value) if isinstance(value, list) else 0
        passed = count >= min_count
        items.append(ReportQualityItem(
            category="構造化JSON",
            check_name=label,
            passed=passed,
            severity="medium",
            message=(
                f"{count}件確認しました。"
                if passed
                else f"{min_count}件以上が望ましい項目です。現在{count}件です。"
            ),
            evidence=field_name,
        ))

    return items


def _parse_report_json(report_json: str | None) -> dict[str, Any] | None:
    if not report_json:
        return None
    try:
        data = json.loads(report_json)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _evaluate_theme_transition_reflection(
    markdown: str,
    data: dict[str, Any] | None,
    theme_transition_context: str,
) -> list[ReportQualityItem]:
    if not theme_transition_context:
        return []

    items: list[ReportQualityItem] = []
    transition_rows = _extract_transition_rows(theme_transition_context)
    if not transition_rows:
        items.append(ReportQualityItem(
            category="テーマ転換反映",
            check_name="転換メモ入力",
            passed=True,
            severity="medium",
            message="比較対象となるテーマ変化はありません。",
        ))
        return items

    searchable_text = markdown
    if data is not None:
        searchable_text += "\n" + json.dumps(data, ensure_ascii=False)

    priority_rows = transition_rows[:3]
    reflected_names = [
        row["name"]
        for row in priority_rows
        if row["name"] and row["name"] in searchable_text
    ]
    items.append(ReportQualityItem(
        category="テーマ転換反映",
        check_name="主要テーマ名反映",
        passed=bool(reflected_names),
        severity="medium",
        message=(
            "テーマ転換メモの主要テーマ名がレポートに反映されています。"
            if reflected_names
            else "テーマ転換メモの主要テーマ名がレポートに見つかりません。"
        ),
        evidence=", ".join(reflected_names) if reflected_names else _transition_evidence(priority_rows),
    ))

    non_continuation_states = {
        row["state"]
        for row in transition_rows
        if row["state"] and row["state"] != "継続"
    }
    shift_text = ""
    if data is not None:
        shift_text = str(data.get("theme_shift_analysis") or "")
    else:
        shift_text = markdown

    state_terms = (
        non_continuation_states
        if non_continuation_states
        else {"転換", "浮上", "後退", "関心移動"}
    )
    matched_terms = [term for term in state_terms if term and term in shift_text]
    items.append(ReportQualityItem(
        category="テーマ転換反映",
        check_name="テーマ転換分析反映",
        passed=bool(matched_terms),
        severity="medium",
        message=(
            "テーマ転換分析に変化状態が反映されています。"
            if matched_terms
            else "テーマ転換分析に新規・強化・弱体化・消滅などの変化状態が見つかりません。"
        ),
        evidence=", ".join(matched_terms) if matched_terms else _transition_evidence(priority_rows),
    ))

    return items


def _extract_transition_rows(theme_transition_context: str) -> list[dict[str, str]]:
    rows = []
    pattern = re.compile(r"^\s*-\s*\[(?P<state>[^\]]+)\]\s*(?P<name>[^:：]+)")
    for line in theme_transition_context.splitlines():
        match = pattern.search(line)
        if not match:
            continue
        rows.append({
            "state": match.group("state").strip(),
            "name": match.group("name").strip(),
        })
    return rows


def _transition_evidence(rows: list[dict[str, str]]) -> str:
    return " / ".join(
        f"[{row.get('state', '')}] {row.get('name', '')}"
        for row in rows
    )


def _clip_single_line(text: str, max_chars: int) -> str:
    one_line = " ".join(str(text).split())
    if len(one_line) <= max_chars:
        return one_line
    return one_line[:max_chars] + "..."


def _format_generated_at(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)


def _number_or_none(row: dict | None, key: str) -> float | None:
    if row is None or row.get(key) is None:
        return None
    return float(row.get(key) or 0)


def _int_or_none(row: dict | None, key: str) -> int | None:
    if row is None or row.get(key) is None:
        return None
    return int(row.get(key) or 0)


def _format_optional_number(value: Any, suffix: str = "") -> str:
    if value is None:
        return "なし"
    if isinstance(value, float):
        return f"{value:.1f}{suffix}"
    return f"{value}{suffix}"


def _format_delta(value: Any, suffix: str = "") -> str:
    if value is None:
        return "差分なし"
    if isinstance(value, float):
        return f"{value:+.1f}{suffix}"
    return f"{int(value):+d}{suffix}"
