"""ファイルごとの性質（ファセット）を作る：文書の種類・相手先・期間・案件・部署・タグ・個人用・開発用。

結果は facets.write で台帳の file_facets に書く（pipeline.run）。群の名前（naming.py）もこの結果を使う。

- 文書の種類（doctype）：名前 → 題名 → 本文の最初の行 → 様式の項目名の順に辞書（textkit.DOCTYPES）で当てる。
  メール（.eml/.msg）は「メール」（件名の「見積お願いします」を見積書にしない）。画像は「写真・画像」。
- 相手先（party）：法人格（株式会社・㈱…）か敬称（様・御中・殿）の付いた名詞のまとまり。敬称・法人格を除いて寄せる
  （青嵐運送様／㈱青嵐運送 → 青嵐運送）。人の名前（形態素解析で人名と分かるもの）と部署名は相手先にしない。
  一度見つけた相手先は、ほかのファイルの名前・題名に裸で出ていても付ける（低めの確からしさ）。
- 期間（period）：名前 → フォルダ名 → 題名に書かれた対象期間（textkit.find_periods）。どれも無いときだけ
  更新時刻の年月を source="mtime"、低い確からしさで付ける。
- 案件（project）：役割が案件の番号（PJ- など、「案件番号」の後ろ）を持つ群。請求・見積・注文などの番号は number。
- タグ（tag）：名前・題名・本文の冒頭の名詞のまとまりから 1〜4 語の複合語を候補にし、文書頻度（IDF）、
  入れ子の語の抑制（C-value）、左右の語の多様さで選ぶ。汎用語・敬称・人名・英字の識別子は使わない。
  タグの kind（party／doctype／topic／number）は source に "kind:場所" で書く。
- 本文は「読めて中身を信用できる」ものだけを根拠にする（警告なし、文字の割合が十分、定型行を除いた後に十分な量）。
"""
from __future__ import annotations

import math
import re
import sqlite3
import sys
from array import array
from collections import Counter, defaultdict
from functools import lru_cache
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Iterator

from . import _diag, affinity, ask, case, jatext, nonbusiness, orgtopics, partyalias, recurring, sensitive, similarity, subject, textkit, topics
from .common import Group, release_memory
from .facets import Facet
from ..ledger import dumps, set_meta
from .features import FileFeat, iter_heads
from .normalize import GENERIC_WORDS, nfkc, remove_spans

HEAD_CHARS = 1500          # タグに使う本文の冒頭の長さ
SHEET_HEAD_CHARS = 600     # 表の見出しのあたりの長さ
PARTY_HEAD_CHARS = 400     # 相手先を探す本文の冒頭の長さ
# 役所・団体の名前（find_orgs）を探す場所を広げる（第 14 回。dev で発行元の省庁が付かない分。第 20 回で切り替えを畳んだ）：
#  - 本文を性質の根拠にしない文書（数字の多い表・PDF）の頭の行と、定型として除いた行（問い合わせ先の欄）
#  - 名前のすぐ後ろに付いた役職・敬称（「○○庁長官 殿」）を外してから見る
#  - フォルダ名そのものが役所・団体の名前（「共有/○○省/…」）なら、その下のファイルの相手先の候補にする
ORG_EXTRA_CHARS = 200
# 採用済み（旧 ORG_SHORT_LINES）：本文の頭 ORG_LINES_CHARS 字の、短い行（ORG_LINE_MAX 字まで）に出る名前も見る（発行元の行）
ORG_LINES_CHARS = 3000
ORG_LINE_MAX = 30
ORG_LINES_MAX = 5
MAX_TAGS = 4
VECTOR_TERMS = 20

# タグにしない語（汎用語・作業の語・様式の項目名によく出る語）。比較は textkit.fold の後
STOP_TAGS = {textkit.fold(w) for w in (
    "確認", "記録", "管理", "資料", "一覧", "データ", "data", "新規", "コピー", "案内", "評価", "サービス", "対応",
    "作成", "変更", "修正", "最新", "最終", "版", "用", "等", "件", "内容", "対象", "結果", "社内", "社外", "全体",
    "会議名", "担当", "担当者", "氏名", "名前", "日付", "日時", "金額", "合計", "小計", "備考", "項目", "名称", "住所",
    "電話", "電話番号", "番号", "所属", "部署", "役職", "件名", "宛先", "差出人", "ページ", "様式", "書式", "雛形",
    "テンプレート", "フォーム", "シート", "表", "一式", "その他", "以上", "以下", "について", "関係", "関連", "各種",
    "情報", "状況", "予定", "実績", "報告", "連絡", "依頼", "申請", "提出", "送付", "受領", "回答", "質問", "お知らせ",
    "ご案内", "お願い", "検討", "打合せ", "打ち合わせ", "会議", "資料集", "メモ", "下書き", "原稿", "控え", "写し",
    "本文", "添付", "別紙", "参考", "参考資料", "補足", "概要", "詳細", "説明", "目次", "表紙", "はじめに", "まとめ",
    "年度", "年", "月", "日", "時", "分", "上期", "下期", "期", "第", "回", "号", "令和", "平成", "昭和", "月次", "週次",
    "年次", "当月", "前月", "今月", "来月", "本日", "今回", "前回", "次回", "株式会社", "有限会社", "御中", "様", "殿",
    "各位", "弊社", "当社", "御社", "貴社", "当方", "先方", "皆様", "お客様", "ご担当者", "担当者様", "部", "課", "室",
    "リスト", "一覧表", "フォルダ", "フォルダー", "ファイル", "データ", "電子データ", "プログラム", "オンライン", "メール",
    "メールアドレス", "アドレス", "システム", "プロジェクト", "手続", "手続き", "所定様式", "定例", "発表", "研究", "地域",
    "依頼者", "有効期限", "希望期間", "期間", "期限", "場所", "時間", "方法", "理由", "目的", "背景", "課題", "問題",
    "今後", "現状", "全社", "部門", "組織", "会社", "企業", "個人", "本人", "自分", "各自", "全員", "関係者", "対応時間",
    "調査", "業務", "相手方", "当事者", "委託先", "従業員", "従業者", "記載内容", "前年同月", "処理内容", "決定方法",
    "時間単位", "リスク", "編集", "海外", "国内", "学校", "書類", "文書", "様式集", "記入要領", "作業場所", "作成時間", "共通", "全般", "一般", "基本", "標準", "必要事項", "再提出", "提出物", "修正案", "毎年更新", "回収", "記入例", "記入欄", "注意事項",
    "留意事項", "連絡先", "問合せ先", "問い合わせ先", "お問い合わせ", "送付先", "提出先", "提出期限", "締切", "受付", "人日", "件数", "手順", "発行日", "提出日", "作成日", "記入日", "申請日",
    "file", "document", "sheet", "page", "copy", "new", "final", "draft", "test", "sample", "temp",
)} | {textkit.fold(w) for w in GENERIC_WORDS}

# 業務の分野・部署の語（フォルダ名から部署を取るとき）
DEPT_WORDS = ("総務", "人事", "労務", "人事労務", "経理", "財務", "会計", "営業", "販売", "企画", "経営企画", "広報",
              "法務", "知財", "情報システム", "システム", "開発", "研究", "研究開発", "製造", "生産", "品質", "品質管理",
              "購買", "調達", "物流", "資材", "設計", "技術", "施設", "安全", "衛生", "安全衛生", "監査", "内部監査",
              "秘書", "管理", "マーケティング", "カスタマーサポート", "サポート", "業務", "庶務", "教育", "研修")
_DEPT_SUFFIX = re.compile(r"(本部|事業部|部門|部|課|室|係|グループ|チーム|センター|課室)$")
_NUM_PREFIX = re.compile(r"^[\s0-9０-９_.\-、)）(（\[\]]+")
_PERSONAL = {"個人": "private", "私用": "private", "private": "private", "personal": "private", "プライベート": "private",
             "自分用": "private", "my documents": "private",
             "一時": "temp", "tmp": "temp", "temp": "temp", "作業用": "temp", "作業中": "temp", "ゴミ": "temp",
             "ごみ": "temp", "trash": "temp", "download": "download", "downloads": "download",
             "ダウンロード": "download"}
from ..personal import PRIVATE_WORDS as _SHARED_PRIVATE  # noqa: E402  個人用のフォルダの語は共通（Codex 第 26 回 高2）
_PERSONAL.update({w: "private" for w in _SHARED_PRIVATE})
from .. import personal as _shared  # noqa: E402  同期フォルダ・持ち主の名前の判定も共通（Codex 第 27 回 中3）
# 個人の同期フォルダ（OneDrive の個人用。共有のライブラリは「〈組織名〉/〈サイト〉 - ドキュメント」の形で、ここには当たらない）と
# 端末のデスクトップ
_PERSONAL_SYNC = re.compile(r"^(onedrive(\s*[-－–]\s*.+)?|デスクトップ|desktop)$")
# OS・クラウドの既定のフォルダ名（持ち主の名前にしない。第 25 回）。NFKC＋小文字で比べる
_OS_DEFAULT_DIR = re.compile(
    r"^(デスクトップ|desktop|ドキュメント|documents?|my documents|書類|ダウンロード|downloads?|ピクチャ|pictures?|"
    r"画像|ビデオ|videos?|ミュージック|music|onedrive(\s*[-－–]\s*.+)?|dropbox|google\s*drive|マイドライブ|my\s*drive|"
    r"icloud(\s*drive)?|box|新しいフォルダー?(\s*\(\d+\))?|new folder(\s*\(\d+\))?|新規フォルダー?.*)$")
_CLOUD_SYNC = re.compile(r"^onedrive\s*[-－–]\s*.+$")


def personal_owner(rel_path: str, person_dirs: set[str]) -> str | None:
    """個人の置き場の持ち主の名前（第 25 回。facet owner）。部署の下の個人の置き場（T4）はそのフォルダ名。
    最上位などの個人用のフォルダ（「個人」「私用」「デスクトップ」）は、その直下のフォルダ名が OS・クラウドの既定の名前で
    なければそれ。組織の OneDrive（「OneDrive - 〈組織名〉」）の中は、ひとりの置き場で、組織名は持ち主でないので出さない。
    決まらなければ None。"""
    comps = rel_path.split("/")[:-1]
    for i in range(2, len(comps) + 1):   # いちばん浅いもの（「営業/chida/memo」の memo は chida の中の置き場）
        if "/".join(comps[:i]) in person_dirs:
            return nfkc(comps[i - 1]).strip()
    for i, comp in enumerate(comps):
        low = nfkc(comp).strip().lower()
        if _CLOUD_SYNC.match(low) or _shared.is_sync_dir(comp):
            return None
        if _PERSONAL.get(low) == "private" or low in ("デスクトップ", "desktop"):
            if i + 1 < len(comps):
                nxt = nfkc(comps[i + 1]).strip()
                if nxt and not _OS_DEFAULT_DIR.match(nxt.lower()) and nxt.lower() not in _PERSONAL and _shared.owner_name(nxt):
                    return nxt
            return None
    return None


PERSONAL_LABEL = {"private": "個人用のフォルダ", "temp": "一時・作業用のフォルダ", "download": "ダウンロードのフォルダ"}

# 番号の役割（英字の頭・直前の項目名）
_ROLE_PREFIX = {"PJ": "project", "PRJ": "project", "PJT": "project", "PROJ": "project", "PRJCT": "project",
                "INV": "invoice", "IV": "invoice", "SEI": "invoice", "BILL": "invoice",
                "EST": "estimate", "QT": "estimate", "QUO": "estimate", "MT": "estimate", "MITSU": "estimate",
                "PO": "order", "ORD": "order", "OD": "order", "SO": "order", "JO": "order", "HO": "order",
                "CT": "contract", "CNT": "contract", "CON": "contract", "KY": "contract", "AGR": "contract",
                "DN": "delivery", "DLV": "delivery", "MTG": "meeting"}
_ROLE_WORDS = (("project", ("案件", "工事", "プロジェクト", "業務番号", "PJ")),
               ("invoice", ("請求",)), ("estimate", ("見積",)), ("order", ("注文", "発注", "受注")),
               ("contract", ("契約",)), ("delivery", ("納品",)), ("meeting", ("会議",)))
ROLE_LABEL = {"project": "案件番号", "invoice": "請求番号", "estimate": "見積番号", "order": "注文番号",
              "contract": "契約番号", "delivery": "納品番号", "meeting": "会議番号", "number": "番号"}

# 様式の項目名から分かる文書の種類（項目名の 2 つ以上が当たるとき）
_LABEL_DOCTYPE = {
    "議事録": ("出席者", "参加者", "議題", "決定事項", "次回", "会議名", "場所", "記録者", "議事"),
    "見積書": ("見積金額", "御見積金額", "有効期限", "見積有効期限", "納期", "単価", "数量"),
    "請求書": ("請求金額", "ご請求金額", "お支払期限", "振込先", "支払期限", "単価", "数量"),
    "精算書": ("精算金額", "交通費", "経路", "立替", "精算", "申請者", "利用区間"),
    "申請書": ("申請者", "申請日", "承認者", "理由", "期間"),
    "報告書": ("報告者", "報告日", "所感", "成果", "訪問先"),
}

_IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "heic", "bmp", "tif", "tiff", "webp"}
_MAIL_EXTS = {"eml", "msg"}


@dataclass(slots=True)
class FileDesc:
    facets: list[Facet] = field(default_factory=list)
    doctype: str | None = None
    doctype_word: str | None = None   # タグに使う表記（「経費精算書」）
    party: str | None = None          # 寄せた名前
    party_label: str | None = None
    tags: list[tuple[str, str]] = field(default_factory=list)   # (語, kind)
    tag_where: dict[str, str] = field(default_factory=dict)     # 語 → 取った場所（name／title／body）
    vector: dict[str, float] = field(default_factory=dict)      # 語 → 重み（タグの候補。話題のまとまりに使う）
    period: str | None = None
    trusted_body: bool = False


@dataclass
class _Cand:
    weight: float = 0.0
    tf: int = 0
    where: str = ""


def id_role(display: str, before: str = "") -> str:
    """番号の役割：英字の頭（PJ-・INV-…）か、直前の項目名（「案件番号」「請求番号」…）。分からなければ number。"""
    head = re.match(r"[A-Za-z]+", display or "")
    if head and head.group(0).upper() in _ROLE_PREFIX:
        return _ROLE_PREFIX[head.group(0).upper()]
    b = nfkc(before)[-12:]
    best = ("number", -1)
    for role, words in _ROLE_WORDS:
        for w in words:
            i = b.rfind(w)
            if i > best[1]:
                best = (role, i)
    return best[0]


def body_trusted(text: str, min_share: float = 0.4) -> bool:
    """本文を性質の根拠にしてよいか：文字（漢字・かな・英字）が 40 字以上で、空白以外の 4 割以上（表は 15%）。"""
    s = re.sub(r"\s+", "", text or "")
    if not s:
        return False
    letters = sum(1 for c in s if c.isalpha())
    return letters >= 40 and letters >= min_share * len(s)


# 定型の段落（注意書き・振込先・個人情報の取扱い・免責・問い合わせ先・署名）。その文書が何かを表さないので、タグ・主題の材料にしない
_BOILER_HEAD = re.compile(r"(個人情報の(?:取扱|取り扱|保護)|プライバシー|免責|注意事項|ご注意|お問い?合わせ|問合せ|お振込|振込先|"
                          r"振込口座|お支払先|商標|著作権|copyright|無断(?:転載|複製)|守秘|機密保持)", re.I)
_BOILER_LINE = re.compile(r"^(?:[※＊*]|注[)）:：]|tel|fax|e-?mail|〒|https?://)|[\w.+-]+@[\w-]+\.|(?:TEL|FAX|Tel)[:：\s]?\d"
                          r"|銀行.{0,12}(?:支店|営業部)|(?:普通|当座)\s*(?:預金)?\s*\d{5,}", re.I)
_HEADING_MAX = 25


def _is_heading(ln: str) -> bool:
    return len(ln) <= _HEADING_MAX and not re.search(r"[。．]$", ln) and "\t" not in ln


