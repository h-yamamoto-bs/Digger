"""業務の分野（function）と主題（subject）：その組織自身のフォルダから学ぶ最上位と、中身の近さで分ける主題。

研究の担当の方法（review/research_subject.md 5 章）を製品の形にしたもの。生成 AI も外部の辞書も使わない。

1. 文書の入力：名前・題名（無ければ本文の 1 行目）2.0、見出し 1.0、表の列見出し 1.5、本文の冒頭 600 字 1.0、それ以降 0.5。
   語は名詞のまとまりの 2 文字以上の語と、隣り合う 2 語の複合語。TF-IDF（全体の半分を超える文書に出る語は捨てる）、L2 正規化。
   describe.py のタグの候補を作るときの形態素の並びをそのまま使う（形態素解析は 1 回）。
2. 元のフォルダの種類（folder_path。一般の言葉だけ）：個人の根・仮置き・控え・年月・一般の名前を飛ばし、意味のある名前の並びを作る。
3. 最上位：意味のある名前の 1 段目を教師にして、kNN（教師の上位 5 件）＋最上位ごとの重心（1 件抜き、温度 0.05）を半々に混ぜ、
   自分の置き場の事前（β×重み）を足す。版違い・写し・案件の群でならす。3 回くり返し、2 回目からは重心に教師でないファイルも入れる。
   教師を 1 件ずつ抜いた kNN の正解率が偶然（多数派の割合）をほとんど超えないとき（κ < GATE）は、置き場のフォルダは中身で
   分けられていないとみなし、最上位も中身のまとまりから作る（content_tops）。
4. 主題：最上位ごとに、近さ（cos）＋同じ 2 段目の元フォルダ・同じ名前の元フォルダ・版違い・案件のつながりで、平均連結の
   階層クラスタリング。しきい値は大きさの目標（SUB_TARGET 件）に近くなるものを選ぶ。小さいまとまりは近い大きいまとまりへ。
5. 名前：構成員の過半が共有する元フォルダの名前 → 過半が同じ辞書の主題（subject.py）→ 特有の名詞句 → 過半に届かない辞書の主題。
   兄弟と包含しあわない名前を大きいまとまりから選ぶ。

10 万件のために：全ペアの近さは持たない。語の転置索引で各ファイルの近いファイル（上位 KNN_EDGES 件）だけを求め、主題の
クラスタリングは DENSE_MAX 件以下の最上位では全ペア、それより大きい最上位では近いファイルの辺と群・フォルダのつながりの辺だけで
行う（辺の無い組の近さは 0）。文書ベクトルは大きいデータでは VEC_TERMS 語に絞る。

戻り値は file_id → [function, subject]。function の value は "org:" ＋最上位の鍵（中身から作った最上位は "grp:" ＋名前の鍵）、
subject の value は "<function の value>_" ＋主題の名前の鍵（整理の担当の約束）。source は function が folder（自分の置き場の
最上位）／neighbor（中身・群で別の最上位へ）／cluster（中身だけで作った最上位）、subject は cluster。
"""
from __future__ import annotations

import functools
import heapq
import math
import re
import sys
import unicodedata
import zlib
from array import array
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

from . import jatext, textkit
from .facets import Facet

# ------------------------------------------------------------------ 設定（研究の推奨。research_subject.md 5.8）
K = 5                 # 最上位の kNN の近い教師の数
BETA = 0.5            # 自分の置き場の事前の重み
CW = 0.5              # 重心の票の割合（残りは kNN）
TAU = 0.05            # 重心の cos を確率にする温度
SMALL_TOP = 0.06      # 最上位の候補にする教師の割合の下限
MIN_TEACH = 3         # 最上位の候補にする教師の数の下限
CASE_W = 1.5          # 群でならすときの案件の群の重み（版違い・写しは 1.0）
ITERS = 3
SELF_TRAIN = 0.5      # 2 回目からの重心に入れる、教師でないファイルの重み（確からしさ×これ）
GATE = 0.25           # κ がこれ未満なら置き場のフォルダを使わない
WEAK_W = 0.5          # 仮置き・個人・控えの下の教師の重み
GENERIC_W = 0.6       # 部署の直下の雑多な場所（資料・メモ）の教師の重み
SUB_TARGET = 5.0      # 主題の大きさの目標
SUB_HI = 15
# 採用済みの決まり（以前は切り替え。第 20 回で畳んだ）：語として読めない元のフォルダ名（識別子の羅列）を最上位・主題の名前に
# 使わない（perturb_check。中の資料が分かるときは、英字 2 字以上と数字が混ざる名前「dcjth3」も読めない：整理案の第 10 回に
# そろえる。unreadable）。入れ物の段（年度・共有の根）を中身の κ で見分けて 1 段下ろす（第 18 回。_split_containers）
CONTAINER_SHARE = 0.3    # 教師のこの割合以上を持つ最上位の鍵だけ見る
CONTAINER_GAIN = 0.15    # 下ろすのは、κ がこれ以上上がるとき
KEY_MIN_LIFT = 1.0       # 最上位の鍵の教師の kNN の正解率が、鍵の割合のこの倍未満なら教師にしない（第 18 回。0 で切）
FOLDER_BONUS = 0.3    # 同じ 2 段目の元フォルダ
ANYKEY_BONUS = 0.2    # 最上位を除くどこかの段で同じ名前の元フォルダ
GROUP_BONUS = 0.2     # 同じ版違い・写しの群
CASE_BONUS = 0.5      # 同じ案件の群
DICT_TOP_W = 0.2      # 最上位の票に足す「辞書の主題 → 最上位」の分布の重み
DICT_TOP_MIN = 2.0    # その分布を使う教師の重みの和の下限
DICT_BONUS = 0.1      # 辞書の主題が同じ（組織のフォルダを使う場合の最上位の中だけ。中身だけの場合は dev300 で下がった）
# 採用済み（旧 PARENT_AVOID）：主題の名前に最上位と同じ名前を使わない（研究の実装は同じ名前なら主題なし）
FOLDER_SURE = 0.55    # 自分の置き場の最上位のままのファイルの確からしさの下限
ATTACH = 0.1          # 小さいまとまりを大きいまとまりへ付ける近さの下限
MIN_SUB = 3
FIT_MIN = 0.15        # 主題の他の構成員との平均の近さがこれ未満で、主題の名前がファイルを言い表さないものは確からしさを下げる
WEAK_FIT_SCORE = 0.45 # その確からしさ（0.5 未満で整理の側は要確認）。設定 topic_weak_fit_review が true のとき
PAIR_MIN = 0.3        # 2 件のまとまりを主題にする 2 件のつながりの下限（1.0 以上なら 2 件のまとまりは作らない）
NAME_SHARE = 0.5
# 採用済み（旧 WEAK_NAME_FILTER）：中身を言わない名前（期間だけ・切り口だけ・まとまりの外に多い句）を使わない
OVERLAP_POLICY = "none"  # 候補がどれも兄弟と包含しあうまとまり："number"（連番）／"merge"（兄弟へ）／"none"（主題にしない）
# 採用済み（旧 UNNAMED_NO_SUBJECT）：名前の手がかりが無いまとまりは主題にしない（「その他（N）」を出さない）
# 採用済み（旧 RELAXED_NAMES）：名前の候補が無いまとまりに、弱い候補（2 件の句・1 件の辞書の主題）を使う（「その他（N）」を減らす）
TOP_SUB_SHARE = 0.25   # 一般の語の名前の最上位を、その下の置き場の名前で言い表すときの割合の下限
MAX_DF = 0.5          # 全体のこの割合を超える文書に出る語は捨てる
# 大きさへの備え
EXACT_MAX = 5000      # これ以下の件数なら、文書ベクトルを絞らず、近さの索引の上限も置かない
VEC_TERMS = 40        # それより大きいときの文書ベクトルの語の数
RAW_TERMS = 120       # それより大きいときに、TF-IDF の前に持つ語の数（場所の重み × 回数の大きい順）
MAX_POSTING = 400     # それより大きいときの索引の 1 語あたりのファイル数の上限
KNN_EDGES = 10        # 主題のクラスタリング（大きい最上位）に使う、近いファイルの辺の数
KNN_EDGES_BIG = 4     # 件数が EXACT_MAX を超えるときの同じ数（10 万件のメモリ）
DENSE_MAX = 1500      # 全ペアでクラスタリングする最上位の大きさの上限
BIG_GROUP = 40        # これより大きいフォルダ・群のつながりは全ペアでなく、近い辺と鎖だけに足す

FALLBACK_DICTIONARY = False   # 割り当てが無いファイル（教師も近い主題も無い）に辞書の分野・主題を付けるか

# 置き場の鍵の多くが分野でない軸（書類の種類・人・機器・相手先の入れ物）で、相手先の入れ物が主軸のとき、元のフォルダを分野の
# 手本にせず、相手先の強い資料は相手先を最上位に、残りは中身のまとまりで最上位を作る（研究 2026-12-10。j +4.75、a〜f・dev・k・
# 改変版・封印は切り替わらず ±0。分野でない鍵の割合は j 0.78・k 0.68、ほかは 0.1 前後以下で境が広い）
AXIS_TOPS = True
AXIS_SHARE = 0.5      # 鍵のある資料のうち、分野でない軸の鍵の割合の下限
AXIS_PARTY_SHARE = 0.2   # そのうち、相手先の入れ物の下の資料の割合の下限（相手先が置き場の主軸のときだけ）
AXIS_PARTY_MIN = 3    # 相手先を最上位にする、その相手先の資料の数の下限
# 中身だけの最上位：1 つの最上位の資料の割合の上限（上限つきの平均連結。0 で切）。初めから上限を超える主題はそのまま残る
# （新しい併合にだけ効く）。第 26 回の独立レビュー（中5）で、飛ばした併合を前提にした近さを使っていたのを直し、
# 0.35 から 0.3 にした（直した後の dev：0.2 −1.04・0.25 −0.69・0.3 −0.26・0.35 −1.06・0.4 −0.35、j は 0.3 で ±0）
CONTENT_TOP_CAP = 0.3
AXIS_PARTY_PATH = 0.5 # 相手先を最上位にする、その相手先が出る資料のうち、名前・フォルダ名にその相手先が出る割合の下限

FIELD_W = {"name": 2.0, "title": 2.0, "heading": 1.0, "table": 1.5, "lead": 1.0, "body": 0.5}
LEAD_CHARS = 600

# 中身を言わない一般の語（主題・分野の名前にしない）。業種に依らない文書の形・作業の語だけ
GENERIC_NAMES = set("""その他 メモ 検討 記録 日付 資料 一覧 一覧表 報告 報告書 お知らせ 案内 ご案内 結果 計画 依頼 連絡 確認 申請 申請書
データ リスト 集計 表 まとめ 対応 作成 作成日 更新 最新 最終 修正 下書き 原稿 控え 写し コピー 様式 書式 テンプレート ひな形 件 について
提出 提出用 送付 送付状 受領 回答 予定 実績 状況 管理 管理表 台帳 一式 関連 関係 各種 全般 共有 個人 作業 作業中 検索結果 export data
システム サービス 情報 業務 事項 部署 部門
メール 議事録 打合せ 会議 定例 報告会 説明 説明資料 手順 手順書 規程 要領 マニュアル 現状 今後 課題 方針 概要 詳細 補足 参考 添付 別紙
""".split())
_STOP = set("こと もの ため よう これ それ 場合 以下 以上 について 及び 並びに 等 年 月 日 時 分 件 名 円 等 中 内 外 各 第 号 "
            "様 殿 御中 各位 方 者 当 本 今回 今後 前 後 上 下 全 計 合計 備考 内容 項目 番号 no 担当 作成 作成日 日付 "
            "氏名 所属 よろしく お願い いたし ます です ください".split())
_BAD_NAME = re.compile(r"^(?:[\d\W_]+|.)$")
_NUMSYM = re.compile(r"[\d\W_]+")
_VEC_POS = {"名詞", "固有名詞", "接尾", "接頭"}
_SKIP_NAME = re.compile(r"^(~\$|\.~lock|~|\.)")
_SKIP_EXT = {".tmp", ".db", ".ini", ".lnk", ".url", ".bat", ".asd", ".ds_store", ""}


# ------------------------------------------------------------------ 元のフォルダの種類（一般の言葉だけ）
_GENERIC = {
    "共有", "共通", "share", "shared", "public", "general", "shared documents", "ドキュメント", "documents", "docs",
    "その他", "その他資料", "misc", "資料", "参考", "参考資料", "データ", "data", "files", "file", "作業用",
    "作業", "下書き", "提出用", "提出", "提出済", "提出済み", "送付済", "送付済み", "控", "控え", "受領", "出力",
    "承認済", "承認済み", "配布用", "配布資料", "保管", "work", "wip", "確定", "確定版", "最新", "完了", "済", "未処理",
    "処理済", "整理中", "添付", "添付ファイル", "写し", "コピー", "copy", "メール", "メール保存", "mail", "メモ", "memo",
    "個人別", "社内", "社外", "全体", "一般", "zz", "雑", "雑多", "未分類", "未整理", "分類前", "仮", "新規", "作成中",
    "原本", "pdf", "excel", "word", "ppt", "xlsx", "docx", "画像", "images", "img", "attachments", "attachment",
    "送信", "outbox", "sent", "一覧", "記録", "書類", "文書", "関係", "関連", "各種", "全般", "諸々", "雑件",
    "保存用", "印刷用", "確認待ち", "提出書類", "テンプレート", "ひな形", "雛形", "様式", "様式集", "回覧",
    "届出", "改訂中", "改訂作業中", "お知らせ", "各課共通", "進行中", "template",
    "templates", "forms", "連絡", "受付中", "スキャンデータ", "各部共通", "部内", "課内",
}
_ARCHIVE = re.compile(r"^(old|旧.*|zz_?旧.*|過去.*|backup.*|バックアップ.*|bk[_\-\d].*|bk|退避.*|復旧.*|~?復元.*|"
                      r"archive.*|アーカイブ.*|保存版|.*移行分|移行データ|旧サーバ.*|完了案件|完了分|終了分)$", re.I)
