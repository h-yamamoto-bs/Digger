"""日付・通番・版・末尾の補足が異なる資料を、完全に共通する題名から見つける。

一時保存先や、書式中の見出しの語だけで別の業務が同じ場所に置かれるのを防ぐ。
"""
from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import TYPE_CHECKING, Iterable

from . import normalize, textkit

if TYPE_CHECKING:
    from .features import FileFeat
    from .common import Group
    from .orgtopics import Result

_TAIL = re.compile(r"(?:(?:^|[ _-])(?:v(?:er)?\.?|rev\.?|r)\s*\d+(?:\.\d+)*|\(\d+\))$", re.I)
_COPY = re.compile(r"^(?:コピー\s*~\s*|copy\s+of\s+)|(?:-\s*(?:コピー|copy)|のコピー)(?:\s*\(\d+\))?$", re.I)
_SERIAL = re.compile(r"(?:[_\s]+|(?<=\)))\d{3,10}$")
_PAREN = re.compile(r"\([^()]{0,24}\)$")
_GENERIC = re.compile(
    r"(?:スキャン|画像|写真|ファイル|ダウンロード|バックアップ|データ|画面キャプチャ|スクリーンショット|"
    r"新規(?:文書|作成)|無題|テンプレート|サンプル|ひな形|フォーマット|メール添付|送付資料|提出資料|"
    r"screenshot|scanned|untitled|template|attachment|document|backup|image|scan|copy)", re.I)
_CHARS = " -_~.・,、"


def _stem(info: normalize.NameInfo, strip_dates: bool = False) -> str:
    # 「…の改定案」等は題名の一部。単独の「_改定案」のような版の目印だけを取り除く。
    spans = [s for s in info.versions if s.sub not in ("ja", "word", "final")
             or not s.start or info.norm[s.start-1] in _CHARS or s.text.startswith(("(", "["))]
    if strip_dates:
        spans.extend(info.dates)
    stem = normalize.remove_spans(info.norm, spans).strip(_CHARS)
    # コピーをさらに複製した名前には、末尾や先頭の印が複数残る。回数を数える時も同じ形にする。
    while True:
        clean = _TAIL.sub("", _COPY.sub("", stem)).strip(_CHARS)
        if clean == stem:
            return clean
        stem = clean


def title_of(info: normalize.NameInfo, *, keep_qualifier: bool = False) -> str | None:
    if info.generic or info.ids or len(info.norm) > 180:
        return None
    # 先に年月日だけを取り、通番と括弧の前の語を残す。「A案」だけでまとめない。
    raw = _stem(info, strip_dates=True)
    raw = _SERIAL.sub("", raw).strip(_CHARS)
    if not keep_qualifier:
        raw = _PAREN.sub("", raw).strip(_CHARS)
    label = re.sub(r"[\s_]+", " ", raw)
    if label.startswith("の") or label.endswith(("の", "時点")) or label.count("(") != label.count(")"):
        return None
    # 「データ_001」等の汎用名と「データ保護方針」のように業務名の一部になったものを分ける。
    prefix = _GENERIC.match(label)
    if prefix and not re.match(r"[一-鿿]{2}[一-鿿ぁ-んァ-ヺー]{2}", label[prefix.end():]):
        return None
    key = textkit.fold(label)
    if (len(label) > 48 or len(key) < 5 or sum(c.isalpha() for c in key) < 4 or normalize.is_generic(key, False)
            or re.search(r"(?:\d{4,}|(?:^|\s)[a-zA-Z]+[-.]\d+)", label)):
        return None
    return label


def by_title(files: dict[int, FileFeat]) -> dict[str, list[int]]:
    """3 件以上の独立した回が必要。同じファイルのコピー・版・出力形式の違いは 1 回と数える。"""
    candidates: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for fid, f in files.items():
        title = title_of(f.name_info)
        if title:
            candidates[title.casefold()].append((fid, title))
    out = {}
    for rows in candidates.values():
        if len(rows) < 3:
            continue
        mem = [i for i, _ in rows]
        if len({files[i].sha256 for i in mem if files[i].sha256}) < 3:
            continue
        if len({textkit.fold(_stem(files[i].name_info)) for i in mem}) < 3:
            continue
        out[Counter(t for _, t in rows).most_common(1)[0][0]] = mem
    return out


def _shared_forms(series: dict[str, list[int]], result: Result) -> dict[str, list[int]]:
    """部署名と重なる帳票名の後ろだけが違う小さな系列。相手先ごとの小分けを増やさない。"""
    common: dict[tuple[str, str], list[str]] = defaultdict(list)
    for title, members in series.items():
        head, _, rest = title.partition(" ")
        if not rest or len(head) < 4:
            continue
        roots = {result.top[i] for i in members}
        if len(roots) != 1:
            continue
        root = next(iter(roots))
        folder = textkit.fold(result.top_name.get(root, ""))
        if any(folder.endswith(head[:n]) for n in range(2, len(head) + 1)):
            common[root, head].append(title)
    out = dict(series)
    for (_root, head), titles in common.items():
        if len(titles) >= 2 and head not in out and sum(len(series[title]) for title in titles) <= 15:
            out[head] = [i for title in titles for i in out.pop(title)]
    return out


def align(files: dict[int, FileFeat], result: Result, groups: Iterable[Group],
          functions: dict[int, str]) -> None:
    """反復する題名を具体的な主題名に使う。組織の既存の分類、案件、版・記録の境界を尊重する。"""
    from .orgtopics import _new_top_key

    series = by_title({fid: files[fid] for fid in result.top})
    if not series:
        return
    family = {i: label for label, mem in series.items() for i in mem}
    fixed = set()
    for g in groups:
        if g.kind not in ("series", "case", "record") or g.status == "candidate":
            continue
        if g.kind == "case" or len({family.get(i) for i in g.members}) > 1:
            fixed.update(g.members)
    names = {v: k for k, v in result.top_name.items()}
    joined = _shared_forms(series, result) if not result.content_only else series
    for label, members in joined.items():
        ids = [i for i in members if i not in fixed and not result.top[i].startswith("grp:party:")]
        if len(ids) < 3:
            continue
        top, support = Counter(result.top[i] for i in ids).most_common(1)[0]
        # すでに主題が一致している場合は、より大きな案件や既存の業務の一部である可能性がある。
        # 例：旅費精算に必要な出張報告だけを、領収書から切り離さない。
        if support == len(ids):
            if textkit.fold(result.top_name.get(top, "")) == textkit.fold(label):
                continue
            if label in series and result.sub.get(ids[0]) and len({result.sub.get(i) for i in ids}) == 1:
                continue
        confidence = .78
        if result.content_only:
            # 元の配置に業務との相関がない場合は、題名を共有する書類の分野で多数決。
            # 票が割れたときは推測で確定せず、要確認のままにする。
            votes = Counter(functions[i] for i in ids if functions.get(i))
            match = votes.most_common(1)
            if match and 3 * match[0][1] >= 2 * len(ids):
                name = match[0][0]
            else:
                confidence = .45
                name = "分野を要確認"
            if name not in names:
                names[name] = _new_top_key(result, name)
                result.top_name[names[name]] = name
            top = names[name]
        else:
            # 意味のある既存の部署分けは変えない。部署をまたぐ名前には新しい主題を作らない。
            if support < len(ids):
                continue
        for i in ids:
            if result.content_only:
                result.top[i] = top
                result.top_conf[i] = confidence
                result.top_src[i] = "cluster"
            result.sub[i] = label
            result.sub_conf[i] = .9
            result.sub_src[i] = "recurring"