def _head(text: str, boiler: set[int], min_line: int, n: int, skipped: list[str] | None = None) -> str:
    """本文の頭（定型の段落・行を除く）。skipped を渡すと、除いた行をそこに足す。"""
    out: list[str] = []
    size = 0
    skipping = False
    for raw in (text or "").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        nl = similarity.norm_line(ln)
        if boiler and len(nl) >= min_line and similarity.line_hash(nl) in boiler:
            if skipped is not None:
                skipped.append(ln)
            continue
        if _BOILER_HEAD.search(ln):
            # 見出し（短い行）なら次の見出しまで飛ばす。文の中なら、その行だけ飛ばす
            skipping = _is_heading(ln)
            if skipped is not None:
                skipped.append(ln)
            continue
        if skipping:
            if _is_heading(ln):
                skipping = False
            else:
                if skipped is not None:
                    skipped.append(ln)
                continue
        if _BOILER_LINE.search(ln):
            if skipped is not None:
                skipped.append(ln)
            continue
        out.append(ln)
        size += len(ln)
        if size >= n:
            break
    return nfkc("\n".join(out))[:n]


# 機器・取り込みが付けた名前（「SCAN_20250715_0001」「FAX_…」「IMG_1234」）：日付・連番を除くと機器の語だけが残る。
# 中身を表さないので、分野・主題の語と名前の句にしない（タグには残す。参照もどこから来たかをタグにする）（第 25 回）
_DEVICE_NAME = re.compile(r"^(?:scan(?:ned)?|fax|img|image|dsc[nf]?|dcim|pxl|cimg|mvimg|photo|screenshot|"
                          r"スキャン|スクリーンショット|ファクス|ファックス)[\s\d()（）]*$")


def _name_text(f: FileFeat) -> str:
    """名前から拡張子・版・日付・番号を除いたもの（区切りは空白に）。"""
    ni = f.name_info
    s = remove_spans(ni.norm, ni.versions + ni.dates + ni.ids)
    s = re.sub(r"[_\-~〜.+]+", " ", s).strip()
    return s


def _device_name(s: str) -> bool:
    return bool(s) and _DEVICE_NAME.fullmatch(nfkc(s).lower()) is not None


# 機器・取り込みの置き場（どこから来たかの名前）。小さな組み込みの一覧（第 25 回）
_INTAKE_DIR = re.compile(r"^(?:\d+[_\s.\-]*)?(?:スキャン|scans?|スキャンデータ|fax|fax受信|ファクス|ファクス受信|ファックス|"
                         r"ファックス受信|複合機|受信|受信フォルダ|inbox|メール添付|添付|添付ファイル|attachments?|"
                         r"取り込み|取込|import|ダウンロード|downloads?)$")


def _intake_dir(comp: str) -> bool:
    return _INTAKE_DIR.fullmatch(nfkc(comp).strip().lower()) is not None


def _blank_intake(f: FileFeat, trusted_body: bool) -> bool:
    """機器の名前で、題名も読める本文も無く、取り込みの置き場（か最上位）にあるファイル：手がかりが何も無い。"""
    if trusted_body or f.title:
        return False
    if not _device_name(re.sub(r"[_\-~〜.+]+", " ", remove_spans(f.name_info.norm, f.name_info.dates)).strip()):
        return False
    comps = f.rel_path.split("/")[:-1]
    # 括弧・番号の頭を外した名前（「【ＦＡＸ受信】」）でも見る（Codex 第 27 回 低 1）
    return not comps or _intake_dir(comps[-1]) or _intake_dir(orgtopics.clean(comps[-1]))


# ------------------------------------------------------------------ 相手先
_LEGAL_TOKS = {x for x in textkit.LEGAL_FORMS if re.fullmatch(r"[一-鿿ァ-ヺA-Z]+", x)}
_LEGAL_PREFIXES = {x[:k] for x in _LEGAL_TOKS for k in range(0, len(x) + 1)}   # 法人格の頭の部分（_merge_legal の速い道）
_LEGAL_ABBR = re.compile(r"\((?:株|有|合)\)")
_HONOR_TOKS = {"様", "御中", "殿", "さま"}
_NOT_PARTY = {textkit.fold(w) for w in ("各位", "皆様", "お客", "お客様", "ご担当者", "担当者", "担当", "関係者",
                                          "社員", "従業員", "職員", "会員", "利用者", "取引先", "お取引先", "得意先",
                                          "株主", "保護者", "受講者", "参加者", "応募者", "申請者", "上長", "所属長",
                                          "代表取締役", "代表者", "社長", "部長", "課長", "係長", "主任")}


# ローマ字の人の名前の形（子音＋母音の音節と「n」だけでできた 1〜2 語。「ikeda」「Tanaka_K」）
_ROMAJI_SYL = r"(?:(?:ky|gy|sh|ch|ny|hy|my|ry|by|py|ts|j|f|[kgsztdnhbpmyrw])?[aiueo]{1,2}|n)"
_ROMAJI_NAME = re.compile(rf"{_ROMAJI_SYL}{{2,7}}(?:[._\- ]?{_ROMAJI_SYL}{{2,7}}|[._\- ][a-z])?", re.I)


def person_folders(files: dict[int, FileFeat]) -> set[str]:
    """部署などの下にある個人の置き場（T4）：ローマ字の人の名前の形のフォルダで、次のどちらかの裏づけがあるもの。
    - 同じ名前のフォルダが別の親の下にもある（「個人/ikeda」と「営業/ikeda」）。
    - 中が雑多（直下と配下のファイルの名前キーが 3 つ以上で、同じ名前キーが半分に届かず、種類（表・文書・発表など）が 2 つ以上）。
    返すのはそのフォルダのパス（最上位は含めない。最上位の個人のフォルダは別の印）。"""
    by_dir: dict[str, list[FileFeat]] = defaultdict(list)
    parents_of: dict[str, set[str]] = defaultdict(set)
    for f in files.values():
        comps = f.rel_path.split("/")[:-1]
        for i in range(1, len(comps)):
            c = nfkc(comps[i]).strip()
            if _ROMAJI_NAME.fullmatch(c) and len(c) >= 4:
                path = "/".join(comps[:i + 1])
                by_dir[path].append(f)
                parents_of[c.lower()].add("/".join(comps[:i]))
    out: set[str] = set()
    for path, fs in by_dir.items():
        name = nfkc(path.rsplit("/", 1)[1]).strip().lower()
        if len(parents_of[name]) >= 2:
            out.add(path)
            continue
        keys = Counter(f.name_info.key for f in fs)
        fams = {f.family for f in fs}
        if len(keys) >= 3 and keys.most_common(1)[0][1] * 2 < len(fs) and len(fams) >= 2:
            out.add(path)
    return out


def _person_folder_of(rel_path: str, dirs: set[str]) -> str | None:
    if not dirs:
        return None
    comps = rel_path.split("/")[:-1]
    for i in range(len(comps), 1, -1):
        p = "/".join(comps[:i])
        if p in dirs:
            return p
    return None


def _not_party_name(key: str) -> bool:
    """相手先の名前にしない語（T5・T6）：文書の種類の語で始まるもの（「御見積書」「御見積書在中」）と、番号・記号だけのもの。"""
    k = nfkc(key).strip()
    if re.fullmatch(r"[A-Za-z]{0,3}[0-9\W_]+", k):
        return True
    hit = textkit.doctype_of(k)
    return hit is not None and k.startswith(hit[1])


def _clean_party(toks: list[jatext.Tok], strong: bool = False) -> str | None:
    """名詞のまとまりから相手先の名前を取り出す。strong は組織である証拠（法人格・「御中」・相手先の欄）が付いていること：
    そのときは辞書にある 1 語・短い語の名前も取る（「株式会社ニトリ」「仮想会 御中」。独立レビュー perturb_check 2 回目）。"""
    strong = strong
    # 前に付いた文書の種類・汎用語を落とす（「請求書青嵐運送」→「青嵐運送」）
    while toks and (textkit.fold(toks[0].surface) in STOP_TAGS or textkit.doctype_of(toks[0].surface)
                    or toks[0].pos in ("接尾", "接頭")):
        toks = toks[1:]
    while toks and toks[-1].pos == "接頭":
        toks = toks[:-1]
    if not toks:
        return None
    if all(t.sub == "人名" for t in toks if t.pos == "固有名詞") and any(t.sub == "人名" for t in toks) \
            and not (strong and toks[-1].sub != "人名"):
        return None   # 人の名前（法人格・御中が付き、人名の後ろに語が続くもの「若松会」は組織）
    s = "".join(t.surface for t in toks)
    if any(_DEPT_SUFFIX.search(t.surface) for t in toks) or re.search(r"(長|官|担当|担当者|者|員|代表|人)$", s):
        return None
    if not strong and len(s) <= 3 and all(t.pos == "名詞" for t in toks):
        return None   # 「工業」「バス」「法規」のような一般の語だけ
    if not strong and len(toks) == 1 and toks[0].pos == "名詞" and not toks[0].oov:
        return None   # 「タクシー」のような一般の語 1 つ
    if re.search(r"(法|法律|規則|令|条例|要綱|基準|制度)$|及び|に関する|について", s):
        return None   # 法令の名前・文の切れ端
    if re.search(r"(研修会|説明会|講習会|検討会|会議|大会|研修|講習|部署)$", s):
        return None   # 催し・部署の呼び方（「社会福祉法人指導監査担当者研修会」の「法人」の後ろ）
    half = len(s) // 2
    if len(s) % 2 == 0 and s[:half] == s[half:]:
        return None   # 「地方地方」
    if textkit.fold(re.sub(r"[A-Za-z0-9]+$", "", s)) in _NOT_PARTY:
        return None   # 「応募者B」「担当者2」（人の呼び方に記号を付けたもの。第 11 回）
    if _DEPT_SUFFIX.search(s) or textkit.fold(s) in _NOT_PARTY or textkit.fold(s) in STOP_TAGS:
        return None
    if len(s) < 2 or len(s) > 24 or re.fullmatch(r"[0-9\W_]+", s) or textkit.doctype_of(s, at_end_only=True):
        return None
    if re.search(r"[a-z]", s) and not re.search(r"[一-鿿ァ-ヺ]", s):
        return None   # 英小文字だけの語（コードの語）
    return s


_ORG_SUFFIX = re.compile(r"(省|庁|局|署|委員会|審議会|調査会|協議会|協会|機構|公社|連合会|組合|大学|研究所|事務所|"
                         r"県|府|都|道庁|市役所|区役所|町役場|村役場)$")


def find_orgs(text: str, limit: int = 300) -> list[tuple[str, float]]:
    """役所・団体の名前（「○○省」「○○労働局」「○○調査会」）。法人格も敬称も付かないもの。"""
    out: list[tuple[str, float]] = []
    for run in jatext.noun_runs(nfkc(text or "")[:limit]):
        toks = [t for t in run if t.pos != "接頭"]
        while len(toks) > 1 and toks[-1].surface in _ORG_TITLE_WORDS:
            toks = toks[:-1]   # 「○○庁長官」「○○省大臣」の役職
        s = _ORG_LEAD.sub("", "".join(t.surface for t in toks))   # 「令和7年度デジタル庁」の「年度」の残り
        m = _ORG_SUFFIX.search(s)
        if not (3 <= len(s) <= 16 and m) or s.endswith("部署") or _HAS_DIGIT.search(s) or re.search(r"[a-z]", s) \
                or textkit.fold(s) in STOP_TAGS:
            continue
        if re.search(r"(都道府県|道府県|市町村|地方公共団体|関係省庁|各省庁|各府省|府省)", s):
            continue
        head = s[:m.start()]
        # 「事務所」「担当部署」「管轄局」「衛生委員会」のような一般の呼び方は、団体の名前ではない
        if len(head) < 2 or _ORG_GENERIC_HEAD.match(head) or textkit.fold(head) in STOP_TAGS \
                or head in _ORG_GENERIC_WORDS or _ORG_GENERIC_TAIL.search(head):
            continue
        out.append((s, 0.55))
    return out


# 書類を表す語尾（文書の種類の一般の決まり。名前の書類の複合語のタグ _name_tags）。語尾は書類一般のもので、データに固有の語ではない
_DOC_SUFFIX = re.compile(r"(記録|票|簿|表|書|一覧|台帳|リスト|帳|明細|報告|計画|要領|規程|手順|マニュアル)$")
_DOC_SUFFIX_BARE = {"記録", "票", "簿", "表", "書", "一覧", "台帳", "リスト", "帳", "明細", "報告", "計画", "要領", "規程",
                    "手順", "マニュアル", "文書", "資料", "書類", "様式", "届", "届出書"}


def doctype_by_suffix(text: str) -> str | None:
    """名前・題名の終わりの名詞のまとまりが書類の語尾（〜記録・〜票・〜簿・〜表・〜書・〜一覧）で終わるとき、その句を種類とする
    （「点検記録」「面接評価票」「備品台帳」）。終わりから 2 つ目のまとまりまで見る（後ろに人の名前・「控」が付くもの）。"""
    runs = jatext.noun_runs(nfkc(text or "")[-60:])
    for run in runs[-2:][::-1]:
        toks = [t for t in run if t.pos != "接頭" and t.sub != "人名"]
        while toks and (toks[-1].pos == "数" or _HAS_DIGIT.search(toks[-1].surface)):
            toks = toks[:-1]
        if not toks or not _DOC_SUFFIX.search(toks[-1].surface):
            continue
        w = toks[-1].surface
        i = len(toks) - 1
        # 語尾だけ・短い語（「表」「記録」）は前の語を付けて句にする（「点検」+「記録」）。6 字までは前の語も付ける（「面接評価票」）。3 語まで
        while i > 0 and len(toks) - i < 3 and (len(w) <= 2 or w in _DOC_SUFFIX_BARE
                                               or len(toks[i - 1].surface) + len(w) <= 6):
            i -= 1
            w = toks[i].surface + w
        if w in _DOC_SUFFIX_BARE or not (2 <= len(w) <= 12) or re.search(r"[a-z0-9]", w):
            return None
        return w
    return None


_ORG_TITLE_WORDS = {"長官", "大臣", "局長", "署長", "所長", "知事", "市長", "町長", "村長", "区長", "会長", "理事長",
                    "学長", "総長", "委員長", "殿", "御中", "宛", "宛て", "あて"}
_ORG_HINT = re.compile(r"[省庁局署県府都]|委員会|審議会|調査会|協議会|協会|機構|公社|連合会|組合|大学|研究所|事務所|役所|役場")
_ORG_LEAD = re.compile(r"^(年度|年|月|日|回|号|第|次)+")
_ORG_GENERIC_HEAD = re.compile(r"^(同一|申出|所管|管轄|担当|当該|関係|各|同|本|当|貴|弊|下記|上記|前記|その他|主管|所轄|指定)")
_ORG_GENERIC_WORDS = {"事務", "労働", "衛生", "安全衛生", "計画", "運営", "推進", "検討", "評価", "審査", "選考", "実行",
                      "組織", "部署", "担当部", "研修", "地域", "地方", "国", "県", "市", "町", "村"}
# 頭が催し・人の呼び方で終わるもの（「○○担当者研修事務所」のように、名前でなく催しや役目の説明）
_ORG_GENERIC_TAIL = re.compile(r"(研修|担当者|説明会|講習|会議)$")


def _merge_legal(toks: list[jatext.Tok]) -> list[jatext.Tok]:
    """形態素で分かれた法人格（「弁護士」「法人」）を 1 語にする。"""
    out: list[jatext.Tok] = []
    i = 0
    while i < len(toks):
        if toks[i].surface not in _LEGAL_PREFIXES:
            out.append(toks[i])   # 法人格の頭になれない語（ほとんどの語。毎回つないで比べない。第 28 回）
            i += 1
            continue
        for w in (3, 2):
            if i + w <= len(toks) and "".join(t.surface for t in toks[i:i + w]) in _LEGAL_TOKS:
                out.append(jatext.Tok("".join(t.surface for t in toks[i:i + w]), "名詞"))
                i += w
                break
        else:
            out.append(toks[i])
            i += 1
    return out