_LOOSE = re.compile(r"^(ダウンロード|downloads?|デスクトップ|desktop|スキャン|scans?|新しいフォルダー?.*|"
                    r"new folder.*|新規フォルダー?.*|一時.*|temp.*|tmp.*|受信|inbox|ピクチャ|pictures|"
                    r"マイドキュメント|my documents|作業中|整理前|送付用|未整理|仮置き|とりあえず.*)$", re.I)
_PERSONAL_ROOT = re.compile(r"^(個人|個人用|個人フォルダ|users?|ユーザー|home|onedrive\s*-\s*.*|onedrive)$", re.I)
_SYSTEM = re.compile(r"^(tools?|bin|scripts?|\.git|\.svn|node_modules|__pycache__|\.vscode|\.idea|venv|\.venv|"
                     r"build|dist|target|obj|packages?|lib|vendor|site-packages)$", re.I)
_TIME = re.compile(
    r"^(?:(?:19|20)\d{2}(?:年度?|年|fy)?(?:[上下]期)?|fy\s?\d{2,4}|[rh]\d{1,2}(?:年度?)?|令和\d{1,2}年度?|平成\d{1,2}年度?|"
    r"(?:19|20)\d{2}[-_.年]\d{1,2}月?|(?:19|20)\d{6}|\d{4}年\d{1,2}月|\d{1,2}月|(?:19|20)\d{2}[-_](?:上期|下期|q[1-4])|"
    r"q[1-4]|[上下]期|\d{4}-\d{2}-\d{2}|w\d{1,2}|\d+|\d{4}-\d{4})$", re.I)
_NUM_PREFIX = re.compile(r"^(?:\d{1,3}|zz|z)[._\s\-]+(?=\S)", re.I)
_BRACKETS = re.compile(r"[【】\[\]「」『』]")
_SP_LIB = re.compile(r"\s*-\s*(ドキュメント|documents|shared documents)$", re.I)
_AREA_SUFFIX = re.compile(r"(部|課|室|係|グループ|チーム|センター|担当|g)$", re.I)
_PERSONLIKE = re.compile(r"^(?:[a-z]{2,12}|[一-龥々]{1,4}|[ぁ-ん]{2,5})$")


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()


def clean(name: str) -> str:
    """表示に使う名前（番号の接頭辞・括弧・SharePoint の「 - ドキュメント」を外す）。"""
    s = _SP_LIB.sub("", _nfkc(name))
    s = _NUM_PREFIX.sub("", s)
    s = _BRACKETS.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip(" _-・.")


def key_of(name: str) -> str:
    """同じ名前とみなす鍵（大文字小文字・区切り・「部」「課」などを無視。「04.総務」「総務部」→ 総務）。"""
    k = re.sub(r"[\s_\-・.、,()（）]", "", clean(name).casefold())
    k2 = _AREA_SUFFIX.sub("", k)
    return k2 if len(k2) >= 2 else k


def kind(comp: str) -> str:
    """フォルダ名の種類：meaningful／generic／time／loose／archive／personal／system。"""
    raw = _nfkc(comp)
    low = raw.casefold()
    c = clean(raw).casefold()
    if not c:
        return "generic"
    if _SYSTEM.match(low) or _SYSTEM.match(c):
        return "system"
    if _PERSONAL_ROOT.match(low):
        return "personal"
    if _ARCHIVE.match(low) or _ARCHIVE.match(c):
        return "archive"
    if _LOOSE.match(low) or _LOOSE.match(c):
        return "loose"
    if _TIME.match(c.replace(" ", "")):
        return "time"
    if c in _GENERIC or low in _GENERIC:
        return "generic"
    return "meaningful"


@dataclass
class FolderPath:
    shows: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    weak: bool = False             # 仮置き・個人・控えの下
    generic_after: bool = False    # 意味のある名前の下に一般の名前（資料・メモ）がある
    system: bool = False


def folder_path(rel_path: str, person_dirs: frozenset[str] | set[str] = frozenset()) -> FolderPath:
    """パスのフォルダを上から見て、意味のある名前の並び（表示と鍵）を作る。
    person_dirs は部署などの下の個人の置き場（describe.person_folders。T4）：その名前は飛ばし、置き場は弱いものとして扱う。"""
    comps = rel_path.split("/")[:-1]
    shows: list[str] = []
    keys: list[str] = []
    weak = after_owner = generic_after = False
    for ci, comp in enumerate(comps):
        if person_dirs and "/".join(comps[:ci + 1]) in person_dirs:
            weak = True
            continue   # 個人の名前は主題・分野の名前にしない
        k = kind(comp)
        if after_owner:
            after_owner = False
            if k == "meaningful" and _PERSONLIKE.match(clean(comp).casefold()):
                continue   # 個人の根・仮置きの直下の持ち主の名前
        if k == "personal":
            weak = True
            after_owner = not _nfkc(comp).casefold().startswith("onedrive")
            continue
        if k == "loose":
            weak = after_owner = True
            continue
        if k == "archive":
            weak = True
            continue
        if k == "system":
            return FolderPath(system=True)
        if k != "meaningful":
            if keys:
                generic_after = True
            continue
        kk = key_of(comp)
        if kk in keys:
            continue
        keys.append(kk)
        shows.append(clean(comp))
    return FolderPath(tuple(shows), tuple(keys), weak, generic_after)


# ------------------------------------------------------------------ 文書の入力（describe.py から形態素の並びを受け取る）
def _term_id(t: str) -> int:
    # 語の文字列は持たない（10 万件のメモリ）。hash() は起動ごとに変わり結果が揺れるので、決まった値の crc32 を使う
    return zlib.crc32(t.encode("utf-8"))


# 書類の種類の名前（textkit.DOCTYPES の表記だけ）になる主題のまとまりを、相手先ごとに分ける（第 21 回の型 2。
# _split_doctype_by_party）。種類の語の重みを下げる形は、文書ベクトル全体では d −3.86、主題の近さだけでも c −0.47・dev −0.57 で不採用
SPLIT_DOCTYPE_PARTY = True
SPLIT_PARTY_MIN = 2   # 分ける相手先ごとの資料の数の下限


EVENT_FIELDS = ("name", "title", "heading", "lead")
EVENT_STRONG = ("name", "title", "heading")
# 採用済み（旧 EVENT_SPLIT_LONG）：長い複合語を辞書の短い単位でも分けて句を作る（第 11 回）
EVENT_PHRASES_MAX = 64


_EV_CACHE = 65536   # 語の分け方と句の判定の覚えの件数（結果は覚えない場合と同じ。10 万件の時間）


@functools.lru_cache(maxsize=_EV_CACHE)
def _ev_parts(w: str) -> tuple[str, ...]:
    """辞書が 1 語にした長い複合語（「仕入価格」）の短い単位。分けない語は (w,)。"""
    parts = jatext.split_short(w) if len(w) >= 4 else (w,)
    return parts if len(parts) > 1 and all(len(x) >= 2 for x in parts) else (w,)


@functools.lru_cache(maxsize=_EV_CACHE)
def _ev_id(ph: str) -> int:
    """句の番号。文書の種類の名前そのもの、法人格・敬称の付いた名前（相手先の名前）は -1（句にしない）。"""
    dt = textkit.doctype_of(ph)
    if (dt and dt[1] == textkit.fold(ph)) or textkit.party_key(ph) != ph:
        return -1
    return _term_id("ev:" + ph)


def clear_event_caches() -> None:
    _ev_parts.cache_clear()
    _ev_id.cache_clear()


def event_phrases(run: Sequence[Any]) -> set[int]:
    """事柄の名前の候補：名詞のまとまりの中の、続いた 2〜3 語の複合語（人名・地名・数・記号を除く。3 文字以上。
    文書の種類の名前そのものは除く）。語の文字列は持たず crc32 にする（10 万件のメモリ）。"""
    # 語は 2 文字以上の名詞（「月」「分」のような数え方の語、「ご」「お」の付いた語は句にしない）。漢字 1 字の接頭（「誤」「再」）
    # は次の名詞に付ける。名詞でないものは句を切る
    segs: list[list[str]] = [[]]
    pre = ""
    for t in run:
        w = t.surface.lower()
        if t.pos == "接頭" and len(w) == 1 and "一" <= w <= "鿿":
            pre = w
            continue
        if t.pos in ("名詞", "固有名詞") and t.sub not in ("人名", "地名") and len(w) >= 2 \
                and not _NUMSYM.fullmatch(w):
            # 辞書が 1 語にした長い複合語は短い単位に分けて並べる（切れ目をまたぐ句「価格改定」も作る）
            parts = _ev_parts(w)
            if len(parts) > 1:
                segs[-1].extend([pre + parts[0]] + list(parts[1:]))
            else:
                segs[-1].append(pre + w)
        elif segs[-1]:
            segs.append([])
        pre = ""
    out: set[int] = set()
    for toks in segs:
        for i in range(len(toks)):
            for j in range(i + 2, min(len(toks), i + 3) + 1):
                x = _ev_id("".join(toks[i:j]))
                if x >= 0:
                    out.add(x)
    return out


class DocVectors:
    """ファイルごとの語の重み（場所の重み × (1+log 回数) の和）を詰めた形で集め、TF-IDF にする。"""

    def __init__(self, n_files: int = 0) -> None:
        self.raw: dict[int, tuple[array, array]] = {}
        # 文書頻度は語の番号の下位ビットの表で数える（語ごとの辞書は 10 万件で数百 MB になる）。表の大きさはファイル数の 16 倍
        # （2^16〜2^24）。別の語と同じ升に入ると頻度が多めになるが、近さは語の番号そのもので比べるので誤ってつながることはない
        bits = 16
        while (1 << bits) < 16 * n_files and bits < 24:
            bits += 1
        self._mask = (1 << bits) - 1
        self._big = n_files > EXACT_MAX
        self.df = array("I", bytes(4 << bits))
        self.phrases: dict[int, tuple[str, ...]] = {}
        self._cur: dict[str, Counter[int]] = {}
        self._phr: set[str] = set()
        self.ids: dict[int, array] = {}
        self.ws: dict[int, array] = {}
        self.extra: dict[int, list[tuple[str, array, array]]] = {}   # 本文の読み足し（場所, 語, 回数）
        self.events: dict[int, array] = {}   # 事柄の名前の候補の句（名前・題名・見出し・本文の頭の複合語。crc32）
        self.events_strong: dict[int, array] = {}   # そのうち名前・題名・見出しに出たもの
        self._ev: set[int] = set()
        self._evs: set[int] = set()

    def begin(self) -> None:
        self._cur = {}
        self._phr = set()
        self._ev = set()
        self._evs = set()

    def add(self, fld: str, runs: Iterable[Sequence[Any]]) -> None:
        """名詞のまとまり（jatext.Tok の並び）から語を数える。名前・題名・見出しは名前の候補の句も集める。"""
        c = self._cur.setdefault(fld, Counter())
        phrase = fld in ("name", "title", "heading")
        for run in runs:
            ws = [t.surface.lower() for t in run if t.pos in _VEC_POS and not _NUMSYM.fullmatch(t.surface)]
            for w in ws:
                if len(w) >= 2 and w not in _STOP:
                    c[_term_id(w)] += 1
            for a, b in zip(ws, ws[1:]):
                if len(a) + len(b) >= 3:
                    c[_term_id(a + b)] += 1
            if fld in EVENT_FIELDS and len(self._ev) < EVENT_PHRASES_MAX:
                got = event_phrases(run)
                self._ev.update(got)
                if fld in EVENT_STRONG:
                    self._evs.update(got)
            if phrase:
                toks = [t for t in run if t.sub not in ("人名", "地名") and not _NUMSYM.fullmatch(t.surface)]
                for i in range(len(toks)):
                    for j in range(i + 1, min(len(toks), i + 3) + 1):
                        ph = "".join(t.surface for t in toks[i:j])
                        if len(ph) >= 2 and not _BAD_NAME.match(ph):
                            self._phr.add(ph)

    def add_events_strong(self, runs: Iterable[Sequence[Any]]) -> None:
        """件名の欄などの句を、事柄の名前の句（強い場所）にだけ足す。"""
        for run in runs:
            if len(self._ev) >= EVENT_PHRASES_MAX:
                break
            got = event_phrases(run)
            self._ev.update(got)
            self._evs.update(got)

    def add_extra(self, fid: int, fld: str, runs: Iterable[Sequence[Any]]) -> None:
        """タグの材料にしない本文（定型の段落・信頼できない本文）を、文書の入力にだけ足す（ファイルの処理の前に）。"""
        keep, self._cur, phr, ev, evs = self._cur, {}, self._phr, self._ev, self._evs
        self._ev, self._evs = set(), set()
        self.add(fld, runs)
        c = self._cur.get(fld)
        self._cur, self._phr, self._ev, self._evs = keep, phr, ev, evs
        if c:
            self.extra.setdefault(fid, []).append((fld, array("I", c.keys()), array("I", c.values())))

    def end(self, fid: int) -> None:
        for fld, tids, ns in self.extra.pop(fid, ()):
            c = self._cur.setdefault(fld, Counter())
            for t, n in zip(tids, ns):
                c[t] += n
        acc: dict[int, float] = defaultdict(float)
        for fld, c in self._cur.items():
            w = FIELD_W.get(fld, 0.0)
            for t, n in c.items():
                acc[t] += w * (1.0 + math.log(n))
        items = list(acc.items())
        if self._big and len(items) > RAW_TERMS:
            items = heapq.nlargest(RAW_TERMS, items, key=lambda kv: kv[1])   # 大きいデータでは重みの大きい語だけ持つ
            acc = dict(items)
        self.raw[fid] = (array("I", acc.keys()), array("f", acc.values()))
        df, mask = self.df, self._mask
        for t in acc:
            df[t & mask] += 1
        if self._phr:
            self.phrases[fid] = tuple(sys.intern(p) for p in sorted(self._phr))
        if self._ev:
            self.events[fid] = array("I", sorted(self._ev))
        if self._evs:
            self.events_strong[fid] = array("I", sorted(self._evs))
        self._cur = {}
        self._phr = set()
        self._ev = set()
        self._evs = set()

    def finish(self) -> None:
        """TF-IDF にして L2 正規化する。1 件にしか出ない語は近さに効かないので、正規化に数えてから捨てる。"""
        n = len(self.raw)
        max_df = max(2.0, MAX_DF * n)
        limit = None if n <= EXACT_MAX else VEC_TERMS
        df, mask = self.df, self._mask
        for fid in list(self.raw):
            tids, ws = self.raw.pop(fid)
            vals: list[tuple[float, int]] = []
            ss = 0.0
            for t, w in zip(tids, ws):
                d = df[t & mask]
                if d > max_df:
                    continue
                x = w * math.log((1 + n) / (1 + d) + 1)
                ss += x * x
                if d >= 2:
                    vals.append((x, t))
            nr = math.sqrt(ss)
            if not vals or nr <= 0:
                continue
            if limit is not None and len(vals) > limit:
                vals = heapq.nlargest(limit, vals)
            self.ids[fid] = array("I", (t for _x, t in vals))
            self.ws[fid] = array("f", (x / nr for x, _t in vals))
        self.df = array("I")


