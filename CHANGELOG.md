# 変更履歴

## 未公開（0.1.0 の後）

### 直したこと
- PDF の日本語の本文が化けていた：Shift_JIS 系・EUC 系などの定義済み CMap（/90msp-RKSJ-H、/EUC-H、/Ext-RKSJ-H、
  /Add-RKSJ-H、/90pv-RKSJ-H、JIS の /H・/V など。縦書きの -V も）を使う PDF を、pypdf が UTF-16BE として読んでいた。
  CMap の名前から cp932・euc_jp などへ対応づけて読む。
- 文字に戻せない PDF（対応表に無い CMap、ToUnicode の無い Identity-H/V）の本文が、印の無いまま判定に使われていた。
  そうした文字が本文の 2 割を超えるものに `mojibake` の印を付け、本文の判定から外す（理由のフォント名は
  `meta.undecodable_fonts`）。
- pypdf などの注意（「Advanced encoding … not implemented yet」など）が窓の実行時に端末へ流れていた。
  端末には出さず、抽出の結果の `meta.lib_messages` に数え、走査の終わりにログへ種類ごとの件数で残す（本文は書かない）。

### 変えたこと
- 抽出器の版を種類ごとに持つ（`dispatcher.extractor_version(ext)`）。PDF は 5（ほかは 4 のまま）。既存の調査は
  再走査で PDF だけを読み直す。

## 0.1.0（2026-12-07、試作）

基盤（設計書 4〜7・12・13・19 章）の最初の版。

- 台帳（SQLite、WAL、まとめて確定、upsert）。台帳の版は 1。古い版は複製してから移行し、新しすぎる版は開かない。
- 置き場所（`DIGGER_HOME`）、調査の作成・一覧・再開・削除、同じ調査の二重起動を防ぐロック。
- 走査（6 章）：列挙、ノイズの印、除外フォルダ、3 段の完全重複（大きさ → 先頭と末尾の部分ハッシュ → SHA-256）、
  dup 群の登録。中断しても続きから再開できる。
- 本文抽出（7 章）：docx / xlsx / pptx / doc / xls / ppt / rtf / pdf / msg / eml / txt・csv・html など / zip（一覧）。
  別プロセスのワーカーで動かし、時間切れ・落ちたワーカーは作り直す。暗号化と破損を見分ける。
- ジョブ（進捗・中止）、画面向け API（アプリ・調査・ジョブ・棚卸し・調査結果 JSON）、拡張点
  （`digger.<analyze|plan|execute>.api` / `.cli`）。
- 開発用 HTTP（明示して起動したときだけ。配布版では起動しない）、pywebview の窓、CLI。
- ログ（`DIGGER_HOME/logs/`、日ごとに回転、14 日分）、API の境界での例外の扱い。
- 配布版の作り方（`scripts/build_windows.ps1`、`scripts/digger.spec`）。

**Windows での確認はしていない。** 試験と計測は macOS（Python 3.11.2）だけで行った。
`scripts/build_windows.ps1` は実行していない（Windows の配布版は作っていない）。
`scripts/digger.spec` は macOS の PyInstaller で固めて CLI が動くことだけを確かめた。
