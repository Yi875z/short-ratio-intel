"""選んだ画面だけを実行し、入力とメモを失わず、品質履歴はボタンでだけ計算することを確かめる。"""
from types import SimpleNamespace

from datetime import datetime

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
    monkeypatch.setattr(app_module, "_is_local_start", lambda: True)  # ログインは test_login_gate.py で確かめる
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
    # AIレポート画面の集計は閲覧時に使い回すので、前のテストの集計を持ち越さない
    app_module._cached_report_inputs.clear()
    yield seen
    app_module._cached_report_inputs.clear()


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
        "load_house_view_for_edit": lambda: view,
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


def test_house_view_update_elsewhere_never_rewrites_a_visible_editor(calls, monkeypatch):
    """入力途中の文字はサーバーから見えないため、書きかけが無いように見えても書き換えない。"""
    view = _stub_theme_and_report(monkeypatch)
    app = _run("AIレポート")
    assert _house_editor(app).value == "保存済みの相場観"
    view.content = "別の端末で更新した相場観"
    _ok(app.run())
    assert _house_editor(app).value == "保存済みの相場観" and not _house_editor(app).proto.set_value
    assert any("別の端末" in w.value for w in app.warning) and app.code[0].value == view.content
    _go(_go(app, "📅 カレンダー"), "AIレポート")  # 開き直せば、書きかけが無いので新しい内容になる
    assert _house_editor(app).value == view.content and not app.warning


def _stub_house_db(monkeypatch, content):
    """保存先だけを差し替え、実際の読み込み・保存の経路を通す。"""
    import src.macro_context.house_view as house_module

    db = {"content": content, "failures": 0, "before_read": None, "saved": []}

    def read():
        if db["before_read"]:
            db["before_read"]()
        if db["failures"]:
            db["failures"] -= 1
            raise RuntimeError("DB down")
        return (db["content"], datetime.utcnow()) if db["content"] else None

    def save(text):
        assert app_module.save_job_lock.locked()  # 取得・判定・生成と重ならない
        db["saved"].append(text)
        db["content"] = text

    monkeypatch.setattr(house_module, "read_house_view", read)
    monkeypatch.setattr(house_module, "save_house_view", save)
    monkeypatch.setattr(app_module, "load_house_view_for_edit", house_module.load_house_view_for_edit)
    # AppTest は st.rerun の後もボタンを押したままにし、繰り返しが終わらないため止める
    monkeypatch.setattr(app_module.st, "rerun", lambda: None)
    return db


def _house_app():
    def page():
        import app.streamlit_app as app_module

        app_module._keep_inputs()
        app_module._render_house_view_editor()

    return _ok(AppTest.from_function(page).run(timeout=30))


def _save_house(app):
    return _ok(app.button(key="save_house_view").click().run(timeout=30))


def test_house_view_survives_a_failed_read_while_saving(monkeypatch):
    """読み込みの失敗を「未設定」と取り違え、保存済みの内容と書きかけを空にしない。"""
    db = _stub_house_db(monkeypatch, "A")
    app = _house_app()
    _house_editor(app).input("B")
    db["failures"] = 1
    _save_house(app)
    assert any("読み込めませんでした" in e.value for e in app.error)
    assert db["saved"] == [] and db["content"] == "A"
    assert _house_editor(_ok(app.run())).value == "B"
    _save_house(app)
    assert db["saved"] == ["B"]


def _overwrite_button(app):
    return next(b for b in app.button if (b.key or "").startswith("overwrite_house_view_"))


def test_house_view_conflict_is_overwritten_only_after_showing_it(monkeypatch):
    db = _stub_house_db(monkeypatch, "A")
    app = _house_app()
    _house_editor(app).input("B")
    db["content"] = "C"  # 別の端末が先に保存した
    _save_house(app)
    assert db["saved"] == [] and _house_editor(app).value == "B"
    assert any("別の端末" in w.value for w in app.warning) and app.code[0].value == "C"
    assert not [b for b in app.button if b.key == "save_house_view"]  # ふつうの保存では上書きできない
    for content in ("D", "A", "C"):  # 見た後にまた変わったら、その前の画面のボタンは効かない
        stale = _overwrite_button(app) if content != "C" else None
        db["content"] = content
        _ok((stale.click() if stale else app).run())
        assert db["saved"] == [] and _house_editor(app).value == "B"
    assert app.code[0].value == "C"
    _ok(_overwrite_button(app).click().run())
    assert db["saved"] == ["B"]
    assert not _ok(app.run()).warning


def test_house_view_save_failure_keeps_the_draft(monkeypatch):
    """1回目の読み込みは成功し、保存直前の読み込みだけ失敗する場合。"""
    db = _stub_house_db(monkeypatch, "A")
    app = _house_app()
    _house_editor(app).input("B")
    reads = []

    def fail_on_second_read():
        reads.append(1)
        db["failures"] = int(len(reads) == 2)

    db["before_read"] = fail_on_second_read
    _save_house(app)
    assert db["saved"] == [] and any("確認できませんでした" in x.value for x in app.error)
    assert _house_editor(_ok(app.run())).value == "B" and not app_module.save_job_lock.locked()