def table_header(text: str) -> str:
    """表の列見出し：タブ・カンマで 3 列以上の最初の行（数字の多い行は除く）。"""
    for line in (text or "").split("\n")[:12]:
        cells = [c.strip() for c in re.split(r"\t|,", line) if c.strip()]
        if len(cells) >= 3 and sum(1 for c in cells if re.search(r"\d{3,}", c)) <= 1:
            return " ".join(cells)
    return ""


def options(settings: dict[str, Any]) -> dict[str, Any]:
    """利用者が切り替える設定（rules の thresholds か最上位の鍵。defaults.py）。"""
    return {"top_split": settings.get("topic_top_split", "dept"),
            "move_misc_files": settings.get("topic_move_misc_files", True),
            "subject_size": settings.get("topic_subject_size", SUB_TARGET),
            "weak_fit_review": settings.get("topic_weak_fit_review", False)}


# ------------------------------------------------------------------ 近さ
Near = tuple[array, array]   # 近いファイルの (id の並び, 近さの並び)。近い順


def _knn(vec_ids: dict[int, array], vec_ws: dict[int, array], targets: list[int], teachers: set[int], k: int,
         k_edges: int, check: Callable[[], None] | None) -> tuple[dict[int, Near], dict[int, Near]]:
    """各ファイルの近い教師（上位 k）と、近いファイル（上位 k_edges）。語の転置索引の内積（全ペアの表は作らない）。
    索引と結果は配列で持つ（10 万件で組のタプルを持つと数百 MB になる）。"""
    n = len(targets)
    cap = n if n <= EXACT_MAX else MAX_POSTING
    # 語ごとのファイル数は語の番号の下位ビットの表で数える（多めに数えることはあるが、索引から外す語が少し増えるだけ）
    bits = 16
    while (1 << bits) < 16 * n and bits < 24:
        bits += 1
    mask = (1 << bits) - 1
    df = array("I", bytes(4 << bits))
    for fid in targets:
        for t in vec_ids.get(fid, ()):
            df[t & mask] += 1
    index: dict[int, tuple[array, array]] = {}
    for fid in targets:
        for t, w in zip(vec_ids.get(fid, ()), vec_ws.get(fid, ())):
            if 2 <= df[t & mask] <= cap:
                ent = index.get(t)
                if ent is None:
                    ent = index[t] = (array("I"), array("f"))
                ent[0].append(fid)
                ent[1].append(w)
    del df
    near_t: dict[int, Near] = {}
    near_a: dict[int, Near] = {}
    for i, fid in enumerate(targets):
        if check is not None and i % 500 == 0:
            check()
        acc: dict[int, float] = defaultdict(float)
        for t, w in zip(vec_ids.get(fid, ()), vec_ws.get(fid, ())):
            ent = index.get(t)
            if ent is not None:
                for other, w2 in zip(*ent):
                    acc[other] += w * w2
        acc.pop(fid, None)
        if k:
            top = heapq.nlargest(k, ((sv, o) for o, sv in acc.items() if o in teachers and sv > 0))
            near_t[fid] = (array("I", (o for _s, o in top)), array("f", (sv for sv, _o in top)))
        if k_edges:
            top = heapq.nlargest(k_edges, ((sv, o) for o, sv in acc.items() if sv > 0))
            near_a[fid] = (array("I", (o for _s, o in top)), array("f", (sv for sv, _o in top)))
    return near_t, near_a


def _pair_sims(members: list[int], vec_ids: dict[int, array], vec_ws: dict[int, array]) -> dict[int, float]:
    """members の全ペアの cos（正のものだけ。位置の組 (p < q) の鍵 p×件数＋q → 値）。"""
    pos = {fid: p for p, fid in enumerate(members)}
    index: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for fid in members:
        for t, w in zip(vec_ids.get(fid, ()), vec_ws.get(fid, ())):
            index[t].append((pos[fid], w))
    m = len(members)
    out: dict[int, float] = defaultdict(float)
    for lst in index.values():
        if len(lst) < 2:
            continue
        for x in range(len(lst)):
            p, w = lst[x]
            for y in range(x + 1, len(lst)):
                q, w2 = lst[y]
                out[p * m + q if p < q else q * m + p] += w * w2
    return out


def _key(a: int, b: int, n: int) -> int:
    return a * n + b if a < b else b * n + a


# ------------------------------------------------------------------ 平均連結
class _Neighbors:
    """疎な平均連結の隣接行。相手は整数、重みは Python の float と同じ倍精度で持つ。"""

    __slots__ = ("ids", "weights")

    def __init__(self) -> None:
        self.ids = array("I")
        self.weights = array("d")

    def get(self, node: int, default: float) -> float:
        pos = bisect_left(self.ids, node)
        if pos < len(self.ids) and self.ids[pos] == node:
            return self.weights[pos]
        return default

    def __setitem__(self, node: int, weight: float) -> None:
        pos = bisect_left(self.ids, node)
        if pos < len(self.ids) and self.ids[pos] == node:
            self.weights[pos] = weight
        else:
            self.ids.insert(pos, node)
            self.weights.insert(pos, weight)

    def pop(self, node: int, default: float | None) -> float | None:
        pos = bisect_left(self.ids, node)
        if pos < len(self.ids) and self.ids[pos] == node:
            self.ids.pop(pos)
            return self.weights.pop(pos)
        return default

    def items(self) -> Iterable[tuple[int, float]]:
        return zip(self.ids, self.weights)


def _upgma(n: int, edges: dict[int, float], min_sim: float) -> list[tuple[float, int, int]]:
    """平均連結の併合の列（近さ, 残る代表, 消える代表）。edges の鍵は _key(a, b, n)。辺の無い組の近さは 0。
    近さが min_sim 未満の併合はしない。"""
    size = [1] * n
    link: list[dict[int, float] | _Neighbors]
    if n > DENSE_MAX:
        link = [_Neighbors() for _ in range(n)]
    else:
        link = [dict() for _ in range(n)]
    empty: dict[int, float] = {}
    heap: list[tuple[float, int, int]] = []
    for key, s in edges.items():
        a, b = divmod(key, n)
        link[a][b] = link[a].get(b, 0.0) + s
        link[b][a] = link[b].get(a, 0.0) + s
        if s >= min_sim:
            heap.append((-s, a, b))
    heapq.heapify(heap)
    alive = [True] * n
    merges: list[tuple[float, int, int]] = []
    limit = max(HEAP_COMPACT_MIN, 2 * len(heap))
    while heap:
        if len(heap) > limit:
            heap = _heap_compact(heap, link, size, alive)
            limit = max(HEAP_COMPACT_MIN, 2 * len(heap))
        negs, a, b = heapq.heappop(heap)
        if not (alive[a] and alive[b]):
            continue
        cur = link[a].get(b, 0.0) / (size[a] * size[b])
        if abs(cur + negs) > 1e-9:
            continue   # 古い値
        if size[b] > size[a]:
            a, b = b, a
        alive[b] = False
        merges.append((cur, a, b))
        size[a] += size[b]
        lb = link[b]
        link[b] = empty
        la = link[a]
        la.pop(b, None)
        for c, s in lb.items():
            if c == a:
                continue
            link[c].pop(b, None)
            nv = la.get(c, 0.0) + s
            la[c] = nv
            link[c][a] = nv
        for c, s in la.items():
            avg = s / (size[a] * size[c])
            if avg >= min_sim:
                heapq.heappush(heap, (-avg, a, c) if a < c else (-avg, c, a))
    return merges


HEAP_COMPACT_MIN = 1 << 16   # 平均連結のヒープが、これと前の整理の後の 2 倍を超えたら古い値を除く（10 万件のメモリ）


def _heap_compact(heap: list[tuple[float, int, int]], link: Sequence[dict[int, float] | _Neighbors], size: list[int],
                  alive: list[bool]) -> list[tuple[float, int, int]]:
    """ヒープから、取り出しても捨てるだけの要素（消えた代表・今の近さと違う古い値）を除く。今の近さと同じ値の要素は、
    値が変わるたびに新しく入れているので、除いても取り出す順と併合は変わらない（同点も要素の組の大小で決まる）。"""
    out = [e for e in heap if alive[e[1]] and alive[e[2]]
           and abs(link[e[1]].get(e[2], 0.0) / (size[e[1]] * size[e[2]]) + e[0]) <= 1e-9]
    heapq.heapify(out)
    return out


class _UF:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, x: int) -> int:
        p = self.p
        while p[x] != x:
            p[x] = p[p[x]]
            x = p[x]
        return x

    def union(self, a: int, b: int) -> None:
        self.p[self.find(b)] = self.find(a)


def _labels_at(n: int, merges: list[tuple[float, int, int]], upto: int) -> list[int]:
    uf = _UF(n)
    for _s, a, b in merges[:upto]:
        uf.union(a, b)
    return [uf.find(i) for i in range(n)]


def _cut_by_size(n: int, merges: list[tuple[float, int, int]], target: float, hi: int) -> list[int]:
    """しきい値（距離 0.2〜0.98 の 40 点）のうち、2 件以上のまとまりの平均の大きさが target に近く、hi を超えるまとまりと
    1 件だけのものが少ないものでの切り方。併合の列を前から当てながら数える。"""
    uf = _UF(n)
    size = [1] * n
    sizes: Counter[int] = Counter({1: n})   # 大きさ → まとまりの数
    best: tuple[float, int] | None = None
    m = 0
    for step in range(40):
        thr = 0.2 + (0.98 - 0.2) * step / 39
        while m < len(merges) and 1.0 - merges[m][0] <= thr + 1e-12:
            _s, a, b = merges[m]
            ra, rb = uf.find(a), uf.find(b)
            if ra != rb:
                for r in (ra, rb):
                    sizes[size[r]] -= 1
                uf.p[rb] = ra
                size[ra] += size[rb]
                sizes[size[ra]] += 1
            m += 1
        multi = [(s, c) for s, c in sizes.items() if s >= 2 and c > 0]
        if not multi:
            continue
        mean = sum(s * c for s, c in multi) / sum(c for _s, c in multi)
        over = sum(s * c for s, c in sizes.items() if s > hi) / n
        single = sizes.get(1, 0) / n
        cost = abs(math.log(mean / target)) + 2 * over + single
        if best is None or cost < best[0] - 1e-12:
            best = (cost, m)
    if best is None:
        return [0] * n if n <= hi else _labels_at(n, merges, sum(1 for s, _a, _b in merges if 1.0 - s <= 0.9))
    return _labels_at(n, merges, best[1])


