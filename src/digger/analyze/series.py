"""版違い・系列 `series`（設計 4.2・旧 8.4、設計 4.1・旧 8.11 の改訂が優先）。

結び付けは 2 層（設計 4.1・旧 8.11）。
- まとまり（status=auto）：次のどれか。
  - 名前キーが一致し、本文の共通が 0.5 [仮] 以上（名前と内容の 2 つの根拠）。
  - 名前キーが一致し、骨組みが一致し、題名か本文の最初の行（日付・回次・数字を除く）が一致し、同じか兄弟の
    フォルダにある（定期の記録）。
  - 名前キーが一致し、書式（項目名 5 個以上）が 0.8 以上一致し、本文の共通が 0.3 以上で、同じか近いフォルダにある。
  - 名前の違いが版・回次・時点・状態の短い表記だけ（形で判定。語に付いた番号・部署・相手先・人名などは除く）で、
    同じか近いフォルダにあり、本文の共通が 0.5 以上か、書式が一致し本文の共通が 0.3 以上（名前の形と、内容か書式の
    2 つの根拠）。
  - 名前キーが違い（または汎用名で）、本文の共通が 0.85 以上で、拒否条件に当たらない。
  - 先頭のバイト列が一致する（途中で切れた写し）。
- 候補（status=candidate）：
  - 名前キーは一致するが、本文の共通が 0.15〜0.5 で、定期の記録の条件も満たさない。
  - 名前キーは一致するが、片方または両方の本文を読めていない。
  - 名前の違いが版・回次・時点の短い表記だけで近いフォルダにあるが、本文の共通が 0.15〜0.5 で書式の根拠も無い。
  - 名前キーが違い、本文の共通が 0.5 以上（または短いほうの 85% 以上が含まれる）で 0.85 に届かない。
  - 同じ書式で、名前から日付・回次・数字を除くと似ているが一致しない（時点だけが違う資料かもしれない）。
- 名前キーが同じファイルの中に、本文の共通が 0.15 未満の組（定期の記録の条件を満たさないもの）が 1 つでもあれば、
  その名前キーは汎用名として扱う（ページ名・一覧名から付いた名前）。拡張子の違う組（xlsx と書き出した csv など）は
  本文の取り出し方が違うので、この判定に使わない。
- 拒否（内容で結ぶ組）：名前の固有語の食い違い、識別子の食い違い、名前の数字の食い違い（様式1／様式2）、
  片方の名前にだけ相手先・番号・人名などが足されている（空欄の様式と記入済み。同一様式の側で結ぶ）。
- 群は完全連結（1 本の誤った組で群がつながらないように）。拡張子の系統が違うものは結ばない。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from . import normalize, similarity
from .common import CANDIDATE_PREFIX, STRENGTH_LABEL, STRENGTH_ORDER, Group, ev, pct, shallow_order, warning_note
from .pairs import _FIELD_SEP, _period_marks
from .pairs import (PairContext, fill_in_only, id_conflict, label_jaccard, letter_marker_only, levenshtein_ratio,
                    marker_only_difference, name_added, name_variant, period_marker_difference,
                    near_folders, number_conflict, party_added, pk, prefix_match, title_key, unique_word_conflict,
                    unpk)

GROUP, CAND = "group", "candidate"
# 組の関係の種類 → (層, 根拠の強さ)
REL_STRENGTH = {"prefix_name": "strong", "name_content": "strong", "periodic": "strong",
                "name_form": "medium", "variant_content": "medium", "variant_form": "medium", "variant_low": "weak",
                "prefix": "medium", "content": "medium", "generic_content": "medium",
                "name_lowcontent": "weak", "name_unread": "weak", "content_mid": "weak", "form_time": "weak",
                "folder_content": "weak", "dated_record": "weak", "other_place": "weak", "marker_form": "weak"}
REL_RANK = {"prefix_name": 0, "name_content": 1, "periodic": 2, "name_form": 2, "variant_content": 3, "variant_form": 4, "prefix": 5,
            "content": 6, "generic_content": 7, "name_lowcontent": 8, "variant_low": 9, "content_mid": 10,
            "name_unread": 11, "form_time": 12, "folder_content": 13, "dated_record": 9, "other_place": 9, "marker_form": 9}
NAME_KINDS = ("name_content", "periodic", "name_form", "prefix_name", "name_lowcontent", "name_unread",
              "variant_content", "variant_form", "variant_low", "dated_record")


# 採用済みの決まり（以前は切り替え。第 20 回で畳んだ。docs/API.md）：
# - 同じ書式で、名前の違いが数字だけの組も時点違いの候補にする
# - 別々の相手・対象の置き場にある組を確かな版違いにしない（T2。_other_place）。別々の兄弟のフォルダの同じ名前の組は、
#   本文の 1 語の入れ替えだけなら対象ごとの様式（perturb_check）
# - 定期の記録は独立した種類（kind="record"、確かな層。第 8 回）。版違いの関係が無い組も、名前の鍵が同じで印だけ違い
#   本文が記入欄だけの違いなら定期の記録に。時点違いの候補だけのまとまりは定期の記録の候補（status=candidate）に
# - 日付ごとの別々の記録（名前の違いが日付だけ・本文の違いが記入欄だけ）を確かな版違いにしない（T1）。後の回に
#   「項目：値」の欄が 1 行増えただけなら、日付ごとの記録のまま（第 12 回）
# - 違う月・回の印があれば、版の表記（確定・案）の違いがあっても回ごとの記録の候補に。日まである日付だけが違う組は、
#   間隔が日・週・月の刻みのときだけ。名前の違いが日付・回次だけで行の増えない組は版違いにせず定期の記録に（第 12 回）
# - 名前の語が食い違っても、同じフォルダで本文の多くが共通する組を候補にする
PERIOD_GROW_SHARE = 0.1   # 書き足した版とみる行の増え方（前の回の行数に対する割合）


_REL: dict[tuple[str, str], tuple[str, str]] = {}
_FORM_TIME = ("candidate", "form_time")
_DATED = ("candidate", "dated_record")


def _common_run(a: str, b: str) -> int:
    """2 つの名前キーの最長の共通部分の長さ（同じフォルダの、題の違うお知らせ・連絡を版違いにしないため）。"""
    best = 0
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


_ENTITY_MARK = re.compile(r"[A-Za-z]*\d{2,}[-_ ]|株式会社|有限会社|合同会社|法人|\(株\)|\(有\)|御中|様$")


def _period_like(c: str) -> bool:
    """年・月・日付・数字だけのフォルダ名。"""
    return bool(normalize.find_dates(c, [])) or not any(ch.isalpha() for ch in c)


def _affix(x: str, y: str) -> int:
    """2 つの名前に共通する頭か末尾の長さ（「千早研究室」と「鳴海研究室」→ 3）。"""
    n = 0
    while n < min(len(x), len(y)) and x[-1 - n] == y[-1 - n]:
        n += 1
    m = 0
    while m < min(len(x), len(y)) and x[m] == y[m]:
        m += 1
    return max(n, m) if x != y else 0


def _strip_time(key: str) -> str:
    return "".join(c for c in key if not c.isdigit())


_SLOT_SEP = re.compile(r"[\s\u3000_\-‐・:：,、()（）\[\]【】「」]+")


def _one_slot_filled(la: Counter[str] | None, lb: Counter[str] | None) -> bool:
    """2 つの本文の違いが、行の中の 1 つの語の入れ替えだけ（「研究費執行状況 X研究室 八月分」と「… Y研究室 …」）。
    違う行は片側 2 行まで、同じ行が 3 行以上あること。入れ替わる語は数字でない 2 文字以上。"""
    if not la or not lb:
        return False
    oa, ob = la - lb, lb - la
    if not oa or sum(oa.values()) != sum(ob.values()) or sum(oa.values()) > 2 or sum((la & lb).values()) < 3:
        return False
    rest = list(ob.elements())
    for line in oa.elements():
        sa = [x for x in _SLOT_SEP.split(line) if x]
        for j, other in enumerate(rest):
            sb = [x for x in _SLOT_SEP.split(other) if x]
            if len(sa) != len(sb) or len(sa) < 2:
                continue
            diff = [(p, q) for p, q in zip(sa, sb) if p != q]
            if len(diff) == 1 and all(len(t) >= 2 and not re.search(r"\d", t) for t in diff[0]):
                rest.pop(j)
                break
        else:
            return False
    return True


def _coarse_period_difference(a: Any, b: Any) -> bool:
    """名前から日付・回次・版の表記を除いた鍵が同じで、月・週・回次の印（日まで無い）が両方にあって値が違う。
    版の表記（「_確定」）が片方にだけあっても、違う月・回のものは別の回の記録（「月報(8月度)_確定」と「月報_6月度」）。
    日まである印は含めない（同じ文書の案と確定に別々の日付を付けることがある）。"""
    if a.norm == b.norm or not a.key or a.key != b.key or len(a.key) < 2:
        return False
    if any(d.sub in ("ymd", "md", "mmdd") for d in a.dates + b.dates):
        return False
    ma, mb = _period_marks(a), _period_marks(b)
    return bool(ma) and bool(mb) and ma != mb


def _period_step(da: list, db: list) -> bool:
    """日まである日付（ymd）だけの組：2 つの日付の間隔が日（3 日以内）・週（7 の倍数）・月（30.44 日の倍数の前後 4 日）の
    刻みか。改定日を付けた版（9/3 → 10/16）は刻みに乗らない。日まで無い日付（月・週・年度・回次）は常に刻みとみる。"""
    import datetime as _dt
    ya = [d for d in da if d.sub == "ymd"]
    yb = [d for d in db if d.sub == "ymd"]
    if not ya or not yb or len(ya) != len(da) or len(yb) != len(db):
        return True
    try:
        g = abs((_dt.date.fromisoformat(str(ya[0].value)) - _dt.date.fromisoformat(str(yb[0].value))).days)
    except ValueError:
        return True
    if g <= 3 or g % 7 == 0:
        return True
    return g >= 26 and abs(g - round(g / 30.44) * 30.44) <= 4


class SeriesDetector:
    def __init__(self, ctx: PairContext):
        self.ctx = ctx
        self.files = ctx.files
        self.s = ctx.settings
        self.th_low = float(self.s["series_same_name_min_similarity"])        # 0.15：これ未満は別の文書
        self.th_group = float(self.s["series_same_name_group_min_similarity"])   # 0.5：名前＋内容でまとまり
        self.th_content = float(self.s["series_content_min_similarity"])     # 0.85：内容だけでまとまり
        self.th_cand = float(self.s["series_candidate_min_similarity"])      # 0.5：内容だけの候補
        self.th_cont = float(self.s["series_content_min_containment"])
        self.th_cont_sim = float(self.s["series_containment_min_similarity"])
        self.th_skel = float(self.s["series_same_name_template_min_jaccard"])
        self.skel_min_labels = int(self.s["series_same_name_template_min_labels"])
        self.th_name_time = float(self.s["series_candidate_name_min_ratio"])
        self.th_variant_form = float(self.s["series_variant_form_min_jaccard"])
        self.th_variant_form_sim = float(self.s["series_variant_form_min_similarity"])
        self.key_groups: dict[str, list[int]] = defaultdict(list)
        for fid, f in self.files.items():
            k = f.name_info.key
            if k and not f.name_info.generic:
                self.key_groups[k].append(fid)
        self.demoted: set[str] = set()      # 中身がばらばらなので汎用名として扱う名前キー（設計 4.1・旧 8.11 の 3）
        self._rel: dict[int, tuple[str, str] | None] = {}   # 組（pk で詰めた整数）→ 関係
        self._kids: dict[str, int] | None = None   # フォルダ → 直下のフォルダの数
        self.pairs: set[int] = set()   # 比べた組（pk で詰めた整数。同一様式の判定で、空欄と記入済みを探すのに使う）

    # ---------------------------------------------------------------- 組の条件
    def same_form(self, a: int, b: int) -> bool:
        fa, fb = self.files[a], self.files[b]
        if min(len(fa.labels), len(fb.labels)) < self.skel_min_labels:
            return False
        return label_jaccard(fa, fb) >= self.th_skel

    def periodic(self, a: int, b: int) -> bool:
        """定期の記録（設計 4.1・旧 8.11）：骨組みが一致し、題名か最初の行が一致し、同じか兄弟のフォルダ。"""
        fa, fb = self.files[a], self.files[b]
        if not self.same_form(a, b) or not near_folders(fa, fb):
            return False
        ta, tb = title_key(fa), title_key(fb)
        return bool(ta) and len(ta) >= 2 and ta == tb

    def _same_name(self, a: int, b: int) -> bool:
        fa, fb = self.files[a], self.files[b]
        k = fa.name_info.key
        return bool(k) and k == fb.name_info.key and not fa.name_info.generic and k not in self.demoted

    def relation(self, a: int, b: int) -> tuple[str, str] | None:
        """(層, 関係の種類) か None。"""
        if a > b:
            a, b = b, a
        key = pk(a, b)
        if key in self._rel:
            return self._rel[key]
        r = self._relation(a, b)
        if r is not None:
            r = _REL.setdefault(r, r)   # 同じ (層, 種類) の組は 1 つを共有する（10 万件で組ごとに作らない）
        self._rel[key] = r
        return r

    def _relation(self, a: int, b: int) -> tuple[str, str] | None:
        r = self._relation0(a, b)
        if r is None or r[0] != GROUP or r[1] in ("prefix_name", "prefix"):
            return r
        if self._other_place(a, b):
            return CAND, "other_place"
        if self._dated_record(a, b):
            if letter_marker_only(self.files[a].name_info, self.files[b].name_info):
                return CAND, "marker_form"   # 人ごと・対象ごとの様式（「_A」「_B」）：定期の記録とも版とも決めず、版違いの候補に
            return CAND, "dated_record"
        if r[1] in ("periodic", "name_content") and self._period_instance(a, b):
            return CAND, "dated_record"
        # 保存先だけが違う「申請書」やダウンロードの「申請書 (1)」は、版を示す印が
        # ない限り、記入欄の一致だけで一方を古い版とみなさない。日付ごとの記録は上で処理済み。
        fa, fb = self.files[a], self.files[b]
        if (fa.same_layout(fb) and fb.text_ok
                and fa.layout_eligible(int(self.ctx.settings["template_min_labels_exact"]))
                and not (fa.sha256 and fa.sha256 == fb.sha256)
                and normalize.version_sort_key(fa.name_info.versions) == normalize.version_sort_key(fb.name_info.versions)
                and normalize.date_sort_key(fa.name_info.dates) == normalize.date_sort_key(fb.name_info.dates)):
            return None
        return r

    def _period_instance(self, a: int, b: int) -> bool:
        """回ごとの記録（第 12 回。評価の「定期の記録を版違いにしない」）：名前の違いが日付・回次の印だけで、後の回に行が
        増えていない（累積の一覧・書き足した資料は版）。本文の違いが記入欄だけでなくても（月報・議事録の文）回ごとの記録とみる。"""
        fa, fb = self.files[a], self.files[b]
        na, nb = fa.name_info, fb.name_info
        if not (period_marker_difference(na, nb) or (marker_only_difference(na, nb) and (na.dates or nb.dates))
                or _coarse_period_difference(na, nb)):
            return False
        if letter_marker_only(na, nb):
            return False
        if not _period_step(na.dates, nb.dates):
            return False
        la, lb = self.ctx.masked_lines(a), self.ctx.masked_lines(b)
        if la is None or lb is None:
            return False
        ka, kb = normalize.date_sort_key(na.dates), normalize.date_sort_key(nb.dates)
        early, late = (la, lb) if ka <= kb else (lb, la)
        n0 = sum(early.values())
        # 行の増え方が前の回の 1 割に届かないもの（16 行 → 17 行）は回ごとの揺れ。書き足していく一覧（8 行 → 9 行）は版。
        # 前の回の行が残るかでは分けられない（課題管理表は行の状態が書き換わる）
        return sum(late.values()) - n0 < max(1.0, PERIOD_GROW_SHARE * n0)

    def _folder_kids(self) -> dict[str, int]:
        if self._kids is None:
            kids: dict[str, set[str]] = defaultdict(set)
            for f in self.files.values():
                cs = f.parent.split("/") if f.parent else []
                for i in range(len(cs)):
                    kids["/".join(cs[:i])].add(cs[i])
            self._kids = {k: len(v) for k, v in kids.items()}
        return self._kids

    def _other_place(self, a: int, b: int) -> bool:
        """別々の相手・対象の置き場にある組（T2）：2 つのパスが共通の親（最上位より下）から別々の兄弟のフォルダに分かれ、
        その兄弟が期間・番号だけの名前でなく、相手・対象ごとの置き場らしい（親の下に 3 つ以上のフォルダ、兄弟の名前が
        同じ語で始まるか終わる、どちらかの名前に番号・法人格がある）。相手ごとに埋めた同じ様式で、同じ文書の版ではない。"""
        ca = self.files[a].parent.split("/") if self.files[a].parent else []
        cb = self.files[b].parent.split("/") if self.files[b].parent else []
        i = 0
        while i < min(len(ca), len(cb)) and ca[i] == cb[i]:
            i += 1
        if i == 0 or i >= min(len(ca), len(cb)):
            return False   # 最上位から違う（写し・別の置き場）か、片方が他方の上の置き場
        x, y = normalize.nfkc(ca[i]), normalize.nfkc(cb[i])
        if _period_like(x) or _period_like(y):
            return False   # 年・月のフォルダ（定期の記録・年ごとの版）
        if self._folder_kids().get("/".join(ca[:i]), 0) >= 3:
            return True
        if _affix(x, y) >= 2:
            return True
        if _ENTITY_MARK.search(x) or _ENTITY_MARK.search(y):
            return True
        # フォルダ名が読めなくても（英数字の羅列）、同じ名前の 2 つの本文の違いが、同じ行の中の 1 つの語（対象・部署の
        # 名前）の入れ替えだけなら、同じ様式を対象ごとに埋めたもの（独立レビュー perturb_check：フォルダ名に頼らない）
        return self.files[a].name_info.norm == self.files[b].name_info.norm \
            and _one_slot_filled(self.ctx.masked_lines(a), self.ctx.masked_lines(b))

    def _dated_record(self, a: int, b: int) -> bool:
        """日付ごとの別々の記録（T1）：名前の違いが日付（月・日・週）だけで、本文の違いが記入欄（日付・相手・数値）だけ。
        同じ様式に回ごとに記入したもので、同じ文書の直し（版）ではない。確かな版違いにせず候補にする（同一様式の側でも結ぶ）。"""
        fa, fb = self.files[a], self.files[b]
        if not (marker_only_difference(fa.name_info, fb.name_info)
                or period_marker_difference(fa.name_info, fb.name_info)):
            return False
        la, lb = self.ctx.masked_lines(a), self.ctx.masked_lines(b)
        if la is None or lb is None:
            return False
        # 日付の後のものに行が増えている（課題の一覧・経費の内訳に行を足していく「時点」の資料）は同じ文書の更新
        ka = normalize.date_sort_key(fa.name_info.dates)
        kb = normalize.date_sort_key(fb.name_info.dates)
        early, late = (la, lb) if ka <= kb else (lb, la)
        added, removed = late - early, early - late
        if sum(added.values()) > sum(removed.values()):
            # 行が増えた。ただし後の回に「項目：値」の欄が 1 行増えただけ（「備考: 正常」）は、回ごとの記入の違いで
            # 累積の一覧の更新ではない（Codex 第 5 回 中 7）
            one_field = sum(added.values()) == 1 and not removed \
                and bool(_FIELD_SEP.search(next(iter(added))))
            if not one_field:
                return False
        return fill_in_only(la, lb)

    def _relation0(self, a: int, b: int) -> tuple[str, str] | None:
        fa, fb = self.files[a], self.files[b]
        if not self.ctx.family_ok(a, b):
            return None
        same = self._same_name(a, b)
        pm = prefix_match(fa, fb) if fa.ext == fb.ext and (not fa.text_ok or not fb.text_ok) else 0
        if same:
            if id_conflict(fa, fb):
                return None
            if pm:
                return GROUP, "prefix_name"
            s = self.ctx.sim(a, b)
            if s is None:
                return CAND, "name_unread"
            if s >= self.th_group:
                return GROUP, "name_content"
            if self.periodic(a, b):
                return GROUP, "periodic"
            if near_folders(fa, fb) and self._form_clue(a, b, s):
                return GROUP, "name_form"   # 名前＋書式＋同じか近いフォルダ（別の部署の同名の記録は結ばない）
            if s >= self.th_low:
                return CAND, "name_lowcontent"
            return None
        na, nb = fa.name_info, fb.name_info
        if pm and not id_conflict(fa, fb) and not number_conflict(na, nb):
            return GROUP, "prefix"
        v = self._variant(a, b)
        if v is not None:
            return v
        s = self.ctx.sim(a, b)
        if s is None or id_conflict(fa, fb):
            return None
        added = name_added(na, nb)
        if (unique_word_conflict(na, nb) or party_added(na, nb) or number_conflict(na, nb)
                or added is not None):
            # 空欄の様式と記入済み（名前に相手先・番号・人名などが足されたもの）は同一様式の側で結ぶ。
            # ただし同じフォルダにあって本文の多くが共通し、名前の違いが相手先・番号・数字でないもの
            # （「原稿」と「朱書き反映」、「先方案」と「当方修正」）は、名前に頼らずに版違いの候補にする
            if (fa.parent == fb.parent and s >= self.th_cand
                    and added not in ("取引先の名前", "番号") and not number_conflict(na, nb)
                    and _common_run(na.key, nb.key) >= max(2, 0.3 * min(len(na.key), len(nb.key)))):
                return CAND, "folder_content"
            return None
        gen = na.generic or nb.generic or (na.key == nb.key)
        if s >= self.th_content:
            return GROUP, "generic_content" if gen else "content"
        if s >= self.th_cand or (s >= self.th_cont_sim and (self.ctx.containment(a, b) or 0.0) >= self.th_cont):
            return CAND, "content_mid"
        return None

    def _variant(self, a: int, b: int) -> tuple[str, str] | None:
        """名前の違いが版・回次・時点・状態の短い表記だけで、同じか近いフォルダにある組（設計 4.1・旧 8.11 の改善）。
        名前の形を 1 つ目の根拠とし、本文の共通（0.5 以上）か書式の一致（本文の共通が低すぎないもの）を
        2 つ目の独立した根拠として、まとまりに上げる。名前キーが同じで中身がばらばらだった名前キー（汎用名として
        扱うもの）は名前の根拠に数えない。"""
        fa, fb = self.files[a], self.files[b]
        na, nb = fa.name_info, fb.name_info
        if na.key and na.key == nb.key:
            return None            # 名前キーが同じ組は上で判定済み（汎用名として扱うものを含む）
        if not near_folders(fa, fb) or not name_variant(na, nb):
            return None
        if id_conflict(fa, fb) or party_added(na, nb):
            return None
        s = self.ctx.sim(a, b)
        if s is None:
            return None
        if s >= self.th_group:
            return GROUP, "variant_content"
        if self._form_clue(a, b, s):
            return GROUP, "variant_form"
        if s >= self.th_low:
            return CAND, "variant_low"
        return None

    def _form_clue(self, a: int, b: int, s: float) -> bool:
        """名前とは独立の 2 つ目の根拠：書式（項目名 5 個以上）が 0.8 以上一致し、本文の共通が低すぎない（0.3 以上）。"""
        return (s >= self.th_variant_form_sim and self.same_form(a, b)
                and label_jaccard(self.files[a], self.files[b]) >= self.th_variant_form)

    def pair_ok(self, a: int, b: int) -> bool:
        """まとまりの層で結んでよい組か（学習・試験から使う）。"""
        r = self.relation(a, b)
        return r is not None and r[0] == GROUP

    def form_time(self, a: int, b: int) -> bool:
        """同じ書式で、名前から日付・回次・数字を除くと似ているが一致しない（設計 4.1・旧 8.11 の候補）。"""
        fa, fb = self.files[a], self.files[b]
        if not self.same_form(a, b) or not self.ctx.family_ok(a, b) or id_conflict(fa, fb):
            return False
        if name_added(fa.name_info, fb.name_info) is not None or party_added(fa.name_info, fb.name_info):
            return False   # 空欄の様式と記入済み（同一様式の側で結ぶ）
        ka, kb = _strip_time(fa.name_info.key), _strip_time(fb.name_info.key)
        if len(ka) < 4 or len(kb) < 4 or (ka == kb and fa.name_info.key == fb.name_info.key):
            return False   # 名前キーが同じ組は名前の側で判定済み。数字だけが違う組（「その5」と「その6」）は時点違いの候補
        return levenshtein_ratio(ka, kb) >= self.th_name_time

    # ---------------------------------------------------------------- 判定
    def detect(self, progress: Any = None) -> list[Group]:
        # 設計 4.1・旧 8.11 の 3：同じ名前キーの中に中身の違う組があれば、その名前キーは汎用名として扱う
        same_pairs: list[int] = []
        cap, win = int(self.s.get("pair_bucket_max", 80)), int(self.s.get("pair_window", 10))
        files = self.files

        def by_parent(x: int) -> str:
            return files[x].parent

        def by_name(x: int) -> tuple[str, int]:
            return (files[x].name_info.norm, files[x].mtime_ns)
        n_key = 0
        for key, ids in self.key_groups.items():
            if len(ids) < 2:
                continue
            low = False
            for a, b in similarity.capped_pairs(ids, cap, win, by_name, by_parent):
                n_key += 1
                if n_key % 5000 == 0 and progress is not None:
                    progress.check()
                if not self.ctx.family_ok(a, b):
                    continue
                same_pairs.append(pk(a, b))
                s = self.ctx.sim(a, b)
                # 拡張子の違う組（xlsx と書き出した csv など）は本文の取り出し方が違うので、中身の違いの証拠にしない
                if s is not None and s < self.th_low and not self.periodic(a, b) \
                        and self.files[a].ext == self.files[b].ext:
                    low = True
            if low:
                self.demoted.add(key)
        pairs: set[int] = set(same_pairs)
        del same_pairs
        self.pairs = pairs
        # 内容の候補：スケッチで絞ってから実集合で確かめる
        sketches = {fid: f.sketch for fid, f in self.files.items() if self.ctx.usable(fid)}
        k = int(self.s["sketch_k"])
        low_th = min(self.th_cand, self.th_cont_sim)
        min_shared = max(3, int(k * low_th * 0.5))
        for a, b, _n in similarity.sketch_pairs(sketches, min_shared, int(self.s["sketch_max_posting"])):
            if similarity.sketch_jaccard(sketches[a], sketches[b], k) >= low_th * 0.6:
                pairs.add(pk(a, b))
        # 名前の違いが版・回次・時点の短い表記だけの組：同じフォルダか近いフォルダの中で
        by_dir: dict[str, list[int]] = defaultdict(list)
        for fid, f in self.files.items():
            if f.name_info.generic:
                continue
            par = f.parent
            by_dir[par].append(fid)
            if "/" in par:
                by_dir[par.rsplit("/", 1)[0] + "/*"].append(fid)
        for ids in by_dir.values():
            if not 2 <= len(ids) <= 400:
                continue
            by_head2: dict[str, list[int]] = defaultdict(list)
            for x in ids:
                by_head2[self.files[x].name_info.norm[:2].lower()].append(x)
            for sub in by_head2.values():
                for a, b in similarity.capped_pairs(sub, cap, win, by_name):
                    if self.ctx.family_ok(a, b):
                        pairs.add(pk(a, b))
        # 先頭のバイト列（途中で切れた写し）：同じ拡張子で、読めなかったファイルを含む組
        by_head: dict[tuple[str, str], list[int]] = defaultdict(list)
        for fid, f in self.files.items():
            h = f.head_hashes.get("8192")
            if h:
                by_head[(f.ext, h)].append(fid)
        for ids in by_head.values():
            if 2 <= len(ids) <= 50:
                for i in range(len(ids)):
                    for j in range(i + 1, len(ids)):
                        pairs.add(pk(ids[i], ids[j]))
        # 時点だけが違うかもしれない資料：同じ書式の組から
        from .template import label_candidates
        form_ids = [i for i, f in self.files.items() if f.text_ok and len(f.labels) >= self.skel_min_labels]
        form_time_pairs = {pk(a, b) for a, b in label_candidates(self.files, form_ids, self.th_skel, cap, win)
                           if self.form_time(a, b)}
        group_edges: list[tuple[float, int, int]] = []
        cand_edges: list[tuple[float, int, int]] = []
        record_edges: list[tuple[float, int, int]] = []
        for n_rel, pkey in enumerate(sorted(pairs)):
            if n_rel % 2000 == 0 and progress is not None:
                progress.check()
            a, b = unpk(pkey)
            r = self.relation(a, b)
            if r is None:
                if period_marker_difference(files[a].name_info, files[b].name_info) \
                        and self._dated_record(a, b):
                    # 版違いとは言えない組でも、名前の鍵が同じで回ごとの印だけが違い、本文の違いが記入欄だけなら定期の記録
                    self._rel[pkey] = _DATED
                    record_edges.append((1.0 + (self.ctx.sim(a, b) or 0.0), a, b))
                elif pkey in form_time_pairs:
                    self._rel[pkey] = _FORM_TIME
                    cand_edges.append((0.1, a, b))
                continue
            w = 10.0 - REL_RANK[r[1]] + (self.ctx.sim(a, b) or 0.0)
            if r[1] == "dated_record":
                record_edges.append((w, a, b))   # 定期の記録：版違いの候補でなく、独立した種類のまとまりに
                continue
            (group_edges if r[0] == GROUP else cand_edges).append((w, a, b))
        for pkey in form_time_pairs - pairs:
            self._rel[pkey] = _FORM_TIME
            a, b = unpk(pkey)
            cand_edges.append((0.1, a, b))

        def rel_of(a: int, b: int) -> tuple[str, str] | None:
            return self._rel.get(pk(a, b)) or self.relation(a, b)

        nodes = {x for _w, a, b in group_edges for x in (a, b)}
        clusters = similarity.complete_linkage(nodes, group_edges,
                                               lambda a, b: (rel_of(a, b) or ("", ""))[0] == GROUP)
        groups = self._build(clusters, GROUP)
        in_group: dict[int, int] = {}
        for gi, c in enumerate(clusters):
            for x in c:
                in_group[x] = gi
        # 候補：まとまりと候補の組で完全連結し、まとまり 1 つに収まるものは出さない
        all_edges = group_edges + cand_edges
        cclusters = similarity.complete_linkage({x for _w, a, b in all_edges for x in (a, b)},
                                                all_edges, lambda a, b: rel_of(a, b) is not None)
        cand_clusters = []
        for c in cclusters:
            gids = {in_group.get(x, -1 - x) for x in c}
            if len(gids) <= 1:
                continue
            cand_clusters.append(c)
        # 時点違いの候補（form_time）だけでつながる候補は、版違いでなく定期の記録の候補にする（同じ書式で名前の時点だけが違う）
        rec_cand: list[list[int]] = []
        if cand_clusters:
            at = {x: ci for ci, c in enumerate(cand_clusters) for x in c}
            kinds_of: dict[int, set[str]] = defaultdict(set)
            for _w, a, b in all_edges:
                ci = at.get(a)
                if ci is not None and at.get(b) == ci:
                    kinds_of[ci].add((rel_of(a, b) or ("", ""))[1])
            rec_idx = {ci for ci, ks in kinds_of.items() if ks == {"form_time"}}
            rec_cand = [c for ci, c in enumerate(cand_clusters) if ci in rec_idx]
            cand_clusters = [c for ci, c in enumerate(cand_clusters) if ci not in rec_idx]
        out = groups + self._build(cand_clusters, CAND)
        if rec_cand:
            out += self._build(rec_cand, CAND, kind="record")
        if record_edges:
            rclusters = similarity.complete_linkage({x for _w, a, b in record_edges for x in (a, b)}, record_edges,
                                                    lambda a, b: (rel_of(a, b) or ("", ""))[1] == "dated_record")
            out += self._build(rclusters, GROUP, kind="record")
        # 関係の覚えは群を作った後は使わない（後から pair_ok を呼べば計算し直す）。後の段の置き場に回す（設計 4.5・旧 15 章のメモリ）
        self._rel.clear()
        return out

    # ---------------------------------------------------------------- 群の形
    def _version_rank(self, i: int) -> tuple:
        ni = self.files[i].name_info
        return (normalize.version_sort_key(ni.versions), normalize.date_sort_key(ni.dates),
                self.files[i].mtime_ns)

    def _order(self, ids: list[int]) -> list[int]:
        return sorted(ids, key=lambda i: (self._version_rank(i), self.files[i].rel_path))

    def _reps(self, ids: list[int]) -> list[int]:
        usable = [i for i in ids if self.ctx.usable(i)]
        if len(usable) >= 2 and len(usable) <= 60:
            avg = {i: sum(self.ctx.sim(i, j) or 0.0 for j in usable if j != i) / (len(usable) - 1) for i in usable}
            ranked = sorted(usable, key=lambda i: (-avg[i], self.files[i].depth, self.files[i].rel_path))
            rest = shallow_order(self.files, [i for i in ids if i not in set(ranked)])
            return (ranked + rest)[:3]
        return shallow_order(self.files, ids)[:3]

    def _best_rel(self, i: int, cluster: list[int]) -> tuple[str, int]:
        best: tuple[int, float, int] | None = None
        kind = ""
        for j in cluster:
            if j == i:
                continue
            r = self._rel.get(pk(i, j)) or self.relation(i, j)
            if r is None:
                continue
            t = (REL_RANK[r[1]], -(self.ctx.sim(i, j) or 0.0), j)
            if best is None or t < best:
                best, kind = t, r[1]
        return kind, (best[2] if best else cluster[0])

    def _build(self, clusters: list[list[int]], layer: str, kind: str = "series") -> list[Group]:
        key_cluster_count: Counter[str] = Counter()
        for c in clusters:
            for key in {self.files[i].name_info.key for i in c if not self.files[i].name_info.generic}:
                if len(self.key_groups.get(key, [])) >= 2:
                    key_cluster_count[key] += 1
        groups: list[Group] = []
        used: set[str] = set()
        for c in clusters:
            reps = self._reps(c)
            order = self._order(c)
            kc = Counter(self.files[i].name_info.key for i in c if not self.files[i].name_info.generic)
            primary = None
            for key, n in kc.most_common():
                if n >= 2:
                    primary = key
                    break
            rep_key = self.files[reps[0]].file_key
            if primary is not None:
                gkey = primary if key_cluster_count[primary] <= 1 else f"{primary}#{rep_key}"
            else:
                gkey = rep_key
            if layer == CAND:
                gkey = CANDIDATE_PREFIX + gkey
            if gkey in used:
                gkey = f"{gkey}#{rep_key}"
            used.add(gkey)
            rels = {i: self._best_rel(i, c) for i in c}
            mev = {i: self._member_evidence(i, rels[i][0], rels[i][1], order.index(i) + 1) for i in c}
            # いちばん新しいもの（版・日付の順の最後）に印（Q15）。定期の記録には付けない（古い回を消してよい関係ではない）
            last = order[-1]
            if kind == "series" and isinstance(mev.get(last), dict):
                if any(self._version_rank(last) == self._version_rank(i) and not
                       (self.files[last].sha256 and self.files[last].sha256 == self.files[i].sha256)
                       for i in order[:-1]):
                    mev[last]["latest_tied"] = True
                else:
                    mev[last]["latest"] = True
                    mev[last]["text"] = "いちばん新しい版（名前の版・日付・更新日時の順）。" + str(mev[last]["text"])
            if layer == CAND:
                for e in mev.values():   # 候補の根拠の強さは最大でも「弱い」（設計 4.1・旧 8.11）
                    e["strength"], e["strength_label"] = "weak", STRENGTH_LABEL["weak"]
            name = self._name(c)
            kinds = Counter(k for k, _j in rels.values())
            strength = min((REL_STRENGTH.get(k, "weak") for k in kinds), key=lambda x: STRENGTH_ORDER[x],
                           default="weak")
            if layer == CAND:
                strength = "weak"
            text = self._group_text(name, len(c), kinds, layer, c)
            if kind == "record" and layer == CAND:
                text = (f"「{name}」など {len(c)} 件：同じ書式で名前の時点だけが違う、定期の記録かもしれません。"
                        "古い回も要る記録かどうか確認が要ります")
            elif kind == "record":
                text = (f"「{name}」の定期の記録 {len(c)} 件：同じ様式に回ごと（日付・回次・人ごと）に記入したもの。"
                        "名前の違いは日付・回次などの印だけで、本文の違いは記入欄だけ。同じ文書の版ではないので、古い回も残します")
                strength = "medium"
            gev = ev(kind, strength, text, reps=reps, order=order, name_keys=sorted(kc),
                     relations=dict(kinds), layer=layer, method="rules")
            # たとえば取引先ごとの v1・v2 は、全社共通の様式でも取引先ごとに最新版を選べる。
            if kind == "series" and primary is not None:
                infos = [self.files[i].name_info for i in c]
                marks = {normalize.version_sort_key(ni.versions) for ni in infos
                         if ni.key == primary and any(v.sub in ("num", "final", "letter") for v in ni.versions)}
                if len(marks) >= 2 and all(ni.key == primary for ni in infos):
                    gev["numbered_versions"] = True
            groups.append(Group(kind, gkey, order, reps, mev, gev, name,
                                status="candidate" if layer == CAND else "auto"))
        return groups

    def _group_text(self, name: str, n: int, kinds: Counter[str], layer: str, c: list[int]) -> str:
        sims = [s for i in c for j in c if i < j for s in [self.ctx.sim(i, j)] if s is not None]
        avg = pct(sum(sims) / len(sims)) if sims else None
        if layer == CAND:
            if "name_unread" in kinds and len(kinds) == 1:
                return f"「{name}」：名前が同じ {n} 件（中身は確認できていません）。確認が要ります"
            if "folder_content" in kinds and len(kinds) == 1:
                return (f"「{name}」など {n} 件：同じフォルダにあり、本文の多くが共通します（平均 {avg}%）。"
                        "名前の違いが版・状態の違いかどうか分かりません。確認が要ります")
            if "other_place" in kinds and len(kinds) == 1:
                return (f"「{name}」など {n} 件：別々の相手・対象のフォルダにある、同じ様式の資料とみられます。"
                        "同じ文書の版かどうか分かりません。確認が要ります")
            if "marker_form" in kinds and len(kinds) == 1:
                return (f"「{name}」など {n} 件：同じ様式で、名前の違いは人・対象ごとの短い印（「_A」「_B」など）だけです。"
                        "同じ文書の版か、別々に記入したものか分かりません。確認が要ります")
            if "dated_record" in kinds and len(kinds) == 1:
                return (f"「{name}」など {n} 件：同じ様式に日付ごとに記入した記録とみられます（名前の違いは日付だけ、"
                        "本文の違いは記入欄だけ）。同じ文書の直しかどうか分かりません。確認が要ります")
            if "form_time" in kinds and len(kinds) == 1:
                return f"「{name}」など {n} 件：同じ書式で、時点だけが違う資料かもしれません。名前は一致しません。確認が要ります"
            if "variant_low" in kinds and not kinds.keys() & {"name_lowcontent", "content_mid"}:
                return (f"「{name}」など {n} 件：名前の違いは版・回次・時点の表記だけですが、本文の共通は平均 {avg}% で、"
                        "同じ文書の版かどうか分かりません。確認が要ります")
            if "name_lowcontent" in kinds:
                return (f"「{name}」：名前が同じ {n} 件。本文の共通は平均 {avg}% で、同じ文書の版かどうか分かりません。"
                        "確認が要ります")
            return f"「{name}」など {n} 件：本文の多くが共通しますが（平均 {avg}%）、名前は一致しません。確認が要ります"
        matched: list[str] = []
        unmatched: list[str] = []
        if kinds.keys() & {"name_content", "periodic", "prefix_name", "name_form"}:
            matched.append("名前（版・日付の表記を除く）")
        elif kinds.keys() & {"variant_content", "variant_form"}:
            matched.append("名前（違いは版・回次・時点・状態の短い表記だけ）")
        else:
            unmatched.append("名前")
        if kinds.keys() & {"name_content", "content", "generic_content", "variant_content"}:
            matched.append(f"本文（平均 {avg}% が共通）" if avg is not None else "本文")
        if kinds.keys() & {"variant_form", "name_form"} and "periodic" not in kinds:
            matched.append("書式（項目名）")
        if "periodic" in kinds:
            matched.append("書式・題名")
            unmatched.append("内容（回ごとに異なる）")
        if kinds.keys() & {"prefix", "prefix_name"}:
            matched.append("ファイルの先頭部分の中身（途中で切れた写しを含む）")
        if any(not self.ctx.usable(i) for i in c):
            unmatched.append("一部のファイルの本文（読めていません）")
        text = f"「{name}」の版・日付違いとみられる {n} 件。一致：{'・'.join(matched)}"
        if unmatched:
            text += f"。一致しないもの・確かめていないもの：{'・'.join(unmatched)}"
        return text

    def _name(self, ids: list[int]) -> str:
        """設計 4.4・旧 8.10：最も多い元の名前から版・日付を除いた表記（汎用名でないものを優先）。"""
        cnt = Counter(self.files[i].name_info.display for i in ids if not self.files[i].name_info.generic)
        if not cnt:
            cnt = Counter(self.files[i].name_info.display for i in ids)
        best = sorted(cnt.items(), key=lambda kv: (-kv[1], len(kv[0]), kv[0]))
        return best[0][0] if best else self.files[ids[0]].name

    def _member_evidence(self, i: int, kind: str, j: int, rank: int) -> dict[str, Any]:
        f = self.files[i]
        ni = f.name_info
        extra: dict[str, Any] = {"order": rank, "versions": [v.text for v in ni.versions],
                                 "dates": [d.value for d in ni.dates], "relation": kind}
        other = self.files[j].name if j != i else ""
        s = self.ctx.sim(i, j) if j != i else None
        disp = ni.display
        strength = REL_STRENGTH.get(kind, "weak")
        if kind == "name_content":
            text = f"名前から版・日付の表記を除くと「{disp}」で一致し、本文の {pct(s)}% が「{other}」と共通"
        elif kind == "periodic":
            oni = self.files[j].name_info if j != i else ni
            if (ni.versions or oni.versions) and not (ni.dates or oni.dates):
                # 名前の違いが rev・v・版 だけなら改訂の版（日付・月の違いなら定期の記録。Q13）
                text = f"名前と書式・題名が「{other}」と一致し、名前の違いは版の表記だけ（改訂の版。内容は版ごとに異なる）"
            else:
                text = f"名前と書式・題名が「{other}」と一致（内容は回ごとに異なる。同じフォルダの近くにある定期の記録）"
        elif kind == "prefix_name":
            text = f"名前が「{disp}」で一致し、ファイルの先頭部分の中身が「{other}」と同じ（途中で切れた写しとみられる）"
        elif kind == "prefix":
            text = f"ファイルの先頭部分の中身が「{other}」と同じ（途中で切れた写しとみられる）。名前は一致しません"
        elif kind == "generic_content":
            text = f"名前が汎用（「{f.name}」）のため本文で判定：本文の {pct(s)}% が「{other}」と共通"
        elif kind == "content":
            text = f"名前は異なるが、本文の {pct(s)}% が「{other}」と共通"
        elif kind == "name_lowcontent":
            text = f"名前は「{other}」と同じですが、本文の共通は {pct(s)}% です"
        elif kind == "name_unread":
            text = f"名前が「{other}」と同じです（中身は確認できていません）" + warning_note(f)
        elif kind == "name_form":
            text = f"名前が「{disp}」で一致し、書式（項目名）も「{other}」と一致。本文の共通は {pct(s)}%"
        elif kind == "variant_content":
            text = f"名前の違いは版・回次・時点の短い表記だけ（「{other}」）で、本文の {pct(s)}% が共通"
        elif kind == "variant_form":
            text = (f"名前の違いは版・回次・時点の短い表記だけ（「{other}」）で、書式（項目名）も一致。"
                    f"本文の共通は {pct(s)}%")
        elif kind == "variant_low":
            text = f"名前の違いは版・回次・時点の短い表記だけ（「{other}」）ですが、本文の共通は {pct(s)}% です"
        elif kind == "folder_content":
            text = f"名前は「{other}」と違いますが、同じフォルダにあり、本文の {pct(s)}% が共通です"
        elif kind == "other_place":
            text = f"「{other}」と中身は近いですが、別々の相手・対象のフォルダにあります（相手ごとに埋めた様式かもしれません）"
        elif kind == "dated_record":
            text = f"名前の違いは日付だけ（「{other}」）で、本文の違いは記入欄（日付・数値・相手）だけです（日付ごとの記録かもしれません）"
        elif kind == "form_time":
            text = f"「{other}」と同じ書式で、時点だけが違う資料かもしれません"
        elif kind == "content_mid":
            cont = self.ctx.containment(i, j)
            text = (f"名前は「{other}」と違いますが、本文の {pct(s)}% が共通です"
                    + (f"（短いほうの {pct(cont)}% が含まれる）" if cont is not None and cont > (s or 0) + 0.1 else ""))
        else:
            text = f"「{other}」と関係があるとみられます"
        return ev("name_key" if kind in NAME_KINDS else "content", strength, text, similarity=s if s is not None else None, **extra)
