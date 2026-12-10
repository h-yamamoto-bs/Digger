@echo off
chcp 65001 >nul
rem 開発用の環境を作る（Windows）。このファイルのある場所から見た claude-prototype に .venv を作る。
setlocal
cd /d "%~dp0.."
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || (echo Python 3.11 以上が要ります & exit /b 1)
if not exist .venv\Scripts\python.exe %PY% -m venv .venv || exit /b 1
.venv\Scripts\python.exe -m pip install --upgrade pip || exit /b 1
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt || exit /b 1
echo できました。起動：scripts\run.bat app