# ------------------------------------------------------------------ 本体
@dataclass
class Result:
    top: dict[int, str] = field(default_factory=dict)          # fid → 最上位の鍵
    top_conf: dict[int, float] = field(default_factory=dict)
    top_share: dict[int, float] = field(default_factory=dict)   # 1 位の点 / 点の合計（群でならすときの重み）
    top_src: dict[int, str] = field(default_factory=dict)
    top_name: dict[str, str] = field(default_factory=dict)     # 鍵 → 名前
    sub: dict[int, str] = field(default_factory=dict)          # fid → 主題の名前
    sub_conf: dict[int, float] = field(default_factory=dict)
    sub_src: dict[int, str] = field(default_factory=dict)      # fid → 主題の出どころ（無ければ cluster。利用者の答えで決めたら user）
    content_only: bool = False
    info: dict[str, Any] = field(default_factory=dict)
    key_next: dict[str, int] = field(default_factory=dict)      # 鍵の枝番の次の値（_new_top_key。同名が多くても二乗にしない）


def _is_target(f: Any) -> bool:
    name = getattr(f, "name", "") or ""
    return not _SKIP_NAME.match(name) and (getattr(f, "ext", "") or "").lower() not in _SKIP_EXT


def _group_index(files: dict[int, Any], groups: Iterable[Any]) -> list[tuple[str, list[int]]]:
    """版違い・案件の群と、中身が同じ写し（sha256）。2 件以上のもの。"""
    out: list[tuple[str, list[int]]] = []
    for g in groups:
        if g.kind in ("series", "case"):
            mem = [i for i in dict.fromkeys(g.members) if i in files]
            if len(mem) >= 2:
                out.append((g.kind, mem))
    by_sha: dict[str, list[int]] = defaultdict(list)
    for fid, f in files.items():
        if getattr(f, "sha256", None):
            by_sha[f.sha256].append(fid)
    out.extend(("dup", mem) for mem in by_sha.values() if len(mem) >= 2)
    return out


def _smooth(gidx: list[tuple[str, list[int]]], top: dict[int, str], conf: dict[int, float]) -> dict[int, str]:
    """群の中の多数（確からしさの重み付き）に寄せる。その票が自分の確からしさを超えたら移す。"""
    votes: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for kind_, mem in gidx:
        c: dict[str, float] = defaultdict(float)
        for i in mem:
            if i in top:
                c[top[i]] += conf.get(i, 0.0)
        tot = sum(c.values())
        if not tot:
            continue
        lab, v = max(c.items(), key=lambda kv: kv[1])
        if v / tot >= 0.5:
            w = CASE_W if kind_ == "case" else 1.0
            for i in mem:
                votes[i][lab] += w * v / tot
    out = dict(top)
    for i, cv in votes.items():
        lab, v = max(cv.items(), key=lambda kv: kv[1])
        if top.get(i) != lab and v > conf.get(i, 0.0):
            out[i] = lab
    return out


def _target(opt: dict[str, Any]) -> float:
    try:
        return min(50.0, max(2.0, float(opt.get("subject_size", SUB_TARGET))))
    except (TypeError, ValueError):
        return SUB_TARGET


def _sparse_dot(ids: array, ws: array, cen: dict[int, float]) -> float:
    g = cen.get
    return sum(w * g(t, 0.0) for t, w in zip(ids, ws))


def _loo_kappa(labels: dict[int, str], w: dict[int, float], near_t: dict[int, Any]) -> float:
    """教師を 1 件ずつ抜いた kNN の正解率の、偶然（最多の割合）を除いた値。"""
    hit = 0
    for fid, k in labels.items():
        v: dict[str, float] = defaultdict(float)
        ids_, sims_ = near_t.get(fid, ((), ()))
        for o, sv in zip(ids_, sims_):
            if o in labels:
                v[labels[o]] += sv * w[o]
        if v and max(v, key=lambda x: v[x]) == k:
            hit += 1
    acc = hit / len(labels)
    maj = Counter(labels.values()).most_common(1)[0][1] / len(labels)
    return (acc - maj) / (1 - maj) if maj < 1 else 0.0


def _split_containers(teach: dict[int, tuple[str, float]], fpath: dict[int, FolderPath],
                      show: dict[str, Counter[str]], near_t: dict[int, Any], info: dict[str, Any]) -> set[str]:
    """入れ物の段（年度・共有の根）を、名前でなく中身で見分けて 1 段下ろす：教師の CONTAINER_SHARE 以上を持つ最上位の鍵で、
    下の段の名前（教師 MIN_TEACH 件以上のものが 2 つ以上）で分けると、1 件ずつ抜いた kNN の κ が CONTAINER_GAIN 以上
    上がるもの。下ろした資料の教師・表示・置き場の並びを 1 段下にする（perturb_check の folder：「R6年度」が意味の無い名前に
    なると、全部の部署を 1 つにまとめる最上位になった）。戻り値は最上位の鍵の集まり。"""
    w = {f: kw[1] for f, kw in teach.items()}
    base = {f: kw[0] for f, kw in teach.items()}
    k0 = _loo_kappa(base, w, near_t)
    sup = Counter(base.values())
    done: list[str] = []
    for key in sorted(sup, key=lambda k: (-sup[k], k)):
        if sup[key] < CONTAINER_SHARE * len(base):
            break
        ch = Counter(fpath[f].keys[1] for f in base if base[f] == key and len(fpath[f].keys) > 1)
        big = {c for c, n in ch.items() if n >= MIN_TEACH}
        if len(big) < 2:
            continue
        mv = [f for f in base if base[f] == key and len(fpath[f].keys) > 1 and fpath[f].keys[1] in big]
        alt = dict(base)
        for f in mv:
            alt[f] = fpath[f].keys[1]
        k1 = _loo_kappa(alt, w, near_t)
        if k1 - k0 < CONTAINER_GAIN:
            continue
        for f in mv:
            fp = fpath[f]
            show[fp.keys[0]][fp.shows[0]] -= 1
            fpath[f] = FolderPath(fp.shows[1:], fp.keys[1:], fp.weak, fp.generic_after)
            teach[f] = (fp.keys[1], teach[f][1])
            show[fp.keys[1]][fp.shows[1]] += 1
        base, k0 = alt, k1
        done.append(key)
    if done:
        info.update(container_split=len(done))
    return set(base.values())


def _incoherent_keys(teach: dict[int, tuple[str, float]], near_t: dict[int, Any]) -> set[str]:
    """中身が置き場を支えない最上位の鍵：その鍵の教師のうち、近い教師の多数がその鍵になる割合が、鍵の割合の KEY_MIN_LIFT 倍
    未満のもの（個人・旧・取り込みの置き場のように、いろいろな業務の資料が混ざる入れ物。名前では見分けない）。"""
    lab = {f: kw[0] for f, kw in teach.items()}
    sup = Counter(lab.values())
    hit: Counter[str] = Counter()
    for fid, k in lab.items():
        v: dict[str, float] = defaultdict(float)
        ids_, sims_ = near_t.get(fid, ((), ()))
        for o, sv in zip(ids_, sims_):
            if o in lab:
                v[lab[o]] += sv * teach[o][1]
        if v and max(v, key=lambda x: v[x]) == k:
            hit[k] += 1
    n = len(lab)
    return {k for k, c in sup.items() if (hit[k] / c) < KEY_MIN_LIFT * (c / n)}


def run(files: dict[int, Any], vecs: DocVectors, groups: Iterable[Any] = (),
        dict_subject: dict[int, str] | None = None, dict_function: dict[int, str] | None = None,
        options: dict[str, Any] | None = None, check: Callable[[], None] | None = None) -> Result:
    """最上位と主題を決める。dict_subject・dict_function は辞書の主題・分野の名前（名前の候補にだけ使う）。"""
    opt = options or {}
    clear_event_caches()   # 文書の入力（事柄の句）の覚えは、ここからは使わない（10 万件の最大メモリ）
    res = Result()
    vi, vw = vecs.ids, vecs.ws
    tg = [fid for fid in sorted(files) if _is_target(files[fid])]
    if len(tg) < MIN_SUB:
        return res
    pdirs = frozenset(opt.get("person_dirs") or ())
    fpath = {fid: folder_path(files[fid].rel_path, pdirs) for fid in tg}
    groups = list(groups)
    gidx = _group_index({fid: files[fid] for fid in tg}, groups)
    dict_subject = dict_subject or {}
    dict_function = dict_function or {}
    split = str(opt.get("top_split", "dept"))
    axis_on = AXIS_TOPS and split != "content" and \
        _axis_share(_axis_kinds(tg, files, opt.get("party_of") or {}), res.info) >= AXIS_SHARE
    if axis_on:
        split = "content"

    # --- 教師
    teach: dict[int, tuple[str, float]] = {}
    show: dict[str, Counter[str]] = defaultdict(Counter)
    for fid in tg:
        fp = fpath[fid]
        if not fp.keys:
            continue
        w = 1.0
        if fp.weak:
            w *= WEAK_W
        if fp.generic_after and len(fp.keys) == 1:
            w *= GENERIC_W
        teach[fid] = (fp.keys[0], w)
        show[fp.keys[0]][fp.shows[0]] += 1
    sup = Counter(k for k, _w in teach.values())
    tot = sum(sup.values()) or 1
    tops = {k for k, c in sup.items() if c >= MIN_TEACH and c >= SMALL_TOP * tot}
    teach = {fid: kw for fid, kw in teach.items() if kw[0] in tops}
    near_t, near_a = _knn(vi, vw, tg, set(teach), K, KNN_EDGES if len(tg) <= EXACT_MAX else KNN_EDGES_BIG, check)

    def knn_votes(fid: int) -> dict[str, float]:
        v: dict[str, float] = defaultdict(float)
        ids_, sims_ = near_t.get(fid, (array("I"), array("f")))
        for o, sv in zip(ids_, sims_):
            v[teach[o][0]] += sv * teach[o][1]
        t = sum(v.values())
        return {k: x / t for k, x in v.items()} if t else {}

    if len(teach) >= 5 and split != "content":
        tops = _split_containers(teach, fpath, show, near_t, res.info)
    if KEY_MIN_LIFT and len(teach) >= 5 and split != "content":
        drop = _incoherent_keys(teach, near_t)
        if drop and len(tops - drop) >= 2:
            tops -= drop
            teach = {fid: kw for fid, kw in teach.items() if kw[0] in tops}
            res.info.update(incoherent_keys=len(drop))
            near_t, near_a = _knn(vi, vw, tg, set(teach), K, KNN_EDGES if len(tg) <= EXACT_MAX else KNN_EDGES_BIG,
                                  check)

    # --- ゲート：教師を 1 件ずつ抜いた kNN の正解率と偶然の割合
    kappa = 0.0
    if len(teach) >= 5 and split != "content":
        hit = 0
        for fid, (k, _w) in teach.items():
            v = knn_votes(fid)
            if v and max(v, key=lambda x: v[x]) == k:
                hit += 1
        acc = hit / len(teach)
        maj = Counter(k for k, _w in teach.values()).most_common(1)[0][1] / len(teach)
        kappa = (acc - maj) / (1 - maj) if maj < 1 else 0.0
        res.info.update(loo=round(acc, 3), majority=round(maj, 3))
    res.info.update(kappa=round(kappa, 3), tops=len(tops), teachers=len(teach))
    if kappa < GATE:
        del near_t, teach, show   # 中身だけの経路では教師の近傍と表を使わない（10 万件で主題の計算の間に持たない）
        if axis_on:
            _axis_tops(res, tg, vi, vw, near_a, fpath, gidx, vecs.phrases, dict_subject, dict_function, check,
                       _target(opt), opt.get("party_of") or {}, bool(opt.get("weak_fit_review", False)),
                       lambda fid: files[fid].rel_path)
            return res
        _content_tops(res, tg, vi, vw, near_a, fpath, gidx, vecs.phrases, dict_subject, dict_function, check,
                      _target(opt))
        _distinct_top_names(res, [])
        return res

    # --- 最上位
    labs = sorted(tops)
    # 辞書の主題 → 最上位の分布（その組織の教師で数える。語の重ならない同じ業務の文書を、教師の多い最上位へ寄せる）
    dsd: dict[str, dict[str, float]] = {}
    if DICT_TOP_W:
        dcnt: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for fid, (k, w) in teach.items():
            ds_ = dict_subject.get(fid)
            if ds_:
                dcnt[ds_][k] += w
        for ds_, dc in dcnt.items():
            dn = sum(dc.values())
            if dn >= DICT_TOP_MIN:
                dsd[ds_] = {k: x / dn for k, x in dc.items()}
    knn = {fid: knn_votes(fid) for fid in tg}
    sq = {fid: sum(w * w for w in vw.get(fid, ())) for fid in tg}
    aw: dict[int, tuple[str, float]] = dict(teach)
    top: dict[int, str] = {}
    conf: dict[int, float] = {}
    for _it in range(ITERS):
        cen: dict[str, dict[int, float]] = {lab: defaultdict(float) for lab in labs}
        for fid, (lab, w) in aw.items():
            c = cen[lab]
            for t, x in zip(vi.get(fid, ()), vw.get(fid, ())):
                c[t] += w * x
        cn2 = {lab: sum(x * x for x in c.values()) for lab, c in cen.items()}
        newtop: dict[int, str] = {}
        newconf: dict[int, float] = {}
        for i, fid in enumerate(tg):
            if check is not None and i % 2000 == 0:
                check()
            ids, ws = vi.get(fid, array("I")), vw.get(fid, array("f"))
            cs: dict[str, float] = {}
            for lab in labs:
                d = _sparse_dot(ids, ws, cen[lab])
                n2 = cn2[lab]
                if fid in aw and aw[fid][0] == lab:
                    w = aw[fid][1]
                    n2 = n2 - 2 * w * d + w * w * sq[fid]
                    d = d - w * sq[fid]
                cs[lab] = d / (math.sqrt(max(n2, 0.0)) + 1e-9)
            mx = max(cs.values())
            e = {lab: math.exp((x - mx) / TAU) for lab, x in cs.items()}
            et = sum(e.values())
            kv = knn[fid]
            v = {lab: (1 - CW) * kv.get(lab, 0.0) + CW * e[lab] / et for lab in labs}
            dd = dsd.get(dict_subject.get(fid, ""))
            if dd:
                for lab, x in dd.items():
                    v[lab] += DICT_TOP_W * x
            if fid in teach:
                v[teach[fid][0]] += BETA * teach[fid][1]
            best = max(labs, key=lambda x: v[x])
            if v[best] <= 0:
                continue
            newtop[fid] = best
            newconf[fid] = v[best] / (sum(v.values()) or 1.0)
        top, conf = _smooth(gidx, newtop, newconf), newconf
        aw = {fid: (top[fid], teach[fid][1] if fid in teach else conf[fid] * SELF_TRAIN) for fid in tg if fid in top}
    # 確からしさ：1 位の点 / 点の合計。自分の置き場の最上位のままのファイルは FOLDER_SURE 以上（5 つのデータで、点が低くても
    # 6 割前後が参照の最上位と合っていた。中身で動かしたものは点 0.5 前後で 5 割）
    res.top_share = {fid: conf.get(fid, 0.0) for fid in top}
    res.top_conf = {fid: round(max(conf.get(fid, 0.0), FOLDER_SURE if fid in teach and teach[fid][0] == top[fid]
                                   else 0.0), 3) for fid in top}
    if not bool(opt.get("move_misc_files", True)):
        # 部署の「資料」「メモ」など雑多な場所のファイルは、その部署から動かさない
        for fid in tg:
            fp = fpath[fid]
            if fid in teach and fp.generic_after and len(fp.keys) == 1 and top.get(fid) != teach[fid][0]:
                top[fid] = teach[fid][0]
                res.top_conf[fid] = FOLDER_SURE
    res.top = top
    res.top_src = {fid: ("folder" if fid in teach and teach[fid][0] == top[fid] else "neighbor") for fid in top}
    mem_of: dict[str, list[int]] = defaultdict(list)
    for fid, lab in top.items():
        mem_of[lab].append(fid)
    res.top_name = {k: _top_name(k, show[k], [fpath[f] for f, kw in teach.items() if kw[0] == k],
                                 len(mem_of[k])) for k in labs}
    # 読めない名前のままの最上位は、中身（辞書の分野・主題の多数）で名前を付ける
    used = set(res.top_name.values())
    for k, nm in list(res.top_name.items()):
        if unreadable(nm, _seen_texts(mem_of.get(k, []), vecs.phrases)):
            alt = _content_top_name(mem_of.get(k, []), dict_function, dict_subject)
            if alt and alt not in used:
                res.top_name[k] = alt
                used.add(alt)

    # --- 主題
    # 定期の記録は回ごとの独立性を保つ。組み替えの保護にだけ使う。
    gidx.extend(("record", list(g.members)) for g in groups
                if g.kind == "record" and g.status != "candidate")
    target = _target(opt)
    for lab, idx in mem_of.items():
        if not idx:
            continue
        sj, sc = _subjects(idx, vi, vw, near_a, fpath, gidx, vecs.phrases, dict_subject, target, check,
                           res.top_name.get(lab, ""), DICT_BONUS,
                           bool(opt.get("weak_fit_review", False)), opt.get("party_of"))
        res.sub.update({f: v for f, v in sj.items() if not v.startswith("\x00")})
        res.sub_conf.update({f: v for f, v in sc.items() if f in res.sub})
    if opt.get("explicit_work") and opt.get("move_misc_files", True):
        _align_work(res, fpath, gidx, dict_subject, dict_function, opt["explicit_work"])
    if opt.get("move_misc_files", True):
        _unanchored_names(res, files, gidx)
    return res


