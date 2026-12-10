# Digger

Windows 11 向けのローカル業務フォルダ整理ツールです。調査、まとまりの確認、整理案、複製・移動と取り消しをひとつのアプリで行えます。分類は規則と統計に基づきます。開発中のソースコードです。

## Windows 11 で起動

Python 3.11 以上、Node.js 22.12 以上、Microsoft Edge WebView2 Runtime を用意し、コマンドプロンプトで実行します。

```bat
scripts\setup.bat
cd ui
npm ci
npm run build
cd ..
scripts\run.bat app
```

Digger のホームで調査対象フォルダを選択します。「実行」で事前確認すると、複製・移動の対象と整理先を確認できます。

このスナップショットにはアプリの起動に必要なソースが含まれています。通し試験と Windows 配布用パッケージのビルドには、公開範囲外の検証用ファイルが必要です。

## 保存場所

調査の記録は既定で Windows の `%LOCALAPPDATA%\Digger` に保存します。別の場所に保存する場合は、起動前に環境変数 `DIGGER_HOME` を設定してください。調査の記録には文書から読み取った本文の写しが含まれます。

[API](docs/API.md) · [Windows 検証項目](docs/WINDOWS_CHECKLIST.md) · [第三者ライセンス](THIRD_PARTY_LICENSES.md)

このリポジトリのコードのライセンスは未設定です。
