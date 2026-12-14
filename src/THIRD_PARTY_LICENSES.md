# 第三者のソフトウェアとライセンス

ソース ZIP とリポジトリには構築済みの画面を含めています。
JavaScript に組み込んだ依存関係の版とライセンス本文は
[画面のライセンス一覧](digger/web/THIRD_PARTY_LICENSES.md) に収録し、Vite でビルド時に更新します。
Python・Python パッケージ・日本語辞書本体はソース ZIP に含めず、起動時に利用環境で準備します。
インストールしたライブラリのライセンスは実行環境内の各パッケージに付属します。

## 実行形式にまとめる場合

Digger の配布版（PyInstaller で固めたもの）に入るもの、または実行に要るものの一覧。
版は動作を確かめた版（macOS の開発環境、2026-12）。Windows の版は配布版を作るときに `pip list` で確かめ直すこと。
各ライセンスの全文は、それぞれの配布物（`*.dist-info/` の LICENSE 等）に含まれる。配布版を作るときは
dist-info の LICENSE を同梱するか、この一覧に全文を足すこと（未実施。README「既知の制限」）。

## 実行に要るもの（requirements.txt）

| パッケージ | 版 | ライセンス | 用途 |
|---|---|---|---|
| pywebview | 6.2.1 | BSD-3-Clause | 画面（WebView2 / WebKit） |
| olefile | 0.47 | BSD-2-Clause | 旧 Office・msg・暗号化 OOXML の判定（CFB） |
| pypdf | 7.3.0 | BSD-3-Clause | PDF の本文 |
| xlrd | 2.0.2 | BSD-3-Clause | .xls の本文 |
| Send2Trash | 2.2.0 | BSD-3-Clause | ごみ箱へ送る（実行の段で使う） |
| SudachiPy | 0.7.0 | Apache-2.0 | 日本語の形態素解析（タグ・相手先の語の切り出し）。Windows x64 の wheel（abi3）あり。通信しない |
| sudachidict-core | 20261015 | Apache-2.0 | SudachiPy の辞書（約 190MB。配布版に同梱）。無ければ規則だけの切り出しに戻る |

## pywebview が連れてくるもの

| パッケージ | 版 | ライセンス | 備考 |
|---|---|---|---|
| bottle | 0.13.5 | MIT | |
| proxy_tools | 0.1.0 | MIT | |
| typing_extensions | 4.16.0 | PSF-2.0 | |
| pythonnet | （未確認） | MIT | Windows のみ。WebView2 を使う |
| clr_loader | （未確認） | MIT | Windows のみ |
| cffi | （未確認） | MIT | Windows のみ |
| pycparser | （未確認） | BSD-3-Clause | Windows のみ |
| pyobjc-core / pyobjc-framework-* | 13.1 | MIT | macOS のみ（配布対象外） |

## その他

| もの | ライセンス | 備考 |
|---|---|---|
| Python 3.11 | PSF License | 配布版に同梱 |
| SQLite | Public Domain | Python の sqlite3 に同梱 |
| PyInstaller ブートローダー | GPL-2.0 with bootloader exception | 固めた exe に入る。例外条項により配布物は GPL にならない |
| Microsoft Edge WebView2 Runtime | Microsoft のライセンス | 同梱しない。利用者の PC に入っているものを使う |

## 任意

| パッケージ | ライセンス | 備考 |
|---|---|---|
| charset-normalizer | MIT | 入っていれば文字コードの推定に使う。requirements.txt には入れていない |

## 開発だけで使うもの（配布版に入れない）

pytest（MIT）、mypy（MIT）、pyflakes（MIT）、PyInstaller（GPL-2.0 with bootloader exception）。