def _unanchored_names(res: Result, files: dict[int, Any], groups: list[tuple[str, list[int]]]) -> None:
    """全員が弱い推測で別の場所に入った小分類。共通の名前が明記された資料を分けて要確認にする。"""
    loose: dict[tuple[str, str], list[int]] = defaultdict(list)
    supported = set()
    for fid, label in res.sub.items():
        pair = res.top[fid], label
        if res.top_src.get(fid) != "neighbor" or res.top_conf.get(fid, 0) >= .5:
            supported.add(pair)
        else:
            loose[pair].append(fid)
    seen = {textkit.fold(name) for name in res.top_name.values()}
    pending: dict[tuple[str, str], set[int]] = {}
    for pair, mem in loose.items():
        if pair in supported or len(mem) < 2:
            continue
        label = pair[1]
        key = textkit.fold(label)
        if len(key) < 4 or key in seen or _doctype_name(label):
            continue
        named = {i for i in mem if key in textkit.fold(getattr(files[i], "name", "") or "")}
        if len(named) >= 2 and 2 * len(named) > len(mem):
            pending[pair] = named
    if not pending:
        return
    # 案件と定期の記録は変えない。写し・版違いは全員が同じ名前の範囲内なら一緒に扱える。
    changes = {i: pair for pair in pending for i in loose[pair]}
    for kind_, ids in groups:
        pairs = {changes[i] for i in ids if i in changes}
        for pair in pairs:
            if pair in pending and (kind_ in ("case", "record") or not pending[pair].issuperset(ids)):
                del pending[pair]
    for pair, named in pending.items():
        label = pair[1]
        key = textkit.fold(label)
        if key in seen:
            continue
        new = _new_top_key(res, label)
        res.top_name[new] = label
        seen.add(key)
        for i in loose[pair]:
            if i in named:
                res.top[i] = new
                res.top_src[i] = "cluster"
            else:
                del res.sub[i]
                res.sub_conf.pop(i, None)
                res.sub_src.pop(i, None)


def _align_work(res: Result, paths: dict[int, FolderPath], groups: list[tuple[str, list[int]]],
                labels: dict[int, str], functions: dict[int, str], explicit: set[int]) -> None:
    """仮置きの資料で名前と本文が同じ業務を指す場合、周囲の様式よりその業務の置き場を優先する。

    業務の置き場は同じ主題で一致する複数の資料か、その組織の特定の部署への集中で判断する。
    置き場同士の競合があれば動かさない。案件・版・同じ中身や意味のある既存の小分類は維持する。
    """
    fixed = {fid for kind, ids in groups if kind in ("case", "series", "dup", "record") for fid in ids}
    homes: dict[str, Counter[str]] = defaultdict(Counter)
    owners: dict[str, Counter[str]] = defaultdict(Counter)
    copies: Counter[str] = Counter()
    for fid, current in res.top.items():
        label = labels.get(fid)
        if not label:
            continue
        if fid in explicit:
            copies[label] += 1
        if res.sub.get(fid) == label:
            homes[label][current] += 1
        if functions.get(fid) and res.top_src.get(fid) == "folder":
            owners[functions[fid]][current] += 1

    def dominant(votes: Counter[str], minimum: int) -> str | None:
        if votes:
            key, count = votes.most_common(1)[0]
            if count >= minimum and 3 * count >= 2 * sum(votes.values()):
                return key
        return None

    primary = {name: dominant(c, 2) for name, c in homes.items()}
    dept = {name: dominant(c, 3) for name, c in owners.items()}
    for fid in sorted(explicit):
        if fid not in res.top or fid in fixed:
            continue
        fp = paths[fid]
        if not fp.weak and fp.keys and (len(fp.keys) > 1 or not fp.generic_after):
            continue
        label = labels[fid]
        if _doctype_name(label) or _weak_name(label):
            continue
        old = res.top[fid]
        key = primary.get(label)
        if not key and not homes.get(label) and copies[label] >= 2:
            key = dept.get(functions.get(fid, ""))
        if not key or (key == old and res.sub.get(fid) == label):
            continue
        if res.top_conf.get(fid, 0) >= .7 and key != old:
            continue
        if key != old:
            res.top[fid] = key
            res.top_src[fid] = "neighbor"
            res.top_conf[fid] = .48   # 部署をまたぐものは確認できるようにする
        res.sub[fid] = label
        res.sub_conf[fid] = .65


def unreadable(s: str, seen: Iterable[str] | None = None) -> bool:
    """語として読めない名前（識別子の羅列「dqa6zr」「d8rkqq」「dvdnzm」）。分析と整理案の両方がこの判定を使う。

    - いつも読めない：区切りの無い英数字だけ（4〜16 字）で、英字と数字が混ざり数字の後に英字が続くもの、英字だけで母音が
      ほとんど無いもの（5 字以上）。
    - 中の資料が分かるとき（seen に中の資料の名前・題名・見出しの句を渡す）は、さらに、英字 2 字以上と数字が混ざるもの
      （「dcjth3」。英字 1〜3 字に数字だけの「PJ2026」「FY2024」は除く）と、英字 1〜3 字に数字 5 桁以上（「d53706」）も読めない。
      ただし中の資料の名前・題名に出る名前（製品の型番・案件の番号「K23073」）は読める。
    perturb_check：フォルダ名が意味を失うと置き先の名前に出る。整理案の第 10 回の決まりにそろえた（第 14 回）。"""
    t = s.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{4,16}", t):
        return False
    bad = False
    if re.search(r"\d", t) and re.search(r"[A-Za-z]", t):
        bad = bool(re.search(r"\d[A-Za-z]", t))   # 英字の後に数字だけ（「PJ2026」「K23073」）は番号の形で読める
        if not bad and seen is not None:
            bad = bool((re.search(r"[A-Za-z]{2,}", t) and not re.fullmatch(r"[A-Za-z]{1,3}\d+", t))
                       or re.fullmatch(r"[A-Za-z]{1,3}\d{5,}", t))
    else:
        letters = re.sub(r"[^A-Za-z]", "", t)
        bad = len(letters) >= 5 and sum(c in "aeiouyAEIOUY" for c in letters) < 0.2 * len(letters)
    if not bad or seen is None:
        return bad
    k = unicodedata.normalize("NFKC", t).casefold()
    return not any(k in unicodedata.normalize("NFKC", x).casefold() for x in seen)


def _seen_texts(mem: Iterable[int], phrases: dict[int, tuple[str, ...]]) -> list[str] | None:
    """中の資料の名前・題名・見出しの句（unreadable の seen）。"""
    return [p for fid in mem for p in phrases.get(fid, ())]


def _content_top_name(mem: list[int], dict_function: dict[int, str], dict_subject: dict[int, str]) -> str | None:
    """中身（辞書の分野・主題）から最上位の名前を作る（元のフォルダ名が読めないとき）。"""
    for d in (dict_function, dict_subject):
        c = Counter(d[i] for i in mem if d.get(i) and d[i].casefold() not in GENERIC_NAMES)
        if c:
            nm, k = c.most_common(1)[0]
            if k >= max(2, 0.3 * len(mem)):
                return nm
    return None


def _top_name(k: str, shows: Counter[str], fps: list[FolderPath], assigned: int = 0) -> str:
    """最上位の名前。元のフォルダの名前が中身を言わない一般の語（「管理」など）なら、その下の主な置き場の名前
    （多い 2 つまで。「経理・総務」）で言い表す。"""
    nm = shows.most_common(1)[0][0]
    if (nm.casefold() not in GENERIC_NAMES and not unreadable(nm)) or not fps:
        return nm
    sub = Counter(fp.shows[1] for fp in fps if len(fp.shows) > 1 and fp.shows[1].casefold() not in GENERIC_NAMES
                  and not unreadable(fp.shows[1]))
    best = sub.most_common(2)
    # 元の場所では目立っても、他の場所から集めた後には一部しか指さない名前は避ける。
    if not best or best[0][1] < TOP_SUB_SHARE * len(fps) or sum(v for _, v in best) < TOP_SUB_SHARE * assigned:
        return nm
    if len(best) > 1 and best[1][1] >= TOP_SUB_SHARE * len(fps):
        return f"{best[0][0]}・{best[1][0]}"
    return best[0][0]


