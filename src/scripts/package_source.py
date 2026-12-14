"""実行に必要なソース、構築済みの画面、利用手順とライセンスだけを ZIP にまとめる。"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import zipfile

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
FILES = (
    "requirements.txt", "scripts/start.py", "THIRD_PARTY_LICENSES.md", "docs/QUICKSTART.md",
    "digger/ledger/schema.sql", "digger/web/index.html", "digger/web/assets/digger.js",
    "digger/web/THIRD_PARTY_LICENSES.md", "ui/index.html", "ui/package.json", "ui/package-lock.json",
    "ui/tsconfig.json", "ui/vite.config.ts",
    "ui/scripts/icons.mjs", "ui/public/digger.svg", "ui/public/digger.ico", "ui/public/digger.png",
    "digger/web/digger.svg", "digger/web/digger.ico", "digger/web/digger.png",
)
PREVIEWS = (
    "home-start", "survey", "duplicates", "plan-start", "plan-default", "plan-light", "plan-dark", "plan-compact",
    "plan-100k", "reason-100k", "folder-checks", "plan-search", "branch-move", "approval",
    "folder-tree", "folder-selected", "folder-output", "group-versions", "group-ratio",
)
INTRO = """# Digger | フォルダ探索アプリ

業務フォルダをローカルで調べ、整理後の階層を確認し、選んだフォルダを ZIP・コピー・移動で出力できます。
「まとまり」で重複を削除するか、版違いをすべて出力するか最新版だけにするかを選べます。
同じ様式に別々の内容を記入した書類は一緒にまとめ、出力するファイルとしないファイルを件数と割合で表示します。

## 起動方法

ZIP 全体を展開してください。Python 3.11 以上のある PC で起動ファイルを開きます。

- Windows 11 では Digger.bat を開きます。WebView2 ランタイムが必要です。
- macOS では Digger.command を開きます。ターミナルで `sh Digger.command` でも起動できます。

初回は Python の実行用ライブラリと日本語辞書を取得します。生成 AI・モデルの学習・Node.js は不要です。
起動後は「フォルダを選択」で調査する場所を指定し、「開始」を押します。
「整理案」から Microsoft Copilot に渡す資料とプロンプトを書き出し、返答を検査して取り込むこともできます。
自動送信はありません。ファイル名や本文の頻出語などを共有してよいか、渡す前に確認してください。
詳しい手順は [使い方](src/docs/QUICKSTART.md) にあります。

## この ZIP に含まれるもの

実行用のソース、構築済みの画面、画面のソース、依存関係の定義と説明書を収録しています。
開発用のテスト、調査記録、辞書本体、仮想環境は含みません。
画面を自分で変更する場合だけ、src/ui で `npm ci` と `npm run build` を実行します。

Digger 本体のライセンスは未設定です。[第三者のソフトウェア](src/THIRD_PARTY_LICENSES.md) も参照してください。
"""


def sources() -> list[Path]:
    files = [ROOT / "Digger.command", ROOT / "Digger.bat"]
    files.extend(APP / name for name in FILES)
    files.extend(APP / "docs" / "preview" / (name + ".png") for name in PREVIEWS)
    for folder, suffixes in [(APP / "digger", {".py"}), (APP / "ui/src", {".ts", ".tsx", ".css"})]:
        files.extend(p for p in folder.rglob("*") if p.suffix in suffixes and not p.name.startswith("."))
    for path in files:
        if path.resolve() != path or not path.is_file() or (path.name != "__init__.py" and not path.stat().st_size):
            raise ValueError(f"不足またはリンクのファイルがあります。{path}")
    if b"__DIGGER_TEST_LIMITS__" in (APP / "digger/web/assets/digger.js").read_bytes():
        raise ValueError("画面が試験用です。ui で npm run build を実行してください。")
    return sorted(files)


def package(destination: Path) -> None:
    files = sources()
    destination.parent.mkdir(parents=True, exist_ok=True)
    # 完成・照合した ZIP だけを、既存ファイルを置き換えずに公開する。
    with TemporaryDirectory(dir=destination.parent) as tmp:
        out = Path(tmp) / "source.zip"
        with zipfile.ZipFile(out, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            z.writestr("Digger/README.md", INTRO)
            for path in files:
                info = zipfile.ZipInfo.from_file(path, "Digger/" + path.relative_to(ROOT).as_posix())
                info.create_system = 3
                info.external_attr = (0o100755 if path.name == "Digger.command" else 0o100644) << 16
                z.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(out) as z:
            if z.testzip() or len(set(z.namelist())) != len(files) + 1:
                raise ValueError("ZIP の検査に失敗しました")
        os.link(out, destination)
    print(f"{destination} ({len(files) + 1} files, {destination.stat().st_size:,} bytes)")
    print("SHA256", hashlib.sha256(destination.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/Digger-source.zip")
    args = parser.parse_args()
    try:
        package(args.output.absolute())
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
