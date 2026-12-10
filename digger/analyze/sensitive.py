"""中身の形から見る「見せる相手が限られそうな資料」（file_facets の facet=sensitive。N7）。

いまは 1 種類：個人の情報の一覧（名簿・連絡先・個人の台帳）。表の見出しの行に「氏名」などの名前の列と、
個人に結びつく列（社員番号・住所・電話・メール・生年月日など）があり、その下に同じ形の行が何行も続く表。

語の一覧は一般の語だけ（どの組織の表にも出る列の名前）。データに固有の語は書かない。
- 名前の列だけ・業務の列だけの表（座席表・勤怠の様式・研修の申込欄）は当てない。
- 申込書・証明書のような 1 人分の欄（同じ形の行が続かない）や、名前の欄が空の様式は当てない。
- 点：個人に強く結びつく列（住所・生年月日・給与・健康など）があれば高め、番号・連絡先だけなら低め（0.5）。
  社内に配る一覧（内線・座席の列があり、個人の列が携帯・メールだけのもの）は当てない。名前・題名の語（名簿・連絡先・勤務表など）と表の組み合わせは named_list（点 0.5）。
"""
from __future__ import annotations

import re

from .normalize import nfkc

KIND_LABEL = {"personal_list": "個人の情報の一覧"}

# 名前の列（見出しのセルがこれと同じか、これで終わる：「氏名」「社員氏名」「名前」「フリガナ」）
_NAME_COLS = ("氏名", "名前", "フリガナ", "ふりがな", "カナ氏名", "name", "fullname")
# 個人に強く結びつく列（表の題に出ても当てる：「健康診断の受診状況」の下の氏名の表）
_STRONG_COLS = ("住所", "現住所", "自宅", "生年月日", "誕生日", "年齢", "性別", "個人番号", "マイナンバー",
                "口座", "振込先", "給与", "基本給", "年収", "月給", "時給", "扶養", "配偶者", "家族",
                "緊急連絡", "本籍", "血液型", "健康", "既往", "病歴", "保険証", "基礎年金", "免許証",
                "birth", "salary", "homeaddress")
# 個人を指す番号・個人の連絡先・人事の記録（1 つでも当てるが点は低め）
_WEAK_COLS = ("電話", "携帯", "tel", "メール", "mail", "e-mail", "email", "社員番号", "職員番号", "従業員番号",
              "学籍番号", "社員no", "社員コード", "職員コード", "社員id", "郵便番号", "〒", "入社日", "入社年月日",
              "雇用形態", "評価", "時間外", "残業", "phone", "mobile")

# 社内に配る一覧の列（内線の一覧・座席表）
_DIRECTORY_COLS = ("内線", "席番号", "座席")

MIN_ROWS = 3          # 見出しの下に続く同じ形の行（名前の欄と個人の列が埋まっているもの）
HEADER_SCAN = 15      # 見出しを探す先頭の行数
ROW_SCAN = 200        # 行を数える範囲
_ONLY_NUM = re.compile(r"^[\d\s\-.,/:()（）]*$")


def _norm(cell: str) -> str:
    return nfkc(cell).strip().lower().replace(" ", "").replace("　", "")


def _col_kind(cell: str) -> str | None:
    c = _norm(cell)
    if not c or len(c) > 12:
        return None
    if any(c == w or (not w.isascii() and c.endswith(w)) for w in _NAME_COLS):   # 英語は同じときだけ（company name）
        return "name"
    if any(w in c for w in _STRONG_COLS):
        return "strong"
    if any(w in c for w in _WEAK_COLS):
        return "weak"
    return None


