# Windows 向けの配布版（PyInstaller onedir）を作る。設計 19 章。
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
# できるもの：dist\Digger\Digger.exe（画面）と dist\Digger\digger-cli.exe（CLI）、dist\Digger-<版>.zip
# 前提：Python 3.11 以上（64bit）。WebView2 ランタイムは利用者の PC に要る（同梱しない）。
# 注意：このスクリプトは Windows で実行して確かめていない（CHANGELOG.md）。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$py = ".venv-build\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) { & py -3 -m venv .venv-build } else { & python -m venv .venv-build }
    if ($LASTEXITCODE -ne 0) { throw "venv を作れませんでした" }
}
& $py -m pip install --upgrade pip
& $py -m pip install -r requirements.txt "pyinstaller>=6.10,<7"
if ($LASTEXITCODE -ne 0) { throw "依存を入れられませんでした" }

# 試験を通してから固める（開発用の依存は別に入れる）
& $py -m pip install "pytest>=9.2"
& $py -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "試験が通りません。固めずに止めます" }

$version = (& $py -c "import digger; print(digger.__version__)").Trim()
Remove-Item -Recurse -Force build, dist\Digger -ErrorAction SilentlyContinue
& $py -m PyInstaller --noconfirm --clean scripts\digger.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller が失敗しました" }

Copy-Item README.md, CHANGELOG.md, THIRD_PARTY_LICENSES.md dist\Digger\

# 固めたものが動くか（CLI の version と、開発用 HTTP が無効なこと）
& dist\Digger\digger-cli.exe version
if ($LASTEXITCODE -ne 0) { throw "digger-cli.exe version が失敗しました" }
& dist\Digger\digger-cli.exe serve --port 0 2>$null
if ($LASTEXITCODE -eq 0) { throw "配布版で開発用 HTTP が起動してしまいます" }

$zip = "dist\Digger-$version.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path dist\Digger\* -DestinationPath $zip
Write-Host "できました：$zip"