def _bonus_edges(idx: list[int], fpath: dict[int, FolderPath], gidx: list[tuple[str, list[int]]],
                 base: dict[int, float], dense: bool, dict_bonus: float = 0.0) -> dict[int, float]:
    """近さに足すつながり（同じ 2 段目の元フォルダ・同じ名前の元フォルダ・群）。位置の組 → 足す値。"""
    pos = {fid: p for p, fid in enumerate(idx)}
    by2: dict[str, list[int]] = defaultdict(list)
    byany: dict[str, list[int]] = defaultdict(list)
    for fid in idx:
        ks = fpath[fid].keys[1:]
        if ks:
            by2[ks[0]].append(pos[fid])
        for k in dict.fromkeys(ks):
            byany[k].append(pos[fid])
    n = len(idx)
    bonus: dict[int, float] = defaultdict(float)
    nbr: dict[int, list[int]] = defaultdict(list)
    if not dense:
        for key in base:
            a, b = divmod(key, n)
            nbr[a].append(b)
            nbr[b].append(a)

    def pairs(mem: list[int]) -> Iterable[int]:
        if dense or len(mem) <= BIG_GROUP:
            for x in range(len(mem)):
                for y in range(x + 1, len(mem)):
                    yield _key(mem[x], mem[y], n)
            return
        ms = set(mem)
        seen: set[int] = set()
        for a in mem:
            for b in nbr.get(a, ()):
                if b in ms:
                    seen.add(_key(a, b, n))
        s = sorted(mem)
        seen.update(_key(a, b, n) for a, b in zip(s, s[1:]))   # 鎖（つながりを保つ）
        yield from seen

    for mem in by2.values():
        for pr in pairs(mem):
            bonus[pr] += FOLDER_BONUS
    if ANYKEY_BONUS:
        for mem in byany.values():
            if len(mem) >= 2:
                for pr in pairs(mem):
                    if bonus[pr] < ANYKEY_BONUS:
                        bonus[pr] = ANYKEY_BONUS
    for kind_, mem in gidx:
        if kind_ == "record":
            continue
        sub = [pos[i] for i in mem if i in pos]
        if len(sub) >= 2:
            w = CASE_BONUS if kind_ == "case" else dict_bonus if kind_ == "dict" else GROUP_BONUS
            for pr in pairs(sub):
                bonus[pr] += w
    return bonus


def _cluster(idx: list[int], vi: dict[int, array], vw: dict[int, array], near_a: dict[int, Near],
             fpath: dict[int, FolderPath], gidx: list[tuple[str, list[int]]], target: float,
             dict_bonus: float = 0.0) -> tuple[list[list[int]], dict[int, float]]:
    """idx を主題のまとまりに分ける（位置の並び）。小さいまとまりは近い大きいまとまりへ付け、付かないものは外す。"""
    n = len(idx)
    dense = n <= DENSE_MAX
    if dense:
        base = _pair_sims(idx, vi, vw)
    else:
        pos = {fid: p for p, fid in enumerate(idx)}
        base = {}
        for fid in idx:
            p = pos[fid]
            ids_, sims_ = near_a.get(fid, (array("I"), array("f")))
            for o, sv in zip(ids_, sims_):
                q = pos.get(o)
                if q is not None:
                    base[_key(p, q, n)] = sv
        del pos
    bonus = _bonus_edges(idx, fpath, gidx, base, dense, dict_bonus)
    edges = base   # 写さずに足す（10 万件で辺の表を 2 つ持たない）
    for pr, b in bonus.items():
        edges[pr] = min(1.0, edges.get(pr, 0.0) + b)
    del bonus
    merges = _upgma(n, edges, 0.02)
    lab = _cut_by_size(n, merges, target, SUB_HI)
    groups: dict[int, list[int]] = defaultdict(list)
    for p, l in enumerate(lab):
        groups[l].append(p)
    def keep(m: list[int]) -> bool:
        # 2 件のまとまりは、2 件のつながりが PAIR_MIN 以上なら主題にする（同じ元フォルダ・版違い・よく似た中身）
        return len(m) >= MIN_SUB or (len(m) == 2 and PAIR_MIN < 1.0 and edges.get(_key(m[0], m[1], n), 0.0) >= PAIR_MIN)

    big = {l: m for l, m in groups.items() if keep(m)}
    small = {p for l, m in groups.items() if l not in big for p in m}
    nb: dict[int, dict[int, float]] = defaultdict(dict)
    for key, sv in edges.items():
        a, b = divmod(key, n)
        if a in small:
            nb[a][b] = sv
        if b in small:
            nb[b][a] = sv
    lab_of = {q: l for l, m in big.items() for q in m}
    rank = {l: i for i, l in enumerate(big)}   # 同点のときは big の順で先のもの（前の全件の走査と同じ）
    for l, m in groups.items():
        if l in big:
            continue
        for p in m:
            # 大きいまとまりごとの平均の近さ（辺の無い組は 0）。付けたファイルは、そのまとまりの構成員として後の計算に入る
            acc: dict[int, float] = defaultdict(float)
            for q, sv in nb.get(p, {}).items():
                lq = lab_of.get(q)
                if lq is not None:
                    acc[lq] += sv
            best, bs = None, ATTACH
            for l2 in sorted(acc, key=rank.__getitem__):   # 辺のあるまとまりだけを見る（10 万件で全部のまとまりを回さない）
                if acc[l2] / len(big[l2]) > bs:
                    best, bs = l2, acc[l2] / len(big[l2])
            if best is not None:
                big[best] = big[best] + [p]
                lab_of[p] = best
    return sorted(big.values(), key=lambda m: (-len(m), m[0])), edges


def _separate_work(order: list[list[int]], idx: list[int], subjects: dict[int, str],
                   groups: list[tuple[str, list[int]]], paths: dict[int, FolderPath]) -> list[list[int]]:
    """同じ部署の中で、仮置き・様式の近さだけで混ざった業務を分け直す。

    複数の資料に現れる主題だけを使い、案件・版違い・写しと、元の小分類は崩さない。
    ここでの添字は _cluster と同じく idx の中の位置。
    """
    fixed = {fid for kind, ids in groups if kind in ("case", "series", "dup", "record") for fid in ids}
    out: list[list[int]] = []
    for m in order:
        buckets: dict[str, list[int]] = defaultdict(list)
        for p in m:
            fid = idx[p]
            fp = paths.get(fid)
            if fid in fixed or (fp and not fp.weak and len(fp.keys) > 1):
                continue
            label = subjects.get(fid)
            if label and not _doctype_name(label):
                buckets[label].append(p)
        work = [ps for ps in buckets.values() if len(ps) >= 2]
        if len(work) < 2:
            out.append(m)
            continue
        taken = {p for ps in work for p in ps}
        # 仕分けた後にもとのまとまりの大部分が残ると、少数派の名前を無関係な資料へ
        # 引き継ぎやすい。3 分の 2 以上の置き場所が明らかなときだけ独立させる。
        if 3 * len(taken) < 2 * len(m):
            out.append(m)
            continue
        out.extend(work)
        rest = [p for p in m if p not in taken]
        if len(rest) >= 2:
            out.append(rest)
    return sorted(out, key=lambda m: (-len(m), m[0]))


def _subjects(idx: list[int], vi: dict[int, array], vw: dict[int, array], near_a: dict[int, Near],
              fpath: dict[int, FolderPath], gidx: list[tuple[str, list[int]]], phrases: dict[int, tuple[str, ...]],
              dict_subject: dict[int, str], target: float, check: Callable[[], None] | None, parent: str = "",
              dict_bonus: float = 0.0, weak_fit: bool = False,
              party_of: dict[int, tuple[str, ...]] | None = None) -> tuple[dict[int, str], dict[int, float]]:
    if len(idx) < MIN_SUB:
        return {}, {}
    if check is not None:
        check()
    if dict_bonus:
        # 辞書の主題が同じファイルどうしのつながり（語の重ならない同じ業務の文書を結ぶ）
        byd: dict[str, list[int]] = defaultdict(list)
        for fid in idx:
            if dict_subject.get(fid):
                byd[dict_subject[fid]].append(fid)
        gidx = list(gidx) + [("dict", m) for m in byd.values() if len(m) >= 2]
    order, edges = _cluster(idx, vi, vw, near_a, fpath, gidx, target, dict_bonus)
    if dict_bonus:
        order = _separate_work(order, idx, dict_subject, gidx, fpath)
    df_all = _phrase_df(idx, phrases)
    if SPLIT_DOCTYPE_PARTY and party_of:
        order = _split_doctype_by_party(order, idx, df_all, fpath, phrases, dict_subject, party_of)
    cands = [_name_candidates([idx[p] for p in m], df_all, len(idx), fpath, phrases, dict_subject, True, NAME_SHARE)
             for m in order]
    out: dict[int, str] = {}
    sc: dict[int, float] = {}
    if parent:
        # 親（最上位）と同じ名前は主題の名前にしない（同じ名前の主題は付けないのと同じになるので、次の候補を使う）
        pf = textkit.fold(parent)
        cands = [[c for c in cs if textkit.fold(c[0]) != pf] or cs for cs in cands]
    linked: set[int] | None = None
    for m, nm, candidates in zip(order, _pick_names(cands), cands):
        for p in m:
            out[idx[p]] = nm   # 名前の無いまとまりは "\x00…"（中身だけの最上位の材料にだけ使い、主題にはしない）
            # 確からしさ：まとまりの中の平均の近さ（つながりを含む）を 0.5〜1 に
            s = sum(edges.get(_key(p, q, len(idx)), 0.0) for q in m if q != p) / max(1, len(m) - 1)
            sc[idx[p]] = round(0.5 + 0.5 * min(1.0, s * 2), 3)
            if weak_fit and s < FIT_MIN and not nm.startswith("\x00") \
                    and not _names_file(nm, idx[p], fpath, phrases, dict_subject):
                # 受け皿の型：まとまりの他の構成員と近くなく、主題の名前がこのファイルの名前・題名・見出し・元フォルダ・
                # 辞書の主題のどれにも出ない。確からしさを下げて要確認に回す
                sc[idx[p]] = WEAK_FIT_SCORE
        # 回覧・受信等の場所だけが共通で、少数の書類にしかない辞書の主題が
        # 唯一の見出し候補になった場合。裏付けのある資料だけに小分類を付け、
        # 残りは大分類か元の置き場に戻す。案件・版・写しをこの処理で分断しない。
        if weak_fit and candidates and all(src == "dict_weak" for _, src in candidates):
            weak = {idx[p] for p in m if sc[idx[p]] == WEAK_FIT_SCORE}
            if 2 * len(weak) > len(m):
                if linked is None:
                    linked = {i for kind, ids in gidx if kind in ("case", "series", "dup", "record") for i in ids}
                if len(m) - len(weak) < 2 or any(idx[p] in linked for p in m):
                    weak = {idx[p] for p in m}
                for fid in weak:
                    del out[fid], sc[fid]
    return out, sc


def _doctype_name(nm: str) -> bool:
    """名前が書類の種類の語だけ（「見積書」「月報」「稟議・報告」）。"""
    parts = [x for x in re.split(r"[・/／\s]", nm) if x]
    return bool(parts) and all((d := textkit.doctype_of(x)) is not None and d[1] == textkit.fold(x) for x in parts)


def _split_doctype_by_party(order: list[list[int]], idx: list[int], df_all: Counter[str],
                            fpath: dict[int, FolderPath], phrases: dict[int, tuple[str, ...]],
                            dict_subject: dict[int, str], party_of: dict[int, tuple[str, ...]]) -> list[list[int]]:
    """書類の種類の名前になるまとまりで、相手先が 2 つ以上（それぞれ 2 件以上）に分かれるものは、相手先ごとに分ける
    （第 21 回の型 2。種類の語だけで別々の相手先の資料が 1 つの主題に集まるのを防ぐ）。相手先の無い資料は残りのまとまりに。"""
    out: list[list[int]] = []
    for m in order:
        if len(m) < 2 * SPLIT_PARTY_MIN:
            out.append(m)
            continue
        cands = _name_candidates([idx[p] for p in m], df_all, len(idx), fpath, phrases, dict_subject, True, NAME_SHARE)
        if not cands or not _doctype_name(cands[0][0]):
            out.append(m)
            continue
        cnt: Counter[str] = Counter(x for p in m for x in set(party_of.get(idx[p], ())))
        common = {x for x, c in cnt.items() if c > 0.8 * len(m)}   # 自分の組織のように皆に出るものは手がかりにしない
        by: dict[str | None, list[int]] = defaultdict(list)
        for p in m:
            ps = [x for x in party_of.get(idx[p], ()) if x not in common and cnt[x] >= SPLIT_PARTY_MIN]
            by[max(ps, key=lambda x: (cnt[x], x)) if ps else None].append(p)
        parts = [g for k, g in by.items() if k is not None]
        if len(parts) < 2:
            out.append(m)
            continue
        out.extend(parts)
        if by.get(None):
            out.append(by[None])
    return sorted(out, key=lambda m: (-len(m), m[0]))


def _names_file(nm: str, fid: int, fpath: dict[int, FolderPath], phrases: dict[int, tuple[str, ...]],
                dict_subject: dict[int, str]) -> bool:
    """主題の名前がそのファイルを言い表すか：名前の部分（「・」で分けた 2 文字以上）が、ファイルの名前・題名・見出しの句、
    元フォルダの名前、辞書の主題のどれかと重なる。"""
    parts = [x for x in re.split(r"[・/／\s]", textkit.fold(nm)) if len(x) >= 2]
    if not parts:
        return True
    texts = [textkit.fold(t) for t in phrases.get(fid, ())]
    texts += [textkit.fold(t) for t in (fpath[fid].shows if fid in fpath else ())]
    if dict_subject.get(fid):
        texts.append(textkit.fold(dict_subject[fid]))
    return any(x in t or (len(t) >= 2 and t in x) for x in parts for t in texts)


