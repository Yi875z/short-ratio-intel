"""AIレポート画面の集計を閲覧時だけ使い回す（独立レビュー 2026-12-18 F-1）。

保存直前（fresh=True）は必ず読み直し、データなし・長期履歴の取得失敗は使い回さない。
"""
import pandas as pd
import pytest

import app.streamlit_app as app_module


@pytest.fixture
def calls(monkeypatch):
    app_module._cached_report_inputs.clear()
    record = {"compute": 0, "history": 0, "result": ({"date": "d"}, pd.DataFrame(), []), "history_fails": False}

    def fake_compute(selected_date, strict=False):
        record["compute"] += 1
        if record["result"] is None:
            return None
        if strict and record["history_fails"]:
            raise app_module._NotCacheable
        return record["result"]

    def fake_history(selected_date, days=None):
        record["history"] += 1

    fake_history.clear = lambda: None
    monkeypatch.setattr(app_module, "_compute_report_inputs", fake_compute)
    monkeypatch.setattr(app_module, "_cached_sector_history", fake_history)
    yield record
    app_module._cached_report_inputs.clear()


def test_second_view_reuses_the_result(calls):
    app_module._load_report_inputs("2026-12-18")
    app_module._load_report_inputs("2026-12-18")
    assert calls["compute"] == 1


def test_other_dates_and_new_data_are_computed_again(calls, monkeypatch):
    app_module._load_report_inputs("2026-12-18")
    app_module._load_report_inputs("2026-12-17")
    monkeypatch.setitem(app_module.quality_input_changes, "count", app_module.quality_input_changes["count"] + 2)
    app_module._load_report_inputs("2026-12-18")
    assert calls["compute"] == 3


def test_fresh_load_before_saving_never_uses_the_cache(calls):
    app_module._load_report_inputs("2026-12-18")
    app_module._load_report_inputs("2026-12-18", fresh=True)
    app_module._load_report_inputs("2026-12-18", fresh=True)
    assert calls["compute"] == 3 and calls["history"] == 2


def test_missing_data_is_not_cached(calls):
    calls["result"] = None
    assert app_module._load_report_inputs("2026-12-18") is None
    calls["result"] = ({"date": "d"}, pd.DataFrame(), [])
    assert app_module._load_report_inputs("2026-12-18") is not None


def test_history_failure_is_not_cached(calls):
    calls["history_fails"] = True
    app_module._load_report_inputs("2026-12-18")
    calls["history_fails"] = False
    app_module._load_report_inputs("2026-12-18")
    app_module._load_report_inputs("2026-12-18")
    # 失敗時は cached(1) + 代わりの読込(1)、回復後に cached(1)、その次は使い回し
    assert calls["compute"] == 3


def test_jobs_that_change_data_also_drop_the_90_day_history(monkeypatch):
    """取得・判定・生成のあとは、内側の90日履歴も読み直させる（独立再レビュー 2026-12-18 F-4）。"""
    cleared = []
    history = lambda *_a, **_k: None  # noqa: E731
    history.clear = lambda: cleared.append(True)
    monkeypatch.setattr(app_module, "_cached_sector_history", history)
    with app_module._exclusive_job():
        pass
    with app_module._exclusive_job(changes_quality=False):
        pass
    assert cleared == [True]


def test_lock_is_released_even_if_dropping_the_cache_fails(monkeypatch):
    """キャッシュを捨てるのに失敗しても保存ロックは外す（独立再レビュー 2026-12-18 R-4）。"""
    def broken():
        raise RuntimeError("clear failed")

    history = lambda *_a, **_k: None  # noqa: E731
    history.clear = broken
    monkeypatch.setattr(app_module, "_cached_sector_history", history)
    with pytest.raises(RuntimeError):
        with app_module._exclusive_job():
            pass
    assert not app_module.save_job_lock.locked()
