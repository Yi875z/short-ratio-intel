"""機関投資家の需給観測チェックリスト（OBSERVATION_ONLY）。

投資銀行・プライムブローカー・ヘッジファンド・年金などの年間行動を、
空売り比率を読むときの「調べる観点」として月別・イベント別に持つ。

ここに置くのは**調査の仮説と比較・反証の手順だけ**で、売買の方向や特定の主体の注文は置かない。
- 季節性の予測力は未確認。毎年同じ方向に売買されるとは扱わない。
- 主体（HF・年金・ディーラー等）の売買を認定するには、対象期間の直接の証拠が必要。
  無ければ「保留」と書く。日程だけを根拠に主体や方向を断定しない。
- 空売り比率は日次の売買構成（フロー）であり、残高・返済額の代わりにしない。

公式日程は market_events.py（JPX_Analysis_System と共通の正本）に置く。このモジュールは
空売り比率アプリ専用で、JPX には同期しない（同じ日程でも必要な証拠が違うため）。
観測期間（期末・年度末・米国の年末年始）は、取引所の休場日を計算する exchange_calendar で
営業日を数える。臨時休場は反映されない近似である。

文面の出典: ai-knowledge docs/invest/institutional_calendar.md（2026-12-18 初版）を、
公開してよい一般的な検証手順として書き直したもの。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from src.macro_context.exchange_calendar import _FIRST_SUPPORTED_YEAR, is_session

OBSERVATION_MODE = "OBSERVATION_ONLY"
OBSERVATION_DISCLAIMER = (
    "観測専用（OBSERVATION_ONLY）。季節性の予測力は未確認で、毎年同じ方向の売買を意味しない。"
    "主体・売買方向は対象期間の直接の証拠が無ければ保留。"
)


@dataclass(frozen=True)
class ObservationRule:
    """1つの観点。調べること・比べるもの・反証・必要な証拠を必ず揃えて持つ。"""

    rule_id: str
    title: str
    investigate: str
    compare: str
    falsify: str
    evidence: str

    def lines(self) -> list[str]:
        return [
            f"調べること: {self.investigate}",
            f"比べるもの: {self.compare}",
            f"反証: {self.falsify}",
            f"必要な証拠: {self.evidence}",
        ]


@dataclass(frozen=True)
class ObservationPeriod:
    """観測期間。注文の予定ではなく、比較のために区切る期間。"""

    kind: str
    name: str
    start: date
    end: date
    market: str  # "tokyo" | "us"
    note: str

    def covers(self, d: date) -> bool:
        return self.start <= d <= self.end

    def overlaps(self, start: date, end: date) -> bool:
        return self.start <= end and start <= self.end

    def label(self) -> str:
        if self.start == self.end:
            return f"{self.name}（{self.start.isoformat()}）"
        return f"{self.name}（{self.start.isoformat()}〜{self.end.isoformat()}）"


# ---------------------------------------------------------------------------
# 月別の観点（1〜12月をすべて持つ。欠けると pipeline_health が鳴る）
# ---------------------------------------------------------------------------

MONTHLY_RULES: dict[int, ObservationRule] = {
    1: ObservationRule(
        "m01", "年末に落としたリスクの再取得",
        "年末に縮めたリスクの取り直し、損失確定売りの一巡、決算に向けた組み替え",
        "前年の上昇上位・下落上位と空売りが集中していた業種を分けて集計する",
        "反発が空売り集中業種だけなら、新しい資金流入とは扱わず保留",
        "業種別の比率・売買代金の推移、投資部門別（週次）",
    ),
    2: ObservationRule(
        "m02", "指数見直しと決算後のヘッジ再構築",
        "MSCI定期見直し、前年12月末の13F、決算後のロングとヘッジの組み直し",
        "指数の公表前後と実施の引けを分ける。13Fは前四半期末の保有で、決算後の売買は分からない",
        "非対象の同業でも同じ動きなら、指数要因説を格下げする",
        "対象銘柄・同業非対象の比較、実施日の引けの売買代金",
    ),
    3: ObservationRule(
        "m03", "日本の年度末と四半期末",
        "期越えの資金・配当、日米の満期、四半期末の資産配分の調整",
        "配当込みと価格指数、先物の理論価格と実勢を比べる。期近の減少と次限月の増加は乗り換え候補",
        "期末の一時的な偏りが4月に入っても続くなら、一時需給だけの説を撤回",
        "SQ・配当落ちの日程、業種別比率、先物の限月別建玉",
    ),
    4: ObservationRule(
        "m04", "新年度の配分と期末ヘッジの解消",
        "3月期末のヘッジ解消、新年度の配分、決算見通しの修正",
        "年度替わり前からの連続性と発表時刻を照合する。会社固有の上方修正は除く",
        "3月から同じ流れが続いていれば、新年度要因とは扱わない",
        "業種別比率の3月末との比較、投資部門別（週次）",
    ),
    5: ObservationRule(
        "m05", "MSCI変更への先回りと追随",
        "MSCI変更の先回り・追随、3月末13F、決算を受けたペア取引の変更",
        "採用・除外銘柄と、業種・規模の近い非対象を比べる",
        "業種全般で同じ動きなら、指数要因を格下げする",
        "対象群と非対象群の比率・売買代金、実施日の引け",
    ),
    6: ObservationRule(
        "m06", "半期末と指数再構成・ロール",
        "Russell米国株の再構成、日米のロール、半期末の評価、年金の配分の戻し",
        "指数の実施日の引けと半期末を分ける。株式が債券を下回れば配分の戻しは買い方向にもなり得る",
        "実施日以外も同じ偏りなら、指数執行の説を弱める",
        "実施日の引けの売買代金、SQ・ロールの日程",
    ),
    7: ObservationRule(
        "m07", "半期末の一時需給の反転",
        "6月末の一時的な需給の戻り、決算後のリスク再配分",
        "6月の引けの偏りが消えたかを、利益予想と相対的な強さと並べて見る",
        "偏りが消えても相対的な強さが続けば、一時需給だけの説を撤回",
        "業種別比率の6月末との比較、決算発表日",
    ),
    8: ObservationRule(
        "m08", "薄い板でのストレスとキャリー解消",
        "MSCI、6月末13F、薄い板でのストレス、為替キャリーの巻き戻し",
        "同時刻の売買代金、為替、変動率を比べる。休暇だけで流動性低下を仮定しない",
        "売買代金が平常並みなら、流動性低下による増幅説を弱める",
        "市場全体の売買代金、ドル円、業種横断の広がり",
    ),
    9: ObservationRule(
        "m09", "日本の中間期末と日米満期",
        "中間期末、配当、日米の満期、ドル調達、米国債の決済",
        "金利の上昇を納税・国債受渡・準備預金と照合する。単日の動きを信用不安と断定しない",
        "期末を過ぎても偏りが続けば、期末要因だけの説を撤回",
        "SQ・配当落ちの日程、業種別比率",
    ),
    10: ObservationRule(
        "m10", "決算・金利への反応と年末に向けた準備",
        "企業決算と金利への反応、ファンドの年末解約の通知期限、損失の上限",
        "契約ごとの通知日・評価日・支払日を確認する。確認できなければ保留とし、一律の現金化を仮定しない",
        "決算内容で説明できる動きは、年末準備の説から外す",
        "決算発表日、業種別比率、投資部門別（週次）",
    ),
    11: ObservationRule(
        "m11", "年末をまたぐ調達と利益確保のヘッジ",
        "MSCI、9月末13F、年末をまたぐ資金調達、利益を守るヘッジ",
        "年末をまたぐ資金と期内の資金の価格を比べる。新規の空売りと保有株の売却を分ける",
        "MSCI実施日以外も偏りが続けば、指数要因説を弱める",
        "MSCI実施日の引け、業種別比率",
    ),
    12: ObservationRule(
        "m12", "年末の評価・配分調整とヘッジ縮小",
        "指数再構成、満期、ファンドの評価、課税口座の損失確定、年金の配分",
        "SQ週・最終の引け・米国の年末5＋年始2営業日を分けて集計し、対象業種と非対象業種を比べる",
        "全業種で同じ動きなら、指数・年末要因説を格下げする。建玉の縮小だけでは売買の方向は決まらない",
        "業種別比率・売買代金、SQ・指数の日程、投資部門別（週次）",
    ),
}

# 月の観点が欠けたときの代わり（画面・AI を止めず、欠けていることをそのまま示す）
MISSING_MONTH_RULE = ObservationRule(
    "missing", "観点が未登録",
    "この月の観点は未登録のため、判定は保留",
    "未登録",
    "未登録",
    "未登録（自己点検が警告する）",
)

QUARTER_END_RULE = ObservationRule(
    "q_common", "四半期の共通点検",
    "SQ・取引最終日、米株指数先物のロール、指数会社の公表と発効を別々に確認する",
    "イベント前5営業日・当日・後1/後5営業日を、平常の月末・前年の同種イベント・非対象群と比べる",
    "日程が重なるイベントを独立した証拠として二重に数えない",
    "各主催者の日程原本、業種別比率の前後比較",
)

# イベントの kind / category に対応する観点（対象日の近くにあれば最大2件を足す）
EVENT_RULES: dict[str, ObservationRule] = {
    "index_rebalance": ObservationRule(
        "e_index", "指数変更",
        "公表・反映の引け・発効を分けて、採用・除外に伴う執行の可能性を見る",
        "対象業種と、業種・規模の近い非対象を比べる",
        "引けだけ急変して翌朝に戻れば指数執行の候補。持続的な業種の転換は保留",
        "反映日の引けの売買代金、対象群と非対象群の比率",
    ),
    "derivatives": ObservationRule(
        "e_deriv", "SQ・ロール",
        "期近の減少と次限月の増加、裁定の解消による現物と先物の両脚の動き",
        "期近と次限月を並べる。合算しない",
        "期近が減って次限月が増えただけなら乗り換えの候補まで。新規の強気・弱気は保留",
        "限月別の建玉、その他（33業種外）と価格規制なし比率",
    ),
    "policy": ObservationRule(
        "e_policy", "金融政策イベント",
        "通過前のヘッジの積み増しと通過後の解消が起きたかを見る",
        "金利・為替と、業種横断の広がりを同じ時間帯で照合する",
        "通過後も比率が下がらなければ、ヘッジ解消の説を弱める",
        "イベント前後の業種別比率、金利・為替",
    ),
    "dividend": ObservationRule(
        "e_dividend", "配当落ち",
        "配当の再投資（先物買い）と権利取り・権利落ちの売買",
        "配当込み指数と価格指数、先物の理論価格と実勢を比べる",
        "配当の少ない業種でも同じ動きなら、配当要因説を弱める",
        "配当落ち日の業種別比率、先物の乖離",
    ),
}

_POLICY_KINDS = ("fomc", "boj")
_DERIVATIVE_KINDS = ("sq", "roll")


def event_rule_key(event) -> Optional[str]:
    """市場イベントを EVENT_RULES のキーへ写す。対応が無ければ None。"""
    kind = getattr(event, "kind", "")
    category = getattr(event, "category", "")
    if kind in _POLICY_KINDS:
        return "policy"
    if kind in _DERIVATIVE_KINDS or category == "derivatives":
        return "derivatives"
    if category in ("index_rebalance", "dividend"):
        return category
    return None


# ---------------------------------------------------------------------------
# 観測期間（営業日は exchange_calendar の休場日計算で数える）
# ---------------------------------------------------------------------------

def _sessions_in_month(year: int, month: int, market: str) -> list[date]:
    d = date(year, month, 1)
    days = []
    while d.month == month:
        if is_session(d, market):
            days.append(d)
        d += timedelta(days=1)
    return days


def _supported(year: int) -> bool:
    return year >= _FIRST_SUPPORTED_YEAR


def observation_periods_for_year(year: int) -> list[ObservationPeriod]:
    """その年に始まる観測期間。営業日が計算できない年は空（推測で作らない）。"""
    if not _supported(year):
        return []
    periods: list[ObservationPeriod] = []
    names = {
        3: ("jp_fiscal_end", "日本の年度末・四半期末"),
        6: ("quarter_end", "四半期末（半期末）"),
        9: ("jp_half_end", "日本の中間期末・四半期末"),
        12: ("quarter_end", "四半期末・年末"),
    }
    for month, (kind, name) in names.items():
        last = _sessions_in_month(year, month, "tokyo")[-1]
        periods.append(ObservationPeriod(
            kind, name, last, last, "tokyo",
            "期末の最終営業日（東証）。期末の一時的な需給を、平常の月末と比べるための区切り",
        ))
    first_april = _sessions_in_month(year, 4, "tokyo")[0]
    periods.append(ObservationPeriod(
        "jp_fiscal_start", "日本の新年度入り", first_april, first_april, "tokyo",
        "新年度の最初の営業日（東証）。期末ヘッジの解消と新年度の配分を分けて見る",
    ))
    if _supported(year + 1):
        dec = _sessions_in_month(year, 12, "us")[-5:]
        jan = _sessions_in_month(year + 1, 1, "us")[:2]
        periods.append(ObservationPeriod(
            "us_year_turn", "米国の年末5＋年始2営業日", dec[0], jan[-1], "us",
            "米国市場の営業日で数える。年末年始の評価・税・配分の影響を他の期間と分けて集計する",
        ))
    return sorted(periods, key=lambda p: (p.start, p.kind))


def observation_periods_between(start: date, end: date) -> list[ObservationPeriod]:
    """[start, end] と重なる観測期間。"""
    out: list[ObservationPeriod] = []
    for year in range(start.year - 1, end.year + 1):
        out.extend(p for p in observation_periods_for_year(year) if p.overlaps(start, end))
    return sorted(out, key=lambda p: (p.start, p.kind))


def observation_periods_for_month(year: int, month: int) -> list[ObservationPeriod]:
    start = date(year, month, 1)
    end = (date(year + (month == 12), month % 12 + 1, 1)) - timedelta(days=1)
    return observation_periods_between(start, end)


# ---------------------------------------------------------------------------
# 対象日・対象月の観点の組み立て（画面と AI で同じ関数を使う）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ObservationSet:
    month: int
    month_rule: ObservationRule
    quarter_rule: Optional[ObservationRule]
    event_rules: tuple[ObservationRule, ...]
    periods: tuple[ObservationPeriod, ...]


def build_observation_set(
    year: int,
    month: int,
    events: Iterable = (),
    window: Optional[tuple[date, date]] = None,
    max_event_rules: int = 2,
) -> ObservationSet:
    """対象の月の観点・重なっているイベントの観点（最大 max_event_rules）・観測期間をまとめる。"""
    keys: list[str] = []
    for event in events:
        key = event_rule_key(event)
        if key and key not in keys:
            keys.append(key)
    if window is None:
        periods = observation_periods_for_month(year, month)
    else:
        periods = observation_periods_between(*window)
    return ObservationSet(
        month=month,
        month_rule=MONTHLY_RULES.get(month, MISSING_MONTH_RULE),
        quarter_rule=QUARTER_END_RULE if month in (3, 6, 9, 12) else None,
        event_rules=tuple(EVENT_RULES[k] for k in keys[:max_event_rules]),
        periods=tuple(periods),
    )


def observation_set_for_date(target: date, events: Iterable = ()) -> ObservationSet:
    """対象日の観点。観測期間は対象日の前10日〜後21日（イベント窓と同じ）で拾う。"""
    window = (target - timedelta(days=10), target + timedelta(days=21))
    return build_observation_set(target.year, target.month, events, window)


def format_observation_lines(obs: ObservationSet) -> list[str]:
    """画面・AI 共通のテキスト行（先頭に注意書き）。"""
    lines = [OBSERVATION_DISCLAIMER, f"■ {obs.month}月: {obs.month_rule.title}"]
    lines.extend(f"  - {line}" for line in obs.month_rule.lines())
    for rule in ((obs.quarter_rule,) if obs.quarter_rule else ()) + obs.event_rules:
        lines.append(f"■ {rule.title}")
        lines.extend(f"  - {line}" for line in rule.lines())
    if obs.periods:
        lines.append("■ 観測期間（注文の予定ではない）")
        lines.extend(f"  - {p.label()}: {p.note}" for p in obs.periods)
    return lines


def build_observation_prompt_block(target_date: str, events: Iterable = ()) -> str:
    """AI プロンプト用のブロック。対象日（target_date）基準で、システムの今日は使わない。"""
    try:
        target = datetime.strptime(target_date, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return "【機関投資家の需給観測／OBSERVATION_ONLY】\n- 対象日の解釈に失敗。"
    obs = observation_set_for_date(target, events)
    lines = ["【機関投資家の需給観測／OBSERVATION_ONLY（調べる観点。事実ではない）】"]
    lines.extend(format_observation_lines(obs))
    lines.append(
        "- 使い方: event_calendar_context では予定と「調べる観点」を分けて書く。"
        "主体・売買方向は、入力に直接の証拠（投資部門別など）がある範囲だけを述べ、無ければ「保留」と書く。"
        "空売り比率は日次の売買構成であり、残高の増減とは書かない。"
    )
    return "\n".join(lines)


def missing_monthly_rules() -> list[int]:
    """観点が欠けている月（点検用）。"""
    return [m for m in range(1, 13) if m not in MONTHLY_RULES]
