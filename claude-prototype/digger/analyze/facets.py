"""ファイルごとの性質（ファセット）：台帳の表 file_facets の読み書き（分析の担当。整理の担当が材料に使う契約）。

facet の種類（value / label の約束）：
- doctype  文書の種類。value＝種類の名前（「見積書」「議事録」…）、label＝同じ。
- party    相手先（会社・団体・人）。value＝寄せた名前（敬称・法人格を除いたもの）、label＝見せる名前。
- topic    話題のまとまり。value＝安定した ID（"t:<語>"）、label＝人に見せる名前。
- period   期間。value＝"FY2025"（年度）、"2025-07"（年月）、"2025"（年）。label＝見せる表記（「2025年度」など）。
- project  案件・番号。value＝番号のキー（case 群の gkey と同じ作り方）、label＝見せる表記。
- party_hint 相手先の別の書き方（略称・ローマ字・半角カナ）を寄せた候補。value＝寄せた先の相手先（party の value）、
           label＝「別の書き方 → 相手先」。相手先（party）は変えない。画面で確かめてもらう候補。
- dept     部署・業務の分野。value＝寄せた名前、label＝見せる名前。
- tag      利用者に見せるタグ（単語か名詞句だけ）。value＝語、label＝語。
- personal 個人用・一時のもの。value＝理由のキー、label＝見せる理由。
- owner    個人の置き場（personal=private）の持ち主の名前（第 25 回）。value・label＝フォルダ名（NFKC）。OS・クラウドの
           既定のフォルダ名（デスクトップ・ドキュメント・ダウンロード・OneDrive など）と組織の OneDrive の組織名は出さない。
           決まらないファイルには付けない。
- system   ソースコード・依存パッケージ・ビルド成果物・システムのファイルなど、業務の資料でないもの。
           value＝理由のキー（"code"、"package"、"build"、"vcs"、"asset" など）、label＝見せる理由。

score は 0〜1 の確からしさ、source は根拠の場所（name／path／title／body／cluster／folder）。
分析のたびに全部を書き直す（run_id はその分析の analysis_runs.id）。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Iterable, Iterator

FACETS = ("doctype", "party", "topic", "function", "subject", "period", "project", "number", "dept", "tag", "state",
          "name_hint", "party_hint", "personal", "owner", "system", "sensitive")


@dataclass(frozen=True, slots=True)   # slots：10 万件で facet が数百万になる（1 つ約 280 バイト減る。第 15 回）
class Facet:
    facet: str
    value: str
    label: str
    score: float = 1.0
    source: str = ""


def ensure_table(conn: sqlite3.Connection) -> None:
    """古い台帳でも読めるように（移行の前の台帳を直接開いたときの保険）。"""
    conn.execute("""CREATE TABLE IF NOT EXISTS file_facets(
                      file_id INT, facet TEXT, value TEXT, label TEXT, score REAL, source TEXT, run_id INT,
                      PRIMARY KEY(file_id, facet, value))""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_file_facets_facet ON file_facets(facet, value)")


def load(conn: sqlite3.Connection, facets: Iterable[str] | None = None) -> dict[int, list[Facet]]:
    """file_id → そのファイルの性質の一覧（facet、score の高い順）。facets で種類を絞れる。"""
    ensure_table(conn)
    sql = "SELECT file_id, facet, value, label, score, source FROM file_facets"
    args: tuple = ()
    if facets is not None:
        fs = list(facets)
        if not fs:
            return {}
        sql += f" WHERE facet IN ({','.join('?' * len(fs))})"
        args = tuple(fs)
    sql += " ORDER BY file_id, facet, score DESC, value"
    out: dict[int, list[Facet]] = {}
    # 台帳の繰り返し行ごとに同じ文字列を保持しない。読み出しが終われば索引は破棄する。
    pool: dict[str, str] = {}
    for fid, facet, value, label, score, source in conn.execute(sql, args):
        facet = pool.setdefault(facet, facet)
        value = pool.setdefault(value, value)
        label = pool.setdefault(label, label) if label else value
        source = pool.setdefault(source, source) if source else ""
        out.setdefault(int(fid), []).append(Facet(facet, value, label, float(score or 0.0), source))
    return out


def values(conn: sqlite3.Connection, facet: str, min_score: float = 0.0) -> list[dict]:
    """ある種類の値の一覧（件数の多い順）：[{value, label, count, score}]。score は平均。"""
    ensure_table(conn)
    rows = conn.execute(
        """SELECT value, MAX(label), COUNT(DISTINCT file_id), AVG(score) FROM file_facets
           WHERE facet=? AND score>=? GROUP BY value ORDER BY COUNT(DISTINCT file_id) DESC, value""",
        (facet, min_score)).fetchall()
    return [{"value": v, "label": lab or v, "count": int(n), "score": round(float(s or 0.0), 3)}
            for v, lab, n, s in rows]


def summary(conn: sqlite3.Connection) -> dict[str, dict]:
    """種類ごとの、値の数と付いたファイルの数。"""
    ensure_table(conn)
    out: dict[str, dict] = {}
    for facet, nv, nf in conn.execute(
            "SELECT facet, COUNT(DISTINCT value), COUNT(DISTINCT file_id) FROM file_facets GROUP BY facet"):
        out[facet] = {"values": int(nv), "files": int(nf)}
    return out


def write(conn: sqlite3.Connection, facets_by_file: dict[int, list[Facet]], run_id: int | None) -> int:
    """全部を書き直す。戻り値は書いた行の数。"""
    ensure_table(conn)
    conn.execute("DELETE FROM file_facets")
    n = 0

    def rows() -> Iterator[tuple[Any, ...]]:   # 1 行ずつ渡す（10 万件で 80 万行を一度に持たない）
        nonlocal n
        for fid, fs in facets_by_file.items():
            seen: set[tuple[str, str]] = set()
            for f in fs:
                k = (f.facet, f.value)
                if k in seen or not f.value:
                    continue
                seen.add(k)
                n += 1
                yield (fid, f.facet, f.value, f.label, round(max(0.0, min(1.0, f.score)), 3), f.source, run_id)
    conn.executemany("INSERT INTO file_facets(file_id, facet, value, label, score, source, run_id) "
                     "VALUES(?,?,?,?,?,?,?)", rows())
    return n
