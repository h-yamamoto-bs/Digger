"""同じ事柄（案件）への所属の候補（ファセット project の、確からしさの低い値）。

番号で決まった案件（project の score 0.7 以上）を種にして、番号の書かれていない資料を確からしさつきで寄せる。
まとまり（auto の群）にはしない（設計 4.1・旧 8.11 の 2 層を保つ）。整理案は score 0.5 未満を「要確認」として扱う。

手がかり（強い順。どれも一般の形で、業種の語を使わない）：
1. 版違いの群の仲間：同じ文書の別の版が案件に属していれば、その案件（0.65）。
2. 同じフォルダ：案件の資料が集まったフォルダ（その案件の資料が 25% 以上で、ほかの案件の資料が無い）の中の
   ファイル（0.55）。深いフォルダから見て、最上位の 1 段（部署・置き場）と、年・古い控え・置き場・共有の名前のフォルダは使わない。
3. 相手先＋話題＋時期：主の相手先が同じで、話題の語（タグの候補の TF-IDF）の重心との cos が高く（2 位との差もある）、
   更新時刻が案件の資料の期間の前後 120 日に入るもの（0.3〜0.6）。

混ぜてはいけない型：
- 2 つ以上の案件の番号を持つファイル（一覧・台帳）には付けない。
- 相手先が同じでも、話題がほかの案件と見分けられないものは付けない（差が小さい）。
- 番号のある案件だけを種にするので、同じ様式の別件（様式の群）や制度・製品そのものの文書は種にならない
  （年の入らない品番・設備番号は案件にしない。describe._yearish）。
"""
from __future__ import annotations

import bisect
import math
import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any, Iterable

from . import jatext, orgtopics
from .facets import Facet
from .pairs import unique_word_conflict

RECORD_MARK = "#r:"   # describe._paired_records の定期の記録の事柄の値の印
SEED_MIN = 0.7   # 0.6（本文だけの番号）も種にすると a の組の適合率が 1.00 → 0.53 に下がった
FOLDER_SHARE = 0.25
FOLDER_MIN = 2
# 採用済み（旧 FOLDER_NOT_WEAK）：個人・ダウンロード・作業中などの置き場の下では（古い控えは除く）、同じフォルダの案件を寄せない（置き場は事柄でない。第 14 回）
TOPIC_MIN_COS = 0.15
TOPIC_MARGIN = 0.05
TIME_WINDOW_MIN_DAYS = 30   # 相手先＋話題の候補の時期：案件の資料の期間の前後に、その期間の長さ（これ以上）だけ広げる（第 12 回。
                            # 以前は前後 120 日の決め打ち。60・240 日で 7 つとも点が変わらなかった）
S_SERIES, S_FOLDER = 0.65, 0.55


def _unit(v: dict[str, float]) -> dict[str, float]:
    n = math.sqrt(sum(x * x for x in v.values()))
    return {k: x / n for k, x in v.items()} if n > 0 else {}


# 採用済み（旧 FOLDER_OTHER_ID）：名前に同じ形の別の番号を持つ資料には、同じフォルダの案件を寄せない（第 15 回）


def _other_id_same_shape(f: Any, v: str) -> bool:
    from .identifiers import id_shape
    try:
        sv = id_shape(v)
    except Exception:
        return False
    return any(k != v and "filename" in o.sources and id_shape(k) == sv for k, o in getattr(f, "ids", {}).items())


