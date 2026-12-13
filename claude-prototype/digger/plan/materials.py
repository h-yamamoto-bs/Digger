"""整理案の構成（compose）の材料：元のパスの読み解き、文書の種類、名前の語、番号、判定の担当の性質（file_facets）。

台帳を読むだけ。判定の担当の `file_facets`（`digger.analyze.facets`）があればそれを優先し、無い・空のときは
ここで仮の材料を作る（元のフォルダ名、名前と題名の文書の種類、名前の語、番号）。

元のパスの各フォルダ名を次のどれかに分ける：
- meaningful：業務の分野・案件・相手先・資料の種類など、整理の手がかりになる名前（番号の接頭辞や【】は外す）
- skip：中身を言わない入れ物（共有、資料、その他、作業中、提出済、送付済 …）。手がかりにしない
- archive：古い・控え・バックアップ（old、旧、bk_…、バックアップ、復旧データ）。その下の名前は手がかりに使うが弱い
- loose：置き場（ダウンロード、デスクトップ、スキャン、受信、新しいフォルダー）。その下の名前は手がかりに使うが弱い
- personal：個人のフォルダ（個人/<名前>、Users/<名前>、OneDrive - …）。次の名前を持ち主にする
- time：年・年度・年月（2026、R5、令和6年度、2024-10、2026年11月、20261001）。構成には使わず、大きいフォルダを割るのに使う
- system：tools、bin、.git、node_modules など（開発・システム用）
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .. import personal as _personal
from ..ledger import get_meta, loads
from .facets import Universe

# ------------------------------------------------------------------ フォルダ名の分類
_SKIP = {
    "共有", "共通", "share", "shared", "public", "general", "shared documents", "ドキュメント", "documents", "docs",
    "my documents", "マイドキュメント", "その他", "その他資料", "misc", "資料", "参考", "参考資料", "データ", "data",
    "files", "file", "作業中", "作業用", "作業", "下書き", "改訂中", "改訂作業中", "提出用", "提出", "提出済", "提出済み",
    "送付済", "送付済み", "送付控", "控", "控え", "受領", "出力", "承認済", "承認済み", "配布用", "過去分", "保管",
    "一時", "temp", "tmp", "work", "wip", "受付中", "確定", "確定版", "最新", "完了", "済", "未処理", "処理済",
    "整理中", "添付", "添付ファイル", "写し", "コピー", "copy", "メール", "メール保存", "mail", "メモ", "memo", "その他メモ",
    "個人別", "社内", "社外", "全体", "一般", "zz", "雑", "雑多", "未分類", "分類前", "仮", "新規", "作成中", "edit",
    "原本", "pdf", "excel", "word", "ppt", "xlsx", "docx", "画像", "images", "img", "attachments", "attachment",
    "受信", "送信", "inbox", "outbox", "sent",
}
_ARCHIVE = re.compile(r"^(old|旧.*|zz_?旧.*|過去.*|backup.*|バックアップ.*|bk[_\-\d].*|bk|退避.*|復旧.*|~?復元.*|"
                      r"archive.*|アーカイブ.*|保存版|.*移行分)$", re.I)
_LOOSE = re.compile(r"^(ダウンロード|downloads?|デスクトップ|desktop|スキャン|scans?|スキャンデータ|新しいフォルダー?.*|"
                    r"new folder.*|新規フォルダー?.*|一時.*|temp.*|tmp.*|受信|inbox|ピクチャ|pictures|"
                    r"マイドキュメント|my documents|documents|ドキュメント|"
                    r"整理前|送付用|未整理|仮置き|とりあえず.*)$", re.I)
_PERSONAL_ROOT = re.compile(r"^(個人|個人用|個人フォルダ|users?|ユーザー|home|onedrive\s*-\s*.*|onedrive)$", re.I)
_SYSTEM = re.compile(r"^(tools?|bin|scripts?|\.git|\.svn|node_modules|__pycache__|\.vscode|\.idea|venv|\.venv|"
                     r"build|dist|target|obj|packages?|lib|vendor|site-packages|macro|マクロ)$", re.I)
_TIME = re.compile(
    r"^(?:(?:19|20)\d{2}(?:年度?|年|fy)?(?:[上下]期)?|fy\s?\d{2,4}|[rh]\d{1,2}(?:年度?)?|令和\d{1,2}年度?|平成\d{1,2}年度?|"
    r"(?:19|20)\d{2}[-_.年]\d{1,2}月?|(?:19|20)\d{6}|\d{4}年\d{1,2}月|\d{1,2}月|(?:19|20)\d{2}[-_](?:上期|下期|q[1-4])|"
    r"q[1-4]|[上下]期|\d{4}-\d{2}-\d{2}|w\d{1,2})$", re.I)
# 並べ替え用の頭の番号（「01_」「1-2_」「1.2 」「zz_」）。年（4 桁）や名前の一部の番号は残す
_NUM_PREFIX = re.compile(r"^(?:\d{1,3}(?:[.\-]\d{1,3})*|zz|z)[._\s\-]+(?=\S)", re.I)
_BRACKETS = re.compile(r"[【】\[\]「」『』]")
_SP_LIB = re.compile(r"\s*-\s*(ドキュメント|documents|shared documents)$", re.I)
_NAMEY = re.compile(r"^(?:[a-z][a-z.\-]{1,15}|[一-龥]{2,3}|[ァ-ヴー]{2,6})$")
# 部署の直下の個人のフォルダの名前の形（姓、姓名、ローマ字の名前）
_PERSON_NAME = re.compile(r"[一-龥]{2,4}|[ァ-ヴー]{2,6}|[a-z][a-z.\-_ ]{1,20}")

# 意味の薄いフォルダ名（それだけでは中身が分からない）。構成に使うときは親に吸収する候補
# 本文を読まなかった理由のうち「読めないファイル」に数えないもの（本文を読まない種類・空のファイル）
NOT_UNREAD = {"unsupported", "zero_byte"}

# 判定の担当は自分の組織をこの点以下の相手先として出す（整理案の構成では相手先として扱わない）
OWN_PARTY_SCORE = 0.3

GENERIC_FOLDER = {"資料", "その他", "メモ", "共通", "一覧", "記録", "書類", "文書", "ファイル", "関係", "関連", "等",
                  "その他の資料", "参考", "各種", "全般", "諸々", "雑件", "その他書類"}


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()


_DUP_MARK = re.compile(r"^(?:コピー\s*[~〜]|copy of )\s*|(?:-\s*(?:コピー|copy)|のコピー|\(\d{1,3}\))$", re.I)
_REV_END = re.compile(r"[\s_.-]+((?i:(?:rev|ver|v)\.?\d+(?:\.\d+)*|第\d+[版稿]|draft|final)|r\d+|"
                      r"(?:修正|改訂|改定|訂正|改|案|最新|最終|確定|差替え?)版?\d*(?:\(差替え?\))?)$")
_CODE = re.compile(r"\d{3,}")


def copy_name(name: str) -> str:
    """版・年月日・拡張子を保ち、複製時に付く印だけを取り除く。"""
    stem, sep, ext = nfkc(name).rpartition(".")
    if not sep or not ext:
        return nfkc(name)
    while (clean := _DUP_MARK.sub("", stem).strip()) != stem:
        stem = clean
    return stem + "." + ext


def numbered_revision(name: str) -> tuple[str, str] | None:
    """年分けに限って使う、同じ番号を持つ文書の厳密な名前。日付・回・支店・拡張子を残す。
    令和の略記 R、年度だけの番号、コピーを示す印だけでは異なる版とみなさない。"""
    stem, sep, ext = copy_name(name).rpartition(".")
    if not sep or not ext:
        return None
    match = _REV_END.search(stem)
    base = stem[:match.start()] if match else stem
    if (not any(ch.isalpha() for ch in base)
            or not any(not _TIME.fullmatch(m[0]) for m in _CODE.finditer(base))):
        return None
    return (base + "." + ext).casefold(), match[1].casefold() if match else ""


def clean_folder(name: str) -> str:
    s = nfkc(name)
    s = _SP_LIB.sub("", s)
    s = _NUM_PREFIX.sub("", s)
    s = _BRACKETS.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" _-・.")
    return s


def fold(s: str) -> str:
    """同じ名前とみなすための鍵（大文字小文字・空白・区切りを無視）。"""
    key = re.sub(r"[\s_\-・.、,()（）]", "", nfkc(s).casefold())
    return s if key == s else key


_AREA_SUFFIX = re.compile(r"(部|課|室|係|グループ|チーム|センター|担当|g)$", re.I)


def area_key(s: str) -> str:
    k = fold(s)
    k2 = _AREA_SUFFIX.sub("", k)
    return k2 if len(k2) >= 2 else k


# 第 22 回：機器・取り込みの置き場（「FAX受信」「複合機」など）も置き場（loose）と見る。判定は分析の担当の組み込みの
# 一覧（describe._intake_dir）をそのまま使い、整理案では一覧を持たない
INTAKE_AS_LOOSE = True


def _intake(comp: str) -> bool:
    try:
        from ..analyze.describe import _intake_dir
    except Exception:   # 判定の担当の作業中で読めないとき
        return False
    return _intake_dir(comp)


def classify(comp: str) -> str:
    raw = nfkc(comp)
    low = raw.casefold()
    c = clean_folder(raw)
    cl = c.casefold()
    if not c:
        return "skip"
    if _SYSTEM.match(low) or _SYSTEM.match(cl):
        return "system"
    if _PERSONAL_ROOT.match(low) or _personal.is_private_dir(raw) or _personal.is_sync_dir(raw):   # 共通の語（第 26 回 高2）
        return "personal"
    if _ARCHIVE.match(low) or _ARCHIVE.match(cl):
        return "archive"
    # 取り込みの置き場の判定には整えた名前も渡す（「【ＦＡＸ受信】」のような飾りの付いた名前。Codex 第 26 回 低1）
    if _LOOSE.match(low) or _LOOSE.match(cl) or (INTAKE_AS_LOOSE and (_intake(raw) or _intake(c))):
        return "loose"
    if _TIME.match(cl.replace(" ", "")):
        return "time"
    if cl in _SKIP or low in _SKIP:
        return "skip"
    return "meaningful"


# ------------------------------------------------------------------ 文書の種類（名前と題名から。判定の担当の doctype が無いとき）
# （表示名, 名前に現れる語）。長い語から当てる
DOCTYPES: list[tuple[str, tuple[str, ...]]] = [
    ("見積書", ("御見積書", "見積書", "見積依頼", "見積", "quotation", "estimate")),
    ("請求書", ("請求書", "請求", "invoice", "inv-")),
    ("納品書", ("納品書", "納品", "検収書", "検収")),
    ("発注書", ("発注書", "注文書", "発注", "注文", "購入依頼", "po-", "purchase order")),
    ("契約書", ("契約書", "覚書", "契約", "協定書", "nda", "秘密保持")),
    ("議事録", ("議事録", "打合せ記録", "打ち合わせ記録", "打合せメモ", "会議録", "minutes")),
    ("提案書", ("提案書", "提案資料", "ご提案", "提案")),
    ("企画書", ("企画書", "企画")),
    ("仕様・設計書", ("要件定義書", "要件定義", "仕様書", "設計書", "画面設計", "基本設計", "詳細設計", "仕様", "設計")),
    ("計画書", ("計画書", "計画表", "計画")),
    ("報告書", ("報告書", "完了報告", "報告", "report")),
    ("月報・週報・日報", ("月次報告", "月報", "週報", "日報", "monthly")),
    ("手順書・マニュアル", ("手順書", "マニュアル", "手引き", "手引", "要領", "作業標準", "標準書", "manual")),
    ("規程・規則", ("規程", "規定", "規則", "細則", "ポリシー", "方針")),
    ("申請書・届", ("申請書", "申請", "届出", "届", "願", "エントリー")),
    ("精算・経費", ("経費精算", "精算書", "精算", "経費", "旅費")),
    ("予算・集計", ("予算", "売上集計", "集計", "実績", "執行状況")),
    ("一覧・台帳・名簿", ("一覧", "台帳", "名簿", "リスト", "list", "目録")),
    ("記録・点検", ("記録", "点検", "チェックリスト", "チェック表", "ログ", "履歴", "log")),
    ("案内・お知らせ", ("お知らせ", "ご案内", "案内", "通知", "告知", "連絡")),
    ("調査・検討", ("調査", "検討", "分析", "比較", "評価")),
    ("回答・依頼", ("回答", "依頼", "問い合わせ", "照会")),
    ("説明・紹介資料", ("説明資料", "会社案内", "紹介", "パンフレット", "カタログ")),
    ("図面・写真", ("図面", "写真", "図", "drawing")),
    ("様式・テンプレート", ("様式", "テンプレート", "ひな形", "雛形", "書式", "フォーマット", "template")),
]
_DOCTYPE_WORDS: list[tuple[str, str]] = sorted(((w, d) for d, ws in DOCTYPES for w in ws), key=lambda t: -len(t[0]))
DOCTYPE_ORDER = [d for d, _ in DOCTYPES]
EXT_DOCTYPE = {"eml": "メール", "msg": "メール", "jpg": "図面・写真", "jpeg": "図面・写真", "png": "図面・写真",
               "heic": "図面・写真", "dwg": "図面・写真", "dxf": "図面・写真", "jww": "図面・写真"}

# 文書の種類を言う語（番号の名前・まとまりの名前を決めるときに外す）
DOCTYPE_WORDS = {w for _d, ws in DOCTYPES for w in ws} | {
    "資料", "書類", "文書", "ファイル", "メモ", "一覧", "版", "最終", "修正", "改", "案", "確定", "原本", "コピー", "写し",
    "最新", "控え", "送付状", "表", "書", "票", "シート", "データ", "data", "メール", "re", "fw", "fwd"}
SYSTEM_EXTS = {"py", "js", "ts", "java", "c", "cpp", "h", "cs", "go", "rb", "php", "sh", "ps1", "bat", "cmd", "vbs",
               "sql", "jar", "dll", "exe", "so", "dylib", "class", "pyc", "o", "lock", "map", "wsf", "reg", "ini"}


def doctype_of(name: str, title: str | None, ext: str) -> str | None:
    s = nfkc(name).casefold()
    for w, d in _DOCTYPE_WORDS:
        if w in s:
            return d
    if title:
        t = nfkc(title).casefold()[:60]
        for w, d in _DOCTYPE_WORDS:
            if w in t:
                return d
    return EXT_DOCTYPE.get(ext)


# ------------------------------------------------------------------ 名前の語
_WORD = re.compile(r"[一-龥々〆ヶ]{2,}|[ァ-ヴー]{3,}|[A-Za-z][A-Za-z0-9]{2,}")
_STOP = {"pdf", "docx", "xlsx", "pptx", "copy", "コピー", "最新", "最終", "修正", "確定", "下書", "作業中", "承認済",
         "決裁済", "提出用", "送付", "送付済", "体裁修正", "改訂案", "一次案", "二次案", "改定", "暫定", "ver", "rev",
         "new", "old", "the", "and", "data", "file", "検索結果"}


def words_of(name: str) -> list[str]:
    stem = nfkc(name)
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", stem)
    out = []
    for w in _WORD.findall(stem):
        wl = w.casefold()
        if wl in _STOP or re.fullmatch(r"[a-z]?\d+", wl):
            continue
        out.append(w)
    return out


# ------------------------------------------------------------------ 材料
@dataclass(slots=True)
class Mat:
    fid: int
    # 組み立てのたびに作り直さない、ファイルだけで決まる値（整理案の組み立てが初めて使うときに作る）
    cache: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    comps: list[tuple[str, str]] = field(default_factory=list)   # (表示名, 鍵) 意味のあるフォルダ名の並び
    weak: bool = False             # 元の場所が弱い手がかり（archive / loose / personal の下）
    loose_root: str | None = None  # 置き場の名前（ダウンロード など）
    personal: str | None = None    # 個人のフォルダの持ち主
    # 個人由来の決め方（digger.personal.origin の source："facet"／"path"／"root"。None は個人由来でない）。
    # 実行の前の確認の「個人の資料」と同じ集合（Codex 第 27 回 中3）。置き場所の組み立てには使わず、残す設定だけが見る
    origin: str | None = None
    system: bool = False           # システム・開発用
    period: str | None = None      # 年度の値（fy:2024）。名前・本文の日付から分かるときだけ
    calendar_year: str | None = None  # 年月の明記があるときの暦年。年度に変える前の年を保つ
    period_mtime: str | None = None  # 更新日時から推した年度（年度を先にする案で、日付の分からない資料に使う）
    doctype: str | None = None
    words: list[str] = field(default_factory=list)
    ids: list[tuple[str, str]] = field(default_factory=list)      # (鍵, 表示) 番号
    case_names: list[str] = field(default_factory=list)          # 件名
    title: str | None = None
    facets: dict[str, list[tuple[str, str, float]]] = field(default_factory=dict)  # 判定の担当の性質
    facet_src: dict[tuple[str, str], str] = field(default_factory=dict)  # (性質, 値) → 判定の担当の source（決め方）
    tags: list[str] = field(default_factory=list)                 # 見せるタグ（判定の担当の tag。構成には使わない）
    tag_src: list[str] = field(default_factory=list)              # tags と同じ順の判定の担当の source（topic:body・number:fact など）
    states: list[str] = field(default_factory=list)               # 判定の担当の state（メール・読取不可・空ファイル）
    project: tuple[str, str] | None = None                        # (番号の鍵, 表示) 判定の担当の project
    project_score: float = 0.0                                    # その確からしさ（0.5 未満は要確認。"e:" は番号の無い事柄）
    party: str | None = None                                      # 相手先（判定の担当の party）
    period_label: str | None = None                               # 名前・本文から分かる期間（更新時刻からのものは入れない）
    unread: bool = False                                          # 本文を読めなかった
    body: str | None = None                                       # 本文の頭（主題を推す手がかり。topics.BODY_HEAD 文字まで）


FacetSrc = dict[int, dict[tuple[str, str], str]]   # 資料 → (性質, 値) → 判定の担当の source（決め方）


def _analyze_facets(conn: sqlite3.Connection,
                    src_out: FacetSrc | None = None) -> dict[int, dict[str, list[tuple[str, str, float]]]]:
    """判定の担当の性質を資料ごとに読む。src_out を渡せば、その読み込みの出どころの表をそこに入れる
    （読み込みごとの値。調査をまたいで共有しない。Codex 第 19 回の指摘）。"""
    try:
        from ..analyze import facets as af
    except Exception:   # 判定の担当の作業中で読めないときは仮の材料だけで進める
        return {}
    try:
        raw = af.load(conn)
    except sqlite3.Error:
        return {}
    out: dict[int, dict[str, list[tuple[str, str, float]]]] = {}
    # 同じ性質・表示名・出所の行は、今回の読み込み内だけで値を共有する。
    # ファイルごとの辞書やリストは共有しない。
    values: dict[tuple[str, str, float], tuple[str, str, float]] = {}
    sources: dict[tuple[str, str], tuple[str, str]] = {}
    for fid, lst in raw.items():
        d: dict[str, list[tuple[str, str, float]]] = {}
        src: dict[tuple[str, str], str] = {}
        for x in lst:
            pair = (x.facet, x.value)
            src[sources.setdefault(pair, pair)] = str(getattr(x, "source", "") or "")
            # 更新時刻から推した期間は、対象期間とは別の材料として分けておく（Codex 第 1 回 1 章 10）
            key = "period_mtime" if x.facet == "period" and getattr(x, "source", "") == "mtime" else x.facet
            value = (x.value, x.label, x.score)
            d.setdefault(key, []).append(values.setdefault(value, value))
        out[fid] = d
        if src_out is not None:
            src_out[fid] = src
    return out


def load(conn: sqlite3.Connection, u: Universe) -> dict[int, Mat]:
    feats: dict[int, sqlite3.Row] = {}
    try:
        for r in conn.execute("""SELECT f.id, ft.identifiers_json, e.title,
                                        substr(e.text, 1, 600) AS body FROM files f
                                 LEFT JOIN features ft ON ft.file_id=f.id LEFT JOIN extracts e ON e.file_id=f.id
                                 WHERE f.seen_gen=?""", (u.generation,)):
            feats[int(r[0])] = r
    except sqlite3.Error:
        pass
    srcs: FacetSrc = {}
    af = _analyze_facets(conn, srcs)
    fn_labels = {fold(lab or v) for d in af.values() for k in ("function", "subject") for v, lab, _s in d.get(k, [])}
    start_month = int(u.settings.get("fiscal_year_start_month", 4) or 4)
    try:
        prefix = _personal.root_prefix(get_meta(conn, "root"))   # 調査ごとに 1 回
    except sqlite3.Error:
        prefix = []
    out: dict[int, Mat] = {}
    words: dict[str, str] = {}
    folders: dict[tuple[str, str], tuple[str, str]] = {}
    for f in u.files.values():
        m = Mat(fid=f.id)
        parts = f.rel_path.split("/")[:-1]
        after_personal = False
        for comp in parts:
            kind = classify(comp)
            if after_personal:
                after_personal = False
                if kind in ("meaningful", "skip", "loose") and _NAMEY.match(nfkc(comp).casefold()) \
                        and kind != "loose":
                    m.personal = clean_folder(comp)
                    continue
            if kind == "personal":
                m.weak = True
                low = nfkc(comp).casefold()
                if low.startswith("onedrive"):
                    m.personal = m.personal or "OneDrive"
                else:
                    after_personal = True
                continue
            if kind == "system":
                m.system = True
                continue
            if kind in ("archive", "loose"):
                m.weak = True
                if kind == "loose" and m.loose_root is None and not m.comps:
                    m.loose_root = clean_folder(comp)
                continue
            if kind in ("time", "skip"):
                continue
            c = clean_folder(comp)
            if m.loose_root and not m.comps and m.personal is None and _NAMEY.match(c.casefold()) \
                    and re.fullmatch(r"[一-龥]{2,3}|[a-z][a-z.\-]{1,15}", c.casefold()) \
                    and not _business_word(c, fn_labels):
                # デスクトップ/坂本 のような、置き場の下の人の名前
                m.personal = c
                continue
            comp_key = (c, area_key(c) if not m.comps else fold(c))
            m.comps.append(folders.setdefault(comp_key, comp_key))
        # 置き場・控え・個人用のフォルダの下にあるか（そこでは部署の次の名前を持ち主と見ない）
        weak_root = m.weak or m.personal is not None
        if m.personal:
            m.weak = True
        r = feats.pop(f.id, None)
        title = r["title"] if r is not None else None
        m.title = title
        m.body = (r["body"] or None) if r is not None else None
        fx = af.get(f.id)
        if af:
            # 文書の種類・期間は判定の担当のファセットに一本化する（Codex 第 2 回 上位 9）。整理側の独自の判定は、
            # 分析がまだ無い調査（ファセットが 1 件も無い）でだけ使う
            m.doctype = _best_label((fx or {}).get("doctype"))
            periods = (fx or {}).get("period")
            m.period = _fy_of(periods, u, start_month)
            if periods and (ym := _P_YM.match(max(periods, key=lambda t: t[2])[0])):
                m.calendar_year = ym.group(1)
            m.period_mtime = _fy_of((fx or {}).get("period_mtime"), u, start_month)
        else:
            fy = f.values.get("fy") if f.values.get("fy", "_none") != "_none" else None
            if fy and (f.basis.get("fy") or {}).get("date_source") == "mtime":
                m.period_mtime = fy        # 更新日時は対象期間ではない（Codex 第 1 回 1 章 10）
            else:
                m.period = fy
                if fy and (f.basis.get("fy") or {}).get("year"):
                    m.calendar_year = str(f.basis["fy"]["year"])
            m.doctype = doctype_of(f.name, title, f.ext)
        m.words = [words.setdefault(w, w) for w in words_of(f.name)]
        if r is not None:
            for it in (loads(r["identifiers_json"], []) or []):
                if not isinstance(it, dict) or not it.get("key"):
                    continue
                if it.get("kind") == "case_name":
                    m.case_names.append(str(it.get("display") or it["key"]))
                else:
                    m.ids.append((str(it["key"]), str(it.get("display") or it["key"])))
        if f.ext in SYSTEM_EXTS:
            m.system = True
        # 読めないファイル：読むはずの種類なのに本文を読めなかったもの（パスワード付き・壊れている・文字の無い
        # スキャンなど）。画像・プログラムのように本文を読まない種類（unsupported）と空のファイルは入れない
        m.unread = f.unanalyzed is not None and f.unanalyzed not in NOT_UNREAD
        if fx:
            m.facets = fx
            m.facet_src = srcs.get(f.id, {})
            if fx.get("system"):
                m.system = True
            if fx.get("personal"):
                # 個人用・ダウンロードの置き場にあったという理由（持ち主の名前ではない）
                m.weak = True
                if not weak_root and len(m.comps) >= 2:
                    # 「営業/〈人名〉」のように部署の直下の個人のフォルダ：判定の担当が個人用と見たときだけ、
                    # 部署の次の名前が人の名前の形で業務の名前でなければ持ち主にする（値の形は決め打ちしない）
                    nm = m.comps[1][0]
                    if _PERSON_NAME.fullmatch(nfkc(nm).casefold()) and not _business_word(nm, fn_labels):
                        m.personal = nm
                        del m.comps[1:]
            if fx.get("project"):
                # 利用者が「この束は 1 つの件」と答えた行（source=user）を先に採る（第 11 回）
                v, lab, sc = max(fx["project"], key=lambda t: (m.facet_src.get(("project", t[0])) == "user", t[2]))
                m.project = (v, lab or v)
                m.project_score = sc
            # 自分の組織（発行元）は判定の担当が低い点（OWN_PARTY_SCORE 以下）で出す。相手先には使わない
            others = [t for t in fx.get("party", []) if t[2] > OWN_PARTY_SCORE]
            if others:
                m.party = max(others, key=lambda t: t[2])[1]
            for v, lab, _sc in sorted(fx.get("period", []), key=lambda t: -t[2]):
                if lab and "更新時刻" not in lab:
                    m.period_label = lab
                    break
            tg = sorted(fx.get("tag", []), key=lambda t: -t[2])
            m.tags = [lab or v for v, lab, _sc in tg]
            m.tag_src = [m.facet_src.get(("tag", v), "") for v, _lab, _sc in tg]
            m.states = [lab or v for v, lab, _sc in fx.get("state", [])]
        m.origin = _personal.origin(f.rel_path, prefix,
                                    private_facet=any(v == "private" for v, _l, _s in (fx or {}).get("personal", []))).source
        out[f.id] = m
    return out


def _best_label(vals: list[tuple[str, str, float]] | None) -> str | None:
    if not vals:
        return None
    v, lab, _sc = max(vals, key=lambda t: t[2])
    return lab or v


_P_FY = re.compile(r"FY(\d{4})$")
_P_YM = re.compile(r"(\d{4})-(\d{2})")
_P_HQ = re.compile(r"(\d{4})-[HQ]\d$")
_P_Y = re.compile(r"(\d{4})$")


def _fy_of(vals: list[tuple[str, str, float]] | None, u: Universe, start_month: int) -> str | None:
    """判定の担当の period（FY2025・2025-04・2025-H1・2025）→ 整理案で使う年度の値（fy:2025）。
    年だけの表記（2026）は年度に直さず、暦年の値（cy:2026）として扱う（年だけで月を決めない）。"""
    if not vals:
        return None
    v, _lab, _sc = max(vals, key=lambda t: t[2])
    m = _P_FY.match(v) or _P_HQ.match(v)
    if m:
        fy = int(m.group(1))
    elif (m := _P_YM.match(v)):
        y, mo = int(m.group(1)), int(m.group(2))
        fy = y if mo >= start_month else y - 1
    elif (m := _P_Y.match(v)):
        key = f"cy:{m.group(1)}"
        u.labels.setdefault(("fy", key), f"{m.group(1)}年")
        return key
    else:
        return None
    key = f"fy:{fy}"
    u.labels.setdefault(("fy", key), f"{fy}年度")
    return key


def _business_word(name: str, labels: set[str]) -> bool:
    """「デスクトップ/経理」の「経理」のような業務の名前は、人の名前として扱わない（Codex 第 2 回 2 章）。
    業務の名前かどうかは、判定の担当が付けた大分類・主題の名前に含まれるかで決める（整理側で語彙を持たない）。"""
    t = fold(name)
    return len(t) >= 2 and any(t in lab for lab in labels)


def has_analyze_facets(mats: dict[int, Mat]) -> bool:
    return any(m.facets for m in mats.values())


def facet_values(m: Mat, facet: str) -> list[tuple[str, str, float]]:
    return m.facets.get(facet, [])


def describe_comp(kind: str) -> str:
    return {"archive": "古い・控えのフォルダ", "loose": "置き場のフォルダ", "personal": "個人のフォルダ"}.get(kind, "")


def any_of(xs: Any) -> bool:
    return bool(xs)
