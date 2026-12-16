"""依存ライブラリの版指定が、本番で画面を落とす組み合わせに戻らないことを確かめる。

2026-12-16: pyarrow を固定していなかったため、本番の環境に 26 系が入り、
固定済みの numpy 1.26.4 と両立せず st.dataframe が ImportError で止まった。
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

_REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"


def _pinned_versions() -> dict[str, tuple[int, ...]]:
    text = _REQUIREMENTS.read_text(encoding="utf-8")
    pins = re.findall(r"^([A-Za-z0-9_.-]+)==(\d+(?:\.\d+)*)", text, re.M)
    return {name.lower(): tuple(map(int, ver.split("."))) for name, ver in pins}


def test_pyarrow_is_pinned_and_compatible_with_numpy():
    pins = _pinned_versions()
    assert "pyarrow" in pins, "pyarrow は == で固定する（未固定だと再構築のたびに最新版が入る）"
    assert "numpy" in pins
    if pins["numpy"] < (2,):
        assert pins["pyarrow"] < (26,), "pyarrow 26 以降は NumPy 2.0 以上が必須"


def test_dataframe_converts_to_arrow_for_streamlit():
    """st.dataframe が内部で行う Arrow 変換が、今入っている版の組み合わせで通る。"""
    from streamlit.type_util import data_frame_to_bytes

    frame = pd.DataFrame({"業種": ["鉱業", "建設業"], "空売り比率(%)": [45.1, 38.2]})
    assert data_frame_to_bytes(frame)