def candidates(files: dict[int, Any], out: dict[int, Any], groups: list[Any],
               skip: set[int] | frozenset[int] = frozenset()) -> int:
    """out（describe の FileDesc）に project の候補の値を足す。戻り値は足したファイルの数。skip（確かな定期の記録）には
    付けない。2 つ以上の案件を挙げる文書（台帳）は種にしない。"""
    seed: dict[int, str] = {}
    label: dict[str, str] = {}
    multi: set[int] = set()
    for fid, d in out.items():
        vals = {x.value for x in d.facets if x.facet == "project"}
        if len(vals) >= 2:
            multi.add(fid)
        for x in d.facets:
            # 定期の記録の事柄（「〈番号〉#r:〈並びの名前〉」）は種にしない：同じフォルダの記録でない資料に広げない（整理案の担当の報告）
            if x.facet == "project" and x.score >= SEED_MIN and RECORD_MARK not in x.value:
                if fid in seed and seed[fid] != x.value:
                    multi.add(fid)
                seed.setdefault(fid, x.value)
                label.setdefault(x.value, x.label)
    for fid in multi:
        seed.pop(fid, None)   # 台帳・一覧の番号は所属ではない（種にしない。Codex 第 5 回 中 1）
    if not seed:
        return 0
    has_project = {fid for fid, d in out.items() if any(x.facet == "project" for x in d.facets)}
    targets = [fid for fid in files if fid in out and fid not in has_project and fid not in multi and fid not in skip]
    cand: dict[int, list[tuple[float, str, str]]] = defaultdict(list)

    # 1. 版違いの群の仲間
    for g in groups:
        if g.kind != "series" or g.status == "candidate":
            continue
        c = Counter(seed[m] for m in g.members if m in seed)
        if not c:
            continue
        v, n = c.most_common(1)[0]
        if len(c) > 1:
            continue
        for m in g.members:
            if m not in seed:
                cand[m].append((S_SERIES, v, "series"))

    # 2. 同じフォルダ（部分木）
    sub_total: Counter[str] = Counter()
    sub_proj: dict[str, Counter[str]] = defaultdict(Counter)
    for fid, f in files.items():
        parts = f.rel_path.split("/")[:-1]
        for i in range(2, len(parts) + 1):   # 最上位の 1 段は使わない
            key = "/".join(parts[:i])
            sub_total[key] += 1
            if fid in seed:
                sub_proj[key][seed[fid]] += 1
    for fid in targets:
        parts = files[fid].rel_path.split("/")[:-1]
        if any(orgtopics.kind(c) in ("personal", "loose") for c in parts):
            continue
        for i in range(len(parts), 1, -1):
            key = "/".join(parts[:i])
            pc = sub_proj.get(key)
            if not pc:
                continue
            if orgtopics.kind(parts[i - 1]) != "meaningful":
                break   # 年・古い控え・置き場・共有のような名前のフォルダは、事柄のフォルダではない
            if len(pc) == 1:
                v, n = next(iter(pc.items()))
                if _other_id_same_shape(files[fid], v):
                    break   # 自分の名前に同じ形の別の番号がある（別の件の資料。f で 2 件。第 15 回）
                if n >= FOLDER_MIN and n / sub_total[key] >= FOLDER_SHARE:
                    cand[fid].append((S_FOLDER, v, "folder"))
            break   # 最も深い、案件の資料のあるフォルダだけで決める

    # 3. 相手先＋話題＋時期
    proj_party: dict[str, Counter[str]] = defaultdict(Counter)
    cen: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    times: dict[str, list[int]] = defaultdict(list)
    for fid, v in seed.items():
        d = out[fid]
        if d.party:
            proj_party[v][d.party] += 1
    party_of = {v: c.most_common(1)[0][0] for v, c in proj_party.items() if c}
    for fid, v in seed.items():
        if v not in party_of:
            continue
        for t, w in _unit(out[fid].vector).items():
            cen[v][t] += w
        times[v].append(files[fid].mtime_ns)
    by_party: dict[str, list[str]] = defaultdict(list)
    for v, p in party_of.items():
        by_party[p].append(v)
    ucen = {v: _unit(c) for v, c in cen.items()}
    day_ns = 86400 * 10**9
    for fid in targets:
        d = out[fid]
        if not d.party or d.party not in by_party or not d.vector:
            continue
        vec = _unit(d.vector)
        # 構成員の語の無い案件（種の資料の本文が読めない・語が無い）は重心が無い：近さ 0 とみる（鍵がある前提で引かない。第 19 回）
        scored = sorted(((sum(w * ucen.get(v, {}).get(t, 0.0) for t, w in vec.items()), v) for v in by_party[d.party]),
                        reverse=True)
        cos, v = scored[0]
        second = scored[1][0] if len(scored) > 1 else 0.0
        if cos < TOPIC_MIN_COS or cos - second < TOPIC_MARGIN:
            continue
        ts = times[v]
        win = max(TIME_WINDOW_MIN_DAYS * day_ns, max(ts) - min(ts))   # 案件の期間の長さ（データから）
        if not (min(ts) - win <= files[fid].mtime_ns <= max(ts) + win):
            continue
        cand[fid].append((round(min(0.6, 0.3 + 0.75 * cos), 3), v, "party"))

    n = 0
    for fid, lst in cand.items():
        if fid in has_project or fid in multi or fid in skip:
            continue
        by_v: dict[str, float] = defaultdict(float)
        src_of: dict[str, str] = {}
        for sc, v, src in lst:
            # 別々の手がかりが同じ案件を指せば確からしさを上げる（1 − Π(1 − s)、上限 0.69）
            by_v[v] = 1 - (1 - by_v[v]) * (1 - sc)
            src_of.setdefault(v, src)
        if len(by_v) > 1:
            continue   # 手がかりが別々の案件を指す（混ぜない）
        v, sc = next(iter(by_v.items()))
        out[fid].facets.append(Facet("project", v, label.get(v, v), round(min(0.69, sc), 3), "near:" + src_of[v]))
        n += 1
    return n


EVENT_MIN, EVENT_MAX = 3, 40
EVENT_SPAN_DAYS = 120
S_EVENT = 0.45


def folder_events(files: dict[int, Any], out: dict[int, Any], skip: set[int] | frozenset[int] = frozenset()) -> int:
    """番号の無い事柄：短い期間に作られた、種類の違う資料が集まった意味のある名前のフォルダ（「新サービス」
    「2024オーバーホール」「申請2025」）を 1 つの事柄の候補にする（project、value は "e:" ＋フォルダ、score 0.45）。
    長い期間にわたって積み上がるフォルダ（「お知らせ」「議事録」）は話題の置き場なので事柄にしない。"""
    sub: dict[str, list[int]] = defaultdict(list)
    for fid, f in files.items():
        parts = f.rel_path.split("/")[:-1]
        for i in range(2, len(parts) + 1):
            sub["/".join(parts[:i])].append(fid)
    # 確かな定期の記録（skip）は事柄に入れない（中 3）
    taken: set[int] = {fid for fid, d in out.items() if any(x.facet == "project" for x in d.facets)} | set(skip)
    n = 0
    span = EVENT_SPAN_DAYS * 86400 * 10**9
    # 深いフォルダから（子で決まったファイルは親で数えない）
    for key in sorted(sub, key=lambda k: -k.count("/")):
        ids = [fid for fid in sub[key] if fid not in taken]
        name = key.rsplit("/", 1)[-1]
        if not (EVENT_MIN <= len(ids) <= EVENT_MAX) or orgtopics.kind(name) != "meaningful":
            continue
        if len(ids) < 0.8 * len(sub[key]):
            continue   # 案件の資料・定期の記録が多く混ざるフォルダ（案件のほうで決まっている）
        ts = [files[fid].mtime_ns for fid in ids]
        if max(ts) - min(ts) > span:
            continue
        # 種類の異なりは中身の単位で数える（名前だけ違う写しで種類を増やさない。代表は ID のいちばん小さい写し。
        # Codex 第 28 回 中 6 (d)）
        rep: dict[Any, int] = {}
        for fid in sorted(ids):
            rep.setdefault(getattr(files[fid], "sha256", None) or ("#", fid), fid)
        kinds = {out[fid].doctype or files[fid].ext for fid in rep.values()}
        if len(kinds) < 2:
            continue   # 同じ種類の資料だけ（様式の並び・写真の束）は事柄でない
        label = orgtopics.clean(name)
        for fid in ids:
            out[fid].facets.append(Facet("project", "e:" + key, label, S_EVENT, "near:event"))
            taken.add(fid)
            n += 1
    return n


