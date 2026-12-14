"""分類軸（設計 6.1 の終わり、軸の並びの古い形）。台帳だけを読み、各ファイルに軸ごとの値を高々 1 つ与える。

- 群（`groups` / `group_members`）は判定の担当が書く。ここでは読むだけ。無効（dismissed）の群は使わない。
- 利用者の修正（`overrides` の exclude / include / merge / dismiss / rename）は、判定の担当が群へ反映する前でも
  効くように、読むときにも当て直す（何度当てても同じ結果になる操作だけ）。段階間の引き継ぎを確実にするため。
- 値の識別子：群の軸は `g:<gkey>`（再分析をまたいで同じ群を指す）、複合の軸 group は `n:<名前を畳んだもの>`
  （種類の違う群が同じ名前なら同じ値になる）、年度は `fy:2024`、年は `y:2024`、
  元の第 1 階層は `o:<名前>`、種類は表示名そのもの。値が無いときは `_none`。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .. import retention
from ..ledger import current_generation, loads

AXES = ("group", "case", "series", "template", "term", "kind", "fy", "year", "orig1")
GROUP_AXES = ("case", "series", "template", "term")
# 複合の軸 group が見る順（案件 → 文書の系列 → 様式 → 名前の語）
COMPOSITE_ORDER = GROUP_AXES
# 単独の群の軸（第 1 階層の候補にする被覆率の足切りの対象）
SINGLE_AXES = ("case", "series", "template")

AXIS_LABELS = {
    "group": "まとまり", "case": "番号・名称", "series": "文書の系列", "template": "様式", "term": "名前の語",
    "kind": "種類", "fy": "年度", "year": "年", "orig1": "元の第 1 階層",
}
MISSING_LABELS = {
    # 値が無いときの名前は、そのまま整理先のフォルダ名になる。エクスプローラーで見て何のフォルダか分かる言い方にする
    "group": "まとまりに入らない資料", "case": "番号・名称なし", "series": "版違いのない文書",
    "template": "共通の様式なし", "term": "名前に共通の語なし",
    "fy": "年度不明（日付が分からない）", "year": "年不明（日付が分からない）",
}
# 定期の記録（判定の担当の kind=record）。版違い（series）と別に持つ
RECORD = "record"
NONE = "_none"
OTHER = "_other"
OTHER_LABEL = "その他"

KIND_BY_EXT: dict[str, str] = {}
for _k, _exts in {
    "文書": "doc docx docm dot dotx rtf txt md odt wri",
    "表計算": "xls xlsx xlsm xlsb xlt xltx xltm csv tsv ods",
    "発表資料": "ppt pptx pptm pps ppsx pot potx odp",
    "PDF": "pdf",
    "メール": "msg eml",
    "画像": "jpg jpeg png gif bmp tif tiff heic webp svg emf wmf",
    "図面": "dwg dxf jww jwc sfc p21 vsd vsdx",
    "圧縮": "zip lzh 7z rar tar gz tgz cab",
}.items():
    for _e in _exts.split():
        KIND_BY_EXT[_e] = _k
KIND_ORDER = ["文書", "表計算", "発表資料", "PDF", "メール", "画像", "図面", "圧縮", "その他"]

# 計画に入れず元の場所に残す理由（action = leave）
LEAVE_LABELS = {
    "older_version": "「最新だけ残す」で出力から外した旧版（元の場所に残します）",
    "noise_system": "システム系のファイル（隔離の対象。整理案には入れません）",
    "noise_temp": "一時ファイル・自動生成のファイル",
    "link": "ショートカットやリンク（たどらない）",
    "cloud_placeholder": "クラウドにだけあるファイル（開くとダウンロードが起きるため扱いません）",
    "dev_files": "プログラム・開発用のファイル（フォルダの構成が崩れないよう、元の場所に残します）",
    "personal_kept": "個人のフォルダの資料（設定で、整理に入れず元の場所に残しています）",
}


def leave_code(noise: str | None, reason: str | None, dev: bool = False, source: str | None = None) -> str:
    """整理案に入れないファイルの理由コード（整理案の一覧・事前確認・対応表で同じものを使う）。"""
    if source == "older_version":
        return "older_version"
    if noise == "system":
        return "noise_system"
    if noise:
        return "noise_temp"
    if reason == "reparse_point":
        return "link"
    if reason == "cloud_placeholder":
        return "cloud_placeholder"
    return "dev_files" if dev else "personal_kept"


@dataclass(slots=True)
class FileRec:
    id: int
    rel_path: str
    name: str
    ext: str
    size: int
    mtime_ns: int
    file_key: str
    state: str
    reason: str | None
    noise: str | None
    sha256: str | None
    extract_status: str | None
    action: str = "place"                 # place / dup_copy / leave
    leave_reason: str | None = None
    rep_id: int | None = None             # dup_copy のときの代表
    dup_group_id: int | None = None
    values: dict[str, str] = field(default_factory=dict)
    basis: dict[str, dict] = field(default_factory=dict)

    @property
    def unanalyzed(self) -> str | None:
        if self.state in ("failed", "skipped"):
            return self.reason or self.state
        if self.extract_status is None:
            return "not_extracted"
        if self.extract_status != "ok":
            return self.extract_status
        return None


@dataclass
class Universe:
    files: dict[int, FileRec]
    labels: dict[tuple[str, str], str]          # (axis, value) → 表示名
    groups: dict[tuple[str, str], dict]         # (kind, gkey) → 群の要約（根拠に使う）
    settings: dict[str, Any]
    generation: int
    analysis_run: int | None
    unapplied_overrides: int = 0
    # 群の中身（利用者の修正を当てた後）：(kind, gkey) → 構成員。無効にされた群は空。判定の担当のファセット
    # （project など）より、こちらを正とする（利用者が外した・無効にした案件を整理案に戻さないため）
    group_members: dict[tuple[str, str], set[int]] = field(default_factory=dict)
    case_excluded: set[int] = field(default_factory=set)   # 利用者が案件の群から外したファイル
    # 本文の鍵で件に結んだ候補（判定の担当の第 26 回。群 gkey「cand:bk:〈件の鍵〉」の、根拠 type=body_key の構成員）：
    # ファイル → 件の鍵。利用者が採用・却下していない候補だけ（整理案の第 23 回）
    body_key_cands: dict[int, str] = field(default_factory=dict)
    series_excluded: set[int] = field(default_factory=set)  # 無効にした系列・系列から外した資料

    def placeable(self) -> list[FileRec]:
        return [f for f in self.files.values() if f.action == "place"]

    def label(self, axis: str, value: str) -> str:
        if value == NONE:
            return MISSING_LABELS.get(axis, "値なし")
        if value == OTHER:
            return OTHER_LABEL
        return self.labels.get((axis, value), value)


# ------------------------------------------------------------------ 日付
_DATE_PATTERNS = [
    # 2024-10-12 / 2024.4.1 / 2024_04_01 / 2024年10月12日 / 2024年10月
    re.compile(r"(?<!\d)((?:19|20)\d{2})[-_./年](0?[1-9]|1[0-2])(?:[-_./月](0?[1-9]|[12]\d|3[01])日?|月)?(?!\d)"),
    # 20241012
    re.compile(r"(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"),
    # 202410
    re.compile(r"(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])(?!\d)"),
]
_WAREKI = re.compile(r"(令和|平成|R|H)\s?(\d{1,2}|元)[-_./年](0?[1-9]|1[0-2])(?!\d)")
_ERA_BASE = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988}


def date_from_name(name: str) -> tuple[int, int] | None:
    """名前に書かれた日付（年, 月）。features が無いときの最後の手段（判定の担当の normalize とは独立）。"""
    s = unicodedata.normalize("NFKC", name)
    m = _WAREKI.search(s)
    if m:
        n = 1 if m.group(2) == "元" else int(m.group(2))
        return _ERA_BASE[m.group(1)] + n, int(m.group(3))
    for pat in _DATE_PATTERNS:
        m = pat.search(s)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def _date_from_obj(obj: Any) -> tuple[int, int] | None:
    """features.dates_json の要素から（年, 月）。形は判定の担当が決めるので、よくある形を広く受ける。"""
    if isinstance(obj, list):
        for x in obj:
            d = _date_from_obj(x)
            if d:
                return d
        return None
    if isinstance(obj, str):
        m = re.match(r"^((?:19|20)\d{2})-?(0[1-9]|1[0-2])", obj)
        return (int(m.group(1)), int(m.group(2))) if m else None
    if isinstance(obj, dict):
        y = obj.get("year", obj.get("y"))
        mo = obj.get("month", obj.get("m"))
        if isinstance(y, int) and isinstance(mo, int) and 1 <= mo <= 12 and 1900 <= y <= 2100:
            return y, mo
        for k in ("iso", "value", "date", "norm", "normalized"):
            if isinstance(obj.get(k), str):
                d = _date_from_obj(obj[k])
                if d:
                    return d
    return None


def fiscal_year(y: int, m: int, start_month: int) -> int:
    return y if m >= start_month else y - 1


# ------------------------------------------------------------------ 群の読み込み
# 判定の担当の group_members.evidence_json の "source"（出所）。本文由来（title / body_head）は同順位。
_SOURCE_RANK = {"filename": 0, "path": 1, "title": 2, "body_head": 2}


def _case_rank(evidence: Any) -> int:
    """案件の出どころの順位（名前由来 0 → パス由来 1 → 本文由来 2、分からなければ強さで 1〜3）。"""
    items = evidence if isinstance(evidence, list) else [evidence]
    ranks = [_SOURCE_RANK[it["source"]] for it in items
             if isinstance(it, dict) and isinstance(it.get("source"), str) and it["source"] in _SOURCE_RANK]
    if ranks:
        return min(ranks)
    text = str(evidence or "")
    if "filename" in text or "file_name" in text or "名前" in text:
        return 0
    if "path" in text or "パス" in text or "フォルダ" in text:
        return 1
    if "title" in text or "body" in text or "本文" in text or "題名" in text:
        return 2
    if "strong" in text:
        return 1
    if "medium" in text:
        return 2
    return 3


def _evidence_text(ev: Any) -> list[str]:
    out: list[str] = []
    items = ev if isinstance(ev, list) else [ev]
    for it in items:
        if isinstance(it, dict) and isinstance(it.get("text"), str):
            out.append(it["text"])
        elif isinstance(it, str):
            out.append(it)
    return out


def _strength(ev: Any) -> str | None:
    items = ev if isinstance(ev, list) else [ev]
    for s in ("certain", "strong", "medium", "weak"):
        for it in items:
            if isinstance(it, dict) and it.get("strength") == s:
                return s
    return None


def _load_groups(conn: sqlite3.Connection, key_to_id: dict[str, int],
                 body_key_out: dict[int, str] | None = None,
                 series_excluded: set[int] | None = None) -> tuple[dict, dict, int]:
    """(kind, gkey) → {info, members{file_id: evidence}} を返す。修正（overrides）も当てる。
    body_key_out を渡せば、採用されないまま残った本文の鍵の候補（ファイル → 件の鍵）をそこに入れる。"""
    groups: dict[tuple[str, str], dict] = {}
    # 設計 4.1：候補（status='candidate'）は整理案の軸に使わない（判定の担当が足した）。
    # ただし読み込みはする：利用者の「採用」（confirm）で軸に入り、「まとめる」（merge）の相手にもなるため。
    # 修正を当てた後、採用されないまま残った候補は返さない。
    for g in conn.execute("SELECT * FROM groups WHERE kind IN ('dup','case','series','template','term','record')"):
        groups[(g["kind"], g["gkey"])] = {
            "id": g["id"], "kind": g["kind"], "gkey": g["gkey"], "auto_name": g["auto_name"],
            "user_name": g["user_name"], "status": g["status"] or "auto",
            "evidence": loads(g["evidence_json"]), "members": {}, "reps": set(),
        }
    by_id = {v["id"]: v for v in groups.values()}
    for m in conn.execute("SELECT group_id, file_id, role, evidence_json FROM group_members"):
        g = by_id.get(m["group_id"])
        if g is None:
            continue
        g["members"][m["file_id"]] = loads(m["evidence_json"])
        if m["role"] == "rep":
            g["reps"].add(m["file_id"])

    unapplied = 0
    try:
        rows = conn.execute("SELECT * FROM overrides WHERE active=1 ORDER BY id").fetchall()
    except sqlite3.Error:
        rows = []
    for o in rows:
        kind, gkey, act = o["kind"], o["gkey"], o["action"]
        if kind == "dup" and act in ("exclude", "include", "merge"):
            continue  # 設計 4.2：完全重複は事実なので構成を変えない
        g = groups.get((kind, gkey))
        payload = loads(o["payload_json"], {}) or {}
        if act in ("exclude", "include"):
            fid = key_to_id.get(o["file_key"] or "")
            if g is None or fid is None:
                unapplied += 1
                continue
            if act == "exclude":
                g["members"].pop(fid, None)
                g["reps"].discard(fid)
                g.setdefault("excluded", set()).add(fid)
            else:
                g["members"].setdefault(fid, [{"type": "user", "text": "利用者が入れたファイル", "strength": "strong"}])
        elif act == "dismiss":
            if g is None:
                unapplied += 1
                continue
            g["status"] = "dismissed"
        elif act == "confirm":
            if g is not None and g["status"] != "dismissed":
                g["status"] = "confirmed"
        elif act == "rename":
            name = payload.get("name") if isinstance(payload, dict) else None
            if g is None or not isinstance(name, str):
                unapplied += 1
                continue
            g["user_name"] = g["user_name"] or name
        elif act == "merge":
            src_key = None
            if isinstance(payload, dict):
                for k in ("from", "gkey2", "source_gkey", "other", "merged"):
                    if isinstance(payload.get(k), str):
                        src_key = payload[k]
                        break
            src = groups.get((kind, src_key or ""))
            if g is None or src is None:
                unapplied += 1
                continue
            for fid, ev in src["members"].items():
                g["members"].setdefault(fid, ev)
            src["status"] = "dismissed"
    if body_key_out is not None:
        body_key_out.update(body_key_targets(groups))
    if series_excluded is not None:
        for (kind, _), g in groups.items():
            if kind == "series":
                series_excluded.update(g.get("excluded", ()))
                if g["status"] == "dismissed":
                    series_excluded.update(g["members"])
    # 採用されないまま残った候補は返さない（軸に使わない。8.11）
    groups = {k: g for k, g in groups.items() if g["status"] != "candidate"}
    by_id = {g["id"]: g for g in groups.values()}
    return groups, by_id, unapplied


def body_key_targets(groups: dict[tuple[str, str], dict]) -> dict[int, str]:
    """本文の鍵の候補（分析の第 26 回。gkey「cand:bk:〈件の鍵〉」、根拠 type=body_key）の資料 → 寄せ先の件の鍵。
    寄せ先が 2 つ以上ある資料は入れない（読み込み順で決めず、候補のまま。Codex 第 27 回 中9）。
    件の鍵は群の根拠の `core`（広げる元の件の gkey。分析の第 30 回）から読む。`core` の無い古い台帳では gkey の文字列から。"""
    # 足せる資料だけ（別の確かな件の資料・広げる件から明示して外した資料は除く）。採用（analyze.overrides）と同じ決まり
    # （split_additions。Codex 第 29 回 中5）
    from ..analyze.overrides import split_additions
    member_of: dict[int, set[str]] = {}
    for (kind, gkey), g in groups.items():
        if kind == "case" and g["status"] not in ("candidate", "dismissed"):
            for fid in g["members"]:
                member_of.setdefault(fid, set()).add(gkey)
    seen: dict[int, set[str]] = {}
    for (kind, gkey), g in groups.items():
        if kind == "case" and g["status"] == "candidate" and gkey.startswith("cand:bk:"):
            gev = g.get("evidence")
            core = gev.get("core") if isinstance(gev, dict) else None
            key = core if isinstance(core, str) and core else gkey[len("cand:bk:"):]
            tgt = groups.get(("case", key)) or {}
            fids = [fid for fid, ev in g["members"].items() if isinstance(ev, dict) and ev.get("type") == "body_key"]
            for fid in split_additions(fids, key, member_of, tgt.get("excluded", ()))["add"]:
                seen.setdefault(fid, set()).add(key)
    return {fid: next(iter(keys)) for fid, keys in seen.items() if len(keys) == 1}


# ------------------------------------------------------------------ 本体
def load(conn: sqlite3.Connection, settings: dict[str, Any], *, all_members: bool = False) -> Universe:
    gen = current_generation(conn)
    start_month = int(settings.get("fiscal_year_start_month", 4) or 4)
    files: dict[int, FileRec] = {}
    dates: dict[int, tuple[int, int] | None] = {}
    has_features = conn.execute("SELECT 1 FROM features LIMIT 1").fetchone() is not None
    q = """SELECT f.id, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.file_key, f.state, f.reason, f.noise,
                  f.sha256, e.status AS xs {feat}
           FROM files f LEFT JOIN extracts e ON e.file_id=f.id {join}
           WHERE f.seen_gen=?"""
    if has_features:
        q = q.format(feat=", ft.dates_json AS dj", join="LEFT JOIN features ft ON ft.file_id=f.id")
    else:
        q = q.format(feat="", join="")
    for r in conn.execute(q, (gen,)):
        fr = FileRec(id=r["id"], rel_path=r["rel_path"], name=r["name"], ext=(r["ext"] or "").lower().lstrip("."),
                     size=int(r["size"] or 0), mtime_ns=int(r["mtime_ns"] or 0), file_key=r["file_key"] or "",
                     state=r["state"] or "", reason=r["reason"], noise=r["noise"], sha256=r["sha256"],
                     extract_status=r["xs"])
        if fr.noise == "system":
            fr.action, fr.leave_reason = "leave", "noise_system"
        elif fr.noise is not None:
            fr.action, fr.leave_reason = "leave", "noise_temp"
        elif fr.reason == "reparse_point":
            fr.action, fr.leave_reason = "leave", "link"
        elif fr.reason == "cloud_placeholder":
            fr.action, fr.leave_reason = "leave", "cloud_placeholder"
        files[fr.id] = fr
        d = _date_from_obj(loads(r["dj"])) if has_features and r["dj"] else None
        dates[fr.id] = d

    key_to_id = {f.file_key: f.id for f in files.values() if f.file_key}
    body_key: dict[int, str] = {}
    series_excluded: set[int] = set()
    groups, _by_id, unapplied = _load_groups(conn, key_to_id, body_key, series_excluded)

    for fid in retention.excluded(conn):
        if fid in files and files[fid].action == "place":
            files[fid].action, files[fid].leave_reason = "leave", "older_version"

    # 完全重複：配置できる構成員のうち代表（role=rep を優先、無ければ浅いパス・古い更新）だけを置く（設計 6.1）
    for (kind, _gk), g in groups.items():
        if kind != "dup":
            continue
        dmembers = [files[i] for i in g["members"] if i in files and files[i].action == "place"]
        if len(dmembers) < 2:
            continue
        reps = [m for m in dmembers if m.id in g["reps"]]
        rep = reps[0] if reps else min(dmembers, key=lambda m: (m.rel_path.count("/"), m.mtime_ns, m.rel_path))
        for m in dmembers:
            m.dup_group_id = g["id"]
            if m.id != rep.id:
                m.action, m.rep_id = "dup_copy", rep.id

    labels: dict[tuple[str, str], str] = {}
    ginfo: dict[tuple[str, str], dict] = {}
    # 群の軸：ファイルごとに 1 つ選ぶ
    for axis in GROUP_AXES:
        cands: dict[int, list[tuple[tuple, dict]]] = {}
        for (kind, gkey), g in groups.items():
            if kind != axis or g["status"] in ("dismissed", "candidate"):
                continue
            members = [fid for fid in g["members"] if fid in files]
            if not members:
                continue
            value = "g:" + gkey
            name = g["user_name"] or g["auto_name"] or gkey
            labels[(axis, value)] = name
            ginfo[(axis, value)] = {
                "group_id": g["id"], "kind": kind, "gkey": gkey, "name": name, "status": g["status"],
                "evidence": _evidence_text(g["evidence"])[:3], "strength": _strength(g["evidence"]),
                "size": len(members),
            }
            if axis == "template" and isinstance(g["evidence"], dict):
                ginfo[(axis, value)]["same_layout"] = bool(g["evidence"].get("same_layout"))
            for fid in members:
                ev = g["members"][fid]
                rank = _case_rank(ev) if axis == "case" else 0
                cands.setdefault(fid, []).append(((rank, -len(members), gkey), {
                    "value": value, "evidence": _evidence_text(ev)[:2], "strength": _strength(ev)}))
        for fid, lst in cands.items():
            lst.sort(key=lambda t: t[0])
            best = lst[0][1]
            f = files[fid]
            f.values[axis] = best["value"]
            f.basis[axis] = {"group": ginfo[(axis, best["value"])]["group_id"], "evidence": best["evidence"],
                             "strength": best["strength"], "alternatives": len(lst) - 1}

    # 定期の記録（kind=record）：版違いとは別の値 `record` に持つ（最新を選ばない・古い回を旧版にしない。
    # 整理案では 1 か所に集め、回の順 `order` で並べる）。群の軸（GROUP_AXES）には入れない
    # 1 つの資料が複数の記録の群に入るときは、群の番号の小さい方に入れる。ほかの群に取られた資料を除いて 2 件に
    # 満たない群は使わない。件数（count）はこの群に入れた資料の数。プレビュー（preview._attach_records）も整理案に
    # 保存したこの割り当て（options_json.records）を読むので、置き場所と表示の群・回の順・全件数が食い違わない（Codex 第 5 回 低 2）
    for (kind, gkey), g in sorted(groups.items(), key=lambda kv: kv[1]["id"]):
        if kind != RECORD or g["status"] in ("dismissed", "candidate"):
            continue
        members = [fid for fid in g["members"] if fid in files and RECORD not in files[fid].values]
        if len(members) < 2:
            continue
        value = "g:" + gkey
        name = g["user_name"] or g["auto_name"] or gkey
        labels[(RECORD, value)] = name
        ginfo[(RECORD, value)] = {"group_id": g["id"], "kind": kind, "gkey": gkey, "name": name, "status": g["status"],
                                  "evidence": _evidence_text(g["evidence"])[:3], "strength": _strength(g["evidence"]),
                                  "size": len(members)}
        for fid in members:
            ev = g["members"][fid] if isinstance(g["members"][fid], dict) else {}
            files[fid].values[RECORD] = value
            files[fid].basis[RECORD] = {"group": g["id"], "order": ev.get("order"), "count": len(members)}

    for f in files.values():
        for axis in GROUP_AXES:
            f.values.setdefault(axis, NONE)
        _composite(f, labels, ginfo)
        k = KIND_BY_EXT.get(f.ext, "その他")
        f.values["kind"] = k
        labels[("kind", k)] = k
        d = dates.get(f.id)
        src = "features"
        if d is None:
            d = date_from_name(f.name)
            src = "name"
        if d is None and f.mtime_ns:
            dt = datetime.fromtimestamp(f.mtime_ns / 1e9)
            d = (dt.year, dt.month)
            src = "mtime"
        if d is None:
            f.values["fy"] = f.values["year"] = NONE
        else:
            fy = fiscal_year(d[0], d[1], start_month)
            f.values["fy"] = f"fy:{fy}"
            f.values["year"] = f"y:{d[0]}"
            labels[("fy", f"fy:{fy}")] = f"{fy}年度"
            labels[("year", f"y:{d[0]}")] = f"{d[0]}年"
            f.basis["fy"] = f.basis["year"] = {"date_source": "name" if src in ("features", "name") else "mtime",
                                               "year": d[0], "month": d[1]}
        top = f.rel_path.split("/")[0] if "/" in f.rel_path else ""
        f.values["orig1"] = "o:" + top
        labels[("orig1", "o:" + top)] = top or "元の直下にあったファイル"

    settings = dict(settings)
    row = conn.execute("SELECT MAX(id) FROM analysis_runs").fetchone()
    gm = {k: (set() if g["status"] in ("dismissed", "candidate") else set(g["members"])) for k, g in groups.items()
          if k[0] in ("case", "series") or (all_members and k[0] in ("record", "term", "template"))}
    return Universe(files=files, labels=labels, groups=ginfo, settings=settings, generation=gen,
                    analysis_run=row[0] if row else None, unapplied_overrides=unapplied, group_members=gm,
                    case_excluded={fid for k, g in groups.items() if k[0] == "case" for fid in g.get("excluded", ())},
                    body_key_cands=body_key, series_excluded=series_excluded)


def _fold(name: str) -> str:
    return unicodedata.normalize("NFKC", name).strip().casefold()


def _composite(f: FileRec, labels: dict[tuple[str, str], str], ginfo: dict[tuple[str, str], dict]) -> None:
    """複合の軸 group：案件 → 文書の系列 → 様式 → 名前の語 の順に、最初に当たった群の名前。
    種類の違う群が同じ名前になれば同じ値にまとめ、根拠（ginfo の sources）には両方を残す。"""
    for axis in COMPOSITE_ORDER:
        v = f.values.get(axis, NONE)
        if v == NONE:
            continue
        g = ginfo[(axis, v)]
        value = "n:" + _fold(g["name"])
        info = ginfo.get(("group", value))
        if info is None:
            labels[("group", value)] = g["name"]
            info = ginfo[("group", value)] = {"name": g["name"], "sources": [], "size": 0, "strength": g["strength"],
                                              "evidence": []}
        src = next((x for x in info["sources"] if x["kind"] == axis and x["gkey"] == g["gkey"]), None)
        if src is None:
            src = {"kind": axis, "kind_label": AXIS_LABELS[axis], "group_id": g["group_id"], "gkey": g["gkey"],
                   "name": g["name"], "status": g["status"], "strength": g["strength"],
                   "evidence": g["evidence"], "files": 0}
            info["sources"].append(src)
            for e in g["evidence"]:
                if e not in info["evidence"]:
                    info["evidence"].append(e)
        src["files"] += 1
        info["size"] += 1
        f.values["group"] = value
        f.basis["group"] = {"kind": axis, "group": g["group_id"], "gkey": g["gkey"],
                            "evidence": (f.basis.get(axis) or {}).get("evidence"),
                            "strength": (f.basis.get(axis) or {}).get("strength")}
        return
    f.values["group"] = NONE


def sort_key(axis: str, value: str, label: str) -> tuple:
    """兄弟フォルダの並び（値なし・その他は最後、年度と年は数の順、種類は決まった順）。"""
    if value in (NONE, OTHER):
        return (2, 0, "", value)
    if axis in ("fy", "year"):
        try:
            return (0, int(value.split(":", 1)[1]), "", value)
        except ValueError:
            pass
    if axis == "kind" and label in KIND_ORDER:
        return (0, KIND_ORDER.index(label), "", value)
    return (1, 0, label, value)
