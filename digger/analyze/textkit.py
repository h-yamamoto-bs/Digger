"""文言・正規化・日付の共通の関数（分析と整理の両方が使う。整理の担当はここを使い、同じ処理を別に持たない）。

公開するもの：
- `nfkc(s)`             NFKC と空白の整理（normalize.nfkc と同じ）。
- `fold(s)`             比較用のキー（NFKC・小文字・空白と区切りを除く）。
- `parse_name(name, ext)`  名前の分解（normalize.parse_name。語幹・表示名・版・日付・番号）。
- `find_periods(text, fy_start_month)`  書かれた対象期間（年度・年月・年・半期・四半期）の一覧。
- `period_of_name(name, fy_start_month)`  名前に書かれた対象期間のうち最も細かいもの（無ければ None）。
- `fiscal_year(y, m, start_month)`  年月 → 年度。
- `party_key(s)` / `strip_honorific(s)`  相手先の名前を寄せる（敬称・法人格を除く）。
- `doctype_of(text)`    文書の種類（「見積書」など）。無ければ None。

期間の value の約束（ファセット period と同じ）：
  "FY2025"（年度）、"2025-H1"／"2025-H2"（年度の上期・下期）、"2025-Q1"〜（年度の四半期）、
  "2025-07"（年月）、"2025"（暦年）。label は人に見せる表記（「2025年度」「2025年7月」）。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from . import normalize
from .normalize import nfkc, parse_name, text_key  # noqa: F401（公開）

__all__ = ["nfkc", "fold", "parse_name", "text_key", "Period", "find_periods", "period_of_name", "fiscal_year",
           "party_key", "strip_honorific", "doctype_of", "doctype_word", "DOCTYPES"]


_FOLD_SEP = re.compile(r"[\s_\-‐－・.,、。:：/\\()（）\[\]【】「」『』]+")
FOLD_CACHE_CHARS = 40   # 覚えるのは短い語（タグの候補・書類の種類）だけ。10 万件で同じ語を何百万回もたたむ（第 28 回）


def fold(s: str) -> str:
    """比較用のキー：NFKC・小文字にし、空白・区切り記号を除く。"""
    if s and len(s) <= FOLD_CACHE_CHARS:
        return _fold_short(s)
    return _fold(s)


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return _FOLD_SEP.sub("", s)


_fold_short = lru_cache(maxsize=1 << 15)(_fold)


def fiscal_year(y: int, m: int, start_month: int = 4) -> int:
    """年月の属する年度（start_month 月はじまり。1 月はじまりなら暦年）。"""
    return y if m >= start_month else y - 1


# ------------------------------------------------------------------ 期間
@dataclass(frozen=True)
class Period:
    kind: str          # fy / half / quarter / month / year / day
    value: str         # 上の約束の値（day は "2025-07" に丸めた値）
    label: str
    text: str          # 元の表記
    start: int         # text の中の位置
    end: int
    assumed: bool = False   # 2 桁年など、仮定を含む

    @property
    def rank(self) -> int:
        """細かさ（大きいほど細かい）。"""
        return {"year": 0, "fy": 1, "half": 2, "quarter": 3, "month": 4, "day": 4}.get(self.kind, 0)


_HALF = re.compile(r"^[\s_\-]*(上期|下期|上半期|下半期|前期|後期|1H|2H|H1|H2)")
_QUARTER = re.compile(r"^[\s_\-]*(?:第\s*([1-4])\s*四半期|([1-4])\s*Q|Q\s*([1-4]))(?![0-9])")
_FY_AFTER = re.compile(r"^\s*年度")


def find_periods(text: str, fy_start_month: int = 4) -> list[Period]:
    """文字列に書かれた期間（日付の表記の解析は normalize.find_dates と同じ）。"""
    s = nfkc(text or "")
    out: list[Period] = []
    for sp in normalize.find_dates(s, []):
        v = str(sp.value)
        if not v.startswith("--"):
            y0 = int(v[:4])
            explicit = "年" in sp.text or "度" in sp.text or not sp.text.isdigit()
            if not (1950 <= y0 <= 2099) or (not explicit and not (1990 <= y0 <= 2049)):
                continue   # 「190501」のような番号を 1905 年 1 月にしない
        after = s[sp.end:sp.end + 8]
        raw = sp.text
        if sp.sub == "y":
            y = int(v)
            fm = _FY_AFTER.match(after)
            is_fy = "年度" in raw or bool(fm) or raw.upper().startswith("FY")
            end = sp.end + (len(fm.group(0)) if fm else 0)
            hm = _HALF.match(s[end:end + 6])
            qm = _QUARTER.match(s[end:end + 8])
            if hm:
                h = 1 if hm.group(1) in ("上期", "上半期", "前期", "1H", "H1") else 2
                out.append(Period("half", f"{y}-H{h}", f"{y}年度{'上期' if h == 1 else '下期'}",
                                  s[sp.start:end + hm.end()], sp.start, end + hm.end()))
            elif qm:
                q = int(next(g for g in qm.groups() if g))
                out.append(Period("quarter", f"{y}-Q{q}", f"{y}年度 第{q}四半期", s[sp.start:end + qm.end()],
                                  sp.start, end + qm.end()))
            elif is_fy:
                out.append(Period("fy", f"FY{y}", f"{y}年度", s[sp.start:end], sp.start, end))
            else:
                out.append(Period("year", f"{y}", f"{y}年", raw, sp.start, sp.end, sp.assumed))
        elif sp.sub in ("ym", "ymd") and not v.startswith("--"):
            y, mo = int(v[:4]), int(v[5:7])
            out.append(Period("month" if sp.sub == "ym" else "day", f"{y:04d}-{mo:02d}", f"{y}年{mo}月", raw,
                              sp.start, sp.end, sp.assumed))
    # 年の無い「上期」「第2四半期」は年度が分からないので返さない（勝手に補わない）
    del fy_start_month
    return out


def period_of_name(name: str, fy_start_month: int = 4) -> Period | None:
    """名前に書かれた対象期間のうち最も細かいもの（同じ細かさなら先に書かれたもの）。"""
    ps = [p for p in find_periods(name, fy_start_month) if not p.assumed]
    if not ps:
        return None
    return sorted(ps, key=lambda p: (-p.rank, p.start))[0]


# ------------------------------------------------------------------ 相手先
LEGAL_FORMS = ("株式会社", "有限会社", "合同会社", "合資会社", "合名会社", "一般社団法人", "公益社団法人",
               "一般財団法人", "公益財団法人", "社会福祉法人", "医療法人社団", "医療法人財団", "医療法人", "学校法人", "特定非営利活動法人",
               "NPO法人", "独立行政法人", "国立大学法人", "弁護士法人", "税理士法人", "司法書士法人", "行政書士法人",
               "社会保険労務士法人", "監査法人", "宗教法人", "農事組合法人", "地方独立行政法人", "(株)", "(有)", "(合)", "(社)", "(財)", "(医)", "(学)",
               "Inc.", "Inc", "Co.,Ltd.", "Co., Ltd.", "Ltd.", "LLC", "K.K.")
HONORIFICS = ("御中", "様方", "様", "殿", "さま", "各位", "宛")
_LEGAL_RX = re.compile("|".join(re.escape(x) for x in sorted(LEGAL_FORMS, key=len, reverse=True)))


def strip_honorific(s: str) -> str:
    """末尾の敬称（様・御中・殿…）を除く。"""
    t = nfkc(s).strip()
    changed = True
    while changed:
        changed = False
        for h in HONORIFICS:
            if t.endswith(h) and len(t) > len(h):
                t = t[:-len(h)].rstrip()
                changed = True
    return t


def party_key(s: str) -> str:
    """相手先の比較用の名前：敬称と法人格を除き、空白を詰める（青嵐運送様／㈱青嵐運送 → 青嵐運送）。"""
    t = strip_honorific(s)
    t = _LEGAL_RX.sub("", t)
    return re.sub(r"[\s　・]+", "", t).strip()


# ------------------------------------------------------------------ 文書の種類
# 正規の名前 → 表記（長い表記から当てる）。業務の文書でよく使う種類だけ。
DOCTYPES: dict[str, tuple[str, ...]] = {
    "見積書": ("御見積書", "お見積書", "見積書", "見積り書", "見積もり書", "見積明細", "見積", "見積り", "見積もり",
              "quotation", "estimate"),
    "請求書": ("御請求書", "請求書", "請求明細", "invoice"),
    "納品書": ("納品書", "納品明細"),
    "領収書": ("領収書", "領収証", "receipt"),
    "発注書": ("発注書", "注文書", "発注票", "purchase order"),
    "注文請書": ("注文請書", "受注書", "請書"),
    "契約書": ("業務委託契約書", "基本契約書", "秘密保持契約書", "売買契約書", "賃貸借契約書", "雇用契約書", "契約書",
              "NDA", "contract", "agreement"),
    "覚書": ("覚書", "合意書", "念書"),
    "議事録": ("議事録", "会議録", "打合せ記録", "打ち合わせ記録", "打合せメモ", "minutes"),
    "日報": ("日報", "業務日報", "作業日報"),
    "週報": ("週報", "週次報告"),
    "月次報告": ("月次報告書", "月次報告", "月報"),
    "報告書": ("完了報告書", "出張報告書", "調査報告書", "事故報告書", "報告書", "レポート", "report"),
    "企画書": ("企画書", "企画案"),
    "提案書": ("提案書", "ご提案", "提案資料", "proposal"),
    "計画書": ("事業計画書", "実施計画書", "計画書", "計画表"),
    "要件定義書": ("要件定義書", "要求仕様書", "要件定義"),
    "仕様書": ("仕様書", "specification"),
    "設計書": ("基本設計書", "詳細設計書", "設計書"),
    "手順書": ("手順書", "作業手順", "操作手順", "マニュアル", "操作説明書", "取扱説明書", "manual"),
    "規程": ("就業規則", "規程", "規定", "規則", "要綱", "細則", "ガイドライン"),
    "申請書": ("申請書", "申込書", "届出書", "届出", "届", "申請"),
    "稟議書": ("稟議書", "稟議", "起案書"),
    "通知": ("通知書", "お知らせ", "ご案内", "案内状", "通知"),
    "依頼書": ("依頼書", "ご依頼"),
    "履歴書": ("履歴書", "職務経歴書"),
    "名簿": ("名簿", "連絡先一覧", "住所録"),
    "台帳": ("台帳", "管理台帳"),
    "課題管理表": ("課題管理表", "課題一覧", "課題表"),
    "進捗表": ("進捗管理表", "進捗表", "進捗報告"),
    "工程表": ("工程表", "スケジュール", "日程表", "予定表", "ガントチャート"),
    "集計表": ("集計表", "集計"),
    "予算書": ("予算書", "予算表", "予算案"),
    "決算書": ("決算書", "財務諸表", "貸借対照表", "損益計算書"),
    "精算書": ("経費精算書", "交通費精算書", "精算書", "経費精算", "交通費精算"),
    "明細書": ("明細書", "給与明細", "明細"),
    "伝票": ("伝票", "仕訳帳"),
    "勤務表": ("勤務表", "出勤簿", "タイムシート", "勤怠表"),
    "評価表": ("評価シート", "評価表", "考課表"),
    "アンケート": ("アンケート", "調査票", "questionnaire"),
    "チェックリスト": ("チェックリスト", "点検表", "checklist"),
    "証明書": ("証明書",),
    "発表資料": ("プレゼン資料", "発表資料", "説明資料", "presentation"),
}
_DOC_VARIANTS = sorted(((fold(v), canon) for canon, vs in DOCTYPES.items() for v in vs), key=lambda x: -len(x[0]))
# 短い表記（「届」「申請」「見積」）は名前の終わりにあるときだけ使う
_END_ONLY = {fold(x) for x in ("届", "届出", "申請", "見積", "見積り", "見積もり", "明細", "集計", "通知", "稟議", "請書",
                               "規則", "規定", "report", "manual", "contract", "agreement", "estimate")}


def doctype_of(text: str, at_end_only: bool = False) -> tuple[str, str] | None:
    """文字列に含まれる文書の種類 → (正規の名前, 当たった表記の比較キー)。名前の後ろにあるものを優先。"""
    if text and len(text) <= FOLD_CACHE_CHARS:
        return _doctype_short(text, at_end_only)   # 短い語は結果を覚える（タグの候補ごとに何度も聞かれる。第 28 回）
    return _doctype_of(text, at_end_only)


def _doctype_of(text: str, at_end_only: bool = False) -> tuple[str, str] | None:
    k = fold(text)
    if not k:
        return None
    return _doctype_in(k, at_end_only, _DOC_VARIANTS)


def _doctype_in(k: str, at_end_only: bool, variants: list[tuple[str, str]]) -> tuple[str, str] | None:
    best: tuple[int, int, str, str] | None = None
    for v, canon in variants:
        if not v:
            continue
        i = k.rfind(v)
        if i < 0:
            continue
        end = i + len(v)
        at_end = end == len(k)
        if (v in _END_ONLY or at_end_only) and not at_end:
            continue
        if v.isascii() and not _ascii_word(k, i, end):
            continue
        cand = (end, len(v), canon, v)
        if best is None or cand[:2] > best[:2]:
            best = cand
    return (best[2], best[3]) if best else None


_doctype_short = lru_cache(maxsize=1 << 15)(_doctype_of)


def clear_cache() -> None:
    """短い語の折り畳み・書類の種類の判定の覚えを捨てる（10 万件の最大メモリ。第 28 回）。"""
    _fold_short.cache_clear()
    _doctype_short.cache_clear()


_VARIANT_TEXT = {fold(v): v for vs in DOCTYPES.values() for v in vs}


def doctype_word(text: str) -> str | None:
    """タグに使う文書の種類の語：名前に書かれた具体的な表記（「経費精算書」「出張報告書」）があればそれ、
    無ければ正規の名前（「御見積書」→「見積書」）。"""
    hit = doctype_of(text)
    if hit is None:
        return None
    canon, v = hit
    raw = _VARIANT_TEXT.get(v, canon)
    if raw[0] in "御おご" or raw.isascii() or len(raw) <= len(canon) or not raw.endswith(canon[-1]):
        return canon
    return raw


def _ascii_word(k: str, a: int, b: int) -> bool:
    return (a == 0 or not k[a - 1].isascii() or not k[a - 1].isalnum()) and \
           (b >= len(k) or not k[b].isascii() or not k[b].isalnum())