def test_house_view_conflict_can_drop_the_draft(monkeypatch):
    db = _stub_house_db(monkeypatch, "A")
    app = _house_app()
    _house_editor(app).input("B")
    db["content"] = "C"
    _ok(app.run())
    _ok(app.button(key="discard_house_view_draft").click().run())
    assert _house_editor(app).value == "C" and not app.warning and db["saved"] == []


def test_house_view_changed_just_before_saving_is_not_overwritten(monkeypatch):
    """画面を描いた後、保存する直前に別の端末が保存した場合。"""
    db = _stub_house_db(monkeypatch, "A")
    app = _house_app()
    _house_editor(app).input("B")
    reads = []

    def update_on_second_read():
        reads.append(1)
        if len(reads) == 2:
            db["content"] = "C"

    db["before_read"] = update_on_second_read
    _save_house(app)
    assert db["saved"] == [] and db["content"] == "C"


def test_house_view_is_not_saved_while_a_job_is_running(monkeypatch):
    db = _stub_house_db(monkeypatch, "A")
    app = _house_app()
    _house_editor(app).input("B")
    with app_module._exclusive_job():
        _save_house(app)
    assert db["saved"] == [] and any("実行中" in w.value for w in app.warning)
    assert _house_editor(_ok(app.run())).value == "B"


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


def _stub_changing_summary(monkeypatch, summaries):
    """当日集計を呼び出しごとに変える（画面を開いた後に別の端末が取得した状況）。"""
    calc = SimpleNamespace(
        get_today_summary=lambda day: summaries.pop(0) if len(summaries) > 1 else summaries[0],
        get_weekly_trend=lambda day, days: pd.DataFrame(),
    )
    monkeypatch.setattr(app_module, "RatioCalculator", lambda: calc)


def test_theme_judgement_uses_data_read_after_taking_the_lock(calls, monkeypatch):
    _stub_theme_and_report(monkeypatch)
    used = []
    monkeypatch.setattr(app_module, "build_market_context_bundle", lambda **kw: used.append(
        (kw["today_summary"]["v"], app_module.save_job_lock.locked())) or SimpleNamespace(
        combined_news_text="", fetched_news=[], to_prompt_block=lambda: ""))
    monkeypatch.setattr(app_module, "build_theme_snapshot_dicts", lambda *_, **__: [])
    monkeypatch.setattr(app_module, "save_market_theme_snapshots", lambda *_: None)
    monkeypatch.setattr(app_module, "save_market_news_snapshots", lambda *_: None)
    _stub_changing_summary(monkeypatch, [{"v": "開いた時"}, {"v": "押した時"}, {"v": "読み直し"}])
    app = _run("市場テーマ")
    _ok(next(b for b in app.button if b.label == "市場テーマを判定").click().run())
    assert used == [("読み直し", True)]


@pytest.mark.parametrize("latest", [{"v": "読み直し"}, None])
def test_report_uses_data_read_after_taking_the_lock(calls, monkeypatch, latest):
    _stub_theme_and_report(monkeypatch)
    used = []

    def generate(day, today_summary, *_, **__):
        used.append((today_summary["v"], app_module.save_job_lock.locked()))
        raise RuntimeError("ここで止める")

    monkeypatch.setattr(app_module, "GeminiReportGenerator", lambda: SimpleNamespace(generate_report=generate))
    history = lambda _: pd.DataFrame()  # noqa: E731
    history.clear = lambda: None
    monkeypatch.setattr(app_module, "_cached_sector_history", history)
    # 開いた時の集計は押した後の再描画でも使い回され、ロックを取った後の読み直しだけが新しく読む
    _stub_changing_summary(monkeypatch, [{"v": "開いた時"}, latest])
    app = _run("AIレポート")
    next(b for b in app.button if b.label == "Gemini AIレポートを生成").click().run()
    assert used == ([("読み直し", True)] if latest else [])
    assert latest or any("中止しました" in e.value for e in app.error)
    assert not app_module.save_job_lock.locked()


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


def test_failed_version_lookup_also_drops_the_previous_quality_history(calls, monkeypatch):
    def fail():
        raise RuntimeError("DB down")

    _stub_history(monkeypatch, lambda dates: [{"date": d, "status": "良好", "score_pct": 90.0} for d in dates])
    app = _run("履歴")
    _ok(app.button(key="load_quality_history").click().run())
    monkeypatch.setattr(app_module, "get_ai_report_versions", fail)
    app.button(key="load_quality_history").click().run()
    assert app.exception
    monkeypatch.setattr(app_module, "get_ai_report_versions", lambda: list(_VERSIONS))
    assert not _ok(app.run()).metric