def _phrase_df(ids: Iterable[int], phrases: dict[int, tuple[str, ...]]) -> Counter[str]:
    df: Counter[str] = Counter()
    for i in ids:
        df.update(phrases.get(i, ()))
    return df


def _name_candidates(mem: list[int], df_all: Counter[str], total: int, fpath: dict[int, FolderPath],
                     phrases: dict[int, tuple[str, ...]], dict_names: dict[int, str], use_folders: bool,
                     dict_share: float) -> list[tuple[str, str]]:
    """名前の候補を良い順に：(名前, 出どころ)。df_all・total は兄弟を含む全体の句の文書頻度と件数（外での頻度は差で求める）。"""
    n = len(mem)
    out: list[tuple[str, str]] = []
    last: list[tuple[str, str]] = []
    if use_folders:
        seen = _seen_texts(mem, phrases)
        c: dict[str, float] = defaultdict(float)
        for i in mem:
            for depth, s in enumerate(fpath[i].shows[1:] if i in fpath else ()):
                c[s] += 1.0 - 0.01 * depth
        for s, v in sorted(c.items(), key=lambda kv: -kv[1]):
            if v >= NAME_SHARE * n and s.casefold() not in GENERIC_NAMES:
                if unreadable(s, seen):
                    # 読めない元の名前は他に名前の候補が無いときの最後の手段（候補が無いとまとまりが主題にならず、
                    # 元の分け方そのものが消える）
                    last.append((s, "folder_weak"))
                else:
                    out.append((s, "folder"))
    d = Counter(dict_names[i] for i in mem if dict_names.get(i) and dict_names[i].casefold() not in GENERIC_NAMES)
    for lab, v in d.most_common(3):
        if v >= dict_share * n:
            out.append((lab, "dict"))
    df_in = _phrase_df(mem, phrases)
    sc = []
    for t, k in df_in.items():
        if k < max(2, 0.34 * n) or t.casefold() in GENERIC_NAMES:
            continue
        sc.append(((k / n) * math.log(1 + total / (1 + df_all[t] - k)) * (1 + 0.1 * min(len(t), 8)), t))
    for _s, t in sorted(sc, reverse=True)[:5]:
        out.append((t, "phrase"))
    for lab, v in d.most_common(3):
        if dict_share * n > v >= 2:
            out.append((lab, "dict_weak"))
    # 予備：2 件以上に出る句（外での頻度で重み）、1 件だけの辞書の主題（「その他」にしない）
    sc2 = []
    for t, k in df_in.items():
        if k >= 2 and k < max(2, 0.34 * n) and t.casefold() not in GENERIC_NAMES:
            sc2.append(((k / n) * math.log(1 + total / (1 + df_all[t] - k)) * (1 + 0.1 * min(len(t), 8)), t))
    for _s, t in sorted(sc2, reverse=True)[:3]:
        out.append((t, "phrase_weak"))
    for lab, v in d.most_common(3):
        if v == 1 or (v < 2 <= dict_share * n):
            out.append((lab, "dict_weak"))
    # 期間だけ・切り口だけの名前は名前にしない
    out = [(t, src) for t, src in out if not _weak_name(t)]
    return out or last


_PERIOD_PART = re.compile(r"(?:上半期|下半期|四半期|上期|下期|前期|後期|半期|期末|月末|年末|年度末|年度|年間|年次|月次|週次|日次|"
                          r"月度|令和|平成|昭和|第|期|年|月|週|日|度|元|fy|q|h|r)", re.I)
_VIEWPOINT = re.compile(r"(?:別|ごと|毎)$")


def _weak_name(t: str) -> bool:
    """中身を言わない名前：期間だけ（「上期」「2024年度」「6月末」）・切り口だけ（「顧客別」「月ごと」）。"""
    s = _nfkc(t).casefold()
    rest = _PERIOD_PART.sub("", _NUMSYM.sub("", s))
    return not rest or bool(_VIEWPOINT.search(s))


def _overlap(a: str, b: str) -> bool:
    a, b = a.casefold(), b.casefold()
    return a in b or b in a


def _pick_names(cands_list: list[list[tuple[str, str]]], fallback: str = "その他") -> list[str]:
    """兄弟で包含しあわない名前を、大きいまとまりから順に選ぶ。"""
    used: list[str] = []
    # 包含の判定を、使った名前の全部と 1 つずつ比べずに引く（第 28 回。結果は _overlap と同じ）：
    # c が使った名前のどれかに含まれる ⇔ 区切りでつないだ文字列に含まれる。使った名前のどれかが c に含まれる ⇔ c の部分文字列の表に当たる
    used_cf: set[str] = set()
    joined = ""

    def hits(c: str) -> bool:
        if not used:
            return False
        cc = c.casefold()
        if "\x01" in cc:
            return any(_overlap(c, u) for u in used)
        if cc in joined or "" in used_cf:
            return True
        n = len(cc)
        return any(cc[i:j] in used_cf for i in range(n) for j in range(i + 1, n + 1))

    for cands in cands_list:
        nm = next((c for c, _src in cands if not hits(c)), None)
        if nm is None and not cands:
            nm = f"\x00{len(used)}"   # 名前の手がかりが無いまとまり：主題にしない（印だけ。呼ぶ側で外す）
        if nm is None and cands and OVERLAP_POLICY != "number":
            # 候補がどれも兄弟の名前と包含しあう：連番の名前（「受入（2）」）は兄弟と見分けられないので、
            # 兄弟の名前に寄せる（merge）か主題にしない（none）
            sib = next((u for u in used if _overlap(cands[0][0], u)), None)
            nm = sib if (OVERLAP_POLICY == "merge" and sib is not None) else f"\x00{len(used)}"
        if nm is None:
            base = cands[0][0] if cands else fallback
            k = 2
            nm = f"{base}（{k}）"
            while nm in used:
                k += 1
                nm = f"{base}（{k}）"
        used.append(nm)
        used_cf.add(nm.casefold())
        joined = joined + "\x01" + nm.casefold() if joined else nm.casefold()
    return used


def _content_tops(res: Result, tg: list[int], vi: dict[int, array], vw: dict[int, array],
                  near_a: dict[int, Near], fpath: dict[int, FolderPath],
                  gidx: list[tuple[str, list[int]]], phrases: dict[int, tuple[str, ...]],
                  dict_subject: dict[int, str], dict_function: dict[int, str],
                  check: Callable[[], None] | None, target: float = SUB_TARGET,
                  reserved: frozenset[str] = frozenset()) -> None:
    """置き場のフォルダが中身で分けられていないとき：主題を先に作り、主題の重心を平均連結でまとめて最上位にする。
    reserved は、ほかの最上位（相手先の最上位）が使う名前の折り畳み：その名前は、ほかの候補があれば使わない。"""
    res.content_only = True
    sj, sc = _subjects(tg, vi, vw, near_a, fpath, gidx, phrases, dict_subject, target, check)
    bys: dict[str, list[int]] = defaultdict(list)
    for fid, s in sj.items():
        bys[s].append(fid)
    names = list(bys)
    if not names:
        return
    if len(names) < 2:
        s = names[0]
        nm0 = "資料" if s.startswith("\x00") else s
        k = _new_top_key(res, nm0)
        res.top_name[k] = nm0
        for fid in bys[s]:
            res.top[fid], res.top_conf[fid], res.top_src[fid] = k, sc.get(fid, 0.5), "cluster"
        return
    # 主題の重心（平均を正規化）と、その間の近さ
    cen_ids: dict[int, array] = {}
    cen_ws: dict[int, array] = {}
    for p, s in enumerate(names):
        acc: dict[int, float] = defaultdict(float)
        for fid in bys[s]:
            for t, x in zip(vi.get(fid, ()), vw.get(fid, ())):
                acc[t] += x
        nr = math.sqrt(sum(x * x for x in acc.values())) or 1.0
        items = list(acc.items())
        if len(tg) > EXACT_MAX and len(items) > 4 * VEC_TERMS:
            items = heapq.nlargest(4 * VEC_TERMS, items, key=lambda kv: kv[1])
        cen_ids[p] = array("I", (t for t, _x in items))
        cen_ws[p] = array("f", (x / nr for _t, x in items))
    sims = _pair_sims(list(range(len(names))), cen_ids, cen_ws) if len(names) <= DENSE_MAX * 2 else \
        _centroid_edges(len(names), cen_ids, cen_ws)
    w = [len(bys[s]) for s in names]
    lab0 = _content_labels(w, sims, len(tg), res.info)
    lab, rest_labs, moved = _bound_tops(lab0, w, sims, len(tg), res.info)
    weak_p = {p for p, l in enumerate(lab0) if l in moved}   # 数の保証で寄せた主題（つながりが弱い。確からしさを下げる）
    tgs: dict[int, list[int]] = defaultdict(list)
    for p, l in enumerate(lab):
        tgs[l].append(p)
    for i, l in enumerate(sorted(rest_labs, reverse=True)):
        # つながりの無い主題の受け皿：名前は「その他の資料」、確からしさは要確認の側
        k = _new_top_key(res, REST_TOP_NAME)
        res.top_name[k] = REST_TOP_NAME
        for p in tgs.pop(l):
            for fid in bys[names[p]]:
                res.top[fid], res.top_conf[fid], res.top_src[fid] = k, min(sc.get(fid, 0.5), REST_CONF), "cluster"
                if not names[p].startswith("\x00"):
                    res.sub[fid] = names[p]
                    res.sub_conf[fid] = sc.get(fid, 0.5)
    order = sorted(tgs.values(), key=lambda ps: -sum(len(bys[names[p]]) for p in ps))
    df_all = _phrase_df(tg, phrases)
    cands = [_name_candidates([fid for p in ps for fid in bys[names[p]]], df_all, len(tg), fpath, phrases,
                              dict_function, False, 0.4) for ps in order]
    if reserved:
        cands = [[c for c in cs if textkit.fold(c[0]) not in reserved] or cs for cs in cands]
    for ps, nm in zip(order, _pick_names(cands)):
        if nm.startswith("\x00"):
            nm = "資料"   # 名前の手がかりの無いまとまりの印は、最上位の名前にしない（重なりは _distinct_top_names で解く）
        k = _new_top_key(res, nm)
        res.top_name[k] = nm
        for p in ps:
            s = names[p]
            for fid in bys[s]:
                res.top[fid], res.top_conf[fid], res.top_src[fid] = \
                    k, (min(sc.get(fid, 0.5), REST_CONF) if p in weak_p else sc.get(fid, 0.5)), "cluster"
                if not s.startswith("\x00") and not _overlap(s, nm):
                    res.sub[fid] = s
                    res.sub_conf[fid] = sc.get(fid, 0.5)


def _content_labels(w: list[int], sims: dict[int, float], n: int, info: dict[str, Any]) -> list[int]:
    """中身だけの最上位：主題（資料の数 w、近さ sims）をまとめたラベル。n は資料の数。"""
    want = min(12, max(4, round(math.sqrt(n / 2))))
    if CONTENT_TOP_CAP:
        return _labels_capped(w, sims, want, CONTENT_TOP_CAP * n, info)
    merges = _upgma(len(w), sims, 1e-9)
    best: tuple[float, int] | None = None
    for step in range(46):
        thr = 0.3 + (1.2 - 0.3) * step / 45
        if thr >= 1.0:
            m, count = len(merges), 1
        else:
            m = sum(1 for s, _a, _b in merges if 1.0 - s <= thr + 1e-12)
            count = len(w) - m
        cost = abs(count - want)
        if best is None or cost < best[0]:
            best = (cost, m if thr < 1.0 else -1)
    assert best is not None
    return [0] * len(w) if best[1] < 0 else _labels_at(len(w), merges, best[1])


TOP_EXTRA = 3            # 中身だけの最上位の数が「目標＋これ」を超えたら、つながりの弱い主題を寄せる
REST_TOP_NAME = "その他の資料"
REST_CONF = 0.4          # 受け皿・数の保証で寄せた資料の最上位の確からしさの上限（0.5 未満は整理案で要確認）