_ALNUM_TOK = re.compile(r"[A-Za-z0-9]+")
_LEGAL_HINT = re.compile(r"株式会社|有限会社|合同会社|合資会社|合名会社|㈱|\((?:株|有|合)\)|法人")


def _merge_alnum(toks: list[jatext.Tok]) -> list[jatext.Tok]:
    """形態素で英字と数字に切れた英数字の名前（「KX2KQ」→「KX」「2」「KQ」、「K8VMF」）を 1 語にする（独立レビュー
    perturb_check・Codex 第 5 回 中 4）。間に空白の無い英数字の並びで、英字と数字の両方を含むものだけ。"""
    out: list[jatext.Tok] = []
    i = 0
    while i < len(toks):
        j = i
        while j < len(toks) and _ALNUM_TOK.fullmatch(toks[j].surface):
            j += 1
        if j - i >= 2:
            w = "".join(t.surface for t in toks[i:j])
            if re.search(r"[A-Za-z]", w) and re.search(r"\d", w):
                out.append(jatext.Tok(w, "固有名詞"))
                i = j
                continue
        out.append(toks[i])
        i += 1
    return out


def find_parties(text: str) -> list[tuple[str, float]]:
    """文字列の中の相手先（表示用の名前, 確からしさ）。敬称（様・御中）は相手を指すので強く、法人格だけのものは
    発行元（自分の会社）の署名のこともあるので弱め。文書の後ろのほうに出るものは少し下げる（宛名は上に書く）。"""
    return [(nm, sc) for nm, sc, _r in find_parties_roles(text)]


def find_parties_roles(text: str, once: bool = False) -> list[tuple[str, float, str]]:
    """find_parties と同じ。3 つ目は書かれ方：to＝敬称（様・御中・殿）つき（宛名。受け取る側）、legal＝法人格だけ。
    once：語の分け方の結果を覚えない（一度しか見ない本文の頭・終わり。10 万件のメモリ）。"""
    s = nfkc(text or "")
    if not s:
        return []
    s = _LEGAL_ABBR.sub("株式会社", s)
    toks = _merge_legal(list(jatext.tokens_once(s) if once else jatext.tokens(s)))
    toks = _merge_alnum(toks)
    out: list[tuple[str, float, str]] = []
    n = len(toks)

    def place(i: int) -> float:
        return 1.0 - 0.25 * (i / n) if n > 30 else 1.0
    for i, t in enumerate(toks):
        surf = t.surface
        if surf in _LEGAL_TOKS or surf == "㈱":
            # 後ろの名詞のまとまり（株式会社青嵐運送）か、前のまとまり（青嵐運送株式会社）
            j = i + 1
            run: list[jatext.Tok] = []
            while j < n and toks[j].pos in ("名詞", "固有名詞", "接尾", "接頭") and toks[j].surface not in _LEGAL_TOKS \
                    and toks[j].surface not in _HONOR_TOKS:
                run.append(toks[j])
                j += 1
            if not run and (i == 0 or toks[i - 1].pos not in ("名詞", "固有名詞", "接尾")):
                j2 = j
                while j2 < n and toks[j2].surface in (" ", "\u3000"):
                    j2 += 1   # 「医療法人社団 ○○会 御中」：法人格の後の同じ行の空白（改行の先は次の項目）
                if j2 > j:
                    j = j2
                    while j < n and toks[j].pos in ("名詞", "固有名詞", "接尾", "接頭") \
                            and toks[j].surface not in _LEGAL_TOKS and toks[j].surface not in _HONOR_TOKS:
                        run.append(toks[j])
                        j += 1
            name = _clean_party(run, True) if run else None
            if name is None:
                k = i - 1
                back: list[jatext.Tok] = []
                while k >= 0 and toks[k].pos in ("名詞", "固有名詞", "接尾", "接頭"):
                    back.insert(0, toks[k])
                    k -= 1
                name = _clean_party(back, True) if back else None
            if name:
                while j < n and not toks[j].surface.strip():
                    j += 1   # 「株式会社○○ 御中」の空白
                honored = j < n and toks[j].surface in _HONOR_TOKS
                out.append((name, (0.9 if honored else 0.7) * place(i), "to" if honored else "legal"))
        elif surf in _HONOR_TOKS and i > 0:
            k = i - 1
            while k >= 0 and not toks[k].surface.strip():
                k -= 1   # 「生協しらかば 御中」の空白（第 11 回）
            back = []
            while k >= 0 and toks[k].pos in ("名詞", "固有名詞", "接尾", "接頭") and toks[k].surface not in _LEGAL_TOKS:
                back.insert(0, toks[k])
                k -= 1
            if k >= 0 and toks[k].surface in _LEGAL_TOKS:
                continue   # 「株式会社青嵐運送様」は法人格の側で取った
            k2 = k
            while k2 >= 0 and toks[k2].surface in (" ", "\u3000"):
                k2 -= 1
            if k2 >= 0 and toks[k2].surface in _LEGAL_TOKS:
                continue   # 「医療法人社団 ○○会 御中」も法人格の側で取った
            name = _clean_party(back, surf == "御中") if back else None
            if name:
                out.append((name, 0.8 * place(i), "to"))
    return out


_SUBJECT_FIELD = re.compile(r"(?:^|\n)\s*(?:件名|表題|題名|標題|案件名|議題|subject)\s*[:：\t]\s*([^\t\n]{2,60})", re.I)
_PARTY_FIELD = re.compile(r"(?:^|\n)\s*(得意先|取引先|顧客名?|仕入先|訪問先|宛先|宛名|送付先|請求先|納品先|発注先|"
                          r"依頼先|委託先|相手先|業者名?|会社名|差出人|発行元|発行者|提出先)(?:名)?\s*[:：\t]\s*([^\t\n,、，]{2,40})")
_FROM_FIELD = {"差出人", "発行元", "発行者"}   # 出した側の欄（受け取った文書なら相手、出した文書なら自分。向きが分からない）


def find_party_fields(text: str) -> list[tuple[str, float]]:
    """様式の欄・項目の値の相手先（「得意先\t生協しらかば」「訪問先：まるやストア」「差出人：…」。第 11 回）。
    欄の名前は業務の一般の語。値は名詞のまとまりだけ（人名・部署・一般の語は除く）。"""
    return [(n, sc) for n, sc, _role in find_party_fields_roles(text)]


def find_party_fields_roles(text: str) -> list[tuple[str, float, str]]:
    """find_party_fields に欄の役割を付けたもの：to（宛先・請求先・得意先など、受け取る側・取引の相手）か
    from（差出人・発行元・発行者。向きが分からないので点を下げ、主の相手先は to を先にする。Codex 第 5 回 中 5）。"""
    out: list[tuple[str, float, str]] = []
    for m in _PARTY_FIELD.finditer(nfkc(text or "")):
        val = textkit.strip_honorific(m.group(2).strip())
        runs = jatext.noun_runs(val)
        if not runs:
            continue
        name = _clean_party(list(runs[0]), True)
        if name and len(name) >= 3 and "".join(t.surface for t in runs[0]).startswith(name[:1]):
            role = "from" if m.group(1) in _FROM_FIELD else "to"
            out.append((name, 0.5 if role == "from" else 0.6, role))
    return out


_COLUMN_ROLE = re.compile(r"^(発注先|手配先|業者名?|協力会社名?|所属会社|会社名|取引先名?|仕入先名?|得意先名?|納品先|請求先|"
                          r"委託先|依頼先|施工会社|外注先|購入先)$")
_CELL_SEP = re.compile(r"\t|,")


def find_party_columns(text: str, max_rows: int = 30) -> list[tuple[str, float, str]]:
    """表の列の相手先（見出しの行に「業者」「発注先」「手配先」などの列があり、その下の行の同じ列の値。日報・発注明細の
    協力会社。perturb_check 2 回目）。返すのは (名前, 確からしさ, "to")。"""
    out: list[tuple[str, float, str]] = []
    col = -1
    width = 0
    rows = 0
    heads: set[str] = set()
    for line in nfkc(text or "").split("\n"):
        cells = [c.strip() for c in _CELL_SEP.split(line)]
        if col < 0:
            if len(cells) >= 3:   # 見出しの行（「所属会社\t大和電工」の 2 つ組は縦の欄で、列ではない）
                hit = [i for i, c in enumerate(cells) if _COLUMN_ROLE.match(c)]
                if hit:
                    col, width, rows, heads = hit[0], len(cells), 0, set(cells)
            continue
        if len(cells) < 2 or len(cells) < width - 1 or rows >= max_rows:
            col = -1   # 表の終わり
            continue
        rows += 1
        val = cells[col] if col < len(cells) else ""
        runs = jatext.noun_runs(textkit.strip_honorific(val)) if val else []
        if not runs or "".join(t.surface for t in runs[0]) != textkit.strip_honorific(val).replace(" ", ""):
            continue   # 値の全体が 1 つの名詞のまとまりのものだけ
        # 列の見出しは組織の証拠として弱い（「業者」の列に職種・一般の語が入る）：辞書の 1 語は取らない
        toks = list(runs[0])
        if len(toks) == 1 and toks[0].pos == "名詞" and not toks[0].oov:
            continue
        name = _clean_party(toks, True)
        if name and len(name) >= 3 and not _not_party_name(textkit.party_key(name)) and name not in heads:
            out.append((name, 0.55, "to"))
    return out


_ALNUM = re.compile(r"[A-Za-z0-9]+")
_FOLDER_SEG = re.compile(r"[\s_\-‐－・.,、()（）\[\]【】「」『』]+")


def _folder_bounded(name: str, folders: str) -> bool:
    """名前が、フォルダ名を区切り（_・-・空白・括弧）と先頭の番号で切った 1 つの部分の全体（敬称・法人格を除いて）か。"""
    for comp in folders.split("/"):
        for seg in _FOLDER_SEG.split(nfkc(comp)):
            seg = re.sub(r"^[A-Za-z]{0,4}\d+", "", seg)
            if seg and (seg == name or textkit.party_key(seg) == name):
                return True
    return False


_CODE_NAME = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,3}\d{3,6})(?:[_\t:：]|\s)\s*([^\s_/\\0-9][^\t\n/_,、]{1,30})")


def party_code_pairs(texts: Iterable[tuple[str, str]]) -> dict[str, str]:
    """相手先の番号（第 11 回）：英字＋数字の鍵が、名前とくり返し対になって出るもの（フォルダ名「T1154_X」、一覧の行
    「T1158\tX」）。2 か所以上（別のフォルダ・別のファイル）で同じ名前と対になり、鍵も名前も別の相手と対にならないもの。
    texts は (場所, 文字列)。返すのは鍵（比較用）→ 名前。"""
    seen: dict[str, Counter[str]] = defaultdict(Counter)
    places: dict[tuple[str, str], set[str]] = defaultdict(set)
    for where, t in texts:
        for m in _CODE_NAME.finditer(nfkc(t)):
            runs = jatext.noun_runs(m.group(2))
            if not runs:
                continue
            if "".join(x.surface for x in runs[0]) != m.group(2).strip()[:len("".join(x.surface for x in runs[0]))]:
                continue   # 名前が鍵のすぐ後ろから始まらない
            if all(x.sub == "地名" or x.pos == "数" for x in runs[0]):
                continue   # 地名だけ（現場の名前）
            name = _clean_party(list(runs[0]))
            if not name or len(name) < 3:
                continue
            k = m.group(1).upper()
            seen[k][name] += 1
            places[(k, name)].add(where)
    by_name: dict[str, set[str]] = defaultdict(set)
    for k, c in seen.items():
        for nm in c:
            by_name[nm].add(k)
    out: dict[str, str] = {}
    for k, c in seen.items():
        nm, cnt = c.most_common(1)[0]
        if cnt < 0.9 * sum(c.values()) or len(places[(k, nm)]) < 2 or len(by_name[nm]) > 1:
            continue
        out[k] = nm
    return out


# ------------------------------------------------------------------ タグの候補
_ASCII_OK = re.compile(r"^(?:[A-Z]{2,6}|[A-Z][A-Za-z]{1,9}(?:-[A-Z][A-Za-z]{1,9})+)$")   # 略語と、英字の語を「-」でつないだ名前（ZAICO-LINK）
_ASCII_STOP = {"README", "LICENSE", "TODO", "ANY", "CUT", "NEW", "OLD", "BAK", "TMP", "TEMP", "LOG", "CPU", "GPU",
               "USB", "PDF", "CSV", "XLS", "XLSX", "DOC", "DOCX", "PPT", "TXT", "JPG", "JPEG", "PNG", "GIF", "SVG",
               "RGB", "RGBA", "CMYK", "HTML", "JSON", "XML", "API", "URL", "ID", "NO", "OK", "NG", "FAQ", "QA", "MEMO",
               "DATA", "FILE", "COPY", "FINAL", "DRAFT", "LAYERS", "ALBUM", "DWORD", "GNU", "MIT", "BSD"}
_HAS_DIGIT = re.compile(r"[0-9]")
_HIRA = re.compile(r"^[ぁ-ゖー]+$")


_FOREIGN = re.compile(r"[\u0370-\u03ff\u0400-\u04ff\u0590-\u06ff\u0e00-\u0e7f\uac00-\ud7af\ufffd]")


def _tok_ok(t: jatext.Tok) -> bool:
    if t.pos == "固有名詞" and t.sub == "人名":
        return False
    s = t.surface
    if t.oov and not re.fullmatch(r"[ァ-ヺー]{3,}|[A-Z]{2,6}", s):
        return False   # 辞書に無い語（文字化け・切れ端）。カタカナ語と英大文字の略語は残す
    if _FOREIGN.search(s):
        return False
    if _HAS_DIGIT.search(s):
        return False
    if re.search(r"[A-Za-z]", s) and not _ASCII_OK.match(s):
        return False   # 英小文字・混在の語（コードの語・識別子）
    return not (t.surface in _HONOR_TOKS)


@lru_cache(maxsize=1 << 16)
def _tok_use(t: jatext.Tok) -> jatext.Tok | None:
    """タグの候補の語として使う形（「ご請求金額」→「請求金額」）。使わない語は None。語ごとに覚える（第 28 回）。"""
    m = re.match(r"^[ごお御]([一-鿿]{2,}.*)$", t.surface)
    if m and not textkit.doctype_of(t.surface):
        t = jatext.Tok(m.group(1), t.pos, t.sub)
    return t if _tok_ok(t) else None


def clear_tag_caches() -> None:
    """タグの候補の判定で覚えた結果を捨てる（10 万件の最大メモリ）。"""
    _tag_ok_cached.cache_clear()
    _tok_use.cache_clear()
    textkit.clear_cache()


def _runs(text: str, raw: list[list[jatext.Tok]] | None = None) -> list[list[jatext.Tok]]:
    """タグの候補に使う名詞のまとまり（人名・数字・辞書に無い語などで切る）。raw を渡すと、切る前のまとまりも足す。"""
    out: list[list[jatext.Tok]] = []
    for run in jatext.noun_runs(text):
        if raw is not None:
            raw.append(run)
        cur: list[jatext.Tok] = []
        for t0 in run:
            t = _tok_use(t0)
            if t is not None:
                cur.append(t)
            else:
                if cur:
                    out.append(cur)
                cur = []
        if cur:
            out.append(cur)
    return out


_WEAK_SUB = {"副詞可能", "形状詞可能", "助数詞可能"}
# 複合語の端に来たら切れ端とみなす語（「円程度」「現時点」「日時点」）
_EDGE_BAD = {"当該", "末", "現在", "同", "本", "該当", "程度", "前後", "時点", "現時点", "以上", "以下", "未満", "頃", "毎", "際", "為", "等", "他", "中", "内", "間",
             "後", "前", "時", "上", "下", "円", "日", "月", "年", "件", "名", "人", "個", "本", "枚", "台", "回", "点",
             "分", "秒", "度", "割", "倍", "ほか", "次第", "以降", "以前", "当日", "翌日", "前日", "全", "各", "計"}
