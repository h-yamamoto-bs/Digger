"""個人の置き場の判定（分析・整理案・実行の前の確認で共通。Codex 第 26 回 高2）。

「個人」「個人用」「私用」などの個人用のフォルダ、個人の同期フォルダ（「OneDrive」「OneDrive - 〈組織名〉」）、
端末のデスクトップを、個人の置き場とみなす。名前は NFKC（全角・半角カナをそろえる）＋小文字で比べる。
ここは語の一覧と比べ方だけを持つ。どの資料を個人の資料とするか（分析の性質・整理案の置き方・確認の対象）は使う側が決める。
"""
from __future__ import annotations

import os
import re
import unicodedata

# 個人用のフォルダの名前（完全一致）
PRIVATE_WORDS = frozenset({"個人", "個人用", "個人フォルダ", "個人フォルダー", "私用", "private", "personal",
                           "プライベート", "自分用"})
# 「OneDrive」と「OneDrive - 〈組織名〉」。区切り（-・－・–・—・‐）の違いもそろえる（「OneDriveの使い方」は当てない）
_SYNC = re.compile(r"^onedrive(\s*[-－–—‐―]\s*.*)?$")
_DESKTOP = frozenset({"デスクトップ", "desktop"})
# 利用者ごとのフォルダの親（「Users/〈人〉」）。対象のフォルダの中にあるときだけ見る（対象の上には必ずあるので見ない）
HOME_WORDS = frozenset({"users", "user", "ユーザー", "home"})
# 置き場の中の、持ち主の名前にしないフォルダ名（OS・クラウドの既定の名前、一時・作業用、置き場の名前）
_NOT_OWNER = re.compile(
    r"^(デスクトップ|desktop|ドキュメント|documents?|my documents|書類|ダウンロード|downloads?|ピクチャ|pictures?|"
    r"画像|ビデオ|videos?|ミュージック|music|onedrive.*|dropbox|google\s*drive|マイドライブ|my\s*drive|"
    r"icloud(\s*drive)?|box|新しいフォルダー?(\s*\(\d+\))?|new folder(\s*\(\d+\))?|新規フォルダー?.*|"
    r"一時|tmp|temp|作業用|作業中|ゴミ|ごみ|trash|共有|shared?)$")


def fold(name: str) -> str:
    return unicodedata.normalize("NFKC", name or "").strip().casefold()


def is_private_dir(name: str) -> bool:
    """「個人」「個人用」「私用」などの個人用のフォルダ名か。"""
    return fold(name) in PRIVATE_WORDS


def is_sync_dir(name: str) -> bool:
    """個人の OneDrive（「OneDrive」「OneDrive - 〈組織名〉」など）か。"""
    return _SYNC.match(fold(name)) is not None


def is_personal_dir(name: str, home: bool = False) -> bool:
    """個人の置き場のフォルダ名か（個人用のフォルダ・個人の OneDrive・デスクトップ）。home=True なら「Users」なども。"""
    t = fold(name)
    return t in PRIVATE_WORDS or t in _DESKTOP or _SYNC.match(t) is not None or (home and t in HOME_WORDS)


def place_at(parts: list[str], home: bool = False) -> int | None:
    """フォルダ名の並びのうち、最初の個人の置き場の位置。無ければ None。"""
    for i, d in enumerate(parts):
        if is_personal_dir(d, home):
            return i
    return None


def owner_at(parts: list[str], i: int) -> str | None:
    """parts[i] が個人の置き場のとき、その持ち主の名前（直下のフォルダ名）。OneDrive の中は決めない。"""
    if is_sync_dir(parts[i]) or i + 1 >= len(parts):
        return None
    return owner_name(parts[i + 1])


def place_name(name: str) -> str:
    """置き場の見出し（表示用）：NFKC にした名前。OneDrive は組織名を出さずに「OneDrive」。"""
    if is_sync_dir(name):
        return "OneDrive"
    return unicodedata.normalize("NFKC", name or "").strip()


def owner_name(name: str) -> str | None:
    """置き場の直下のフォルダ名を持ち主の名前にしてよいなら、その名前（NFKC）。既定の名前・置き場の名前なら None。"""
    t = unicodedata.normalize("NFKC", name or "").strip()
    if not t or _NOT_OWNER.match(t.casefold()) or is_personal_dir(t):
        return None
    return t


