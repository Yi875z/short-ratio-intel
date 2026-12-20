"""
東証33業種の前日騰落率（4象限判定の材料・フェーズ2-1）

空売り比率だけでは「高い＝弱気」に解釈が寄り、踏み上げや買い吸収を見分けられない。
株価の反応と突き合わせて4象限で読むための材料を供給する。

## データ源（2026-12-18 切り替え）

DB の `sector_flow_features_daily.ret_cap_weighted`。日次パイプラインが J-Quants（Light）の
全銘柄日足と銘柄一覧から、**前日時価総額加重の業種騰落率**として毎日保存している値。
前営業日は J-Quants の公式取引カレンダーで決め、カレンダーに欠けがある日は計算しない。

⚠️ 東証の業種別株価指数そのものではない（自前計算）。画面とAIにはそう明記する。
2026-10-19〜12-18 の43営業日・1,419件で公式指数の騰落率と比べ、差は平均0.09pt
（中央0.06pt・95%点0.29pt）、上げ下げの向きは97.5%一致（外れはほぼ横ばいの日）。

以前は nikkei225jp.com の履歴JS（/_data/_nfsDATA/min/country_jp_gyo_past.js）を使っていたが、
2026-10 以前から404で、移転先も robots.txt が /_data/ の自動取得を禁止しているため使わない
（市場データも同じ理由で 2026-12-16 に切り替え済み）。経緯は docs/data_sources/sector_price_index.md。

⚠️ 取得できないときは空を返す（fail-soft）。0や前日値で埋めない。
"""
import math
from typing import Iterable, Optional

from loguru import logger

from config.sectors import SECTORS_S33

_S33_CODES = frozenset(code for code in SECTORS_S33 if code != "9999")

SOURCE_LABEL = "業種騰落率（J-Quants全銘柄日足からの前日時価総額加重・自前計算。東証の業種別指数そのものではない）"


def rows_to_returns(rows: Iterable[dict], target_date: str) -> dict[str, dict]:
    """業種別フロー特徴量の行を {S33コード: 騰落率の dict} にする。

    対象日の行で、騰落率が入っている業種だけを返す（欠けは埋めない）。
    """
    results: dict[str, dict] = {}
    for row in rows:
        if str(row.get("date") or "")[:10] != target_date:
            continue
        code = str(row.get("s33_code") or "")
        value = row.get("ret_cap_weighted")
        # 東証33業種のコードだけを数える（9999 その他・未知のコードで33件に見せかけない）
        if code not in _S33_CODES or value is None:
            continue
        try:
            change_pct = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(change_pct):  # NaN・±inf は値として使わない
            continue
        results[code] = {
            "s33_code": code,
            "sector_name": SECTORS_S33[code],
            "change_pct": round(change_pct, 2),
            "as_of": target_date,
            "source": SOURCE_LABEL,
        }
    return results


def returns_by_sector_code(target_date: Optional[str]) -> dict[str, dict]:
    """S33コードを鍵にした騰落率の辞書を返す（画面・プロンプト用）。失敗時は空。"""
    if not target_date:
        return {}
    target = str(target_date)[:10]
    try:
        from src.storage.db import get_sector_flow_features_df

        df = get_sector_flow_features_df(date=target)
    except Exception as e:  # noqa: BLE001 騰落率が無くても比率だけで続ける
        logger.warning(f"業種騰落率の読み込みに失敗: {e}")
        return {}

    if df is None or df.empty:
        logger.info(f"業種騰落率: {target} の業種別フロー特徴量がありません")
        return {}

    results = rows_to_returns(df.to_dict("records"), target)
    logger.info(f"業種騰落率を読み込み: {target} / {len(results)}業種（自前計算）")
    return results


def format_quadrant(short_ratio_dod: Optional[float], change_pct: Optional[float]) -> str:
    """空売り比率の前日比と株価騰落率から4象限のラベルを返す。

    ⚠️ いずれも候補であり断定ではない。単日の組み合わせで方向を決めつけない。
    空売り比率の低下は「売買代金に占める空売りの割合が下がった」ことで、買い戻しの証拠ではない
    （ナレッジ29 §2）。「踏み上げ」「ショートカバー主導」とは書かず「候補」に留める（2026-09-30）。
    比率は割合なので、比率の上下だけで空売りの「増加」「後退」とも書かない。分母（市場売買代金）が
    縮めば空売り代金が減っても比率は上がる（独立再レビュー 2026-12-18 F-3）。
    """
    if short_ratio_dod is None or change_pct is None:
        return ""
    if short_ratio_dod > 0 and change_pct > 0:
        return "比率上昇×株価上昇=売り吸収の可能性（空売り比率が上がっても株価は上昇。空売り代金の増減は実額で要確認）"
    if short_ratio_dod > 0 and change_pct < 0:
        return "比率上昇×株価下落=方向性売り優勢の可能性"
    if short_ratio_dod < 0 and change_pct > 0:
        return "比率低下×株価上昇=ショートカバー候補（ポジション側データで要確認）"
    if short_ratio_dod < 0 and change_pct < 0:
        return "比率低下×株価下落=買い不在の可能性（空売り比率が下がっても株価は下落。売り圧力の後退は空売り代金の実額で要確認）"
    return ""
