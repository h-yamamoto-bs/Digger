"""特徴の計算（設計 4 章・4.2・旧 8.2・8.6・8.7・8.8）と features 表への保存。

入力は台帳だけ（files・extracts）。原本は読まない。本文は 2 回だけ順に読む（1 回目：識別子・骨組み・行の頻度、
2 回目：定型の行を除いた shingle のスケッチ）。全ファイルの shingle 集合を同時には持たない。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from array import array
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Sequence

from ..ledger import current_generation, dumps, loads
from . import identifiers, normalize, similarity

# 本文が信用できない警告（設計 3.3・旧 7.4）。付いたファイルは本文を使う判定から外し、名前だけで扱う。
BAD_WARNINGS = {"mojibake", "fragments_only", "image_only", "encoding_guess"}
_FORM_TITLE = re.compile(r"[一-龥ぁ-んァ-ヶー]{1,24}(?:書|票|届|台帳|明細|報告|日報|月報|名簿|一覧)")

FAMILY = {
    "doc": "doc", "docx": "doc", "docm": "doc", "dot": "doc", "dotx": "doc", "dotm": "doc", "rtf": "doc", "odt": "doc",
    "txt": "doc", "md": "doc",
    "xls": "sheet", "xlsx": "sheet", "xlsm": "sheet", "xlsb": "sheet", "xlt": "sheet", "xltx": "sheet",
    "xltm": "sheet", "ods": "sheet", "csv": "sheet", "tsv": "sheet",
    "ppt": "slide", "pptx": "slide", "pptm": "slide", "pps": "slide", "ppsx": "slide", "pot": "slide",
    "potx": "slide", "odp": "slide",
    "pdf": "pdf",
    "eml": "mail", "msg": "mail",
}
FAMILY_LABEL = {"doc": "文書", "sheet": "表", "slide": "資料", "pdf": "PDF", "mail": "メール"}

# body_head：本文の冒頭で項目名（番号・No・コード・型番など）の直後にある番号。body_text：本文の地の文や表の中に
# だけ出る番号（設計 4.1・旧 8.11：候補にしか使わない）
ID_SOURCES = ("filename", "path", "title", "body_head", "body_text")


def family_of(ext: str) -> str:
    e = (ext or "").lower().lstrip(".")
    return FAMILY.get(e, e or "none")


def families_compatible(fa: str, fb: str, pdf_with_sheet: bool) -> bool:
    """拡張子の系統（設計 4.2・旧 8.4）：同じ系統か、片方が PDF で他方が文書・資料（設定により表も）。"""
    if fa == fb:
        return True
    if "pdf" in (fa, fb):
        other = fb if fa == "pdf" else fa
        return other in ("doc", "slide") or (pdf_with_sheet and other == "sheet")
    return False


@dataclass(slots=True)
class IdOcc:
    key: str
    display: str
    sources: set[str] = field(default_factory=set)
    label: str = ""          # 案件名のとき、その項目名（「工事名」など）


@dataclass(slots=True)
class FileFeat:
    id: int
    rel_path: str
    name: str
    ext: str
    size: int
    mtime_ns: int
    file_key: str
    sha256: str | None
    x_status: str | None
    title: str | None
    warnings: list[str]
    name_info: normalize.NameInfo
    family: str
    ids: dict[str, IdOcc] = field(default_factory=dict)
    case_names: dict[str, IdOcc] = field(default_factory=dict)   # 設計 4.2・旧 8.5 追補：項目名つきの案件名（キーは正規化した値）
    listing: bool = False
    labels: frozenset[str] = frozenset()
    label_display: dict[str, str] = field(default_factory=dict)
    body_len: int = 0
    n_shingles: int = 0
    sketch: Sequence[int] = field(default_factory=list)
    term_words: list[str] = field(default_factory=list)
    term: str | None = None
    head_line: str = ""                                          # 本文の最初の行（設計 4.1・旧 8.11：定期の記録の題の比較）
    head_hashes: dict[str, str] = field(default_factory=dict)   # 先頭 n バイトのハッシュ（設計 4.1・旧 8.11：途中で切れた写し）
    slide_titles: list[str] = field(default_factory=list)       # 発表資料のスライドの題の並び（設計 4.1・旧 8.11）
    # 値は含めず、表の列見出しか、上から順に記入する項目名だけを持つ。
    form_axis: str = ""
    form_fields: tuple[str, ...] = ()

    def layout_eligible(self, minimum: int) -> bool:
        """単語の集合だけでは足りない 3 項目も、三つとも明示的な記入欄なら比較する。"""
        return self.text_ok and (len(self.labels) >= minimum or
                                 (minimum == 4 and len(self.labels) == len(self.form_fields) == 3))

    def same_layout(self, other: FileFeat) -> bool:
        """行と列の向き、欄の順が一致する。シート名や題の上の宛名 1 行の違いは許す。"""
        if not self.form_fields or self.form_fields != other.form_fields or self.form_axis != other.form_axis:
            return False
        if self.labels == other.labels:
            return True
        if (len(set(self.form_fields)) < 4 or len(self.labels - other.labels) > 1
                or len(other.labels - self.labels) > 1):
            return False
        first = self.labels.difference(self.form_fields)
        second = other.labels.difference(other.form_fields)
        titles = {s for s in first if _FORM_TITLE.fullmatch(s)}
        if titles != {s for s in second if _FORM_TITLE.fullmatch(s)}:
            return False
        if self.family == other.family == "sheet":
            return len(first) <= 1 and len(second) <= 1
        return bool(titles)

    @property
    def text_ok(self) -> bool:
        """本文を読めた（警告なし）か。"""
        return self.x_status == "ok" and not (set(self.warnings) & BAD_WARNINGS)

    @property
    def bad_warnings(self) -> list[str]:
        return sorted(set(self.warnings) & BAD_WARNINGS)

    @property
    def parent(self) -> str:
        return self.rel_path.rsplit("/", 1)[0] if "/" in self.rel_path else ""

    @property
    def depth(self) -> int:
        return self.rel_path.count("/")

    def id_keys(self, include_path: bool = True) -> set[str]:
        return {k for k, o in self.ids.items() if include_path or (o.sources - {"path"})}


@dataclass
class Rules:
    """台帳の rules（設計 9.1・旧 9.2）を分析で使う形にしたもの。"""
    id_rules: identifiers.IdRules
    generic_names: list[str]
    term_stoplist: set[str]
    raw: dict[str, Any]

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> "Rules":
        raw: dict[str, Any] = {}
        for k, v in conn.execute("SELECT key, value_json FROM rules"):
            raw[k] = loads(v)

        def lst(key: str) -> list[str]:
            v = raw.get(key)
            return [str(x) for x in v] if isinstance(v, list) else []
        return cls(id_rules=identifiers.IdRules.from_rules(lst("identifier_exclude"), lst("identifier_patterns")),
                   generic_names=lst("generic_names"),
                   term_stoplist={normalize.nfkc(x).lower() for x in lst("term_stoplist")}, raw=raw)

    def digest(self, settings: dict[str, Any]) -> str:
        s = {k: v for k, v in settings.items() if not k.startswith("_")}
        # 旧版の分析には同順位の検査と記入欄の順番がない。選択する前に一度だけ再分析を促す。
        payload = json.dumps({"rules": self.raw, "settings": s, "grouping_version": 2},
                             ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ 読み込み
def current_files(conn: sqlite3.Connection) -> list[tuple[int, str, int]]:
    """今回の走査で見つかったファイル（ノイズを含む）の (id, rel_path, size)。業務の資料でないものの判定に使う。"""
    gen = current_generation(conn)
    return [(int(r[0]), str(r[1]), int(r[2] or 0)) for r in conn.execute(
        "SELECT id, rel_path, size FROM files WHERE seen_gen = ?", (gen,))]


def load_files(conn: sqlite3.Connection, rules: Rules, exclude: set[int] | None = None) -> dict[int, FileFeat]:
    """判定の対象：今回の走査で見つかった、ノイズでない、0 バイトでないファイル（設計 4 章・旧 8.1）。exclude は除くファイル
    （開発用など、業務の資料でないもの）。"""
    gen = current_generation(conn)
    out: dict[int, FileFeat] = {}
    exclude = exclude or set()
    for r in conn.execute(
            """SELECT f.id, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.file_key, f.sha256, f.state,
                      e.status AS x_status, e.title AS x_title, e.warnings_json AS x_warn
               FROM files f LEFT JOIN extracts e ON e.file_id = f.id
               WHERE f.seen_gen = ? AND f.noise IS NULL AND COALESCE(f.size, 0) > 0
                 AND COALESCE(f.reason, '') != 'zero_byte'
               ORDER BY f.id""", (gen,)):
        if r["id"] in exclude:
            continue
        ni = normalize.parse_name(r["name"], r["ext"], rules.generic_names, rules.id_rules)
        x_status = r["x_status"] if r["state"] not in ("failed", "skipped") else None
        f = FileFeat(id=r["id"], rel_path=r["rel_path"], name=r["name"], ext=(r["ext"] or "").lower().lstrip("."),
                     size=r["size"] or 0, mtime_ns=r["mtime_ns"] or 0, file_key=r["file_key"] or f"id:{r['id']}",
                     sha256=r["sha256"], x_status=x_status, title=r["x_title"] if x_status else None,
                     warnings=[str(w) for w in (loads(r["x_warn"], []) or [])], name_info=ni,
                     family=family_of(r["ext"]))
        for sp in ni.ids:
            _add_id(f, sp.text, str(sp.value), "filename")
        own_shapes = {identifiers.id_shape(str(sp.value)) for sp in ni.ids}
        for comp in r["rel_path"].split("/")[:-1]:
            for h in identifiers.find(normalize.nfkc(comp), rules.id_rules):
                if identifiers.id_shape(h.key) in own_shapes and h.key not in f.ids:
                    continue   # 設計 4.1・旧 8.11：自分の名前に同じ形の別の番号を持つファイルには、フォルダの番号を効かせない
                _add_id(f, h.display, h.key, "path")
        out[f.id] = f
    for fid, hh in conn.execute(
            "SELECT file_id, json_extract(meta_json, '$.head_hashes') FROM extracts WHERE meta_json LIKE '%head_hashes%'"):
        f2 = out.get(fid)
        if f2 is not None and hh:
            f2.head_hashes = {str(k): str(v) for k, v in (loads(hh, {}) or {}).items()}
    return out


def _add_id(f: FileFeat, display: str, key: str, source: str) -> None:
    occ = f.ids.get(key)
    if occ is None:
        occ = f.ids[key] = IdOcc(key=key, display=display)
    occ.sources.add(source)


# 設計 4.2・旧 8.5 追補：本文に同じ形の識別子が 2 種類以上あっても使ってよい、項目名の直後の識別子
_CASE_ID_LABEL = re.compile(r"(?:案件|工事|プロジェクト|業務|受付)\s*(?:番号|No\.?|NO\.?|№|コード|ID)\s*[:：#]?\s*$")
# 設計 4.2・旧 8.5 追補：項目名つきの案件名。行頭かセルの頭にある項目名と、その後ろ（「：」か隣のセル）の値
_CASE_NAME = re.compile(r"(?:^|(?<=[\t\n]))[ 　]*[【\[]?(件名|案件名|工事件名|工事名|プロジェクト名|業務名|現場名)[】\]]?"
                        r"[ 　]*(?:[:：][ 　]*|\t+)([^\t\n]{2,80})", re.M)
_PAREN_PART = re.compile(r"[（(【\[「『][^）)】\]」』]*[）)】\]」』]")
_REPLY_PREFIX = re.compile(r"^(?:(?:re|fw|fwd)\s*[:：]\s*)+", re.I)


def case_name_key(value: str) -> tuple[str, str] | None:
    """案件名の値を比較用のキーと表示に。NFKC、括弧書き・空白の除去。4 文字未満・数字だけは使わない。"""
    v = _REPLY_PREFIX.sub("", normalize.nfkc(value).strip())
    disp = _PAREN_PART.sub("", v).strip(" 　:：")
    key = re.sub(r"[\s　・,、。.]", "", disp).lower()
    if len(key) < 4 or key.isdigit() or key in normalize.GENERIC_WORDS:
        return None
    return key, disp


# 設計 4.1・旧 8.11：まとまりにしてよい本文の番号は、項目名の直後（同じ行の「：」の後か、隣のセル）にあるもの
_ID_LABEL = re.compile(r"(?:番号|No\.?|NO\.?|№|コード|型番|品番|型式|機番|製番|製造番号|設備|案件|工事|管理|ID|伝票|注文|"
                       r"受付|見積|契約|受注|発注|物件|品目|部品)[^\n\t]{0,6}?[ 　]*[:：#]?[ 　]*\t?[ 　]*$",
                       re.IGNORECASE)


def _labeled(head_text: str, h: identifiers.Hit) -> bool:
    before = head_text[max(0, h.start - 20):h.start]
    before = before.rsplit("\n", 1)[-1]
    return bool(_ID_LABEL.search(before)) or bool(re.search(r"(?:番号|No\.?|№)\s*$", before))


def _body_ids(f: FileFeat, head_text: str, rules: Rules) -> list[tuple[identifiers.Hit, bool]]:
    """本文の冒頭の識別子と、項目名の直後か（設計 4.1・旧 8.11）。名前にもパスにも識別子が無く、同じ形の識別子が 2 種類以上ある
    ファイルはどの案件のものか決められないので、項目名（案件番号・工事番号など）の直後の 1 つだけを使う（設計 4.2・旧 8.5 追補）。"""
    hits = [h for h in identifiers.find(head_text, rules.id_rules) if not identifiers.is_short(h.key)]
    out = [(h, _labeled(head_text, h)) for h in hits]
    if any(o.sources & {"filename", "path"} for o in f.ids.values()):
        return out
    shapes: dict[str, set[str]] = {}
    for h in hits:
        shapes.setdefault(identifiers.id_shape(h.key), set()).add(h.key)
    if max((len(v) for v in shapes.values()), default=0) < 2:
        return out
    labeled = [(h, True) for h in hits if _CASE_ID_LABEL.search(head_text[max(0, h.start - 16):h.start])]
    return labeled[:1]


# 番号の付け替えの対応表（第 23 回）：一覧の表の行に、形の違う 2 つの番号だけが並ぶもの（「B-12 → MS012」）。
# 1 対 1 の行だけを使い、名前・パスに多く出るほうの番号に寄せる（旧番号の資料を新番号の件に入れる）
ALIAS_MAX_ROWS = 2000
_LEAD = re.compile(r"[A-Za-z]*")


def _lead(key: str) -> str:
    m = _LEAD.match(key)
    return m.group(0) if m else ""


def _alias_rows(text: str, rules: "Rules", out: Counter[tuple[str, str]]) -> None:
    for line in text.split("\n", ALIAS_MAX_ROWS)[:ALIAS_MAX_ROWS]:
        hits = identifiers.find(line, rules.id_rules)
        if len(hits) != 2:
            continue
        a, b = hits
        if _lead(a.key) == _lead(b.key):
            continue   # 同じ頭の英字（同じ種類の番号の範囲・一覧の 2 列）は付け替えでない
        out[(a.display, b.display)] += 1


def _apply_aliases(files: dict[int, FileFeat], rows: Counter[tuple[str, str]]) -> int:
    """対応表の行（2 つの番号）を、名前・パスに出る番号に寄せる。どちらの番号も 1 つの行にだけ出るものだけ。"""
    seen: Counter[str] = Counter()
    for a, b in rows:
        seen[a] += 1
        seen[b] += 1
    pairs = [(a, b) for a, b in rows if seen[a] == 1 and seen[b] == 1]
    if not pairs:
        return 0
    codes = {c for p in pairs for c in p}
    freq: Counter[str] = Counter()
    for f in files.values():
        for occ in f.ids.values():
            if not occ.sources & {"filename", "path"}:
                continue
            for c in codes:
                if occ.display == c or occ.display.startswith(c + "-"):
                    freq[c] += 1
    amap: dict[str, str] = {}
    for a, b in pairs:
        if freq[a] == freq[b] or min(freq[a], freq[b]) == 0:
            continue   # どちらが今の番号か決められない・旧番号の資料が無い
        old, new = (a, b) if freq[a] < freq[b] else (b, a)
        amap[old] = new
    n = 0
    for f in files.values():
        for k, occ in list(f.ids.items()):
            for old, new in amap.items():
                if occ.display == old or occ.display.startswith(old + "-"):
                    disp = new + occ.display[len(old):]
                    nk = identifiers.id_key(disp)
                    del f.ids[k]
                    tgt = f.ids.get(nk)
                    if tgt is None:
                        tgt = f.ids[nk] = IdOcc(key=nk, display=disp, label=occ.label)
                    tgt.sources |= occ.sources
                    n += 1
                    break
    return n


# 第 23 回：名前で「番号_枝番」（MS007_203）と書いた番号を、同じ頭の番号に「番号-枝番」の形（MS007-203）がある
# ときだけ、枝番つきの番号に寄せる（物件の番号＋部屋の番号の書き方の揺れ）
_SUBNUM = re.compile(r"^[_\s]+(\d{2,4})(?!\d)")


def _join_subnums(files: dict[int, FileFeat]) -> int:
    fam: set[tuple[str, int]] = set()   # (頭の英字, 枝番の桁) の「番号-枝番」がある
    for f in files.values():
        for occ in f.ids.values():
            m = re.fullmatch(r"([A-Za-z]+)\d+-(\d+)", occ.display)
            if m and occ.sources & {"filename", "path"}:
                fam.add((m.group(1), len(m.group(2))))
    if not fam:
        return 0
    n = 0
    for f in files.values():
        stem = normalize.nfkc(f.name)
        for k, occ in list(f.ids.items()):
            m = re.fullmatch(r"([A-Za-z]+)\d+", occ.display)
            if not m or "filename" not in occ.sources:
                continue
            pos = stem.find(occ.display)
            s = _SUBNUM.match(stem[pos + len(occ.display):]) if pos >= 0 else None
            if s is None or (m.group(1), len(s.group(1))) not in fam:
                continue
            disp = f"{occ.display}-{s.group(1)}"
            nk = identifiers.id_key(disp)
            del f.ids[k]
            tgt = f.ids.get(nk)
            if tgt is None:
                tgt = f.ids[nk] = IdOcc(key=nk, display=disp, label=occ.label)
            tgt.sources |= occ.sources
            n += 1
    return n


def _add_case_names(f: FileFeat, text: str, source: str) -> None:
    for m in _CASE_NAME.finditer(text):
        kd = case_name_key(m.group(2))
        if kd is None:
            continue
        occ = f.case_names.get(kd[0])
        if occ is None:
            occ = f.case_names[kd[0]] = IdOcc(key=kd[0], display=kd[1], label=m.group(1))
        occ.sources.add(source)


def iter_texts(conn: sqlite3.Connection, ids: set[int]) -> Iterator[tuple[int, str]]:
    """本文を 1 件ずつ（ファイル id 順）。対象外のファイルは飛ばす。"""
    for fid, text in conn.execute("SELECT file_id, text FROM extracts WHERE status='ok' ORDER BY file_id"):
        if fid in ids and text:
            yield fid, text


def iter_heads(conn: sqlite3.Connection, ids: set[int], max_chars: int) -> Iterator[tuple[int, str]]:
    """本文の頭（max_chars 文字まで。台帳の側で切るので、大きな本文を丸ごと読み込まない）。"""
    for fid, text in conn.execute("SELECT file_id, substr(text, 1, ?) FROM extracts WHERE status='ok' "
                                  "ORDER BY file_id", (int(max_chars),)):
        if fid in ids and text:
            yield fid, text


def load_text(conn: sqlite3.Connection, fid: int) -> str:
    row = conn.execute("SELECT text FROM extracts WHERE file_id=?", (fid,)).fetchone()
    return (row[0] or "") if row else ""


# ------------------------------------------------------------------ 骨組み（設計 4.2・旧 8.6）
_DIGITS = re.compile(r"\d+")
_COLON = re.compile(r"^(.{1,40}?)[:：]")


def _label(raw: str, max_chars: int) -> tuple[str, str] | None:
    """正規化したラベル（NFKC、小文字化、空白除去、数字の並びを 0 に）と表示用。数字だけのものは除く。"""
    disp = normalize.nfkc(raw).strip().strip(":：").strip()
    if not disp:
        return None
    n = _DIGITS.sub("0", "".join(disp.lower().split()))
    if not n or len(n) > max_chars or not any(c.isalpha() for c in n):
        return None
    # 同じ様式の文書には同じラベルが並ぶので、文字列を 1 つにまとめて持つ（10 万件で約 100MB。第 11 回のメモリ）
    return sys.intern(n), sys.intern(disp)


def _is_header_row(cells: list[str]) -> bool:
    """見出し行らしい行：3 つ以上の欄があり、どの欄にも数字が無い。"""
    return len(cells) >= 3 and all(not any(ch.isdigit() for ch in c) for c in cells)


def skeleton(f: FileFeat, text: str, meta: dict[str, Any], segments: list[dict[str, Any]],
             max_chars: int, long_chars: int) -> dict[str, str]:
    """ラベルの集合（正規化したラベル → 表示用）。

    - 表（タブ区切りの行。表計算は全行）は、見出し行（3 欄以上で数字の無い行）の全欄と、各行の先頭列だけを使う。
      記入された値（2 列目以降）を骨組みに入れないため。3 欄以上の見出し行の下に続く 3 欄以上の行（一覧表の記録）は
      先頭列も値なので使わない（空行か 1 欄の行で一覧表は終わり）。
    - 表でない行は、20 文字以下の単独行と、「項目：値」の項目。値が長くても欄の名前を使う。
    - 表計算はシート名、発表資料はスライドの題、文書は見出しも使う。
    """
    labels: dict[str, str] = {}
    columns: list[str] = []
    fields: list[str] = []

    def add(raw: str, ordered: list[str] | None = None) -> None:
        lab = _label(raw, max_chars)
        if lab and lab[0] not in labels:
            labels[lab[0]] = lab[1]
        if lab and ordered is not None and len(ordered) < 64:
            ordered.append(lab[0])

    in_list = [False]   # 見出し行の下（一覧表の記録の行）か

    def add_row(cells: list[str]) -> None:
        cells = [c.strip() for c in cells if c.strip()]
        if len(cells) <= 1:
            in_list[0] = False
            if cells:
                add_line(cells[0])
            return
        if in_list[0] and len(cells) >= 3:
            return   # 氏名や部署など、数字を含まないデータ行も見出しに含めない
        if _is_header_row(cells):
            for c in cells:
                add(c, columns)
            in_list[0] = True
        else:
            add(cells[0], fields if len(cells) == 2 else None)

    def add_line(line: str) -> None:
        line = line.strip()
        if not line:
            return
        m = _COLON.match(line)
        if m:
            add(m.group(1), fields)   # 「項目：値」は項目だけ（値を含む行全体は入れない）
            return
        if len(line) <= min(max_chars, long_chars):
            add(line)

    fam = f.family
    if fam == "sheet":
        for s in meta.get("sheets") or []:
            add(str(s))
        sep = "," if f.ext == "csv" else "\t"
        for line in text.splitlines():
            add_row(line.split(sep))
    elif fam == "slide":
        titles = [str(t) for t in (meta.get("slide_titles") or []) if t]
        if titles:
            for t in titles:
                add(t)
        else:
            for seg in segments:
                if str(seg.get("loc", "")).startswith("スライド"):
                    body = text[int(seg.get("start", 0)):int(seg.get("end", 0))]
                    first = next((ln for ln in body.splitlines() if ln.strip()), "")
                    add(first)
    else:
        for h in meta.get("headings") or []:
            add(str(h))
        for line in text.splitlines():
            if "\t" in line:
                add_row(line.split("\t"))
            else:
                add_line(line)
    if len(set(columns)) >= 3:
        f.form_axis, f.form_fields = "columns", tuple(columns)
    elif len(set(fields)) >= 3:
        f.form_axis, f.form_fields = "fields", tuple(fields)
    return labels


# ------------------------------------------------------------------ 名前の語（設計 4.2・旧 8.8）
_KANJI_RUN = re.compile(r"[一-鿿㐀-䶿々〆ヶ]{2,}")
_KATA_RUN = re.compile(r"[゠-ヿ]{3,}")
_LATIN_RUN = re.compile(r"[A-Za-z]{3,}")


def term_words(f: FileFeat) -> list[str]:
    """名前（拡張子・版・日付・識別子を除いた部分）と題名から語を取る。"""
    ni = f.name_info
    src = normalize.remove_spans(ni.norm, ni.versions + ni.dates + ni.ids)
    if f.title:
        src += " " + normalize.nfkc(f.title)
    words: list[str] = []
    words += _KANJI_RUN.findall(src)
    words += [w for w in _KATA_RUN.findall(src) if w.strip("ー")]
    words += [w.lower() for w in _LATIN_RUN.findall(src)]
    return words


# ------------------------------------------------------------------ 1 回目：識別子・骨組み・行の頻度
@dataclass(slots=True)
class LineStat:
    count: int
    key: str
    mixed: bool
    delta: int = 0     # 数え始める前に落としたかもしれない回数の上限（行の表を間引いたとき。lossy counting）


LINE_STAT_MAX = 1_000_000   # 行の頻度の表の上限。超えたら少ない行から間引く（10 万件のメモリ。Codex 第 2 回 上位 10）


def _prune_lines(lines: dict[int, LineStat], floor: int) -> int:
    """数え＋落とした上限が floor+1 以下の行を落とす。戻り値は新しい floor（以後の新しい行の delta）。"""
    floor += 1
    for h in [h for h, st in lines.items() if st.count + st.delta <= floor]:
        del lines[h]
    return floor


def first_pass(conn: sqlite3.Connection, files: dict[int, FileFeat], rules: Rules, settings: dict[str, Any],
               tick: Callable[[int], None] | None = None) -> dict[int, LineStat]:
    head = int(settings["identifier_body_head_chars"])
    listing_min = int(settings["case_listing_min_identifiers"])
    max_chars = int(settings["template_label_max_chars"])
    long_chars = int(settings["template_long_line_chars"])
    min_line = int(settings["boilerplate_min_line_chars"])
    lines: dict[int, LineStat] = {}
    floor = 0
    alias_rows: Counter[tuple[str, str]] = Counter()
    ids = {fid for fid, f in files.items() if f.x_status == "ok"}
    for f in files.values():
        if f.title:
            for h in identifiers.find(normalize.nfkc(f.title), rules.id_rules):
                if not identifiers.is_short(h.key):
                    _add_id(f, h.display, h.key, "title")
            _add_case_names(f, normalize.nfkc(f.title), "title")
    n = 0
    # 本文と一緒に meta・segments を 1 件ずつ読む（全ファイルの分を先に読み込まない）
    rows = conn.execute("SELECT file_id, text, meta_json, segments_json FROM extracts WHERE status='ok' "
                        "ORDER BY file_id")
    for fid, text, meta_json, segs_json in rows:
        if fid not in ids or not text:
            continue
        f = files[fid]
        n += 1
        if tick:
            tick(n)
        if len(lines) > LINE_STAT_MAX:
            floor = _prune_lines(lines, floor)
        f.body_len = len(text)
        if not f.text_ok:
            continue
        normed_full = normalize.nfkc(text)
        if identifiers.max_same_shape(normed_full, rules.id_rules) >= listing_min:
            f.listing = True
            _alias_rows(normed_full, rules, alias_rows)
        else:
            head_text = normalize.nfkc(text[:head])
            for h, labeled in _body_ids(f, head_text, rules):
                _add_id(f, h.display, h.key, "body_head" if labeled else "body_text")
            _add_case_names(f, head_text, "body_head")
        meta, segs = loads(meta_json, {}) or {}, loads(segs_json, []) or []
        f.head_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")[:100]
        if f.family == "slide":
            f.slide_titles = [str(t) for t in (meta.get("slide_titles") or []) if str(t).strip()]
        lab = skeleton(f, text, meta, segs, max_chars, long_chars)
        f.labels = frozenset(lab)
        f.label_display = lab
        seen: set[int] = set()
        for ln in similarity.normalized_lines(text):
            if len(ln) < min_line:
                continue
            lh = similarity.line_hash(ln)
            if lh in seen:
                continue
            seen.add(lh)
            st = lines.get(lh)
            if st is None:
                lines[lh] = LineStat(1, f.name_info.key, False, floor)
            else:
                st.count += 1
                if st.key != f.name_info.key:
                    st.mixed = True
    if alias_rows:
        _apply_aliases(files, alias_rows)
    _join_subnums(files)
    for f in files.values():
        f.term_words = term_words(f)
    return lines


def boilerplate_lines(lines: dict[int, LineStat], n_files: int, settings: dict[str, Any]) -> set[int]:
    """定型の行（設計 4 章・旧 8.7）：max(3, 対象の 5%) 以上のファイルに出る行。共有するファイル全部が同じ名前キーなら除く。"""
    th = max(int(settings["boilerplate_min_files"]), int(n_files * float(settings["boilerplate_min_file_ratio"]) + 0.999))
    return {h for h, st in lines.items() if st.count + st.delta >= th and (st.mixed or not st.key)}


# ------------------------------------------------------------------ 2 回目：スケッチ
def second_pass(conn: sqlite3.Connection, files: dict[int, FileFeat], boiler: set[int], settings: dict[str, Any],
                tick: Callable[[int], None] | None = None, *, cache: similarity.ShingleCache | None = None) -> None:
    k = int(settings["shingle_chars"])
    sk = int(settings["sketch_k"])
    min_line = int(settings["boilerplate_min_line_chars"])
    ids = {fid for fid, f in files.items() if f.text_ok}
    n = 0
    for fid, text in iter_texts(conn, ids):
        n += 1
        if tick:
            tick(n)
        sh = similarity.shingles(similarity.body_string(text, boiler, min_line), k)
        f = files[fid]
        f.n_shingles = len(sh)
        if cache is not None and content_ok(f, settings):
            cache.remember(fid, sh)
        f.sketch = array("I", similarity.sketch_of(sh, sk))   # 整数の配列（list より 10 倍小さい。10 万件のメモリ）


def shingle_loader(conn: sqlite3.Connection, boiler: set[int], settings: dict[str, Any]) -> Callable[[int], set[int]]:
    k = int(settings["shingle_chars"])
    min_line = int(settings["boilerplate_min_line_chars"])

    def load(fid: int) -> set[int]:
        return similarity.shingles(similarity.body_string(load_text(conn, fid), boiler, min_line), k)
    return load


def content_ok(f: FileFeat, settings: dict[str, Any]) -> bool:
    """内容の判定に使えるか：本文を読めた（警告なし）かつ定型を除いた shingle が下限以上。"""
    return f.text_ok and f.n_shingles >= int(settings["similarity_min_shingles"])


# ------------------------------------------------------------------ 保存
def save(conn: sqlite3.Connection, files: dict[int, FileFeat], rule_hash: str) -> None:
    """特徴を台帳に書く。行は 1 件ずつ作って渡す（10 万件の行を一度に持たない）。"""
    def rows() -> Iterator[tuple[Any, ...]]:
        for f in files.values():
            ni = f.name_info
            yield (
                f.id, ni.norm, ni.key, 1 if ni.generic else 0,
                dumps([{"text": v.text, "kind": v.sub, "value": v.value} for v in ni.versions]),
                dumps([{"text": d.text, "value": d.value, "kind": d.sub, "assumed": d.assumed} for d in ni.dates]),
                dumps([{"display": o.display, "key": o.key, "sources": sorted(o.sources)}
                       for o in sorted(f.ids.values(), key=lambda o: o.key)]
                      + [{"display": o.display, "key": o.key, "sources": sorted(o.sources), "kind": "case_name",
                          "label": o.label} for o in sorted(f.case_names.values(), key=lambda o: o.key)]),
                dumps({"term": f.term, "words": sorted(set(f.term_words))}),
                dumps(sorted(f.labels)),
                similarity.pack_sketch(f.sketch) if f.sketch else None,
                f.body_len, rule_hash)
    conn.execute("DELETE FROM features WHERE file_id NOT IN (SELECT value FROM json_each(?))",
                 (json.dumps(sorted(files)),))
    conn.executemany(
        """INSERT INTO features(file_id, name_norm, name_key, name_generic, version_json, dates_json, identifiers_json,
                                terms_json, skeleton_json, sketch, body_len, rule_hash)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(file_id) DO UPDATE SET name_norm=excluded.name_norm, name_key=excluded.name_key,
             name_generic=excluded.name_generic, version_json=excluded.version_json, dates_json=excluded.dates_json,
             identifiers_json=excluded.identifiers_json, terms_json=excluded.terms_json,
             skeleton_json=excluded.skeleton_json, sketch=excluded.sketch, body_len=excluded.body_len,
             rule_hash=excluded.rule_hash""", rows())


def save_terms(conn: sqlite3.Connection, files: dict[int, FileFeat]) -> None:
    """save の後に決まった名前の語（FileFeat.term。terms.from_tags）だけを書き直す。語の一覧（words）は save のときのまま
    （save の後に放してよい）。JSON は save と同じ詰めた形（json_set も区切りの空白を入れない）。"""
    conn.executemany("UPDATE features SET terms_json=json_set(terms_json, '$.term', ?) WHERE file_id=?",
                     ((f.term, fid) for fid, f in files.items()))


def label_counts(files: dict[int, FileFeat]) -> Counter[str]:
    c: Counter[str] = Counter()
    for f in files.values():
        c.update(f.labels)
    return c
