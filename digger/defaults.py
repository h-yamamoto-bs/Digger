"""既定値（設計 9.1「設定」）。設計書で数値を決めていない値も含めて、すべてここに置く。

- 後続の担当も、自分の既定値はここに足す（モジュールに直書きしない）。
- 調査ごとの上書きは台帳の `rules`：`rules.thresholds`（このファイルのキー → 値の JSON オブジェクト）と、
  9.2 の個別キー `folder_cap` `fiscal_year_start_month`。`effective(conn)` が重ねた結果を返す。
- 上書きの値は既定値と同じ型に直す。直せない値・知らないキーは無視して既定値を使う（`effective` の戻り値の
  `_ignored` に入る）。
- 外した設定（`RETIRED`）は書かれていても読み捨て、`_retired` に入れる（分析が警告を残す。保存は拒まない）。
"""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Any

DEFAULTS: dict[str, Any] = {
    # --- 台帳の確定（設計 2.2）----------------------------------------------------
    "commit_every_rows": 500,
    "commit_every_seconds": 2.0,
    # --- 走査と完全重複（設計 3.1・3.2）-------------------------------------------
    "partial_hash_bytes": 64 * 1024,          # 先頭と末尾それぞれ
    "hash_all_files": True,                   # 走査で全ファイルの中身の SHA-256 を取る（重なりの無いものも。10 万件で約 +15%。
                                              # ネットワークの置き場で遅いときは切る。切れば重なり候補だけ）
    "max_attempts": 3,                        # 失敗の打ち切り（ハッシュ・抽出とも）
    # --- 7 本文抽出 ----------------------------------------------------------
    "text_limit_chars": 20_000,
    "xlsx_rows_per_sheet": 300,               # xls も同じ値を使う
    "pdf_max_pages": 20,
    "pdf_image_only_max_chars": 20,           # 「文字数が 0 に近い」の目安（設計に数値なし。基盤で決めた）
    "mojibake_ratio": 0.05,
    "too_short_chars": 50,
    "extract_timeout_seconds": 30.0,
    "max_extract_bytes": 200 * 1024 * 1024,
    "extract_workers_max": 4,                 # min(この値, CPU 数 − 1)、最低 1
    "worker_recycle_after": 500,              # この件数を処理したワーカーは作り直す（基盤で決めた）
    # --- 名前の正規化（設計 4 章）--------------------------------------------------
    "identifier_body_head_chars": 2_000,
    # --- 版違い（設計 4.2）--------------------------------------------------------
    "series_same_name_min_similarity": 0.15,
    "series_generic_name_min_similarity": 0.5,
    "series_content_min_similarity": 0.85,
    "series_content_min_containment": 0.85,   # 判定の担当が足した：名前の違う組は、短い方の本文の 85% が
    "series_containment_min_similarity": 0.40,  # 他方に含まれ、かつ類似が 0.4 以上でも候補にする（版は追記で育つため）
    "series_same_name_group_min_similarity": 0.5,   # 設計 4.2：名前キーが一致し本文の共通がこれ以上ならまとまり
    "series_candidate_min_similarity": 0.5,          # 設計 4.2：名前の違う組の候補の下限（0.85 未満）
    "series_candidate_name_min_ratio": 0.7,          # 設計 4.2：同じ書式で時点だけ違う候補の、名前（数字を除く）の近さ
    # 名前の違いが版・回次・時点の短い表記だけの組（判定の担当が足した）：書式（項目名）が一致し、本文の共通がこれ以上ならまとまり
    "series_variant_form_min_jaccard": 0.8,
    "series_variant_form_min_similarity": 0.3,
    "template_min_labels_exact": 4,                  # 設計 4.2：項目名が 4 個以上で全部一致なら同一様式
    "template_slide_title_min_ratio": 0.7,           # 判定の担当が足した：発表資料のスライドの題の並びの一致の下限
    "template_fill_min_similarity": 0.5,             # 判定の担当が足した：空欄の様式と記入済み（名前に語が足された組）の本文の共通の下限
    "template_fill_same_name_min_similarity": 0.3,   # 名前が番号・相手先の追加だけで同じ組の本文の共通の下限
    "template_fill_same_name_min_slide_ratio": 0.5,  # 同じ組で、スライドの題の並びの一致の下限
    "series_same_name_template_min_jaccard": 0.7,   # 版違いの追補：同じ名前キーで骨組みがこれ以上一致すれば分けない
    "series_same_name_template_min_labels": 5,      # その判定に使う骨組みのラベル数の下限（判定の担当が決めた）
    # --- 同じ番号・名称（設計 4.2）------------------------------------------------------
    "case_identifier_max_file_ratio": 0.20,
    "case_listing_min_identifiers": 6,
    "case_merge_min_jaccard": 0.8,
    # --- 同一様式（設計 4.2）------------------------------------------------------
    "template_label_max_chars": 20,
    "template_long_line_chars": 40,
    "template_min_labels": 8,                 # 設計は 5。定型文の見出しだけを共有する文書（6 個前後）を除くため 8
    "template_min_jaccard": 0.7,
    # --- 類似と定型文（設計 4.1）--------------------------------------------------
    "shingle_chars": 5,
    "boilerplate_min_line_chars": 12,
    "boilerplate_min_files": 3,
    "boilerplate_min_file_ratio": 0.05,
    "similarity_min_shingles": 20,
    "sketch_k": 64,
    # --- 名前の頻出語（設計 4.2）--------------------------------------------------
    "term_min_files": 3,
    "term_max_file_ratio": 0.40,
    # --- 判定（設計 4 章。判定の担当が足したもの。設計に数値の無い細部） ------------------
    "series_pdf_pairs_with_sheet": True,      # 版違いの拡張子の系統：PDF を表（xlsx 等）とも組めるようにする
    "similarity_cache_files": 2048,           # shingle 集合を同時に持つファイル数の上限（メモリ。設計 4.5）
    "similarity_cache_shingles": 3_000_000,   # 同時に持つ shingle の総数の上限（1 個およそ 70 バイト。約 200MB）
    "sketch_max_posting": 300,                # スケッチの値がこれより多いファイルに出るなら候補作りに使わない
    "exclude_dev_files": True,                # 開発用（ソースコード・依存パッケージ・版管理など）を判定の対象から外す
    "project_candidates": True,               # 番号の無い資料を、同じ案件への所属の候補（project の低い score）にする（affinity.py）
    # 分野（function）・主題（subject）の決め方（orgtopics.py。review/progress_analyze.md の「設定」）
    "topic_method": "org",                    # org＝その組織のフォルダと中身から／dictionary＝語の辞書（subject.py）だけ
    "topic_top_split": "dept",                # dept＝最上位は元の部署・業務のフォルダから学ぶ／content＝フォルダを使わず中身のまとまりで
    "topic_move_misc_files": True,            # 部署の「資料」「メモ」など雑多な場所の、他部署の内容の文書を中身で動かすか
    "topic_subject_size": 5.0,                # 主題の大きさの目標（件。小さいほど細かく分ける）
    "topic_weak_fit_review": True,           # 受け皿の型（主題の他の構成員と近くなく、主題名がファイルを言い表さない）の主題の点を 0.45 に下げる
    "ask_questions": False,                   # 利用者への質問（analyze/ask.py）の候補を作り、答えを分野・主題・自分の組織に当てる
    "topic_fallback_dictionary": False,       # 割り当ての無いファイルに辞書の分野・主題を付けるか
    "pair_bucket_max": 80,                    # 同じ鍵（名前・フォルダ・項目名）の組を全部作る件数の上限。超えたら細分し、
    "pair_window": 10,                        # それでも多い部分は並べて前後この件数との組だけにする（10 万件で二乗にしない）
    # --- 再分析（設計 4.5）--------------------------------------------------------
    "analysis_diff_max_examples": 50,
    # --- 10 整理案 ------------------------------------------------------------
    "folder_cap": 50,                         # 設計 6.2。設計 9.1 の rules.folder_cap でも上書きできる
    "fiscal_year_start_month": 4,             # 設計 9.1
    "plan_first_level_min_folders": 2,
    "plan_first_level_max_folders": 30,
    "plan_max_levels": 4,
    "plan_max_alternatives": 2,
    "plan_first_level_min_coverage": 0.5,     # 軸の並びの古い形（設計 6.1）：単独の軸（案件・系列・様式）を第 1 階層の候補にする被覆率の下限
    "folder_name_max_chars": 60,
    # 以下は整理の担当が決めた値（設計に数値なし）
    "plan_max_levels_user": 6,                # 利用者が手で足せる階層の上限
    # フォルダごとに組み立てる整理案（compose、第 2 期）
    "compose_min_folder": 3,                  # これより少ないフォルダは作らず親に置く（案件・相手先は例外）
    "compose_min_subject_folder": 2,          # 判定の担当が付けた主題のフォルダは、この件数から作る（compose_min_folder 以下）
    "compose_max_top": 15,                    # 最上位のフォルダの数の上限（超えた小さい業務は「その他の業務」へ）
    "compose_split_at": 15,                   # 直下のファイルがこれを超えるフォルダだけ、版違い・共通の語・文書の種類で割る
    "compose_system": "leave",                # 開発・システム用のファイル：leave＝元の場所に残す／separate＝別の最上位へ（元の構成のまま）
    "compose_personal": "separate",           # 個人のフォルダの資料（業務と分からないもの）：separate＝別の最上位／leave＝元の場所に残す
    "plan_kit_example_files": 3,              # 命名キットに載せる代表ファイルの数（設計 6.3）
    "file_name_max_chars": 200,               # 整理先のファイル名の上限（NTFS は 255。余裕を見る）
    # --- 11 実行（整理の担当が決めた値） ----------------------------------------
    "long_path_warn_chars": 240,              # 設計 7.2：これを超える絶対パスは警告（実行は \\?\ で行う）
    "exec_commit_every_ops": 50,              # 操作ログの「doing」をまとめて確定する件数
    "exec_commit_every_seconds": 1.0,
    "exec_copy_chunk_bytes": 1024 * 1024,
    "exec_mtime_tolerance_ns": 2_000_000_000, # 続きの実行で「Digger の複製か」を見るときの更新時刻の許容差（FAT は 2 秒）
    "exec_preview_examples": 20,              # 事前確認で返す除外の例の数
    # --- 12 出力 --------------------------------------------------------------
    "export_excerpt_chars": 200,
    # --- 19 ログ --------------------------------------------------------------
    "log_backup_days": 14,
}