_DOC_FOLDS = {textkit.fold(v) for vs in textkit.DOCTYPES.values() for v in vs}
_HAS_HIRA = re.compile(r"[ぁ-ゖ]")
_KATA = re.compile(r"^[ァ-ヺー]+$")


def _tag_ok(s: str, toks: list[jatext.Tok], where: str = "name") -> bool:
    """タグの候補にしてよい語か。結果は語の並びと「本文か」だけで決まるので覚える（10 万件で 1100 万回。第 28 回）。"""
    return _tag_ok_cached(tuple(toks), where == "body")


@lru_cache(maxsize=1 << 16)
def _tag_ok_cached(toks: tuple[jatext.Tok, ...], body: bool) -> bool:
    return _tag_ok_raw("".join(t.surface for t in toks), list(toks), "body" if body else "name")


def _tag_ok_raw(s: str, toks: list[jatext.Tok], where: str = "name") -> bool:
    if len(s) < 2 or len(s) > 16:
        return False
    if re.search(r"(中|以内|以外|未満|以上|以下|済|済み)$", s):
        return False
    if re.search(r"(課長|部長|社長|係長|室長|所長|店長|次長|局長|会長|担当者|所属長|学長|理事長|院長|校長)$", s):
        return False
    if toks[0].pos == "接頭" or (_HAS_HIRA.search(s) and textkit.fold(s) not in _DOC_FOLDS):
        return False   # 「ご請求」「とおり」「見直し」「いつもお世話」のような、文の切れ端
    if toks[0].surface in _EDGE_BAD or toks[-1].surface in _EDGE_BAD:
        return False
    if len(toks) > 1 and toks[-1].sub == "助数詞可能" and len(toks[-1].surface) == 1:
        return False
    if re.search(r"(番号|コード|アドレス|ID|No)$", s):
        return False   # 項目名（「契約番号」「資産番号」）
    if re.fullmatch(r"[A-Z]{2,6}", s) and (where == "body" or s in _ASCII_STOP):
        return False   # 英字の略語だけの語は、名前・題名に出たものだけ（「RGB」「README」は使わない）
    if re.search(r"(銀行|信用金庫|信金|支店)$", s):
        return False   # 振込先の銀行・支店
    if re.search(r"(株式会社|有限会社|合同会社|法人|御中)", s):
        return False   # 法人格を含む語（相手先は party で扱う）
    if where == "body" and re.search(r"(数|率|額|量|比|件数|人数)$", s):
        return False   # 表の列名（「労働者数」「回答率」）
    if len(toks) == 1:
        t = toks[0]
        if t.pos == "固有名詞" and t.sub in ("人名", "地名") and len(s) <= 3:
            return False   # 姓（2〜3 字の姓）。地名と区別できないので短い固有名詞は使わない
        if t.sub in _WEAK_SUB:
            return False   # 「過去」「一度」「年間」
        if where == "body" and t.pos != "固有名詞" and not (_KATA.match(s) and len(s) >= 4) \
                and not (len(s) >= 3 and t.sub != "サ変可能"):
            return False   # 本文だけの短い一般の語（「分析」「画面」）はタグにしない
        if t.sub == "サ変可能" and len(s) <= 2:
            return False   # 「記載」「決定」「計算」
    k = textkit.fold(s)
    if k in STOP_TAGS or _HIRA.match(s):
        return False
    if len(toks) == 1 and len(s) == 1:
        return False
    if toks[0].pos == "接尾" or toks[-1].pos == "接頭":
        return False
    if len(toks) == 1 and toks[0].pos == "接尾":
        return False
    # 汎用語どうしをつないだだけの語（「確認資料」）はタグにしない（文書の種類の語「月次報告」は使う）
    if k not in _DOC_FOLDS and all(textkit.fold(t.surface) in STOP_TAGS or len(t.surface) == 1 for t in toks):
        return False
    return True


_CODE_RX = re.compile(r"[A-Za-z]+[-_]?[0-9][0-9A-Za-z\-_]*|[0-9]+[A-Za-z]+[0-9A-Za-z\-_]*")


_DIVERSE = "\x00"


def _cands(text: str, where: str, weight: float, out: dict[str, _Cand],
           ctx: dict[str, list[Any]] | None, sink: list[list[jatext.Tok]] | None = None) -> None:
    """sink を渡すと、名詞のまとまり（切る前の形態素の並び）をそこにも足す（分野・主題の文書の入力。orgtopics.py）。"""
    if sink is not None:
        # 分野・主題の入力には型番の英字の部分（「HVA-730」の HVA）を語として残す
        for m in _CODE_RX.finditer(text):
            lead = re.match(r"[A-Za-z]{2,}", m.group(0))
            if lead:
                sink.append([jatext.Tok(lead.group(0), "名詞", "")])
    text = _CODE_RX.sub(" ", text)   # 型番・番号（「AB-120」）の英字をタグにしない
    for run in _runs(text, sink):
        n = len(run)
        for i in range(n):
            for j in range(i + 1, min(n, i + 4) + 1):
                toks = run[i:j]
                s = "".join(t.surface for t in toks)
                if not _tag_ok(s, toks, where):
                    continue
                c = out.get(s)
                if c is None:
                    c = out[s] = _Cand(where=where)
                c.tf += 1
                if weight > c.weight:
                    c.weight = weight
                    c.where = where
                if ctx is not None:
                    # 左右の隣の語：1 種類だけならその語、2 種類以上なら _DIVERSE（語ごとの Counter は 10 万件で重いので持たない）
                    left = run[i - 1].surface if i > 0 else "^"
                    right = run[j].surface if j < n else "$"
                    lr = ctx.get(s)
                    if lr is None:
                        # 隣の語は共有の文字列に（10 万件で同じ語の別の文字列を数百万持たない）
                        ctx[s] = [sys.intern(left), sys.intern(right), 1]
                    else:
                        if lr[0] != left:
                            lr[0] = _DIVERSE
                        if lr[1] != right:
                            lr[1] = _DIVERSE
                        lr[2] += 1


def core_anchors(conn: sqlite3.Connection, files: dict[int, FileFeat], cores: dict[str, list[int]]) -> dict[str, set[int]]:
    """件ごとの固有名詞の語（構成員の名前・題名・本文の頭から）。2 つの件に属する資料の語は、どちらの件にも配る
    （資料ごとに 1 回だけ読む。Codex 第 26 回 中 1）。"""
    anchors: dict[str, set[int]] = {k: set() for k in cores}
    owner_of: dict[int, list[str]] = defaultdict(list)
    for k, mem in cores.items():
        for m in mem:
            if k not in owner_of[m]:
                owner_of[m].append(k)
    for m0, ks in owner_of.items():
        f0 = files[m0]
        got = affinity.proper_ids(" ".join([f0.rel_path.replace("/", " "), f0.title or ""]))
        for k in ks:
            anchors[k] |= got
    for fid0, text in _heads_of(conn, set(owner_of), affinity.BK_HEAD_CHARS):
        got = affinity.proper_ids(text)
        for k in owner_of[fid0]:
            anchors[k] |= got
    return anchors


def body_keys_usable() -> bool:
    """件の固有の鍵（本文）が使えるか。固有名詞を一致の条件にする（BK_ANCHOR）とき、形態素の辞書が要る。"""
    return not affinity.BK_ANCHOR or jatext.backend() == "sudachi"


def _heads_of(conn: sqlite3.Connection, ids: set[int], max_chars: int) -> Iterator[tuple[int, str]]:
    """指定したファイルだけの本文の頭（件の構成員など少ない数。全部の本文をなめない）。"""
    xs = sorted(ids)
    for i in range(0, len(xs), 500):
        chunk = xs[i:i + 500]
        q = ",".join("?" * len(chunk))
        for fid, text in conn.execute(f"SELECT file_id, substr(text, 1, ?) FROM extracts WHERE status='ok' "
                                      f"AND file_id IN ({q})", (int(max_chars), *chunk)):
            if text:
                yield fid, text


# ------------------------------------------------------------------ 本体
def _path_facets(f: FileFeat, fy_start: int) -> list[Facet]:
    out: list[Facet] = []
    dirs = f.rel_path.split("/")[:-1]
    for comp in dirs:
        c = nfkc(comp).strip()
        low = c.lower()
        if low in _PERSONAL or c in _PERSONAL:
            v = _PERSONAL.get(low) or _PERSONAL[c]
            out.append(Facet("personal", v, PERSONAL_LABEL[v], 0.8, "path"))
        elif _PERSONAL_SYNC.match(low):
            # 個人の OneDrive（「OneDrive - 〈組織名〉」）とその中のデスクトップ・ドキュメントは個人の置き場
            out.append(Facet("personal", "private", PERSONAL_LABEL["private"], 0.7, "path"))
        body = _NUM_PREFIX.sub("", c)
        if body and (body in DEPT_WORDS or (_DEPT_SUFFIX.search(body) and 2 <= len(body) <= 12
                                            and not re.search(r"[0-9]", body))):
            if body not in ("部", "課", "室", "係"):
                out.append(Facet("dept", textkit.fold(body), body, 0.7 if body in DEPT_WORDS else 0.6, "path"))
    for comp in reversed(dirs):
        p = textkit.period_of_name(comp, fy_start)
        if p is not None:
            out.append(Facet("period", p.value, p.label, 0.7, "path"))
            break
    return out


def _doctype_from_labels(labels: Iterable[str]) -> str | None:
    labs = {textkit.fold(x) for x in labels}
    hits = sorted(((sum(1 for w in words if textkit.fold(w) in labs), dt) for dt, words in _LABEL_DOCTYPE.items()),
                  reverse=True)
    if not hits or hits[0][0] < 2 or (len(hits) > 1 and hits[1][0] == hits[0][0]):
        return None   # 同点（「単価」「数量」だけで見積と請求が並ぶ）は決めない
    return hits[0][1]


