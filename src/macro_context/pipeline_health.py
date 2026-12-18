"""
パイプラインの自己点検。

## なぜこれが要るか

このプロジェクトは「静かに壊れる」ことで痛い目を見てきた。

- 2026-08: 取得元の表記変更でスクレイパーが0件を返し、3営業日ぶん欠測した。
  後段はDBの既存データで走り切るため、GitHub Actions は success で終わっていた。
- 2026-07-03 の引き継ぎメモに「H2に日本GDP・短観12月の公式日が出たら追記」と
  書かれていたが、2026-09-01 時点で `JP_GDP_2026` は2月と5月しか入っていない。
  8月中旬の1次速報はカレンダーから抜けたまま通過し、誰も気づかなかった。

共通するのは**警告が出ないこと**。人間の記憶や引き継ぎ文書に依存した宿題は落ちる。
落ちてはいけないものは、機械が毎日確認して鳴らす。

このモジュールは判定も修復もしない。「いま何がおかしいか」を文字列で返すだけで、
日次パイプラインの通知に載せる。fail-soft（点検自体の失敗で本処理を止めない）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from loguru import logger

# キュレーション済みカレンダーが「この先これだけの日数はカバーしていてほしい」下限。
# 日次指標は先の日程が公表され次第の追記が必要で、放置すると静かに穴が空く。
_CALENDAR_HORIZON_DAYS = 60

# 保存済みデータがこれ以上古かったら鳴らす（営業日ではなくカレンダー日で見る）。
_STALE_DAYS = {
    "空売り比率": 5,
    "騰落銘柄数": 5,
    "業種別フロー特徴量": 5,
}


# 当日ぶん（最新営業日）の欠測だけを critical にする。
#
# ⚠️ データが失われるからではない。JPXは当月ぶんを一覧ページに、過去12ヶ月ぶんを
# 月別アーカイブに全営業日ぶん公開しているので、直近13ヶ月の内訳はいつでも
# 取り直せる（2026-09-03 実測。ページの日付集合とDBの営業日が完全一致）。
# critical にする理由は**取得経路が壊れているサイン**だから。
# 当日の取得でJPX公式PDFに到達できずスクレイパーへ落ちたのなら、それは
# パイプラインの故障であって、その日のうちに知る価値がある。
_LATEST_DAYS = 1

_SEVERITY_MARKS = {"critical": "🚨", "high": "🔴", "medium": "🟡"}
_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2}


@dataclass(frozen=True)
class HealthIssue:
    """点検で見つかった不整合。

    severity は通知の並び順と、パイプラインを落とすかどうかの判断に使う。
    "critical" だけが日次パイプラインを非ゼロ終了させる。今日動けば直せて、
    今日動かないと取り返しがつかないものだけをここに入れること。
    鳴りっぱなしの警告は無視される警告になる。
    """

    severity: str      # "critical" | "high" | "medium"
    area: str
    message: str
    action: str = ""

    @property
    def blocking(self) -> bool:
        return self.severity == "critical"

    def to_line(self) -> str:
        mark = _SEVERITY_MARKS.get(self.severity, "🟡")
        line = f"{mark} [{self.area}] {self.message}"
        return f"{line} → {self.action}" if self.action else line


def check_calendar_coverage(
    today: Optional[date] = None,
    horizon_days: int = _CALENDAR_HORIZON_DAYS,
) -> list[HealthIssue]:
    """キュレーション済み経済カレンダーの「先が尽きている」カテゴリを検出する。

    カテゴリ×地域ごとに最終登録日を見て、今日から horizon_days 以内で尽きるなら鳴らす。
    公表日が未発表で埋められない場合もあるが、その場合も「未確認のまま尽きている」と
    分かるほうが、黙って抜けるより良い。
    """
    from src.macro_context.market_events import curated_coverage

    today = today or date.today()
    deadline = today + timedelta(days=horizon_days)

    # 同じ種類・地域が複数系列に分かれていても最終日で判定する
    latest: dict[tuple[str, str], str] = {}
    for series, last_date in curated_coverage():
        key = (series.kind, series.region)
        iso = last_date.isoformat()
        if iso > latest.get(key, ""):
            latest[key] = iso

    issues: list[HealthIssue] = []
    for (category, region), last_iso in sorted(latest.items()):
        try:
            last_date = datetime.strptime(last_iso, "%Y-%m-%d").date()
        except ValueError:
            continue
        if last_date >= deadline:
            continue
        remaining = (last_date - today).days
        issues.append(HealthIssue(
            severity="high" if remaining < 0 else "medium",
            area="カレンダー",
            message=(
                f"{region}/{category} の登録が {last_iso} で尽きています"
                + ("（既に過去）" if remaining < 0 else f"（残り{remaining}日）")
            ),
            action="src/macro_context/market_events.py（共通正本）に公式公表日を追記し、JPX へ同期",
        ))
    return issues


def check_observation_rules(today: Optional[date] = None) -> list[HealthIssue]:
    """需給観測チェックリストの欠けを検出する。

    月別の観点が欠けた月、今年と来年の観測期間（期末・米国の年末年始）が
    計算できない年があれば鳴らす。画面と AI から観点が黙って抜けるのを防ぐ。
    """
    from src.macro_context.institutional_observations import (
        missing_monthly_rules,
        observation_periods_for_year,
    )

    today = today or date.today()
    issues: list[HealthIssue] = []
    missing = missing_monthly_rules()
    if missing:
        issues.append(HealthIssue(
            severity="medium", area="需給観測",
            message=f"月別の観点が欠けています: {', '.join(f'{m}月' for m in missing)}",
            action="src/macro_context/institutional_observations.py の MONTHLY_RULES に追記",
        ))
    for year in (today.year, today.year + 1):
        if not observation_periods_for_year(year):
            issues.append(HealthIssue(
                severity="medium", area="需給観測",
                message=f"{year}年の観測期間（期末・米国の年末年始）を計算できません",
                action="exchange_calendar の休場日計算の対象年を確認",
            ))
    return issues


def check_data_freshness(
    latest_dates: dict[str, Optional[str]],
    today: Optional[date] = None,
) -> list[HealthIssue]:
    """保存済みデータの最終日が古すぎないかを見る。

    Args:
        latest_dates: {"空売り比率": "2026-08-31", ...}。None は未取得。
    """
    today = today or date.today()
    issues: list[HealthIssue] = []

    for label, latest in latest_dates.items():
        limit = _STALE_DAYS.get(label, 5)
        if not latest:
            issues.append(HealthIssue(
                severity="high", area="データ鮮度",
                message=f"{label} が1件も保存されていません",
            ))
            continue
        try:
            latest_date = datetime.strptime(latest, "%Y-%m-%d").date()
        except ValueError:
            continue
        age = (today - latest_date).days
        if age > limit:
            issues.append(HealthIssue(
                severity="high", area="データ鮮度",
                message=f"{label} の最終保存が {latest}（{age}日前）",
                action="取得経路が壊れていないか確認",
            ))
    return issues


def _row_has_breakdown(row: dict) -> bool:
    """内訳が入っているか。

    breakdown_source 列（2026-09-03 追加）があればそれを正とする。
    無い行は従来どおり3列で見る。部分パースで規制ありだけ入った日を
    「内訳なし」と誤認しないため、total_short_va 単独では判定しない。
    """
    source = row.get("breakdown_source")
    if source:
        return source == "jpx_pdf"
    return any(
        row.get(column) or 0
        for column in ("total_short_va", "shrt_with_res_va", "shrt_no_res_va")
    )


def check_breakdown_gaps(
    rows: list[dict],
    recent_days: int = 10,
    latest_days: int = _LATEST_DAYS,
) -> list[HealthIssue]:
    """空売り比率はあるのに JPX内訳が入っていない日を検出する。

    欠測を2種類に分ける。分ける基準は「取得経路が今壊れているか」であって、
    データが失われるかどうかではない（直近13ヶ月ぶんはいつでも取り直せる）。

    - **critical**: 当日（最新営業日）の内訳が取れていない。JPX公式PDFに
      到達できずスクレイパーへ落ちたということで、取得経路の故障を意味する。
      日次パイプラインを非ゼロ終了させ、GitHub Actions を失敗として見せる。
    - **high**: それより前の欠測。バックフィルで埋められるので締切は無い。
      毎日鳴らして無視される警告にしないため、パイプラインは落とさない。

    Args:
        rows: {"date", "short_ratio_pct", "total_short_va", ...} を持つ行（順不同）
    """
    recent = sorted(
        (r for r in rows if r.get("date")),
        key=lambda r: r["date"],
        reverse=True,
    )[:recent_days]

    missing = [
        r["date"] for r in recent
        if (r.get("short_ratio_pct") or 0) > 0 and not _row_has_breakdown(r)
    ]
    if not missing:
        return []

    latest = {r["date"] for r in recent[:latest_days]}
    urgent = sorted(d for d in missing if d in latest)
    older = sorted(d for d in missing if d not in latest)

    issues: list[HealthIssue] = []
    if urgent:
        issues.append(HealthIssue(
            severity="critical",
            area="JPX内訳",
            message=(
                f"当日（{' / '.join(urgent)}）の内訳が未取得です。"
                "JPX公式PDFに到達できずスクレイパーへ落ちています"
            ),
            action="取得経路を確認し python -m scripts.backfill_jpx_breakdown --apply で埋める",
        ))
    if older:
        issues.append(HealthIssue(
            severity="high",
            area="JPX内訳",
            message=(
                f"直近{len(recent)}営業日のうち {len(older)}日で内訳が未取得です"
                f"（{' / '.join(older[-3:])}）"
            ),
            action="月別アーカイブから復旧: python -m scripts.backfill_jpx_breakdown --apply",
        ))
    return issues


def check_report_gaps(
    market_dates: list[str],
    report_dates: list[str],
    recent_days: int = 10,
) -> list[HealthIssue]:
    """空売り比率はあるのに AIレポートが無い日を検出する。

    2026-09-24・09-29 は Gemini の混雑で3モデルとも失敗し、レポートが欠けたまま残った。
    気づく手段が「GitHub Actions の赤い×」だけだと、翌日以降の成功で埋もれる。
    過去日のレポートは後から生成できるので high に留め、パイプラインは落とさない。
    """
    recent = sorted({d for d in market_dates if d}, reverse=True)[:recent_days]
    have = set(report_dates)
    missing = sorted(d for d in recent if d not in have)
    if not missing:
        return []
    return [HealthIssue(
        severity="high",
        area="AIレポート",
        message=f"直近{len(recent)}営業日のうち {len(missing)}日でAIレポートが未生成です（{' / '.join(missing[-3:])}）",
        action="python -m scripts.fetch_short_ratio --date <日付> --no-theme で再生成",
    )]


def check_institutional_flow_freshness(
    week_date: Optional[str],
    today: Optional[date] = None,
) -> list[HealthIssue]:
    """姉妹プロジェクト jpx-analysis の投資主体別（週次）が止まっていないかを見る。

    未接続（None）は別の設計判断なので鳴らさない。つながっているのに古い場合だけ鳴らす。
    2026-09-30 時点で 9/11 週のまま（19日前）で、レポートがそれを根拠にしていた。
    原因は連休（9/21〜23）で翌週の公表が 9/29 頃にずれたことと考えられ、故障とは限らない。
    どちらでも「当日の裏付けに使えない」ことは同じなので鳴らすが、medium に留める。
    """
    from src.macro_context.institutional_flow import FLOW_STALE_AFTER_DAYS, flow_age_days

    if not week_date:
        return []
    today = today or date.today()
    age = flow_age_days(week_date, today.isoformat())
    if age is None or age <= FLOW_STALE_AFTER_DAYS:
        return []
    return [HealthIssue(
        severity="medium",
        area="投資主体別",
        message=f"jpx-analysis の週次フローが {week_date} 週のまま（{age}日前）",
        action="連休による公表遅れでなければ、jpx-analysis の週次取得（weekly_fetch.yml）を確認",
    )]


def check_sector_price_source(
    latest_date: Optional[str],
    reason: str = "",
    today: Optional[date] = None,
    stale_days: int = 5,
) -> list[HealthIssue]:
    """業種別株価指数（4象限判定の材料）が取得できているかを見る。

    取得は fail-soft で、失敗しても空のまま本処理が成功する。2026-12-18 に、取得元の
    URL 変更で 2026-10-09 以前から毎日 404 だったのに誰も気づかなかったことが分かった。
    latest_date は取得元から読めた最新日（続けて失敗したら None）。
    """
    today = today or date.today()
    action = "src/macro_context/sector_price.py の SOURCE_URL を取得元の業種別株価ページで確認"
    if latest_date is None:
        return [HealthIssue(
            severity="high",
            area="業種別株価",
            message=f"業種別株価指数を続けて取得できません（{reason or '理由不明'}）。4象限判定が抜けています",
            action=action,
        )]
    try:
        age = (today - datetime.strptime(latest_date, "%Y-%m-%d").date()).days
    except ValueError:
        return []
    if age > stale_days:
        return [HealthIssue(
            severity="medium",
            area="業種別株価",
            message=f"業種別株価指数の取得元が {latest_date}（{age}日前）のままです",
            action=action,
        )]
    return []


def check_knowledge_sections(missing: dict[str, list[str]]) -> list[HealthIssue]:
    """AIに渡すナレッジの章が、Vault 側の見出し変更で抜けていないか。

    2026-09-30 からナレッジは「見出しにこの語を含む章だけ」を入れている
    （prompt_builder.KNOWLEDGE_SECTIONS）。見出しが変わるとエラーにならず黙って抜けるので鳴らす。
    """
    if not missing:
        return []
    detail = " / ".join(f"{key}: {', '.join(words)}" for key, words in sorted(missing.items()))
    return [HealthIssue(
        severity="medium",
        area="ナレッジ",
        message=f"AIに渡す章の見出しが見つかりません（{detail}）",
        action="Vault の見出しを確認し、prompt_builder.KNOWLEDGE_SECTIONS を合わせる",
    )]


def has_blocking_issues(issues: list[HealthIssue]) -> bool:
    """パイプラインを非ゼロ終了させるべきか。"""
    return any(issue.blocking for issue in issues)


def check_validation_staleness(
    last_run_iso: Optional[str],
    today: Optional[date] = None,
    interval_days: int = 180,
) -> list[HealthIssue]:
    """検証レポートが古くなっていないかを見る。

    「半年後に再検証する」という宿題を人間の記憶に預けないための仕掛け。
    月次ワークフローが動いていれば鳴らないので、鳴ったらワークフロー側が
    止まっているということでもある。
    """
    today = today or date.today()
    if not last_run_iso:
        return [HealthIssue(
            severity="medium", area="検証",
            message="業種別フロー特徴量の検証レポートが未生成です",
            action="python -m scripts.validate_sector_features",
        )]

    try:
        last = datetime.strptime(last_run_iso, "%Y-%m-%d").date()
    except ValueError:
        return []

    age = (today - last).days
    if age > interval_days:
        return [HealthIssue(
            severity="medium", area="検証",
            message=f"検証レポートが {last_run_iso}（{age}日前）のままです",
            action="python -m scripts.validate_sector_features で再評価",
        )]
    return []


def collect_health_issues(today: Optional[date] = None) -> list[HealthIssue]:
    """日次パイプラインから呼ぶ入口。点検の失敗で本処理を止めない。"""
    issues: list[HealthIssue] = []

    try:
        issues.extend(check_calendar_coverage(today))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"カレンダー点検に失敗（処理は継続）: {exc}")

    try:
        issues.extend(check_observation_rules(today))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"需給観測の点検に失敗（処理は継続）: {exc}")

    try:
        from src.storage.db import (
            get_latest_date,
            get_market_breadth_latest_date,
            get_market_short_ratio_df,
            get_saved_sector_feature_dates,
        )

        feature_dates = get_saved_sector_feature_dates()
        issues.extend(check_data_freshness({
            "空売り比率": get_latest_date(),
            "騰落銘柄数": get_market_breadth_latest_date(),
            "業種別フロー特徴量": feature_dates[0] if feature_dates else None,
        }, today))

        market_df = get_market_short_ratio_df()
        if not market_df.empty:
            issues.extend(check_breakdown_gaps(market_df.to_dict("records")))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"鮮度点検に失敗（処理は継続）: {exc}")

    try:
        from src.storage.db import get_ai_report_dates, get_market_short_ratio_df

        market_df = get_market_short_ratio_df()
        if not market_df.empty:
            market_dates = [str(d)[:10] for d in market_df["date"].tolist()]
            issues.extend(check_report_gaps(market_dates, get_ai_report_dates()))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"AIレポート欠落の点検に失敗（処理は継続）: {exc}")

    try:
        from src.macro_context.institutional_flow import fetch_investor_flow

        snap = fetch_investor_flow((today or date.today()).isoformat())
        issues.extend(check_institutional_flow_freshness(
            snap.week_date if snap else None, today,
        ))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"投資主体別の鮮度点検に失敗（処理は継続）: {exc}")

    try:
        from src.macro_context.sector_price import probe_source

        latest, reason = probe_source()
        issues.extend(check_sector_price_source(latest, reason, today))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"業種別株価の点検に失敗（処理は継続）: {exc}")

    try:
        from src.ai_engine.prompt_builder import missing_knowledge_sections

        issues.extend(check_knowledge_sections(missing_knowledge_sections()))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"ナレッジ章の点検に失敗（処理は継続）: {exc}")

    try:
        issues.extend(check_validation_staleness(_read_validation_date(), today))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"検証レポート点検に失敗（処理は継続）: {exc}")

    return sorted(issues, key=lambda i: (_SEVERITY_ORDER.get(i.severity, 9), i.area))


def format_health_block(issues: list[HealthIssue], limit: int = 8) -> str:
    """通知に載せる短いブロックを返す。問題が無ければ空文字。"""
    if not issues:
        return ""
    lines = [f"⚠️ 自己点検: {len(issues)}件"]
    lines += [f"  {issue.to_line()}" for issue in issues[:limit]]
    if len(issues) > limit:
        lines.append(f"  （ほか{len(issues) - limit}件）")
    return "\n".join(lines)


def _read_validation_date() -> Optional[str]:
    """検証レポートの生成日を本文から読む（ファイルが無ければ None）。"""
    import re
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "docs" / "validation_phase1.md"
    if not path.exists():
        return None
    matched = re.search(r"生成日時:\s*(\d{4}-\d{2}-\d{2})", path.read_text(encoding="utf-8"))
    return matched.group(1) if matched else None