# rules の個別キー（設計 9.1）で上書きできるもの
TOP_LEVEL_RULE_KEYS = ("folder_cap", "fiscal_year_start_month")


def default_workers() -> int:
    return max(1, min(int(DEFAULTS["extract_workers_max"]), (os.cpu_count() or 2) - 1))


def _coerce(default: Any, value: Any) -> Any:
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        raise ValueError
    if isinstance(default, int):
        if isinstance(value, bool):
            raise ValueError
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        return int(value)
    if isinstance(default, float):
        if isinstance(value, bool):
            raise ValueError
        return float(value)
    if isinstance(default, str):
        return str(value)
    raise ValueError


# 外した設定 → 理由。書かれていても読み捨てる（前の版で保存した rules を拒まないため）
RETIRED = {
    "pair_model": "学習済みの組の判定は外した（第 21 回。リリースは学習済みモデルを使わない）。規則だけで判定する",
}


def merge(overrides: dict[str, Any]) -> dict[str, Any]:
    """既定値に上書きを重ねる。知らないキーと型の合わない値は `_ignored` に、外した設定は `_retired` に入れて使わない。"""
    out = dict(DEFAULTS)
    ignored: list[str] = []
    retired: list[str] = []
    for k, v in (overrides or {}).items():
        if k in RETIRED:
            retired.append(k)
            continue
        if k not in DEFAULTS:
            ignored.append(k)
            continue
        try:
            out[k] = _coerce(DEFAULTS[k], v)
        except (TypeError, ValueError):
            ignored.append(k)
    out["_ignored"] = ignored
    out["_retired"] = retired
    return out


def effective(conn: sqlite3.Connection) -> dict[str, Any]:
    """台帳の rules を重ねた値。"""
    overrides: dict[str, Any] = {}
    try:
        rows = dict(conn.execute("SELECT key, value_json FROM rules").fetchall())
    except sqlite3.Error:
        rows = {}
    try:
        th = json.loads(rows.get("thresholds") or "{}")
        if isinstance(th, dict):
            overrides.update(th)
    except ValueError:
        pass
    for k in TOP_LEVEL_RULE_KEYS:
        if k in rows:
            try:
                overrides[k] = json.loads(rows[k])
            except ValueError:
                overrides[k] = rows[k]
    return merge(overrides)