# 個人の置き場として見る、OS の既定の「書類」の名前（前の版から確認で個人のフォルダとして見ていたもの）。
# 分析・整理案の分類（is_personal_dir）には入れず、確認の判定と調査の対象の上の判定だけで使う（Codex 第 27 回 高2）
DOC_PLACES = frozenset({"my documents", "マイドキュメント"})
# 調査の対象の上にある、OS のフォルダ（絶対パスの先頭からの並び）。ここに当たる名前は個人の置き場と見ない。
# macOS の「/private」（/private/tmp・/private/var/… の一時フォルダもこの下）
_OS_ROOTS = (("private",),)
_WIN_PATH = re.compile(r"^([A-Za-z]:[\\/]|\\\\)")


def is_personal_place(name: str, home: bool = False) -> bool:
    """確認の判定で個人の置き場と見るフォルダ名か（is_personal_dir に「My Documents」などを足したもの）。"""
    return is_personal_dir(name, home) or fold(name) in DOC_PLACES


def _abs_parts(root: str) -> list[str]:
    """絶対パスをフォルダ名の並びにする。Windows の形（「C:\\…」「\\\\server\\…」）はどの OS でもそのまま分ける。"""
    if _WIN_PATH.match(root):
        return [p for p in root.replace("\\", "/").split("/") if p]
    return [p for p in os.path.abspath(root).replace("\\", "/").split("/") if p]


def root_prefix(root: str | None) -> list[str]:
    """調査の対象のフォルダ（絶対パス）そのものか、その上が個人の置き場なら、その置き場から対象までのフォルダ名の並び
    （「…/個人/ikeda/仕事」なら ["個人", "ikeda", "仕事"]、「…/Desktop」なら ["Desktop"]、「…/private/作業束」なら
    ["private", "作業束"]）。違えば空。「Users」「home」は上に必ずあるので見ない。OS のフォルダ（macOS の「/private」と、
    その下の /private/tmp・/private/var）は、絶対パスの先頭の位置で見分けて当てない（Codex 第 27 回 高2）。
    資料の相対パスの前に付けて判定する。"""
    if not root:
        return []
    parts = _abs_parts(root)
    skip = 0
    if not _WIN_PATH.match(root):
        for r in _OS_ROOTS:
            if len(parts) > len(r) and tuple(fold(p) for p in parts[:len(r)]) == r:
                skip = len(r)
                break
    for i in range(len(parts) - 1, skip - 1, -1):
        if is_personal_place(parts[i]):
            return parts[i:]
    return []


def dirs_of(rel_path: str, prefix: list[str] | None = None) -> list[str]:
    """判定に使うフォルダ名の並び：調査の対象そのものが個人の置き場なら、その置き場からの並び（prefix）を前に付ける。"""
    return list(prefix or []) + (rel_path or "").split("/")[:-1]


def place_index(parts: list[str]) -> int | None:
    """確認の判定で使う個人の置き場の位置（is_personal_place、対象の中の「Users」も）。無ければ None。"""
    for i, d in enumerate(parts):
        if is_personal_place(d, home=True):
            return i
    return None


def path_owner(rel_path: str, prefix: list[str] | None = None) -> str | None:
    """道筋から決める持ち主：個人の置き場の直下のフォルダ名（「Users/〈人〉」も）。OneDrive の中・既定の名前は None。"""
    parts = dirs_of(rel_path, prefix)
    i = place_index(parts)
    if i is None:
        return None
    if fold(parts[i]) in HOME_WORDS:
        return owner_name(parts[i + 1]) if i + 1 < len(parts) else None
    return owner_at(parts, i)


class Origin:
    """資料が個人由来か（Codex 第 27 回 中3）。分析・整理案・実行の前の確認で同じ集合にするための共通の判定。

    - personal：個人由来か。
    - source：根拠。"facet"（分析の性質 personal=private）、"path"（道筋の中の個人の置き場）、
      "root"（調査の対象そのものか、その上が個人の置き場）。個人由来でなければ None。
    - place：置き場の見出し（表示用。OneDrive は組織名を出さない）。道筋で分からなければ None。
    - place_path：対象（root_prefix を含む）から置き場までの道筋（元の表記、「/」区切り）。別の置き場を見分ける鍵に使う。
    - owner：持ち主の名前（分析の性質 owner を渡せばそれ、無ければ道筋から）。分からなければ None。
    """
    __slots__ = ("personal", "source", "place", "place_path", "owner")

    def __init__(self, personal: bool, source: str | None, place: str | None, place_path: str | None,
                 owner: str | None) -> None:
        self.personal, self.source, self.place, self.place_path, self.owner = \
            personal, source, place, place_path, owner

    def __repr__(self) -> str:
        return (f"Origin(personal={self.personal}, source={self.source!r}, place={self.place!r}, "
                f"place_path={self.place_path!r}, owner={self.owner!r})")