# ------------------------------------------------------------------ 置き場をまたぐ件の結び付き（N3。第 9 回）
# 調べたこと（docs/research/cross-doc-case-linking/map.md）：時期だけでは件を決められないので語の近さに足す形にする。
# 群を連結成分で作らず、群の構成員との平均の近さで 1 件ずつ入れる。よくある名前の一致は弱く見る。
# 出力は確かな層に入れず、project の低い値（要確認）にする。
LINK_TERM_MIN = 0.12      # 群の構成員との平均の近さ（文書ベクトルの cos）の下限
LINK_TERM_ALONE = 0.30    # 語の近さがこれ以上なら、相手先か時期のどちらか 1 つの一致で足りる（下ならどちらも要る）
LINK_TIME_SIGMA_DAYS = 30.0
LINK_TIME_MIN = 0.5       # 時期の一致とみる重み（ガウス型。約 35 日以内）
LINK_LONG_DAYS = 180      # 構成員の期間がこれより長い件（長く続く案件）には時期の一致を数えない
LINK_GROUP_MAX = 40       # これより大きい件は種にしない（置き場・一覧の束）
LINK_MARGIN = 0.03        # 1 位と 2 位の件の点の差の下限
LINK_PARTY_MAX_SHARE = 0.05   # 全体のこの割合を超えるファイルに出る相手先は、一致に数えない（よくある名前）
S_LINK_BASE, S_LINK_MAX = 0.3, 0.45
# 採用済み（旧 LINK_MERGE_EVENTS）：番号の無い事柄のフォルダを、置き場の違う件へ寄せる
# 第 10 回：第 9 回で足りなかった 3 つの型
# 採用済み（旧 LINK_ALIAS）：相手先の一致に、相手先の別の書き方の候補（party_hint）も数える
LINK_PHRASE = True          # 珍しい事柄の名前の句（複合語）の一致を、語の近さとは別の手がかりにする（句だけでは結ばない）
LINK_PHRASE_DF = 6          # 句の珍しさ：これ（か log2(ファイル数)）以下のファイルに出る句（第 12 回：以前の「1%」は 10 万件で
                            # 1000 件に出る句まで珍しいとみていた。3・12 でも割合 0.5%・2% でも 7 つの点は変わらなかった）
LINK_PHRASE_COS = 0.12      # 句と相手先が合うときの、語の近さの下限（第 11 回で 0.03 から上げた：dev の誤り）。句と時期だけなら LINK_PHRASE_TIME_COS
# 第 11 回：誤った結び付きの型ごとの防ぎ
# 採用済み（旧 LINK_SKIP_GUIDES）：受け手から、手引き・書き方・様式・ひな形の文書を除く（どの件にも似るが、どの件のものでもない）
# 採用済み（旧 LINK_SKIP_PERIODIC）：受け手から、定例の報告（日報・週報・月報）を除く（同じ種類の定例の文書どうしで似る）
# 採用済み（旧 LINK_SKIP_SIBLING）：件の側に、同じ種類で名前の固有の語だけが違う文書（別の部署・相手先が埋めた同じ様式）があれば結ばない
# 採用済み（旧 LINK_PARTY_DOMINANT）：件の相手先は、相手先のある構成員の半分以上に出るものだけ
LINK_PHRASE_TIME_COS = 0.20 # 句と時期だけで結ぶときの、語の近さの下限（相手先が無いとき）
_GUIDE = re.compile(r"様式|書式|雛形|ひな形|テンプレート|記入例|記載例|記入要領|記載要領|書き方|手引|マニュアル|見本|"
                    r"フォーマット|template|manual|sample", re.I)
_GUIDE_END = re.compile(r"(?:" + _GUIDE.pattern + r")$", re.I)
_NAME_SEG = re.compile(r"[\s_\-－‐()（）\[\]【】「」『』]+")
# 採用済み（旧 LINK_MERGE_SIBLING）：事柄を件に寄せるときも、同じ様式の別の件（_sibling）があれば寄せない（第 12 回 中 10）
# 採用済み（旧 LINK_GUIDE_SEG）：手引きの語は、名前の区切りの 1 つの終わりにあるときだけ（「流量計マニュアル切替工事」は工事の文書。第 12 回 中 10）
_PERIODIC_DOCTYPES = {"日報", "週報", "月次報告"}
# 採用済み（旧 LINK_SKIP_DATED）：受け手から、日付だけの名前のファイルを除く（日報・週報の誤った結び付き）
_DATED_ONLY = re.compile(r"[\d\s_\-.()（）年月日週第回号度]+")
# 第 12 回（Codex 第 5 回 高 1）：10 万件で件の組を全部比べない
LINK_POSTING_MAX = 200      # 候補を集める語・句の索引で、これより多くの件に出る語・句は使わない（よくある語。ほかの語で届く）


def _is_guide(stem: str) -> bool:
    """手引き・書き方・様式・ひな形の文書の名前か。"""
    t = unicodedata.normalize("NFKC", stem)
    return any(_GUIDE_END.search(re.sub(r"[\d.]+$", "", seg)) for seg in _NAME_SEG.split(t) if seg)


