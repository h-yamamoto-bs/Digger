"""何についての資料か（業務の大分類 function と、その中の主題 subject）。

判定は判定の担当（`file_facets` の `function` / `subject`）に一本化する。整理側では語彙を持たず、facet を読んで
整理案で使う形にするだけ（第 2 回までの仮の語彙は外した。Codex 第 2 回・上流の方針）。

- 主題は、選んだ大分類と食い違わないもの（subject の値が `<function の値>_` で始まるもの）から点の高いものを選ぶ。
  食い違うものしか無ければ主題なし（大分類だけ）。
- 確からしさ：facet の点が `SURE` 以上なら high、未満なら low（画面で「要確認」）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import materials as M

SURE = 0.5          # 判定の担当の点（0〜1）でこれ以上なら確からしいとみなす


@dataclass(slots=True)
class Topic:
    function: str
    subject: str | None
    conf: str            # "high" | "low"
    reason: str
    function_key: str = ""
    # 分野の決め方（判定の担当の source）：folder＝自分の元のフォルダから／neighbor＝中身・まとまりで別のフォルダの
    # 分野へ／cluster＝中身だけで作った分野／そのほか（辞書・利用者など）
    function_src: str = ""
    # 主題の点が SURE 未満（判定の担当が「主題の名前がこのファイルを言い表さない・まとまりとのつながりが弱い」と
    # 見たもの）。置き場所を決める確からしさ（conf）とは分けて読む
    subject_weak: bool = False
    # 利用者の答え（digger/analyze/ask.py の質問）に由来する分野・主題か。判定の担当が file_facets の source を
    # "user" にした function・subject（docs/API.md の「利用者への質問」）。整理案はこれを崩さない
    user_function: bool = False
    user_subject: bool = False
    # 行き先の指定（source=user）か、名前の承認だけ（source=user:name）か。名前の承認は案件の寄せに譲る
    user_dest: bool = False
    recurring: bool = False

    @property
    def user(self) -> bool:
        return self.user_function or self.user_subject


def topic_of(m: M.Mat) -> Topic | None:
    fn = m.facets.get("function") if m.facets else None
    if not fn:
        return None
    f_v, f_lab, f_sc = max(fn, key=lambda t: t[2])
    subs = [s for s in (m.facets.get("subject") or []) if s[0].startswith(f_v + "_")]
    s_lab: str | None = None
    s_v = ""
    weak = False
    if subs:
        s_v, s_lab, s_sc = max(subs, key=lambda t: t[2])
        weak = s_sc < SURE
    # 置き場所の確からしさは分野（function）の点で見る。主題の点が低いことは subject_weak で別に伝える
    # （主題の点で置き場所を変えない。判定の担当の第 6 回の要望 1）
    sub = plain_subject(s_lab)
    fsrc = m.facet_src.get(("function", f_v), "")
    ssrc = m.facet_src.get(("subject", s_v), "") if sub else ""
    return Topic(f_lab or f_v, sub, "high" if f_sc >= SURE else "low", "判定の担当の分類", f_v,
                 fsrc, weak, fsrc in USER_SRCS, ssrc in USER_SRCS, USER_SRC in (fsrc, ssrc), ssrc == "recurring")


# 利用者の答えに由来する印（file_facets.source）。user＝行き先の指定（この資料をここへ）、user:name＝名前の承認
# （この名前は自分の分類、だけ）
USER_SRC = "user"
USER_NAME_SRC = "user:name"
USER_SRCS = (USER_SRC, USER_NAME_SRC)


_SERIAL = re.compile(r"\s*[（(]\d+[)）]$")


def plain_subject(label: str | None) -> str | None:
    """主題の名前の連番（「労使関係・労務管理（2）」）を外す（同じ名前の主題は 1 つのフォルダにする）。
    外した残りが中身を言わない語（その他・資料など）なら主題なし（大分類の直下に置く）。"""
    if not label:
        return None
    base = _SERIAL.sub("", label).strip()
    if not base or M.nfkc(base) in M.GENERIC_FOLDER:
        return None
    return base
