"""
Geminiレポートの過剰断定・未確認データ断定を検出する軽量lint。
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ReportLintIssue:
    severity: str
    code: str
    message: str
    line: str


FORBIDDEN_CERTAINTY_PATTERNS = [
    "確信的",
    "必ず上がる",
    "必ず下がる",
    "ショートスクイーズ確定",
    "反発確率",
    "勝率",
]

DATA_TERMS_REQUIRING_INPUT = [
    "WTI",
    "ブレント",
    "VIX",
    "日経VI",
    "SOX",
    "GEX",
    "CVD",
    "米10年",
    "米2年",
    "ドル円",
]

CAUTION_CONTEXT_MARKERS = [
    "未確認",
    "確認",
    "追加で見るべき",
    "監視ポイント",
    "データなし",
    "取得",
    "不確か",
    "可能性",
    "場合",
    "見るべき",
    "推移",
    "相関",
    "維持",
    "条件",
    "リスク注意",
]

CERTAINTY_CAUTION_MARKERS = CAUTION_CONTEXT_MARKERS + [
    "断定しない",
    "断定できない",
    "断定は避け",
    "禁止",
    "ではない",
    "とは限らない",
    # 「確信的な弱気売りを識別できない」のような否定（dots の 9/24 レポートで誤検知した）
    "できない",
    "とは言えない",
    "と読めない",
]

# データ項目チェック専用の許容マーカー。報道引用・思惑・影響経路の説明など
# 「値を事実として断定していない」フレーミングは未確認断定とみなさない（(C)対応）。
DATA_CAUTION_MARKERS = CAUTION_CONTEXT_MARKERS + [
    "報道",
    "報道ベース",
    "思惑",
    "観測",
    "期待",
    "懸念",
    "見通し",
    "影響経路",
    "経由",
    "通じ",
    "に伴う",
    "背景",
    "とされ",
    "示唆",
]

CHECKLIST_SECTION_MARKERS = [
    "追加で見るべきデータ",
    "次の監視ポイント",
    "翌営業日の確認条件",
    "監視ポイント",
    "確認条件",
    "未確認データ",
]


# ── 2026-09-30 追加。いずれも同日のレポートで実際に出た表現 ──
# 空売り比率は日次フロー。残高・建玉の語彙で書くと「売りが溜まっている」と誤読させる。
# （例:「価格規制ありの残高が高水準で残っており」）
BALANCE_TERMS = ["残高", "建玉"]
# 2026-12-18 に判定の考え方を変えた（独立レビュー R-1〜R5-8 を5回重ねた結果）。日本語の係り受けを
# 文字のパターンで完全には決められないので、確かさで3段階に分ける。
#   - 述語の直後で打ち消している（「建玉の解消を意味しない」）→ 警告しない
#   - 同じ主張のどこかに否定・保留の語がある（どこに掛かるか決められない）→ medium
#   - 打ち消しの語がどこにも無い → high
# こうすると「紛らわしい文を黙って通す」ことも「正しい注意書きを high にする」ことも起きにくい。
BALANCE_PREDICATES = [
    "減少", "増加", "増減", "変化", "解消", "積み上", "積み増", "膨ら", "溜ま", "残って", "残存",
    "水準", "減った", "増えた", "減って", "増えて", "縮小", "拡大", "買い戻され", "完了", "一巡",
    "高止まり", "低下", "上昇", "横ばい", "残り",
]
# 述語の直後でその述語を打ち消す言い方（「建玉の解消は識別できない」「残高の増減を断定できない」）。
# 「断定した」「かは明らかだ」は打ち消しではないので、「断定し」「かは」だけでは数えない。
BALANCE_PREDICATE_NEGATIONS = [
    "できない", "できません", "できず", "不能", "分からない", "わからない", "読み取れない",
    "ではない", "ではありません", "とは言えない", "とは限らない", "未確認", "要確認", "確認が必要",
    "と読まない", "と表現しない", "断定しない", "断定していない", "断定せず", "意味しない", "意味しません",
    "示さない", "示しません", "判断しない", "不明",
    # 判断を保留・不可とする言い方（慎重に書いたレポートを「要修正」にしない。再レビュー R6-1）
    "保留", "判定不可", "判断不可", "未検証", "言い切れない", "言い切れず", "言い切れません", "のは誤り", "のは誤っ",
    # 確認を求める注意書き（「確認した」「確認された」は断定なので入れない。再レビュー R7-4）
    "確認する必要", "確認が必要", "確認してください", "確認中", "確認を要",
    # 誤った見方として述べている（引用符の有無を問わない。「建玉が減ったと誤認しやすい」）
    "誤認", "誤解", "読み違", "短絡", "混同", "がち",
    # 「〜という解釈は誤りだ」も注意書き（「誤りはない」は強い断定のまま。再レビュー R8-3）
    "という解釈は誤", "という見方は誤", "という判断は誤", "という読みは誤",
    "との解釈は誤", "との見方は誤", "との判断は誤",
]
# 同じ主張にあれば「どこに掛かるか決められない」として medium に下げる語（打ち消しに加えて）
# 単独の「確認」は入れない（「減少したことを確認した」は断定。再レビュー R6-2）
BALANCE_HEDGES = BALANCE_PREDICATE_NEGATIONS + [
    "ない", "ません", "ではなく", "か否か", "かどうか", "可能性", "確認待ち",
]
# 「ない」を含んでも強い断定の言い方。これがあれば保留の語があっても high
BALANCE_STRONG_ASSERTIONS = [
    "に違いない", "余地はない", "余地がない", "疑いない", "間違いない", "ほかならない", "誤りはない", "誤りがない",
]
# 述語を探すのをやめる別の主語（「空売り残高ではなく空売り比率が上昇した」の「上昇」は比率の述語）。
# 主語の助詞が付いたときだけ（「比率とともに上昇」「株価下落に伴い増加」は残高の述語。再レビュー R6-3）
BALANCE_OTHER_SUBJECT = re.compile(r"(?:比率|代金|株価|シェア|指数|金利|為替|売買)(?:は|が|も)")
# 「…」を誤った見方として引用している（「『空売り残高の減少』と誤認しやすい」）
BALANCE_MISREADING_VERBS = ["誤認", "誤解", "読み違", "短絡", "混同", "と読まない", "がち"]
# 空売りフローを「残高」と言い換えたときだけ検出する。信用残・貸借・空売り残高報告・
# オプションの建玉残高・預金残高は実在する別のデータ名で、むしろ見に行くべきもの
# （独立レビュー 2026-09-30 #5: 「信用取引残高」「Strike別建玉残高」を high で誤検知していた）。
BALANCE_FLOW_SUBJECTS = ["空売り", "価格規制", "ショート", "売り方", "売り建"]
BALANCE_ALLOWED_DATA_NAMES = ["信用", "貸借", "残高報告", "0.5%", "Strike", "オプション", "先物", "預金"]

# 誇張。機械判定が NEUTRAL・確信度 low の日に「ベアからブルへ完全に反転」「流動性津波」と書いていた。
HYPERBOLE_TERMS = ["完全に", "壊滅", "歴史的", "津波", "確実に", "間違いなく", "必至"]
# 「〜と断定しない」「〜とは限らない」のような否定の文脈なら許す
HYPERBOLE_NEGATION_MARKERS = ["断定しない", "断定できない", "断定は避け", "禁止", "ではない", "とは限らない", "避ける"]

# 入力に無い数値を「想定」で補う（例:「前日（36.5%想定）」）。
FABRICATED_NUMBER_PATTERN = re.compile(
    r"\d[\d,.]*\s*(?:%|％|pt|円|兆円|億円|百万円)?\s*(?:想定|と仮定|と推定)"
)

# テクニカル指標は入力に無い。売買の撤退ラインを作る材料になる（例:「25日移動平均線割れで撤退」）。
# DATA_TERMS より厳しく扱い、「場合」「条件」などの言い回しでは許さない。
TECHNICAL_TERMS = ["移動平均", "25日線", "75日線", "RSI", "MACD", "ボリンジャー", "一目均衡表"]

# 機械判定の判定名を入力から拾う（例:「判定: THIN_MARKET（薄商い…） / 確信度: low」）
REGIME_PATTERN = re.compile(r"判定:\s*([A-Z_\-]+)（([^）]+)）")
THIN_MARKET_CONTRADICTIONS = ["売り圧力が強", "売り圧力の強", "売り圧力が高ま", "売り圧力が増"]

# 買い戻し（ショートカバー）の断定。空売り比率の低下は売買代金に占める空売りの割合が下がったことで、
# 買い戻しの証拠ではない（ナレッジ29 §2）。新形式の最初のレポート（2026-10-01 検証）でも
# 「空売りの新規手控えと買い戻しが強まった」「ショートカバーが入った」が残っていた。
SHORT_COVER_ASSERTION = re.compile(
    r"(買い戻し|買戻し|ショートカバー|踏み上げ)[^。、]{0,6}(が|を)?(入った|強まった|進んだ|発生した|起きた|加速した|誘発)"
)
SHORT_COVER_HEDGES = ["候補", "可能性", "推測", "かもしれ", "とは言えない", "ではない", "要確認", "確認できない"]

# 予定・季節だけを根拠に、特定の主体の売買を断定した文（需給観測は OBSERVATION_ONLY）。
# 海外投資家・海外勢は JPX 投資部門別の実集計があるので対象外（鮮度は別の lint が見る）。
# 判定の単位は「主体の範囲」。文（。）の中で、主体から次の主体（別の投資部門を含む）の手前まで
# を1つの範囲とする。別の主体は「主体名＋が/は」の形だけで区切り、「銀行株を」「投信を」では切らない。
# 売買の述語は実行を表す活用形（売った・売り越して・売りました・売却し、等）だけを拾い、名詞の
# 「買い戻しを見送った」は拾わない。否定は述語に直接続く形だけを見る。保留語は、述語より前（主体の
# 同定の保留）か、述語に直接続く引用（〜とみられる・〜かどうか）か、述語から次の読点までにある場合に
# 限って効かせる（「買った、規模は未確認」の未確認は売買そのものに掛からない）。
# 正規表現の足し引きで見逃しと誤検知が入れ替わった（2026-12-18 の独立レビュー4回）ため、関数で範囲を区切る。
ENTITY_FLOW_SUBJECTS = re.compile(
    r"ヘッジファンド|HF|CTA|年金|GPIF|投資銀行|ディーラー|プライムブローカー|マルチマネジャー"
)
# 範囲の区切りになる別の主体（投資部門別の表記）。海外投資家・海外勢は実集計があるので対象外。
_OTHER_ENTITIES = (
    r"海外勢|海外投資家|外国人|個人|事業法人|証券自己|自己|信託|投資信託|生保|損保|銀行"
)
_ENTITY_BOUNDARY = re.compile(
    r"(?<!上場)(?:" + ENTITY_FLOW_SUBJECTS.pattern + "|" + _OTHER_ENTITIES + r")(?!株|セクター|業種|向け)"
    r"(?:（[^）]{0,40}）|[^。、をでに（）]){0,8}?(?:が|は|も)"
)
# 主体の直後の助詞（説明の括弧書きは長さに数えない）
_ENTITY_HEAD = re.compile(
    r"(?:" + ENTITY_FLOW_SUBJECTS.pattern + r")(?:（[^）]{0,40}）|[^。（）]){0,8}?(?:が|は|も)"
)
_E = r"(?:た|て|ず|な(?:い|かった)|ませ(?:ん|んでした)|ま(?:す|した)|(?=、))"
ENTITY_FLOW_PREDICATE = re.compile(
    r"(?:売り越し|買い越し)に転じ" + _E
    + r"|(?:売却し|売り越し|買い越し|買い戻し|空売りし|売りを出し|売り浴びせ|買いを入れ)" + _E
    + r"|(?:売っ|買っ|手仕舞っ|売りに動い|買いに動い)(?:た|て)|売り込ん(?:だ|で)"
    + r"|(?:売り|買い)ま(?:す|した|せん)"
)
# 「〜して」に直接続く否定（売り越していない・買い越しておらず・買い戻してはいない 等）
_TE_NEGATION = re.compile(r"(?:は|も)?(?:い(?:な|ませ|ず)|おら[ずぬん]|おりませ|な[いかく])")
# 述語の後ろで保留語を探す範囲の終わり（読点・中黒・逆接）
_CLAUSE_BREAK = re.compile(r"[、・，,]|だが|けれど|一方|ものの|しかし|ただし")
# 引用（〜と報じられた・〜との情報が、まだ未確認）の場合の終わり。名詞＋「が、」では切らず、
# 用言＋「が、」（報じられたが、）と逆接で切る。
_QUOTE_BREAK = re.compile(r"[・]|だが|けれど|一方|ものの|しかし|ただし|(?<=[たいるだす])が、")
# 主張を弱める語。肯定の「断定できる」、伝聞の「報じられた」は含めない。
ENTITY_FLOW_HEDGES = SHORT_COVER_HEDGES + [
    "推定", "保留", "仮説", "とは限らない", "断定できない", "断定できず", "断定できません", "断定しない",
    "か不明", "かは不明", "未確認", "か否か", "かどうか", "とみられ", "模様", "との見方",
    "とは考えにくい", "確証はない", "確証がない",
]


def _predicate_negated(sentence: str, m: re.Match) -> bool:
    word = m.group(0)
    if word.endswith(("ず", "ない", "なかった", "ません", "ませんでした")):
        return True
    if word.endswith(("て", "で")):
        return bool(_TE_NEGATION.match(sentence, m.end()))
    return False


def _predicate_hedged(
    sentence: str, head_text: str, head_end: int, first_pred: int, m: re.Match, span_end: int
) -> bool:
    # 述語より前は「主体そのものの保留」（HFは推定だが、…・CTA（推定）が）だけを見る。主体の助詞の直後の短い範囲に限り、
    # 前の売買に付いた「可能性」や別の事柄の「未確認」は次の述語へ持ち越さない。
    lead = sentence[head_end:min(head_end + 6, first_pred)]
    cut = _CLAUSE_BREAK.search(lead)
    lead = head_text + (lead[:cut.start()] if cut else lead)
    if any(h in lead for h in ENTITY_FLOW_HEDGES):
        return True
    rest = sentence[m.end():span_end]
    cut = (_QUOTE_BREAK if rest.startswith(("と", "か")) else _CLAUSE_BREAK).search(rest)
    rest = rest[:cut.start()] if cut else rest
    return any(h in m.group(0) + rest for h in ENTITY_FLOW_HEDGES)


def _entity_flow_assertions(text: str) -> list[str]:
    """保留・否定の付いていない「主体の売買」の主張を返す。"""
    found: list[str] = []
    for sentence in text.split("。"):
        for subject in ENTITY_FLOW_SUBJECTS.finditer(sentence):
            nxt = _ENTITY_BOUNDARY.search(sentence, subject.end())
            span_end = nxt.start() if nxt else len(sentence)
            head = _ENTITY_HEAD.match(sentence, subject.start(), span_end)
            if not head:
                continue
            preds = list(ENTITY_FLOW_PREDICATE.finditer(sentence, head.end(), span_end))
            for m in preds:
                if _predicate_negated(sentence, m):
                    continue
                if _predicate_hedged(
                    sentence, head.group(0), head.end(), preds[0].start(), m, span_end
                ):
                    continue
                found.append(sentence[subject.start():span_end])
                break
    return found

# 投資主体別データに【鮮度注意】が付いた日に、それを裏付けとして使った文。
STALE_FLOW_MARKER = "【鮮度注意】"
FLOW_SUBJECT_TERMS = ["投資主体", "海外投資家", "主体別"]
EVIDENCE_TERMS = ["裏付け", "整合的", "一致している", "確認できる"]


_SENTENCE_END = re.compile(r"(?<=[。！？])")
# 文を別々の主張に分ける区切り（「〜したが」「一方」など）。後ろの主張の否定語で前の断定を許さない。
# 「違いが」「偏りが」のような名詞＋主格の「が」では切らない（再レビュー R5-5）
_CLAIM_BREAK = re.compile(
    r"(?<=[たるだ])が|(?<=ない)が|(?<=[高低強弱多良悪]い)が|(?<=大きい)が|(?<=小さい)が|一方|しかし|ただし|ものの"
    # 理由の接続（「増加したので原因は不明」の「不明」は原因に掛かる。再レビュー R6-4）
    # 「減少したのではない」の「ので」では切らない（再レビュー R7-2）
    r"|(?<=[たるいだ])(?:ので(?!は)|ため)"
)
# 述語の打ち消しを探す範囲の終わり（「減少した（原因は分からない）」の括弧の中は別の主張）
_NEGATION_WINDOW_END = "、，（("
_QUOTED = re.compile(r"[「『]([^」』]*)[」』]")


def _cut(text: str, stops: str, start: int = 0) -> int:
    """text[start:] で、かぎ括弧の外にある最初の stops の位置（無ければ末尾）。"""
    depth = 0
    for i in range(start, len(text)):
        char = text[i]
        if char in "「『":
            depth += 1
        elif char in "」』":
            depth -= 1
        elif char in stops and depth <= 0:
            return i
    return len(text)


# 述語が「し」で終わって次の内容に移るところ（「上昇し売りの主体の判断は保留」の「保留」は売りの主体に掛かる）
_PREDICATE_HANDOFF = re.compile(r"し(?=[\u4e00-\u9fff\u30a0-\u30ff])")


# 打ち消しの対象が述語から別の事柄に移るところ（「増加した原因は確認中」の「確認中」は原因に掛かる。再レビュー R8-2）
_TOPIC_SWITCH = re.compile(r"(?:原因|理由|背景|要因|主因|内訳|主体|詳細|経緯|規模|程度|持続性)(?:は|が|も|を)")
# 打ち消しの形をした推量（「減少したのではないか」は減少の可能性を述べている。再レビュー R8-1）。
# 「ではないから」は理由の説明なので打ち消しのまま（再レビュー R9-2）。
# 「誤っていない」「誤りではない」は解釈を認めているので、「という解釈は誤」の注意書きに数えない（R9-1）
_RHETORICAL_NEGATION = re.compile(
    r"(?:ではない|ではありません|じゃない)(?:か(?!ら)|でしょうか|だろうか)"
    # 「誤りではないか」は解釈に疑いを示す注意書きなので、認める形に数えない（再レビュー R10-2）
    # 疑問で終わる形だけ（「ではないからだ」「ではないかもしれない」は認める側。再レビュー R11-1）
    r"|(?:誤って(?:い|は)?(?:ない|ません)|誤りで(?:は)?(?:ない|ありません))"
    r"(?!(?:か|でしょうか|だろうか)(?:$|[。、，？?）)]|と))"
)
# 「増減もその理由も確認できない」のように並べた対象は、打ち消しが両方に掛かる（再レビュー R9-3）
# 並べた名詞が直前にあるときだけ（「間違いないとしてもその理由は不明」の「もその」は並列でない。R10-1）
_PARALLEL_BEFORE_SWITCH = re.compile(
    r"(?:増減|変化|減少|増加|動き|水準|推移|規模|方向)(?:も|と|や|および|及び)(?:その)?$"
)


def _negation_window(text: str) -> str:
    """述語から、その述語を直接打ち消し得る範囲（次の読点・括弧、述語が次の内容に移るところ、
    打ち消しの対象が別の事柄に移るところまで）。推量の「ではないか」は打ち消しとして数えない。"""
    end = _cut(text, _NEGATION_WINDOW_END)
    handoff = _PREDICATE_HANDOFF.search(text, 0, end)
    if handoff:
        end = handoff.start() + 1
    for switch in _TOPIC_SWITCH.finditer(text, 0, end):
        if not _PARALLEL_BEFORE_SWITCH.search(text, 0, switch.start()):
            end = switch.start()
            break
    return _RHETORICAL_NEGATION.sub("〓", text[:end])


def _misread_quotes(claim: str) -> list[tuple[int, int]]:
    """誤った見方として引用された範囲（「『空売り残高の減少』と誤認しやすい」）。"""
    ranges = []
    for match in _QUOTED.finditer(claim):
        after = claim[match.end():match.end() + 12]
        if after.startswith("と") and any(v in after for v in BALANCE_MISREADING_VERBS):
            ranges.append((match.start(), match.end()))
    return ranges


def _is_real_data(claim: str, index: int, term: str) -> bool:
    """term が実在する別のデータ（先物の売り建玉・信用取引残高・空売り残高報告）を指しているか。

    データ名が term より前にあり、その間に空売りフローの主語が挟まらないときだけ実在データとみなす
    （「先物とは無関係に空売り残高が減少した」は空売りの話。再レビュー R5-6）。
    """
    if claim.startswith("報告", index + len(term)):
        return True
    before = claim[:index]
    for name in BALANCE_ALLOWED_DATA_NAMES:
        at = before.rfind(name)
        if at >= 0 and not any(s in before[at + len(name):] for s in ("空売り", "価格規制", "ショート")):
            return True
    return False


def _claim_severity(claim: str, term: str) -> str:
    """1つの主張の中で term を状態・変化として述べていれば、その確かさ（high / medium）。無ければ空。"""
    quoted = _misread_quotes(claim)
    severity = ""
    start = 0
    while (index := claim.find(term, start)) >= 0:
        start = index + len(term)
        if any(a <= index < b for a, b in quoted) or _is_real_data(claim, index, term):
            continue
        rest = claim[index + len(term):]
        other = BALANCE_OTHER_SUBJECT.search(rest)
        stop = other.start() if other else len(rest)
        positions = [rest.find(p) for p in BALANCE_PREDICATES if 0 <= rest.find(p) < stop]
        if not positions:
            continue
        if any(n in _negation_window(rest[min(positions):]) for n in BALANCE_PREDICATE_NEGATIONS):
            continue
        if any(h in claim for h in BALANCE_HEDGES) and not any(a in claim for a in BALANCE_STRONG_ASSERTIONS):
            severity = severity or "medium"
        else:
            return "high"
    return severity


def _balance_severity(line: str, sentence: str, term: str) -> str:
    """日次フローを残高・建玉の状態や変化として述べた文なら high / medium、そうでなければ空。

    空売りの話かどうかは同じ文で見る。前の文を受ける「残高も」「建玉も」だけは行で見る
    （「空売り比率が低下した。残高も減少した。」を逃さず、「銀行預金残高は増加した」は拾わない）。
    """
    if term not in sentence:
        return ""
    about_short_selling = any(s in sentence for s in BALANCE_FLOW_SUBJECTS) or (
        f"{term}も" in sentence and any(s in line for s in BALANCE_FLOW_SUBJECTS)
    )
    if not about_short_selling:
        return ""
    found = [_claim_severity(claim, term) for claim in _CLAIM_BREAK.split(sentence)]
    return "high" if "high" in found else ("medium" if "medium" in found else "")


def lint_report_markdown(
    markdown: str,
    input_text: str = "",
) -> list[ReportLintIssue]:
    """レポート本文に危険な表現がないか確認する。"""
    issues = _lint_lines(markdown, input_text)
    issues += _lint_regime_consistency(markdown, input_text)
    return issues


def _lint_regime_consistency(markdown: str, input_text: str) -> list[ReportLintIssue]:
    """入力の機械判定とレポート本文が食い違っていないか（画面とレポートで結論が割れるのを防ぐ）。"""
    matched = REGIME_PATTERN.search(input_text or "")
    if not matched:
        return []
    code, label = matched.group(1), matched.group(2)
    issues: list[ReportLintIssue] = []
    if code not in markdown and label not in markdown:
        issues.append(ReportLintIssue(
            severity="medium",
            code="regime_not_referenced",
            message=f"機械判定レジーム（{code}／{label}）への言及がありません",
            line="",
        ))
    if code == "THIN_MARKET":
        for line in markdown.splitlines():
            if any(term in line for term in THIN_MARKET_CONTRADICTIONS):
                issues.append(ReportLintIssue(
                    severity="high",
                    code="regime_contradiction",
                    message="機械判定は THIN_MARKET（見かけの高比率）なのに売り圧力の強さを主張しています",
                    line=line.strip(),
                ))
    return issues


def _lint_lines(markdown: str, input_text: str) -> list[ReportLintIssue]:
    issues: list[ReportLintIssue] = []
    current_section = ""
    stale_flow = STALE_FLOW_MARKER in (input_text or "")

    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            # 見出し行はセクション名・テーマ名・業種名のラベルであり数値の断定ではない。
            # 例: "### BOJ・ドル円・日本株バリュー/グロース" の「ドル円」を誤検知しない。
            current_section = stripped
            continue

        for pattern in FORBIDDEN_CERTAINTY_PATTERNS:
            if pattern in stripped:
                if any(marker in stripped for marker in CERTAINTY_CAUTION_MARKERS):
                    continue
                issues.append(
                    ReportLintIssue(
                        severity="high",
                        code="overconfidence",
                        message=f"過剰断定表現を検出: {pattern}",
                        line=stripped,
                    )
                )

        for term in DATA_TERMS_REQUIRING_INPUT:
            if term not in stripped:
                continue
            if term in input_text:
                continue
            if any(marker in current_section for marker in CHECKLIST_SECTION_MARKERS):
                continue
            if any(marker in stripped for marker in DATA_CAUTION_MARKERS):
                continue
            issues.append(
                ReportLintIssue(
                    severity="medium",
                    code="unverified_market_data",
                    message=f"入力にない市場データの断定可能性: {term}",
                    line=stripped,
                )
            )

        in_checklist = any(marker in current_section for marker in CHECKLIST_SECTION_MARKERS)

        for term in BALANCE_TERMS:
            found = [] if in_checklist else [
                _balance_severity(stripped, sentence, term) for sentence in _SENTENCE_END.split(stripped)
            ]
            severity = "high" if "high" in found else ("medium" if "medium" in found else "")
            if severity:
                issues.append(ReportLintIssue(
                    severity=severity,
                    code="flow_as_balance",
                    message=f"日次フローを残高・建玉の語彙で記述: {term}",
                    line=stripped,
                ))
                break

        for term in HYPERBOLE_TERMS:
            if term in stripped and not any(m in stripped for m in HYPERBOLE_NEGATION_MARKERS):
                issues.append(ReportLintIssue(
                    severity="medium",
                    code="hyperbole",
                    message=f"誇張・過剰確信の表現: {term}",
                    line=stripped,
                ))
                break

        if (
            not in_checklist
            and SHORT_COVER_ASSERTION.search(stripped)
            and not any(h in stripped for h in SHORT_COVER_HEDGES)
        ):
            issues.append(ReportLintIssue(
                severity="medium",
                code="short_cover_asserted",
                message="買い戻し・踏み上げを断定（空売り比率だけではポジションの解消は分からない）",
                line=stripped,
            ))

        if not in_checklist and _entity_flow_assertions(stripped):
            issues.append(ReportLintIssue(
                severity="medium",
                code="entity_flow_asserted",
                message="主体の売買を断定（日程・季節だけでは主体と方向は分からない。直接の証拠が無ければ保留）",
                line=stripped,
            ))

        if FABRICATED_NUMBER_PATTERN.search(stripped):
            issues.append(ReportLintIssue(
                severity="high",
                code="fabricated_number",
                message="入力に無い数値を「想定・仮定」で補っている可能性",
                line=stripped,
            ))

        if not in_checklist:
            for term in TECHNICAL_TERMS:
                if term in stripped and term not in (input_text or ""):
                    issues.append(ReportLintIssue(
                        severity="medium",
                        code="technical_not_in_input",
                        message=f"入力に無いテクニカル指標に依拠: {term}",
                        line=stripped,
                    ))
                    break

        if (
            stale_flow
            # 確認条件の欄は「揃ったデータが得られたら再評価する」と書く場所で、裏付けには使っていない
            # （dots の 9/24 レポートで誤検知した）
            and not in_checklist
            and any(t in stripped for t in FLOW_SUBJECT_TERMS)
            and any(t in stripped for t in EVIDENCE_TERMS)
            and "未確認" not in stripped
        ):
            issues.append(ReportLintIssue(
                severity="medium",
                code="stale_flow_as_evidence",
                message="鮮度注意の付いた投資主体別データを裏付けに使っています",
                line=stripped,
            ))

    return issues