def _sibling(files: dict[int, Any], out: dict[int, Any], fid: int, mem: list[int]) -> bool:
    """件の構成員に、受け手と同じ種類で、名前に互いに無い固有の語がある文書がある（「DX表彰_申請書_総務部」と
    「DX表彰_エントリー申請書_営業部」：同じ様式を別の部署・相手先が埋めたもの。別の件）。"""
    dt = getattr(out[fid], "doctype", None)
    na = getattr(files[fid], "name_info", None)
    if not dt or na is None:
        return False
    for m in mem:
        nb = getattr(files.get(m), "name_info", None)
        if nb is not None and getattr(out.get(m), "doctype", None) == dt and unique_word_conflict(na, nb):
            return True
    return False


def link_cases(files: dict[int, Any], out: dict[int, Any], ids: dict[int, Any], ws: dict[int, Any],
               own: set[str] | frozenset[str] = frozenset(), skip: set[int] | frozenset[int] = frozenset(),
               events: dict[int, Any] | None = None, events_strong: dict[int, Any] | None = None,
               candidates: list[dict[str, Any]] | None = None, trace: list[tuple[Any, ...]] | None = None) -> int:
    """番号の無い文書を、置き場をまたいで件（project の値）の候補にする。手がかりは語の近さ（必ず）＋相手先・時期の
    どちらか（語の近さが弱いときは両方）。ids・ws は文書ベクトル（orgtopics.DocVectors の TF-IDF、L2 正規化）。
    skip は定期の記録などの、件にしないファイル。戻り値は足したファイルの数。
    candidates を渡すと、番号の無い件ごとのほかの置き場の候補（_case_candidates）をそこへ足す（呼び出しごとの戻り。
    モジュールの共有の変数には置かない）。trace を渡すと、結び付きの候補と手がかり（ファイル, 件, cos, 相手先, 時期, 句）を
    そこへ足す（調べるときだけ）。"""
    members: dict[str, list[int]] = defaultdict(list)
    label: dict[str, str] = {}
    has_project: set[int] = set()
    for fid, d in out.items():
        vals: dict[str, None] = {}
        for x in d.facets:
            if x.facet == "project":
                vals.setdefault(x.value)
                label.setdefault(x.value, x.label)
        if not vals:
            continue
        has_project.add(fid)
        if len(vals) >= 2:
            continue   # 台帳・一覧（2 つ以上の案件を挙げる文書）は件の構成員にしない（記載した番号は所属ではない）
        for v in vals:
            members[v].append(fid)   # 1 文書の中で値を重ねない（ファイルごとに 1 回。件数に比例）
    groups = {v: m for v, m in members.items() if 2 <= len(m) <= LINK_GROUP_MAX}
    if not groups:
        return 0
    n_all = max(1, len(out))
    party_n: Counter[str] = Counter()
    parties: dict[int, set[str]] = {}
    for fid, d in out.items():
        ps = {x.value for x in d.facets if (x.facet == "party" or (x.facet == "party_hint"))
              and x.value not in own}
        if ps:
            parties[fid] = ps
            # よくある名前かどうかは、相手先のタグだけで数える（別の書き方の候補で数が増えて「よくある」にならないように）
            # 置き場（フォルダ名・番号）から当てた相手先も数えない（同じフォルダの全部に付いて数が増える。第 11 回）
            party_n.update(x.value for x in d.facets if x.facet == "party" and x.value in ps
                           and x.source not in ("folder", "code", "path"))
    common = {p for p, c in party_n.items() if c > max(3, LINK_PARTY_MAX_SHARE * n_all)}
    day = 86400 * 10**9
    # 件ごとの相手先・時期・語の索引（構成員の重みの大きい語だけで候補を絞る）
    g_party: dict[str, set[str]] = {}
    g_times: dict[str, list[int]] = {}
    index: dict[int, set[str]] = defaultdict(set)
    for v, mem in groups.items():
        gp = set().union(*(parties.get(m, set()) for m in mem)) - common
        # 件の相手先は、相手先のある構成員の半分以上に出るものだけ（いろいろな相手先の書類の置き場「請求書控」では
        # どの相手先も件の相手先ではない。第 11 回）
        withp = [m for m in mem if parties.get(m)]
        cnt = Counter(p for m in withp for p in parties[m])
        gp = {p for p in gp if cnt[p] * 2 >= len(withp)}
        g_party[v] = gp
        g_times[v] = sorted(files[m].mtime_ns for m in mem if m in files)
        for m in mem:
            tw = sorted(zip(ws.get(m, ()), ids.get(m, ())), reverse=True)[:20]
            for _w, t in tw:
                index[t].add(v)
    # 件の重心（構成員の文書ベクトルの平均）。構成員との平均の cos は、重心との内積と同じ（構成員ごとに比べない）
    cen: dict[str, dict[int, float]] = {}
    for v, mem in groups.items():
        acc: dict[int, float] = defaultdict(float)
        for m in mem:
            for t, w in zip(ids.get(m, ()), ws.get(m, ())):
                acc[t] += w
        cen[v] = {t: w / len(mem) for t, w in acc.items()}
    # 事柄の名前の句：文書の句（名前・題名・見出し・本文の頭）とフォルダ名の句。全体で少なく、2 か所以上のフォルダに出るもの
    phr: dict[int, set[int]] = {}
    strong: dict[int, set[int]] = {}   # 名前・題名・見出し・フォルダ名に出た句（片方にこれがあるときだけ手がかりにする）
    g_phr: dict[str, set[int]] = {}
    g_strong: dict[str, set[int]] = {}
    p_index: dict[int, set[str]] = defaultdict(set)
    if LINK_PHRASE and events is not None:
        # 2 回なめる：1 回目は句の件数とフォルダの数だけ数え、2 回目に珍しい句だけをファイルごとに持つ（10 万件のメモリ。第 11 回）
        comp_ph: dict[str, tuple[int, ...]] = {}

        def folder_phrases(f: Any) -> list[int]:
            got: list[int] = []
            for comp in f.rel_path.split("/")[1:-1]:
                ph = comp_ph.get(comp)
                if ph is None:
                    acc: set[int] = set()
                    for run in jatext.noun_runs(comp):
                        acc |= orgtopics.event_phrases(run)
                    ph = comp_ph[comp] = tuple(acc)
                got.extend(ph)
            return got
        p_df: Counter[int] = Counter()
        p_dirs: dict[int, Any] = {}
        for fid, f in files.items():
            if fid not in out:
                continue
            ps2 = set(events.get(fid, ())) | set(folder_phrases(f))
            if not ps2:
                continue
            p_df.update(ps2)
            d0 = f.rel_path.rsplit("/", 1)[0]
            for p in ps2:
                x = p_dirs.get(p)
                if x is None:
                    p_dirs[p] = d0
                elif x is not True and x != d0:
                    p_dirs[p] = True   # 2 か所以上のフォルダに出た
        lim = max(LINK_PHRASE_DF, math.log2(n_all))
        # 相手先の名前は句に数えない（相手先の手がかりとして別に見る）
        pnames = {orgtopics._term_id("ev:" + k.lower()) for k in party_n} | {orgtopics._term_id("ev:" + k.lower()) for k in own}
        rare = {p for p, c in p_df.items() if 2 <= c <= lim and p_dirs.get(p) is True and p not in pnames}
        del p_df, p_dirs
        for fid, f in files.items():
            if fid not in out:
                continue
            fp = set(folder_phrases(f))
            ps2 = (set(events.get(fid, ())) | fp) & rare
            if ps2:
                phr[fid] = ps2
                st = (set(events_strong.get(fid, ())) if events_strong else set()) | fp
                st &= rare
                if st:
                    strong[fid] = st
        for v, mem in groups.items():
            g_phr[v] = set().union(*(phr.get(m, set()) for m in mem))
            g_strong[v] = set().union(*(strong.get(m, set()) for m in mem))
            for p in g_phr[v]:
                p_index[p].add(v)

    def dot(xv: dict[int, float], c: dict[int, float]) -> float:
        if len(xv) > len(c):
            xv, c = c, xv
        return sum(w * c.get(t, 0.0) for t, w in xv.items())

    def time_near(t0: list[int], ts: list[int]) -> bool:
        if not ts or ts[-1] - ts[0] > LINK_LONG_DAYS * day:
            return False   # 長く続く件には時期の一致を数えない
        if not t0:
            return False
        gap = abs(t0[0] - ts[0])
        for a in t0:   # 並べた時刻を二分探索（組ごとに全部の時刻を比べない）
            i = bisect.bisect_left(ts, a)
            for j in (i - 1, i):
                if 0 <= j < len(ts):
                    gap = min(gap, abs(a - ts[j]))
        return math.exp(-0.5 * (gap / day / LINK_TIME_SIGMA_DAYS) ** 2) >= LINK_TIME_MIN

    moved: dict[str, str] = {}   # 寄せた事柄 → 寄せ先の件（索引は古い件の名前のままなので、引いた後で付け替える）

    def resolve(v: str) -> str:
        while v in moved:
            v = moved[v]
        return v

    def lookup(keys: Iterable[int], idx: dict[int, set[str]]) -> set[str]:
        got: set[str] = set()
        for k in keys:
            ps = idx.get(k)
            if ps and len(ps) <= LINK_POSTING_MAX:
                got |= ps
        return {resolve(v) for v in got}

    n = 0
    # 番号の無い事柄のフォルダ（e:）は、置き場の違う件と語の近さ＋相手先か時期が合えば、その件に寄せる（値を付け替える）
    for v in sorted((v for v in groups if v.startswith("e:")), key=lambda v: len(groups[v])):
        mem = groups[v]
        near: list[tuple[float, str]] = []
        for w2 in lookup(cen[v], index):
            mem2 = groups[w2]
            if w2 == v or not mem2:
                continue
            cos = dot(cen[v], cen[w2])
            party_ok = bool(g_party[v] & g_party[w2])
            tn = time_near(g_times[v], g_times[w2])
            if cos >= LINK_TERM_ALONE and (party_ok or tn):
                if any(_sibling(files, out, m, mem2) for m in mem):
                    continue   # 同じ様式を別の部署・相手先が埋めたものがある（別の件。中 10）
                near.append((cos, w2))
        if not near:
            continue
        near.sort(reverse=True)
        if len(near) > 1 and near[0][0] - near[1][0] < LINK_MARGIN:
            continue
        w2 = near[0][1]
        if len(groups[w2]) + len(mem) > LINK_GROUP_MAX:
            continue
        for m in mem:
            for i, x in enumerate(out[m].facets):
                if x.facet == "project" and x.value == v:
                    out[m].facets[i] = Facet("project", w2, label.get(w2, w2), min(x.score, S_LINK_MAX), "near:link")
        n1, n2 = len(groups[w2]), len(mem)
        merged: dict[int, float] = defaultdict(float)
        for c0, k in ((cen[w2], n1), (cen[v], n2)):
            for t, w in c0.items():
                merged[t] += w * k / (n1 + n2)
        cen[w2] = dict(merged)
        groups[w2] = groups[w2] + mem
        g_party[w2] |= g_party[v]
        g_times[w2] = sorted(g_times[w2] + g_times[v])
        # 寄せた後の索引・句も寄せ先へ（中 2：寄せる前の事柄の索引のままだと、寄せ先に届かなかった）
        g_phr[w2] = g_phr.get(w2, set()) | g_phr.get(v, set())
        g_strong[w2] = g_strong.get(w2, set()) | g_strong.get(v, set())
        moved[v] = w2
        groups[v] = []
        n += len(mem)
    scored: list[tuple[float, int, str]] = []
    for fid in files:
        if fid in has_project or fid in skip or fid not in out or not ids.get(fid):
            continue
        stem = files[fid].rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if _DATED_ONLY.fullmatch(stem):
            continue   # 日付だけの名前（日報・週報の 1 回分）は件に寄せない
        if _is_guide(stem):
            continue   # 手引き・書き方・様式・ひな形
        if getattr(out[fid], "doctype", None) in _PERIODIC_DOCTYPES:
            continue   # 定例の報告
        mine_ph = phr.get(fid, set())
        cands = lookup(ids[fid], index) | lookup(mine_ph, p_index)
        if not cands:
            continue
        xv = dict(zip(ids[fid], ws[fid]))
        mine = parties.get(fid, set()) - common
        res: list[tuple[float, str]] = []
        for v in cands:
            mem = groups[v]
            if not mem:
                continue
            cos = dot(xv, cen[v])
            shared = mine_ph & g_phr.get(v, set())
            phrase_ok = bool(shared & (strong.get(fid, set()) | g_strong.get(v, set())))
            if cos < (LINK_PHRASE_COS if phrase_ok else LINK_TERM_MIN):
                continue
            party_ok = bool(mine & g_party[v])
            time_ok = time_near([files[fid].mtime_ns], g_times[v])
            if not ((cos >= LINK_TERM_ALONE and (party_ok or time_ok)) or (cos >= LINK_TERM_MIN and party_ok and time_ok)
                    or (phrase_ok and party_ok) or (phrase_ok and time_ok and cos >= LINK_PHRASE_TIME_COS)):
                continue   # 語の近さに、相手先か時期の一致を足す（語が弱ければ両方）。句は相手先か時期と一緒のときだけ
            if _sibling(files, out, fid, mem):
                continue
            res.append((cos + 0.1 * party_ok + 0.05 * time_ok + 0.1 * phrase_ok, v))
            if trace is not None:
                trace.append((fid, v, round(cos, 3), party_ok, time_ok, phrase_ok))
        if not res:
            continue
        res.sort(reverse=True)
        if len(res) > 1 and res[0][0] - res[1][0] < LINK_MARGIN:
            continue   # 2 つの件のどちらとも言えない
        scored.append((res[0][0], fid, res[0][1]))
    # 点の高い順に 1 件ずつ入れる。1 つの件に足すのは元の大きさまで（まとめすぎない）
    added: Counter[str] = Counter()
    for sc, fid, v in sorted(scored, reverse=True):
        if added[v] >= max(3, len(groups[v])):
            continue
        added[v] += 1
        s = round(min(S_LINK_MAX, S_LINK_BASE + 0.5 * sc), 3)
        out[fid].facets.append(Facet("project", v, label.get(v, v), s, "near:link"))
        n += 1
    if candidates is not None:
        candidates += _case_candidates(files, out, ids, ws, groups, cen, label, parties, common, g_party,
                                     g_times, phr, strong, g_phr, g_strong, skip, time_near, dot)
    return n


