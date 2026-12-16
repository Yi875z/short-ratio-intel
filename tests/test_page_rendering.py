"""選んだ画面だけを実行し、入力とメモを失わず、品質履歴はボタンでだけ計算することを確かめる。"""
from types import SimpleNamespace

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import app.streamlit_app as app_module

_DAY = "2026-12-15"
_RENDERERS = {
    "概要": "_render_overview",
    "⚖️ 需給モニター": "_render_pressure_monitor",
    "業種": "_render_sectors",
    "JPX内訳": "_render_breakdown",
    "市場テーマ": "_render_market_theme_tab",
    "🌐 市場データ": "_render_market_data_tab",
    "📅 カレンダー": "_render_calendar_tab",
    "AIレポート": "_render_ai_report_tab",
    "履歴": "_render_history_tab",
    "🇺🇸 米国ショート": "_render_us_flow_tab",
}


def _page():
    import app.streamlit_app as app_module

    app_module.main()


@pytest.fixture
def calls(monkeypatch):
    """DBと外部取得を使わずに main() を動かし、重い処理の呼び出しを記録する。"""
    seen = []
    calc = SimpleNamespace(
        get_today_summary=lambda day: {"date": day, "sector_data": []},
        get_weekly_trend=lambda day, days: pd.DataFrame(),
    )
    stubs = {
        "_sidebar": lambda: _DAY,
        "RatioCalculator": lambda: calc,
        "get_market_short_ratio_df": lambda **_: pd.DataFrame(),
        "_detect_anomalies": lambda *_: [],
        "_attach_flow_signals": lambda *_: seen.append("_attach_flow_signals"),
        "_attach_flow_signal_history": lambda *_: seen.append("_attach_flow_signal_history"),
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(app_module, name, stub)
    return seen


def _run(page):
    app = AppTest.from_function(_page)
    app.session_state["page"] = page
    return _ok(app.run(timeout=30))


def _ok(app):
    assert not app.exception
    assert not [w.value for w in app.warning if "Session State" in w.value]
    return app


def _go(app, page):
    return _ok(app.radio(key="page").set_value(page).run(timeout=30))


def test_every_page_has_a_renderer():
    assert list(_RENDERERS) == app_module._PAGES


@pytest.mark.parametrize("page", list(_RENDERERS))
def test_only_the_selected_page_runs(calls, monkeypatch, page):
    for name in _RENDERERS.values():
        monkeypatch.setattr(app_module, name, lambda *_, _name=name: calls.append(_name))
    _run(page)
    assert [c for c in calls if c.startswith("_render")] == [_RENDERERS[page]]
    # 14日分の履歴はAIの入力とテーマ判定にだけ使う。AIレポートでは描画より前に付ける
    assert ("_attach_flow_signal_history" in calls) == (page == "AIレポート")
    if page == "AIレポート":
        assert calls.index("_attach_flow_signal_history") < calls.index("_render_ai_report_tab")


def _stub_theme_and_report(monkeypatch, house="保存済みの相場観"):
    view = SimpleNamespace(content=house, is_stale=lambda: False, updated_label=lambda: "x", age_days=0)
    stubs = {
        "load_house_view": lambda: view,
        "_render_institutional_flow_section": lambda *_: None,
        "get_ai_report": lambda *_: None,
        "get_market_theme_snapshots": lambda *_: [],
        "get_market_news_snapshots": lambda *_: [],
        "_render_market_theme_history": lambda *_: None,
        "_render_calendar_tab": lambda *_: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(app_module, name, stub)
    return view


def _house_editor(app):
    return app.text_area(key="house_view_editor")


def test_drafts_survive_switching_pages(calls, monkeypatch):
    _stub_theme_and_report(monkeypatch)
    app = _run("市場テーマ")
    app.text_area(key=f"market_memo_{_DAY}").input("テーマのメモ")
    app.checkbox(key=f"market_auto_news_{_DAY}").check()
    _go(_ok(app.run()), "AIレポート")
    app.text_area(key=f"ai_memo_{_DAY}").input("レポートのメモ")
    _house_editor(app).input("書きかけの相場観")
    _ok(app.run())

    _go(app, "📅 カレンダー")
    _ok(app.run())  # 離れた画面のまま何度再実行しても残る
    _go(app, "AIレポート")
    assert app.text_area(key=f"ai_memo_{_DAY}").value == "レポートのメモ"
    assert _house_editor(app).value == "書きかけの相場観"
    _go(app, "市場テーマ")
    assert app.text_area(key=f"market_memo_{_DAY}").value == "テーマのメモ"
    assert app.checkbox(key=f"market_auto_news_{_DAY}").value is True


def test_house_view_editor_follows_a_newly_saved_value(calls, monkeypatch):
    view = _stub_theme_and_report(monkeypatch)
    app = _run("AIレポート")
    assert _house_editor(app).value == "保存済みの相場観"
    view.content = "別の端末で更新した相場観"
    assert _house_editor(_ok(app.run())).value == "別の端末で更新した相場観"


def test_house_view_editor_does_not_revive_an_old_draft(calls, monkeypatch):
    """A → B と保存したあと A に戻して保存しても、書きかけだった B を出さない。"""
    view = _stub_theme_and_report(monkeypatch, house="A")
    app = _run("AIレポート")
    for text in ("B", "A"):
        _house_editor(app).input(text)
        _ok(app.run())
        view.content = text  # 保存された（AppTest は保存ボタン後の st.rerun を終えられない）
        assert _house_editor(_ok(app.run())).value == text


def test_breadth_market_survives_switching_pages(calls, monkeypatch):
    frame = [pd.DataFrame({"market_scope": ["PRIME", "STANDARD"], "scope_label": ["PRIME", "STANDARD"]})]
    monkeypatch.setattr(app_module, "DEFAULT_BREADTH_SCOPE", "STANDARD")  # 既定が先頭でなくても警告を出さない
    monkeypatch.setattr(app_module, "_render_pressure_monitor", lambda *_: app_module._select_breadth_scope(frame[0]))
    monkeypatch.setattr(app_module, "_render_calendar_tab", lambda *_: None)
    app = _run("⚖️ 需給モニター")
    assert app.selectbox(key="pressure_breadth_scope").value == "STANDARD"
    _ok(app.selectbox(key="pressure_breadth_scope").set_value("PRIME").run())
    _go(_go(app, "📅 カレンダー"), "⚖️ 需給モニター")
    assert app.selectbox(key="pressure_breadth_scope").value == "PRIME"
    _go(app, "📅 カレンダー")
    frame[0] = frame[0].iloc[1:]  # 選んでいた市場が無い日は既定に戻す
    assert _go(app, "⚖️ 需給モニター").selectbox(key="pressure_breadth_scope").value == "STANDARD"


def test_second_job_does_not_start_while_one_is_running(calls, monkeypatch):
    _stub_theme_and_report(monkeypatch)
    monkeypatch.setattr(app_module, "GeminiReportGenerator", lambda: calls.append("generate"))
    app = _run("AIレポート")
    with app_module._exclusive_job():
        _ok(next(b for b in app.button if b.label == "Gemini AIレポートを生成").click().run())
    assert any("実行中" in w.value for w in app.warning) and "generate" not in calls
    assert not app_module.save_job_lock.locked()


def test_job_lock_is_released_after_a_failure():
    with pytest.raises(RuntimeError), app_module._exclusive_job():
        raise RuntimeError
    assert not app_module.save_job_lock.locked()


def test_theme_judgement_gets_the_signal_history(calls, monkeypatch):
    _stub_theme_and_report(monkeypatch)
    bundle = SimpleNamespace(combined_news_text="", fetched_news=[], to_prompt_block=lambda: "")
    monkeypatch.setattr(app_module, "build_market_context_bundle", lambda **_: calls.append("build") or bundle)
    monkeypatch.setattr(app_module, "build_theme_snapshot_dicts", lambda *_, **__: [])
    monkeypatch.setattr(app_module, "save_market_theme_snapshots", lambda *_: None)
    monkeypatch.setattr(app_module, "save_market_news_snapshots", lambda *_: None)
    app = _run("市場テーマ")
    assert "_attach_flow_signal_history" not in calls
    _ok(next(b for b in app.button if b.label == "市場テーマを判定").click().run())
    assert calls[-2:] == ["_attach_flow_signal_history", "build"]


_VERSIONS = [("2026-12-15", "19:00"), ("2026-12-14", "19:00")]


def _stub_history(monkeypatch, build):
    monkeypatch.setattr(app_module, "get_saved_short_ratio_dates", lambda: [_DAY])
    monkeypatch.setattr(app_module, "get_ai_report_versions", lambda: list(_VERSIONS))
    monkeypatch.setattr(app_module, "get_ai_report", lambda day: SimpleNamespace(report_markdown=f"本文 {day}"))
    monkeypatch.setattr(app_module, "_build_report_quality_history_rows", build)


def test_quality_history_is_calculated_only_on_request(calls, monkeypatch):
    built = []
    row = {"date": _DAY, "status": "良好", "score_pct": 90.0}
    _stub_history(monkeypatch, lambda dates: built.append(list(dates)) or [row])
    app = _run("履歴")
    assert not built and any(m.value == f"本文 {_DAY}" for m in app.markdown)

    _ok(app.button(key="load_quality_history").click().run())
    assert len(built) == 1 and app.metric[0].value == "良好"
    _ok(app.selectbox[0].set_value("2026-12-14").run())
    monkeypatch.setattr(app_module, "_render_calendar_tab", lambda *_: None)
    _go(_go(app, "📅 カレンダー"), "履歴")
    assert len(built) == 1 and app.metric[0].value == "良好"

    _ok(app.button(key="load_quality_history").click().run())
    _ok(app.button(key="load_quality_history").click().run())
    assert len(built) == 3  # 続けて押しても毎回計算し直す


@pytest.mark.parametrize("versions", [
    [("2026-12-16", "19:00"), *_VERSIONS],              # 追加
    [("2026-12-15", "20:30"), ("2026-12-14", "19:00")],  # 同じ日付の再生成
])
def test_quality_history_tells_when_reports_changed(calls, monkeypatch, versions):
    _stub_history(monkeypatch, lambda dates: [{"date": d, "status": "良好", "score_pct": 90.0} for d in dates])
    app = _run("履歴")
    _ok(app.button(key="load_quality_history").click().run())
    assert not app.warning
    monkeypatch.setattr(app_module, "get_ai_report_versions", lambda: versions)
    assert any("再生成" in w.value for w in _ok(app.run()).warning)


def test_quality_history_names_reports_it_could_not_score(calls, monkeypatch):
    _stub_history(monkeypatch, lambda dates: [{"date": "2026-12-14", "status": "良好", "score_pct": 90.0}])
    app = _run("履歴")
    _ok(app.button(key="load_quality_history").click().run())
    assert any("2026-12-15" in w.value for w in app.warning)


def test_failed_quality_history_is_not_kept(calls, monkeypatch):
    """前回の成功結果が残っていても、更新に失敗したら出し続けない。"""
    def fail(_):
        raise RuntimeError("DB down")

    _stub_history(monkeypatch, lambda dates: [{"date": d, "status": "良好", "score_pct": 90.0} for d in dates])
    app = _run("履歴")
    _ok(app.button(key="load_quality_history").click().run())
    monkeypatch.setattr(app_module, "_build_report_quality_history_rows", fail)
    app.button(key="load_quality_history").click().run()
    assert app.exception and app_module._QUALITY_HISTORY_KEY not in app.session_state