def _bound_tops(lab: list[int], w: list[int], sims: dict[int, float], n: int,
                info: dict[str, Any]) -> tuple[list[int], set[int], set[int]]:
    """最上位の数の保証。辺が無くてつながらない主題が残り、まとまりが「目標＋TOP_EXTRA」を超えたら、資料の多い順に
    「目標＋TOP_EXTRA」個のまとまりを残し（1 つ増えても、寄せるのは増えた分だけ）、ほかは資料の多い順に、平均の近さ
    （辺の無い組は 0。寄せた後は、寄せたまとまりへの辺も分子に足す平均連結）の最も高い残したまとまりへ、上限
    （CONTENT_TOP_CAP）を守って寄せる。近さが正のものが無ければ受け皿（上限ごとに分ける）に入れる。
    戻り値は新しいラベル、受け皿のラベル（負の数）、寄せた（受け皿を含む）元のラベル。"""
    want = min(12, max(4, round(math.sqrt(n / 2))))
    files: dict[int, int] = defaultdict(int)
    nsub: dict[int, int] = defaultdict(int)
    for p, l in enumerate(lab):
        files[l] += w[p]
        nsub[l] += 1
    if len(files) <= want + TOP_EXTRA:
        return lab, set(), set()
    keep = sorted(files, key=lambda l: (-files[l], l))[:want + TOP_EXTRA]
    ks = set(keep)
    acc: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))   # 寄せる側 → 残した側の辺の和
    side: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))  # 寄せる側どうしの辺の和
    m = len(lab)
    for key, sv in sims.items():
        a, b = divmod(key, m)
        la, lb = lab[a], lab[b]
        if la == lb or (la in ks and lb in ks):
            continue
        if la in ks:
            acc[lb][la] += sv
        elif lb in ks:
            acc[la][lb] += sv
        else:
            side[la][lb] += sv
            side[lb][la] += sv
    cap = CONTENT_TOP_CAP * n if CONTENT_TOP_CAP else float("inf")
    new_of: dict[int, int] = {}
    rest: list[int] = []
    for l in sorted((l for l in files if l not in ks), key=lambda l: (-files[l], l)):
        best, bs = None, 0.0
        for l2, sv in sorted(acc.get(l, {}).items()):
            v = sv / (nsub[l] * nsub[l2])
            if v > bs and files[l2] + files[l] <= cap:
                best, bs = l2, v
        if best is None:
            rest.append(l)
            continue
        new_of[l] = best
        files[best] += files[l]
        nsub[best] += nsub[l]
        for y, sv in side.pop(l, {}).items():   # まだ寄せていないまとまりから l への辺は、これからは best への辺
            if y not in new_of and y not in ks:
                acc[y][best] += sv
                side[y].pop(l, None)
    bins: list[int] = []   # 受け皿：上限を超えないように、入る最初の受け皿へ（資料の多い順。first-fit decreasing）
    for l in rest:
        j = next((i for i, u in enumerate(bins) if u + files[l] <= cap), None)
        if j is None:
            bins.append(0)
            j = len(bins) - 1
        bins[j] += files[l]
        new_of[l] = -1 - j
    info.update(content_tops_bounded=len(new_of), content_tops_rest=len(rest))
    return [new_of.get(l, l) for l in lab], {v for v in new_of.values() if v < 0}, set(new_of)


_ROLE_DIR = re.compile(r"^(?:担当者?)[\s_\-・]*(.*)$")
_DEVICE_DIR = re.compile(r"^(?:fax|ファクス|ファックス|複合機|scans?|スキャン)", re.I)


def _party_containers(tg: list[int], files: dict[int, Any], party_of: dict[int, tuple[str, ...]]) -> set[str]:
    """相手先の入れ物：子のフォルダの半分以上（2 つ以上）が、その下の資料の半分以上の相手先の名前を含むフォルダのパス。"""
    kids: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for fid in tg:
        comps = files[fid].rel_path.split("/")[:-1]
        for i in range(len(comps) - 1):
            kids["/".join(comps[:i + 1])][comps[i + 1]].append(fid)
    folded: dict[int, list[str]] = {}
    for fid in tg:
        if party_of.get(fid):
            folded[fid] = [x for x in map(textkit.fold, party_of[fid]) if len(x) >= 2]
    out: set[str] = set()
    for par, ch in kids.items():
        hit = 0
        for c, mem in ch.items():
            fc = textkit.fold(c)
            n = sum(1 for m in mem if any(fp in fc for fp in folded.get(m, ())))
            if n >= 0.5 * len(mem):
                hit += 1
        if hit >= 2 and hit >= 0.5 * len(ch):
            out.add(par)
    return out


def _axis_kinds(tg: list[int], files: dict[int, Any], party_of: dict[int, tuple[str, ...]]) -> dict[int, str]:
    """元のフォルダの最初の意味のある段の軸：field（分野）／doctype（書類の種類）／person（人）／device（機器）／party（相手先の入れ物）。"""
    pc = _party_containers(tg, files, party_of)
    out: dict[int, str] = {}
    memo: dict[str, tuple[str, str]] = {}
    for fid in tg:
        comps = files[fid].rel_path.split("/")[:-1]
        for i, comp in enumerate(comps):
            kc = memo.get(comp)
            if kc is None:
                kc = memo[comp] = (kind(comp), clean(comp))
            k, c = kc
            if k == "loose" and _DEVICE_DIR.match(c):
                out[fid] = "device"
                break
            if k != "meaningful":
                continue
            m = _ROLE_DIR.match(c)
            if "/".join(comps[:i + 1]) in pc:
                out[fid] = "party"
            elif m and (not m.group(1) or _PERSONLIKE.match(m.group(1).casefold())):
                out[fid] = "person"
            elif _DEVICE_DIR.match(c):
                out[fid] = "device"
            elif _doctype_name(c):
                out[fid] = "doctype"
            else:
                out[fid] = "field"
            break
    return out


def _axis_share(kinds_: dict[int, str], info: dict[str, Any]) -> float:
    """鍵のある資料のうち、分野でない軸の鍵の資料の割合。"""
    cnt = Counter(kinds_.values())
    n = sum(cnt.values())
    share = (n - cnt["field"]) / n if n else 0.0
    info.update(axis_share=round(share, 3), axis_kinds=dict(cnt))
    if n and cnt["party"] < AXIS_PARTY_SHARE * n:
        return 0.0
    return share


def _axis_tops(res: Result, tg: list[int], vi: dict[int, array], vw: dict[int, array], near_a: dict[int, Near],
               fpath: dict[int, FolderPath], gidx: list[tuple[str, list[int]]], phrases: dict[int, tuple[str, ...]],
               dict_subject: dict[int, str], dict_function: dict[int, str], check: Callable[[], None] | None,
               target: float, party_of: dict[int, tuple[str, ...]], weak_fit: bool,
               files_path: Callable[[int], str]) -> None:
    """AXIS_TOPS：相手先の強い資料（その相手先の資料が AXIS_PARTY_MIN 件以上）は相手先を最上位に、残りは中身のまとまりで。
    相手先は折り畳み（textkit.fold）で数える（「A-B」と「AB」は同じ相手先）。表示は最も多い書き方。"""
    cnt: Counter[str] = Counter()
    spell: dict[str, Counter[str]] = defaultdict(Counter)
    for fid in tg:
        pp = party_of.get(fid)
        if pp:
            cnt[textkit.fold(pp[0])] += 1
            spell[textkit.fold(pp[0])][pp[0]] += 1
    seen: Counter[str] = Counter()
    named: Counter[str] = Counter()
    for fid in tg:
        rp = textkit.fold(files_path(fid))
        for fx in {textkit.fold(x) for x in party_of.get(fid, ())}:
            seen[fx] += 1
            if len(fx) >= 2 and fx in rp:
                named[fx] += 1
    ok = {x for x in cnt if cnt[x] >= AXIS_PARTY_MIN and named[x] >= AXIS_PARTY_PATH * seen[x]}
    by_party: dict[str, list[int]] = defaultdict(list)
    rest: list[int] = []
    for fid in tg:
        ps = party_of.get(fid)
        fx = textkit.fold(ps[0]) if ps else ""
        if fx in ok:
            by_party[fx].append(fid)
        else:
            rest.append(fid)
    if len(rest) >= MIN_SUB:
        _content_tops(res, rest, vi, vw, near_a, fpath, gidx, phrases, dict_subject, dict_function, check, target,
                      frozenset(by_party))
    res.content_only = True
    party_keys: list[str] = []
    for fx, idx in sorted(by_party.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        p = min(spell[fx].items(), key=lambda kv: (-kv[1], kv[0]))[0]
        k = _new_top_key(res, fx, PARTY_NS)   # 相手先の鍵は表示名でなく相手先の折り畳みから（再分析で中身の名前に左右されない）
        res.top_name[k] = p
        party_keys.append(k)
        for fid in idx:
            res.top[fid], res.top_conf[fid], res.top_src[fid] = k, 0.5, "cluster"
            res.sub.pop(fid, None)
        sj, sc = _subjects(idx, vi, vw, near_a, fpath, gidx, phrases, dict_subject, target, check, p, 0.0,
                           weak_fit, party_of)
        res.sub.update({f: v for f, v in sj.items() if not v.startswith("\x00")})
        res.sub_conf.update({f: v for f, v in sc.items() if f in res.sub})
    res.info.update(axis_party_tops=len(by_party))
    _distinct_top_names(res, party_keys)


PARTY_NS = "party:"   # 相手先の最上位の鍵の名前空間（折り畳みは「:」を含まないので、中身の最上位の鍵と重ならない）


def _new_top_key(res: Result, name: str, ns: str = "") -> str:
    """中身・相手先の最上位の鍵：「grp:」＋名前空間＋名前の折り畳み。既にある鍵と重なれば「#2」「#3」… を付ける（上書きしない）。"""
    base = "grp:" + ns + textkit.fold(name)
    k, i = base, res.key_next.get(base, 2)
    while k in res.top_name:
        k, i = f"{base}#{i}", i + 1
    res.key_next[base] = i
    return k


def _distinct_top_names(res: Result, first: list[str]) -> None:
    """鍵の違う最上位の表示名が折り畳みで重なるとき、後のものに「（2）」… を付ける（最後に解く）。
    first（相手先の最上位）の名前を先に取り、相手先の名前はそのまま残す。"""
    seen: set[str] = set()
    nxt: dict[str, int] = {}
    for k in first + sorted(set(res.top_name) - set(first)):
        nm = nm2 = res.top_name[k]
        i = nxt.get(nm, 2)
        while textkit.fold(nm2) in seen:
            nm2, i = f"{nm}（{i}）", i + 1
        nxt[nm] = i
        seen.add(textkit.fold(nm2))
        res.top_name[k] = nm2


def _labels_capped(w: list[int], edges: dict[int, float], want: int, cap: float,
                   stats: dict[str, Any] | None = None) -> list[int]:
    """大きさの上限つきの平均連結。w は主題ごとの資料の数、edges は主題の間の近さ（鍵は _key(a, b, len(w))）。
    近い順に併合し、資料の数が cap を超える併合は飛ばす（近さは成立した併合だけで更新する）。まとまりが want 個になったら止める。
    初めから cap を超える主題はそのまま残る（上限は新しい併合にだけ効く）。"""
    n = len(w)
    size = [1] * n          # 平均連結の分母（主題の数）
    files = list(w)         # 上限を調べる資料の数
    link: list[dict[int, float]] = [dict() for _ in range(n)]
    heap: list[tuple[float, int, int]] = []
    for key, s in edges.items():
        a, b = divmod(key, n)
        link[a][b] = link[a].get(b, 0.0) + s
        link[b][a] = link[b].get(a, 0.0) + s
        if s >= 1e-9:
            heap.append((-s, a, b))
    heapq.heapify(heap)
    lab = list(range(n))
    alive = [True] * n
    count = n
    skipped = 0
    limit = max(HEAP_COMPACT_MIN, 2 * len(heap))
    while heap and count > want:
        if len(heap) > limit:
            heap = _heap_compact(heap, link, size, alive)
            limit = max(HEAP_COMPACT_MIN, 2 * len(heap))
        negs, a, b = heapq.heappop(heap)
        if not (alive[a] and alive[b]):
            continue
        cur = link[a].get(b, 0.0) / (size[a] * size[b])
        if abs(cur + negs) > 1e-9:
            continue   # 古い値
        if files[a] + files[b] > cap:
            skipped += 1
            continue   # 上限を超える併合は飛ばす（大きさは増えるだけなので、この組は二度と成り立たない）
        if size[b] > size[a]:
            a, b = b, a
        alive[b] = False
        lab[b] = a
        size[a] += size[b]
        files[a] += files[b]
        count -= 1
        lb = link[b]
        link[b] = {}
        la = link[a]
        la.pop(b, None)
        for c, s in lb.items():
            if c == a:
                continue
            link[c].pop(b, None)
            nv = la.get(c, 0.0) + s
            la[c] = nv
            link[c][a] = nv
        for c, s in la.items():
            avg = s / (size[a] * size[c])
            if avg >= 1e-9:
                heapq.heappush(heap, (-avg, a, c) if a < c else (-avg, c, a))

    if stats is not None:
        stats.update(content_tops_want=want, content_tops_n=count, content_cap_skipped=skipped)

    def root(i: int) -> int:
        while lab[i] != i:
            i = lab[i]
        return i
    return [root(i) for i in range(n)]


def _centroid_edges(n: int, ids: dict[int, array], ws: dict[int, array]) -> dict[int, float]:
    """重心が多いとき：近い重心（上位 KNN_EDGES）の辺だけ。"""
    _t, near_a = _knn(ids, ws, list(range(n)), set(), 0, KNN_EDGES, None)
    out: dict[int, float] = {}
    for a, (bs, ss) in near_a.items():
        for b, sv in zip(bs, ss):
            out[_key(a, b, n)] = sv
    return out


def facets(res: Result) -> dict[int, list[Facet]]:
    """file_id → [function, subject]。"""
    out: dict[int, list[Facet]] = {}
    for fid, k in res.top.items():
        fv = ("" if k.startswith("grp:") else "org:") + k
        fs = [Facet("function", fv, res.top_name.get(k, k), round(min(1.0, res.top_conf.get(fid, 0.5)), 3),
                    res.top_src.get(fid, "neighbor"))]
        s = res.sub.get(fid)
        if s and textkit.fold(s) != textkit.fold(res.top_name.get(k, "")):
            fs.append(Facet("subject", f"{fv}_{textkit.fold(s)}", s, res.sub_conf.get(fid, 0.5),
                            res.sub_src.get(fid, "cluster")))
        out[fid] = fs
    return out
