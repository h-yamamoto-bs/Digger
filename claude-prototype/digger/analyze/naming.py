"""命名（設計 4.4・旧 8.10）。群の名前は「何の資料の集まりか」が分かるように、相手先・文書の種類・話題・期間から作る。

- case：`<番号> <相手先> <話題>`（例「PJ-2031-0042 青嵐運送 倉庫予約システム更新」）。1 つの文書の名前（「要件定義書」）は
  案件全体の名前にしない。相手先も話題も無ければ番号だけ。案件名だけの群は、その案件名。
- template：群内の名前の共通部分が意味のある語ならそれ＋「（同じ様式）」。共通部分が無い・汎用語・項目名・
  相手先の名前だけのときは、群の多数の文書の種類（「議事録（同じ様式）」「見積書 白浜精工（同じ様式）」）、
  それも無ければ多数の話題のタグ。
- series：構成員の名前（版・日付・週・「8月度」を除いた表記）に共通する語（語の単位。1 件にしか無い語「一次案」
  「W37」「井上」は入れない。1 文字だけ残った語も入れない）。区切りが違えば文字の共通部分（番号の途中では切らない）。
  名前が汎用（「data」など）なら、題名・文書の種類・共通の項目名（「社員番号・氏名・所属の表」）・話題から作る。
- 話題・文書の種類は 2 件以上の構成員に共通するものだけ（1 件の本文の語を群の名前にしない）。
- 同じ種類・同じ名前の群が 2 つ以上なら、違いの分かる語（部署・相手先・期間・名前の日付の範囲・フォルダ）を足す。
- dup：代表のファイル名（基盤の scan/dedup.py が付ける）。term：語そのもの。
- 利用者が付けた名前（groups.user_name）が常に優先。自動名が変わっても user_name は上書きしない（pipeline.py）。
- フォルダ名にするときの安全化（設計 6.3・旧 10.6）は整理案の担当が行う。
"""
from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING, Sequence

from . import jatext, textkit
from .common import Group
from .features import FileFeat
from .normalize import GENERIC_WORDS, remove_spans

if TYPE_CHECKING:
    from .describe import FileDesc

_WORD = re.compile(r"[一-鿿㐀-䶿々〆ヶ]{2,}|[゠-ヿ]{3,}|[A-Za-z]{3,}")
_GENERIC_FOLD = {textkit.fold(w) for w in GENERIC_WORDS}


def name_words(f: FileFeat) -> list[str]:
    ni = f.name_info
    src = remove_spans(ni.norm, ni.versions + ni.dates + ni.ids)
    return [w for w in _WORD.findall(src) if w.lower() not in GENERIC_WORDS]