def test_quality_history_tells_when_a_report_changes_during_scoring(calls, monkeypatch):
    def build(dates):
        regenerated = [("2026-12-15", "20:30"), _VERSIONS[1]]
        monkeypatch.setattr(app_module, "get_ai_report_versions", lambda: regenerated)
        return [{"date": d, "status": "良好", "score_pct": 90.0} for d in dates]

    _stub_history(monkeypatch, build)
    app = _run("履歴")
    _ok(app.button(key="load_quality_history").click().run())
    assert any("もう一度" in w.value for w in app.warning) and not app.metric
    assert not _ok(app.run()).metric  # 古い版と新しい版が混ざった採点は残さない


def test_quality_history_is_not_kept_when_the_final_check_fails(calls, monkeypatch):
    def build(dates):
        def fail():
            raise RuntimeError("DB down")

        monkeypatch.setattr(app_module, "get_ai_report_versions", fail)
        return [{"date": d, "status": "良好", "score_pct": 90.0} for d in dates]

    _stub_history(monkeypatch, build)
    app = _run("履歴")
    app.button(key="load_quality_history").click().run()
    assert app.exception
    monkeypatch.setattr(app_module, "get_ai_report_versions", lambda: list(_VERSIONS))
    assert not _ok(app.run()).metric


@pytest.mark.parametrize("page, label", [
    ("市場テーマ", "市場テーマを判定"), ("AIレポート", "Gemini AIレポートを生成"),
])
def test_click_is_ignored_when_the_analysis_date_changed(calls, monkeypatch, page, label):
    """押した時に見ていた日と違う日のデータを、判定・生成・保存しない。"""
    _stub_theme_and_report(monkeypatch)
    started = []
    monkeypatch.setattr(app_module, "build_market_context_bundle", lambda **_: started.append(1))
    monkeypatch.setattr(app_module, "GeminiReportGenerator", lambda: started.append(1))
    app = _run(page)
    button = next(b for b in app.button if b.label == label).click()
    monkeypatch.setattr(app_module, "_sidebar", lambda: "2026-12-16")
    _ok(button.run())
    assert not started


def test_visible_inputs_are_not_sent_back_to_the_browser(calls, monkeypatch):
    """表示中の入力欄へ値を入れ直すと、入力途中の文字が巻き戻る。入れるのは再び現れるときだけ。"""
    _stub_theme_and_report(monkeypatch)
    app = _run("AIレポート")
    app.text_area(key=f"ai_memo_{_DAY}").input("メモ")
    _ok(app.run())
    keys = (f"ai_memo_{_DAY}", "house_view_editor")
    assert [app.text_area(key=k).proto.set_value for k in keys] == [False, False]
    _go(_go(app, "📅 カレンダー"), "AIレポート")
    assert app.text_area(key=keys[0]).proto.set_value and app.text_area(key=keys[0]).value == "メモ"
    _ok(app.run())
    assert [app.text_area(key=k).proto.set_value for k in keys] == [False, False]


def test_page_survives_a_rerun_before_the_page_is_drawn(calls, monkeypatch):
    """サイドバーの取得ボタンは、画面を描く前に再実行する。"""
    monkeypatch.setattr(app_module, "_render_calendar_tab", lambda *_: None)
    app = _run("📅 カレンダー")
    pending = [True]

    def sidebar():
        if pending.pop() if pending else False:
            app_module.st.rerun()
        return _DAY

    monkeypatch.setattr(app_module, "_sidebar", sidebar)
    assert _ok(app.run()).radio(key="page").value == "📅 カレンダー"


def test_report_stops_when_the_long_history_cannot_be_read(monkeypatch):
    def fail(_):
        raise RuntimeError("DB down")

    fail.clear = lambda: None
    monkeypatch.setattr(app_module, "_cached_sector_history", fail)
    with pytest.raises(RuntimeError):
        app_module._load_report_inputs(_DAY, fresh=True)


def test_quality_history_is_not_kept_when_a_theme_changes_during_scoring(calls, monkeypatch):
    """テーマや空売りデータの更新では、レポートの生成日時は変わらない。"""
    def build(dates):
        if update:
            with app_module._exclusive_job():  # 別の端末でのテーマ判定
                pass
        return [{"date": d, "status": "良好", "score_pct": 90.0} for d in dates]

    update = [True]
    _stub_history(monkeypatch, build)
    app = _run("履歴")
    _ok(app.button(key="load_quality_history").click().run())
    assert any("もう一度" in w.value for w in app.warning) and not _ok(app.run()).metric
    update.clear()
    _ok(app.button(key="load_quality_history").click().run())
    assert app.metric and not app.warning
    app_module.quality_input_changes["count"] += 2  # 計算した後に別の端末が更新した
    assert any("計算時点" in w.value for w in _ok(app.run()).warning)


def test_quality_history_does_not_start_during_a_job(calls, monkeypatch):
    built = []
    _stub_history(monkeypatch, lambda dates: built.append(1) or [])
    app = _run("履歴")
    with app_module.save_job_lock:
        _ok(app.button(key="load_quality_history").click().run())
    assert not built and any("実行中" in w.value for w in app.warning)