def personal_list(text: str) -> tuple[str, float, list[str]] | None:
    """表の本文（行はタブかカンマで区切る）から「個人の情報の一覧」を見分ける。
    当たれば (種類, 点, 当たった列の見出し)。"""
    if not text:
        return None
    lines = text.split("\n", ROW_SCAN + HEADER_SCAN)[:ROW_SCAN + HEADER_SCAN]
    sep = "\t" if any("\t" in ln for ln in lines[:HEADER_SCAN]) else ","
    for hi in range(min(HEADER_SCAN, len(lines))):
        head = [c.strip() for c in lines[hi].split(sep)]
        if len(head) < 3:
            continue
        kinds = [_col_kind(c) for c in head]
        if "name" not in kinds:
            continue
        strong = [head[i] for i, k in enumerate(kinds) if k == "strong"]
        weak = [head[i] for i, k in enumerate(kinds) if k == "weak"]
        title = _norm(" ".join(lines[:hi]))
        title_hit = [w for w in _STRONG_COLS if not w.isascii() and w in title]
        if not strong and not weak and not title_hit:
            continue
        ni = kinds.index("name")
        pcols = [i for i, k in enumerate(kinds) if k in ("strong", "weak")]
        rows = 0
        for ln in lines[hi + 1:]:
            cs = ln.split(sep)
            if len(cs) < len(head) - 1 or len(cs) > len(head) + 1:
                if rows:
                    break   # 表の形が変わった（下の別の表・注記）
                continue
            nm = cs[ni].strip() if ni < len(cs) else ""
            if not nm or _ONLY_NUM.match(nm):
                continue   # 名前の欄が空（様式の空の行）・番号だけ
            if pcols and not any(i < len(cs) and cs[i].strip() for i in pcols):
                continue   # 個人の列が空（見出しだけ並べた様式）
            if not pcols and sum(1 for c in cs if c.strip()) < 2:
                continue
            rows += 1
        if rows < MIN_ROWS:
            continue
        if strong or title_hit:
            sc = 0.7 + 0.05 * min(len(strong) + len(weak) - (0 if strong else 1), 3)
        else:
            sc = 0.5 + 0.05 * min(len(weak) - 1, 2)
        sc = min(0.9, sc + (0.05 if rows >= 10 else 0.0))
        if not strong and not title_hit and any(any(w in _norm(c) for w in _DIRECTORY_COLS) for c in head):
            continue   # 社内に配る一覧（内線・座席の列がある。個人の列は携帯・メールだけ）は当てない
        return "personal_list", round(sc, 2), (strong + weak) or title_hit[:1]
    return None


# 名前・題名で「人の一覧」と分かる語（一般の語）。列が名前と業務だけの表（学生の連絡先・勤務表）を拾う
_ROSTER_WORDS = ("名簿", "連絡先", "連絡網", "住所録", "勤務表", "出勤簿")


def named_list(name: str, title: str, text: str) -> tuple[str, float, list[str]] | None:
    """名前か題名に人の一覧の語があり、本文が名前の列のある表（名前の欄が埋まった行が 3 行以上）なら「個人の情報の一覧」。
    点は低め（0.5）。表の形（personal_list）で当たらなかったものだけに使う。"""
    nm = _norm((name or "") + " " + (title or ""))
    words = [w for w in _ROSTER_WORDS if w in nm]
    if not words or not text:
        return None
    lines = text.split("\n", ROW_SCAN + HEADER_SCAN)[:ROW_SCAN + HEADER_SCAN]
    sep = "\t" if any("\t" in ln for ln in lines[:HEADER_SCAN]) else ","
    for hi in range(min(HEADER_SCAN, len(lines))):
        head = [c.strip() for c in lines[hi].split(sep)]
        kinds = [_col_kind(c) for c in head]
        if len(head) < 2 or "name" not in kinds:
            continue
        ni = kinds.index("name")
        rows = 0
        for ln in lines[hi + 1:]:
            cs = ln.split(sep)
            if len(cs) > len(head) + 1 or len(cs) <= ni or len(cs) < 2:
                if rows:
                    break   # 表の形が変わった（後ろの空の欄は書き出しで落ちるので、少ない方は許す）
                continue
            v = cs[ni].strip()
            if v and not _ONLY_NUM.match(v):
                rows += 1
        if rows >= MIN_ROWS:
            return "personal_list", 0.5, words[:1]
    return None
