"""依存ライブラリの版指定が、本番で画面を落とす組み合わせに戻らないことを確かめる。

2026-12-16: pyarrow を固定していなかったため、環境を作り直すと 26 系が入り、
固定済みの numpy 1.26.4 と両立せず st.dataframe が ImportError で止まった。
"""
from __future__ import annotations

from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version
from streamlit.testing.v1 import AppTest

_REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"


def _exact_pin(name: str) -> Version:
    """requirements.txt で name が無条件に == 固定されていることを確かめ、その版を返す。"""
    lines = (line.split("#")[0].strip() for line in _REQUIREMENTS.read_text(encoding="utf-8").splitlines())
    found = [req for req in map(Requirement, filter(None, lines)) if req.name.lower() == name]
    assert len(found) == 1, f"{name} は1行だけで指定する（未指定だと再構築のたびに最新版が入る）"
    specs = list(found[0].specifier)
    assert found[0].marker is None, f"{name} の固定に環境条件を付けない"
    assert len(specs) == 1 and specs[0].operator == "==" and "*" not in specs[0].version, (
        f"{name} は == で1つの版に固定する"
    )
    return Version(specs[0].version)


def test_pyarrow_pin_is_compatible_with_numpy_pin():
    if _exact_pin("numpy") < Version("2"):
        assert _exact_pin("pyarrow") < Version("26"), "pyarrow 26 以降は NumPy 2.0 以上が必須"
    else:
        _exact_pin("pyarrow")


def test_login_dependencies_are_pinned():
    assert _exact_pin("streamlit") >= Version("1.54")  # st.login が下の Authlib と両立する
    assert _exact_pin("authlib") >= Version("1.9.1")  # これより前は署名検証の脆弱性がある
    _exact_pin("httpx")  # Streamlit 1.68 の st.login が読み込む。無いとログインが 500 になる


def test_st_dataframe_renders():
    """st.dataframe の実際の描画経路が、今入っている版の組み合わせで例外なく通る。"""

    def page():
        import pandas as pd
        import streamlit as st

        st.dataframe(
            pd.DataFrame(
                {
                    "業種": ["鉱業", None],
                    "空売り比率(%)": [45.1, float("nan")],
                    "日付": pd.to_datetime(["2026-12-14", "2026-12-15"]),
                }
            ),
            hide_index=True,
        )

    app = AppTest.from_function(page).run(timeout=30)
    assert not app.exception
    assert len(app.dataframe) == 1
