"""フォルダごとに組み立てる整理案（第 2 期）。「どの階層も同じ軸で割る」方式をやめ、仕事の単位を核にする。

組み立て方（style）：
- `work`（業務を先）：何についての資料か（判定の担当の facet function → subject。`topics`）を背骨にする。主題の分からない資料は、
  元のフォルダのうち意味のある名前（部署名は業務の大分類に読み替える）を骨組みにし、置き場の資料を票で戻す。
- `dept`（今の部署の分け方を保つ）：元のフォルダのうち意味のある名前（部署・業務・案件・相手先・資料の種類）を骨組みにし、
  置き場（ダウンロード・デスクトップ・バックアップ・個人のフォルダ）にあった資料を、同じまとまり・番号・名前の語・
  文書の種類を手がかりに骨組みへ戻す。同じ番号の資料は形式を問わず 1 か所に、版違いも 1 か所に集める。
- `case`（案件を先）：`work` と同じ骨組みで、番号・名称でまとまる資料（案件・現場・顧客の件）を最上位に出す。
- `year`（年度を先）：最上位を年度にし、その下を `work` と同じ形にする。

どの組み立て方でも：
- 1〜2 件だけのフォルダは作らず親に置く（番号・名称のまとまりは例外）。中身を言わない名前（資料・その他・メモ）は使わない。
- 大きすぎるフォルダ（`folder_cap` 超）だけを、版違いのまとまり・文書の種類・年度のどれかで割る（フォルダごとに決める）。
- 最上位は多くても `compose_max_top` 個。小さい業務は「その他の業務」にまとめる。
- どこにも当てはまらない資料は「未整理」1 か所に寄せ、中を文書の種類で分ける。個人のフォルダの資料（業務の資料と
  分からないもの）と、システム・開発用のファイルは別の最上位に寄せる。

ノードのキーは (軸, 値) の並び。軸：`area`（業務の分野）・`unit`（その中のまとまり）・`case`（番号・名称）・
`series`（版違い）・`doctype`（文書の種類）・`fy`（年度）・`misc`（その他の業務）・`unsorted`（未整理）・
`personal`／`person`（個人の資料）・`system`（システム・開発用）・`loose`（置き場）。
修正ルール（plan_rules）は軸ごとの方式と同じ形で当てる（6.2。`too_fine` は親に戻す、`too_coarse` はそのフォルダだけを割る）。
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import materials as M
from . import topics as T
from ..analyze.textkit import party_key
from .facets import NONE, FileRec, Universe
from .propose import Key, Layout, NodeSpec, _rule_maps, finish_layout, key_from

STYLES = ("work", "case", "year", "dept")
STYLE_LABELS = {"external": "外部 AI の整理案", "work": "業務を先にした構成", "case": "案件・相手先を先にした構成", "year": "年度を先にした構成",
                "dept": "今の部署の分け方を保つ構成"}
STYLE_LEVEL = "@"          # levels_json の先頭がこれで始まる整理案は、この組み立て方で作る（"@work" など）

AXIS_LABELS = {
    "forms": "様式別", "template": "同じ様式",
    "area": "業務の分野", "unit": "業務の中のまとまり", "case": "番号・名称", "series": "版違い", "doctype": "文書の種類",
    "fy": "年度", "misc": "その他の業務", "unsorted": "未整理", "personal": "個人の資料", "person": "持ち主",
    "system": "システム・開発用", "loose": "元の置き場", "rest": "その他", "cases": "案件", "party": "相手先",
    "hold": "確認が要る理由", "sysdir": "元のフォルダ", "term": "共通の語", "tag": "共通のタグ", "sub": "元のフォルダの下の階層", "func": "業務の大分類", "subj": "主題",
    "external": "外部 AI のフォルダ", "user": "利用者が作ったフォルダ", "qualifier": "題名の補足",
}
UNSORTED_LABEL = "未整理（分類できなかった資料）"
PERSONAL_LABEL = "個人の資料"
SYSTEM_LABEL = "システム・開発用のファイル"
MISC_LABEL = "件数の少ない業務"
AREA_MARK = "（元のフォルダ）"
# OS・アプリの既定のフォルダ名と、同じ字の繰り返し（「aaa」）。名前として意味を持たない（第 18 回）
_DEFAULT_DIR = re.compile(r"新しいフォルダー?|new folder|無題(?:のフォルダー?)?|untitled(?: folder)?|名称未設定フォルダー?"
                          r"|(.)\1{2,}")
# それだけでは中身の分からない一般の名前（親の名前を補う）
VAGUE_NAMES = {"月次", "会議", "お知らせ", "連絡", "報告", "案内", "調査", "打合せ", "打ち合わせ", "資料", "メモ",
               "書類", "記録", "一覧", "共通", "その他", "参考", "雑件", "作業", "定例"}
REST_LABEL = "その他"

Path = tuple[tuple[str, str], ...]


# ------------------------------------------------------------------ 利用者に聞く判断（choices）
# 正解が 1 つに決まらない判断。整理案ごとに options_json.choices に持ち、作り直しのたびに当てる。
# 既定は組み立て方（@work など）から決まる（@work：分野で切る・案件の置き場は自動・年度の段なし・主題まで分ける）。
CHOICES: dict[str, dict[str, Any]] = {
    "top": {
        "question": "いちばん上のフォルダは、部署で分けますか、仕事の種類で分けますか",
        "description": "仕事の種類で分けると、部署をまたいで同じ種類の資料が 1 か所に集まります。部署で分けると、今の部署のフォルダのまま整えます。",
        "choices": [("function", "仕事の種類で分ける", "総務・経理・営業など、何の仕事の資料かで分けます"),
                    ("dept", "今の部署で分ける", "今ある部署のフォルダを残し、その中を整えます")],
    },
    "cases": {
        "question": "案件ごとのフォルダはどこに置きますか",
        "description": "見積・契約・報告など、同じ案件の資料は形式を問わず 1 つのフォルダに集めます。そのフォルダの置き場所を選びます。",
        "choices": [("auto", "おまかせ", "案件が多ければいちばん上に、少なければその仕事の種類のフォルダの中に置きます"),
                    ("top", "いちばん上に並べる", "案件のフォルダをいちばん上の 1 か所にまとめます"),
                    ("inside", "仕事の種類や部署の中に置く", "案件のフォルダを、その案件の仕事の種類（部署）のフォルダの中に置きます")],
    },
    "year": {
        "question": "年度ごとのフォルダを作りますか",
        "description": "名前や本文の日付から年度が分かる資料を、年度のフォルダに分けます。日付の分からない資料は更新日時から推します。",
        "choices": [("none", "作らない", "年度では分けません"),
                    ("top", "いちばん上を年度にする", "まず年度で分け、その中を仕事の種類で分けます"),
                    ("second", "仕事の種類の中を年度で分ける", "仕事の種類（部署）のフォルダの中を年度で分けます")],
    },
    "grain": {
        "question": "仕事の種類の中を、さらに細かく分けますか",
        "description": "細かく分けると「経理・財務／経費精算」のように探しやすくなり、フォルダの数は増えます。",
        "choices": [("fine", "細かく分ける", "仕事の種類の中を、何についての資料かでもう 1 段分けます"),
                    ("coarse", "分けない", "仕事の種類のフォルダの中にそのまま並べます（大きいフォルダだけ割ります）")],
    },
    # 定期の記録の一部の回が案件・相手先のフォルダに入るとき（Codex 第 5 回 中 9）
    "records": {
        "question": "定期の記録の一部の回が案件や相手先のフォルダに入るとき、どちらを優先しますか",
        "description": "日報・月次報告のような定期の記録は、ふだんは 1 か所に回の順で集めます。そのうちの回が番号のある案件や相手先の資料でもあるときの置き場所を選びます。",
        "choices": [("pin", "案件・相手先のフォルダに置く", "その回は案件・相手先のフォルダに置き、記録は分かれて置かれます（分かれた理由を表示します）"),
                    ("gather", "記録を 1 か所に集める", "その回も記録の場所へ移し、案件・相手先のフォルダからは外れます")],
    },
}


def default_choices(style: str) -> dict[str, str]:
    return {"top": "dept" if style == "dept" else "function", "cases": "top" if style == "case" else "auto",
            "year": "top" if style == "year" else "none", "grain": "fine", "records": "pin"}


def resolve_choices(style: str, choices: dict[str, str] | None) -> dict[str, str]:
    """組み立て方の既定に、利用者の選んだもの（正しい値だけ）を重ねる。"""
    out = default_choices(style)
    for k, v in (choices or {}).items():
        if k in CHOICES and v in {c[0] for c in CHOICES[k]["choices"]}:
            out[k] = v
    return out


def is_style(levels: list[str] | None) -> bool:
    return bool(levels) and str(levels[0]).startswith(STYLE_LEVEL)  # type: ignore[index]


def style_of(levels: list[str]) -> str:
    s = str(levels[0])[len(STYLE_LEVEL):]
    return s if s in STYLES or s == "external" else "work"


# ------------------------------------------------------------------ 組み立て
@dataclass
class Plan:
    paths: dict[int, Path]                       # place のファイル → フォルダのキー
    labels: dict[tuple[str, str], str]           # (軸, 値) → 表示名
    why: dict[tuple[str, str], str]              # (軸, 値) → なぜこのまとまりか（1 文）
    protected: set[tuple[str, str]] = field(default_factory=set)   # 小さくても残すもの（番号・名称）
    notes: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    leave: dict[int, str] = field(default_factory=dict)   # 元の場所に残すファイル → 理由（dev / personal）
    unsure: dict[int, str] = field(default_factory=dict)  # 確からしさの低い置き方（画面で「要確認」）→ 理由
    why_here: dict[int, str] = field(default_factory=dict)  # place のファイル → なぜここに置いたか（1 文）
    # 定期の記録の群の番号 → {name, count, places, files{file_id: 回}, split?（分かれた理由）}
    records: dict[int, dict[str, Any]] = field(default_factory=dict)
    # place のファイル → 見せるタグ（判定の担当のタグに、置き先の件・相手先・主題の名前と文書の種類を足したもの）
    tags: dict[int, list[str]] = field(default_factory=dict)


_BODY_TERM = re.compile(r"[一-龥ァ-ヶー]{2,8}")


def _body_terms(body: str | None) -> set[str]:
    """本文の頭 300 字の漢字・片仮名の語（表の見出し・書き出し）。"""
    if not body:
        return set()
    return set(_BODY_TERM.findall(M.nfkc(body[:300])))


def _mat_body_terms(m: M.Mat) -> list[str]:
    """本文の頭の語（並べたもの）。ファイルだけで決まるので、組み立てのたびに作らない。"""
    v = m.cache.get("body_terms")
    if v is None:
        v = m.cache["body_terms"] = sorted(_body_terms(m.body))
    return v


def _mat_words(m: M.Mat) -> list[str]:
    """名前の語（たたんで並べたもの）。"""
    v = m.cache.get("words")
    if v is None:
        v = m.cache["words"] = sorted(set(M.fold(x) for x in m.words))
    return v


def _whole_words(s: str) -> str:
    """語の途中で切れた名前（「食品残渣からの機」「微細気泡を用いた」）を、最後の名詞のまとまりまでに縮める。
    語の区切りは判定の担当の `jatext.tokens` を使う（判定の担当が名前を直すまでの守り）。"""
    s = (s or "").strip()
    if not s:
        return s
    try:
        from ..analyze import jatext
        toks = list(jatext.tokens(s))
    except Exception:
        return s
    if not toks:
        return s

    def trim(ts: list) -> list:
        while ts and ts[-1].pos == "他":
            ts = ts[:-1]
        return ts
    out = trim(toks)
    # 助詞の後の 1 文字の名詞（「からの機」の「機」）は、長い語が切れたものとみなして落とす
    if len(out) >= 2 and len(out[-1].surface) == 1 and out[-2].pos == "他":
        out = trim(out[:-1])
    if not out:
        return s
    text = M.nfkc(s)
    end = 0
    for t in out:
        i = text.find(t.surface, end)
        if i < 0:
            return s
        end = i + len(t.surface)
    return text[:end].strip()


def _norm_label(s: str) -> str:
    s = re.sub(r"（同じ様式）|（版違い）|\(同じ様式\)", "", s)
    return re.sub(r"\s+", " ", M.nfkc(s)).strip()


# 日付の分からない資料がこの件数以上あり、その更新日時の半分以上が 3 日の間にそろっていれば、更新日時を年度の
# 手がかりにしない（走査の直前の複製・移行の疑い）
MTIME_CLUSTER_MIN = 10

# 元のフォルダ名で割った段に使わない、置き場を表すだけの語（どの組織にもある名前）
GENERIC_DIR_WORDS = {"old", "new", "tmp", "temp", "backup", "copy", "download", "downloads", "work", "misc", "other",
                     "ダウンロード", "共有", "バックアップ", "コピー", "一時", "作業", "旧", "新しいフォルダー",
                     "新しいフォルダ", "デスクトップ", "保存", "整理", "受領", "受信", "送付", "提出", "作業中",
                     "未分類", "scan", "スキャン"}

_GENERIC_DIR_FOLDED = {M.fold(w) for w in M.GENERIC_FOLDER | GENERIC_DIR_WORDS}


def _strip_unit(name: str) -> str:
    return re.sub(r"(部|課|室|係)$", "", name)

# 案件の資料が業務の資料のこの割合（%）以上なら、案件をその組織の主な仕事として独立の最上位にする
MAIN_WORK_PCT = 10
# 案件がこの数以上あれば、割合を問わず案件を独立の最上位にする
MAIN_WORK_CASES = 6


# 利用者が「この束は 1 つの件」と答えた件（file_facets の project の行で value が "u:" で始まり source=user）。
# 番号の案件と同じく案件の最上位に件のフォルダとして置き、名前は答えの名前（label）
USER_CASE = "u:"


class Composer:
    def __init__(self, u: Universe, mats: dict[int, M.Mat], style: str, rules: list[dict],
                 choices: dict[str, str] | None = None):
        self.u = u
        self.mats = mats
        self.style = style
        self.choices = resolve_choices(style, choices)
        self.s = u.settings
        self.cap = int(self.s["folder_cap"])
        self.min_folder = int(self.s.get("compose_min_folder", 3))
        # 指定された案件へ移した資料を数から引くと、無関係な残りの資料まで親に吸収してしまう。
        self.case_departures: Counter[Path] = Counter()
        self.min_subject = min(self.min_folder, int(self.s.get("compose_min_subject_folder", 2)))
        self.max_top = int(self.s.get("compose_max_top", 15))
        self.labels: dict[tuple[str, str], str] = {}
        self.why: dict[tuple[str, str], str] = {}
        self.protected: set[tuple[str, str]] = set()
        self.recurring_nodes: set[tuple[str, str]] = set()
        self.notes: list[str] = []
        self.leave: dict[int, str] = {}       # 整理案に入れず元の場所に残すファイル → 理由（dev / personal）
        self.system_mode = str(self.s.get("compose_system", "leave"))
        self.personal_mode = str(self.s.get("compose_personal", "separate"))
        self.rules = rules
        self.unsure: dict[int, str] = {}
        self.case_words: dict[str, str] = {}
        self.year_src: dict[int, str] = {}
        self.unsure_at: dict[int, Path] = {}   # 要確認の理由を付けたときの置き場所
        self._unsure_text: dict[int, str] = {}
        self.topics = self.choices["top"] != "dept"
        # 定期の記録を案件・相手先のフォルダより優先する（records=gather）。移した件数は notes に出す
        self.RECORD_OVER_PIN = self.choices.get("records") == "gather"
        self.record_unpinned = 0
        self.forced: set[Key] = set()
        self.forced_rule: dict[Key, int] = {}
        for r in rules:
            if r["kind"] == "force_split":
                try:
                    fk = key_from((r.get("payload") or {}).get("key"))
                except (TypeError, ValueError):
                    continue
                self.forced.add(fk)
                self.forced_rule[fk] = int(r["id"])
        self.split_done: set[Key] = set()      # 「まとめすぎ」で割ったフォルダ
        self.user_nodes: set[tuple[str, str]] = set()   # 利用者の答えに由来する分野・主題のフォルダ
        self.top_origin = ""

    # ---------------------------------------------------------------- 1. 元の場所からの骨組み
    def _slot(self, m: M.Mat) -> tuple[str, ...]:
        return tuple(k for _lab, k in m.comps[:3])

    def initial(self) -> tuple[dict[int, tuple[str, ...]], dict[int, str]]:
        """ファイル → 元の場所の骨組み（意味のあるフォルダ名の鍵の並び）と、手がかりの強さ。"""
        slot: dict[int, tuple[str, ...]] = {}
        strength: dict[int, str] = {}
        area_files: Counter[str] = Counter()
        for f in self.u.placeable():
            m = self.mats[f.id]
            sl = self._slot(m)
            slot[f.id] = sl
            if sl:
                for i in range(1, len(sl) + 1):
                    lab = m.comps[i - 1][0]
                    self.seg_label.setdefault(sl[:i], Counter())[lab] += 1
            strength[f.id] = "none" if not sl else ("weak" if m.weak else "strong")
            if sl and not m.weak:
                area_files[sl[0]] += 1
        # 控え・置き場の下の名前でも、強い手がかりの業務と同じ名前なら強いものとして扱う
        for fid, sl in slot.items():
            if strength[fid] == "weak" and sl and area_files.get(sl[0], 0) >= 3 and not self.mats[fid].personal:
                strength[fid] = "medium"
        return slot, strength

    # ---------------------------------------------------------------- 2. 手がかりの票
    def build_index(self, keys: dict[int, list[tuple[str, str]]]) -> None:
        """置き場の決まった資料（keys：ファイル → 置き場）から、置き場ごとの手がかりの索引を作る。"""
        Ix = dict[str, Counter[Path]]
        self.ix_group: dict[tuple[str, str], Counter[Path]] = defaultdict(Counter)
        self.ix_id: Ix = defaultdict(Counter)
        self.ix_word: Ix = defaultdict(Counter)
        self.ix_doctype: Ix = defaultdict(Counter)
        self.ix_body: Ix = defaultdict(Counter)
        for fid, p in keys.items():
            sl: Path = tuple(p[:2])
            if not sl:
                continue
            f = self.u.files[fid]
            m = self.mats[fid]
            for ax in ("case", "series", "template", "term"):
                v = f.values.get(ax, NONE)
                if v != NONE:
                    self.ix_group[(ax, v)][sl] += 1
            for k, _d in m.ids:
                self.ix_id[k][sl] += 1
            for w in _mat_words(m):
                self.ix_word[w][sl] += 1
            if m.doctype:
                self.ix_doctype[m.doctype][sl] += 1
            for w in _mat_body_terms(m):
                self.ix_body[w][sl] += 1
        self.slot_words: dict[Path, set[str]] = {}
        for sl in {tuple(p[:2]) for p in keys.values() if p}:
            ws: set[str] = set()
            for i in range(1, len(sl) + 1):
                x = sl[i - 1]
                labs = list(self.seg_label.get(tuple(x[1].split("/")), Counter())) if x[0] in ("area", "unit") \
                    else [self.labels.get(x, "")]
                for lab in labs:
                    if not lab:
                        continue
                    ws |= {M.fold(w) for w in M.words_of(lab + ".x")}
                    ws.add(M.fold(lab))
            self.slot_words[sl] = ws
        # 語 → その語を名前に持つ置き場（未配置の資料ごとに全部の置き場を見ない。Codex 第 2 回 2 章）
        self.word_slots: dict[str, list[Path]] = defaultdict(list)
        for sl, ws in self.slot_words.items():
            for w in ws:
                self.word_slots[w].append(sl)

    def vote(self, f: FileRec) -> tuple[Path | None, float, list[str]]:
        m = self.mats[f.id]
        score: dict[Path, float] = defaultdict(float)
        why: dict[Path, list[str]] = defaultdict(list)

        def add(c: Counter, w: float, reason: str) -> None:
            tot = sum(c.values())
            if not tot:
                return
            for sl, n in c.items():
                score[sl] += w * n / tot
                if reason not in why[sl]:
                    why[sl].append(reason)

        for ax, wt, reason in (("series", 3.0, "版違い"), ("case", 3.0, "同じ番号・名称"), ("template", 1.0, "同じ様式"),
                               ("term", 1.5, "名前の語")):
            v = f.values.get(ax, NONE)
            if v != NONE and (ax, v) in self.ix_group:
                add(self.ix_group[(ax, v)], wt, reason)
        for k, _d in m.ids:
            if k in self.ix_id:
                add(self.ix_id[k], 2.0, "同じ番号")
        # 語の順で点の足し方（と本文の語の上限）が変わらないよう、並べてから数える
        for w in _mat_words(m):
            c = self.ix_word.get(w)
            if c and sum(c.values()) >= 2 and len(c) <= 4:
                add(c, 1.0, "名前の語")
            for sl in sorted(self.word_slots.get(w, ()) if len(w) >= 2 else ()):
                score[sl] += 1.5
                if "フォルダの名前" not in why[sl]:
                    why[sl].append("フォルダの名前")
        # 本文の頭（表の見出しなど）の語：書き出しの同じ資料（同じ出力の CSV・同じ種類の表）がある置き場へ
        bw = 0.0
        for w in _mat_body_terms(m):
            c = self.ix_body.get(w)
            if c and sum(c.values()) >= 2 and len(c) <= 3 and bw < 3.0:
                add(c, 0.5, "本文の書き出し")
                bw += 0.5
        if m.doctype and m.doctype in self.ix_doctype:
            c = self.ix_doctype[m.doctype]
            top = c.most_common(1)[0]
            if top[1] >= 3 and top[1] / sum(c.values()) >= 0.6:
                add(Counter({top[0]: top[1]}), 1.0, "文書の種類")
        if not score:
            return None, 0.0, []
        # 業務の分野で集計してから、その中のまとまりを選ぶ
        by_area: dict[tuple[str, str], float] = defaultdict(float)
        for sl, sv in score.items():
            by_area[sl[0]] += sv
        ranked = sorted(by_area.items(), key=lambda t: (-round(t[1], 9), t[0])) + [(("", ""), 0.0)]
        a1, v1 = ranked[0]
        v2 = ranked[1][1]
        if v1 < 2.0 or v1 < 1.5 * v2:
            return None, v1, []
        best = max((sl for sl in score if sl[0] == a1), key=lambda sl: (score[sl], -len(sl)))
        if score[best] < 0.5 * v1:
            best = (a1,)
        return best, v1, why.get(best, [])

    # ---------------------------------------------------------------- 本体
    def run(self, *, details: bool = True) -> Plan:
        self.seg_label: dict[tuple[str, ...], Counter[str]] = {}
        slot, strength = self.initial()
        place: dict[int, list[tuple[str, str]]] = {}
        moved_by: dict[int, list[str]] = {}
        files = self.u.placeable()
        pending: list[FileRec] = []
        topic: dict[int, T.Topic] = {}
        if self.topics:
            for f in files:
                if not self.mats[f.id].system:
                    t = T.topic_of(self.mats[f.id])
                    if t is not None:
                        topic[f.id] = t
        elif self.USER_ANSWERS:
            # 部署で分ける案でも、利用者の答えに由来する分野・主題の資料はその答えに置く
            for f in files:
                if not self.mats[f.id].system:
                    t = T.topic_of(self.mats[f.id])
                    if t is not None and t.user:
                        topic[f.id] = t
        self.topic = topic
        self.area_function = self._area_functions(slot, strength, topic)
        for f in files:
            m = self.mats[f.id]
            if m.system:
                if self.system_mode == "leave":
                    self.leave[f.id] = "dev"
                    continue
                # 別の最上位へ。元のフォルダの構成をそのまま写す（プログラムの構成を崩さないため）
                dirs = f.rel_path.split("/")[:-1]
                place[f.id] = [("system", "_")] + [("sysdir", "/".join(dirs[:i + 1])) for i in range(len(dirs))]
                for i in range(len(dirs)):
                    self.labels[("sysdir", "/".join(dirs[:i + 1]))] = dirs[i]
                    self.why[("sysdir", "/".join(dirs[:i + 1]))] = "元のフォルダの構成のままです"
                    self.protected.add(("sysdir", "/".join(dirs[:i + 1])))
                continue
            t = topic.get(f.id)
            sure_slot = strength[f.id] in ("strong", "medium")
            # 大分類だけ（主題なし）の判定では、元の部署のフォルダにある資料は動かさない（置き場・個人のフォルダの
            # 資料だけ大分類へ戻す）
            user = self.USER_ANSWERS and t is not None and t.user
            if t is not None and (user or (t.subject or not sure_slot)):
                # 何についての資料かが分かる：元の場所（部署・置き場・個人のフォルダ）を問わず主題へ
                place[f.id] = self._topic_path(t)
                if t.conf != "high":
                    self.unsure[f.id] = (f"題名「{t.subject}」は一致しますが、業務の分野を特定できなかったため"
                                         if t.recurring and t.subject else
                                         f"「{t.subject or t.function}」の資料と見た手がかりが弱いため")
                elif t.subject_weak and t.subject:
                    # 主題の名前がこのファイルを言い表さない（受け皿に入った）：置き場所は変えずに要確認にする
                    self.unsure[f.id] = (f"「{t.subject}」の資料と見ましたが、名前や中身がこの主題のほかの資料と"
                                         "あまり似ていないため")
            elif sure_slot:
                place[f.id] = self._place_slot(slot[f.id])
            else:
                pending.append(f)
        known = self._known_titles(pending) if self.recurring_nodes else {}
        self.build_index({fid: p for fid, p in place.items() if p[0][0] != "system"})
        for f in pending:
            if f.id in known:
                matched = known[f.id]
                place[f.id] = self._topic_path(matched)
                self.unsure[f.id] = f"同じ題名「{matched.subject}」が集まる場所に寄せましたが、業務の分野を確認できないため"
                continue
            best, _sc, why = self.vote(f)
            if best is not None:
                place[f.id] = list(best)
                moved_by[f.id] = why
                if self.topics:
                    self.unsure[f.id] = "近い資料（" + "・".join(why[:3] or ["名前"]) + "）に寄せたため"
            elif strength[f.id] == "weak" and slot[f.id] and not self.mats[f.id].personal:
                place[f.id] = self._place_slot(slot[f.id])
            elif not self.topics and (dest := self._dept_for(f, slot, strength)) is not None:
                # 部署で分ける案：部署のフォルダの外（置き場・ダウンロードなど）の資料は、同じ業務の資料が
                # 多くある部署のフォルダへ寄せる（未整理を増やさない）
                place[f.id], fn = dest
                self.unsure[f.id] = f"「{fn}」の資料が多くある部署のフォルダに寄せたため"
            else:
                place[f.id] = self._leftover(f)
        files = [f for f in files if f.id in place]
        self._snap_unsure(place)
        self._cases(files, place)
        self._snap_unsure(place)
        self._party_folders(files, place)
        self._snap_unsure(place)
        self._series(files, place)
        self._separate_periods(files, place)
        self._snap_unsure(place)
        self._small_areas(files, place)
        # 以降は票を使わない。次の集計中に全件分の索引と仮の配置を併せて持たない。
        del self.ix_group, self.ix_id, self.ix_word, self.ix_doctype, self.ix_body
        del self.slot_words, self.word_slots, slot, strength
        # 個人の資料が少なければ別の最上位を作らず未整理へ（1〜2 件の最上位を作らない）。持ち主が 1 人なら
        # 持ち主のフォルダは作らない
        per = [fid for fid, p in place.items() if p and p[0][0] == "personal"]
        if len({tuple(place[fid][:2]) for fid in per}) == 1:
            for fid in per:
                place[fid] = [("personal", "_")]
        if 0 < len(per) < self.min_folder and self.personal_mode != "leave":
            for fid in per:
                place[fid] = [("unsorted", "_")]
        if self.personal_mode == "leave":
            self._leave_personal(place)
        tree = self._normalize(place)
        del place
        if self.choices["year"] == "top":
            tree = self._by_year(tree)
        elif self.choices["year"] == "second":
            tree = self._by_year(tree, depth=1)
        elif self.style == "case":
            tree = self._case_first(tree)
        # 「件数の少ない業務」が 1〜2 件だけなら作らず未整理へ（1〜2 件の最上位を作らない）
        misc = [fid for fid, p in tree.items() if p and p[0] == ("misc", "_")]
        if 0 < len(misc) < self.min_folder:
            for fid in misc:
                tree[fid] = (("unsorted", "_"),)
        # 名前を決めて仕上げてから（利用者が画面で見るフォルダの道筋にしてから）直しの記録を当てる。
        # 直しの記録は画面で見たフォルダの道筋で書かれているので、仕上げ前の道筋に当てると、仕上げで縮んだ・
        # まとまったフォルダの下の直しが当たらない
        self._label_all(tree)
        self.untidy = tree             # 仕上げ前の道筋（確かめる用）
        tree = self._finish_names(tree)
        tree = self._one_place_per_name(tree)
        self._gather_forms(tree)
        tree = self._forced_split_after(tree)
        tree = self._apply_rules(tree)
        self.used |= {self.forced_rule[k] for k in self.split_done if k in self.forced_rule}
        self._label_all(tree)
        if self.READABLE_NAMES:
            self._readable_names(tree)
        tree = self._merge_party_name(tree)
        if self.leave:
            n_dev = sum(1 for v in self.leave.values() if v == "dev")
            n_per = len(self.leave) - n_dev
            if n_dev:
                self.notes.append(f"プログラム・開発用のファイル {n_dev} 件は、フォルダの構成が崩れないよう元の場所に残します")
            if n_per:
                self.notes.append(f"個人のフォルダの資料 {n_per} 件は、設定により元の場所に残します")
        for fid in tree:
            if self.topics and self.mats[fid].unread and fid not in self.unsure:
                self.unsure[fid] = "本文を読めず、名前と元の場所だけから置き場所を決めたため"
        # 要確認の理由は、実際に置いた場所について書く：理由を付けたときの置き場所が、最後の置き場所に
        # 残っていなければ（あとで小さい業務の分野から動かした等）、置き場所の手がかりが弱いという理由にする
        for fid, at in self.unsure_at.items():
            fin = tree.get(fid)
            if fin and fid in self.unsure and not (set(at) & set(fin)) and \
                    not ({M.fold(self._seg_text(x)) for x in at} & {M.fold(self._seg_text(x)) for x in fin}) and \
                    not ({M.fold(x[1]) for x in at} & {M.fold(x[1]) for x in fin}):
                self.unsure[fid] = "置き場所の手がかり（名前・内容・元の場所）が弱いため"
        self._func_whys(tree)
        unsure = {fid: r for fid, r in self.unsure.items()
                  if fid in tree and tree[fid] and tree[fid][0][0] not in ("unsorted", "personal", "system")}
        self._members: dict[Path, list[int]] = defaultdict(list)
        for fid, pp in tree.items():
            self._members[pp].append(fid)
        self._folder_words: dict[Path, dict[str, Counter[str]]] = {}
        # 主題・分野に置いたのに、同じフォルダのほかの資料と共通する手がかり（まとまり・名前・題名・本文の語）が
        # 1 つも無いものは要確認にする（中身と合わない置き場所を見つけやすくする。Q5・N2）
        if self.topics:
            for fid, pp in tree.items():
                t = self.topic.get(fid)
                if fid in unsure or t is None or not any(ax in ("subj", "func") for ax, _v in pp) \
                        or any(ax in ("case", "party", "series") for ax, _v in pp) or len(self._members.get(pp, [])) < 2:
                    continue
                # 元のフォルダ（置き場でない）にそのまま残る資料は、元の場所が手がかりなので除く
                if t.function_src == "folder" and not self.mats[fid].weak:
                    continue
                if not any(self._cues(fid, pp)):
                    unsure[fid] = "同じフォルダのほかの資料と共通する手がかり（名前・題名・本文の語、版違い・様式）が無いため"
        # 比較にも要確認の件数は必要。保存する案だけに、表示用の理由・回の順・タグを作る。
        why_here = {fid: self._why_here(fid, p, unsure.get(fid)) for fid, p in tree.items()} if details else {}
        records = self._record_places(tree) if details else {}
        file_tags = self._file_tags(tree) if details else {}
        return Plan(paths=tree, labels=self.labels, why=self.why, protected=self.protected, notes=self.notes,
                    stats={"moved": len(moved_by), "unsure": len(unsure), "top_origin": self.top_origin,
                           "year_sources": dict(Counter(self.year_src[fid] for fid in tree if fid in self.year_src))},
                    leave=dict(self.leave), unsure=unsure,
                    why_here=why_here, records=records, tags=file_tags)

    def _gather_forms(self, tree: dict[int, Path]) -> None:
        """年度・案件の振り分けの後で、記入内容の違う同じ様式を一か所に置く。

        手で指定した配置は後から適用する。系列・定期記録の一部だけを動かさず、
        個人の資料やプログラム用のフォルダを横断しない。
        """
        related: dict[tuple[str, str], set[str]] = defaultdict(set)
        by_form: dict[str, list[int]] = defaultdict(list)
        for fid, path in tree.items():
            f = self.u.files[fid]
            form = f.values.get("template", NONE)
            m = self.mats[fid]
            if m.system or m.origin in ("facet", "path") or (m.project and m.project[0].startswith("u:")) or any(
                    x in self.user_nodes or x[0] in ("personal", "system") for x in path):
                form = NONE
            for axis in ("series", "record"):
                key = f.values.get(axis, NONE)
                if key != NONE:
                    related[axis, key].add(form)
            if form != NONE:
                by_form[form].append(fid)
        # 既に同じ場所でも、複数の様式が混じっていればそれぞれを区別する。
        forms_at: dict[Path, set[str]] = defaultdict(set)
        for form, members in by_form.items():
            group = self.u.groups.get(("template", form), {})
            if len(members) >= 2 and (group.get("status") == "confirmed" or group.get("same_layout")):
                for fid in members:
                    forms_at[tree[fid]].add(form)
        for form, members in by_form.items():
            leaf = ("template", form)
            group = self.u.groups.get(leaf, {})
            # 見出しの部分一致や、空欄のひな形との類似だけでは案件を分断しない。
            # 利用者が確定した様式と、欄の配置まで一致した様式を優先する。
            if group.get("status") != "confirmed" and not group.get("same_layout"):
                continue
            ids = [fid for fid in members if all(
                len(related.get((axis, self.u.files[fid].values.get(axis, NONE)), ())) <= 1
                for axis in ("series", "record"))]
            if len(ids) < 2:
                continue
            paths = {tree[fid] for fid in ids}
            if (len(paths) == 1 and tree[ids[0]][0][0] not in ("unsorted", "misc")
                    and len(forms_at[tree[ids[0]]]) <= 1):
                continue  # 既に同じ場所。自動で小さな階層を増やさない
            pinned = {x for path in paths for x in path if x[0] in ("case", "party")}
            if group.get("status") != "confirmed" and len(pinned) == 1:
                continue  # 一部だけが特定の案件・相手先に結び付くときは、その根拠を優先する
            label = self.u.label(*leaf).removesuffix("（同じ様式）").strip() or "同じ様式の書類"
            # 共通の業務や部署は残す。複数の年度・案件にまたがる組を一社だけの下には置かない。
            common = list(tree[ids[0]][:2])
            if len(paths) == 1 and len(forms_at[tree[ids[0]]]) > 1:
                common = common[:1]  # 混在していた分類名を重ねず、同じ親の下に様式を並べる
            for fid in ids[1:]:
                while common and tuple(common) != tree[fid][:len(common)]:
                    common.pop()
            if common and common[0][0] in ("unsorted", "misc", "hold", "rest"):
                common.clear()
            while common and (common[-1][0] in ("hold", "rest", "misc") or
                              M.fold(self._seg_text(common[-1])) == M.fold(label)):
                common.pop()
            if not common and self.choices["year"] == "top":
                top = ("fy", "shared")
                self.labels[top] = "年度共通の様式"
                self.why[top] = "複数の年度や年度不明の書類を、様式ごとにまとめました"
                common.append(top)
            if not common:
                top = ("forms", "_")
                self.labels[top] = "様式別"
                self.why[top] = "案件や年度をまたぐ書類を、共通の様式ごとにまとめました"
                common.append(top)
            target = (*common, leaf)
            self.labels[leaf] = label
            self.why[leaf] = f"同じ様式の「{label}」を一緒に置きました。記入内容が違う書類はそれぞれ残します"
            mixed = len({x for fid in ids for x in tree[fid] if x[0] in ("case", "party") and x not in common}) > 1
            for fid in ids:
                tree[fid] = target
                if mixed:
                    self.unsure[fid] = "同じ様式ですが、複数の案件や相手先の書類を含むため"
                    self.unsure_at[fid] = target

    def _leave_personal(self, place: dict[int, list[tuple[str, str]]]) -> None:
        """個人のフォルダの資料は、主題・票・案件で業務の側に寄せたものも含めて元の場所に残す（Codex 第 2 回 2 章）。"""
        for fid, p in list(place.items()):
            if not p:
                continue
            if self.PERSONAL_BY_ORIGIN:
                # 実行の前の確認の「個人の資料」と同じ集合（digger.personal.origin。Codex 第 27 回 中3）。
                # 調査の対象そのものが個人の置き場（source="root"）のときは置き方を変えない（全部が残ってしまうため。
                # 案の要約の root_personal で知らせる）
                if self.mats[fid].origin in ("facet", "path"):
                    self.leave[fid] = "personal"
                    del place[fid]
                elif p[0][0] == "personal":
                    place[fid] = [("unsorted", "_")]   # 個人由来でない（名前の形だけで持ち主を推した）資料
            elif p[0][0] == "personal" or self.mats[fid].personal:
                self.leave[fid] = "personal"
                del place[fid]

    # ---------------------------------------------------------------- 見せるタグ（第 12 回）
    # 見せるタグ（第 12 回。v1.3 で a〜f・dev を測って決めた。review/progress_plan.md 第 12 回）
    # - 置き先の件（番号・相手先を除いた件名）・相手先の名前（TAG_FOLDER_AXES）を、その下の資料のタグにも付ける。
    #   主題の名前も付けると参照の主題の語と合わず下がった。
    # - 書類ごとの番号（ほかの資料に出ない番号）もタグにする（外すと下がった）。
    # - 年度のタグ（period）は、名前・題名にその年が出るものだけ付ける。
    # - 本文だけから取った話題のタグ（topic:body）は、ほかのタグが TAG_BODY 個以上あれば付けない。
    # 試して外したもの（第 12・16 回）：文書の種類・タグの無い資料への代わりの 1 語・性質（facet）の名前・ファイル名の
    # 区切りの語を足す形。どれも平均が下がるか同じだった。
    TAG_FOLDER_AXES = ("case", "party")
    TAG_BODY = 1
    # 番号の無い事柄（project の e:）の名前もタグにするか（False で付けない。表示の設定の候補。第 15 回）
    TAG_EVENT = True
    TAG_LIMIT = 6
    # 付けたファイルがタグのあるファイルの半分を超える置き先の名前は付けない（絞り込みに使えないため）
    TAG_BROAD = 0.5

    def _file_tags(self, tree: dict[int, Path]) -> dict[int, list[str]]:
        folder_df: Counter[str] = Counter()
        fold_tags: dict[int, list[str]] = {}
        for fid, p in tree.items():
            ts: list[str] = []
            for x in p:
                if x[0] in self.TAG_FOLDER_AXES:
                    lab = _norm_label(self.labels.get(x) or x[1]).replace(AREA_MARK, "")
                    lab = re.sub(r"\s*[（(]\d+[)）]$", "", lab).strip()
                    if x[0] == "case":
                        # 案件のフォルダ名は「番号 件名」：番号・相手先はほかのタグにあるので件名だけ
                        m0 = self.mats.get(fid)
                        drop = {M.fold(v) for v in ((m0.project[1] if m0 and m0.project else ""),
                                                    (m0.party if m0 else "") or "", x[1]) if v}
                        lab = " ".join(w for w in lab.split() if M.fold(w) not in drop
                                       and not re.search(r"\d", w)).strip()
                    if lab and not self._unreadable_label(lab, []):
                        ts.append(lab)
            fold_tags[fid] = ts
            for t in set(ts):
                folder_df[t] += 1
        n = max(1, len(tree))
        out: dict[int, list[str]] = {}
        for fid, p in tree.items():
            m = self.mats.get(fid)
            if m is None:
                continue
            f = self.u.files[fid]
            name_title = M.fold(f.name + " " + (m.title or ""))
            base: list[str] = []
            for t, src in zip(m.tags, m.tag_src):
                if src.startswith("period:"):
                    y = re.search(r"\d{4}", t)
                    if not y or y.group(0) not in name_title:
                        continue
                base.append(t)
            if self.TAG_BODY:
                others = [t for t, src in zip(m.tags, m.tag_src) if not src.startswith("topic:body")]
                if len(others) >= self.TAG_BODY:
                    body = {t for t, src in zip(m.tags, m.tag_src) if src.startswith("topic:body")}
                    base = [t for t in base if t not in body]
            proj = [m.project[1]] if m.project and (self.TAG_EVENT or not m.project[0].startswith("e:")) else []
            pre = proj + ([m.party] if m.party else [])
            extra = [t for t in fold_tags.get(fid, []) if folder_df[t] <= self.TAG_BROAD * n]
            ts = _uniq_tags(pre + list(m.states) + extra + base)
            out[fid] = ts[:self.TAG_LIMIT]
        return out

    def _record_places(self, tree: dict[int, Path]) -> dict[int, dict[str, Any]]:
        """定期の記録の群（群の番号 → 件数・置き場所の数・分かれた理由）。資料ごとの群と回は facets の割り当て
        （群の番号の小さい方）をそのまま使い、プレビューもこれを読む（Codex 第 5 回 低 2）。
        回が案件・相手先のフォルダなど別々の場所に分かれたときは、その理由の文を付ける（中 9）。"""
        out: dict[int, dict[str, Any]] = {}
        spots: dict[int, Counter[Path]] = defaultdict(Counter)
        pinned: Counter[int] = Counter()
        for f in self.u.files.values():
            b = f.basis.get("record")
            if not isinstance(b, dict) or f.values.get("record", NONE) == NONE:
                continue
            gid = int(b.get("group") or 0)
            g = out.setdefault(gid, {"name": _norm_label(self.u.labels.get(("record", f.values["record"]))
                                                         or f.values["record"][2:]),
                                     "count": int(b.get("count") or 0), "places": 0, "files": {}})
            g["files"][f.id] = b.get("order")
            p = tree.get(f.id)
            if p is None:
                continue
            spots[gid][p] += 1
            if any(ax in ("case", "party") for ax, _v in p):
                pinned[gid] += 1
        for gid, g in out.items():
            g["places"] = len(spots[gid])
            if g["places"] > 1:
                np = pinned[gid]
                g["split"] = (f"全 {g['count']} 回のうち {np} 回は案件・相手先のフォルダの資料でもあるため、そちらに置きました"
                              "（「定期の記録を 1 か所に集める」を選ぶと 1 か所にまとめます）" if np else
                              f"全 {g['count']} 回が {g['places']} か所に分かれています（元の場所に残す資料・個人の資料などを含むため）")
        return out

    # 番号だけの名前（記号・数字・英字の符号）
    _CODE_ONLY = re.compile(r"^[0-9A-Za-z０-９Ａ-Ｚａ-ｚ\-_.#／/ ]+$")

    def _party_name(self, label: str, mem: Iterable[int]) -> str:
        """相手先の表示名。判定の担当の名前が番号だけ（元のフォルダは「〈番号〉_〈名前〉」）なら、元のフォルダ名から
        名前を補い、番号は添える（「東雲物流（1203）」）。名前が見つからなければそのまま。"""
        lab = M.nfkc(label).strip()
        if not lab or not self._CODE_ONLY.match(lab) or not re.search(r"[0-9０-９]", lab):
            return label
        pat = re.compile(r"^" + re.escape(lab) + r"[\s_\-・.:：]+(.+)$", re.I)
        names: Counter[str] = Counter()
        for fid in mem:
            for comp in self.u.files[fid].rel_path.split("/")[:-1]:
                mm = pat.match(M.nfkc(comp).strip())
                if mm and mm.group(1).strip():
                    names[mm.group(1).strip()] += 1
        if not names:
            return label
        return f"{names.most_common(1)[0][0]}（{lab}）"

    def _func_whys(self, tree: dict[int, Path]) -> None:
        """業務の分野（func）のフォルダの理由を、その分野がどう作られたかに合わせて書く（N1）：元のフォルダ（部署・
        業務）から作った分野か、中身のまとまりから作った分野か。判定の担当の source（folder・neighbor・cluster）で数える。"""
        by: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        for fid, p in tree.items():
            x = next((y for y in p if y[0] == "func"), None)
            if x is None:
                continue
            t = self.topic.get(fid)
            src = t.function_src if t is not None and t.function == x[1] else "folder"
            by[x][src or "other"] += 1
        origin: Counter[str] = Counter()
        for x, c in by.items():
            n = sum(c.values())
            lab = self.labels.get(x, x[1]).replace(AREA_MARK, "")
            own, moved, made = c.get("folder", 0), c.get("neighbor", 0), c.get("cluster", 0)
            if own + moved >= made and own + moved * 2 >= n:
                origin["folder"] += n
                if moved:
                    self.why[x] = (f"元のフォルダ「{lab}」をもとにした分野です。そこにあった資料 {own} 件に、ほかの場所に"
                                   f"あった資料のうち中身が近い {moved} 件を加えました")
                else:
                    self.why[x] = f"元のフォルダ「{lab}」にあった資料の分野です"
            else:
                origin["content"] += n
                self.why[x] = (f"名前・題名・本文の近い資料を集めた「{lab}」の分野です。元の部署や置き場は問いません")
        # いちばん上の分野が主に元のフォルダから作られたか（質問の言い方を合わせる）
        self.top_origin = "folder" if origin["folder"] >= origin["content"] and origin["folder"] else \
            ("content" if origin["content"] else "")

    def _finish_names(self, tree: dict[int, Path]) -> dict[int, Path]:
        """名前の仕上げ：一般の名前に親の名前を補い（Q8）、最上位の元のフォルダに印を付け、親と同じ名前の子・
        同名の兄弟を片付ける。"""
        # 中身を言わない一般の名前（「月次」「会議」「お知らせ」）のフォルダは、親の名前を補う（Q8）
        done: set[tuple[str, str]] = set()
        for tp in tree.values():
            for i in range(1, len(tp)):
                x = tp[i]
                if x in done or x[0] in ("case", "party", "fy", "hold", "doctype", "person"):
                    continue
                lab = self.labels.get(x)
                if lab and M.nfkc(lab) in VAGUE_NAMES:
                    parent = self.labels.get(tp[i - 1], "").replace(AREA_MARK, "")
                    if parent:
                        self.labels[x] = f"{parent}の{lab}"
                done.add(x)
        # 最上位の名前の種類をそろえる：業務の大分類に読み替えられなかった元のフォルダ（部署・置き場）は、
        # 業務の名前と並んでも区別できるよう「（元のフォルダ）」を付ける
        # （業務の大分類が最上位に無いとき＝今の部署の分け方を保つ案では付けない）
        tops = {p[0] for p in tree.values() if p}
        for x in (tops if any(t[0] == "func" for t in tops) else ()):
            if x[0] == "area" and not self.labels[x].endswith(AREA_MARK):
                self.labels[x] = f"{self.labels[x]}{AREA_MARK}"
        return self._tidy_names(tree)

    def _one_place_per_name(self, tree: dict[int, Path]) -> dict[int, Path]:
        """同じ名前のフォルダを別々の場所に作らない（N1・N3）。名前は表示名（たたんで、部・課などを除いたもの）で比べる。
        (1) 2 段目より下のフォルダが、相手先・案件のフォルダと同じ名前なら、その相手先・案件のフォルダへ寄せる
            （「営業部/東雲物流」と「顧客案件/東雲物流」）。
        (2) 2 段目より下のフォルダが、別のいちばん上のフォルダと同じ名前なら、そのいちばん上のフォルダへ寄せる
            （「研究推進課/外部資金」と「外部資金」）。
        (3) 同じ名前の主題が複数の分野の下にあるなら、その主題の資料のいちばん多い分野の下に集める
            （「品質管理/規程・業務手順」と「総務部/規程・業務手順」）。"""
        # 今の部署の分け方を保つ案（部署をまたいで動かさない）と、いちばん上が年度の案（年度ごとに同じ名前の
        # フォルダがあるのは当然）では行わない
        if not self.topics or self.choices["year"] == "top":
            return tree

        def key(x: tuple[str, str]) -> str:
            return _strip_unit(self._name_key(x))
        self._name_memo.clear()
        paths = set(tree.values())
        anchor: dict[str, Path] = {}
        tops: dict[str, Path] = {}
        for p in paths:
            for d in range(len(p)):
                x = p[d]
                if x[0] in ("case", "party") and key(x):
                    anchor.setdefault(key(x), p[:d + 1])
            if p and p[0][0] in ("func", "area", "misc") and key(p[0]):
                tops.setdefault(key(p[0]), p[:1])
        movable = ("subj", "unit", "sub", "func")
        fix: dict[Path, Path] = {}
        for p in paths:
            for d in range(1, len(p)):
                x = p[d]
                if x[0] not in movable or x in self.protected:
                    continue
                # 上限を超えた後に元の場所で割った末尾は、業務や年を捨てて移す根拠にはならない。
                if x[0] == "sub" and any(a in ("subj", "case", "party", "fy", "series") for a, _ in p[:d]):
                    continue
                k = key(x)
                dest = anchor.get(k)
                if dest is None and k in tops and tops[k] != p[:1]:
                    dest = tops[k]
                if dest is not None and dest != p[:d + 1]:
                    fix[p] = dest + p[d + 1:]
                    break
        # 同じ名前の主題が複数の分野の下にできたとき、1 か所に集める（N3）。資料の数で比べる。元のフォルダから分野が
        # 決まった資料（判定の担当の function の source=folder）は 2、
        # 近くの資料・中身のまとまりから分野を推した資料は 1 と数える（元の主題の置き場を、推した置き場より強く見る）
        homes: dict[str, Counter[Path]] = defaultdict(Counter)
        for fid, p in tree.items():
            p2 = fix.get(p, p)
            if len(p2) >= 2 and p2[1][0] == "subj" and p2[0][0] in ("func", "area"):
                t = T.topic_of(self.mats[fid]) if fid in self.mats else None
                strong = t is not None and t.function_src == "folder" and not self.mats[fid].weak
                if p2[1] not in self.protected:
                    homes[key(p2[1])][p2[:2]] += 2 if strong else 1
        for k, c in homes.items():
            if len(c) < 2:
                continue
            best = sorted(c.items(), key=lambda t: (-t[1], t[0]))[0][0]
            for p in paths:
                p2 = fix.get(p, p)
                if len(p2) >= 2 and p2[:2] in c and p2[:2] != best:
                    fix[p] = best + p2[2:]
        if not fix:
            return tree
        out = {fid: fix.get(p, p) for fid, p in tree.items()}
        self._label_all(out)
        return out

    def _forced_split_after(self, tree: dict[int, Path]) -> dict[int, Path]:
        """「まとめすぎ」の直しを、名前を仕上げたあとの道筋（利用者が画面で見たフォルダ。仕上げで縮んだ・まとまった
        ものや、年度の段を足したものを含む）で当てて割る。"""
        present = set(tree.values())
        left = {k for k in self.forced if k in present}
        if not left:
            return tree
        paths = {fid: list(p) for fid, p in tree.items()}
        keep = self.forced
        self.forced = left
        try:
            self._split_big(paths, first=True, only_forced=True)
        finally:
            self.forced = keep
        out = {fid: tuple(p) for fid, p in paths.items()}
        self._label_all(out)
        return out

    def _name_key(self, x: tuple[str, str], strip: bool = True) -> str:
        memo = self._name_memo
        k = (x, strip)
        if k not in memo:
            lab = self.labels.get(x) or self._seg_text(x)
            memo[k] = M.fold(_norm_label(lab.replace(AREA_MARK, "") if strip else lab))
        return memo[k]

    def _bare_generic(self, x: tuple[str, str]) -> bool:
        memo = self._generic_memo
        if x not in memo:
            bare = M.fold(re.sub(r"\s*[（(]\d+[)）]$", "", M.nfkc(self.labels.get(x) or self._seg_text(x))))
            memo[x] = bare in _GENERIC_DIR_FOLDED
        return memo[x]

    def _tidy_names(self, tree: dict[int, Path]) -> dict[int, Path]:
        """名前を決めたあとの仕上げ：(1) 親と同じ名前の子（「総務部／総務部」）は作らず、中身を親に上げる。
        (2) 元のフォルダ名で割った段（sub・unit）が一般の語だけ（「資料」「old」）なら、その段を作らない。
        (3) 同じ親の下で同じ名前になるフォルダ（上げた結果を含む）は 1 つにする（「工務 (2)」を作らない）。"""
        keep_axes = ("case", "party", "fy", "system")
        self._name_memo: dict[tuple[tuple[str, str], bool], str] = {}
        self._generic_memo: dict[tuple[str, str], bool] = {}
        # 同じ道筋のファイルは同じに直るので、道筋ごとに 1 回だけ直す（ファイルの番号の順に最初に出た順で）
        order: list[Path] = []
        seen: set[Path] = set()
        for fid in sorted(tree):
            if tree[fid] not in seen:
                seen.add(tree[fid])
                order.append(tree[fid])
        fix: dict[Path, Path] = {p: p for p in order}
        for _ in range(3):
            changed = False
            lifted: dict[Path, Path] = {}
            for p in order:
                cur = fix[p]
                q: list[tuple[str, str]] = []
                for x in cur:
                    if q and x[0] == "case" and q[-1][0] in ("sub", "unit") and q[-1] not in self.protected \
                            and self._name_key(x) == self._name_key(q[-1]):
                        # 元のフォルダそのものが件（番号の無い事柄のフォルダなど）：「新サービス／新サービス」を
                        # 作らず、元のフォルダに件の資料を置く
                        changed = True
                        continue
                    if q and x[0] not in keep_axes:
                        if self._name_key(x) == self._name_key(q[-1]) or (x[0] in ("sub", "unit") and self._bare_generic(x)):
                            changed = True
                            continue
                    q.append(x)
                lifted[p] = tuple(q) if q else cur
            first: dict[tuple[Path, str], tuple[str, str]] = {}
            for p in order:
                q = list(lifted[p])
                for d in range(len(q)):
                    if q[d][0] in ("case", "party") or q[d] in self.protected:
                        continue
                    k = (tuple(q[:d]), _strip_unit(self._name_key(q[d], strip=False)))
                    y = first.setdefault(k, q[d])
                    if y != q[d]:
                        q[d] = y
                        changed = True
                fix[p] = tuple(q)
            if not changed:
                break
        return {fid: fix[p] for fid, p in tree.items()}

    def _snap_unsure(self, place: dict[int, list[tuple[str, str]]]) -> None:
        """要確認の理由を付けたときの置き場所を覚える。理由が変わったら覚え直す。"""
        for fid, text in self.unsure.items():
            if self._unsure_text.get(fid) != text and place.get(fid):
                self._unsure_text[fid] = text
                self.unsure_at[fid] = tuple(place[fid])

    def _why_here(self, fid: int, path: Path, unsure: str | None) -> str:
        """ファイルごとの「なぜここに置いたか」（1 文、専門用語なし）。最後の置き場所について書く。
        年度のフォルダに置き、年度を推したもの（更新日時など）は、その根拠を括弧で足す。"""
        text = self._why_here_base(fid, path, unsure)
        if any(ax == "fy" for ax, _v in path):
            add = self.YEAR_WHY.get(self.year_src.get(fid, "content"), "")
            if add:
                text = f"{text}（{add}）"
        return text

    def _why_here_base(self, fid: int, path: Path, unsure: str | None) -> str:
        m = self.mats[fid]
        f = self.u.files[fid]
        axes = [ax for ax, _v in path]
        if path[-1][0] == "template" and path[-1] in self.why:
            return self.why[path[-1]] + ("。案件や相手先を確認してください" if unsure else "")
        if unsure:
            # 「確からしさが低いため、ここに置いた」と読める理屈の逆転を避け、置いたうえで確かめてもらう（N5）
            clause = re.sub(r"ため$", "", unsure)
            cues = self._cue_text(fid, path)
            return (f"ここに置きましたが、{clause}ので、確かめてください"
                    + (f"（手がかり：{cues}）" if cues else ""))
        for ax, v in path:
            if ax == "case":
                lab = self.labels.get((ax, v), v)
                if v.startswith("n:N:title:"):
                    return f"見積や契約など、用途の異なる書類の名前に「{lab}」が共通するので、一緒に置きました"
                if v.startswith("e:"):
                    return f"元のフォルダ「{lab}」に一緒にあった、1 つの事柄（行事・申請など）の資料なので、ここに置きました"
                return f"番号や件名から、案件「{lab}」の資料と分かったので、ここに置きました"
        if path[-1][1].startswith("record/") and path[-1] in self.why:
            return self.why[path[-1]]
        if axes[0] == "system":
            return "プログラムや設定のファイルなので、業務の資料と分けてここに置きました"
        if axes[0] == "unsorted":
            if m.unread:
                return "本文を読めず、名前と場所からもどの業務の資料か決められなかったので、ここに置きました"
            return "名前・番号・内容から、どの業務の資料か決められなかったので、ここに置きました"
        if axes[0] == "personal":
            return "個人のフォルダにあった資料で、業務の資料と分からなかったので、ここに置きました"
        t = self.topic.get(fid)
        if axes[0] == "misc" and not ("subj" in axes or "func" in axes):
            src = next((lab for lab, _k in m.comps), None)
            what = f"「{t.subject or t.function}」の資料" if t is not None else \
                (f"元のフォルダ「{src}」の資料" if src else "どの業務の資料か")
            return f"{what}ですが、業務ごとのフォルダを作るには件数が少ないので、ここに置きました"
        if t is not None and t.user and self.USER_ANSWERS and any(x in self.user_nodes for x in path):
            return f"あなたの質問への答えから「{t.subject if t.user_subject and t.subject else t.function}」の資料として、ここに置きました"
        if t is not None and ("subj" in axes or "func" in axes):
            return self._why_topic(fid, path, t)
        for ax, v in path:
            if ax in ("area", "unit"):
                return f"元のフォルダ「{self._seg_text((ax, v)).replace(AREA_MARK, '')}」にあった資料なので、ここに置きました"
        if "series" in axes:
            return "同じ資料の版違い・回ごとの資料と一緒に、ここに置きました"
        return f"「{f.name}」の名前と内容から、ここに置きました"

    # 決め手の語に使わない語（数字だけ・1 文字）
    _CUE_SKIP = re.compile(r"^[0-9０-９._\-]+$")

    def _file_words(self, fid: int) -> dict[str, dict[str, str]]:
        """ファイルの語：手がかりの種類（名前・題名・本文）→ たたんだ語 → 表記。"""
        m = self.mats[fid]
        v = m.cache.get("cue_words")
        if v is None:
            out: dict[str, dict[str, str]] = {"名前": {}, "題名": {}, "本文": {}}
            for w in m.words:
                out["名前"].setdefault(M.fold(w), w)
            if m.title:
                for w in M.words_of(m.title + ".x"):
                    out["題名"].setdefault(M.fold(w), w)
            for w in _mat_body_terms(m):
                out["本文"].setdefault(M.fold(w), w)
            for kind in out:
                out[kind] = {k: s for k, s in out[kind].items()
                             if len(k) >= 2 and not self._CUE_SKIP.match(k) and k not in _GENERIC_DIR_FOLDED}
            v = m.cache["cue_words"] = out
        return v

    # 決め手の語にする条件：その語を持つ資料のうち、このフォルダにあるものの割合（全体に散らばる語・人の名前を除く）
    CUE_SHARE = {"名前": 0.34, "題名": 0.34, "本文": 0.5}

    def _cues(self, fid: int, path: Path) -> tuple[str, str]:
        """このフォルダに置いた決め手（N5）：(まとまりの句, 語の句)。まとまりの句は同じ版違い・様式・案件の資料、
        語の句は同じフォルダのほかの資料と共通する名前・題名・本文の語（全体に散らばる語は使わない）。"""
        mem = self._members.get(path, [])
        t = self.topic.get(fid)
        if t and t.recurring and t.subject and any(x[0] == "subj" and self.labels.get(x) == t.subject for x in path):
            # 年ごとに分けた後も、元の題名そのものの一致は根拠に残す。
            return "", f"名前に共通する「{t.subject}」"
        if len(mem) < 2:
            return "", ""
        if not hasattr(self, "_global_words"):
            gw: dict[str, Counter[str]] = {k: Counter() for k in ("名前", "題名", "本文")}
            for ps in self._members.values():
                for x in ps:
                    for kind, ws in self._file_words(x).items():
                        gw[kind].update(ws.keys())
            self._global_words = gw
        fw = self._folder_words.get(path)
        if fw is None:
            fw = {k: Counter() for k in ("名前", "題名", "本文")}
            for x in mem:
                for kind, ws in self._file_words(x).items():
                    fw[kind].update(ws.keys())
            self._folder_words[path] = fw
        label_keys = {M.fold(self.labels.get(x, x[1])) for x in path}
        f = self.u.files[fid]
        group = ""
        for ax, form in (("series", "版違いの「{}」と同じ資料"), ("record", "「{}」と同じ定期の記録（別の回）"),
                         ("case", "「{}」と同じ案件の資料"), ("template", "「{}」と同じ様式")):
            v = f.values.get(ax, NONE)
            if v != NONE:
                mate = next((x for x in mem if x != fid and self.u.files[x].values.get(ax) == v), None)
                if mate is not None:
                    group = form.format(self.u.files[mate].name)
                    break
        out: list[str] = []
        used: set[str] = set()
        mine = self._file_words(fid)
        for kind in ("名前", "題名", "本文"):
            g = self._global_words[kind]
            cand = [(k, w) for k, w in mine[kind].items()
                    if fw[kind][k] >= 2 and k not in used and fw[kind][k] >= self.CUE_SHARE[kind] * g[k]]
            cand.sort(key=lambda t: (not any(t[0] in lk or lk in t[0] for lk in label_keys), -fw[kind][t[0]], t[0]))
            if cand:
                pick = cand[:2]
                used |= {k for k, _w in pick}
                out.append(f"{kind}の" + "".join(f"「{w}」" for _k, w in pick))
            if len(out) >= 2:
                break
        return group, "と".join(out)

    def _cue_text(self, fid: int, path: Path) -> str:
        """要確認の文に添える手がかり（「版違いの…・名前の「…」」）。"""
        group, words = self._cues(fid, path)
        return "・".join(x for x in (group, words) if x)

    def _why_topic(self, fid: int, path: Path, t: T.Topic) -> str:
        """主題・分野のフォルダに置いた理由：決め手（まとまり・共通の語）と、元の場所から動かしたか（N5）。"""
        what = t.subject or t.function
        node = next((x for x in reversed(path) if x[0] in ("subj", "func")), path[-1])
        here = self.labels.get(node, node[1]).replace(AREA_MARK, "")
        dest = "ここ" if M.fold(what) in M.fold(here) else f"「{here}」"
        if path[0][0] == "misc":
            dest = "件数の少ない業務の中の" + dest
        group, words = self._cues(fid, path)
        m = self.mats[fid]
        orig = "/".join(lab for lab, _k in m.comps[:2])
        lead = ""
        top_here = M.fold(self.labels.get(path[0], path[0][1]).replace(AREA_MARK, ""))
        fx = next((x for x in path if x[0] == "func"), None)
        if fx is not None and fx[1] != t.function:
            # 分野の判定と違う分野に置いた（版違い・元のフォルダなどに合わせた）
            src = f"元のフォルダ「{orig}」にあった資料なので" if orig else "近い資料に合わせて"
            return f"{src}、ここに置きました（中身からは「{t.function}」の資料とも見られます）"
        if t.function_src == "neighbor" and orig and m.comps and M.fold(m.comps[0][0]) != top_here:
            lead = f"元は「{orig}」にありましたが、"
        elif orig and any(M.fold(lab) in (M.fold(here), M.fold(what)) for lab, _k in m.comps):
            lead = f"元のフォルダ「{orig}」にあった資料で、"
        if t.recurring and t.subject and M.fold(what) == M.fold(here):
            return f"日付や通番などを除くと「{what}」が複数のファイル名で一致するので、一緒に置きました"
        body = ""
        if group and words:
            body = f"{group}で、{words}もこのフォルダのほかの資料と共通するので、"
        elif group:
            body = f"{group}なので、"
        elif words:
            body = f"{words}がこのフォルダのほかの資料と共通するので、"
        if body:
            return f"{lead}{body}「{what}」の資料と見て、{dest}に置きました"
        if lead:
            return f"{lead}本文の語の近さから「{what}」の資料と見て、{dest}に置きました"
        return f"名前・本文の語の近さから「{what}」の資料と見て、{dest}に置きました（決め手になる共通の語はありません）"

    def _slot_path(self, sl: tuple[str, ...]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for i in range(len(sl)):
            out.append(("area" if i == 0 else "unit", "/".join(sl[:i + 1])))
        return out

    def _area_functions(self, slot: dict[int, tuple[str, ...]], strength: dict[int, str],
                        topic: dict[int, T.Topic]) -> dict[str, str]:
        """元の部署・業務のフォルダ → 業務の大分類。フォルダ名の語彙は持たず、そのフォルダの資料に判定の担当が
        付けた大分類の多数で決める（半数以上が同じ大分類で、3 件以上）。決まらないフォルダは、その組織に固有の
        まとまりとして元のまま使う。"""
        by: dict[str, Counter[str]] = defaultdict(Counter)
        n: Counter[str] = Counter()
        for fid, sl in slot.items():
            if not sl or strength.get(fid) not in ("strong", "medium"):
                continue
            n[sl[0]] += 1
            t = topic.get(fid)
            if t is not None:
                by[sl[0]][t.function] += 1
        out: dict[str, str] = {}
        for a, c in by.items():
            fn, k = c.most_common(1)[0]
            if k >= self.min_folder and k * 2 >= n[a]:
                out[a] = fn
        return out

    def _dept_for(self, f: FileRec, slot: dict[int, tuple[str, ...]],
                  strength: dict[int, str]) -> tuple[list[tuple[str, str]], str] | None:
        """部署で分ける案で、部署のフォルダの外にある資料の行き先：判定の担当の大分類が同じ資料の多い部署
        （元のフォルダの最上位）。その大分類の資料の 4 割以上・2 件以上がある部署だけ。"""
        if not hasattr(self, "_fn_area"):
            by: dict[str, Counter[str]] = defaultdict(Counter)
            for fid, sl in slot.items():
                if sl and strength.get(fid) in ("strong", "medium") and not self.mats[fid].system:
                    t = T.topic_of(self.mats[fid])
                    if t is not None:
                        by[t.function][sl[0]] += 1
            self._fn_area: dict[str, str] = {}
            for fn, c in by.items():
                ranked = sorted(c.items(), key=lambda t: (-t[1], t[0]))
                a, k = ranked[0]
                if len(ranked) > 1 and ranked[1][1] == k:
                    continue        # 同じ数の部署が並ぶ：決めない
                if k >= 2 and k * 10 >= sum(c.values()) * 4:
                    self._fn_area[fn] = a
        if self.mats[f.id].personal or self.mats[f.id].system:
            return None
        t = T.topic_of(self.mats[f.id])
        if t is None or t.function not in self._fn_area:
            return None
        return self._slot_path((self._fn_area[t.function],)), t.function

    def _slot_function(self, sl: tuple[str, ...]) -> str | None:
        return self.area_function.get(sl[0]) if sl else None

    def _place_slot(self, sl: tuple[str, ...]) -> list[tuple[str, str]]:
        """元のフォルダの骨組み。主題で組む案では、部署のフォルダ名を業務の大分類に読み替える。"""
        p = self._slot_path(sl)
        if not self.topics or not p:
            return p
        fn = self._slot_function(sl)
        if fn is None:
            return p
        self._func_node(fn)
        return [("func", fn)] + p[1:]

    def _func_node(self, fn: str) -> tuple[str, str]:
        x = ("func", fn)
        if x not in self.labels:
            self.labels[x] = fn
            self.why[x] = (f"{fn}の業務の資料です。元の部署や置き場を問わず、何についての資料かで集めました")
        return x

    def _topic_path(self, t: T.Topic) -> list[tuple[str, str]]:
        fx = self._func_node(t.function)
        if self.USER_ANSWERS and t.user_function:
            self._user_node(fx)
        if not t.subject or M.fold(t.subject) == M.fold(t.function) or self.choices["grain"] == "coarse":
            return [fx]
        sx = ("subj", f"{t.function}/{t.subject}")
        if t.recurring:
            self.recurring_nodes.add(sx)
        if sx not in self.labels:
            self.labels[sx] = t.subject
            self.why[sx] = (f"名前・題名・本文から「{t.subject}」についての資料と判定したものを、"
                            "元の場所を問わずまとめました")
            if t.recurring:
                self.why[sx] = f"日付や通番などを除いたファイル名が「{t.subject}」で一致します。各回を残します。"
        if self.USER_ANSWERS and t.user_subject:
            self._user_node(fx)
            self._user_node(sx)
        return [fx, sx]

    # 利用者の答え（質問。digger/analyze/ask.py）に由来する分野・主題を崩さない受け口。印（file_facets.source=user）が
    # 1 つも無ければ何も変わらない。印のあるフォルダは：少ない資料のフォルダの吸収（1 件でも残す）・小さい分野の
    # 「その他の業務」へのまとめ・最上位の数の上限・1 つだけの子の畳み込み・同じ名前の主題の 1 か所へのまとめで消さない。
    # 部署で分ける案でも、印のある資料は答えの分野・主題へ置く
    USER_ANSWERS = True

    # 案件の寄せと答えのどちらを先にするか：case＝案件を先（今まで）／answer＝行き先を指定した答え（source=user）を先
    USER_CASES = "case"

    def _user_node(self, x: tuple[str, str]) -> None:
        self.user_nodes.add(x)
        self.protected.add(x)

    def _known_titles(self, pending: list[FileRec]) -> dict[int, T.Topic]:
        """元の部署と分野が決まらなかったものだけ。既存の反復する題名に一致し、行き先が唯一なら候補にする。"""
        from ..analyze import normalize, recurring

        by: dict[str, dict[str, T.Topic]] = defaultdict(dict)
        counts: Counter[str] = Counter()
        for t in self.topic.values():
            if not t.subject:
                continue
            word = t.subject.casefold()
            by[word].setdefault(t.function, t)
            if t.recurring and not t.user:
                counts[word] += 1
                by[word][t.function] = t
        found = {}
        for f in pending:
            m = self.mats[f.id]
            if (f.id in self.topic or m.personal or m.unread or m.project or m.system
                    or any(f.values.get(a, NONE) != NONE for a in ("case", "record"))):
                continue
            if "recurring_title" not in m.cache:
                m.cache["recurring_title"] = recurring.title_of(normalize.parse_name(f.name, f.ext))
            key = (m.cache["recurring_title"] or "").casefold()
            if counts[key] >= 3 and len(by[key]) == 1:
                found[f.id] = next(iter(by[key].values()))
        return found

    def _leftover(self, f: FileRec) -> list[tuple[str, str]]:
        m = self.mats[f.id]
        if m.personal:
            self.labels.setdefault(("person", M.fold(m.personal)), m.personal)
            self.why.setdefault(("person", M.fold(m.personal)),
                                f"「{m.personal}」のフォルダにあった資料のうち、業務の資料と分からなかったものです")
            return [("personal", "_"), ("person", M.fold(m.personal))]
        return [("unsorted", "_")]

    # ---------------------------------------------------------------- 3. 案件を 1 か所に
    def _number_keys(self) -> set[str]:
        """請求番号・見積番号・注文番号など、案件そのものではない番号の鍵（判定の担当の number）。"""
        out: set[str] = set()
        for m in self.mats.values():
            for v, _lab, _sc in m.facets.get("number", []):
                kind, _sep, key = v.partition(":")
                if kind in ("invoice", "estimate", "order", "receipt", "slip"):
                    out.add(key)
        return out

    def _case_of(self, f: FileRec, numbers: set[str]) -> str | None:
        m = self.mats[f.id]
        if m.project and self.CANDIDATE_CASES == "mark" and m.project_score < T.SURE:
            # 候補の層（点 0.5 未満）の案件は寄せず、元の置き場に残して印だけ付ける
            self._case_marks[f.id] = m.project[1] or m.project[0]
        elif m.project and not self._own_number_differs(m):
            # 判定の担当の project は、同じ番号の群があれば群の中身（利用者の修正を当てたもの）に従う。
            # 利用者が外した・無効にした案件には戻さない
            # （群が無効にされた＝構成員が空、または利用者がこのファイルを外したときだけ戻さない。群に入って
            # いないだけなら、判定の担当の project を採る）
            mem = self.u.group_members.get(("case", m.project[0]))
            v = f.values.get("case", NONE)
            if m.project[0].startswith("e:") and v != NONE and v.startswith("g:") and v[2:] not in numbers:
                return v[2:]      # 番号の案件の群に入っていれば、番号の無い事柄の候補より番号を採る
            # 番号の無い事柄（e:〈フォルダ〉）と、同じフォルダの事柄の件（ev:〈フォルダ〉。分類の第 27 回）は同じ事柄。
            # 対応は今はフォルダの文字列で取る（分類の担当が群と project の ID の対応を決めたら、それに合わせる）
            evm = self.u.group_members.get(("case", "ev:" + m.project[0][2:])) if m.project[0].startswith("e:") else None
            if self.EVENT_KEY_ONE and evm and f.id not in self.u.case_excluded:
                # 事柄が確かな層の件になった：群に入らなかった資料も同じ件に。ただし確かな群の構成員でない資料
                # （分析が候補・near:link に残した資料）は、同じ件に置いて要確認にする（Codex 第 28 回 中6）
                if f.id not in evm:
                    self._ev_weak[f.id] = "ev:" + m.project[0][2:]
                return "ev:" + m.project[0][2:]
            base, sep, _r = m.project[0].partition("#r:")
            if self.RECORD_KEY_CASE and sep and v == "g:" + base:
                return base       # 定期の記録の鍵でも、同じ番号の件の群に入る資料（記録でない資料）は件に
            # 利用者が却下した事柄の件（ev: の構成員が空）は、project（e:）の経路でも出さない（Codex 第 27 回 中11）
            if f.id not in self.u.case_excluded and (mem is None or mem) and evm != set():
                return m.project[0]
        v = f.values.get("case", NONE)
        if v == NONE or not v.startswith("g:"):
            return None
        gk = v[2:]
        if gk in numbers:
            return None
        return gk

    def _case_label(self, gk: str, members: list[int], party: str | None, name_party: str | None = None,
                    display: bool = True) -> str:
        """案件のフォルダ名。番号＋件名。件名が無く、相手先の階層も作らないときは、番号＋相手先の名前。
        「案件」のように中身を言わない語は件名に数えない。"""
        if gk.startswith("n:N:title:"):
            # ファイル名に繰り返し書かれた名称に、置き場や相手の名前をもう一度足さない。
            name = self.u.labels.get(("case", "g:" + gk[2:]))
            if not name:
                name = next((pj[1] for i in members if (pj := self.mats[i].project) and pj[0] == gk), gk[10:])
            return _norm_label(name)
        if gk.startswith(("e:", USER_CASE)):
            labs: Counter[str] = Counter()
            for fid in members:
                pj = self.mats[fid].project
                if pj and pj[0] == gk:
                    labs[pj[1]] += 1
            if gk.startswith(USER_CASE):     # 利用者の答えの名前はそのまま
                return _norm_label(labs.most_common(1)[0][0]) if labs else gk[len(USER_CASE):]
            return _whole_words(_norm_label(labs.most_common(1)[0][0])) or gk[2:].rsplit("/", 1)[-1] if labs \
                else gk[2:].rsplit("/", 1)[-1]
        info = self.u.groups.get(("case", "g:" + gk), {})
        name = str(self.u.labels.get(("case", "g:" + gk)) or info.get("name") or "")
        if info and info.get("name") and self.u.labels.get(("case", "g:" + gk)) not in (None, info.get("name")):
            return _norm_label(name)       # 利用者が付けた名前はそのまま
        ident = None
        for fid in members:
            m = self.mats[fid]
            if m.project and m.project[0] == gk:
                ident = m.project[1]
                break
            for k, d in m.ids:
                if M.fold(k) == M.fold(gk):
                    ident = d
                    break
            if ident:
                break
        rest = _norm_label(name)
        if ident:
            rest = rest.replace(ident, " ")
        if party:
            rest = rest.replace(party, " ")
        rest = re.sub(r"\s+", " ", rest).strip(" _-・")
        rest = " ".join(w for w in rest.split(" ") if M.nfkc(w) not in M.GENERIC_FOLDER and M.nfkc(w) != "案件")
        from_group = display and bool(info.get("name"))
        if from_group:
            # まとまりの名前（判定の担当の名前）をそのまま使う：画面のまとまりの名前と整理案のフォルダ名を
            # そろえる（Q22）。相手先の階層の下では相手先の名前だけ除く
            # まとまりの名前が番号だけ（件名も相手先も無い）なら、下の件名の探し方で補う
            if ident and rest:
                return f"{ident} {_whole_words(rest) or rest}"
            if ident and name_party:
                return f"{ident} {name_party}"
        if rest:
            # 1 つの文書の名前だけから来た語（案件全体を言わない語）は使わない：構成員の 3 分の 1 以上の
            # 名前・題名・タグに現れる語だけ残す
            texts = [M.fold(self.u.files[fid].name + " " + (self.mats[fid].title or "") + " " +
                            " ".join(self.mats[fid].case_names))
                     for fid in members]
            kept = [w for w in rest.split(" ")
                    if sum(1 for t in texts if M.fold(w) in t) * 3 >= len(members)]
            rest = " ".join(kept)
        if not rest:
            names: Counter[str] = Counter(cn for fid in members for cn in self.mats[fid].case_names)
            rest = names.most_common(1)[0][0] if names else ""
        if not rest:
            # 元のフォルダに件の名前があれば使う（現場/港南三丁目 など）
            comps: Counter[str] = Counter()
            for fid in members:
                cs = [lab for lab, _k in self.mats[fid].comps[1:] if not (ident and M.fold(ident) in M.fold(lab))]
                if cs:
                    comps[cs[0]] += 1
            if comps:
                lab, n = comps.most_common(1)[0]
                if n * 2 >= len(members) and M.nfkc(lab) not in M.GENERIC_FOLDER:
                    rest = lab
        if name_party and ident and not rest:
            rest = name_party
        if ident and rest and self.LABEL_NO_REPEAT:
            # 番号の表示が「番号＋記録の名前」（定期の記録の件）で、補った名前（元のフォルダ名など）にも番号があるとき、
            # 番号を 2 回出さない（「K-1 明細 K-1 相手先」→「K-1 明細 相手先」。第 25 回）。
            # 語（空白・「_」で区切る）が番号の語に正規化して完全に一致するときだけ除く（「K-12」で「K-123」を壊さない。
            # 残りが空なら補った名前は使わない。Codex 第 28 回 低2）
            ids = {M.fold(w) for w in ident.split() if re.search(r"\d", w)}
            toks = [t for t in re.split(r"[\s_]+", rest) if t]
            kept = [t for t in toks if M.fold(t) not in ids]
            if len(kept) != len(toks):
                rest = " ".join(kept).strip(" -・")
        if ident and rest:
            return f"{ident} {_whole_words(rest) or rest}"
        return ident or _whole_words(rest) or _whole_words(_norm_label(name)) or gk

    def _cases(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]]) -> None:
        self._case_marks: dict[int, str] = {}
        self._ev_weak: dict[int, str] = {}
        # 利用者が行き先を指定した資料（答えの印 source=user）は、USER_CASES="answer" なら案件へ寄せない。
        # 名前の承認（source=user:name）の資料は案件の寄せを優先する（第 11 回）
        keep: dict[int, list[tuple[str, str]]] = {}
        if self.USER_ANSWERS and self.USER_CASES == "answer":
            keep = {fid: list(p) for fid, p in place.items()
                    if (t := self.topic.get(fid)) is not None and t.user_dest and any(x in self.user_nodes for x in p)}
        try:
            self._cases_inner(files, place)
            for fid, p in keep.items():
                if any(ax == "case" for ax, _v in place[fid]):
                    place[fid] = p
        finally:
            for fid, lab in self._case_marks.items():
                if fid in place and not any(ax == "case" for ax, _v in place[fid]):
                    self.unsure.setdefault(fid, f"「{lab}」の案件の資料かもしれないため")

    # 第 22 回：相手先の定期の記録（判定の担当の project の値が「〈番号の鍵〉#r:〈並びの名前〉」。docs/API.md の分析の
    # 追記（第 24 回））は、同じ番号の鍵の相手先の事柄（案件）と別の最上位に分かれたら、その案件と同じ親の下に並べる。
    # 上流の確認で不採用（採用条件を満たさず、開発用 9 データでの効果も 0）。既定は切
    # 既知の制限：記録の番号が案件の別番号のとき（案件の家は代表番号だけ）は解決せず、そのまま（Codex 第 26 回 低2）
    RECORDS_WITH_PARTY = False

    # 第 23 回：本文の鍵で件に結んだ候補（判定の担当の第 26 回、根拠 body_key）を、件のフォルダへ寄せる（要確認）。
    # 寄せるのは、件のフォルダと同じ最上位にいる資料か、未整理・最上位の直下にいる資料だけ（別の業務の主題に置いた資料は
    # 動かさない。誤って結んだ候補の多くはそちらだった）
    BODY_KEY_CASES = True
    # 第 24 回：件が 2 つのフォルダに割れる形と、寄せ先の誤りを直す（j −0.39・a −0.17 を取り戻す。review/progress_plan.md）
    # EVENT_KEY_ONE：判定の担当の project が番号の無い事柄（e:〈フォルダ〉）で、同じフォルダの事柄が確かな層の件
    #   （ev:〈フォルダ〉。分類の第 27 回）になったとき、群に入らなかった資料も同じ件にする（件が 2 つに割れない）
    # RECORD_KEY_CASE：project が定期の記録の鍵（〈番号〉#r:〈名前〉）でも、同じ番号の件の群に入る資料（記録でない資料）は件に置く
    # BODY_KEY_MAJORITY：本文の鍵の候補は、件の群の資料が実際に多くいるフォルダへ寄せる
    # BODY_KEY_BARE_PARTY：最上位の直下（主題が分からない）にいる候補は、相手先も件と同じときだけ寄せる
    EVENT_KEY_ONE = True
    RECORD_KEY_CASE = True
    BODY_KEY_MAJORITY = True
    # 寄せ先の決まり："most"＝いちばん多い置き場（同数 1 位が 2 つ以上なら寄せない）／"half"＝過半数のときだけ（Codex 第 29 回 中5）
    BODY_KEY_RULE = "half"   # 9 データで most と同じ点（plan.csv も同じ）。名前どおり過半数にした（第 27 回）
    BODY_KEY_BARE_PARTY = True
    # 第 25 回：個人の資料を残す設定（compose_personal="leave"）が残す集合を、実行の前の確認と同じ digger.personal.origin にする。
    # leave の設定では点が f −1.68・dev +0.59・j +0.19 と動くが、確認が「個人の資料」と言うものと整理案が残すものを
    # 同じ集合にする方を採った（調整役の判断。既定の separate の点は変わらない）
    PERSONAL_BY_ORIGIN = True
    LABEL_NO_REPEAT = True
    KEY_FAMILY = True

    def _attach_body_key(self, place: dict[int, list[tuple[str, str]]]) -> None:
        cands = self.u.body_key_cands
        if not cands:
            return
        other_case: dict[int, str] = {}
        for (kind, gk), mem in self.u.group_members.items():
            if kind == "case":
                for fid in mem & cands.keys():
                    other_case[fid] = gk if other_case.get(fid, gk) == gk else "\0"
        # 件ごとに 1 回だけ集計する（候補ごとに同じ集計を繰り返さない。Codex 第 28 回 中7・10 万件の優先 3）
        homes: dict[str, list[tuple[str, str]] | None] = {}
        case_party: dict[str, str] = {}
        if self.BODY_KEY_BARE_PARTY:
            for (kind, gk), mem in self.u.group_members.items():
                if kind == "case" and mem:
                    pc = Counter(pn for pn in {self._content(m): self._party_norm(self.mats[m].party)
                                               for m in mem if m in self.mats}.values() if pn)
                    if pc:
                        case_party[gk] = pc.most_common(1)[0][0]
        for fid, key in cands.items():
            if key not in homes:
                homes[key] = self._body_key_home(key, place)
            home = homes[key]
            cur = place.get(fid)
            if home is None or cur is None or fid in self.u.case_excluded or any(ax == "case" for ax, _v in cur):
                continue
            if other_case.get(fid, key) != key:
                continue        # 別の確かな件（事柄の件など）の資料：仮に寄せない（Codex 第 27 回 中9）
            t = self.topic.get(fid)
            if t is not None and t.user:
                continue        # 利用者の答えに由来する置き場所は崩さない
            loose = cur[0][0] == "unsorted" or len(cur) == 1
            if not (loose or cur[0] == home[0]):
                continue
            if self.BODY_KEY_BARE_PARTY:
                fp, cp = self._party_norm(self.mats[fid].party), case_party.get(key, "")
                if len(cur) == 1 and cur[0][0] != "unsorted" and not self._party_same(fp, cp):
                    continue    # 最上位の直下（主題が分からない）の資料は、相手先も件と同じときだけ寄せる
                if fp and cp and not self._party_same(fp, cp) and \
                        any(self._party_same(fp, op) for gk, op in case_party.items() if gk != key):
                    continue    # 相手先がほかの件の相手先：どこにいても寄せない（Codex 第 28 回 中7）
            place[fid] = list(home)
            # 分析の根拠（name_title_body）と同じ言い方：どこで当たったかは分からない（Codex 第 27 回 低1）
            self.unsure[fid] = (f"名前・題名・本文の語の組が「{self.labels.get(('case', key), key)}」の資料と共通するため、"
                                "この件に寄せました（番号の裏づけはありません）")

    def _body_key_home(self, key: str, place: dict[int, list[tuple[str, str]]]) -> list[tuple[str, str]] | None:
        """本文の鍵の候補の寄せ先。BODY_KEY_MAJORITY：件の群の資料が実際に多くいる件のフォルダ（中身の単位で数える。
        いちばん多い場所が同数で 2 つ以上なら寄せない）。群の資料が件のフォルダにいなければ件の家。"""
        home = self.case_home.get(key)
        if home is None or not self.BODY_KEY_MAJORITY:
            return home
        at: dict[tuple[str, int], tuple] = {}
        for m in sorted(self.u.group_members.get(("case", key)) or ()):
            p = place.get(m)
            if p is not None and any(ax == "case" for ax, _v in p):
                at.setdefault(self._content(m), tuple(p))   # 同じ中身は ID の小さい資料の置き場で 1 票
        spots = Counter(at.values()).most_common(2)
        if not spots:
            return home
        if len(spots) == 2 and spots[0][1] == spots[1][1]:
            return None
        if self.BODY_KEY_RULE == "half" and spots[0][1] * 2 <= len(at):
            return None     # 過半数でない
        return list(spots[0][0])

    def _mark_event_weak(self, place: dict[int, list[tuple[str, str]]]) -> None:
        for fid, ev in self._ev_weak.items():
            if ("case", ev) in place.get(fid, ()):
                self.unsure[fid] = (f"「{self.labels.get(('case', ev), ev[3:])}」の事柄と同じフォルダの手がかりだけでこの件に"
                                    "置きました（事柄の確かなまとまりには入っていません）")

    def _content(self, fid: int) -> tuple[str, int]:
        """中身の単位（同じ中身の写しは 1 つ）。"""
        f = self.u.files.get(fid)
        g = getattr(f, "dup_group_id", None) if f is not None else None
        return ("d", g) if g is not None else ("f", fid)

    @staticmethod
    def _party_norm(p: str | None) -> str:
        return M.fold(party_key(p)) if p else ""

    @staticmethod
    def _party_same(a: str, b: str) -> bool:
        """正規化した相手先が同じか（法人格・敬称・表記の揺れを除いた後、一方が他方を含む）。"""
        return bool(a and b) and (a == b or (min(len(a), len(b)) >= 2 and (a in b or b in a)))

    def _records_beside_party(self, cases: dict[str, list[int]], place: dict[int, list[tuple[str, str]]]) -> None:
        for gk, mem in cases.items():
            base_key, sep, _rest = gk.partition("#r:")
            if not sep or base_key not in self.case_home or gk not in self.case_home:
                continue
            home, base = self.case_home[gk], self.case_home[base_key]
            if home[:1] == base[:1]:
                continue        # 同じ最上位の中にある：そのまま
            new = list(base[:-1]) + [("case", gk)]
            self.case_home[gk] = new
            for fid in mem:
                if place[fid][:len(home)] == home:
                    place[fid] = new + place[fid][len(home):]

    def _cases_inner(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]]) -> None:
        numbers = self._number_keys()
        self._top_before = {fid: p[0] for fid, p in place.items() if p}     # 案件に寄せる前の最上位（CASES_UNDER_TOP）
        by: dict[str, list[int]] = defaultdict(list)
        for f in files:
            if place[f.id][0][0] == "system":
                continue
            gk = self._case_of(f, numbers)
            if gk:
                by[gk].append(f.id)
        cases = {gk: mem for gk, mem in by.items() if len(mem) >= 2}
        self._all_cases = cases
        self.case_home: dict[str, list[tuple[str, str]]] = {}
        if not cases:
            return
        party_of: dict[str, str | None] = {}
        for gk, mem in cases.items():
            pc = Counter(self.mats[fid].party for fid in mem if self.mats[fid].party)
            top = pc.most_common(1)[0] if pc else None
            party_of[gk] = top[0] if top and top[1] * 2 >= len([1 for fid in mem if self.mats[fid].party]) \
                and top[1] >= (1 if len(mem) <= 3 else 2) else None
        # 案件として最上位の「案件」に出すのは、案件番号（判定の担当の project）を持つものか、相手先があり
        # 文書の種類が 2 つ以上にまたがるもの（見積・契約・報告など）。部品番号・設備番号のように 1 種類の文書
        # （版違いの系列・点検記録）だけに付く番号は、業務の分野の中に置く
        top_cases: set[str] = set()
        for gk, mem in cases.items():
            # 番号の無い事柄（判定の担当の "e:"＝短い期間のフォルダ）は案件として最上位に出さず、分野の中に置く
            proj = 0 if gk.startswith("e:") else \
                sum(1 for fid in mem if (self.mats[fid].project or ("", ""))[0] == gk)
            kinds = {self.mats[fid].doctype for fid in mem if self.mats[fid].doctype and
                     self.mats[fid].doctype != "メール"}
            ser = Counter(self.u.files[fid].values.get("series", NONE) for fid in mem)
            ser.pop(NONE, None)
            one_series = bool(ser) and ser.most_common(1)[0][1] >= 0.7 * len(mem)
            if proj * 2 >= len(mem) or (party_of[gk] and len(kinds) >= 2 and not one_series):
                top_cases.add(gk)
        per_party = Counter(party_of[gk] for gk in top_cases if party_of[gk])
        parent = self._case_parents(top_cases, cases, party_of)
        events = {gk: mem for gk, mem in cases.items() if gk.startswith("e:")}
        for gk, mem in cases.items():
            if gk in events:
                continue
            party = party_of[gk]
            # 同じ相手先の案件が 2 つ以上あるとき、案件の最上位の下に相手先の段を作る（「顧客案件/相手先/件」）
            use_party = gk in top_cases and bool(party) and per_party[party] >= 2
            label = self._case_label(gk, mem, party if use_party else None, None if use_party else party)
            # 件名の語で寄せる処理には、構成員に多く現れる語だけの名前を使う（表示はまとまりの名前のまま）
            self.case_words[gk] = self._case_label(gk, mem, party if use_party else None, None, display=False)
            node = ("case", gk)
            self.labels[node] = label
            self.why[node] = f"「{label}」の番号・件名を持つ資料を、見積・契約・連絡などの形式を問わずまとめました"
            self.protected.add(node)
            if gk.startswith(USER_CASE):
                self.case_departures.update(tuple(place[fid][:2]) for fid in mem
                                            if len(place[fid]) >= 2 and place[fid][1][0] == "subj")
            if gk not in top_cases or self.choices["cases"] == "inside":
                # 業務の分野の中に置く：構成員が多くいる場所（元のフォルダ）に番号のフォルダを作る
                spots = Counter(tuple(place[fid][:2]) for fid in mem if place[fid][0][0] in ("area", "unit", "func", "subj"))
                if not spots:
                    continue
                base = list(spots.most_common(1)[0][0])
                if spots.most_common(1)[0][1] * 2 < len(mem):
                    base = base[:1]
                self.case_home[gk] = base + [node]
                for fid in mem:
                    place[fid] = base + [node]
                continue
            home: list[tuple[str, str]] = list(parent[gk])
            if use_party:
                pn = ("party", M.fold(str(party)))
                shown = self._party_name(str(party), mem)
                self.labels[pn] = shown
                self.why[pn] = f"相手先「{shown}」との案件です（案件が {per_party[party]} 件あります）"
                self.protected.add(pn)
                home.append(pn)
            home.append(node)
            self.case_home[gk] = home
            for fid in mem:
                place[fid] = list(home)
                self.unsure.pop(fid, None)   # 番号で案件に入った：前の段の要確認（主題の確からしさ）は当たらない
        if self.RECORDS_WITH_PARTY:
            self._records_beside_party(cases, place)
        if self.BODY_KEY_CASES and self.topics:
            # 今の部署の分け方を保つ案（主題を使わない）では寄せない
            self._attach_body_key(place)
        # 同じ番号の資料を同じ件に。案件として最上位に出す件だけ（分野の中の番号のフォルダ＝機器・品番の系列には寄せない）
        self._attach_by_key(files, place, {gk: mem for gk, mem in cases.items() if gk in top_cases and gk not in events})
        if self.topics:
            # 番号の無い事柄の候補の資料も、案件の相手先・件名の語で案件へ寄せられる（寄せたほうを採る）
            numbered = {gk: mem for gk, mem in cases.items() if gk not in events}
            self._attach_to_cases(files, place, {gk: mem for gk, mem in numbered.items() if gk in top_cases}, party_of)
            self._attach_by_case_name(files, place, numbered)
        self._place_events(files, place, {gk: [fid for fid in mem if not any(ax == "case" for ax, _ in place[fid])]
                                          for gk, mem in events.items()})
        self._mark_event_weak(place)
        for gk, mem in cases.items():
            for fid in mem:
                m = self.mats[fid]
                if self.topics and m.project and m.project[0] == gk and m.project_score < T.SURE \
                        and place[fid][-1:] == [("case", gk)]:
                    self.unsure[fid] = (f"「{self.labels.get(('case', gk), gk)}」の資料という判定の確からしさが低いため"
                                        "（番号が無く、置き場所・日付・相手先から推しました）")

    def _place_events(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]],
                      events: dict[str, list[int]]) -> None:
        """番号の無い事柄（判定の担当の project "e:"＝短い期間のフォルダ）を置く。
        - そのフォルダの親フォルダの資料の半数以上が 1 つの案件に入っていれば、その案件の一部として案件へ寄せる
          （現場のフォルダの中の「契約」など）。
        - そうでなければ、構成員が多くいる分野の中に事柄のフォルダを作る。名前が親と同じになるときは作らない。"""
        home_of = {tuple(home): gk for gk, home in self.case_home.items()}
        case_of_file = {fid: home_of[tuple(p)] for fid, p in place.items() if tuple(p) in home_of}
        # 親フォルダ → その下（どの深さでも）の資料。事柄ごとに全部の資料を見ない（Codex 第 19 回：O(資料×事柄)）
        ups = {gk[2:].rsplit("/", 1)[0] for gk, mem in events.items() if len(mem) >= 2 and "/" in gk[2:]}
        under: dict[str, list[int]] = defaultdict(list)
        if ups:
            for f in files:
                parts = f.rel_path.split("/")[:-1]
                for k in range(1, len(parts) + 1):
                    d = "/".join(parts[:k])
                    if d in ups:
                        under[d].append(f.id)
        for gk, mem in sorted(events.items()):
            if len(mem) < 2:
                continue
            folder = gk[2:]
            up = folder.rsplit("/", 1)[0] if "/" in folder else ""
            ms = set(mem)
            near = [fid for fid in under.get(up, ()) if fid not in ms] if up else []
            owners = Counter(case_of_file[fid] for fid in near if fid in case_of_file)
            if owners and owners.most_common(1)[0][1] * 2 >= len(near):
                host = owners.most_common(1)[0][0]
                for fid in mem:
                    place[fid] = list(self.case_home[host])
                    self.unsure[fid] = (f"元のフォルダが案件「{self.labels.get(('case', host), host)}」の資料と"
                                        "同じ場所にあり、案件へ寄せたため")
                continue
            spots = Counter(tuple(place[fid][:2]) for fid in mem if place[fid][0][0] in ("area", "unit", "func", "subj"))
            if not spots:
                continue
            base = list(spots.most_common(1)[0][0])
            if spots.most_common(1)[0][1] * 2 < len(mem):
                base = base[:1]
            label = self._case_label(gk, mem, None)
            # 個人用・ダウンロードなどの置き場のフォルダ、親や主題と同じ名前のフォルダは事柄にしない
            if sum(1 for fid in mem if self.mats[fid].weak or self.mats[fid].personal) * 2 >= len(mem):
                continue
            near_names = {M.fold(self.labels.get(x, x[1])) for x in base} | \
                {M.fold(t) for fid in mem if fid in self.topic for t in (self.topic[fid].function, self.topic[fid].subject or "")}
            if M.fold(label) in near_names or M.nfkc(label) in M.GENERIC_FOLDER:
                continue
            node = ("case", gk)
            self.labels[node] = label
            self.why[node] = f"「{label}」のフォルダにまとまっていた、1 つの事柄（行事・申請など）の資料をまとめました"
            self.case_home[gk] = base + [node]
            for fid in mem:
                place[fid] = base + [node]

    @staticmethod
    def _major_dir(fids: list[int], top1: dict[int, str]) -> str:
        """資料の元の最上位のフォルダで最も多いもの（無ければ空）。"""
        c = Counter(top1[fid] for fid in fids if fid in top1)
        return c.most_common(1)[0][0] if c else ""

    def _case_parents(self, top_cases: set[str], cases: dict[str, list[int]],
                      party_of: dict[str, str | None]) -> dict[str, list[tuple[str, str]]]:
        """案件のフォルダの親を決める（案件のまとまりとは別の判定）。
        - 案件の資料の大分類（判定の担当の function）の多数を、その案件の分野とする。
        - 案件（番号を持つもの・相手先があり文書の種類が 2 つ以上のもの）が MAIN_WORK_CASES 件以上あるか、
          3 件以上で業務の資料の MAIN_WORK_PCT % 以上を占めるなら、その組織の主な仕事とみなして独立の最上位に
          まとめる。名前は元のフォルダ名のうち 8 割以上の案件に共通するもの（その組織の言葉）、無ければ相手先の
          ある案件が多いとき「顧客案件」、そうでなければ「<分野>の案件」か「案件」。
        - そうでない案件は、その分野の大分類の下に置く。分野が決まらない案件は最上位「案件」の下。"""
        fn_of: dict[str, str | None] = {}
        for gk in top_cases:
            c = Counter(self.topic[fid].function for fid in cases[gk] if fid in self.topic)
            fn_of[gk] = c.most_common(1)[0][0] if c and c.most_common(1)[0][1] * 2 >= len(cases[gk]) else None
        business = sum(1 for f in self.u.placeable() if not self.mats[f.id].system) or 1
        n_files = sum(len(cases[g]) for g in top_cases)
        out: dict[str, list[tuple[str, str]]] = {}
        forced = self.choices["cases"] == "top"
        if (forced and top_cases) or len(top_cases) >= MAIN_WORK_CASES or \
                (len(top_cases) >= 3 and n_files * 100 >= business * MAIN_WORK_PCT):
            # 案件が多く、資料の大きな割合を占める：その組織の主な仕事として独立の最上位にまとめる
            c = Counter(fn for fn in fn_of.values() if fn)
            fn = c.most_common(1)[0][0] if c and c.most_common(1)[0][1] * 2 >= len(top_cases) else None
            key = ("cases", "_")
            label = self._cases_label(sorted(top_cases), cases, party_of, fn)
            if self.CASES_UNDER_TOP and not forced:
                # 案件の資料の多くが、案件に寄せる前に同じ 1 つの最上位（部署・業務）にいた：その中に案件を置く
                members = [fid for gk in top_cases for fid in cases[gk]]
                tops: Counter[tuple[str, str]] = Counter(t for fid in members if (t := self._top_before.get(fid)))
                host = tops.most_common(1)[0] if tops else None
                if host:
                    # 案件の資料の多くが元あったフォルダと、受け皿の最上位の資料の多くが元あったフォルダが同じときだけ
                    top1 = {f.id: f.rel_path.split("/")[0] for f in self.u.placeable() if "/" in f.rel_path}
                    mset = set(members)
                    rest = [fid for fid, t in self._top_before.items() if t == host[0] and fid not in mset]
                    da, db = self._major_dir(members, top1), self._major_dir(rest, top1)
                    if not da or da != db:
                        host = None
                if host and host[0][0] in self.CASES_UNDER_KINDS and host[1] >= self.CASES_UNDER_MIN * len(members):
                    for gk in top_cases:
                        # 案件ごとに、その資料の多くが寄せる前にいた最上位の中に置く（ほかの部署の案件を連れて来ない）
                        tc = Counter(t for fid in cases[gk] if (t := self._top_before.get(fid)))
                        here = tc.most_common(1)[0][0] if tc else None
                        out[gk] = [here if here is not None and here[0] in self.CASES_UNDER_KINDS else host[0]]
                    return out
            if fn and label == f"{fn}の案件" and not forced:
                # 案件を表す組織の言葉が無く、案件の多くが 1 つの分野の資料なら、その分野のフォルダの中に
                # 案件のフォルダを並べる（「現場」と「現場の案件」を並べない）
                fx = self._func_node(fn)
                for gk in top_cases:
                    out[gk] = [fx]
                return out
            if fn and label == f"{fn}の案件":
                # 利用者がいちばん上に並べると選んだ：分野と並べても重ならない名前にする
                label = "案件"
            self.labels[key] = label
            self.why[key] = ("番号や件名から同じ案件と分かる資料を、文書の形式を問わず案件ごとにまとめました"
                             "（案件の数が多く、この組織の主な仕事と見て、1 つのフォルダに並べています）")
            self.protected.add(key)
            for gk in top_cases:
                out[gk] = [key]
            return out
        for gk in top_cases:
            fn = fn_of[gk]
            if fn:
                out[gk] = [self._func_node(fn)]
            else:
                key = ("cases", "_")
                self.labels.setdefault(key, "案件")
                self.why.setdefault(key, "番号や件名から同じ案件と分かる資料を、案件ごとにまとめました")
                self.protected.add(key)
                out[gk] = [key]
        return out

    def _cases_label(self, gks: list[str], cases: dict[str, list[int]], party_of: dict[str, str | None],
                     fn: str | None) -> str:
        """独立の最上位にする案件のまとまりの名前。元のフォルダ名で 8 割以上の案件に共通するもの（相手先名・
        番号・部署として大分類に読み替えたフォルダ名・中身を言わない名前は除く）を使う。"""
        per: Counter[str] = Counter()
        disp: dict[str, str] = {}
        parties = {M.fold(str(p)) for p in party_of.values() if p}
        tops = {M.fold(m.comps[0][0]) for m in self.mats.values() if m.comps} | \
            {M.fold(t.function) for t in self.topic.values()}
        kinds = {M.fold(str(self.mats[fid].doctype)) for g in gks for fid in cases[g] if self.mats[fid].doctype}
        for gk in gks:
            seen: set[str] = set()
            for fid in cases[gk]:
                m = self.mats[fid]
                for i, (lab, _k) in enumerate(m.comps):
                    k = M.fold(lab)
                    if i == 0 or k in tops:
                        continue   # 部署・置き場の名前（最上位の元のフォルダ）や大分類の名前は案件の種類を言わない
                    if k in parties or k in kinds or M.fold(gk) in k or re.search(r"\d", lab) or M.nfkc(lab) in M.GENERIC_FOLDER:
                        continue
                    seen.add(k)
                    disp.setdefault(k, lab)
            per.update(seen)
        if per:
            k, n = per.most_common(1)[0]
            if n * 5 >= len(gks) * 4 and n >= 2:
                return disp[k]   # ほぼすべての案件に共通する元のフォルダ名（一部の案件にしか合わない名前は使わない）
        with_party = sum(1 for gk in gks if party_of.get(gk))
        if with_party * 2 >= len(gks):
            return "顧客案件"
        return f"{fn}の案件" if fn else "案件"

    def _attach_by_case_name(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]],
                             cases: dict[str, list[int]]) -> None:
        """名前か元のフォルダ名に案件の件名の語（その案件にしか無い語：現場名・工事名など）を含む資料は、
        番号が無くても案件へ寄せる。どの案件の語か 1 つに決まるときだけ（要確認）。"""
        try:
            from ..analyze import jatext
        except Exception:
            return
        names = {f.id: M.fold(f.rel_path) for f in files}      # 名前と元のフォルダ名（現場名のフォルダなど）
        words: dict[str, set[str]] = {}
        # 相手先の名前は案件の語にしない（同じ相手先の別の資料まで寄ってしまう）
        parties = {M.fold(m.party) for m in self.mats.values() if m.party}
        cand: dict[str, set[str]] = {}
        for gk in cases:
            if gk not in self.case_home:
                continue
            lab = self.case_words.get(gk) or self.labels.get(("case", gk), "")
            cand[gk] = {M.fold(t.surface) for t in jatext.tokens(lab)
                        if ((t.pos == "固有名詞" and len(t.surface) >= 2) or (t.pos == "名詞" and len(t.surface) >= 3))
                        and not re.search(r"\d", t.surface)}
        in_party = _in_any({w for ws in cand.values() for w in ws}, parties)
        for gk, ws in cand.items():
            words[gk] = ws - in_party
        owner: Counter[str] = Counter(w for ws in words.values() for w in ws)
        has = _contained(names, owner)          # 資料 → 名前・元のフォルダ名に含む案件の語
        df: Counter[str] = Counter(w for ws in has.values() for w in ws)
        word_case = {w: gk for gk, ws in words.items() for w in ws if owner[w] == 1}
        member = {fid for mem in cases.values() for fid in mem}
        for f in files:
            if f.id in member or f.id in self.u.case_excluded or place[f.id][0][0] == "system" \
                    or any(ax == "case" for ax, _ in place[f.id]):
                continue
            hit = {word_case[w] for w in has.get(f.id, ()) if w in word_case
                   and df[w] <= 3 * len(cases[word_case[w]])}
            if len(hit) != 1:
                continue
            gk = next(iter(hit))
            place[f.id] = list(self.case_home[gk])
            self.unsure[f.id] = f"名前か元のフォルダ名に案件「{self.labels.get(('case', gk), gk)}」の件名の語があり、番号なしで寄せたため"

    def _attach_to_cases(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]],
                         cases: dict[str, list[int]], party_of: dict[str, str | None]) -> None:
        """番号の書かれていない資料でも、同じ相手先の案件があれば寄せる（相手先の案件が複数なら、名前・タグの
        語が多く重なる案件へ）。主題がはっきりしている資料（会社案内・顧客一覧など）は寄せない。"""
        by_party: dict[str, list[str]] = defaultdict(list)
        for gk in cases:
            if party_of.get(gk):
                by_party[M.fold(str(party_of[gk]))].append(gk)
        if not by_party:
            return
        member = {fid for mem in cases.values() for fid in mem}
        vocab: dict[str, Counter[str]] = {}
        periods: dict[str, set[str]] = {}
        idents: dict[str, set[str]] = {}
        for gk, mem in cases.items():
            c: Counter[str] = Counter()
            for fid in mem:
                m = self.mats[fid]
                c.update({M.fold(w) for w in m.words + m.case_names if len(w) >= 2})
            vocab[gk] = c
            periods[gk] = {str(self.mats[fid].period) for fid in mem if self.mats[fid].period}
            idents[gk] = {k for fid in mem for k, _d in self.mats[fid].ids}
        # 名前に含む相手先の名前（全部の相手先を資料ごとに照合しない。Codex 第 19 回）
        own_pk = {f.id: M.fold(pt) for f in files if (pt := self.mats[f.id].party)}
        party_in_name = _contained({f.id: M.fold(f.name) for f in files
                                    if f.id not in member and own_pk.get(f.id) not in by_party},
                                   [p for p in by_party if len(p) >= 2])
        for f in files:
            if f.id in member or place[f.id][0][0] in ("system", "cases") or f.id in self.u.case_excluded:
                continue        # 利用者が案件から外したファイルは、相手先が同じでも戻さない
            t = self.topic.get(f.id)
            if t is not None and t.conf == "high":
                continue
            m = self.mats[f.id]
            pk = M.fold(m.party) if m.party else None
            if pk not in by_party:
                hit = party_in_name.get(f.id, set())
                pk = next(iter(hit)) if len(hit) == 1 else None
            if pk is None:
                continue
            # 案件ごとの近さ：名前・タグの語の重なり、同じ番号、同じ期間。どの案件とも近くなければ寄せない。
            # 相手先の案件が複数あって近さが同じなら決めずに寄せない（Codex 第 2 回 2 章・a の 0291 → 0347）
            ws = {M.fold(w) for w in m.words + m.case_names if len(w) >= 2} - {pk}
            ids = {k for k, _d in m.ids}
            scored = sorted(((sum(1 for w in ws if vocab[gk][w]) + 2 * len(ids & idents[gk])
                              + (1 if m.period and m.period in periods[gk] else 0), gk) for gk in by_party[pk]),
                            reverse=True)
            top = scored[0][0]
            in_folder = pk in M.fold("/".join(f.rel_path.split("/")[:-1]))
            if len(scored) == 1 and top <= 0 and in_folder:
                top = 1         # 相手先の名前のフォルダにあり、その相手先の案件が 1 つだけ
            if top <= 0 or (len(scored) > 1 and scored[1][0] == top):
                continue
            gk = scored[0][1]
            place[f.id] = list(self.case_home[gk])
            self.unsure[f.id] = (f"相手先「{self.labels.get(('party', pk)) or party_of[gk]}」の案件に、"
                                 "番号なしで名前の語・期間の近さから寄せたため")

    # 元の場所から決まった相手先（判定の担当の party の source=path）をフォルダにする点の下限
    PARTY_PATH_SURE = 0.7
    # 候補の層（project の点 0.5 未満）の案件：gather＝要確認つきで案件のフォルダへ寄せる／mark＝元の場所に残して印だけ
    CANDIDATE_CASES = "gather"
    # 第 13 回：同じ番号を持つ資料を同じ件に。案件に入っていない資料の project・number の鍵（番号の facet。選ばれた
    # project の 1 つだけでなく全部）が、ちょうど 1 つの件の構成員 CASE_KEY_MIN 人以上（または件の番号そのもの）と
    # 同じで、その鍵を持つ資料の半分以上が件の構成員なら、その件へ寄せる（要確認）
    # （c +0.67・f は下の _own_number_differs と合わせて +0.96、ほかは同じ。元のフォルダ名を変えた版でも c・d・f が上がる）
    # 第 13 回：自分の名前に別の番号（同じ形の番号）がある資料は、所属の候補（near:*）の案件へ入れない（f +0.96）
    CASE_KEY_MIN = 2

    def _keys_of(self, fid: int) -> set[str]:
        """資料の番号の鍵：project の値（番号の無い事柄 e:・利用者の件 u:・案件名だけ n:・所属の候補 near:* は除く）と
        number の鍵。"""
        m = self.mats[fid]
        out = {v for v, _l, _s in m.facets.get("project", []) if not v.startswith(("e:", USER_CASE, "n:"))
               and not m.facet_src.get(("project", v), "").startswith("near:")}
        out |= {v.partition(":")[2] for v, _l, _s in m.facets.get("number", []) if v.partition(":")[2]}
        return out

    def _own_number_differs(self, m: M.Mat) -> bool:
        """所属の候補（near:*）で付いた project だが、自分の名前に同じ形の別の番号がある。"""
        if not m.project:
            return False
        src = m.facet_src.get(("project", m.project[0]), "")
        if not src.startswith("near:"):
            return False
        shape = re.sub(r"\d", "9", re.sub(r"[A-Za-z]", "A", m.project[0]))
        for v, _l, _s in m.facets.get("number", []):
            k = v.partition(":")[2]
            if m.facet_src.get(("number", v)) == "name" and k != m.project[0] \
                    and re.sub(r"\d", "9", re.sub(r"[A-Za-z]", "A", k)) == shape:
                return True
        return False

    def _attach_by_key(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]],
                       cases: dict[str, list[int]]) -> None:
        member = {fid for mem in cases.values() for fid in mem}
        holders: dict[str, Counter[str]] = defaultdict(Counter)
        for gk, mem in cases.items():
            if gk not in self.case_home:
                continue
            holders[gk][gk] += len(mem)
            for fid in mem:
                for k in self._keys_of(fid) - {gk}:
                    holders[k][gk] += 1
        # 件の外に多く出る鍵（機器の型番・品番など、件でなく物に付く番号）は使わない：鍵を持つ資料の半分以上が件の構成員
        df: Counter[str] = Counter(k for fid in self.mats for k in self._keys_of(fid))
        dfc: dict[str, int] = {}
        for f in files:
            p = place[f.id]
            if f.id in member or p[0][0] in ("system", "cases") or f.id in self.u.case_excluded \
                    or any(ax == "case" for ax, _v in p):
                continue
            hit: set[str] = set()
            for k in self._keys_of(f.id):
                h = holders.get(k)
                if h and len(h) == 1:
                    gk, n = next(iter(h.items()))
                    base = gk.partition("#r:")[0]
                    if base != gk and base not in cases and self.KEY_FAMILY:
                        # 定期の記録の件（〈番号〉#r:）と同じ番号の件は 1 つの番号の家族：番号を持つ資料の数え方では
                        # 件の資料も「件の中」と数える（RECORD_KEY_CASE で件と記録に分かれたとき。第 25 回）。
                        # 数えるのは、その鍵を実際に持つ資料だけ、中身の単位で（Codex 第 28 回 中9）
                        fam = {self._content(x) for x in (*cases.get(gk, ()), *self._all_cases.get(base, ()))
                               if k in self._keys_of(x)}
                        if k not in dfc:
                            dfc[k] = len({self._content(x) for x in self.mats if k in self._keys_of(x)})
                        n, dk = len(fam), dfc[k]
                    else:
                        dk = df[k]
                    if k == gk or (n >= self.CASE_KEY_MIN and n * 2 >= dk):
                        hit.add(gk)
            if len(hit) != 1:
                continue
            gk = hit.pop()
            place[f.id] = list(self.case_home[gk])
            self.unsure[f.id] = (f"「{self.labels.get(('case', gk), gk)}」の資料と同じ番号を持つため、"
                                 "その件に寄せました")

    def _party_folders(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]]) -> None:
        """元のフォルダから分かった相手先（「得意先/〈番号〉_〈名前〉」と、別の置き場の同じ番号の資料。判定の担当の
        party で source=path、点 0.7 以上）の資料が、案件に入らず 2 種類以上の文書にまたがるなら、その相手先の
        フォルダを、資料の多くがある分野の中に作って 1 か所に置く（見積・請求・契約を相手先ごとに）。
        相手先の名前のフォルダに無かった資料（請求書控えなど）は要確認。主題の案だけで行う。"""
        if not self.topics:
            return
        by: dict[str, list[int]] = defaultdict(list)
        label: dict[str, str] = {}
        srcs: dict[str, set[str]] = defaultdict(set)
        bsrc = ""
        for f in files:
            p = place[f.id]
            if not p or p[0][0] in ("system", "unsorted", "personal") or any(ax == "case" for ax, _v in p):
                continue
            m = self.mats[f.id]
            if not m.facets:
                continue
            best = None
            for v, lab, sc in m.facets.get("party", []):
                src = m.facet_src.get(("party", v), "")
                ok = sc >= self.PARTY_PATH_SURE and src == "path"
                if ok and (best is None or sc > best[2]):
                    best = (v, lab or v, sc)
                    bsrc = src
            if best is not None:
                k = M.fold(str(best[1]))
                by[k].append(f.id)
                srcs[k].add(bsrc)
                label.setdefault(k, str(best[1]))
        for k, mem in by.items():
            if len(mem) < max(2, self.min_subject):
                continue
            if "path" not in srcs[k]:
                # 名前・元のフォルダ名など 1 種類の手がかりだけの相手先はフォルダにしない。相手先の名前の元のフォルダが
                # 1 つの置き場（いちばん上の元のフォルダ）の下にあるときだけ（取引先ごとのフォルダを持つ組織）。
                # 部署ごとに同じ名前のフォルダがある相手先（どの部署も扱う発行元など）はフォルダにしない
                roots = {self.u.files[fid].rel_path.split("/", 1)[0] for fid in mem
                         if k in M.fold(self.u.files[fid].rel_path.rsplit("/", 1)[0])}
                if len(srcs[k]) < 2 or len(roots) != 1:
                    continue
            kinds = {self.mats[fid].doctype for fid in mem if self.mats[fid].doctype}
            dirs = {self.u.files[fid].rel_path.rsplit("/", 1)[0] for fid in mem}
            if len(kinds) < 2 and len(dirs) < 2:
                continue
            spots = Counter(place[fid][0] for fid in mem if place[fid][0][0] in ("area", "func"))
            if not spots:
                continue
            top = spots.most_common(1)[0][0]
            pn = ("party", k)
            shown = self._party_name(label[k], mem)
            self.labels.setdefault(pn, shown)
            self.why.setdefault(pn, f"相手先「{shown}」の見積・請求・契約などを、文書の種類を問わずまとめました")
            self.protected.add(pn)
            for fid in mem:
                place[fid] = [top, pn]
                # 元のフォルダのどれかの段が、その相手先そのもののフォルダ（「〈番号〉_〈名前〉」「〈名前〉」）なら寄せた
                # だけの資料ではない。名前を含むだけのフォルダ（「旧〈名前〉社向け」）は当たらない（Codex 第 5 回 中 8）。
                # ほかの理由で付いた要確認は消さない
                if not self._in_party_folder(fid, k):
                    self.unsure.setdefault(fid, f"相手先「{shown}」の番号を持つ資料と見て、その相手先のフォルダへ寄せたため")

    _PARTY_DIR_CODE = re.compile(r"^[A-Za-z]{0,4}\d[\w\-]*[\s_\-・.:：]+")

    def _in_party_folder(self, fid: int, k: str) -> bool:
        """元のフォルダのどれかの段の名前（並べ替えの番号・相手先の番号の頭を除く）が、相手先の名前と同じか。"""
        for comp in self.u.files[fid].rel_path.split("/")[:-1]:
            c = self._PARTY_DIR_CODE.sub("", M.clean_folder(M.nfkc(comp)))
            if M.fold(c) == k:
                return True
        return False

    def _business(self, fid: int) -> bool:
        f = self.u.files[fid]
        return any(f.values.get(a, NONE) != NONE for a in ("case", "series"))

    # ---------------------------------------------------------------- 4. 版違いを 1 か所に
    _MONTH = re.compile(r"^(?P<title>.+?)[_ ・-]+(?P<month>(?:(?:19|20)\d\d[年./-]?)?(?:0?[1-9]|1[0-2])月)$")

    def _separate_periods(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]]) -> None:
        """同じ場所に混じった複数の月次資料を分ける。異なる部署で同じ表を別々に作る場合にも対応する。

        本文の短いファイルにも効くよう、末尾の年月だけが違う明示的な月次名を使う。
        各系列には異なる 2 ヶ月以上が必要。案件・版・確認済みの記録・手動の設定は動かさない。
        """
        if self.choices["grain"] == "coarse":
            return
        owners: dict[str, tuple[str, str]] = {}
        by: dict[Path, dict[tuple[str, str], dict[str, list[int]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        for f in files:
            path = tuple(place[f.id])
            if not path or path[0][0] not in ("func", "area"):
                continue
            owners[M.fold(self._seg_text(path[0]))] = path[0]
            if "月" not in f.name or any(p in self.protected for p in path) or any(
                    f.values.get(a, NONE) != NONE for a in ("series", "case", "record")):
                continue
            m = self._MONTH.fullmatch(M.nfkc(f.name.rsplit(".", 1)[0]))
            if not m or len(m["title"]) < 3 or m["title"] in M.GENERIC_FOLDER:
                continue
            dept = M.fold(f.rel_path.split("/")[0]) if "/" in f.rel_path else ""
            if not re.search(r"(?:部|課|事業所|室|支店|チーム)$", dept):
                dept = ""
            by[path][dept, m["title"]][m["month"].lstrip("0")].append(f.id)
        for path, sets in by.items():
            runs = [(dept, name, months) for (dept, name), months in sets.items() if len(months) >= 2]
            if len(runs) < 2:
                continue
            same_title = Counter(title for dept, title, _ in runs if dept)
            for dept, name, months in runs:
                home = owners.get(dept, path[0])
                if dept and dept not in owners and same_title[name] > 1:
                    first = next(iter(months.values()))[0]
                    home = self._func_node(self.u.files[first].rel_path.split("/")[0])
                if home == path[0] and len(path) == 2 and M.fold(self._seg_text(path[1])) == M.fold(name):
                    continue
                sub = ("subj", f"record/{home[1]}/{name}")
                # 別部署にも同名の月次資料があるときは、検索結果でも区別できる名前にする。
                self.labels[sub] = (f"{self._seg_text(home)}の{name}" if dept and same_title[name] > 1 else name)
                self.why[sub] = f"「{name}」が複数の月にあるので、月ごとの記録を一緒に置きました"
                self.protected.add(sub)
                for ids in months.values():
                    for fid in ids:
                        place[fid] = [home, sub]
                        if home != path[0]:
                            self.unsure[fid] = "月ごとの記録を元の部署でまとめたため"

    @staticmethod
    def _record_owner(files: list[FileRec], owners: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
        """すべての回で、ファイル名に元の部署名の明記がある場合に限る。"""
        if len(files) < 2:
            return None
        roots = {M.fold(f.rel_path.split("/")[0]) for f in files}
        if len(roots) != 1:
            return None
        key = roots.pop()
        if len(key) < 3 or key not in owners or not re.search(r"(部|課|室|係|事業所|支店|グループ|チーム)$", key):
            return None
        if not all(key in M.fold(f.name) for f in files):
            return None
        return owners[key]

    def _series(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]]) -> None:
        """同じ系列（版違い・回ごと）・同じ様式（template）の資料を 1 か所に寄せる（多数の側へ。寄せたものは要確認）。
        系列は最も多い場所へ。様式は半数を超える場所があるときだけ（様式は部署をまたいで使われることがあるため）。
        番号で案件に入った資料は動かさず、寄せ先にも数えない。"""
        # 案件・相手先のフォルダに入った資料（番号・元のフォルダの相手先から）は動かさず、寄せ先にも数えない
        case_pinned = {fid for fid in place if any(ax in ("case", "party") for ax, _ in place[fid])}
        # 利用者の答えに由来する分野・主題に置いた資料も動かさない
        if self.USER_ANSWERS:
            case_pinned |= {fid for fid in place if (t := self.topic.get(fid)) is not None and t.user
                            and any(x in self.user_nodes for x in place[fid])}
        # 今の部署の分け方を保つ案（主題を使わない）では、様式で部署をまたいで寄せない
        # 定期の記録（record）は版違いと別の種類として、最後に 1 か所へ集める（古い回も残す。最新は選ばない）
        axes = (("series", "版違い・回ごとの資料"), ("template", "同じ様式の資料"), ("record", "定期の記録")) \
            if self.topics else (("series", "版違い・回ごとの資料"), ("record", "定期の記録"))
        # 部署と帳票名が一致する複数回の記録は、その部署の記録。ほかの部署の似た様式へ寄せない。
        owners = {M.fold(self._seg_text(p[0])): p[0] for p in place.values() if p and p[0][0] in ("func", "area")}
        # 一部の版だけがひな形と一致しても、版をそろえた後にその 1 件だけを動かさない。
        partial_templates: set[str] = set()
        first_template: dict[str, str] = {}
        for f in files:
            ser = f.values.get("series", NONE)
            form = f.values.get("template", NONE)
            if ser != NONE and first_template.setdefault(ser, form) != form:
                partial_templates.add(ser)
        for axis, word in axes:
            by: dict[str, list[int]] = defaultdict(list)
            for f in files:
                if axis == "template" and f.values.get("series", NONE) in partial_templates:
                    continue
                v = f.values.get(axis, NONE)
                if v != NONE:
                    by[v].append(f.id)
            for g, members in by.items():
                if len(members) < 2:
                    continue
                if axis == "template" and len({t.subject for fid in members
                                                if (t := self.topic.get(fid)) and t.recurring}) > 1:
                    continue  # 同じ様式で別業務の定例資料をまとめない
                # 定期の記録を案件・相手先より優先する選択（RECORD_OVER_PIN）では、案件・相手先に入った回も記録の
                # 場所へ動かす（寄せ先は、案件・相手先に入っていない回の多い場所のまま）
                pinned = set() if (axis == "record" and self.RECORD_OVER_PIN) else case_pinned
                spots: Counter[tuple[tuple[str, str], ...]] = Counter()
                for fid in members:
                    p = tuple(place[fid])
                    if p and p[0][0] in ("unsorted", "personal", "system"):
                        continue
                    if fid in case_pinned:
                        continue      # 案件の中の 1 件（その案件で使った様式）に、案件の外の資料を寄せない
                    w = 2 if self.mats[fid].weak is False else 1
                    spots[p] += w
                if not spots:
                    continue
                home_t, n = spots.most_common(1)[0]
                if axis == "template" and n * 2 <= sum(spots.values()):
                    continue
                home = list(home_t)
                name = _norm_label(self.u.labels.get((axis, g)) or g[2:])
                if axis == "record" and self.topics and not pinned.intersection(members):
                    owner = self._record_owner([self.u.files[fid] for fid in members], owners)
                    if owner and owner != home[0]:
                        home = [owner]
                        if self.choices["grain"] != "coarse":
                            node = ("subj", "record/" + g)
                            self.labels[node] = name
                            self.why[node] = (f"ファイル名と元のフォルダの両方に「{self._seg_text(owner)}」があるので、"
                                              "この部署の定期記録として各回を一緒に置きました")
                            self.protected.add(node)
                            home.append(node)
                        for fid in members:
                            place[fid] = list(home)
                            self.unsure.pop(fid, None)
                        continue
                for fid in members:
                    if tuple(place[fid]) == home_t or place[fid][0][0] == "system":
                        continue
                    if fid in pinned:
                        continue
                    if fid in case_pinned:
                        self.record_unpinned += 1
                    place[fid] = list(home)
                    if self.topics:
                        self.unsure[fid] = f"{word}（「{name}」）の多くがある場所へ寄せたため"
        if self.record_unpinned:
            self.notes.append(f"定期の記録を案件・相手先のフォルダより優先し、{self.record_unpinned} 件を記録の場所へ移しました")

    # ---------------------------------------------------------------- 5. 小さい業務の分野
    def _small_areas(self, files: list[FileRec], place: dict[int, list[tuple[str, str]]]) -> None:
        size: Counter[tuple[str, str]] = Counter(place[f.id][0] for f in files)
        small = {a for a, n in size.items() if a[0] in ("area", "func") and n < self.min_folder}
        if not small:
            return
        for f in files:
            p = place[f.id]
            if p[0] in small and not any(x in self.protected for x in p):
                # 小さい分野のファイルは、票で別の分野へ。だめなら「その他の業務」
                best, _sc, _why = self.vote(f)
                if best is not None and best[0] not in small:
                    place[f.id] = list(best)
                else:
                    place[f.id] = [("misc", "_")] + p

    # 案件の最上位を部署・業務の中に置く（第 17・18 回）：案件が多く独立の最上位にまとめるときでも、案件の資料の
    # CASES_UNDER_MIN 以上が案件に寄せる前に同じ 1 つの最上位（種類 CASES_UNDER_KINDS）にいて、案件の資料と
    # その最上位の資料の元の最上位のフォルダの最多が同じなら、案件ごとにその資料の多くがいた最上位の中に置く。
    # 切（False）にすると、案件を「顧客案件」などの 1 つの最上位にまとめる（利用者の設定の候補）
    CASES_UNDER_TOP = True
    CASES_UNDER_MIN = 0.5
    CASES_UNDER_KINDS: tuple[str, ...] = ("area", "func", "unit")   # 下に入れてよい最上位の種類（area・unit は元のフォルダ由来）

    # ---------------------------------------------------------------- 6. 大きさをそろえる
    def _normalize(self, place: dict[int, list[tuple[str, str]]]) -> dict[int, Path]:
        paths: dict[int, list[tuple[str, str]]] = {fid: list(p) for fid, p in place.items()}
        # 中身を言わない名前（資料・その他・メモ）のフォルダは親に吸収
        for fid, p in paths.items():
            paths[fid] = [x for i, x in enumerate(p) if not (i > 0 and x[0] == "unit"
                                                              and self._generic(x))]
        self._merge_same_names(paths)
        for _round in range(4):
            changed = self._fold_small(paths)
            changed |= self._fold_chains(paths)
            if not changed:
                break
        self._limit_top(paths)
        # 割った後もまだ上限を超える場所は、もう一段だけ別の分け方で割る（最大 3 回）
        for rnd in range(3):
            if not self._split_big(paths, first=rnd == 0):
                break
        return {fid: tuple(p) for fid, p in paths.items()}

    def _merge_same_names(self, paths: dict[int, list[tuple[str, str]]]) -> None:
        """同じ親の下で同じ名前になるフォルダ（別の部署の「月報」と「月報」など）は 1 つにする。
        最上位では、元の部署のフォルダの名前が業務の大分類の名前と重なるもの（「総務部」と「総務」、「施設」と
        「施設・設備」）を、大分類の側にまとめる（並べると利用者がどちらに入れるか迷うため）。"""
        funcs = {x for p in paths.values() if p and p[0][0] == "func" for x in [p[0]]}
        part_of: dict[str, tuple[str, str]] = {}
        for x in funcs:
            lab = M.nfkc(self.labels.get(x, x[1]))
            part_of.setdefault(M.fold(lab), x)
            part_of.setdefault(re.sub(r"(部|課|室|係|グループ|チーム)$", "", M.fold(lab)), x)
            for part in re.split(r"[・/／]", lab):
                if len(part) >= 2:
                    part_of.setdefault(M.fold(part), x)
        if part_of:
            for fid, p in paths.items():
                if p and p[0][0] == "area":
                    name = re.sub(r"(部|課|室|係|グループ|チーム)$", "", M.fold(self._seg_text(p[0])))
                    y = part_of.get(name)
                    if y is not None:
                        paths[fid] = [y] + p[1:]
        for depth in range(1, 6):
            first: dict[tuple[Path, str], tuple[str, str]] = {}
            for fid, p in sorted(paths.items()):
                if len(p) <= depth or p[0][0] == "system":
                    continue
                x = p[depth]
                if x in self.protected or x[0] in ("case", "party", "series"):
                    continue
                k = (tuple(p[:depth]), M.fold(_norm_label(self._seg_text(x))))
                y = first.setdefault(k, x)
                if y != x:
                    paths[fid] = p[:depth] + [y] + p[depth + 1:]

    def _generic(self, x: tuple[str, str]) -> bool:
        seg = self._seg_text(x)
        return M.nfkc(seg) in M.GENERIC_FOLDER

    def _tree_counts(self, paths: dict[int, list[tuple[str, str]]]) -> tuple[Counter, dict]:
        desc: Counter[Path] = Counter()
        children: dict[Path, set[Path]] = defaultdict(set)
        for p in paths.values():
            for i in range(1, len(p) + 1):
                desc[tuple(p[:i])] += 1
                if i > 1:
                    children[tuple(p[:i - 1])].add(tuple(p[:i]))
        return desc, children

    def _fold_small(self, paths: dict[int, list[tuple[str, str]]]) -> bool:
        desc, _ch = self._tree_counts(paths)
        # 判定の担当が付けた主題（subj）のフォルダは 2 件から残す（分野の直下に残るファイルを減らす。5 データで点が
        # 下がらず a・c・dev300 で上がった）。そのほか（分けるために作ったフォルダ）は min_folder 件から
        small = {k for k, n in desc.items() if len(k) > 1
                 and n + self.case_departures[k] < (self.min_subject if k[-1][0] == "subj" else self.min_folder)
                 and k[-1] not in self.protected and k[0][0] != "system"}
        if not small:
            return False
        for fid, p in paths.items():
            for i in range(2, len(p) + 1):
                if tuple(p[:i]) in small:
                    paths[fid] = p[:i - 1]
                    break
        return True

    def _fold_chains(self, paths: dict[int, list[tuple[str, str]]]) -> bool:
        """子が 1 つだけで、直下にファイルの無いフォルダは、子を自分に吸収する（番号・名称の子なら子を残して自分を消す）。"""
        desc, children = self._tree_counts(paths)
        direct: Counter[Path] = Counter(tuple(p) for p in paths.values())
        changed = False
        for k in sorted(desc, key=len):
            ch = children.get(k, set())
            if len(ch) != 1 or direct.get(k, 0) > 0 or k[-1][0] in ("unsorted", "personal", "system", "misc") \
                    or k[0][0] == "system" or k[-1] in self.user_nodes:
                continue
            c = next(iter(ch))
            if c[-1] in self.recurring_nodes or (c[-1][0] == "subj" and c[-1][1].startswith("record/")):
                continue   # 部署名や反復資料の題名を消して「総務/2024年」等に戻さない
            keep_child = c[-1] in self.protected or c[-1][0] == "case"
            for fid, p in paths.items():
                if tuple(p[:len(c)]) == c:
                    if keep_child:
                        paths[fid] = p[:len(k) - 1] + p[len(k):]
                    else:
                        paths[fid] = p[:len(k)] + p[len(c):]
            changed = True
            break
        return changed

    def _limit_top(self, paths: dict[int, list[tuple[str, str]]]) -> None:
        kinds = ("area", "func", "case", "cases", "party")
        tops = Counter(p[0] for p in paths.values() if p and p[0][0] in kinds)
        # 未整理・個人の資料・その他の業務なども最上位の数に入れる
        others = {p[0] for p in paths.values() if p and p[0][0] not in kinds}
        if len(tops) + len(others) <= self.max_top:
            return
        room = self.max_top - len(others | {("misc", "_")})
        keep = {a for a, _n in tops.most_common(max(1, room))} | {a for a in tops if a[0] == "cases"} \
            | (tops.keys() & self.user_nodes)
        for fid, p in paths.items():
            if p and p[0][0] in ("area", "func", "case") and p[0] not in keep:
                paths[fid] = [("misc", "_")] + p

    def _split_big(self, paths: dict[int, list[tuple[str, str]]], first: bool = True,
                   only_forced: bool = False) -> bool:
        direct: dict[Path, list[int]] = defaultdict(list)
        for fid, p in paths.items():
            direct[tuple(p)].append(fid)
        split_at = max(4 * self.min_folder, int(self.s.get("compose_split_at", 15)))
        if not first:
            split_at = self.cap       # 2 回目からは上限を超えるところだけ
        changed = False
        for k, fids in list(direct.items()):
            if k and k[0][0] in ("system", "unsorted"):
                continue        # システム用は元の構成のまま、未整理は理由と文書の種類で分ける（unsorted_split）
            # 「まとめすぎ」の直しは、名前を仕上げたあとの道筋（利用者が見たフォルダ）で当てる（_forced_split_after）
            forced = only_forced and k in self.forced and k not in self.split_done
            if only_forced and not forced:
                continue
            # 案件のフォルダは上限までは割らない（1 つの案件は 1 か所で見えるほうが探しやすい）
            # 版違いを寄せた 1 件だけに題名の印が無くても、残りの資料の分け方を変えない。
            recurring = any(x in self.recurring_nodes for x in k)
            limit = self.cap if recurring or (k and k[-1][0] == "case") else split_at
            if len(fids) <= limit and not forced:
                continue
            best = self._best_split(fids, k, forced, recurring=recurring)
            if best is None:
                continue
            ax, groups = best
            if ax not in ("series", "qualifier"):
                groups = self._keep_versions(fids, ax, groups)
                if not groups or (len(groups) == 1 and not forced):
                    continue
            changed = True
            if ax == "fy" and recurring:
                split = {fid for members in groups.values() for fid in members}
                if len(fids) - len(split) > self.cap:
                    hold = ("hold", "year")
                    self.labels[hold] = "年度を要確認" if self._year_mode() == "fy" else "年を要確認"
                    self.why[hold] = "年を判断できない資料や、保管先の年が版ごとに異なる資料をまとめています"
                    for fid in fids:
                        if fid not in split:
                            paths[fid] = [*k, hold]
                            self.unsure.setdefault(fid, "同じ年にまとめられる確かな日付がないため")
            if forced:
                self.split_done.add(k)
            for v, members in groups.items():
                if len(members) < self.min_folder:
                    continue
                for fid in members:
                    paths[fid] = list(k) + [(ax, v)]
                if ax in ("series", "term"):
                    self.labels[(ax, v)] = _norm_label(self.u.labels.get((ax, v)) or v[2:])
                    self.why[(ax, v)] = (f"「{self.labels[(ax, v)]}」の版や回をまとめました" if ax == "series" else
                                         f"名前や本文に「{self.labels[(ax, v)]}」が共通する資料です")
                elif ax == "doctype":
                    self.labels[(ax, v)] = v
                    self.why[(ax, v)] = f"名前や題名から「{v}」と分かる資料です"
                elif ax == "qualifier":
                    self.labels[(ax, v)] = v
                    self.why[(ax, v)] = f"同じ題名の資料が多く、複数の資料のファイル名に「{v}」と補足されています"
                elif ax == "fy" and (ax, v) not in self.why:
                    self.labels.setdefault((ax, v), self.u.label("fy", v))
                    self.why[(ax, v)] = f"資料や元の場所にある日付をもとに{self.labels[(ax, v)]}の資料とその版を集めました"
        return changed

    # 大きすぎない場所（上限以下）を割るのは、まとまり（版違い・共通の語・文書の種類）に入る資料がこの割合以上のとき。
    # 第 21 回で 0.4 → 0.3（k の 28 件の葉に版違いの 2 群（6 件・5 件）があり、残りが雑多で 4 割に届かず割れなかった。
    # 0.1〜0.3 で k だけが同じように変わり、a〜f・dev の plan.csv は変わらない）。封印の確認を待つ条件つき
    SPLIT_COVER = 0.3

    def _numbered_revisions(self, fids: list[int], series: dict[str, list[int]]) -> Iterable[list[int]]:
        """同一の配置先の中だけで、文書番号と題名が一致し、末尾の版が異なる資料を探す。
        まとまりの候補を採用せず、別案件や定期記録、利用者が外した資料はそのままにする。"""
        by_name: dict[tuple, list[tuple[int, str]]] = defaultdict(list)
        for fid in fids:
            f = self.u.files[fid]
            if (fid in self.u.series_excluded or fid in self.u.case_excluded
                    or f.values.get("record", NONE) != NONE):
                continue
            rev = M.numbered_revision(f.name)
            if rev:
                m = self.mats[fid]
                by_name[rev[0], f.values.get("case", NONE), m.project, m.party].append((fid, rev[1]))
        for matches in by_name.values():
            if len(matches) < 2 or len({mark for _, mark in matches}) < 2:
                continue
            ids = [fid for fid, _ in matches]
            # 写しだけで一つの系列になっている場合もある。どの既存の系列も一部だけ動かさない。
            keys = Counter(self.u.files[fid].values.get("series", NONE) for fid in ids)
            if NONE not in keys and len(keys) == 1:
                continue
            if all(len(series[k]) == n for k, n in keys.items() if k != NONE):
                yield ids

    def _common_folder_year(self, ids: list[int]) -> str | None:
        """代表を選んだ場所がバックアップでも、同じ版の写しを含めた全版に共通する保管先の年を照合する。"""
        if not hasattr(self, "_copies"):
            self._copies: dict[int, list[int]] = defaultdict(list)
            for f in self.u.files.values():
                if f.action == "dup_copy" and f.rep_id is not None:
                    self._copies[f.rep_id].append(f.id)
        if not any(fid in self._copies for fid in ids):
            return None
        common: set[tuple[str, str]] | None = None
        for fid in ids:
            places: set[tuple[str, str]] = set()
            for other in (fid, *self._copies.get(fid, ())):
                file, mat = self.u.files[other], self.mats[other]
                if not mat.period or mat.origin or mat.personal or mat.system:
                    continue
                if fid != other and M.copy_name(file.name).casefold() != M.copy_name(self.u.files[fid].name).casefold():
                    continue
                folder = file.rel_path.rpartition("/")[0]
                if folder:
                    places.add((folder, self.year_of(other, use_mtime=False)[0]))
            common = places if common is None else common & places
            if not common:
                return None
        years = {year for _, year in common or ()}
        return next(iter(years)) if len(years) == 1 else None

    def _keep_versions(self, fids: list[int], ax: str, groups: dict[str, list[int]]) -> dict[str, list[int]]:
        """大きいフォルダを割るとき、まとめた版を元の保管場所や日付だけで分断しない。
        年が競合するときはファイル名や文書の明記を優先する。決められない束は元の親に残す。"""
        series: dict[str, list[int]] = defaultdict(list)
        for fid in fids:
            code = self.u.files[fid].values.get("series", NONE)
            if code != NONE:
                series[code].append(fid)
        by_name = list(self._numbered_revisions(fids, series)) if ax == "fy" else []
        if not series and not by_name:
            return groups
        where = {fid: key for key, ids in groups.items() for fid in ids}
        changed = False
        for i, ids in enumerate([*series.values(), *by_name]):
            if len(ids) < 2 or len({where.get(fid) for fid in ids}) == 1:
                continue
            choices: set[str] = set()
            if ax == "fy":
                for fid in ids:
                    m = self.mats[fid]
                    periods = m.facets.get("period")
                    if not periods:
                        continue
                    val = max(periods, key=lambda row: row[2])[0]
                    if m.facet_src.get(("period", val)) in ("name", "title", "body", "user"):
                        choices.add(self.year_of(fid, use_mtime=False)[0])
            inferred = i >= len(series)
            if inferred and len(choices) > 1:
                continue  # 明記された年が違う資料には、名前だけの推定を使わない
            common = self._common_folder_year(ids) if ax == "fy" and not choices else None
            chosen = next(iter(choices)) if len(choices) == 1 else common
            for fid in ids:
                if common and common in groups and where.get(fid) != common:
                    self.unsure.setdefault(fid, "版ごとの写しも含めて共通の保管先の年を使ったため")
                elif inferred and not common:
                    self.unsure.setdefault(fid, "名前と番号が同じで版の表記が異なり、年を確認する必要があるため")
                if chosen and chosen in groups:
                    where[fid] = chosen
                else:
                    where.pop(fid, None)
            changed = True
        if not changed:
            return groups
        revised: dict[str, list[int]] = defaultdict(list)
        for fid in fids:
            if fid in where:
                revised[where[fid]].append(fid)
        return {v: ids for v, ids in revised.items() if len(ids) >= self.min_folder}

    _SUPPLEMENT = re.compile(r"\(([^()]{2,24})\)")
    _NOT_GROUP = re.compile(r"(?:(?:第?\d+)?版|v[.\d]+|rev[.\d]+|改訂?|修正|最終|確定|案|差替え?|コピー|copy)\s*\d*", re.I)

    def _supplements(self, fids: list[int], k: Path) -> dict[str, list[int]]:
        """同題の大量資料は年を優先した後、括弧で明記された支店名や対象などで分ける。
        版の違いだけでは子を作らない。版により補足が違えば、親の直下にまとめて残す。"""
        if any(ax == "qualifier" for ax, _ in k):
            return {}
        base = next((M.fold(self._seg_text(x)) for x in k if x in self.recurring_nodes), "")
        groups: dict[str, list[int]] = defaultdict(list)
        votes: Counter[str] = Counter()
        series: dict[str, list[int]] = defaultdict(list)
        for fid in fids:
            key = self.u.files[fid].values.get("series", NONE)
            series[key if key != NONE else f"f:{fid}"].append(fid)
        for members in series.values():
            terms: set[str] = set()
            for fid in members:
                stem = M.nfkc(self.u.files[fid].name.rsplit(".", 1)[0])
                for match in self._SUPPLEMENT.finditer(stem):
                    word = match[1].strip()
                    if (not word or not any(ch.isalpha() for ch in word) or self._NOT_GROUP.fullmatch(word)
                            or M.fold(word) in base or word in M.GENERIC_FOLDER):
                        continue
                    terms.add(word)
            if len(terms) == 1:
                term = terms.pop()
                groups[term].extend(members)
                votes[term] += 1
        groups = {v: ids for v, ids in groups.items() if votes[v] >= 2 and len(ids) >= self.min_folder}
        if len(groups) < 2 or sum(map(len, groups.values())) * 2 < len(fids):
            return {}
        return groups

    def _best_split(self, fids: list[int], k: Path, forced: bool, *, recurring: bool = False) -> tuple[str, dict[str, list[int]]] | None:
        best: tuple[float, str, dict[str, list[int]]] | None = None
        used_axes = {ax for ax, _v in k}
        big = len(fids) > self.cap or forced
        # 見せるタグ（tag）は構成に使わない。割る軸は版違いのまとまり・名前の共通語・文書の種類・年度
        axes: tuple[str, ...] = ("series", "term", "doctype", "fy") if big else ("series", "term", "doctype")
        if recurring and not forced:
            # 同じ題名に含まれる一語を、さらに下のフォルダ名にはしない。
            axes = ("fy",) if self.choices["year"] == "none" and ("hold", "year") not in k else ()
        in_case = any(a == "case" for a in used_axes)
        for ax in axes:
            if ax in used_axes:
                continue
            groups: dict[str, list[int]] = defaultdict(list)
            for fid in fids:
                if ax in ("series", "term"):
                    v = self.u.files[fid].values.get(ax, NONE)
                elif ax == "doctype":
                    v = self.mats[fid].doctype or NONE
                else:
                    v = self.year_of(fid, use_mtime=False)[0]
                groups[v].append(fid)
            real = {v: m for v, m in groups.items() if v != NONE and len(m) >= self.min_folder}
            if len(real) < 2 and not (forced and real):
                continue
            covered = sum(len(m) for m in real.values())
            if not big and covered < len(fids) * self.SPLIT_COVER:
                continue        # 大きすぎない場所は、SPLIT_COVER 以上がまとまりに入るときだけ割る
            biggest = max(len(m) for m in real.values())
            # 多く覆い、偏らず、フォルダの数がほどほどのものを良しとする
            score = covered / len(fids) - 0.5 * (biggest / max(1, covered)) - 0.01 * len(real)
            if ax == "fy":
                score -= 0.15      # 年度は最後の手段（業務の内容を表さない）
            if in_case and ax == "doctype":
                score += 0.3       # 案件の中は、見積・契約・報告のような段階（文書の種類）で分けるのが探しやすい
            if best is None or score > best[0]:
                best = (score, ax, real)
        weak = best is None or sum(len(m) for m in best[2].values()) * 2 < len(fids)
        if weak and recurring and not forced:
            parts = self._supplements(fids, k) if big else {}
            return ("qualifier", parts) if parts else None
        if weak and big:
            # 上限を超えるのに中身では割れない（連番の画像・出力ファイルなど）：元のフォルダの、共通部分の
            # 1 つ下の階層で割る（元の人が付けた分け方を使う。最後の手段）
            dirs = {fid: self.u.files[fid].rel_path.split("/")[:-1] for fid in fids}
            common = 0
            ds = list(dirs.values())
            while ds and all(len(d) > common and d[common] == ds[0][common] for d in ds):
                common += 1
            groups = defaultdict(list)
            for fid, d in dirs.items():
                groups["/".join(d[:common + 1]) if len(d) > common else NONE].append(fid)
            real = {v: m for v, m in groups.items() if v != NONE and len(m) >= self.min_folder}
            if len(real) >= 2 and (best is None or sum(len(m) for m in real.values()) >
                                   sum(len(m) for m in best[2].values())):
                for v in real:
                    self.labels[("sub", v)] = M.clean_folder(v.split("/")[-1]) or v.split("/")[-1]
                    self.why[("sub", v)] = (f"件数が多く中身では分けられないため、元のフォルダ「{v.split('/')[-1]}」"
                                            "の分け方を使いました")
                return "sub", real
        if best is None:
            return None
        return best[1], best[2]

    # ---------------------------------------------------------------- 組み立て方の違い
    # ---------------------------------------------------------------- 年度
    def _year_mode(self) -> str:
        """年度（4 月始まりなど）と暦年のどちらで切るかを、調査の中で 1 つに決める：名前・本文の日付で
        年度（FY・年月）が分かる資料と、年だけが分かる資料の多い方。同じなら年度。"""
        if not hasattr(self, "_ymode"):
            c = Counter(str(m.period).split(":")[0] for m in self.mats.values() if m.period)
            self._ymode = "cy" if c["cy"] > c["fy"] else "fy"
        return self._ymode

    def mtime_trusted(self) -> bool:
        """更新日時を年度の手がかりに使ってよいか。走査の直前の複製や移行で更新日時が書き換わった疑いがあれば
        使わない：(1) 日付の分からない資料の更新日時が、ごく短い期間（3 日）に半分以上そろっている。
        (2) 更新日時から推した年度が直近の 1 つの年度に 8 割以上集まるのに、名前・本文の日付で分かる資料は
        その年度に半分も無い（中身の年度は散っているのに、更新日時だけが新しい）。"""
        if not hasattr(self, "_mtime_ok"):
            undated = [f for f in self.u.placeable() if not self.mats[f.id].period and f.mtime_ns]
            ts = sorted(f.mtime_ns for f in undated)
            span = 3 * 86400 * 10**9
            best = j = 0
            for i, t in enumerate(ts):
                while ts[j] < t - span:
                    j += 1
                best = max(best, i - j + 1)
            ok = not (len(ts) >= MTIME_CLUSTER_MIN and best * 2 >= len(ts))
            if ok and len(undated) >= MTIME_CLUSTER_MIN:
                mode = self._year_mode()
                my = Counter(self._mtime_year(f.id, mode) for f in undated)
                cy = Counter(self._period_year(self.mats[f.id], mode)[0]
                             for f in self.u.placeable() if self.mats[f.id].period)
                latest = max(my, key=lambda v: int(v.split(":", 1)[1]))
                if my[latest] * 10 >= len(undated) * 8 and sum(cy.values()) >= MTIME_CLUSTER_MIN \
                        and cy[latest] * 2 < sum(cy.values()):
                    ok = False
            self._mtime_ok = ok
        return self._mtime_ok

    def _mtime_year(self, fid: int, mode: str) -> str:
        m = self.mats[fid]
        ns = self.u.files[fid].mtime_ns       # 今の更新日時（分析のあとで変わっていてもこちら）
        if not ns and m.period_mtime:
            return str(m.period_mtime) if mode == "fy" or not str(m.period_mtime).startswith("fy:") \
                else f"cy:{str(m.period_mtime).split(':', 1)[1]}"
        t = time.localtime(ns / 1e9)
        start = int(self.s.get("fiscal_year_start_month", 4) or 4)
        yr = t.tm_year if mode == "cy" or t.tm_mon >= start else t.tm_year - 1
        return f"{mode}:{yr}"

    @staticmethod
    def _period_year(m: M.Mat, mode: str) -> tuple[str, str]:
        # 年度から暦年には逆算できない。例：4 月始まりなら 2025 年 1 月は 2024 年度。
        if mode == "cy" and m.calendar_year:
            return f"cy:{m.calendar_year}", "content"
        kind, year = str(m.period).split(":", 1)
        return f"{mode}:{year}", "content" if kind == mode else "approx"

    def year_of(self, fid: int, use_mtime: bool = True) -> tuple[str, str]:
        """ファイルの年のフォルダの値と根拠。値は fy:2025（年度）か cy:2025（暦年）で、調査の中でどちらか一方。
        根拠は content（名前・本文の日付）・approx（年だけ／年度だけが分かり、もう一方に読み替えた）・
        mtime（日付が無く更新日時から）・none（手がかりなし。値は NONE）。"""
        mode = self._year_mode()
        m = self.mats[fid]
        if m.period:
            key, src = self._period_year(m, mode)
        elif use_mtime and not self.mtime_trusted() and (m.period_mtime or self.u.files[fid].mtime_ns):
            return NONE, "mtime_bad"
        elif use_mtime and (m.period_mtime or self.u.files[fid].mtime_ns):
            if not self.u.files[fid].mtime_ns and not m.period_mtime:
                return NONE, "none"
            key = self._mtime_year(fid, mode)
            src = "mtime"
        else:
            return NONE, "none"
        y = key.split(":", 1)[1]
        self.labels[("fy", key)] = f"{y}年度" if mode == "fy" else f"{y}年"
        return key, src

    YEAR_WHY = {"content": "", "approx": "年度は名前や本文の年から推しました",
                "mtime": "名前や本文に日付が無いため、年度はファイルの更新日時から推しました",
                "mtime_bad": "名前や本文に日付が無く、更新日時は同じ時期にそろっていて（複製や移行の疑い）年度の"
                             "手がかりにならないため、年度不明にしました"}

    def _by_year(self, tree: dict[int, Path], depth: int = 0) -> dict[int, Path]:
        """年度の段を入れる。depth=0 は最上位、1 は最上位のフォルダのすぐ下（案件の中には入れない）。
        同じ年は根拠（名前・本文の日付／更新日時）によらず 1 つのフォルダにまとめ、根拠は「なぜここに」で伝える。"""
        out: dict[int, Path] = {}
        srcs: dict[str, Counter[str]] = defaultdict(Counter)
        for fid, p in tree.items():
            if p and p[0][0] in ("unsorted", "personal", "system"):
                out[fid] = p
                continue
            v, src = self.year_of(fid)
            rest = tuple(x for x in p if x[0] != "fy")
            if depth and (len(rest) < 1 or any(x[0] in ("case", "cases", "party") for x in rest[:depth])):
                out[fid] = rest
                continue
            self.year_src[fid] = src
            srcs[v][src] += 1
            out[fid] = rest[:depth] + (("fy", v),) + rest[depth:]
        # 古い年で件数の少ないもの（いちばん古い方から、件数の足りる年の手前まで）は「N年度以前」に 1 つにする
        mode = self._year_mode()
        years = sorted((v for v in srcs if v != NONE), key=lambda v: int(v.split(":", 1)[1]))
        old: list[str] = []
        for v in years:
            if sum(srcs[v].values()) >= self.min_folder:
                break
            old.append(v)
        if len(old) >= 2 and len(old) < len(years):
            last = old[-1].split(":", 1)[1]
            okey = f"{mode}:<={last}"
            self.labels[("fy", okey)] = f"{last}年度以前" if mode == "fy" else f"{last}年以前"
            merged: Counter[str] = Counter()
            for v in old:
                merged.update(srcs.pop(v))
            srcs[okey] = merged
            olds = set(old)
            out = {fid: tuple(("fy", okey) if x[0] == "fy" and x[1] in olds else x for x in p)
                   for fid, p in out.items()}
        for v, c in srcs.items():
            lab = self.u.label("fy", v) if v == NONE else self.labels[("fy", v)]
            n = sum(c.values())
            if v == NONE:
                self.labels[("fy", v)] = lab
                self.why[("fy", v)] = ("日付の手がかりがありません" + (
                    f"（このうち {c['mtime_bad']} 件は、更新日時が同じ時期にそろっていて複製や移行の疑いがあるため、"
                    "年度の手がかりにしませんでした）" if c["mtime_bad"] else ""))
            elif c["mtime"] or c["approx"]:
                parts = []
                if c["mtime"]:
                    parts.append(f"{c['mtime']} 件は名前や本文に日付が無く、ファイルの更新日時から推しました（保存し直しや"
                                 "複製で変わるので、対象期間や作成日と違うことがあります）")
                if c["approx"]:
                    parts.append(f"{c['approx']} 件は年だけ（または年度だけ）が分かり、{lab}に読み替えました")
                self.why[("fy", v)] = f"{lab}の資料 {n} 件です。このうち" + "。".join(parts)
            else:
                self.why[("fy", v)] = f"名前や本文の日付から{lab}と分かる資料です"
        return out

    def _case_first(self, tree: dict[int, Path]) -> dict[int, Path]:
        """案件（相手先ごと）を最上位に出す。案件に入らない資料は業務の分野のまま。"""
        return {fid: (p[1:] if p and p[0][0] == "cases" and len(p) > 1 else p) for fid, p in tree.items()}

    # ---------------------------------------------------------------- 修正ルール
    def _apply_rules(self, tree: dict[int, Path]) -> dict[int, Path]:
        rm = _rule_maps(self.rules)
        self.rule_maps = rm
        self.used: set[int] = set()
        out: dict[int, Path] = {}
        merges = {}
        for (parent, axis, value), (rid, into) in rm["merges"].items():
            merges[(parent, axis, value)] = (rid, into)
        into_axis: dict[int, str] = {}
        target_key: dict[int, Path] = {}
        for r in self.rules:
            if r["kind"] == "merge_values":
                pl = r.get("payload") or {}
                into_axis[int(r["id"])] = str(pl.get("into_axis") or "")
                try:
                    tk = key_from(pl.get("target_key"))
                except (TypeError, ValueError):
                    tk = ()
                if tk:
                    target_key[int(r["id"])] = tk
        for fid, p in tree.items():
            q: list[tuple[str, str]] = []
            for ax, v in p:
                parent = tuple(q)
                m = merges.get((parent, ax, v))
                if m is not None:
                    self.used.add(m[0])
                    if m[0] in target_key:
                        # 「ほかと同じ」：相手のフォルダ（親が違っても）へ寄せ、その下は相手の下に続ける
                        q = list(target_key[m[0]])
                        continue
                    ax = into_axis.get(m[0]) or ax
                    v = m[1]
                c = rm["collapses"].get((parent, ax, v))
                if c is not None:
                    self.used.add(c)
                    if not q:
                        q = [("misc", "_")]
                    break
                q.append((ax, v))
            out[fid] = tuple(q)
        return out

    # ---------------------------------------------------------------- 名前と理由
    def _seg_text(self, x: tuple[str, str]) -> str:
        ax, v = x
        if ax in ("area", "unit"):
            key = tuple(v.split("/"))
            c = self.seg_label.get(key)
            return c.most_common(1)[0][0] if c else v.split("/")[-1]
        return self.labels.get(x, v)

    # 読めない名前（英数字の羅列）のフォルダを、中の資料の主題・分野・文書の種類・タグから名付け直す（第 10 回）
    READABLE_NAMES = True
    # 第 18 回（perturb_check 3 回目）：識別子のような元のフォルダ名（「dx8697」「dawdva」）と既定のフォルダ名
    # （「新しいフォルダー (2)」「aaa」）も、中の資料の名前・題名に出なければ読めない名前とみる。案件・事柄の
    # フォルダも、読めない名前なら名前の残りか中の資料から名付ける
    _KEEP_NAME_AXES = ("case", "party", "person", "system", "sysdir", "fy", "unsorted", "misc", "personal", "doctype",
                       "cases", "hold", "user")

    def _unreadable_label(self, label: str, mem: list[int] | None) -> bool:
        """語として読めない名前か：判定の担当の orgtopics.unreadable（「dqa6zr」）か、区切りの無い英数字で英字と数字が混ざり
        （「dcjth3」）、中の資料の名前・題名に一度も出ない名前。"""
        s = M.nfkc(label.replace(AREA_MARK, "")).strip()
        s = re.sub(r"\s*[（(]\d+[)）]$", "", s)
        try:
            from ..analyze.orgtopics import unreadable as _ur
            bad = bool(_ur(s))
        except Exception:           # 判定の担当の作業中で読めないとき
            bad = False
        if not bad and re.fullmatch(r"[A-Za-z0-9]{4,16}", s) and re.search(r"\d", s) and (
                (re.search(r"[A-Za-z]{2,}", s) and not re.fullmatch(r"[A-Za-z]{1,3}\d+", s))
                or re.fullmatch(r"[A-Za-z]{1,3}\d{5,}", s)):
            # 区切りの無い英数字で英字と数字が混ざる（「dcjth3」）か、英字 1〜3 字に数字 5 桁以上（「d53706」）。
            # 「FY2024」「PJ2026」のような番号の形は読める。中の資料の名前・題名に出る名前（製品の型番・案件の
            # 番号など）は読めるものとする（下）
            bad = mem is not None
        if not bad:
            bad = bool(_DEFAULT_DIR.fullmatch(s.casefold())) or \
                (mem is not None and bool(re.fullmatch(r"[a-z0-9]{4,16}", s)))
        if not bad:
            return False
        k = s.casefold()
        return not any(k in M.nfkc(self.u.files[fid].name).casefold()
                       or k in M.nfkc(self.mats[fid].title or "").casefold() for fid in (mem or ()))

    # 第 18 回：同じ親の下に、相手先のフォルダと同じ名前の主題・業務のフォルダがあれば相手先のフォルダへまとめる
    # （案件を部署の中に置くと、案件の相手先の段と部署の主題「汐見電機」が並ぶ。同名の兄弟は「(2)」になる）

    def _merge_party_name(self, tree: dict[int, Path]) -> dict[int, Path]:
        kids: dict[Path, dict[str, tuple[str, str]]] = defaultdict(dict)
        for p in tree.values():
            for d in range(len(p)):
                if p[d][0] == "party":
                    kids[p[:d]][M.fold(self.labels.get(p[d], p[d][1]))] = p[d]
        if not kids:
            return tree
        out: dict[int, Path] = {}
        for fid, p in tree.items():
            for d in range(len(p)):
                x = p[d]
                if x[0] in ("subj", "unit", "area", "sub") and p[:d] in kids:
                    y = kids[p[:d]].get(M.fold(self.labels.get(x, x[1]).replace(AREA_MARK, "")))
                    if y is not None:
                        p = p[:d] + (y,) + p[d + 1:]
                        break
            out[fid] = p
        return out

    def _readable_names(self, tree: dict[int, Path]) -> None:
        """読めない名前のフォルダは、中の資料の多数の主題（いちばん上は分野）・文書の種類・タグから名付ける。
        同じ親の下のほかのフォルダと同じ名前になる候補は使わない。名付けられなければそのまま。"""
        under: dict[Path, list[int]] = defaultdict(list)
        for fid, p in tree.items():
            for d in range(1, len(p) + 1):
                under[p[:d]].append(fid)
        sib: dict[Path, set[str]] = defaultdict(set)
        for k in under:
            sib[k[:-1]].add(M.fold(self.labels.get(k[-1], k[-1][1])))
        done: dict[tuple[str, str], str] = {}
        for k in sorted(under, key=len):
            x = k[-1]
            if (x[0] in self._KEEP_NAME_AXES and x[0] != "case") or x in done:
                continue
            lab = self.labels.get(x, x[1])
            mem = under[k]
            if not self._unreadable_label(lab, mem):
                # 名前の一部だけが読めない（「23-A-0369 da2xss」）：読める語だけを残す
                toks = [t for t in re.split(r"[\s_]+", lab.replace(AREA_MARK, "")) if t]
                keep = [t for t in toks if not self._unreadable_label(t, mem)]
                if keep and len(keep) < len(toks) and M.fold(" ".join(keep)) not in sib[k[:-1]]:
                    new = " ".join(keep)
                    done[x] = new
                    sib[k[:-1]].add(M.fold(new))
                    self.labels[x] = new + (AREA_MARK if lab.endswith(AREA_MARK) else "")
                    self.why[x] = f"元のフォルダの名前（{lab.replace(AREA_MARK, '')}）の読めない部分を除きました"
                continue
            # 親と同じ名前（「経費精算/経費精算」）にしない
            up = {M.fold(self.labels.get(y, y[1]).replace(AREA_MARK, "")) for y in k[:-1]}
            c: Counter[str] = Counter()
            for fid in mem:
                m = self.mats[fid]
                t = self.topic.get(fid) or (T.topic_of(m) if not m.system else None)   # 部署の案でも中身の主題で名付ける
                opts: list[str | None] = [t.function if t else None, t.subject if t else None] if len(k) == 1 \
                    else [t.subject if t else None, t.function if t else None]
                if x[0] == "case":
                    opts = [m.party, t.subject if t else None]
                opts += [m.doctype, m.tags[0] if m.tags else None]
                for i, o in enumerate(opts):
                    if o and not self._unreadable_label(o, []) and M.fold(o) not in sib[k[:-1]] \
                            and M.fold(o) not in up:
                        c[o] += 4 - i
                        break
            if not c:
                continue
            new, n = c.most_common(1)[0]
            if n < max(1, len(mem) * 0.3):
                continue
            new = _norm_label(new)
            done[x] = new
            sib[k[:-1]].add(M.fold(new))
            self.labels[x] = new
            self.why[x] = (f"元のフォルダの名前（{lab.replace(AREA_MARK, '')}）は読めない名前のため、"
                           f"中の資料の多くの「{new}」から名付けました")

    def _label_all(self, tree: dict[int, Path]) -> None:
        counts: Counter[tuple[str, str]] = Counter()
        for p in tree.values():
            for x in p:
                counts[x] += 1
        for x in counts:
            ax, v = x
            if x in self.labels:
                continue
            if ax == "area":
                self.labels[x] = self._seg_text(x)
                self.why.setdefault(x, f"元のフォルダ「{self._seg_text(x)}」の資料と、名前や番号から同じ業務と"
                                       "分かる資料をまとめました")
            elif ax == "unit":
                # 元のフォルダ名が文の途中で切れていれば（「微細気泡を用いた」）、名詞のまとまりまでにする
                self.labels[x] = _whole_words(self._seg_text(x)) or self._seg_text(x)
                self.why.setdefault(x, f"元のフォルダ「{self._seg_text(x)}」の資料をまとめました")
            elif ax == "misc":
                self.labels[x] = MISC_LABEL
                self.why[x] = ("どの業務の資料かは分かっているが、業務ごとのフォルダを作るには件数が少ないものを"
                               "まとめました（どの業務か決められなかった資料は「未整理」にあります）")
            elif ax == "unsorted":
                self.labels[x] = UNSORTED_LABEL
                self.why[x] = "名前・番号・内容から業務を決められなかった資料です。共通する題名や文書の種類で確認できます"
            elif ax == "personal":
                self.labels[x] = PERSONAL_LABEL
                self.why[x] = "個人のフォルダにあった資料のうち、業務の資料と分からなかったものです"
            elif ax == "person":
                self.labels[x] = v
                self.why[x] = f"「{v}」さんのフォルダにあった資料です"
            elif ax == "system":
                self.labels[x] = SYSTEM_LABEL
                self.why[x] = "プログラムや設定など、業務の資料ではないファイルです"
            elif ax == "case":
                info = self.u.groups.get(("case", v), {})
                self.labels[x] = _norm_label(info.get("name") or v[2:])
                self.why[x] = f"「{self.labels[x]}」の番号・名称を持つ資料をまとめました"
            elif ax == "fy":
                self.labels[x] = self.u.label("fy", v)
            elif ax == "doctype":
                self.labels[x] = v if v != NONE else "種類の分からない資料"
            else:
                self.labels[x] = v


HOLD_UNREAD = ("hold", "unread")


def unsorted_split(c: Composer, tree: dict[int, Path]) -> dict[int, Path]:
    """未整理の中を、確認が要る理由で分け、残りを文書の種類で分ける（3 件以上のものだけ。残りは直下）。

    本文を読めず、名前と場所からも主題が分からなかった資料は、件数を問わず「読めないファイル」に分ける
    （開いて確かめるもの）。名前と場所から主題が分かったものは、その場所に要確認つきで置いてある。"""
    out = dict(tree)
    unread = [fid for fid, p in tree.items() if p and p[0][0] == "unsorted" and len(p) == 1 and c.mats[fid].unread]
    if unread:       # 件数を問わず分ける（どのデータでも同じ扱いにする）
        c.labels[HOLD_UNREAD] = "読めないファイル"
        c.why[HOLD_UNREAD] = ("パスワード付き・壊れている・文字の無いスキャンなどで本文を読めず、名前と場所からも"
                              "どの業務か決められなかった資料です。開いて確かめてください")
        for fid in unread:
            out[fid] = tree[fid] + (HOLD_UNREAD,)
    review = [fid for fid, p in out.items() if p == (("unsorted", "_"),)]
    if len(review) > c.cap:
        # 業務を推測できなくても、通番だけ違う帳票なら一緒に確認できる。地名・棟名などは残す。
        from ..analyze import normalize, recurring
        names: dict[str, list[int]] = defaultdict(list)
        for fid in review:
            f = c.u.files[fid]
            if f.values.get("series", NONE) != NONE or f.values.get("record", NONE) != NONE:
                continue
            cached = c.mats[fid].cache
            if "review_title" not in cached:
                cached["review_title"] = recurring.title_of(normalize.parse_name(f.name, f.ext), keep_qualifier=True)
            if cached["review_title"]:
                names[cached["review_title"]].append(fid)
        for label, members in names.items():
            if len(members) < c.min_folder:
                continue
            node = ("hold", "title/" + label)
            c.labels[node] = label
            c.why[node] = f"業務は未確定ですが、ファイル名に「{label}」が共通する資料です"
            for fid in members:
                out[fid] = tree[fid] + (node,)
    groups: dict[tuple[Path, str], list[int]] = defaultdict(list)
    for fid, p in out.items():
        if p and p[0][0] in ("unsorted",) and len(p) == 1:
            groups[(p, c.mats[fid].doctype or NONE)].append(fid)
    total = sum(len(v) for v in groups.values())
    if total < 2 * c.min_folder:
        return out
    for (p, d), fids in groups.items():
        if d == NONE or len(fids) < c.min_folder:
            continue
        x = ("doctype", d)
        c.labels[x] = d
        c.why[x] = f"名前や題名から「{d}」と分かる資料です"
        for fid in fids:
            out[fid] = p + (x,)
    return out


def _contained(texts: dict[int, str], words: Iterable[str]) -> dict[int, set[str]]:
    """資料ごとに、texts の文字列に部分として含まれる words の語（2 字以上）。語の頭 2 字の索引で引くので、
    語の数 × 資料の数の総当たりにならない（Codex 第 19 回：案件の語・相手先の名前の照合）。"""
    by_head: dict[str, list[str]] = defaultdict(list)
    for w in set(words):
        if len(w) >= 2:
            by_head[w[:2]].append(w)
    out: dict[int, set[str]] = {}
    if not by_head:
        return out
    for fid, t in texts.items():
        got: set[str] = set()
        for i in range(len(t) - 1):
            for w in by_head.get(t[i:i + 2], ()):
                if t.startswith(w, i):
                    got.add(w)
        if got:
            out[fid] = got
    return out


def _in_any(words: Iterable[str], texts: Iterable[str]) -> set[str]:
    """words のうち、texts のどれかに部分として含まれる語。長さごとに texts の部分文字列の集合を作って引く。"""
    ws = set(words)
    lens = {len(w) for w in ws}
    subs: dict[int, set[str]] = {n: set() for n in lens}
    for t in set(texts):
        for n in lens:
            for i in range(len(t) - n + 1):
                subs[n].add(t[i:i + n])
    return {w for w in ws if w in subs[len(w)]}


def _uniq_tags(ts: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in ts:
        k = M.fold(t)
        if k and k not in seen:
            seen.add(k)
            out.append(t)
    return out


def tags_of(u: Universe, mats: dict[int, M.Mat], fid: int, limit: int = 6) -> list[str]:
    """利用者に見せるタグ。判定の担当の案件（project）・相手先（party。自分の組織は除く）・タグ（tag）・
    状態（state：メール・読取不可など）の順に、判定の担当の語をそのまま見せる（整理案の側で語を選んで落とさない。
    同じ語の重なりだけ除く。最大 limit 個）。構成には使わない。"""
    m = mats.get(fid)
    if m is None:
        return []
    out: list[str] = []
    seen: set[str] = set()
    pre = ([m.project[1]] if m.project else []) + ([m.party] if m.party else [])
    for t in pre + list(m.states) + list(m.tags):
        k = M.fold(t)
        if k and k not in seen:
            seen.add(k)
            out.append(t)
    return out[:limit]


def compose(u: Universe, mats: dict[int, M.Mat], style: str, rules: list[dict],
            choices: dict[str, str] | None = None, *, details: bool = True) -> tuple[Plan, Composer]:
    c = Composer(u, mats, style, rules, choices)
    plan = c.run(details=details)
    plan.paths = unsorted_split(c, plan.paths)
    return plan, c


# ------------------------------------------------------------------ Layout にする
_TOP_ORDER = {"cases": 0, "party": 0, "case": 0, "area": 1, "func": 1, "fy": 1, "unit": 1, "series": 1, "misc": 5, "unsorted": 6, "personal": 7,
              "system": 8}


def build_layout(u: Universe, mats: dict[int, M.Mat], style: str, rules: list[dict],
                 choices: dict[str, str] | None = None, *, details: bool = True) -> tuple[Layout, Plan]:
    plan, c = compose(u, mats, style, rules, choices, details=details)
    used: set[int] = set(getattr(c, "used", set()))
    del c
    return layout_from_plan(u, plan, style, rules, used)


def layout_from_plan(u: Universe, plan: Plan, style: str, rules: list[dict], used: set[int]) -> tuple[Layout, Plan]:
    """組み立て済みの案に利用者の移動指定を重ね、重複の写しと名前を Digger 側で決める。"""
    rm = _rule_maps(rules)
    manual = _manual_targets(u, rules)
    branch_rules = {int(r["id"]) for r in rules if r["kind"] == "move_branch"}
    nodes: dict[Key, NodeSpec] = {}
    items: dict[int, dict] = {}
    rep_path: dict[int, Path] = {}
    for f in sorted(u.files.values(), key=lambda x: x.rel_path):
        if f.action == "leave":
            items[f.id] = {"node_key": None, "dest_name": f.name, "action": "leave",
                           "source": "older_version" if f.leave_reason == "older_version" else "auto"}
            continue
        mv = manual.get(f.id)
        if f.action == "dup_copy":
            continue
        # 以前フォルダごと移した資料にも、後から指定した個人・開発資料の除外を適用する。
        if f.id in plan.leave and (not mv or mv[0] in branch_rules):
            items[f.id] = {"node_key": None, "dest_name": f.name, "action": "leave",
                           "source": "personal" if plan.leave[f.id] == "personal" else "auto"}
            continue
        if mv:
            used.add(mv[0])
            path: Path = mv[1]
        else:
            path = plan.paths.get(f.id) or (("unsorted", "_"),)
        rep_path[f.id] = path
        _add(nodes, path)
        nodes[path].files.append(f.id)
        items[f.id] = {"node_key": path, "dest_name": f.name, "action": "place",
                       "source": "user" if mv else ("check" if f.id in plan.unsure else "auto")}
    for f in sorted(u.files.values(), key=lambda x: x.rel_path):
        if f.action != "dup_copy":
            continue
        if (f.rep_id or -1) not in rep_path and (f.rep_id or -1) in plan.leave:
            items[f.id] = {"node_key": None, "dest_name": f.name, "action": "leave",
                           "source": "personal" if plan.leave[f.rep_id or -1] == "personal" else "auto"}
            continue
        path = rep_path.get(f.rep_id or -1) or (("unsorted", "_"),)
        _add(nodes, path)
        nodes[path].dups.append(f.id)
        items[f.id] = {"node_key": path, "dest_name": f.name, "action": "dup_copy", "source": "auto"}

    def label_of(n: NodeSpec) -> str:
        return plan.labels.get((n.axis, n.value), n.value)

    def sort_of(n: NodeSpec, label: str) -> tuple:
        top = _TOP_ORDER.get(n.axis, 1)
        if n.axis == "fy":
            return (top, 0, n.value, label)
        return (top, 1, label.casefold(), n.value)

    def basis_of(n: NodeSpec, ids: list[int]) -> dict[str, Any]:
        chain = [nodes[n.key[:i]] for i in range(1, len(n.key) + 1)]
        why = plan.why.get((n.axis, n.value)) or ("ファイルを移すときに作ったフォルダです" if n.axis == "user" else "")
        return {"axis_label": AXIS_LABELS.get(n.axis, n.axis), "value_label": n.label,
                "path_text": " / ".join(x.label for x in chain), "text": why or n.basis.get("text", ""),
                "strength": "medium" if n.axis in ("area", "unit", "case", "series") else "weak",
                "style": style}

    lay = finish_layout(u, [], nodes, items, rm, used, rules, label_of=label_of, sort_of=sort_of, basis_of=basis_of)
    lay.unapplied_rules = [int(r["id"]) for r in rules
                           if r["kind"] in ("move_file", "move_branch", "merge_values", "collapse_value", "rename_node", "force_split")
                           and int(r["id"]) not in used]
    return lay, plan


def _manual_targets(u: Universe, rules: list[dict]) -> dict[int, tuple[int, Path]]:
    """フォルダ単位・個別のどちらも最後の指定を使う。入力順に引き直さず一度だけ集計する。"""
    moves: dict[str, tuple[int, Path]] = {}
    out: dict[int, tuple[int, Path]] = {}
    for r in rules:
        p = r.get("payload") or {}
        rid = int(r["id"])
        if r["kind"] == "move_file" and p.get("file_key") and p.get("target"):
            moves[str(p["file_key"])] = (rid, key_from(p["target"]))
        elif r["kind"] == "move_branch":
            for target, members in p.get("placements", []):
                path = key_from(target)
                for fid, fkey in members:
                    f = u.files.get(fid)
                    if f and f.action == "place" and f.file_key == fkey:
                        out[fid] = (rid, path)
    if moves:
        for f in u.files.values():
            move = moves.get(f.file_key)
            if move and (f.id not in out or out[f.id][0] < move[0]):
                out[f.id] = move
    return out


def _add(nodes: dict[Key, NodeSpec], path: Path) -> None:
    for i in range(1, len(path) + 1):
        k = path[:i]
        if k not in nodes:
            nodes[k] = NodeSpec(key=k, level=i, axis=k[-1][0], value=k[-1][1])
            if i > 1:
                nodes[path[:i - 1]].children.append(k)


# ------------------------------------------------------------------ 組み立て方の比べ方
def style_score(u: Universe, lay: Layout, style: str, mats: dict[int, M.Mat]) -> dict[str, Any]:
    """参照（正解）なしで比べられる形の良さ（0〜1）。案件・版違いがまとまっているか、1〜2 件のフォルダの割合、
    最上位の数、未整理の割合、年度の確かさ（年度を先にする案だけ）。"""
    leaves = [n for n in lay.nodes.values() if n.files or n.dups]
    placed = sum(len(n.files) for n in lay.nodes.values()) or 1
    tiny = sum(1 for n in leaves if len(n.files) + len(n.dups) <= 2 and n.axis not in ("case", "party")
               and not (n.axis == "subj" and n.value.startswith("record/")))
    tops = sum(1 for k in lay.nodes if len(k) == 1)
    uns = sum(n.desc for k, n in lay.nodes.items() if len(k) == 1 and n.axis in ("unsorted", "personal"))
    where = {fid: it["node_key"] for fid, it in lay.items.items() if it.get("node_key")}
    coh: list[float] = []
    for ax in ("case", "series"):
        by: dict[str, list[int]] = defaultdict(list)
        for f in u.placeable():
            v = f.values.get(ax, NONE)
            if v != NONE and f.id in where:
                by[v].append(f.id)
        for mem in by.values():
            if len(mem) >= 2:
                coh.append(Counter(where[i] for i in mem).most_common(1)[0][1] / len(mem))
    unsorted_files = sum(lay.nodes[k].desc for k in lay.roots if k[0][0] == "unsorted")
    case_files = sum(lay.nodes[k].desc for k in lay.roots if k[0][0] in ("case", "party"))
    cohesion = sum(coh) / len(coh) if coh else 1.0
    top_fit = 1.0 if 5 <= tops <= 15 else max(0.0, 1 - 0.1 * (5 - tops if tops < 5 else tops - 15))
    small = 1 - tiny / max(1, len(leaves))
    unsorted = 1 - min(1.0, uns / placed)
    sure = 1.0
    if style == "year":
        known = sum(1 for f in u.placeable() if mats.get(f.id) and (mats[f.id].period or mats[f.id].period_label))
        sure = known / max(1, len(u.placeable()))
    score = 0.35 * cohesion + 0.2 * small + 0.15 * top_fit + 0.15 * unsorted + 0.15 * sure
    return {"groups": len(coh), "case_files": case_files, "split_groups": sum(x < 1 for x in coh), "unsorted_files": unsorted_files,
            "score": round(score, 3), "cohesion": round(cohesion, 3), "small_folders": tiny, "leaves": len(leaves),
            "tops": tops, "unsorted_share": round(uns / placed, 3), "period_known": round(sure, 3)}


def _unreadable_top_share(u: Universe) -> float:
    """いちばん上の元のフォルダの名前が読めない（英数字の羅列）資料の割合。"""
    try:
        from ..analyze.orgtopics import unreadable
    except Exception:
        return 0.0
    fs = [f for f in u.placeable() if "/" in f.rel_path]
    if not fs:
        return 0.0

    def bad(name: str) -> bool:
        t = M.nfkc(name).strip()
        return unreadable(t) or bool(re.fullmatch(r"[A-Za-z0-9]{4,16}", t) and re.search(r"\d", t)
                                     and re.search(r"[A-Za-z]{2,}", t) and not re.fullmatch(r"[A-Za-z]{1,3}\d+", t))
    return sum(1 for f in fs if bad(f.rel_path.split("/", 1)[0])) / len(fs)


def suggest_styles(u: Universe, mats: dict[int, M.Mat],
                   step: Callable[[int, str], None] | None = None) -> list[dict[str, Any]]:
    """組み立て方（STYLES）をすべて作って比べ、点の高いものを既定にする。step(i, 組み立て方の名前) は
    1 つ組み立てる前に呼ぶ（ジョブの進み具合と取り消し）。"""
    out = []
    for i, st in enumerate(STYLES):
        if step is not None:
            step(i, STYLE_LABELS[st])
        lay, plan = build_layout(u, mats, st, [], details=False)
        sc = style_score(u, lay, st, mats)
        # 理由の文に内部の点（割合・形の点）を出さない（L11）。数えられる件数だけ出す
        why = [f"{STYLE_LABELS[st]}。最上位 {sc['tops']} フォルダ、未整理 {sc['unsorted_files']} 件、"
               f"配置の要確認 {len(plan.unsure)} 件。"]
        if sc["groups"]:
            why.append(f"同じ番号・名称や版違いとして検出した {sc['groups']:,} 組のうち、"
                       f"{sc['split_groups']:,} 組が複数のフォルダに分かれます。未採用の候補は含みません。")
        if st == "year":
            why.append("名前や本文から期間が分からない資料は、更新日時から年度を推すか「年度不明」に置きます")
        out.append({"levels": [STYLE_LEVEL + st], "style": st, "label": STYLE_LABELS[st], "score": sc["score"],
                    "shape": sc, "reasons": why + plan.notes})
        del lay, plan
    # 「今の部署の分け方を保つ」は利用者が選ぶ別案。形の点で 0.05 以上勝つときだけ既定にする（quality.py では
    # 合成データ a・b・d で主題を背骨にした案のほうが参照に近かったため）
    # 元の部署のフォルダの名前が読めない（英数字の羅列）なら、今の部署の分け方を保つ案を既定にしない（第 10 回）
    dept_pen = 0.05
    if Composer.READABLE_NAMES and _unreadable_top_share(u) >= 0.5:
        dept_pen = 1.0
    # 案件単位で取り出せるのが一部だけなら、僅差で案件優先に切り替えない。
    population = len(u.placeable())
    def rank(x: dict[str, Any]) -> tuple[float, int]:
        penalty = dept_pen if x["style"] == "dept" else 0.0
        if x["style"] == "case" and x["shape"]["case_files"] * 2 < population:
            penalty = .03
        return -(float(x["score"]) - penalty), STYLES.index(x["style"])

    out.sort(key=rank)
    for i, x in enumerate(out):
        x["default"] = i == 0
    if out:
        out[0]["reasons"].insert(0, f"{len(out)} つの組み立て方を作って比べ、まとまりの分散、フォルダ数、"
                                    "未整理の割合、年度の根拠を考慮して選びました。")
    return out


def depth_labels(lay_nodes: Iterable[tuple[int, str]]) -> list[str]:
    """階層ごとに、そこに現れるフォルダの種類を並べた説明（「業務の分野・案件」など）。"""
    by: dict[int, Counter[str]] = defaultdict(Counter)
    for level, axis in lay_nodes:
        by[level][axis] += 1
    out = []
    for lv in sorted(by):
        names = []
        for ax, _n in by[lv].most_common():
            lab = AXIS_LABELS.get(ax, ax)
            if lab not in names:
                names.append(lab)
        out.append("・".join(names[:3]) + ("など" if len(names) > 3 else ""))
    return out