# 番号の無い件（事柄のフォルダ e:・件名 n:）ごとに、ほかの置き場の同じ件らしい資料の候補を順位つきで残す（link_cases の candidates）
CAND_TOP = 10              # 核ごとに残す候補の数
CAND_MIN = 0.15            # 候補に残す点の下限（語の近さ＋相手先 0.1＋時期 0.05＋句 0.1）
CAND_CORE_TERMS = 30       # 核の重心のうち、候補を引く索引に使う重みの大きい語の数


def _case_candidates(files: dict[int, Any], out: dict[int, Any], ids: dict[int, Any], ws: dict[int, Any],
                     groups: dict[str, list[int]], cen: dict[str, dict[int, float]], label: dict[str, str],
                     parties: dict[int, set[str]], common: set[str], g_party: dict[str, set[str]],
                     g_times: dict[str, list[int]], phr: dict[int, set[int]], strong: dict[int, set[int]],
                     g_phr: dict[str, set[int]], g_strong: dict[str, set[int]], skip: set[int] | frozenset[int],
                     time_near: Any, dot: Any) -> list[dict[str, Any]]:
    """番号の無い件の「核になる束」（事柄のフォルダ・件名で結んだ project の値の構成員）と、ほかの置き場にある同じ件らしい
    資料の候補（点の高い順に CAND_TOP 件）。点は結び付き（link_cases）と同じ手がかり：語の近さ＋相手先 0.1＋時期 0.05＋
    事柄の名前の句 0.1。番号の確かな件（project の点が SEED_MIN 以上で番号の値）に入っているファイル・定期の記録・手引きは候補に
    しない。ほかの核の構成員は候補にする（1 つの件が 2 か所以上のフォルダに割れているとき、核どうしが互いの候補になる）。"""
    cores = {v: mem for v, mem in groups.items() if v[:2] in ("e:", "n:") and len(mem) >= 2}
    if not cores:
        return []
    numbered: set[int] = set()
    for fid, d in out.items():
        if any(x.facet == "project" and x.value[:2] not in ("e:", "n:") and x.score >= SEED_MIN for x in d.facets):
            numbered.add(fid)
    t_index: dict[int, list[str]] = defaultdict(list)
    for v in cores:
        for t, _w in sorted(cen[v].items(), key=lambda kv: -kv[1])[:CAND_CORE_TERMS]:
            t_index[t].append(v)
    p_index: dict[int, list[str]] = defaultdict(list)
    for v in cores:
        for p in g_phr.get(v, ()):
            p_index[p].append(v)
    core_of: dict[int, set[str]] = defaultdict(set)
    for v, mem in cores.items():
        for m in mem:
            core_of[m].add(v)
    best: dict[str, list[tuple[float, int, bool, bool, bool]]] = defaultdict(list)
    for fid in files:
        if fid in numbered or fid in skip or fid not in out or not ids.get(fid):
            continue
        stem = files[fid].rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if _is_guide(stem) or getattr(out[fid], "doctype", None) in _PERIODIC_DOCTYPES:
            continue
        mine_ph = phr.get(fid, set())
        cs: set[str] = set()
        for t in ids[fid]:
            got = t_index.get(t)
            if got and len(got) <= LINK_POSTING_MAX:
                cs.update(got)   # 多くの核に出る語（よくある語）では候補を集めない（ほかの語で届く。件数の二乗にしない）
        for p in mine_ph:
            got = p_index.get(p)
            if got and len(got) <= LINK_POSTING_MAX:
                cs.update(got)
        cs -= core_of.get(fid, set())
        if not cs:
            continue
        xv = dict(zip(ids[fid], ws[fid]))
        mine = parties.get(fid, set()) - common
        for v in cs:
            cos = dot(xv, cen[v])
            shared = mine_ph & g_phr.get(v, set())
            phrase_ok = bool(shared & (strong.get(fid, set()) | g_strong.get(v, set())))
            party_ok = bool(mine & g_party[v])
            time_ok = time_near([files[fid].mtime_ns], g_times[v])
            sc = cos + 0.1 * party_ok + 0.05 * time_ok + 0.1 * phrase_ok
            if sc < CAND_MIN:
                continue
            lst = best[v]
            if len(lst) < CAND_TOP:
                lst.append((sc, fid, party_ok, time_ok, phrase_ok))
                lst.sort(reverse=True)
            elif sc > lst[-1][0]:
                lst[-1] = (sc, fid, party_ok, time_ok, phrase_ok)
                lst.sort(reverse=True)
    res: list[dict[str, Any]] = []
    for v, mem in sorted(cores.items()):
        res.append({"core": v, "label": label.get(v, v), "members": sorted(mem), "parties": sorted(g_party.get(v, ())),
                    "span_days": round((g_times[v][-1] - g_times[v][0]) / 86400e9) if g_times.get(v) else None,
                    "candidates": [{"file_id": fid, "score": round(sc, 3), "party": po, "time": to, "phrase": ph}
                                   for sc, fid, po, to, ph in best.get(v, [])]})
    return res