def origin(rel_path: str, prefix: list[str] | None = None, private_facet: bool = False,
           owner_facet: str | None = None) -> Origin:
    """資料（調査の対象からの相対パス）が個人由来か、その置き場と持ち主。

    呼び方（整理案・分析から）：
        prefix = personal.root_prefix(調査の対象の絶対パス)      # 調査ごとに 1 回
        o = personal.origin(rel_path, prefix, private_facet=分析の personal=private があるか,
                            owner_facet=分析の owner の値か None)
        o.personal → 個人由来（実行の前の確認で「個人の資料」に入るものと同じ集合）
    確認（digger/api.py の sensitive_files）も同じ関数で決める。分析の性質が無い台帳でも道筋だけで決まる。"""
    parts = dirs_of(rel_path, prefix)
    i = place_index(parts)
    own_i = place_index(dirs_of(rel_path))
    if private_facet:
        src = "facet"
    elif own_i is not None:
        src = "path"
    elif prefix:
        src = "root"
    else:
        src = None
    place = place_name(parts[i]) if i is not None else None
    ppath = "/".join(parts[:i + 1]) if i is not None else None
    if owner_facet:
        own = unicodedata.normalize("NFKC", owner_facet).strip() or None
    else:
        own = path_owner(rel_path, prefix)
    return Origin(src is not None, src, place, ppath, own)


def is_personal_file(rel_path: str, prefix: list[str] | None = None, private_facet: bool = False) -> bool:
    """資料が個人由来か（origin(...).personal と同じ）。"""
    return origin(rel_path, prefix, private_facet).personal


def owner_key(rel_path: str, owner: str | None, prefix: list[str] | None = None) -> str:
    """持ち主ごとにまとめる鍵（表示名と別）。置き場の道筋を含める（Codex 第 27 回 中4：別の置き場の同じ見出し、
    別の部門の同じ名前の人を同じ鍵にしない）。持ち主が分かれば「owner:〈持ち主のフォルダの上の道筋〉::〈名前〉」、
    分からなければ「place:〈置き場までの道筋〉」。

    道筋は走査で読んだフォルダ名をそのまま使う（Codex 第 28 回 中6：大小文字を区別する媒体の「TeamA」と「teama」は
    別のフォルダなので、折り畳んで同じ鍵にしない。区別しない媒体では、同じフォルダの名前はいつも同じ表記で読まれる）。
    持ち主のフォルダは、個人の置き場より下で名前が同じものを使う（置き場より上の同じ名前の祖先を基点にしない）。
    下に無ければ（分析の性質の名前がフォルダ名に無い）置き場までの道筋を基点にする。"""
    parts = dirs_of(rel_path, prefix)
    i = place_index(parts)
    if owner:
        want = unicodedata.normalize("NFKC", owner).strip()
        start = i + 1 if i is not None else 0
        j = next((k for k in range(start, len(parts)) if unicodedata.normalize("NFKC", parts[k]).strip() == want),
                 None)
        if j is not None:
            return "owner:" + "/".join(parts[:j]) + "::" + parts[j]
        base = parts[:i + 1] if i is not None else []
        return "owner:" + "/".join(base) + "::" + want
    return "place:" + ("/".join(parts[:i + 1]) if i is not None else "")


# 分析が facet owner（個人の置き場の持ち主）を付ける版。分析が終わると meta の owner_facet_version に書く。
# これがある台帳では、分析が個人の置き場と見て owner を付けなかった資料を「持ち主不明」とし、道筋からは推さない
OWNER_FACET_VERSION = 26

# 「見られる人が限られていそうな資料・個人の置き場の資料」の判定の決まりの版。事前確認の結果（options_json.sensitive_check
# の rules_version）に書き、版が違う未開始の予定は事前確認をやり直させる（前の版で「該当なし」だったものを今の決まりで
# 見直すため。Codex 第 27 回 高1）。判定の決まり（語・置き場・写しの広げ方）を変えたら上げる
SENSITIVE_RULES_VERSION = 28
