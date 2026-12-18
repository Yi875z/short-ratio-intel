"""画面のスクリプトに、Streamlit の magic が画面へ出してしまう「式だけの行」が無いことを確かめる。

2026-12-18、ログイン設定の URL 検査で書いた `url.port` の1行が magic で描画され、
本番のログイン画面に「None」が2つ出ていた。
"""
import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py"


def bare_expressions(src: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Expr):
            continue
        # 関数呼び出し（st.xxx() など）・文字列（docstring）・yield は対象外
        if isinstance(node.value, (ast.Call, ast.Constant, ast.Yield, ast.YieldFrom, ast.Await)):
            continue
        found.append(f"{node.lineno}: {ast.get_source_segment(src, node)}")
    return found


def test_detects_bare_attribute_expression():
    assert bare_expressions("def f(url):\n    url.port\n") == ["2: url.port"]


def test_no_bare_expressions_rendered_by_magic():
    bare = bare_expressions(APP.read_text(encoding="utf-8"))
    assert bare == [], "式だけの行は magic で画面に出る。代入するか削除する:\n" + "\n".join(bare)