# ------------------------------------------------------------------ 第 26 回：件の固有の鍵（本文）
# 番号の確かな件（核）ごとに、構成員に共通して全体では少ない語（相手先・物件・部屋・事柄の語の組）を固有の鍵にし、本文などに
# その鍵の語が BK_MIN_TERMS 個以上ある、番号の無い資料を、その件の候補（候補の層）にする。1 語だけでは付けない。
# 2 つ以上の件に当たる資料・時期が件の期間から離れている資料・定期の記録・手引きは付けない。
BODY_KEYS = True          # 第 26 回：候補の層だけ（総合点は 9 データとも ±0、全部の層の件の再現率 k .142→.545・a .543→.873）
BK_MIN_TERMS = 3          # 一致する鍵の語の数の下限
BK_SHARE = 0.5            # 鍵の語：核の構成員のこの割合以上（かつ 2 件以上）に出る
BK_DF_MULT = 2.0          # 鍵の語：全体で、核の大きさのこの倍＋BK_DF_ADD 件以下にしか出ない
BK_DF_ADD = 3
BK_DF_SHARE = 0.0         # ……か、全体のこの割合（LINK_POSTING_MAX まで）以下（0.1 は j で 1→3 件、a・d で減る。入れない）
BK_TIME_PAD_DAYS = 60     # 件の期間の前後にこれ（か期間の長さ）だけ広げた中の資料だけ
BK_ANCHOR = True          # 一致に件の固有名詞（相手先・物件・地名）を 1 つ以上含める。名前に件に無い固有名詞があれば付けない
BK_HEAD_CHARS = 2000      # 件の固有名詞を拾う本文の頭の長さ
BK_TIME_PAD_MAX_DAYS = 365   # 期間の前後に広げる幅の上限（長く続く核でも無制限に広げない。Codex 第 26 回 中 3）