def _majority(values: "Sequence[str | None]", n: int, share: float = 0.34, min_k: int = 2) -> str | None:
    """多数の値。2 件以上の群では min_k 件以上に共通するものだけ（1 件だけの事情を群の名前にしない）。"""
    c = Counter(v for v in values if v)
    if not c:
        return None
    v, k = sorted(c.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[0]
    return v if k >= max(1.0, share * n) and (k >= min_k or n <= 1) else None


_WORDISH = re.compile(r"[一-鿿㐀-䶿々〆ヶぁ-んァ-ヺA-Za-z0-9]")


def _name_tokens(display: str) -> list[str]:
    """名前を区切り（空白・_）で語に分ける。1 文字だけ残った語（「8月度」の「度」）と記号だけの語は除く。"""
    out: list[str] = []
    for t in re.split(r"[\s_]+", clean_display(display)):
        t = _balance(t.strip(" .,-~・"))
        if len(t) >= 2 and _WORDISH.search(t) and t not in out:
            out.append(t)
    return out


def common_words(displays: "Sequence[str]") -> str | None:
    """構成員の名前に共通する語（語の単位。1 件にしか無い語「一次案」「W37」「井上」は入れない）を、最も多い名前の順に並べる。"""
    toks = [_name_tokens(d) for d in displays if d]
    if len(toks) < 2 or any(not t for t in toks):
        return None
    first = Counter(tuple(t) for t in toks).most_common(1)[0][0]
    others = [set(t) for t in toks]
    common = [w for w in first if all(w in o for o in others)]
    if not common:
        return None
    out = " ".join(common)
    return out if not _bad_base(out, None) else None


def _trim_partial(base: str, displays: "Sequence[str]") -> str:
    """文字の最長共通部分が番号・英単語の途中で切れていたら、その切れ端を落とす（「QC工程表_A49」→「QC工程表」）。"""
    alnum = re.compile(r"[A-Za-z0-9]")
    for d in displays:
        i = d.find(base)
        if i < 0 or not base:
            continue
        if alnum.match(base[-1]) and i + len(base) < len(d) and re.match(r"[A-Za-z0-9\-]", d[i + len(base)]):
            base = re.sub(r"[A-Za-z0-9\-]+$", "", base)
            i = d.find(base)
        if base and alnum.match(base[0]) and i > 0 and re.match(r"[A-Za-z0-9\-]", d[i - 1]):
            base = re.sub(r"^[A-Za-z0-9\-]+", "", base)
    return base.strip(" _-~・.()[]【】「」　")


def _topic(g: Group, desc: dict[int, "FileDesc"], exclude: set[str]) -> str | None:
    """構成員の話題のタグのうち、2 件以上（群の 3 分の 1 以上）に共通するもの。1 件の本文の語（「恒久対策立案」）は使わない。"""
    c: Counter[str] = Counter()
    nf: Counter[str] = Counter()
    for i in g.members:
        d = desc.get(i)
        if d is None:
            continue
        for s, kind in d.tags:
            if kind == "topic" and textkit.fold(s) not in exclude:
                c[s] += 2 if d.tag_where.get(s) in ("name", "title", "heading") else 1
                nf[s] += 1
    n = len(g.members)
    c = Counter({s: k for s, k in c.items() if nf[s] >= 2 and nf[s] >= n / 3})
    if not c:
        return None
    return sorted(c.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[0][0]


def _party_label(g: Group, desc: dict[int, "FileDesc"]) -> str | None:
    labels: dict[str, str] = {}
    vals: list[str] = []
    for i in g.members:
        d = desc.get(i)
        if d is not None and d.party:
            vals.append(d.party)
            labels.setdefault(d.party, textkit.party_key(d.party_label or d.party) or d.party)
    p = _majority(vals, len(g.members), min_k=1)
    return labels.get(p) if p else None


def name_case(g: Group, files: dict[int, FileFeat], desc: dict[int, "FileDesc"] | None = None) -> str:
    if g.extra.get("case_name") and not g.extra.get("identifier"):
        return str(g.extra["case_name"])   # 案件名だけの群（設計 4.2・旧 8.5 追補）は、その値を名前にする
    ident = str(g.extra.get("identifier") or g.gkey)
    if desc is None:
        cnt: Counter[str] = Counter()
        for i in g.members:
            cnt.update(set(name_words(files[i])))
        if not cnt:
            return ident
        word = sorted(cnt.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[0][0]
        return f"{ident} {word}"
    party = _party_label(g, desc)
    exclude = {textkit.fold(party)} if party else set()
    # 文書の種類の語は案件の話題にしない（「要件定義書」は 1 文書の名前）
    topic = _topic(g, desc, exclude)
    if topic and textkit.doctype_of(topic):
        topic = None
    if topic and party and (textkit.fold(party) in textkit.fold(topic) or textkit.fold(topic) in textkit.fold(party)):
        topic = None
    from .describe import id_role
    if id_role(ident) not in ("project", "number"):
        # 請求番号・見積番号などは 1 通の文書の番号：話題より文書の種類のほうが分かりやすい
        doctype = _majority([desc[i].doctype if i in desc else None for i in g.members], len(g.members), 0.5)
        if doctype:
            topic = doctype
    case_name = g.extra.get("case_name")
    parts = [ident] + ([party] if party else []) + ([str(case_name)] if case_name else ([topic] if topic else []))
    return " ".join(parts)


def _bad_base(s: str, party: str | None) -> bool:
    k = textkit.fold(s)
    if len(k) < 2 or k in _GENERIC_FOLD or re.fullmatch(r"[a-z0-9]+", k):
        return True
    if textkit.party_key(s) == "" or re.fullmatch(r".{0,4}法人", s.strip()):
        return True   # 法人格だけ（「一般財団法人」「社会福祉法人」）
    from .describe import STOP_TAGS
    if k in STOP_TAGS:
        return True
    if party and (k == textkit.fold(party) or textkit.party_key(s) == party):
        return True
    return bool(textkit.party_key(s) != textkit.strip_honorific(s).replace(" ", "") and len(textkit.party_key(s)) >= 2
                and not textkit.doctype_of(s))


def name_template(g: Group, files: dict[int, FileFeat], desc: dict[int, "FileDesc"]) -> str:
    from .template import longest_common_substring
    displays = [files[i].name_info.display for i in g.members if i in files]
    base = common_words(displays) or ""
    if not base:
        base = _trim_partial(longest_common_substring(displays).strip(" _-~・.()[]【】「」　"), displays)
        base = clean_display(base) if base else ""
    n = len(g.members)
    doctype = _majority([desc[i].doctype if i in desc else None for i in g.members], n, 0.5)
    party = _party_label(g, desc)
    if base and not _bad_base(base, party):
        if doctype and not textkit.doctype_of(base) and len(base) <= 4:
            return f"{base} {doctype}（同じ様式）"
        return f"{base}（同じ様式）"
    if doctype:
        return f"{doctype} {party}（同じ様式）" if party and doctype != "メール" else f"{doctype}（同じ様式）"
    topic = _topic(g, desc, {textkit.fold(party)} if party else set())
    if topic:
        return f"{topic}（同じ様式）"
    titles = [files[i].title for i in g.members if i in files and files[i].title]
    t = _majority([clean_display(x.strip()[:30]) for x in titles if x], n, 0.5)
    if t and not _bad_base(t, party):
        return f"{t}（同じ様式）"
    # 最後の手段：共通の項目名を 3 つまで（「日付・品目・金額の表（同じ様式）」）
    labs = _labels_name(g, files)
    if labs:
        return f"{labs}（同じ様式）"
    return "同じ様式の資料"


def _labels_name(g: Group, files: dict[int, FileFeat]) -> str | None:
    """構成員すべてに共通する項目名を 3 つまで並べた名前（「社員番号・氏名・所属の表」）。"""
    from .template import is_field_label
    common: Counter[str] = Counter()
    disp: dict[str, str] = {}
    for i in g.members:
        f = files.get(i)
        if f is None:
            continue
        for k, v in f.label_display.items():
            if is_field_label(v) and not re.search(r"[A-Za-z]{4,}|[()（）【】\[\]]", v) and k not in _GENERIC_FOLD:
                common[k] += 1
                disp.setdefault(k, v)
    labs = [disp[k] for k, c in common.most_common() if c == len(g.members)][:3]
    return f"{'・'.join(labs)}の表" if labs else None


_EDGE_WORDS = ("時点", "第", "分", "版", "様式", "用", "の", "・", "様", "につ", "に", "及び", "等")
_PERIODISH = re.compile(r"[（(]\s*(?:[0-9一二三四五六七八九十]+月分?|[上下]期|版|時点|第?[0-9]*回?|最新|修正|案)?\s*[)）]")
# 名前の補足の括弧（様式番号・別紙・記入例・その2 など）
_NOTE_BRACKET = re.compile(r"[（(【\[][^（()）【】\[\]]*(?:様式|別紙|別記|別表|記入例|その\s*[0-9一二三]|参考|資料|第\s*[0-9]+\s*号|"
                           r"閣議決定|案|概要|抜粋|本文|写し|控え|PDF|pdf|Word|Excel)[^（()）【】\[\]]*[)）】\]]")
_LEAD_NUM = re.compile(r"^(?:[【\[(（]\s*(?:別記|別紙|別表|参考資料|参考|資料|様式)?\s*[-‐－]?\s*[0-9０-９一二三四五六七八九十]*"
                       r"\s*[】\])）]\s*|(?:別記|別紙|別表|参考資料|参考|資料|様式)?\s*[-‐－]?\s*[0-9０-９]+(?:[-‐－.．][0-9]+)*"
                       r"\s*[.．、:：)）]?\s+|(?:別記|別紙|別表|参考資料|参考|資料|様式)?\s*[-‐－]?\s*[0-9０-９]+(?:[-‐－.．][0-9]+)*"
                       r"\s*[.．、:：)）]|(?:別記|別紙|別表|参考資料|参考|資料)\s+)")
_OPEN = "（(【[「『"
_CLOSE = "）)】]」』"


def _balance(t: str) -> str:
    """対になっていない括弧を除く（「(単位・区分」「共通】」）。"""
    stack: list[int] = []
    drop: set[int] = set()
    for i, c in enumerate(t):
        if c in _OPEN:
            stack.append(i)
        elif c in _CLOSE:
            if stack and _OPEN.index(t[stack[-1]]) == _CLOSE.index(c):
                stack.pop()
            else:
                drop.add(i)
    drop.update(stack)
    if stack and stack[0] > 0:   # 閉じていない括弧から後ろは切れ端
        t = t[:stack[0]]
        drop = {i for i in drop if i < stack[0]}
    return "".join(c for i, c in enumerate(t) if i not in drop)


def clean_display(s: str, max_len: int = 32) -> str:
    """名前の切れ端を整える：先頭の番号（「1.」「資料 -3」「別表2)」）、補足の括弧（「(記入例)」「(別紙)」）、
    期間だけの括弧（「(八月分)」）、対になっていない括弧、端の「時点」「第」など。長すぎる名前は区切りで切る。"""
    t = s or ""
    for _ in range(3):
        t2 = _NOTE_BRACKET.sub(" ", _PERIODISH.sub(" ", t))
        if t2 == t:
            break
        t = t2
    t = _LEAD_NUM.sub("", t.strip())
    t = _balance(t.split("※")[0] if t.find("※") > 1 else t)
    t = _LEAD_NUM.sub("", t.strip())
    t = re.sub(r"\s*その\s*[0-9０-９一二三]+$", "", t)
    t = re.sub(r"\s+", " ", t).strip(" _-~・.　-‐、,")
    changed = True
    while changed and t:
        changed = False
        for w in _EDGE_WORDS:
            if t.endswith(w) and len(t) > len(w) + 1:
                t = t[:-len(w)].rstrip(" _-~・.　")
                changed = True
            if t.startswith(w) and len(t) > len(w) + 1 and w not in ("の", "様", "に", "につ", "及び", "等"):
                t = t[len(w):].lstrip(" _-~・.　")
                changed = True
    if len(t) > max_len:
        cut = max((t.rfind(c, 0, max_len) for c in " 、・,"), default=-1)
        t = (t[:cut] if cut >= 8 else _cut_at_word(t, max_len)).rstrip(" 、・,") + "…"
    return t or s


def _cut_at_word(t: str, max_len: int) -> str:
    """語の切れ目で max_len 文字以内に切る（語の途中で切らない。「…からの機」にしない）。後ろに残る助詞は落とす。"""
    out = ""
    for tok in jatext.tokens(t):
        if len(out) + len(tok.surface) > max_len:
            break
        out += tok.surface
    if not out:   # 最初の語だけで長すぎる：その語は切らずに出す
        first = jatext.tokens(t)
        return first[0].surface if first else t[:max_len]
    out = re.sub(r"[ぁ-ゖ]+$", "", out) or out   # 「〜からの」「〜を」で終わらせない
    return out


def name_series(g: Group, files: dict[int, FileFeat], desc: dict[int, "FileDesc"]) -> str:
    """版違いの名前：構成員の名前（版・日付を除いたもの）に共通する語。名前が汎用（data (22)）なら題名・文書の種類・
    共通の項目名・話題から。"""
    displays = [files[i].name_info.display for i in g.members if i in files and not files[i].name_info.generic]
    cur = clean_display(g.auto_name)
    if len(displays) >= 2 and len({textkit.fold(clean_display(d)) for d in displays}) > 1:
        cw = common_words(displays)
        if not cw:
            # 区切りの違う名前（「DX表彰エントリー申請書（開発部）」と「DX表彰_エントリー申請書_営業部」）は文字の共通部分
            from .template import longest_common_substring
            compact = [re.sub(r"[\s_]+", "", d) for d in displays]
            lcs = _trim_partial(longest_common_substring(compact), compact)
            cw = clean_display(lcs) if len(lcs) >= 4 and not _bad_base(lcs, None) else None
        if cw:
            cur = cw
    else:
        toks = _name_tokens(cur)
        if toks:
            cur = " ".join(toks)
    k = textkit.fold(cur)
    if k and k not in _GENERIC_FOLD and not re.fullmatch(r"[a-z0-9]+", k) and len(k) >= 2:
        return cur
    titles = [files[i].title for i in g.members if i in files and files[i].title]
    t = _majority([s.strip()[:40] for s in titles if s and textkit.fold(s) not in _GENERIC_FOLD], len(g.members), 0.5)
    if t:
        return t
    n = len(g.members)
    doctype = _majority([desc[i].doctype if i in desc else None for i in g.members], n, 0.5)
    if doctype:
        return doctype
    labs = _labels_name(g, files)
    if labs:
        return labs
    topic = _topic(g, desc, set())
    return topic or cur


def _period_range(g: Group, desc: dict[int, "FileDesc"]) -> str | None:
    vals: list[tuple[str, str]] = []
    for i in g.members:
        d = desc.get(i)
        x = next((x for x in d.facets if x.facet == "period" and x.source != "mtime"), None) if d else None
        if x is not None:
            vals.append((x.value, x.label))
    if not vals:
        return None
    vals.sort()
    lo, hi = vals[0][1], vals[-1][1]
    return lo if lo == hi else f"{lo}〜{hi}"


def _distinguish(same: list[Group], files: dict[int, FileFeat], desc: dict[int, "FileDesc"]) -> None:
    """同じ名前の群が 2 つ以上あるとき、違いの分かる語（部署・相手先・期間・フォルダ）を名前に足す。"""
    def dept(g: Group) -> str | None:
        return _majority([next((x.label for x in desc[i].facets if x.facet == "dept"), None) if i in desc else None
                          for i in g.members], len(g.members), 0.5)

    def folder(g: Group) -> str | None:
        return _majority([files[i].rel_path.rsplit("/", 2)[-2] if i in files and "/" in files[i].rel_path else None
                          for i in g.members], len(g.members), 0.5)

    def name_dates(g: Group) -> str | None:
        """名前の日付の範囲。月の分かるものは「6月〜8月」、週は「W37〜W40」。"""
        ms: list[int] = []
        ws: list[int] = []
        for i in g.members:
            for d in (files[i].name_info.dates if i in files else []):
                m = re.search(r"-(\d{2})(?:-\d{2})?$", str(d.value))
                w = re.search(r"W(\d{2})$", str(d.value))
                if w:
                    ws.append(int(w.group(1)))
                elif m:
                    ms.append(int(m.group(1)))
        if ms and not ws:
            return f"{min(ms)}月" if min(ms) == max(ms) else f"{min(ms)}月〜{max(ms)}月"
        if ws and not ms:
            return f"W{min(ws)}" if min(ws) == max(ws) else f"W{min(ws)}〜W{max(ws)}"
        return None

    for how in (dept, lambda g: _party_label(g, desc), lambda g: _period_range(g, desc), name_dates, folder):
        vals = [how(g) for g in same]
        if all(vals) and len(set(vals)) == len(vals):
            for g, v in zip(same, vals):
                g.auto_name = f"{g.auto_name}（{v}）"
            return


def apply(groups: list[Group], files: dict[int, FileFeat], desc: dict[int, "FileDesc"] | None = None) -> None:
    for g in groups:
        if g.kind == "case":
            g.auto_name = name_case(g, files, desc)
        elif desc is not None and g.kind == "template":
            g.auto_name = name_template(g, files, desc)
        elif desc is not None and g.kind in ("series", "record"):
            g.auto_name = name_series(g, files, desc)   # 定期の記録も同じ名前の付け方（版・日付を除いた名前）
    if desc is None:
        return
    by_name: dict[tuple[str, str, str], list[Group]] = {}
    for g in groups:
        if g.kind in ("case", "series", "template", "record"):
            by_name.setdefault((g.kind, g.status, textkit.fold(g.auto_name)), []).append(g)
    for same in by_name.values():
        if len(same) >= 2:
            _distinguish(same, files, desc)
