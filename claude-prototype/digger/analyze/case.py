"""同じ番号・名称を持つ資料 `case`（設計 4.2・旧 8.5。設計 4.1・旧 8.11 の改訂が優先。種類の名前を「同一案件」から改めた）。

設計 4.1・旧 8.11 の 2 層：
- まとまり：番号がファイル名・フォルダ名・題名のどれかにあるか、本文で項目名（番号・No・コード・型番など）の
  直後にあるファイルが 2 件以上。
- 候補：本文の地の文や表の中にだけ出る番号、項目名つきの名称（件名・工事名など）が一致するだけのもの、
  値を名前に含むフォルダの配下というだけのもの。まとまりに加わるファイルがあるときだけ出す。
- 根拠の強さ：番号が 2 か所以上（名前とフォルダ、など）にあるファイルは「強い」、1 か所は「中」、候補は「弱い」。

以下は 設計 4.2・旧 8.5 の元の記述：

- 識別子ごとに 1 群（その識別子を持つファイルの集合）。群をまたいで連結しない。ファイルは複数の案件群に入ってよい。
- 対象の 20%（設定）を超えるファイルに出る識別子と、1 ファイルにしか無い識別子は群にしない。
- 本文から同じ形の識別子が 6 個（設定）以上取れたファイル（一覧・台帳の類）は、本文由来の識別子では入れない
  （features.first_pass で本文由来を取らない）。
- 2 つの識別子の群の構成がほぼ同じ（Jaccard が設定以上）なら 1 群にまとめる。まとめ方も完全連結（鎖にしない）。
- 根拠の強さ：名前由来・パス由来 strong、題名・本文由来 medium。gkey は識別子の比較用キー。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from . import normalize, similarity
from .common import CANDIDATE_PREFIX, Group, ev, shallow_order
from .features import _PAREN_PART, FileFeat, IdOcc

SOURCE_RANK = {"filename": 0, "path": 1, "title": 2, "body_head": 3, "body_text": 4}
SOURCE_TEXT = {"filename": "名前に", "path": "フォルダ名に", "title": "題名に", "body_head": "本文の項目に",
               "body_text": "本文の中に"}
SOURCE_SHORT = {"filename": "名前", "path": "フォルダ名", "title": "題名", "body_head": "本文の項目",
                "body_text": "本文の中"}
GROUP_SOURCES = {"filename", "path", "title", "body_head"}


# 番号のある場所の内訳に出す、番号以外の理由で入ったファイル（中身が同じ写し、利用者が入れたもの）
OTHER_SHORT = {"copy": "中身が同じ写し", "user": "利用者が入れたもの"}


def group_text(disp_ids: list[str], src_count: Counter[str] | dict[str, int], n: int) -> str:
    """番号の群の文。n は今の構成員の数（修正の後に作り直すときも使う）。"""
    parts = [f"{SOURCE_SHORT[s]} {src_count[s]}" for s in SOURCE_RANK if src_count.get(s)]
    parts += [f"{OTHER_SHORT[s]} {src_count[s]}" for s in OTHER_SHORT if src_count.get(s)]
    text = (f"番号「{'」「'.join(disp_ids)}」を持つ資料 {n} 件（番号のある場所：{'、'.join(parts)}）。"
            f"一致：番号。確かめていないもの：資料どうしの内容の関係")
    if src_count.get("body_head"):
        text += "。本文の項目にだけ番号があるファイルを含む"
    return text


def member_source(mev: Any) -> str:
    """構成員の根拠から、内訳に数える場所（番号の場所、写し、利用者）。"""
    items = mev if isinstance(mev, list) else [mev]
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("type") == "user":
            return "user"
        if it.get("type") == "sha256":
            return "copy"
        if it.get("source") in SOURCE_RANK:
            return str(it["source"])
    return "copy"


NAME_PREFIX = "N:"
FOLDER_EXTRA_CHARS = 12   # 案件名の鍵（識別子の鍵と混ざらないように）


def _occ(f: FileFeat, k: str) -> IdOcc | None:
    return f.case_names.get(k[len(NAME_PREFIX):]) if k.startswith(NAME_PREFIX) else f.ids.get(k)


def _folder_key(comp: str) -> str:
    return re.sub(r"[\s　・,、。.]", "", _PAREN_PART.sub("", normalize.nfkc(comp))).lower()


# 採用済み（旧 PARTY_CODES）：相手先の番号を案件のまとまりにしない（T3）
_ID_SEP = re.compile(r"^[\s_\-－・.,、【】\[\]()（）]+|[\s_\-－・.,、【】\[\]()（）]+$")
_YEARLIKE = re.compile(r"(?<!\d)(19|20)\d{2}(?!\d)|^(?:[RHS]|令和|平成)\d{1,2}(?=[-_.年])", re.I)   # 西暦・和暦の年の部分


def _period_name(s: str) -> bool:
    return bool(normalize.find_dates(s, [])) or not any(c.isalpha() for c in s)


def _folder_pairs(files: dict[int, FileFeat]) -> tuple[dict[str, tuple[str, str]], dict[str, set[int]]]:
    """フォルダ名で、いつも同じ名前と対になって出る番号（「〈番号〉_〈名前〉」。その名前は他の番号と対にならない）
    → (名前の鍵, 名前)。と、番号ごとのパスに番号のあるファイル。"""
    pair: dict[str, set[str]] = defaultdict(set)
    disp_name: dict[str, str] = {}
    name_ids: dict[str, set[str]] = defaultdict(set)
    members: dict[str, set[int]] = defaultdict(set)
    for fid, f in files.items():
        comps = f.rel_path.split("/")[:-1]
        for k, occ in f.ids.items():
            if "path" not in occ.sources:
                continue
            members[k].add(fid)
            d = normalize.nfkc(occ.display).lower()
            for comp in comps:
                c = normalize.nfkc(comp)
                pos = c.lower().find(d)
                if pos < 0:
                    continue
                rest = _ID_SEP.sub("", c[:pos] + " " + c[pos + len(d):]).strip()
                if len(rest) < 2 or _period_name(rest):
                    pair[k].add("")
                    continue
                rk = _folder_key(rest)
                pair[k].add(rk)
                name_ids[rk].add(k)
                disp_name.setdefault(rk, rest)
    out: dict[str, tuple[str, str]] = {}
    for k, names in pair.items():
        if len(names) != 1:
            continue
        rk = next(iter(names))
        if rk and name_ids[rk] == {k}:
            out[k] = (rk, disp_name[rk])
    return out, members


def paired_codes(files: dict[int, FileFeat]) -> dict[str, tuple[str, str]]:
    """フォルダ名で同じ名前と対になる番号の鍵 → (番号の表示, 対になる名前)。年の部分・期間・案件の広がりは問わない
    （第 24 回：案件から外した定期の記録にも相手先を付けるため）。"""
    pairs, members = _folder_pairs(files)
    return {k: (files[next(iter(members[k]))].ids[k].display, name) for k, (_rk, name) in pairs.items()}


def party_codes(files: dict[int, FileFeat]) -> dict[str, tuple[str, str]]:
    """相手先に振った番号（得意先コードなど）の鍵 → (番号の表示, 対になる相手先の名前)。出方で見分ける（T3）：
    - フォルダ名で、いつも同じ名前と対になって出る（「〈番号〉_〈名前〉」）。その名前は他の番号と対にならない
      （同じ相手の別の案件の番号「CL24-047_X」「CL24-049_X」は案件の番号）。
    - 番号に年の部分（19xx・20xx）が無い。
    - 長い期間・多くの案件にまたがる：その番号のファイルの名前・フォルダの年が 2 つ以上か、その中に別の番号（案件の番号）で
      2 件以上がまとまるものが 2 つ以上ある。"""
    pairs, members = _folder_pairs(files)
    out: dict[str, tuple[str, str]] = {}
    for k, (rk, name) in pairs.items():
        f0 = files[next(iter(members[k]))]
        disp = f0.ids[k].display
        if _YEARLIKE.search(normalize.nfkc(disp)):
            continue
        years: set[str] = set()
        others: Counter[str] = Counter()
        for fid in members[k]:
            f = files[fid]
            for dt in f.name_info.dates:
                v = str(dt.value)
                if v[:2] in ("19", "20"):
                    years.add(v[:4])
            for comp in f.rel_path.split("/")[:-1]:
                for dt in normalize.find_dates(normalize.nfkc(comp), []):
                    v = str(dt.value)
                    if v[:2] in ("19", "20"):
                        years.add(v[:4])
            others.update(x for x, o in f.ids.items() if x != k and o.sources & {"filename", "path"})
        # 中に 2 件以上の案件（別の番号を 2 件以上が持つ）が 2 つ以上ある
        if len(years) >= 2 or sum(1 for v in others.values() if v >= 2) >= 2:
            out[k] = (disp, name)
    return out


# 第 23 回：定期の記録（確かな kind=record と、名前が日付・回次だけ違う RUN_MIN 件以上の並び）を、相手先・物件の
# 番号の案件のまとまりに入れない（毎月の明細・報告が案件と一つになるのを防ぐ）
RUN_MIN = 3
_EVENT_WORD = re.compile(r"[一-龥々〆ヶ]+|[ァ-ヴー]+")
_RUN_NOISE = re.compile(r"[\d\s　()（）\[\]【】「」『』・.,、。:：_\-~～/]|令和|平成|年度|年|月|日|第|回|号")


def run_stem(f: FileFeat, key: str) -> str:
    """名前から拡張子・日付・数字・記号と番号 key を除いた表記（定期の記録の並びの名前）。"""
    stem = normalize.nfkc(f.name.rsplit(".", 1)[0])
    occ = f.ids.get(key)
    if occ is not None:
        stem = stem.replace(normalize.nfkc(occ.display), "")
    return _RUN_NOISE.sub("", stem)


def _runs(files: dict[int, FileFeat], fids: set[int], key: str) -> set[int]:
    """fids のうち、名前から日付・数字・番号を除いた表記が同じで、名前の日付が違うものが RUN_MIN 件以上ある並び。"""
    by: dict[str, list[int]] = defaultdict(list)
    for fid in fids:
        f = files[fid]
        if not f.name_info.dates:
            continue
        by[run_stem(f, key).lower() + "." + f.name.rsplit(".", 1)[-1].lower()].append(fid)
    out: set[int] = set()
    for stem, xs in by.items():
        if len(xs) >= RUN_MIN and len({str(files[x].name_info.dates[0].value) for x in xs}) == len(xs):
            out.update(xs)
    return out


def _party_event(files: dict[int, FileFeat], ids_: set[int], rec: set[int], k: str) -> set[int]:
    """相手先・物件と対になる番号のまとまりから、案件の資料だけを残す（第 23 回）：
    - 外した定期の記録の置き場のフォルダの名前（「出張手配」）を名前に含むファイル（同じ定期の手配の請求など）を外す。
    - 番号がフォルダ（相手先のフォルダ）にしか無いファイルは、名前か相手先のフォルダの下のフォルダ名に、番号を名前に
      持つファイルの 2 件以上に共通する語（「外壁」「招待旅行」）を含むものだけ残す。共通する語が無いときは残す。"""
    rec_dirs = {_folder_key(files[x].rel_path.split("/")[-2]) for x in rec if "/" in files[x].rel_path}
    rec_dirs = {d for d in rec_dirs if len(d) >= 2}

    def name_of(fid: int) -> str:
        return _folder_key(files[fid].name.rsplit(".", 1)[0])

    keep = {x for x in ids_ if not any(d in name_of(x) for d in rec_dirs)}
    coded = {x for x in keep if files[x].ids[k].sources - {"path"}}
    wc: Counter[str] = Counter()
    for x in coded:
        f = files[x]
        src = normalize.remove_spans(f.name_info.norm, f.name_info.versions + f.name_info.dates + f.name_info.ids)
        wc.update({w for w in _EVENT_WORD.findall(src) if len(w) >= 2})
    words = [w for w, c in wc.items() if c >= 2]
    if not words:
        return keep   # 番号を名前に持つ資料に共通の事柄が無い：相手先のフォルダ全体が一つの件のことがある
    out = set(coded)
    for x in keep - coded:
        f = files[x]
        d = normalize.nfkc(files[x].ids[k].display).lower()
        comps = f.rel_path.split("/")
        at = max((i for i, c in enumerate(comps[:-1]) if d in normalize.nfkc(c).lower()), default=-1)
        text = normalize.nfkc(" ".join(comps[at + 1:]))
        if any(w in text for w in words):
            out.add(x)
    return out


def detect(files: dict[int, FileFeat], settings: dict[str, Any], common_terms: set[str] | None = None,
           records: set[int] | None = None) -> list[Group]:
    """common_terms：名前の頻出語（設計 4.2・旧 8.8）。案件名がこれだけのときは鍵にしない。
    records：確かな定期の記録のファイル（相手先・物件の番号の確かなまとまりから外す。第 23 回）。"""
    n = len(files)
    max_files = float(settings["case_identifier_max_file_ratio"]) * n
    merge_th = float(settings["case_merge_min_jaccard"])
    common = {t.lower() for t in (common_terms or set())}
    by_id: dict[str, set[int]] = {}      # まとまりにしてよい出所のファイル
    weak: dict[str, set[int]] = {}       # 候補にしか使わない出所のファイル（設計 4.1・旧 8.11）
    display: dict[str, str] = {}
    labels: dict[str, str] = {}
    for fid in sorted(files):
        for k, occ in files[fid].ids.items():
            (by_id if occ.sources & GROUP_SOURCES else weak).setdefault(k, set()).add(fid)
            display.setdefault(k, occ.display)
        for nk, occ in files[fid].case_names.items():
            if nk in common:
                continue
            k = NAME_PREFIX + nk
            weak.setdefault(k, set()).add(fid)
            display.setdefault(k, occ.display)
            labels.setdefault(k, occ.label)
    # 案件名を含むフォルダの配下のファイルも入れる（設計 4.2・旧 8.5 追補）
    name_keys = [k for k in weak if k.startswith(NAME_PREFIX)]
    if name_keys:
        dirs: dict[str, list[int]] = {}
        for fid, f in files.items():
            for comp in f.rel_path.split("/")[:-1]:
                dirs.setdefault(_folder_key(comp), []).append(fid)
        by_len: dict[int, list[str]] = defaultdict(list)
        for dk in dirs:
            by_len[len(dk)].append(dk)
        for k in name_keys:
            nk = k[len(NAME_PREFIX):]
            # 案件名に短い付記（番号・年度など）を足した程度のフォルダ名だけ。長い説明のフォルダ名
            # （「…新築工事_施工体制台帳と…の写し」）は案件のフォルダとは限らないので使わない（判定の担当が決めた）
            for dk in (d for ln in range(len(nk), len(nk) + FOLDER_EXTRA_CHARS + 1) for d in by_len.get(ln, ())):
                fids = dirs[dk]
                if nk in dk:
                    for fid in fids:
                        if fid not in weak[k]:
                            weak[k].add(fid)
                            files[fid].case_names.setdefault(
                                nk, IdOcc(key=nk, display=display[k], label=labels[k])).sources.add("path")
    # 相手先の番号（T3）：案件ではなく相手先を指す番号は、確かな案件のまとまりにしない（describe が相手先に出す）
    for k in party_codes(files):
        ids_ = by_id.pop(k, None)
        if ids_:
            weak.setdefault(k, set()).update(ids_)
    # 第 23 回：定期の記録だけのまとまりは案件でない。相手先・物件と対になる番号（フォルダ名「番号_名前」）では、
    # 中の定期の記録を外し、案件の資料だけを残す（工事番号の日報のように、案件の番号の中の記録は外さない）
    paired = _folder_pairs(files)[0]
    for k, ids_ in list(by_id.items()):
        rec = (ids_ & records if records else set()) | _runs(files, ids_, k)
        if rec and (rec == ids_ or k in paired):
            by_id[k] = ids_ = ids_ - rec
        if k in paired and ids_:
            by_id[k] = _party_event(files, ids_, rec, k)
    candidates = _candidates(files, by_id, weak, display, labels, max_files)
    keys = sorted(k for k, s in by_id.items() if 2 <= len(s) <= max_files)
    idx = {k: i for i, k in enumerate(keys)}

    def jac(a: int, b: int) -> float:
        sa, sb = by_id[keys[a]], by_id[keys[b]]
        return len(sa & sb) / len(sa | sb)

    # 構成がほぼ同じ識別子の群をまとめる（共通のファイルがある組だけを候補にする）
    file_keys: dict[int, list[int]] = {}
    for k in keys:
        for fid in by_id[k]:
            file_keys.setdefault(fid, []).append(idx[k])
    cand: set[tuple[int, int]] = set()
    for ks in file_keys.values():
        for x in range(len(ks)):
            for y in range(x + 1, len(ks)):
                a, b = sorted((ks[x], ks[y]))
                cand.add((a, b))
    edges = [(jac(a, b), a, b) for a, b in cand if jac(a, b) >= merge_th]
    merged = similarity.complete_linkage(range(len(keys)), edges, lambda a, b: jac(a, b) >= merge_th)
    in_merged = {x for c in merged for x in c}
    clusters = merged + [[i] for i in range(len(keys)) if i not in in_merged]

    groups: list[Group] = []
    for c in clusters:
        ck = sorted((keys[i] for i in c), key=lambda k: (-len(by_id[k]), k))
        members: set[int] = set().union(*(by_id[k] for k in ck))
        primary = ck[0]
        mev: dict[int, dict[str, Any]] = {}
        src_count: Counter[str] = Counter()
        for fid in members:
            f = files[fid]
            best: Any = None
            for k in ck:
                hit = _occ(f, k)
                if hit is None:
                    continue
                for src in hit.sources:
                    cand_t = (SOURCE_RANK[src], k)
                    if best is None or cand_t < best:
                        best = cand_t
            assert best is not None
            src = next(s for s, r in SOURCE_RANK.items() if r == best[0])
            src_count[src] += 1
            k = best[1]
            hit = _occ(f, k)
            srcs = sorted((hit.sources if hit else {src}) & GROUP_SOURCES, key=lambda x: SOURCE_RANK[x])
            strength = "strong" if len(srcs) >= 2 else "medium"
            where = "と".join(SOURCE_SHORT[x] for x in srcs)
            mev[fid] = ev("identifier", strength, f"{where}に番号「{display[k]}」がある", identifier=display[k],
                          source=src, sources=srcs)
        id_keys = [k for k in ck if not k.startswith(NAME_PREFIX)]
        nm_keys = [k for k in ck if k.startswith(NAME_PREFIX)]
        disp_ids = [display[k] for k in id_keys]
        strength = "strong" if all(m["strength"] == "strong" for m in mev.values()) else "medium"
        text = group_text(disp_ids, src_count, len(members))
        gev = ev("case", strength, text, identifiers=disp_ids, identifier_keys=id_keys,
                 case_names=[display[k] for k in nm_keys],
                 reps=[], sources=dict(src_count))
        order = sorted(members, key=lambda i: (SOURCE_RANK[mev[i]["source"]], files[i].depth, files[i].rel_path))
        reps = order[:3]
        gev["reps"] = reps
        primary = id_keys[0] if id_keys else primary
        extra = {"identifier": display[primary]} if id_keys else {"case_name": display[primary]}
        groups.append(Group("case", primary, shallow_order(files, members), reps, mev, gev, extra=extra))
    return groups + candidates


# 「案件名_見積」「案件名_契約」「案件名_図面」のように、本文の項目や番号がなくても
# 複数の業務文書に同じ名称を付けている場合。共通語による推測と区別し、区切りを完全一致で見る。
_TITLE_SPLIT = re.compile(r"[\s_・【】「」\[\]]+|(?<=[^\x00-\x7F])-(?=[^\x00-\x7F])")
_CODE = re.compile(r"[A-Za-z]{1,8}[-.]?\d{2,}(?:[-.]\d+)*", re.I)
_DOC_ROLE = re.compile(
    r"(見積|発注|注文|受注|契約|請求|納品|検収|支払|領収|仕様|要件|設計|図面|工程|日程|進行|企画|提案|"
    r"案内|報告|予算|決算|議事|稟議|決裁|申請|通知|連絡|計画|調査|検討|作業|手順|写真|募集|申込|"
    r"proposal|contract|invoice|specification|quotation|report|design|minutes|estimate|schedule)", re.I)
_SKIP_TITLE = re.compile(
    r"(?:年度|年版|月分|一覧表?|報告書|請求書|見積書|申請書|議事録|管理表|明細書?|雛形|ひな形|"
    r"テンプレート|部門|部|課|事務局|事業所|チーム|構成図|ログ|ダウンロード|未整理|デスクトップ|"
    r"backup|archive|template|screenshot|documents|meeting|company|client|customer)$", re.I)
_ONLY_ROLE = re.compile(_DOC_ROLE.pattern + r"(?:書|書類|書控|書案|録|案|表|明細|依頼書|一覧|確認書)?", re.I)


def _work_title(f: FileFeat) -> tuple[str, str, str] | None:
    ni = f.name_info
    if ni.generic:
        return None
    stem = normalize.remove_spans(ni.norm, ni.versions + ni.dates)
    parts = [s for s in _TITLE_SPLIT.split(stem) if s and s != "-"]
    if len(parts) < 2:
        return None
    # 「見積書_会社_工事名」と「会社_工事名_契約書」を同じ順序にそろえる。
    # 書類の種類だけで独立した要素のときに限る。例「設計システム開発」は切らない。
    first_role = _ONLY_ROLE.fullmatch(parts[0])
    if first_role and not _ONLY_ROLE.fullmatch(parts[-1]):
        parts = parts[1:] + parts[:1]
    lead = 1
    if _CODE.fullmatch(parts[0]) or parts[0].lower() in ("project", "proj", "pj", "案件", "プロジェクト"):
        if len(parts) < 3:
            return None
        lead = 2
    # 英文の複合名も区切りの手前までを保つ。「Lake East」「Lake West」を Lake でまとめない。
    if not first_role and "_" in stem and " " in stem.split("_")[0].strip():
        lead = len(_TITLE_SPLIT.split(stem.split("_")[0].strip()))
        if lead >= len(parts):
            return None
    # 取引先名だけで別案件を接合しない。連続する名称部分を最大3つまで保つ。
    for pos in range(lead, min(4, len(parts))):
        if _ONLY_ROLE.fullmatch(parts[pos]):
            lead = pos
            break
        # 「設計システム開発」など書類の種類を含む名称も、独立した見出しの手前まで残す。
        if _CODE.fullmatch(parts[pos]):
            break
    name = " ".join(parts[:lead])
    topic = parts[lead - 1]
    key = normalize.text_key(topic)
    if (len(key) < 4 or len(name) > 55 or not re.search(r"[^\d\W_]", key)
            or normalize.is_generic(key, False) or _SKIP_TITLE.search(key)
            or (len(parts) > lead + 1 and _CODE.fullmatch(parts[lead]))
            or _ONLY_ROLE.fullmatch(key) or _CODE.fullmatch(topic)):
        return None
    # 役割の異なる書類の数を数える。日付・版・取引先や個人名が違うだけでは別の役割にならない。
    role = _DOC_ROLE.search("".join(parts[lead:]))
    return normalize.nfkc(name).casefold(), name, role.group(0).lower() if role else ""


def title_groups(files: dict[int, FileFeat], cases: list[Group], records: set[int]) -> list[Group]:
    """識別子で確定した群・定期の記録は維持する。各資料は最大 1 つの新しい群にしか入れない。"""
    covered = {fid for g in cases if g.status != "candidate" for fid in g.members} | records
    by: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for fid, f in files.items():
        if fid not in covered and (parts := _work_title(f)):
            key, name, role = parts
            by[key].append((fid, name, role))
    out = []
    for key, rows in sorted(by.items()):
        if len(rows) < 3:
            continue
        roles = {role for _, _, role in rows if role}
        if len(roles) < 3 or sum(bool(r) for _, _, r in rows) * 2 < len(rows):
            continue
        mem = shallow_order(files, [fid for fid, _, _ in rows])
        # コピーや同じ版を数えて根拠を水増ししない。別々の案件番号を含む場合は統合しない。
        if len({files[fid].sha256 or f"#{fid}" for fid, _, role in rows if role}) < 3:
            continue
        numbers = {x.text for fid in mem for x in files[fid].name_info.ids}
        if len(numbers) > 1:
            continue
        label = Counter(n for _, n, _ in rows).most_common(1)[0][0]
        reps = list(dict((role, fid) for fid, _, role in rows if role).values())[:3]
        prefix = "ファイル名の先頭" if all(
            normalize.text_key(files[i].name_info.display).startswith(normalize.text_key(label)) for i in mem
        ) else "ファイル名"
        why = f"{prefix}に「{label}」が共通し、{'・'.join(sorted(roles)[:4])}など用途の異なる書類がそろっています。"
        gev = ev("case_title", "medium", why, identifiers=[], identifier_keys=[], case_names=[label],
                 reps=reps, sources={"filename": len(mem)}, title_match=True)
        mev = {i: ev("case_title", "medium", f"{prefix}に「{n}」がある",
                     source="filename", sources=["filename"]) for i, n, _ in rows}
        out.append(Group("case", NAME_PREFIX + "title:" + key, mem, reps, mev, gev,
                         extra={"case_name": label, "title_match": True}))
    return out


def _candidates(files: dict[int, FileFeat], by_id: dict[str, set[int]], weak: dict[str, set[int]],
                display: dict[str, str], labels: dict[str, str], max_files: float) -> list[Group]:
    """設計 4.1・旧 8.11 の候補：本文の中にだけある番号、名称の一致、名称を含むフォルダの配下。まとまりに加わるファイルがあるもの。"""
    out: list[Group] = []
    for k in sorted(weak):
        strong_m = by_id.get(k, set())
        extra_m = weak[k] - strong_m
        members = strong_m | extra_m
        if not extra_m or len(members) < 2 or len(members) > max_files:
            continue
        mev: dict[int, dict[str, Any]] = {}
        is_name = k.startswith(NAME_PREFIX)
        lab = labels.get(k, "件名")
        for fid in members:
            occ = _occ(files[fid], k)
            srcs = occ.sources if occ else set()
            if fid in strong_m:
                where = "と".join(SOURCE_SHORT[x] for x in sorted(srcs & GROUP_SOURCES, key=lambda x: SOURCE_RANK[x]))
                txt = f"{where}に番号「{display[k]}」がある"
            elif is_name and "path" in srcs and not (srcs - {"path"}):
                txt = f"{lab}「{display[k]}」を名前に含むフォルダの中にあります（番号の裏づけはありません）"
            elif is_name:
                txt = f"本文の{lab}が「{display[k]}」です（番号の裏づけはありません）"
            else:
                txt = f"本文の中に番号「{display[k]}」が出てきます（名前・題名・項目にはありません）"
            mev[fid] = ev("case_name" if is_name else "identifier", "weak", txt, source=min(
                srcs or {"body_text"}, key=lambda x: SOURCE_RANK.get(x, 9)))
        what = f"{lab}「{display[k]}」" if is_name else f"番号「{display[k]}」"
        why = ("名称が一致するだけで、番号の裏づけがありません" if is_name
               else "番号が本文の中にしか出てこないファイルを含みます")
        gev = ev("case", "weak", f"{what}を持つかもしれない資料 {len(members)} 件。{why}。確認が要ります",
                 layer="candidate", identifiers=[] if is_name else [display[k]],
                 case_names=[display[k]] if is_name else [])
        order = sorted(members, key=lambda i: (0 if i in strong_m else 1, files[i].depth, files[i].rel_path))
        gev["reps"] = order[:3]
        extra = {"case_name": display[k]} if is_name else {"identifier": display[k]}
        out.append(Group("case", CANDIDATE_PREFIX + k, shallow_order(files, members), order[:3], mev, gev,
                         extra=extra, status="candidate"))
    return out


def body_key_groups(files: dict[int, FileFeat], groups: list[Group], links: dict[str, list[int]]) -> list[Group]:
    """件の固有の鍵（本文。affinity.body_key_links）で結べた資料を、その件を広げる候補の群にする（第 26 回）。"""
    core = {g.gkey: g for g in groups if g.kind == "case" and g.status != "candidate"}
    out: list[Group] = []
    for k, add0 in sorted(links.items()):
        g = core.get(k)
        if g is None or not add0:
            continue
        add = set(add0)   # 構成員ごとの「足した資料か」を線形に探さない
        gm = set(g.members)
        members = gm | add
        what = g.extra.get("identifier") or g.extra.get("case_name") or k
        mev: dict[int, dict[str, Any]] = {}
        for fid in members:
            if fid in add:
                # 語の組は名前・題名・本文を合わせた語（どこで当たったかは持たない）。本文を読めない資料もある（Codex 第 26 回 低 3）
                mev[fid] = ev("body_key", "weak", f"名前・題名・本文の語に、件「{what}」の資料に共通する語の組があります（番号の裏づけはありません）",
                              source="name_title_body")
            else:
                mev[fid] = g.member_evidence.get(fid) or ev("identifier", "strong", f"件「{what}」の資料", source="filename")
        gev = ev("case", "weak", f"件「{what}」に入るかもしれない資料 {len(add)} 件（名前・題名・本文の語の組の一致。番号の裏づけはありません）。確認が要ります",
                 layer="candidate", identifiers=[what] if g.extra.get("identifier") else [], case_names=[])
        order = sorted(members, key=lambda i: (0 if i in gm else 1, files[i].depth, files[i].rel_path))
        gev["reps"] = order[:3]
        gev["core"] = k   # 広げる元の件の鍵（Codex 第 27 回 中 9）
        out.append(Group("case", CANDIDATE_PREFIX + "bk:" + k, shallow_order(files, members), order[:3], mev, gev,
                         extra=dict(g.extra), status="candidate"))
    return out


# 第 27 回：核の無い件（番号も名前の件も無い件）に、事柄のフォルダ（affinity.folder_events の「e:」）を件の核として使う。
# まとめすぎの防ぎ：folder_events の条件（3〜40 件、意味のある名前、120 日以内、種類 2 つ以上、定期の記録を除く）に加え、
# 書類の種類（見積・契約・報告など）が分かる資料が EVENT_DOC_MIN 件以上あること（手引き・お知らせ・研修資料の置き場は
# 種類の無い資料ばかり）、半分以上がすでに確かな件にいないこと。
EVENT_CASES = True    # 第 27 回：d +0.16・f +1.28、ほか ±0。確かな層の P は下がらない
EVENT_DOC_MIN = 2
EVENT_COVERED = 0.5
EVENT_CERTAIN = True    # フォルダ名に番号・年か固有名詞（人の名前の個人フォルダを除く）があれば確かな層に
EVENT_SURE_DOCS = 0     # （試し）種類の分かる書類がこれ以上あれば、名前に番号・固有名詞が無くても確かな層に（0 は使わない）


def _proper(text: str) -> bool:
    """名前に固有名詞（地名・組織名など）があるか。人の名前だけの名前（「担当/加藤」の個人の置き場）は数えない。"""
    from . import jatext
    toks = [t for run in jatext.noun_runs(text) for t in run]
    if toks and all(t.pos == "固有名詞" and t.sub == "人名" for t in toks):
        return False
    return any(t.pos == "固有名詞" and len(t.surface) >= 2 for t in toks)


def _person(text: str) -> bool:
    from . import jatext
    toks = [t for run in jatext.noun_runs(text) for t in run]
    return bool(toks) and all(t.pos == "固有名詞" and t.sub == "人名" for t in toks)


_NOTICE_DIR = re.compile(r"掲示|お知らせ|回覧|周知|告知|連絡事項|通達|様式|書式|雛形|ひな形|テンプレート|マニュアル|手引")


EVENT_PREFIX = "e:"         # 資料の project の値「e:〈フォルダ〉」（affinity.folder_events）
EVENT_GROUP_PREFIX = "ev:"  # 事柄の件の群の鍵「ev:〈フォルダ〉」（候補は「cand:ev:〈フォルダ〉」）


def event_group_key(project: str) -> str | None:
    """資料の project の値「e:〈フォルダ〉」→ 事柄の件の群の鍵「ev:〈フォルダ〉」。事柄の値でなければ None。"""
    return EVENT_GROUP_PREFIX + project[len(EVENT_PREFIX):] if project.startswith(EVENT_PREFIX) else None


def event_project_value(gkey: str) -> str | None:
    """事柄の件の群の鍵「ev:〈フォルダ〉」（候補は頭に cand:）→ 資料の project の値「e:〈フォルダ〉」。事柄の件でなければ None。
    群の鍵と project の値の対応はこの 2 つの関数だけで決める（却下の同期 facet_sync と整理案が使う。Codex 第 27 回 中 11）。"""
    k = gkey[len(CANDIDATE_PREFIX):] if gkey.startswith(CANDIDATE_PREFIX) else gkey
    return EVENT_PREFIX + k[len(EVENT_GROUP_PREFIX):] if k.startswith(EVENT_GROUP_PREFIX) else None


def _leaf_has_code(leaf: str, fs: list[FileFeat]) -> bool:
    """フォルダ名に番号の形の識別子（番号の決まりで道筋から取れたもの）がある。年・月・1 文字の数字だけは数えない
    （識別子にならない。Codex 第 27 回 中 8 (a)）。"""
    t = normalize.nfkc(leaf).lower()
    for code in {normalize.nfkc(o.display).lower() for f in fs for o in f.ids.values() if "path" in o.sources and o.display}:
        # 識別子の完全一致：前後が英数字でない（「K-2041」を「K-20415」の一部として数えない。Codex 第 28 回 中 6 (c)）
        if re.search(r"(?<![0-9a-z])" + re.escape(code) + r"(?![0-9a-z])", t):
            return True
    return False


def event_groups(files: dict[int, FileFeat], groups: list[Group], desc: dict[int, Any]) -> list[Group]:
    """事柄のフォルダ（project の "e:" の値）を、件の群にする（第 27 回。群の鍵は project の値と同じ。第 28 回）。
    核はフォルダの中の資料（near:event）。数は中身の単位（完全重複は 1 件）。確かな層にするのは（Codex 第 27 回 中 8）：
    - フォルダ名に番号の形の識別子があるか、固有名詞（人の名前だけでなく、同じ親の別のフォルダ名に無いもの）がある
    - 祖先のフォルダと構成員が個人の置き場でなく、祖先に掲示・様式・手引きの置き場が無い
    - 構成員がどの確かな件にもいない
    ほかの置き場から寄せた資料（near:link）は、名前か題名にフォルダ名の固有名詞があるときだけ確かな層に入れ、ほかは候補にする。"""
    from .. import personal
    from .affinity import proper_words
    covered = {m for g in groups if g.kind == "case" and g.status != "candidate" for m in g.members}
    by: dict[str, list[int]] = defaultdict(list)
    linked: dict[str, list[int]] = defaultdict(list)
    label: dict[str, str] = {}
    for fid, d in desc.items():
        for x in d.facets:
            if x.facet == "project" and x.value.startswith(EVENT_PREFIX) and fid in files:
                (by if x.source == "near:event" else linked)[x.value].append(fid)
                label[x.value] = x.label
    if not by:
        return []
    # 親のフォルダ → 子のフォルダ名。フォルダの一覧（ファイルより少ない）から、事柄のフォルダの親の分だけ作る
    want = {v[len(EVENT_PREFIX):].rpartition("/")[0] for v in by}
    children: dict[str, set[str]] = defaultdict(set)
    for d in {f.rel_path.rpartition("/")[0] for f in files.values()}:
        parts = d.split("/") if d else []
        for j in range(len(parts)):   # 最上位のフォルダは親 "" の子（Codex 第 28 回 中 6 (b)）
            par = "/".join(parts[:j])
            if par in want:
                children[par].add(parts[j])
    pw_memo: dict[str, set[int]] = {}

    def pw(text: str) -> set[int]:
        if text not in pw_memo:
            pw_memo[text] = proper_words(text)
        return pw_memo[text]
    out: list[Group] = []
    for v, mem in sorted(by.items()):
        # 中身の単位で数える（同じ中身の写しは、ID のいちばん小さいものを代表に。並びに依らない）
        rep: dict[Any, int] = {}
        for m in sorted(mem):
            rep.setdefault(files[m].sha256 or ("#", m), m)
        uniq = sorted(rep.values())
        if len(uniq) < 3 or sum(1 for m in uniq if m in covered) >= EVENT_COVERED * len(uniq):
            continue
        docs = sum(1 for m in uniq if getattr(desc[m], "doctype", None))
        if docs < EVENT_DOC_MIN:
            continue   # 種類の分かる書類が少ない（手引き・掲示・研修資料の置き場）
        what = label.get(v) or v[2:].rsplit("/", 1)[-1]
        folder = v[len(EVENT_PREFIX):]
        gk = event_group_key(v) or v
        parent, _sl, leaf = folder.rpartition("/")
        owners = {x.value for m in mem for x in desc[m].facets if x.facet == "owner"}
        private = any(personal.is_personal_file(files[m].rel_path, None, any(
            x.facet == "personal" and x.value == "private" for x in desc[m].facets)) for m in mem)
        notice = any(_NOTICE_DIR.search(normalize.nfkc(c)) for c in folder.split("/"))
        own = pw(leaf) if _proper(leaf) else set()
        if own and any(own & pw(c) for c in children.get(parent, ()) if c != leaf):
            own = set()   # 同じ親の別のフォルダにも出る固有名詞（物件・地名の並び）は、この事柄だけの名前でない
        code = _leaf_has_code(leaf, [files[m] for m in mem])
        sure = (EVENT_CERTAIN and leaf not in owners and not private and not notice
                and not any(m in covered for m in mem)
                and (code or bool(own) or (0 < EVENT_SURE_DOCS <= docs and not _person(leaf))))
        near = [m for m in linked.get(v, ()) if m not in covered]
        # 個人の置き場の資料は、名前・題名に固有名詞があっても確かな群に寄せない（Codex 第 28 回 中 6 (a)）
        strong = [m for m in near if sure and own and not personal.is_personal_file(files[m].rel_path, None, any(
                  x.facet == "personal" and x.value == "private" for x in desc[m].facets)) and
                  proper_words(" ".join([files[m].name.rsplit(".", 1)[0], files[m].title or ""])) & own]
        strong_s = set(strong)
        weak = [m for m in near if m not in strong_s]
        core = mem + strong
        mev = {fid: ev("event_folder", "weak", f"事柄のフォルダ「{what}」の資料（短い期間に種類の違う資料が集まっています）",
                       source="folder") for fid in mem}
        for fid in near:
            mev[fid] = ev("event_link", "weak", f"事柄のフォルダ「{what}」の資料に近い資料" + ("（名前・題名にフォルダ名の固有名詞があります）" if fid in strong_s else ""),
                          source="filename" if fid in strong_s else "similarity")
        order = sorted(core, key=lambda i: (files[i].depth, files[i].rel_path))
        if sure:
            gev = ev("case", "medium", f"フォルダ「{what}」の {len(core)} 件（短い期間に種類の違う書類が集まった、名前に番号・固有名詞のある事柄のフォルダ）",
                     identifiers=[], case_names=[what])
            gev["reps"] = order[:3]
            gev["project"] = v
            out.append(Group("case", gk, shallow_order(files, core), order[:3], {f: mev[f] for f in core}, gev,
                             extra={"case_name": what, "project": v}))
            if not weak:
                continue
        cand = core + weak
        order = sorted(cand, key=lambda i: (files[i].depth, files[i].rel_path))
        gev = ev("case", "weak", f"フォルダ「{what}」の {len(cand)} 件を 1 つの件とみる候補（番号の裏づけはありません）。確認が要ります",
                 layer="candidate", identifiers=[], case_names=[what])
        gev["reps"] = order[:3]
        gev["project"] = v
        if sure:
            gev["core"] = gk   # 広げる元の確かな件（Codex 第 28 回 中 7）
        out.append(Group("case", CANDIDATE_PREFIX + gk, shallow_order(files, cand), order[:3],
                         {f: mev[f] for f in cand}, gev, extra={"case_name": what, "project": v}, status="candidate"))
    return out