def proper_ids(text: str) -> set[int]:
    """固有名詞（地名・人名・組織名など）の語と、その前後とつないだ 2 語の語の番号（orgtopics.DocVectors と同じ作り方）。"""
    out: set[int] = set()
    for run in jatext.noun_runs(text):
        ws = [(t.surface.lower(), t.pos == "固有名詞") for t in run
              if t.pos in orgtopics._VEC_POS and not orgtopics._NUMSYM.fullmatch(t.surface)]
        for i, (w, pr) in enumerate(ws):
            if not pr:
                continue
            if len(w) >= 2:
                out.add(orgtopics._term_id(w))
            for a, b in ((ws[i - 1][0], w) if i > 0 else ("", ""), (w, ws[i + 1][0]) if i + 1 < len(ws) else ("", "")):
                if a and b and len(a) + len(b) >= 3:
                    out.add(orgtopics._term_id(a + b))
    return out


def proper_words(text: str) -> set[int]:
    """固有名詞そのもの（隣の語とつながない）の語の番号。名前の矛盾の判定に使う（Codex 第 26 回 中 4）。"""
    return {orgtopics._term_id(t.surface.lower()) for run in jatext.noun_runs(text) for t in run
            if t.pos == "固有名詞" and len(t.surface) >= 2 and not orgtopics._NUMSYM.fullmatch(t.surface)}


def _content_key(files: dict[int, Any], fid: int) -> Any:
    f = files.get(fid)
    h = getattr(f, "sha256", None) if f is not None else None
    return h or ("#", fid)


