"""外部エージェント（dots 等）のレポート取り込みの検証テスト（2026-10-01）。"""
import json

import pytest

from scripts.import_agent_report import AgentReportRejected, validate_agent_report


def _report(**overrides) -> str:
    data = {
        "executive_summary": "東証需給は ABSORPTION。売りを買いが吸収した。",
        "supply_demand_regime_analysis": "事実: ABSORPTION。",
        "jpx_short_selling_breakdown_analysis": "事実: 規制あり34.7%。",
        "theme_shift_analysis": "浮上中。",
        "top_sectors_analysis": [
            {"sector_name": n, "short_ratio_pct": 45.0, "interpretation": "i"} for n in ("a", "b", "c")
        ],
        "confirmation_conditions": ["a", "b", "c"],
        "false_positive_risks": ["a", "b"],
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_valid_report_is_accepted_and_rendered():
    report, markdown, lint, quality = validate_agent_report(_report(), "2026-09-29")
    assert report.executive_summary.startswith("東証需給")
    assert "2026-09-29" in markdown
    assert "売買推奨ではなく" in markdown         # 固定ガードレールが付く


@pytest.mark.parametrize("raw, reason", [
    ("これはJSONではありません", "JSON として読めない"),
    ("{}", "本日の結論"),
    (_report(top_sectors_analysis=[]), "注目業種"),
])
def test_invalid_or_empty_report_is_rejected(raw, reason):
    """検証に通らない出力は画面に載せない（Gemini 経路の EmptyReportError と同じ基準）。"""
    with pytest.raises(AgentReportRejected, match=reason):
        validate_agent_report(raw, "2026-09-29")


def test_code_fenced_json_is_accepted():
    """エージェントがコードブロックで囲んで返しても読める。"""
    validate_agent_report("```json\n" + _report() + "\n```", "2026-09-29")


def test_overwriting_a_report_records_the_new_writer(tmp_path, monkeypatch):
    """作り直したら書き手（model_used）も新しいものになる。

    2026-10-01、19:07 に Gemini 3.7 が書き 20:30 に dots 版へ差し替えた 10/1 が、
    本文は dots なのに model_used=gemini-3.7-flash のまま残っていた。
    """
    from sqlalchemy import create_engine

    from src.storage import db
    from src.storage.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "REPORTS_DIR", tmp_path / "reports")

    db.save_ai_report("2026-10-01", "Gemini の背景", "# Gemini", model_used="gemini-3.7-flash")
    db.save_ai_report("2026-10-01", "dots の背景", "# dots", model_used="chatgpt-dots")

    saved = db.get_ai_report("2026-10-01")
    assert saved.model_used == "chatgpt-dots"
    assert saved.macro_context == "dots の背景"
    assert saved.report_markdown == "# dots"


def _material(day: str, complete: bool = True) -> str:
    from src.ai_engine.agent_bundle import INPUT_END_MARKER

    body = (
        f"# 空売り比率レポート 材料 {day}\n\n## 1. 指示（分析の規則）\n\n規則\n\n"
        f"## 2. データ（{day} 時点・システムが計算済み）\n\n【分析対象日】: {day}\n\n【東証全体の空売り比率】: 40.51%\n\n"
        "## 3. 出力形式（JSON Schema）\n\n{}\n"
    )
    return body + (f"\n{INPUT_END_MARKER}\n" if complete else "")


def _end_marker() -> str:
    from src.ai_engine.agent_bundle import INPUT_END_MARKER

    return INPUT_END_MARKER


