"""
scripts/import_agent_report.py

外部のAIエージェント（ChatGPT の dots など、サブスク契約で動くもの）が書いたレポートJSONを
検証して ai_reports に保存する。

なぜこの形か（2026-10-01）:
    Gemini の無料枠が混雑で約36時間通らず、レポートが欠落した。有料APIは「レポートのたびに費用が
    かかる」ので避け、サブスク契約のエージェントに書かせる。エージェントには DB の資格情報を渡さず、
    受け渡しは Google Drive の専用フォルダだけにする。エージェントは差し替え可能な部品で、
    検証と保存はこのスクリプト（システム側）が持つ。検証に通らない出力は画面に載せない。

検証（Gemini 経路と同じ基準）:
    1. JSON として読めて ReadingReport に合う
    2. 中身がある（本日の結論があり、注目業種が3件以上）
    3. 表現lint と品質採点を記録する（high があっても保存はするが、ログと戻り値に出す）

使い方:
    python -m scripts.import_agent_report --date 2026-09-29 --file <report.json> --input <input.md> --dry-run
    python -m scripts.import_agent_report --date 2026-09-29 --file <report.json> --input <input.md> --model chatgpt-dots
    python -m scripts.import_agent_report --from-drive                 # 本番（DB 最新日・Drive から）
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

from loguru import logger

from src.ai_engine.gemini_client import _MIN_TOP_SECTORS, GeminiReportGenerator
from src.ai_engine.report_lint import lint_report_markdown
from src.ai_engine.report_quality import evaluate_report_quality
from src.ai_engine.agent_bundle import INPUT_END_MARKER
from src.ai_engine.report_renderer import render_report_markdown
from src.storage.db import save_ai_report


class AgentReportRejected(ValueError):
    """検証に通らなかった（画面に載せない）。"""


def validate_agent_report(raw_text: str, report_date: str, input_text: str = ""):
    """エージェントの出力を検証し、(ReadingReport, markdown, lint, quality) を返す。

    Raises:
        AgentReportRejected: JSON として読めない、または中身が空に近い
    """
    try:
        report = GeminiReportGenerator._parse_response(raw_text)
    except Exception as exc:  # noqa: BLE001 形式不正はすべて不合格として扱う
        raise AgentReportRejected(f"JSON として読めない: {exc}") from exc

    if not (report.executive_summary or "").strip():
        raise AgentReportRejected("本日の結論（executive_summary）が空")
    if len(report.top_sectors_analysis) < _MIN_TOP_SECTORS:
        raise AgentReportRejected(f"注目業種が {len(report.top_sectors_analysis)} 件しかない")

    markdown = render_report_markdown(report, report_date)
    # 材料（エージェントに渡した入力）と照合しないと、入力にあった SOX・WTI 等を
    # 「入力にない市場データ」と誤検知する
    lint = lint_report_markdown(markdown, input_text=input_text)
    quality = evaluate_report_quality(markdown, report.model_dump_json(), input_text=input_text)
    return report, markdown, lint, quality


_DATA_HEADING = "## 2. データ"
_FORMAT_HEADING = "## 3. 出力形式"


def material_problem_for(input_text: str, report_date: str) -> str:
    """材料が照合に使えないときの理由を返す。使えるなら空文字。"""
    if not (input_text or "").strip():
        return "無いか空の"
    # CRLF の材料でも行末の \r を値に含めない（再レビュー R9-4）
    input_text = input_text.replace("\r\n", "\n").replace("\r", "\n")
    if not input_text.rstrip().endswith(INPUT_END_MARKER):
        return "途中で切れている（終わりの印が末尾に無い）"
    if f"材料 {report_date}" not in input_text.split("\n", 1)[0]:
        return "別の日付のものである"
    # agent_bundle が必ず書く「## 2. データ（日付 …）」→「## 3. 出力形式」→ 終わりの印 の順にそろっているか
    data_at = input_text.find(f"{_DATA_HEADING}（{report_date}")
    format_at = input_text.find(_FORMAT_HEADING, data_at + 1) if data_at >= 0 else -1
    if data_at < 0 or format_at < 0:
        return "データ節・出力形式の見出しがそろっていない（または日付が違う）"
    # 見出し行の残り（「（日付 時点・システムが計算済み）」）は中身に数えない
    data = input_text[data_at:format_at].partition("\n")[2]
    if not data.replace(INPUT_END_MARKER, "").strip():
        return "データ節が空の"
    # prompt_builder が必ず書く分析対象日（2026-05〜）。行全体で1回だけ（本文だけ別の日・日付の重複を通さない）
    # 空白は行内だけ数える（\s だと空欄のとき改行を越えて次の行を値と読む。再レビュー R8-4）
    dates = re.findall(r"^【分析対象日】:[ \t\u3000]*(.*?)[ \t\u3000]*$", data, flags=re.MULTILINE)
    if dates != [report_date]:
        return "データ節の分析対象日が違うか無い（または重複している）"
    # 照合の要になる市場全体の比率の行（公式値が無い日の参考値表記も中身として数える）
    ratio = re.search(r"^【東証全体の空売り比率】:[ \t\u3000]*(\S.*)$", data, flags=re.MULTILINE)
    if ratio is None:
        return "データ節に東証全体の空売り比率の行が無い"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="外部エージェントのレポートJSONを検証して保存する")
    parser.add_argument("--date", default=None, help="対象日 YYYY-MM-DD（--from-drive では省略時 DB 最新日）")
    parser.add_argument("--file", default=None, help="エージェントが書いた JSON ファイル（手元）")
    parser.add_argument("--from-drive", action="store_true",
                        help="Google Drive の受け渡し用フォルダから読む（本番。材料も Drive から照合に使う）")
    parser.add_argument("--input", default="", help="エージェントに渡した材料ファイル（lint の照合用）")
    parser.add_argument("--model", default="chatgpt-dots", help="ai_reports.model_used に記録する名前")
    parser.add_argument("--dry-run", action="store_true", help="検証だけして保存しない")
    args = parser.parse_args()

    if args.from_drive:
        from src.storage import drive_exchange
        from src.storage.db import get_latest_date

        args.date = args.date or get_latest_date()
        try:
            raw = drive_exchange.fetch_agent_output(args.date)
            folders = drive_exchange.ensure_agent_folders()
            input_text = drive_exchange.download_text(
                folders.inputs, drive_exchange.input_name(args.date)
            ) or ""
        except drive_exchange.DriveNotConfigured:
            logger.warning("Google Drive の資格情報が未設定のため取り込まない")
            return 0
        if raw is None:
            # 未記入はエラーにしない（その日は機械版・Gemini 版のまま。自己点検で気づける）
            logger.warning(f"{args.date} のエージェント出力はまだ空（dots が未記入）。取り込まない")
            return 0
    else:
        if not (args.file and args.date):
            parser.error("--file と --date を指定するか、--from-drive を使う")
        raw = Path(args.file).read_text(encoding="utf-8-sig")
        input_text = Path(args.input).read_text(encoding="utf-8") if args.input else ""
    material_problem = material_problem_for(input_text, args.date)
    if material_problem and not args.dry_run:
        # 材料が無い・途中で切れている・別の日の材料だと「入力にない市場データ」を正しく照合できず、
        # 保存後の再評価でもその検査は採点されない。照合できないまま載せない（独立再レビュー F-2・R-3）。
        logger.error(f"{args.date} の材料が{material_problem}ため保存しない")
        return 1
    try:
        report, markdown, lint, quality = validate_agent_report(raw, args.date, input_text)
    except AgentReportRejected as exc:
        logger.error(f"不合格のため保存しない: {exc}")
        return 1

    logger.info(
        f"検証OK: {len(markdown):,}字 / 注目業種 {len(report.top_sectors_analysis)} / "
        f"lint {len(lint)}件 / 品質 {quality.status_label} {quality.score_pct}"
    )
    for issue in lint:
        logger.warning(f"lint [{issue.severity}] {issue.code}: {issue.line[:100]}")

    if args.dry_run:
        logger.info("--dry-run のため保存しない")
        return 0

    save_ai_report(
        args.date,
        report.current_macro_context,
        markdown,
        report_json=report.model_dump_json(),
        model_used=args.model,
    )
    logger.success(f"{args.date} のAIレポートを保存しました（model_used={args.model}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