def body_key_links(files: dict[int, Any], cores: dict[str, list[int]], ids: dict[int, Any],
                   skip: set[int] | frozenset[int] = frozenset(), anchors: dict[str, set[int]] | None = None
                   ) -> dict[str, list[int]]:
    """cores：件の鍵 → 構成員（番号の確かな件）。ids：文書の語（orgtopics.DocVectors.ids）。
    anchors：件ごとの固有名詞の語（構成員の名前・題名・本文の頭から。BK_ANCHOR のとき、一致にこれを 1 つ以上含める）。
    戻り：件の鍵 → 足す候補のファイル（構成員でないもの）。"""
    in_core = {m for mem in cores.values() for m in mem}
    # 完全重複は 1 文書に数える（核の大きさ・語の支持・語の多さ。Codex 第 26 回 中 2）。写しの語は合わせる
    # （名前の語は写しごとに違う。どの写しを代表にしても同じ結果にする。Codex 第 27 回 中 9）
    full = cores
    unit: dict[str, list[set[int]]] = {}
    reps: dict[str, list[int]] = {}
    for k, mem0 in cores.items():
        by_ck: dict[Any, set[int]] = {}
        rep: dict[Any, int] = {}
        for m in mem0:
            c = _content_key(files, m)
            by_ck.setdefault(c, set()).update(ids.get(m, ()))
            rep[c] = min(rep.get(c, m), m)
        unit[k] = list(by_ck.values())
        reps[k] = sorted(rep.values())
    cores = reps
    common: dict[str, set[int]] = {}
    for k, mem in cores.items():
        if not 2 <= len(mem) <= LINK_GROUP_MAX:
            continue
        cnt: Counter[int] = Counter()
        for ts0 in unit[k]:
            cnt.update(ts0)
        need = max(2, math.ceil(BK_SHARE * len(mem)))
        common[k] = {t for t, c in cnt.items() if c >= need}
    want = set().union(*common.values()) if common else set()
    df: Counter[int] = Counter()   # 候補の語だけ数える（10 万件で全部の語の表を持たない）
    if not want:
        return {}   # 核が無い・共通の語が無い（全部の文書をなめない）
    copies: Counter[Any] = Counter(_content_key(files, fid) for fid in ids)
    dup_terms: dict[Any, set[int]] = {}   # 写しのある中身：写しの語を合わせて 1 文書に数える（並びに依らない）
    for fid, xs in ids.items():
        ck = _content_key(files, fid)
        if copies[ck] < 2:
            df.update(t for t in set(xs) if t in want)
        else:
            dup_terms.setdefault(ck, set()).update(t for t in xs if t in want)
    for ts1 in dup_terms.values():
        df.update(ts1)
    sig: dict[str, set[int]] = {}
    core_terms: dict[str, set[int]] = {k: set().union(*unit[k]) for k in common}
    index: dict[int, list[str]] = defaultdict(list)   # 鍵の語 → 件（逆引き）
    for k, cs in common.items():
        lim = max(BK_DF_MULT * len(cores[k]) + BK_DF_ADD, min(BK_DF_SHARE * len(ids), LINK_POSTING_MAX))
        s = {t for t in cs if df[t] <= lim}
        if len(s) >= BK_MIN_TERMS:
            sig[k] = s
            for t in s:
                index[t].append(k)
    if not sig:
        return {}
    # 件の固有名詞のうち、構成員の 2 件以上の語にあるもの（全体での多さは問わない：物件・相手先は件をまたいで出る）
    anc: dict[str, set[int]] = {}
    if anchors is not None:
        for k in sig:
            cnt2: Counter[int] = Counter()
            for ts0 in unit[k]:
                cnt2.update(ts0 & anchors.get(k, set()))
            anc[k] = {t for t, c in cnt2.items() if c >= 2}
    day = 86400 * 10**9
    span: dict[str, tuple[int, int]] = {}
    for k in list(sig):
        # 更新時刻の無い資料（0）は期間に入れない。有効な時刻が 2 つ無い核は使わない（Codex 第 26 回 中 3）
        ts = sorted(files[m].mtime_ns for m in full[k] if m in files and (files[m].mtime_ns or 0) > 0)
        if len({_content_key(files, m) for m in full[k] if m in files and (files[m].mtime_ns or 0) > 0}) < 2:
            del sig[k]
            continue
        pad = min(max(BK_TIME_PAD_DAYS * day, ts[-1] - ts[0]), BK_TIME_PAD_MAX_DAYS * day)
        span[k] = (ts[0] - pad, ts[-1] + pad)
    if not sig:
        return {}
    index = defaultdict(list, {t: [k for k in ks if k in sig] for t, ks in index.items()})
    out: dict[str, list[int]] = defaultdict(list)
    for fid, f in files.items():
        if fid in in_core or fid in skip or not ids.get(fid):
            continue
        stem = f.rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if _is_guide(stem) or _DATED_ONLY.fullmatch(stem) or f.name_info.generic:
            continue   # 手引き・日付だけの名前（日報の 1 回分）・汎用の名前（ダウンロードの「download (11)」）
        hit: Counter[str] = Counter()
        for t in set(ids[fid]):
            for k in index.get(t, ()):
                hit[k] += 1
        ks = [k for k, c in hit.items() if c >= BK_MIN_TERMS]
        if len(ks) != 1:
            continue   # どの件にも足りない・2 つ以上の件に当たる
        k = ks[0]
        lo, hi = span[k]
        if not (f.mtime_ns or 0) > 0 or not lo <= f.mtime_ns <= hi:
            continue
        if BK_ANCHOR and anchors is not None:
            mine = set(ids[fid])
            if not (mine & anc.get(k, set())):
                continue   # 相手先・物件・地名などの固有の語が 1 つも合わない（事柄の語だけ）
            # 名前に、件の資料に無い固有名詞がある（同じ事柄の語の、別の物件・相手先の資料）。
            # 固有名詞そのもので比べる（隣の普通名詞とつないだ語では比べない。Codex 第 26 回 中 4）。
            # 件の側は、構成員の名前・題名・本文の頭の固有名詞（anchors）も含める（間引いた文書の語だけで比べない。第 27 回 中 4）
            if proper_words(stem) - core_terms[k] - anchors.get(k, set()):
                continue
        out[k].append(fid)
    return dict(out)