@pytest.mark.parametrize("material", [
    None, "", "   \n",
    _material("2026-12-18", complete=False),  # 途中で切れている（独立再レビュー R-3）
    _material("2026-12-17"),                  # 別の日の材料
    # 見出しと終わりの印だけ・終わりの印が途中にあるだけ（最終再レビュー RR-5）
    f"# 空売り比率レポート 材料 2026-12-18\n\n{_end_marker()}\n",
    _material("2026-12-18").replace("40.51%", f"{_end_marker()}") + "（ここで切れた",
    _material("2026-12-18").replace("【分析対象日】: 2026-12-18", "").replace("【東証全体の空売り比率】: 40.51%", ""),
    # データ節の本文だけ別の日・区切り線だけ（再レビュー R6-5）
    _material("2026-12-18").replace("【分析対象日】: 2026-12-18", "【分析対象日】: 2026-12-17"),
    _material("2026-12-18").replace("【分析対象日】: 2026-12-18", "---").replace("【東証全体の空売り比率】: 40.51%", ""),
    # 分析対象日だけ・日付の重複・日付の後ろに余計な数字（再レビュー R7-3）
    _material("2026-12-18").replace("【東証全体の空売り比率】: 40.51%", ""),
    _material("2026-12-18").replace("【分析対象日】: 2026-12-18", "【分析対象日】: 2026-12-17\n【分析対象日】: 2026-12-18"),
    _material("2026-12-18").replace("【分析対象日】: 2026-12-18", "【分析対象日】: 2026-12-180"),
    # 欄が空なのに次の行を値として読む（再レビュー R8-4）
    _material("2026-12-18").replace("【東証全体の空売り比率】: 40.51%", "【東証全体の空売り比率】:\n【その他の指標】: 123"),
    _material("2026-12-18").replace("【分析対象日】: 2026-12-18", "【分析対象日】:\n2026-12-18"),
    # 出力形式の見出しが無い・データ節の日付が違う（再レビュー R5-3）
    f"# 空売り比率レポート 材料 2026-12-18\n## 2. データ\n{_end_marker()}\n",
    _material("2026-12-18").replace("## 2. データ（2026-12-18", "## 2. データ（2026-12-17"),
    _material("2026-12-18").replace("## 3. 出力形式（JSON Schema）", ""),
])
def test_drive_import_without_material_is_not_saved(monkeypatch, material):
    """材料が無いと市場データを照合できないので保存しない（独立再レビュー 2026-12-18 F-2）。"""
    import sys

    import scripts.import_agent_report as mod
    from src.storage import drive_exchange

    saved = []
    monkeypatch.setattr(drive_exchange, "fetch_agent_output", lambda day: _report())
    monkeypatch.setattr(drive_exchange, "ensure_agent_folders", lambda: type("F", (), {"inputs": "x"})())
    monkeypatch.setattr(drive_exchange, "download_text", lambda *_: material)
    monkeypatch.setattr(mod, "save_ai_report", lambda *a, **k: saved.append(a))
    monkeypatch.setattr(sys, "argv", ["import_agent_report.py", "--from-drive", "--date", "2026-12-18"])
    assert mod.main() == 1
    assert saved == []


def test_drive_import_with_material_is_saved(monkeypatch):
    import sys

    import scripts.import_agent_report as mod
    from src.storage import drive_exchange

    saved = []
    monkeypatch.setattr(drive_exchange, "fetch_agent_output", lambda day: _report())
    monkeypatch.setattr(drive_exchange, "ensure_agent_folders", lambda: type("F", (), {"inputs": "x"})())
    monkeypatch.setattr(drive_exchange, "download_text", lambda *_: _material("2026-12-18"))
    monkeypatch.setattr(mod, "save_ai_report", lambda *a, **k: saved.append(a))
    monkeypatch.setattr(sys, "argv", ["import_agent_report.py", "--from-drive", "--date", "2026-12-18"])
    assert mod.main() == 0
    assert [a[0] for a in saved] == ["2026-12-18"]


def test_material_with_crlf_line_endings_is_accepted():
    """Drive から CRLF で届いても正しい材料は通し、空欄は拒否する（再レビュー R9-4）。"""
    from scripts.import_agent_report import material_problem_for

    good = _material("2026-12-18").replace("\n", "\r\n")
    assert material_problem_for(good, "2026-12-18") == ""
    empty = good.replace("【分析対象日】: 2026-12-18", "【分析対象日】:")
    assert material_problem_for(empty, "2026-12-18") != ""


def test_material_check_matches_the_bundle_headings():
    """材料の検査が見る見出しは、agent_bundle が実際に書く見出しと同じであること。"""
    import inspect

    import scripts.import_agent_report as mod
    from src.ai_engine import agent_bundle

    source = inspect.getsource(agent_bundle)
    assert mod._DATA_HEADING in source and mod._FORMAT_HEADING in source