def describe(conn: sqlite3.Connection, files: dict[int, FileFeat], groups: list[Group], settings: dict[str, Any],
             fy_start: int = 4, boiler: set[int] | None = None, system: dict[int, nonbusiness.Verdict] | None = None,
             tick: Callable[[int], None] | None = None, raw_rules: dict[str, Any] | None = None,
             check: Callable[[], None] | None = None, body_links: dict[str, list[int]] | None = None
             ) -> dict[int, FileDesc]:
    """ファイルごとの性質。files は分析の対象（開発用などを除いた後）、system は除いたファイルの判定。
    body_links を渡すと、件の固有の鍵（本文）で結べた候補（件の鍵 → ファイル）をそこへ足す（affinity.BODY_KEYS。第 26 回）。"""
    boiler = boiler or set()
    min_line = int(settings.get("boilerplate_min_line_chars", 12))
    out: dict[int, FileDesc] = {fid: FileDesc() for fid in files}

    # 開発用などの業務の資料でないもの
    for fid, v in (system or {}).items():
        out.setdefault(fid, FileDesc()).facets.append(
            Facet("system", v.reason, nonbusiness.LABEL.get(v.reason, v.reason), v.score, "path:" + v.root))

    # 名前・題名・本文の冒頭
    names = {fid: _name_text(f) for fid, f in files.items()}
    heads: dict[int, str] = {}
    trusted_ids = {fid for fid, f in files.items() if f.text_ok}
    n = 0
    method = str(settings.get("topic_method", "org"))
    dv = orgtopics.DocVectors(len(files)) if method == "org" else None
    line_cache: dict[str, list[list[jatext.Tok]]] = {}
    signed: dict[int, set[str]] = defaultdict(set)   # 文書の終わりに法人格だけで出る名前（署名）
    org_more: dict[int, list[tuple[str, float]]] = {}   # 本文の頭のほかの行に出た役所・団体の名前
    for fid, text in iter_heads(conn, trusted_ids, HEAD_CHARS * 8):
        n += 1
        if tick and n % 200 == 0:
            tick(n)
        skipped: list[str] | None = [] if dv is not None else None
        if files[fid].family == "sheet":
            # 表は数字が多い。見出しのあたり（先頭）だけを、文字の割合を緩めて使う
            h = _head(text, boiler, min_line, SHEET_HEAD_CHARS, skipped)
            if body_trusted(h, 0.15):
                heads[fid] = h
                out[fid].trusted_body = True
        elif body_trusted(text[:HEAD_CHARS * 2]):
            h = _head(text, boiler, min_line, HEAD_CHARS, skipped)
            if body_trusted(h):
                heads[fid] = h
                out[fid].trusted_body = True
        if len(text) < HEAD_CHARS * 8:
            # 文書の終わり（署名・フッター）に法人格だけで出る名前：出した側（自分の組織の強い手がかり）
            tail = text[max(len(text) // 2, len(text) - SIGN_CHARS):]
            if _LEGAL_HINT.search(tail):
                for disp, _sc, role in find_parties_roles(tail, once=True):
                    key = textkit.party_key(disp)
                    if role == "legal" and len(key) >= 2 and not _not_party_name(key):
                        signed[fid].add(key)
        # 本文を根拠にしない文書の頭の行・定型として除いた行（問い合わせ先）に書かれた役所・団体の名前
        extra = "\n".join(skipped or [])[:ORG_EXTRA_CHARS * 2] if fid in heads else text[:ORG_EXTRA_CHARS]
        # 本文の頭 3000 字の短い行（発行元・宛先・表題の行）に書かれた役所・団体の名前
        lines = [ln.strip() for ln in text[:ORG_LINES_CHARS].split("\n")
                 if 3 <= len(ln.strip()) <= ORG_LINE_MAX and _ORG_HINT.search(ln)]
        if lines:
            extra = extra + "\n" + "\n".join(lines[:ORG_LINES_MAX])
        if extra and _ORG_HINT.search(extra):
            orgs = find_orgs(extra, limit=1000)
            if orgs:
                org_more[fid] = orgs
        if dv is not None:
            _vector_extra(dv, fid, text, fid in heads, skipped or [], line_cache)
        if files[fid].family == "sheet":
            shit = sensitive.personal_list(text) or sensitive.named_list(files[fid].name, files[fid].title or "", text)
            if shit:
                out[fid].facets.append(Facet("sensitive", shit[0], sensitive.KIND_LABEL[shit[0]], shit[1], "body"))
    del line_cache

    person_dirs = person_folders(files)
    # --- 文書の種類・期間・パス
    for fid, f in files.items():
        d = out[fid]
        d.facets.extend(_path_facets(f, fy_start))
        pf = _person_folder_of(f.rel_path, person_dirs)
        if pf and not any(x.facet == "personal" for x in d.facets):
            d.facets.append(Facet("personal", "private", PERSONAL_LABEL["private"], 0.6, "path"))
        if any(x.facet == "personal" and x.value == "private" for x in d.facets):
            owner = personal_owner(f.rel_path, person_dirs)
            if owner:
                d.facets.append(Facet("owner", owner, owner, 0.7, "path"))
        dt: tuple[str, float, str] | None = None
        if f.ext in _MAIL_EXTS:
            dt = ("メール", 0.9, "name")
        else:
            for src, text, sc in (("name", names[fid], 0.9), ("title", f.title or "", 0.8),
                                  ("body", heads[fid].split("\n", 1)[0][:80] if fid in heads else "", 0.7)):
                hit = textkit.doctype_of(text) if text else None
                if hit:
                    dt = (hit[0], sc, src)
                    break
            if dt is None and f.label_display:
                lab = _doctype_from_labels(f.label_display.values())
                if lab:
                    dt = (lab, 0.6, "body")
            if dt is None and f.ext in _IMAGE_EXTS:
                dt = ("写真・画像", 0.4, "name")
        if dt:
            d.doctype = dt[0]
            if dt[2] in ("name", "title"):
                d.doctype_word = textkit.doctype_word(names[fid] if dt[2] == "name" else (f.title or ""))
            if d.doctype_word is None and dt[0] not in ("メール", "写真・画像"):
                d.doctype_word = dt[0]
            d.facets.append(Facet("doctype", dt[0], dt[0], dt[1], dt[2]))
        # 期間：名前 → （パスは上で）→ 題名 → 更新時刻
        p = textkit.period_of_name(f.name_info.norm, fy_start)
        if p is not None:
            d.facets.append(Facet("period", p.value, p.label, 0.9 if not p.assumed else 0.6, "name"))
            d.period = p.value
        elif not any(x.facet == "period" for x in d.facets):
            pt = textkit.period_of_name(f.title or "", fy_start) if f.title else None
            if pt is not None:
                d.facets.append(Facet("period", pt.value, pt.label, 0.7, "title"))
                d.period = pt.value
            elif f.mtime_ns:
                t = datetime.fromtimestamp(f.mtime_ns / 1e9, tz=timezone.utc)
                d.facets.append(Facet("period", f"{t.year:04d}-{t.month:02d}", f"{t.year}年{t.month}月（更新時刻）",
                                      0.2, "mtime"))
        else:
            d.period = next((x.value for x in d.facets if x.facet == "period"), None)

    # --- 名前が意味を持たないファイル（data (22)、検索結果 (24)、文書1）の名前の候補：題名か本文の最初の行（Q11。
    # 名前は変えない。整理案・画面で「名前の候補」として見せる）
    from .naming import clean_display
    for fid, f in files.items():
        if not f.name_info.generic:
            continue
        for src, text, sc in (("title", f.title or "", 0.6),
                              ("heading", heads[fid].split("\n", 1)[0] if fid in heads else "", 0.4)):
            hint = clean_display(re.sub(r"\s+", " ", nfkc(text)).strip(), 40) if text else ""
            if 4 <= len(hint) <= 40 and not re.search(r"[\t:：]|[,、].*[,、]", text) \
                    and not textkit.fold(hint).isdigit():
                out[fid].facets.append(Facet("name_hint", hint, hint, sc, src))
                break

    # --- 相手先
    party_disp: dict[str, Counter[str]] = defaultdict(Counter)
    found: dict[int, list[tuple[str, float, str]]] = defaultdict(list)
    # 書かれ方の手がかり：宛名（敬称つき・宛先の欄）に出たファイルと、出した側（差出人・発行元の欄、終わりの署名）に出たファイル
    to_files: dict[str, set[int]] = defaultdict(set)
    from_files: dict[str, set[int]] = defaultdict(set)
    for fid, keys in signed.items():
        for key in keys:
            from_files[key].add(fid)
    del signed
    for fid, orgs in org_more.items():
        have = {k for k, _s, _w in found.get(fid, [])}
        for o, s_ in orgs:
            key = textkit.party_key(o)
            if len(key) < 2 or _not_party_name(key) or key in have:
                continue
            party_disp[key][o] += 1
            found[fid].append((key, s_ * 0.85, "body"))
    del org_more
    # フォルダ名そのものが役所・団体の名前：名前の表に足す（下の、名前・題名・フォルダ名を引き当てる所で付く）
    comps = {c for f in files.values() for c in f.rel_path.split("/")[:-1]}
    for comp in comps:
        for o, _s in find_orgs(comp):
            if o == nfkc(comp).strip():
                key = textkit.party_key(o)
                if len(key) >= 2 and not _not_party_name(key):
                    party_disp[key][o] += 1
    for fid, f in files.items():
        for src, text in (("name", names[fid]), ("title", f.title or ""),
                          ("body", heads.get(fid, "")[:PARTY_HEAD_CHARS])):
            if not text:
                continue
            for disp, sc, role in find_parties_roles(text, once=src == "body") + \
                    [(o, s_, "org") for o, s_ in find_orgs(text)]:
                key = textkit.party_key(disp)
                if len(key) < 2 or _not_party_name(key):
                    continue
                party_disp[key][textkit.strip_honorific(disp)] += 1
                found[fid].append((key, sc * (0.85 if src == "body" else 1.0), src))
                if role == "to":
                    to_files[key].add(fid)
            if src != "name":
                cols = [(d_, s_, "column") for d_, s_, _r in find_party_columns(text)]
                if PARTY_COLUMNS_FEW and cols and len({textkit.party_key(d_) for d_, _s, _r in cols}) <= PARTY_COLUMNS_FEW:
                    # 列に並ぶ業者が少ない（注文書・発注一覧の 1 社）：その業者の件。多い（日報・工程会議の業者一覧）のは記録で、
                    # 置き場の決め手にせず候補（party_hint）だけにする
                    cols = [(d_, s_, "column_few") for d_, s_, _r in cols]
                for disp, sc, role in find_party_fields_roles(text) + cols:
                    key = textkit.party_key(disp)
                    if len(key) < 2 or _not_party_name(key):
                        continue
                    party_disp[key][disp] += 1
                    found[fid].append((key, sc, {"to": "field", "from": "field_from"}.get(role, role)))
                    if not role.startswith("column"):
                        (to_files if role == "to" else from_files)[key].add(fid)
    # 相手先の番号：フォルダ名と本文の頭（一覧の行）で、鍵と名前がくり返し対になるもの
    texts: list[tuple[str, str]] = []
    dirs_seen: set[str] = set()
    for fid, f in files.items():
        parts = f.rel_path.split("/")[:-1]
        for i, comp in enumerate(parts):
            dpath = "/".join(parts[:i + 1])
            if dpath not in dirs_seen:
                dirs_seen.add(dpath)
                texts.append((dpath, comp))
        h = heads.get(fid, "")
        if h:
            texts.append((f.rel_path, h[:PARTY_HEAD_CHARS * 2]))
    pairs = party_code_pairs(texts)
    del texts   # 10 万件で約 10MB。この後は使わない
    code_key: dict[str, str] = {}
    for code, nm in pairs.items():
        key = textkit.party_key(nm)
        if len(key) < 2 or _not_party_name(key):
            continue
        party_disp[key][nm] += 1
        code_key[textkit.fold(code)] = key
    if code_key:
        # 番号の表を引く向きに 1 回だけなめる（番号ごとに全部のファイルを見ない。Codex 第 5 回 高 2）。パスは英数字の
        # 区切りで切った語と完全に同じものだけ（「XAB1234」に「AB123」を当てない。中 6）
        for fid, f in files.items():
            toks = {textkit.fold(k) for k in f.ids} | {t.casefold() for t in _ALNUM.findall(nfkc(f.rel_path))}
            for ck in toks & code_key.keys():
                found[fid].append((code_key[ck], 0.6, "code"))
    known = sorted((k for k in party_disp if len(k) >= 3), key=len, reverse=True)[:3000]
    if known:
        rx = re.compile("|".join(re.escape(k) for k in known))
        for fid, f in files.items():
            have = {k for k, _s, _w in found.get(fid, [])}
            folders = "/".join(f.rel_path.split("/")[:-1])
            for src, text in (("name", names[fid]), ("title", f.title or ""), ("folder", folders)):
                for m in rx.finditer(re.sub(r"\s+", "", nfkc(text))):
                    if m.group(0) not in have:
                        if src == "folder" and not _folder_bounded(m.group(0), folders):
                            # フォルダ名の一部に当たっただけ（「旧オーロラ物流製品互換」）は相手先にせず、候補（party_hint）に
                            # とどめる（中 6）
                            found[fid].append((m.group(0), 0.5, "folder_part"))
                        else:
                            found[fid].append((m.group(0), 0.5 if src == "folder" else 0.6, src))
                        have.add(m.group(0))
    # 自分の会社（発行元）：相手先のあるファイルの多くに、ほかの相手先と一緒に本文にだけ出る名前。
    # 相手先としての確からしさを下げ、主の相手先にしない
    # 自分の組織は文書の中身（名前・題名・本文・欄）で見る。置き場（フォルダ名・番号）から当てた名前は数えない（第 11 回）
    ofound = {fid: [x for x in lst if x[2] not in ("folder", "folder_part", "code", "column", "column_few")] for fid, lst in found.items()}
    with_party = sum(1 for lst in ofound.values() if lst)
    files_of: dict[str, set[int]] = defaultdict(set)
    for fid, lst in ofound.items():
        for key, _sc, _src in lst:
            files_of[key].add(fid)
    to_of: dict[int, set[str]] = defaultdict(set)   # ファイル → 宛名に出た名前
    for key, fids_ in to_files.items():
        for fid in fids_:
            to_of[fid].add(key)
    own: set[str] = set()
    own_unsure: set[str] = set()   # 書かれ方の手がかりが割れた名前（相手先の点を下げ、利用者に聞く候補に）
    # 個人の OneDrive の名前（「OneDrive - ○○大学」）は自分の組織
    for f in files.values():
        for comp in f.rel_path.split("/")[:-1]:
            om = re.match(r"^onedrive\s*-\s*(.+)$", nfkc(comp), re.I)
            if om:
                own.add(textkit.party_key(om.group(1)))
    # 多く出る名前から決める。ほかの名前と一緒に出るといっても、一緒に出るのが自分の組織（先に決めたもの）だけなら、
    # それは自分の組織の文書に出る 1 つの相手先（第 10 回：自分の組織と誤って見ていた得意先）
    for key, fids in sorted(files_of.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        signs = len(from_files.get(key, ())) - len(to_files.get(key, ()))
        if signs >= OWN_MARGIN and len({k for fid in from_files[key] for k in to_of.get(fid, ()) if k != key}) < 2:
            signs = 0
        if (len(fids) < 5 or len(fids) < 0.15 * with_party) and signs < OWN_MARGIN:
            continue   # 少ない名前でも、出した側に出る方がはっきり多ければ見る（自分あての見積書の宛名。perturb_check 2 回目）
        name_hits = sum(1 for fid in fids if any(k == key and src in ("name", "title") and sc > 0.6
                                                   for k, sc, src in ofound[fid]))
        with_other = [fid for fid in fids if any(k != key for k, _sc, _src in ofound[fid])]
        kinds = {k for fid in with_other for k, _sc, _src in ofound[fid] if k != key and k not in own}
        # 一緒に出るのが自分の組織（先に決めたもの）だけのファイルは数えない。自分の組織の文書に 1 つの取引先が
        # くり返し出て、別の相手先が 1 件だけ同席しても、その取引先を自分の組織にしない（Codex 第 5 回 高 3）
        with_other = [fid for fid in with_other if any(k != key and k not in own for k, _sc, _src in ofound[fid])]
        # 書かれ方で決める（独立レビュー perturb_check：割合だけの決まりは、名前が本文で見つかる数で入れ替わる）。
        # 宛名（敬称つき・宛先の欄）に出るファイルが OWN_MARGIN 件以上多い名前は相手先、出した側（差出人・発行元の欄、
        # 終わりの署名）に出る方が多い名前は自分の組織。差が小さいとき・手がかりが無いときは、一緒に出る割合で仮に決める
        # （差が小さいものは利用者に聞く候補 own_unsure に残す）
        to_n, fr_n = len(to_files.get(key, ())), len(from_files.get(key, ()))
        diverse = len(kinds) >= 1
        # 出した文書の宛名が 2 つ以上の別々の名前（自分の組織は多くの相手に出す。取引先の見積書・請求書は署名が
        # 取引先で、宛名はいつも自分の組織 1 つ）
        to_others = {k for fid in from_files.get(key, ()) for k in to_of.get(fid, ()) if k != key}
        if fr_n - to_n >= OWN_MARGIN and len(to_others) >= 2:
            if diverse:
                own.add(key)
            else:
                own_unsure.add(key)
            continue
        if to_n - fr_n >= OWN_MARGIN:
            continue
        if to_n or fr_n:
            own_unsure.add(key)   # 手がかりが割れた：下の割合で仮に決め、聞く候補に残す
        if len(with_other) >= 0.4 * len(fids) and name_hits <= 0.2 * len(fids) \
                and len(kinds) >= 1:
            own.add(key)
    # 書かれ方の手がかりが割れた名前は、相手先として強く付けない（自分の組織と同じ低い点にし、利用者に聞く。
    # 自分あての見積書の宛名「○○会 御中」を相手先にしない。perturb_check 2 回目）
    own |= own_unsure
    del to_files, from_files, to_of   # 10 万件の最大メモリ
    if ask.enabled(settings):   # 利用者の答え（自分の組織か相手先か）を当て、聞く候補を残す（ask.py）
        own = ask.party_step(conn, own, files_of, party_disp, files)
    # 相手先の番号（T3。フォルダ名で名前と対になる番号）：その番号のファイルに、対になる名前を相手先として足す（名前を先に、番号は添えない）
    pcode: dict[str, str] = {}
    for ck, (code_disp, code_name) in case.party_codes(files).items():
        ckey = textkit.party_key(code_name)
        if len(ckey) < 2 or _not_party_name(ckey):
            continue
        party_disp[ckey][code_name] += 1
        pcode[ck] = ckey
    if pcode:
        for fid, f in files.items():   # 番号の表を引く（番号ごとに全部のファイルを見ない。高 2）
            for ck in f.ids.keys() & pcode.keys():
                ckey = pcode[ck]
                if not any(k == ckey for k, _s, _w in found.get(fid, [])):
                    found[fid].append((ckey, 0.75, "path"))
    src_rank = {"name": 0, "title": 1, "body": 2, "field": 2, "field_from": 3, "path": 3, "code": 3, "folder": 4}
    # 第 11 回の出どころのうち、タグ（party）にしないもの（寄せ・結び付けの手がかりにだけ使う）は party_hint に回す
    # 表の列の値（column）は整理案の置き場を動かしすぎる（第 12 回で c −0.88・dev −1.57）ので、既定は候補（party_hint）だけ
    hint_only = set(PARTY_HINT_ONLY) | {"folder_part", "column"}
    for fid, lst0 in found.items():
        lst = [x for x in lst0 if x[2] not in hint_only]
        tagged = {x[0] for x in lst}
        hinted: dict[str, tuple[float, str]] = {}
        for key, sc, src in lst0:
            if src in hint_only and key not in tagged and key not in own and key not in hinted:
                hinted[key] = (sc, src)
        for key, (sc, src) in list(hinted.items())[:3]:
            label = party_disp[key].most_common(1)[0][0] if party_disp.get(key) else key
            out[fid].facets.append(Facet("party_hint", key, textkit.party_key(label) or key, round(sc * 0.7, 3), src))
        # 同じ相手先の手がかりが複数の場所にあれば確からしさを上げる（1 - Π(1 - s)）
        best: dict[str, tuple[float, str]] = {}
        for key, sc, src in sorted(lst, key=lambda x: src_rank.get(x[2], 3)):
            if key in own:
                sc = min(sc, 0.3)
            if key not in best:
                best[key] = (sc, src)
            elif key not in own:
                prev, psrc = best[key]
                best[key] = (1 - (1 - prev) * (1 - sc * 0.5), psrc)
        ranked = sorted(best.items(), key=lambda kv: (kv[0] in own, src_rank.get(kv[1][1], 3), -kv[1][0]))
        # 自分の組織も低い点（0.3）で相手先に残す（整理案は 0.3 以下を相手先に使わない。第 12 回で切り替えを外した：今は
        # 入・切で 7 つとも点が同じ）
        for key, (sc, src) in ranked[:3]:
            label = party_disp[key].most_common(1)[0][0] if party_disp.get(key) else key
            label = textkit.party_key(label) or key
            out[fid].facets.append(Facet("party", key, label, sc, src))
        if ranked and ranked[0][0] not in own:
            out[fid].party = ranked[0][0]
            out[fid].party_label = party_disp[ranked[0][0]].most_common(1)[0][0] if party_disp.get(ranked[0][0]) \
                else ranked[0][0]
    del found, ofound, files_of, party_disp   # 10 万件の最大メモリ（第 11 回）

    # --- 相手先の名前の別の書き方（略称・ローマ字・半角カナ。第 10 回）：相手先のタグは変えず、候補（party_hint）として残す
    _party_hints(files, out, own)

    # --- 案件・番号
    _number_facets(files, groups, out)
    if dv is not None:
        jatext.clear_cache()   # 相手先で覚えた語の分け方を放してから辞書・タグへ（10 万件の最大メモリ。タグの中で覚え直す）
        release_memory()

    # --- 分野・主題を orgtopics.py で作るときは、語の辞書（subject.py。名前の候補）を先に済ませる。辞書が見るのは本文の頭・名前・
    # パスと、ここまでの文書の種類・部署だけ（タグは見ない）。そうするとタグの計算の中で本文の頭を 1 件ずつ放せる（10 万件の最大メモリ）
    by_dict_early = subject.classify(files, names, heads, out, groups, raw_rules, {}) if dv is not None else None
    fallback = bool(settings.get("topic_fallback_dictionary", orgtopics.FALLBACK_DICTIONARY))
    explicit: set[int] = set()
    d_sub: dict[int, str] = {}
    d_fn: dict[int, str] = {}
    if by_dict_early is not None:
        explicit = subject.explicit_work(files, names, by_dict_early, raw_rules)
        d_sub, d_fn = _first_label(by_dict_early, "subject"), _first_label(by_dict_early, "function")
        if not fallback:
            by_dict_early = {}   # 縮退先に使わないなら、辞書の結果は名前の候補（上の 2 つ）だけ持つ（タグの計算の間に持たない）

    # --- タグ
    _tags(files, names, heads, out, check, own, dv, release_heads=dv is not None)
    if dv is not None:
        jatext.clear_cache()   # 語の分け方の覚え（約 100MB）。この後の辞書・分野・主題の計算では使わない（10 万件の最大メモリ）
        clear_tag_caches()     # タグの候補の判定の覚え（第 28 回）。分野・主題の計算の間に持たない
        if by_dict_early is not None:
            names = {}         # 名前の文字列はこの後使わない（辞書を先に済ませたとき。第 28 回）
        release_memory()

    # --- 同じ事柄（案件）への所属の候補（番号の無い資料。score は低め）
    linked = False
    if settings.get("project_candidates", True):
        # 確かな定期の記録（候補でないもの）は、どの入口でも番号の無い件にしない（Codex 第 5 回 中 3。以前は結び付きの
        # 受け手でだけ除き、候補の記録も除いていた）
        rec = {m for g in groups if g.kind == "record" and g.status != "candidate" for m in g.members}
        affinity.candidates(files, out, groups, rec)
        affinity.folder_events(files, out, rec)
        if dv is not None:
            # 置き場をまたぐ件の結び付き（N3）。定期の記録は件にしない。番号の無い件の核と、ほかの置き場の候補は
            # 台帳の meta case_candidates に（利用者に聞く候補の材料。docs/API.md）
            cands: list[dict[str, Any]] = []
            affinity.link_cases(files, out, dv.ids, dv.ws, own, rec, dv.events, dv.events_strong, candidates=cands,
                                trace=_diag.active().link_trace)   # trace は診断の入力（製品では None）
            set_meta(conn, "case_candidates", dumps(cands))
            # 形態素の辞書が開けない縮退（固有名詞が採れない）では使わない（pipeline が診断に理由を出す。Codex 第 26 回 低 5）
            if affinity.BODY_KEYS and body_links is not None and body_keys_usable():
                # 大きさは中身の違う資料の数で見る（完全重複は 1 件。Codex 第 26 回 中 2）
                cores = {g.gkey: list(g.members) for g in groups if g.kind == "case" and g.status != "candidate"
                         and 2 <= len({files[m].sha256 or m for m in g.members if m in files}) <= affinity.LINK_GROUP_MAX}
                anchors = core_anchors(conn, files, cores) if cores and affinity.BK_ANCHOR else {}
                if cores:
                    body_links.update(affinity.body_key_links(files, cores, dv.ids, rec, anchors))
            del cands   # 10 万件の最大メモリ（この後の主題の段で持たない）
            linked = True
        if dv is not None:
            dv.events.clear()
            dv.events_strong.clear()

    if not linked:
        # この分析で候補を作らなかったときは、前の分析の候補を残さない（Codex 第 3 節 中「更新しない候補メタ」）
        conn.execute("DELETE FROM meta WHERE key='case_candidates'")
    _break_project_ties(out)   # 同じ点の案件は名前・フォルダ名に多く出る番号を主に（第 18 回、第 20 回から既定）

    # --- 話題のまとまり・業務の分野と主題
    # 話題のまとまり（topics.py）は辞書の主題の穴埋めに使う。分野・主題を orgtopics.py で作るときは、そのまとまりが主題になるので作らない
    topic_of = topics.detect({fid: out[fid] for fid in files}, check=check) if dv is None else {}
    for fid, tfs in topic_of.items():
        out[fid].facets.extend(tfs)
    if dv is not None:
        for d in out.values():
            d.vector.clear()   # 案件の候補（affinity）と話題のまとまりの材料。この後は使わないので放す（10 万件で約 100MB）
    by_dict = by_dict_early if by_dict_early is not None else \
        subject.classify(files, names, heads, out, groups, raw_rules, {fid: tfs[0] for fid, tfs in topic_of.items()})
    if dv is not None:
        heads.clear()   # 本文の頭はこの後使わない（10 万件で数百 MB。分野・主題の計算の前に放す）
        release_memory()
        # 分野・主題はその組織のフォルダと中身から（orgtopics.py）。辞書（subject.py）は名前の候補と、割り当てが無いときの縮退先
        topt = {**orgtopics.options(settings), "person_dirs": person_dirs}   # 部署の下の個人の置き場の名前は主題にしない（T4）
        if orgtopics.SPLIT_DOCTYPE_PARTY:
            topt["party_of"] = {fid: tuple(f.value for f in out[fid].facets if f.facet == "party") for fid in files}
        topt["explicit_work"] = explicit
        res = orgtopics.run(files, dv, groups, d_sub, d_fn, topt, check)
        recurring.align(files, res, groups, d_fn)
        ask_extra: dict[int, list[Facet]] = {}
        if ask.enabled(settings):   # 利用者の答え（語句の行き先）を当て、次の質問の候補を残す（ask.py）
            ask_extra = ask.topic_step(conn, files, res, dv, d_sub).extra
        del dv, d_sub, d_fn
        by_org = orgtopics.facets(res)
        for fid in files:
            if _blank_intake(files[fid], out[fid].trusted_body):
                continue   # 名前も中身も読めない（機器の名前の読めないスキャン）：近くのファイルから分野を推さない（第 25 回）
            if fid in by_org:
                out[fid].facets.extend(by_org[fid])
            elif fallback and fid in by_dict:
                out[fid].facets.extend(by_dict[fid])
            out[fid].facets.extend(ask_extra.get(fid, ()))   # 答えの件の印（ask.py）
    else:
        for fid, sfs in by_dict.items():
            out[fid].facets.extend(sfs)
    _extra_tags(files, out, fy_start)
    for fid, d in out.items():
        d.facets.sort(key=lambda x: (x.facet, -x.score))
    return out


# 業務の分野・主題の短い呼び方をタグにも出すか（例 (("subject", 0.55), ("function", 0.45))）。構成を固定してタグだけ比べると
# a +0.027・b +0.006・c −0.004・d −0.006・dev −0.004（タグの点）で一様でないので出さない（review/progress_analyze.md）
# 採用済み（旧 CROSS_LINK）：置き場をまたいで、番号の無い文書を件の候補に（affinity.link_cases。第 9 回、第 10 回で既定を入に）
# 採用済み（旧 EVENT_FOLDERS）：番号の無い事柄（短い期間のフォルダ）を project の候補にする（第 10 回で既定を入に）
# 採用済み（旧 PARTY_ALIAS）：相手先の名前の別の書き方を候補（party_hint）にし、件の結び付きの相手先に使う（第 10 回）
# 採用済み（旧 PARTY_STRONG_SHORT）：法人格・「御中」・相手先の欄が付いた名前は、辞書の 1 語・3 字以下でも取る（perturb_check 2 回目）
# 採用済み（旧 PARTY_ALNUM_JOIN）：英字と数字に切れた英数字の名前を 1 語に（「KX2KQ様」。独立レビュー perturb_check）
# 採用済み（旧 PARTY_HONOR_SPACE）：敬称の前の空白を越えて名前を取る（「生協しらかば 御中」。第 11 回）
# 採用済み（旧 PARTY_COLUMNS）：表の列（業者・発注先・手配先…）の値の相手先（source=column。perturb_check 2 回目）
# 採用済み（旧 PARTY_COLUMNS_HINT）：表の列の相手先は party にせず party_hint にだけする
PARTY_COLUMNS_FEW = 0       # 1 以上：列に並ぶ業者がこの数以下の文書だけ、列の相手先を party にする（source=column_few）
# 採用済み（旧 PARTY_FIELDS）：様式の欄の値の相手先（得意先・訪問先・差出人…。source=field。第 11 回）
# 採用済み（旧 PARTY_CODE_PAIRS）：相手先の番号と名前の対（source=code。第 11 回）
# 採用済み（旧 PARTY_FOLDERS）：分かった相手先の名前をフォルダ名でも当てる（source=folder。第 11 回）
PARTY_HINT_ONLY: tuple[str, ...] = ()   # タグにせず party_hint にだけする出どころ
# 採用済み（旧 EVENT_SUBJECT_FIELDS）：件名・表題の欄を、事柄の句の強い場所に数える（第 11 回）
# 採用済み（旧 CASE_NUMBER_USAGE）：書類の番号（注文・見積…）の群でも、使われ方が仕事の鍵なら案件にする（perturb_check 2 回目）
# 採用済み（旧 OWN_EVIDENCE）：自分の組織を書かれ方（宛名か、差出人・発行元・署名か）で決める（独立レビュー perturb_check・第 12 回）
OWN_MARGIN = 2           # 書かれ方の手がかりの件数の差がこれより小さいときは決めない（割合で仮に決め、聞く候補に）
SIGN_CHARS = 300         # 署名・フッターとみる本文の終わりの長さ（本文の後ろ半分のうち）
# 採用済み（旧 OWN_OTHER_SHARE）：自分の組織の判定で、一緒に出る相手を自分の組織（先に決めたもの）以外に限って割合を数える（第 12 回）
# 採用済み（旧 OWN_DIVERSE）：自分の組織とみるのは、自分の組織（先に決めたもの）のほかの名前とも一緒に出る名前だけ（第 10 回）
# 採用済み（旧 CASE_GROUP_PROJECT）：番号の案件の群の構成員に project を付ける
YEAR_MAX_SHARE = 0.15  # 同じ年度がこの割合を超えるファイルに付くなら、年度のタグを付けない（1.0 で無効）
YEAR_DOMINANT = 0.5
YEAR_SKIP_MIN = 10   # 付かなくするのは、その年度のファイルがこれ以上あるとき（少ない置き場では見分けの役に立つ）
TAG_FROM_CLASS: tuple[tuple[str, float], ...] = ()
STATE_LABEL = {"mail": "メール", "empty": "空ファイル", "unreadable": "読取不可"}
_UNREADABLE = {"encrypted", "corrupted", "error"}   # 読もうとして読めなかったもの（画像など読まない種類は含めない）


VECTOR_TEXT_CHARS = 1500   # タグの材料にしない本文を分野・主題の入力に読む長さ
_LINE_CACHE_MAX = 20000


def _vector_extra(dv: orgtopics.DocVectors, fid: int, text: str, trusted: bool, skipped: list[str],
                  cache: dict[str, list[list[jatext.Tok]]]) -> None:
    """分野・主題の文書の入力には、タグの材料から除いた本文も入れる（研究の入力は本文そのもの）。信頼できる本文なら除いた
    定型の行（同じ行が多くの文書に出るので行ごとに覚えて解析は 1 回）、信頼できない本文（表の数字が多い等）なら冒頭を読む。"""
    if trusted:
        pos = 0
        for ln in skipped:
            runs = cache.get(ln)
            if runs is None:
                runs = []
                _runs(_CODE_RX.sub(" ", ln), runs)
                if len(cache) < _LINE_CACHE_MAX:
                    cache[ln] = runs
            at = text.find(ln, pos)
            if at >= 0:
                pos = at
            if at >= VECTOR_TEXT_CHARS:
                break
            dv.add_extra(fid, "lead" if 0 <= at < orgtopics.LEAD_CHARS else "body", runs)
        return
    body = nfkc(text[:VECTOR_TEXT_CHARS])
    for fld, part in (("lead", body[:orgtopics.LEAD_CHARS]), ("body", body[orgtopics.LEAD_CHARS:])):
        if part.strip():
            raw: list[list[jatext.Tok]] = []
            _runs(_CODE_RX.sub(" ", part), raw)
            dv.add_extra(fid, fld, raw)


def _first_label(by: dict[int, list[Facet]], facet: str) -> dict[int, str]:
    """辞書の主題・分野の名前（いちばん点の高いもの。話題のまとまり「t:」は除く）。"""
    out: dict[int, str] = {}
    for fid, fs in by.items():
        xs = [x for x in fs if x.facet == facet and not x.value.startswith("t:")]
        if xs:
            out[fid] = max(xs, key=lambda x: x.score).label
    return out


def _head_word(label: str) -> str:
    """「人事・労務」→「人事」、「研修・教育」→「研修」（分類の名前の最初の語。タグに使う短い呼び方）。"""
    return re.split(r"[・、／/]", label, maxsplit=1)[0].strip()


def _extra_tags(files: dict[int, FileFeat], out: dict[int, FileDesc], fy_start: int) -> None:
    """事実と判定からタグを足す（Digger が知っていること）：番号・型番、本文や名前の年度、案件名。本文の語のタグと同じ語は
    足さない。メール・読めない・空のファイルは facet `state` にする（タグにしない）。"""
    # 案件の件名（「件名：在庫管理システム刷新」）は、同じ案件の番号を持つファイルすべてのタグにする
    case_name: dict[str, Counter[str]] = defaultdict(Counter)
    for fid, f in files.items():
        d = out.get(fid)
        names_here = [re.sub(r"\s+", "", o.display) for o in getattr(f, "case_names", {}).values()]
        if d is None or not names_here:
            continue
        for x in d.facets:
            if x.facet == "project":
                case_name[x.value].update(names_here)
    # 年度は、ほとんどのファイルが同じ年度なら付けない（全体の YEAR_MAX_SHARE を超え、年度の分かるファイルの YEAR_DOMINANT 以上に
    # 付く年度は見分けの役に立たない。何年分かが並ぶ置き場では、どの年度も半分に届かないので付ける）
    year_of: dict[int, str] = {}
    adds: dict[int, list[tuple[str, float, str]]] = {}
    for fid, f in files.items():
        d = out.get(fid)
        if d is None:
            continue
        add: list[tuple[str, float, str]] = []
        for x in d.facets:
            if x.facet == "number":
                add.append((x.label.split(" ", 1)[-1], 0.75, "number"))
            if x.facet == "project" and case_name.get(x.value):
                cn = case_name[x.value].most_common(1)[0][0]
                if 2 <= len(cn) <= 20:
                    add.append((cn, 0.8, "case"))
        # 状態（メール・読めない・空）はタグでなく facet `state` に分ける（主題・フォルダの材料にしない。画面・書き出しでは
        # タグと並べて見せる）
        if f.ext.lower().lstrip(".") in _MAIL_EXTS:
            d.facets.append(Facet("state", "mail", STATE_LABEL["mail"], 0.9, "name"))
        if f.size == 0:
            d.facets.append(Facet("state", "empty", STATE_LABEL["empty"], 1.0, "size"))
        elif f.x_status in _UNREADABLE:
            d.facets.append(Facet("state", "unreadable", STATE_LABEL["unreadable"], 1.0, "extract:" + str(f.x_status)))
        # 年度：名前・題名・本文の日付から（更新時刻からは付けない）
        for x in sorted((x for x in d.facets if x.facet == "period" and x.source != "mtime"), key=lambda x: -x.score):
            m = re.fullmatch(r"FY(\d{4})", x.value) or re.fullmatch(r"(\d{4})-(\d{2})", x.value)
            if m is None:
                continue
            y = int(m.group(1))
            if m.lastindex == 2 and int(m.group(2)) < fy_start:
                y -= 1
            year_of[fid] = f"{y}年度"
            break
        for facet, sc in TAG_FROM_CLASS:
            cls = next((x for x in d.facets if x.facet == facet), None)
            if cls is not None and cls.source != "cluster" and not cls.value.startswith("t:") and cls.score >= 0.3:
                add.append((_head_word(cls.label), sc, facet))
        adds[fid] = add
    ycount = Counter(year_of.values())
    for fid, add in adds.items():
        d = out[fid]
        yt = year_of.get(fid)
        if yt and (ycount[yt] < YEAR_SKIP_MIN or ycount[yt] <= YEAR_MAX_SHARE * len(files)
                   or ycount[yt] < YEAR_DOMINANT * len(year_of)):
            add.append((yt, 0.5, "period"))
        have = {textkit.fold(x.value) for x in d.facets if x.facet == "tag"}
        for w, sc, kind in add:
            k = textkit.fold(w)
            if not k or k in have or len(w) > 20:
                continue
            have.add(k)
            d.tags.append((w, kind))
            d.facets.append(Facet("tag", w, w, sc, f"{kind}:fact"))


_YEAR_IN_ID = re.compile(r"(?<!\d)(?:20)?(\d{2})[-_]?(?:[A-Za-z]{1,2}[-_]?)?\d{2,}")


def _yearish(display: str, mtimes: list[int]) -> bool:
    """番号に年（2 桁か 4 桁）が入っているか（CL24-049、K23073、4M-24-057、共研25-016、PJ-2026-0347）。
    年は、その番号を持つファイルの更新年の前後 3 年に入るものだけ（品番の「2925」を年とみなさない）。"""
    if not mtimes:
        return False
    import datetime as _dt
    years = sorted(_dt.datetime.fromtimestamp(t / 1e9).year for t in mtimes)
    mid = years[len(years) // 2] % 100
    for m in _YEAR_IN_ID.finditer(display):
        if abs(int(m.group(1)) - mid) <= 3:
            return True
    return False


def _party_hints(files: dict[int, FileFeat], out: dict[int, FileDesc], own: set[str]) -> int:
    """フォルダ名・ファイル名に出る相手先の別の書き方（「sp-kitakami」「SP北上」）を、分かっている相手先に寄せた候補を
    facet＝party_hint（value＝相手先、label＝「別の書き方 → 相手先」、source＝alias）で残す。相手先（party）は変えない。
    相手先の名前どうし（「感染委員会」と「院内感染対策委員会」）も寄せる。戻り値は付けたファイルの数。"""
    pf: Counter[str] = Counter()
    plabel: dict[str, str] = {}
    for d in out.values():
        for x in d.facets:
            if x.facet == "party":
                pf[x.value] += 1
                plabel.setdefault(x.value, x.label)
    if not pf:
        return 0
    for k in own:
        pf.setdefault(k, 1)
    names: set[str] = set()
    for f in files.values():
        parts = f.rel_path.split("/")
        names.update(parts[:-1])
        names.add(parts[-1].rsplit(".", 1)[0])
    names.update(pf)
    aliases = partyalias.resolve(sorted(names), dict(pf), own)
    if not aliases:
        return 0
    hits = partyalias.file_parties(files, aliases)
    for fid, d in out.items():
        have = {x.value for x in d.facets if x.facet == "party"}
        for k in list(have):
            al = aliases.get(k)
            if al is not None:
                hits.setdefault(fid, []).append((k, al))
        seen: set[str] = set()
        for _c, al in hits.get(fid, ()):
            if al.party in have or al.party in seen:
                continue
            seen.add(al.party)
            d.facets.append(Facet("party_hint", al.party, f"{al.alias} → {plabel.get(al.party, al.party)}",
                                  round(partyalias.S_ALIAS * al.score, 3), "alias"))
    return sum(1 for d in out.values() if any(x.facet == "party_hint" for x in d.facets))


def _spans_work(g: Group, files: dict[int, FileFeat], out: dict[int, FileDesc]) -> bool:
    """番号の群が 1 通の書類でなく 1 つの取引・仕事の鍵として使われているか（番号の頭の英字で決めない。perturb_check 2 回目）：
    構成員の文書の種類が 2 つ以上（発注書・出荷予定・結果の報告）か、3 件以上が最上位の 2 つ以上の置き場にまたがる。"""
    mem = [m for m in g.members if m in files]
    kinds = {out[m].doctype for m in mem if m in out and out[m].doctype}
    tops = {files[m].rel_path.split("/", 1)[0] for m in mem}
    return len(kinds) >= 2 or (len(mem) >= 3 and len(tops) >= 2)


def _break_project_ties(out: dict[int, FileDesc]) -> None:
    """同じ点で並んだ案件の選び方を、番号の文字（英字の頭）の並び順に任せない（perturb_check：頭を替えると選ばれる案件が
    入れ替わった）。名前・フォルダ名に出る資料の数、次に付いた資料の数で決め、1 位だけ点を 0.01 上げる（1.0 なら他を下げる）。"""
    in_path: Counter[str] = Counter()
    n_files: Counter[str] = Counter()
    for d in out.values():
        seen: set[str] = set()
        for x in d.facets:
            if x.facet == "project":
                n_files[x.value] += x.value not in seen
                seen.add(x.value)
            if x.facet in ("project", "number") and x.source in ("name", "path"):
                in_path[x.value.split(":", 1)[-1]] += 1
    for d in out.values():
        ps = [x for x in d.facets if x.facet == "project"]
        if len({x.value for x in ps}) < 2:
            continue
        top = max(x.score for x in ps)
        tied = {x.value for x in ps if x.score >= top - 0.005}
        if len(tied) < 2:
            continue
        rank = sorted(tied, key=lambda k: (-in_path[k], -n_files[k]))
        a, b = rank[0], rank[1]
        if (in_path[a], n_files[a]) == (in_path[b], n_files[b]):
            continue   # 決め手が無ければそのまま
        for i, x in enumerate(d.facets):
            if x.facet != "project":
                continue
            if x.value == a and top < 1.0:
                d.facets[i] = Facet(x.facet, x.value, x.label, round(min(1.0, top + 0.01), 3), x.source)
            elif x.value != a and x.value in tied and top >= 1.0:
                d.facets[i] = Facet(x.facet, x.value, x.label, round(top - 0.01, 3), x.source)


def _number_facets(files: dict[int, FileFeat], groups: list[Group], out: dict[int, FileDesc]) -> None:
    roles: dict[str, Counter[str]] = defaultdict(Counter)
    disp: dict[str, str] = {}
    for f in files.values():
        name = f.name_info.norm
        for k, o in f.ids.items():
            i = name.find(o.display)
            before = name[:i] if i >= 0 else ""
            r = id_role(o.display, before)
            roles[k][r] += 1
            disp.setdefault(k, o.display)
    # 頭や項目名で分からない番号は、その番号を持つファイルの文書の種類の多数で決める（見積書なら見積番号）
    by_doc = {"見積書": "estimate", "請求書": "invoice", "発注書": "order", "注文請書": "order", "契約書": "contract",
              "納品書": "delivery", "議事録": "meeting"}
    doc_votes: dict[str, Counter[str]] = defaultdict(Counter)
    for f in files.values():
        dt = out[f.id].doctype if f.id in out else None
        for k in f.ids:
            doc_votes[k][by_doc.get(dt or "", "number")] += 1
    role_of: dict[str, str] = {}
    for k, c in roles.items():
        r = c.most_common(1)[0][0] if c else "number"
        if r == "number":
            v = doc_votes[k].most_common(1)[0] if doc_votes[k] else ("number", 0)
            if v[0] != "number" and v[1] * 2 > sum(doc_votes[k].values()):
                r = v[0]
        role_of[k] = r
    case_keys: dict[str, Group] = {}
    for g in groups:
        if g.kind == "case" and g.status != "candidate" and g.extra.get("identifier"):
            case_keys[g.gkey] = g
    for fid, f in files.items():
        for k, o in f.ids.items():
            r = role_of.get(k, "number")
            src = "name" if "filename" in o.sources else ("path" if "path" in o.sources else
                                                          ("title" if "title" in o.sources else "body"))
            sc = {"name": 0.9, "path": 0.8, "title": 0.7, "body": 0.6}[src]
            if r == "project":
                out[fid].facets.append(Facet("project", k, disp.get(k, o.display), sc, src))
            else:
                out[fid].facets.append(Facet("number", f"{r}:{k}", f"{ROLE_LABEL[r]} {disp.get(k, o.display)}",
                                             sc, src))
    # 番号の案件の群（自動。候補の層は除く）の構成員は、その番号の案件に属する（番号の役割が「案件」でなくても。
    # 工事番号「K23073」・共同研究の番号「共研25-016」のような、案件ごとの番号で群ができたもの）
    for k, g in case_keys.items():
        if role_of.get(k, "number") not in ("project", "number") and not _spans_work(g, files, out):
            continue   # 見積番号・請求番号などの書類の番号の群は案件にしない（複数の種類の文書・置き場にまたがるものは除く）
        if role_of.get(k) != "project" and not _yearish(disp.get(k, k), [files[m].mtime_ns for m in g.members if m in files]):
            continue   # 年を含まない番号（品番・設備番号「A4946-47」「MC-18」）は製品・設備そのもので、1 つの事柄ではない
        for fid in g.members:
            d = out.get(fid)
            if d is None or any(x.facet == "project" and x.value == k for x in d.facets):
                continue
            own_id = k in files[fid].ids if fid in files else False
            d.facets.append(Facet("project", k, disp.get(k, str(g.extra.get("identifier") or k)),
                                  0.85 if own_id else 0.7, "group" if not own_id else "body"))
    _paired_records(files, groups, out, role_of, disp)
    # 案件名だけの群（「件名：倉庫予約システム更新」）も案件
    for g in groups:
        if g.kind == "case" and g.status != "candidate" and g.extra.get("case_name") and not g.extra.get("identifier"):
            for fid in g.members:
                if fid in out:
                    out[fid].facets.append(Facet("project", "n:" + g.gkey, str(g.extra["case_name"]), 0.7,
                                                "filename" if g.extra.get("title_match") else "body"))


# 第 24 回：相手先・物件の番号（フォルダ名で名前と対になる番号）の定期の記録は、案件のまとまりからは外す（case.detect）が、
# 整理案で相手先ごとに分かれるように、「番号＋並びの名前」の事柄（project。値「〈番号の鍵〉#r:〈並びの名前〉」、
# 見せる名前「〈番号〉 〈並びの名前〉」、点 0.7、source=group）を付ける。相手先の事柄（番号の案件）とは別の値にする
# （同じ値にすると j −0.09：記録が案件の葉に混ざる。別の値で j +0.66）


def _paired_records(files: dict[int, FileFeat], groups: list[Group], out: dict[int, FileDesc],
                    role_of: dict[str, str], disp: dict[str, str]) -> None:
    rec_all = {m for g in groups if g.kind == "record" and g.status != "candidate" for m in g.members}
    paired = case.paired_codes(files)
    by_k: dict[str, set[int]] = defaultdict(set)
    if not paired:
        return
    for fid, f in files.items():
        for k in f.ids.keys() & paired.keys():
            if f.ids[k].sources & case.GROUP_SOURCES:
                by_k[k].add(fid)
    # case.detect が対になる番号の案件から外した記録だけ（記録だけの番号の記録にも付ける形は k −0.21 で不採用）
    for k, fids in by_k.items():
        if len(fids) < 2 or role_of.get(k, "number") not in ("project", "number"):
            continue
        rec = (fids & rec_all) | case._runs(files, fids, k)
        if len(rec) < 2:
            continue
        for fid in rec:
            d = out.get(fid)
            dk = disp.get(k, files[fid].ids[k].display)
            f = files[fid]
            ni = f.name_info
            shown = re.sub(r"^[\s_\-・.]+|[\s_\-・.]+$", "",
                           remove_spans(ni.norm, ni.dates + ni.versions + ni.ids)) or case.run_stem(f, k)
            v, lab = f"{k}#r:{case.run_stem(f, k).lower()}", f"{dk} {shown}".strip()
            if d is None or any(x.facet == "project" and x.value == v for x in d.facets):
                continue
            d.facets.append(Facet("project", v, lab, 0.7, "group"))


_WHERE = ("name", "title", "heading", "body")
_WHERE_W = {"name": 2.0, "title": 1.5, "heading": 1.2, "body": 0.5}
BODY_MIN_TF = 2   # 本文（見出しの外）の語は、その文書の中で繰り返し出るものだけタグにする（1 回だけの語は切れ端になりやすい）
# 資料ごとの語（第 15 回）：名前・題名・本文の最初の行（見出し）の名詞句を、ほかの資料に出なくてもその資料のタグにする
# （1 件にしか出ない語は上の数え方では捨てる。参照のタグの多くはその資料の名前・表題に固有の句）。汎用の語・書類の呼び方だけの句は出さない
TITLE_PHRASES = 2      # 足す句の数（0 で切）
# 汎用の語だけの句・人の呼び方・表の列見出しは出さない（第 16 回。案にあって参照に無いタグを減らす）
# 作業・扱いを言うだけの一般の語（句がこれと汎用の語だけでできていれば出さない）
_PHRASE_GENERIC = {textkit.fold(w) for w in (
    "確認", "結果", "検討", "メモ", "依頼", "承認", "修正", "対応", "運用", "評価", "企画", "実施", "計画", "案", "素案", "注意",
    "取扱", "取扱い", "取扱注意", "形式", "旧", "旧形式", "先方", "出欠", "件数", "データ", "ルール", "利用", "一覧", "資料",
    "報告", "記録", "まとめ", "方針", "手順", "対策", "改善", "変更", "見直し", "準備", "日程", "予定", "連絡", "共有", "その他",
    "覚え書き", "覚書", "書き方", "決まり")}
TITLE_PHRASE_MAX = 10  # 句の長さの上限（長い句は後ろの語を落とす）


# 送り仮名だけのひらがなを含む句（「問い合わせ対応」「引継ぎ」「振り返り」）も出す（第 19 回。okurigana_word）
_PARTICLES = {"の", "を", "に", "と", "で", "は", "が", "へ", "や", "も", "から", "まで", "より"}


def okurigana_word(w: str) -> bool:
    """ひらがなが漢字の送り仮名だけの語か（「問い合わせ」「引継ぎ」「振り返り」）。文の切れ端（「についての」）や
    助詞で語をつないだもの（「鍵の管理」）は違う。漢字で始まり、ひらがなのまとまりはどれも 1〜2 字で漢字の直後にあり、助詞 1 字でない。"""
    if not w or not re.match(r"[一-龥々]", w) or re.search(r"[ぁ-ゖ]方$", w):
        return False   # 「使い方」「進め方」（やり方を言うだけの語）
    for m in re.finditer(r"[ぁ-ゖ]+", w):
        h = m.group(0)
        if len(h) > 2 or h in _PARTICLES or not re.match(r"[一-龥々]", w[m.start() - 1]):
            return False
    return True


def title_phrases(text: str) -> list[str]:
    """名前・表題の名詞句（「名刺管理の方針」→ 名刺管理・方針。汎用の語・書類の呼び方だけのものは除く）。"""
    out: list[str] = []
    for run in jatext.noun_runs(nfkc(text or "")):
        toks = [t for t in run if t.sub != "人名" and t.pos != "数" and not _HAS_DIGIT.search(t.surface)]
        while toks and toks[-1].pos == "接頭":
            toks = toks[:-1]
        while len(toks) > 1 and len("".join(t.surface for t in toks)) > TITLE_PHRASE_MAX:
            toks = toks[:-1]
        w = "".join(t.surface for t in toks)
        k = textkit.fold(w)
        if len(w) < 2 or len(w) > TITLE_PHRASE_MAX or k in STOP_TAGS or w in GENERIC_WORDS or k in GENERIC_WORDS:
            continue
        if re.fullmatch(r"[A-Za-z]{1,2}|[a-z0-9_.\-]+|[\W_]+", w) or w in _DOC_SUFFIX_BARE or \
                (re.search(r"[ぁ-ゖ]", w) and not okurigana_word(w)):
            continue
        if (w.endswith(("様", "殿", "時", "別")) or all(
                textkit.fold(t.surface) in _PHRASE_GENERIC or t.surface in orgtopics.GENERIC_NAMES for t in toks)):
            continue   # 人の呼び方（「Ｍ様」）、切り口（「時間帯別」）、汎用の語だけの句（「検討メモ」「確認結果」「承認依頼」）
        if w.endswith("向け") or (len(toks) == 1 and len(w) <= 2 and toks[0].pos == "名詞" and not toks[0].oov):
            continue   # 「新人向け」、一般の語 1 つ（「方針」「結果」）
        dt = textkit.doctype_of(w)
        if dt and dt[1] == k:
            continue   # 書類の呼び方だけ（「議事録」「報告書」）。文書の種類のタグは別に付く
        if w not in out:
            out.append(w)
    return out
BODY_MAX_DF = 0.05   # 本文の語は、ほかの文書に少ないもの（文書の 5% 以下。最低 3 件）だけ


def _tags(files: dict[int, FileFeat], names: dict[int, str], heads: dict[int, str], out: dict[int, FileDesc],
          check: Callable[[], None] | None = None, own: set[str] | None = None,
          dv: orgtopics.DocVectors | None = None, release_heads: bool = False) -> None:
    """1 回なめて文書頻度と左右の隣の語を数え、ファイルごとの候補は詰めた形（語の参照・回数の配列・場所の番号）で持つ。
    1 件にしか出ない語は数え終わったら捨てる（10 万件のメモリ。Codex 第 2 回 3 章）。"""
    def cands_of(fid: int, ctx: dict[str, list[Any]] | None) -> dict[str, _Cand]:
        f = files[fid]
        cands: dict[str, _Cand] = {}
        on = dv is not None
        r_name: list[list[jatext.Tok]] | None = [] if on else None
        r_title: list[list[jatext.Tok]] | None = None
        r_first: list[list[jatext.Tok]] | None = None
        r_lead: list[list[jatext.Tok]] | None = [] if on else None
        r_body: list[list[jatext.Tok]] | None = [] if on else None
        _cands(names[fid], "name", _WHERE_W["name"], cands, ctx, r_name)
        if TITLE_PHRASES:
            tl = [] if f.name_info.generic else [names[fid]]
            if f.title:
                tl.append(f.title)
            if fid in heads:
                fl = heads[fid].partition("\n")[0]
                if "\t" not in fl and "," not in fl and len(fl) <= 40:
                    tl.append(fl)   # 表の最初の行は列の見出し（「貸出日」「借用者」）なので使わない
            ph: list[str] = []
            for t in tl:
                for w in title_phrases(t):
                    if w not in ph:
                        ph.append(w)
            if ph:
                title_ph[fid] = tuple(sys.intern(w) for w in ph[:4])
        if f.title and textkit.fold(f.title) != textkit.fold(names[fid]):
            r_title = [] if on else None
            _cands(f.title, "title", _WHERE_W["title"], cands, ctx, r_title)
        elif f.title:
            r_title = r_name
        if fid in heads:
            first, _sep, rest = heads[fid].partition("\n")
            # 本文の最初の行（題名が無い文書の見出し）。題名と同じなら題名として数えた
            if "\t" in first or len(first) > 40:
                rest = heads[fid]   # 表の列見出し・長い文は見出しではない
            elif not f.title or textkit.fold(first) != textkit.fold(f.title):
                r_first = [] if on else None
                _cands(first, "heading", _WHERE_W["heading"], cands, ctx, r_first)
            else:
                r_first = r_title
            if rest and on:
                # 分野・主題の入力は本文の冒頭（orgtopics.LEAD_CHARS 字）とそれ以降で重みが違うので、行の切れ目で分けて読む
                lim = orgtopics.LEAD_CHARS - (len(first) + 1 if r_first is not None else 0)
                cut = rest.rfind("\n", 0, lim) if len(rest) > lim else len(rest)
                cut = cut if cut > lim // 2 else min(len(rest), max(0, lim))
                _cands(rest[:cut], "body", _WHERE_W["body"], cands, ctx, r_lead)
                if rest[cut:]:
                    _cands(rest[cut:], "body", _WHERE_W["body"], cands, ctx, r_body)
            elif rest:
                _cands(rest, "body", _WHERE_W["body"], cands, ctx)
        if dv is not None:
            dv.begin()
            # 機器・取り込みが付けた名前（「SCAN_…」「FAX_…」）は、主題の語・名前の句にしない（タグには残す。第 25 回）
            dv.add("name", [] if _device_name(names[fid]) else (r_name or []))
            dv.add("title", r_title if r_title is not None else (r_first or []))
            if r_title is not None and r_first is not None and r_first is not r_title:
                dv.add("heading", r_first)
            dv.add("lead", (r_first or []) + (r_lead or []))
            dv.add("body", r_body or [])
            if fid in heads:
                # 件名・表題の欄（「件名\t乳製品の売価改定」）は見出しと同じに見る（事柄の名前の句。第 11 回）
                for m in _SUBJECT_FIELD.finditer(heads[fid][:orgtopics.LEAD_CHARS]):
                    dv.add_events_strong(jatext.noun_runs(m.group(1)))
            extra = []
            if fid in heads:
                th = orgtopics.table_header(heads[fid])
                if th:
                    raw: list[list[jatext.Tok]] = []
                    _runs(th, raw)
                    dv.add("table", raw)
            if f.slide_titles:
                extra.append(" ".join(f.slide_titles[:12]))
            if extra:
                raw2: list[list[jatext.Tok]] = []
                _runs(" ".join(extra), raw2)
                dv.add("heading", raw2)
            dv.end(fid)
        return cands

    ctx: dict[str, list[Any]] = {}
    title_ph: dict[int, tuple[str, ...]] = {}   # 資料ごとの語（TITLE_PHRASES）
    df: Counter[str] = Counter()
    seen_sha: set[str] = set()
    copies: Counter[str] = Counter(f.sha256 for f in files.values() if f.sha256)
    dup_keys: dict[str, set[str]] = {}
    packed: dict[int, tuple[tuple[str, ...], array, bytes]] = {}
    for i, (fid, f) in enumerate(files.items()):
        if check is not None and i % 500 == 0:
            check()
        cands = cands_of(fid, ctx)
        if release_heads:
            heads.pop(fid, None)   # この後は使わない（呼ぶ側が辞書を先に済ませたとき）
            if i % 20000 == 19999:
                release_memory()   # 放した本文の頭のページを OS に返す（10 万件の最大メモリ。第 14 回）
        keys = tuple(sys.intern(k) for k in cands)
        packed[fid] = (keys, array("H", (min(65535, cands[k].tf) for k in keys)),
                       bytes(_WHERE.index(cands[k].where) for k in keys))
        if f.sha256 and copies[f.sha256] >= 2:
            # 中身が同じ写しは 1 文書に数える。名前・題名の語は写しごとに違うので、写しの語を合わせて数える
            # （どの写しが先に来ても同じ。Codex 第 27 回 中 2・中 9）
            seen_sha.add(f.sha256)
            dup_keys.setdefault(f.sha256, set()).update(keys)
            continue
        if f.sha256:
            seen_sha.add(f.sha256)
        df.update(keys)
    for ks in dup_keys.values():
        df.update(ks)
    del dup_keys
    if dv is not None:
        dv.finish()
    n_docs = max(1, len(seen_sha) + sum(1 for f in files.values() if not f.sha256))
    max_df = max(3, int(0.25 * n_docs))
    body_max_df = max(3, int(BODY_MAX_DF * n_docs))
    # 1 件にしか出ない語は使わない（ここで捨てて、以降の表を小さくする）
    for k in [k for k, v in df.items() if v < 2]:
        del df[k]
    for k in [k for k in ctx if k not in df]:
        del ctx[k]   # 写しを作らずに消す（10 万件で表を 2 つ持たない）
    for fid, (keys, tfs, wh) in packed.items():
        keep = [j for j, k in enumerate(keys) if k in df]
        if len(keep) < len(keys):
            packed[fid] = (tuple(keys[j] for j in keep), array("H", (tfs[j] for j in keep)), bytes(wh[j] for j in keep))

    # 入れ子の語の抑制（C-value の考え方）：長い語の中にしか出ない語は使わない
    longer: dict[str, list[int]] = {}   # 語 → [長い語の出た数の和, 長い語の数]（平均だけ使う。10 万件で一覧を持たない）
    for k in df:
        if len(k) < 3:
            continue
        dk = df[k]
        for i in range(len(k)):
            for j in range(i + 2, len(k) + 1):
                sub = k[i:j]
                if sub != k and sub in df:
                    lo = longer.get(sub)
                    if lo is None:
                        longer[sub] = [dk, 1]
                    else:
                        lo[0] += dk
                        lo[1] += 1

    def good(s: str) -> bool:
        d = df[s]
        if d < 2 or d > max_df:
            return False
        lo = longer.get(s)
        if lo and d - lo[0] / lo[1] <= 0:
            return False
        lr = ctx.get(s)
        if lr is not None and lr[2] >= 2:
            for side, edge in ((lr[0], "^"), (lr[1], "$")):
                if side != _DIVERSE and side != edge:
                    return False   # いつも同じ語が隣に付く（それを含む長い語が本体）
        return True

    # 様式の項目名（2 件以上の様式に出るもの）は、本文から取ったときはタグにしない（「有効期限」「出張先」）
    lab_count: Counter[str] = Counter()
    for f in files.values():
        lab_count.update({textkit.fold(x) for x in f.label_display.values()})
    form_labels = {k for k, v in lab_count.items() if v >= 2}
    del lab_count
    # 使える語を先に全部決めてから、隣の語の表と入れ子の表を放す（ファイルごとのタグ・ベクトルを作る間に持たない。
    # 10 万件の最大メモリ。第 11 回）
    good_set = {k for k in df if good(k)}
    ctx.clear()
    longer.clear()
    party_keys: set[str] = set()
    for d in out.values():
        for x in d.facets:
            if x.facet == "party":
                party_keys.add(x.value)
    own_keys = set(own or ())
    party_projects = {x.value for d in out.values() if d.party for x in d.facets if x.facet == "project"}
    for i, fid in enumerate(files):
        if check is not None and i % 500 == 0:
            check()
        keys, tfs, wh = packed.pop(fid)
        cands = {k: _Cand(_WHERE_W[_WHERE[w]], tf, _WHERE[w]) for k, tf, w in zip(keys, tfs, wh)}
        scored: list[tuple[float, str, str]] = []
        for s, c in cands.items():
            if s not in good_set or (c.where == "body" and textkit.fold(s) in form_labels):
                continue
            idf = math.log((n_docs + 1) / (df[s] + 0.5))
            sc = c.weight * (1.0 + math.log(c.tf)) * idf * (1.0 + 0.15 * min(len(s), 8))
            scored.append((sc, s, c.where))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if dv is None or out[fid].party or any(x.facet == "project" and x.value in party_projects
                                               for x in out[fid].facets):
            # orgtopics を使うとき、相手先で候補になる案件だけが語の重心を使う。
            out[fid].vector = {s: sc for sc, s, _w in scored[:VECTOR_TERMS]}
        chosen: list[tuple[str, str, float]] = []
        sheet = files[fid].family == "sheet"
        for sc, s, where in scored:
            if where == "body" and (sheet or cands[s].tf < BODY_MIN_TF
                                    or df[s] > body_max_df or (BODY_MIN_TF > 1 and textkit.doctype_of(s))):
                continue   # 表の中の値（費目・研修名）、本文に 1 回だけ出た語、多くの文書に出る語、本文で触れた書類の名前はタグにしない
            if any(s in t or t in s for t, _w, _sc in chosen):
                continue
            chosen.append((s, where, sc))
            if len(chosen) >= MAX_TAGS:
                break
        d = out[fid]
        tph = title_ph.pop(fid, ()) if TITLE_PHRASES else ()
        if tph:
            # 資料ごとの語：選んだタグと重ならない名前・表題の句を足す（点は選んだタグより低く）
            add = 0
            for w in tph:
                if add >= TITLE_PHRASES:
                    break
                if any(w in t or t in w for t, _w, _sc in chosen) or textkit.party_key(w) in own_keys:
                    continue
                d.tags.append((w, "topic"))
                d.tag_where[w] = "title"
                d.facets.append(Facet("tag", w, w, 0.4, "topic:title"))
                add += 1
        if not chosen:
            continue
        top = chosen[0][2]
        for s, where, sc in chosen:
            key = textkit.party_key(s)
            if key in own_keys:
                continue   # 自分の組織の名前はタグにしない（どのファイルにも付いて区別にならない）
            if key in party_keys:
                kind = "party"
                s = key   # 「白浜精工株式会社」→「白浜精工」（相手先の寄せた名前）
                if any(t == s for t, _k in d.tags):
                    continue
            elif _DEPT_SUFFIX.search(s) or s in DEPT_WORDS:
                kind = "dept"
                if where not in ("name", "title"):
                    continue   # フォルダ名・本文の署名の部署はタグにしない（参照のタグにほとんど無く、誤りの上位だった）
            elif (dts := textkit.doctype_of(s)) and dts[1] == textkit.fold(s):
                kind = "doctype"
            else:
                kind = "topic"
            d.tags.append((s, kind))
            d.tag_where[s] = where
            d.facets.append(Facet("tag", s, s, round(0.4 + 0.6 * sc / top, 3), f"{kind}:{where}"))
    # 文書の種類はタグにも出す（名前・題名・本文の最初の行から分かったもの）
    for fid, d in out.items():
        if fid in files:
            _name_tags(files[fid], names[fid], d)
        dword = d.doctype_word
        if not dword or fid not in files or any(kind == "doctype" or s == dword for s, kind in d.tags):
            continue
        if textkit.doctype_of(dword) is None:
            continue   # 書類の種類の辞書に無い呼び方はタグにしない
        d.tags.append((dword, "doctype"))
        src = next((x.source for x in d.facets if x.facet == "doctype"), "name")
        d.tag_where[dword] = src
        d.facets.append(Facet("tag", dword, dword, 0.7, f"doctype:{src}"))


# 名前・題名から確かに取れる型のタグ（第 19 回。整理案の担当の tag_anatomy の (b)：名前・題名に字として出るのに案に無いタグ）：
# 書類の種類を名前の具体的な複合語で（「手順書」でなく「業務手順書」、「台帳」でなく「資産台帳」）と、「第 N 回」
_ROUND = re.compile(r"第\s*(\d{1,3})\s*回")


def _add_tag(d: FileDesc, w: str, kind: str, where: str, sc: float) -> None:
    d.tags.append((w, kind))
    d.tag_where[w] = where
    d.facets.append(Facet("tag", w, w, sc, f"{kind}:{where}"))


def _name_tags(f: FileFeat, name: str, d: FileDesc) -> None:
    have = {textkit.fold(s) for s, _k in d.tags}
    texts = [("name", name)] + ([("title", f.title)] if f.title else [])
    for where, t in texts:
        cw = doctype_by_suffix(t)
        if not cw or textkit.fold(cw) in have or re.search(r"[ぁ-ゖ]", cw) or cw[0] in "等及並各又":
            continue
        # 今の書類のタグ（「手順書」「台帳」）がその複合語の終わりなら、複合語に置き換える
        short = [s for s, k in d.tags if k == "doctype" and len(s) < len(cw) and cw.endswith(s)]
        if d.doctype_word and len(d.doctype_word) < len(cw) and cw.endswith(d.doctype_word):
            short.append(d.doctype_word)
        if not short and any(k == "doctype" for _s, k in d.tags):
            break
        d.tags[:] = [(s, k) for s, k in d.tags if s not in short]
        d.facets[:] = [x for x in d.facets if not (x.facet == "tag" and x.value in short)]
        d.doctype_word = cw
        _add_tag(d, cw, "doctype", where, 0.7)
        have.add(textkit.fold(cw))
        break
    for where, t in texts:
        m = _ROUND.search(nfkc(t))
        if m:
            w = f"第{int(m.group(1))}回"
            if textkit.fold(w) not in have:
                _add_tag(d, w, "number", "fact", 0.5)   # 番号の性質の事実のタグ（文字の語のタグとは別に扱う）
                have.add(textkit.fold(w))
            break


def facets_by_file(desc: dict[int, FileDesc]) -> dict[int, list[Facet]]:
    return {fid: d.facets for fid, d in desc.items() if d.facets}
