@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
if defined PYTHON (
  "%PYTHON%" -I -X utf8 claude-prototype\scripts\start.py %*
) else (
  where py >nul 2>nul
  if errorlevel 1 (
    python -I -X utf8 claude-prototype\scripts\start.py %*
  ) else (
    py -3 -I -X utf8 claude-prototype\scripts\start.py %*
  )
)
set "RC=%ERRORLEVEL%"
popd
if not "%RC%"=="0" if "%~1"=="" (
  echo 起動できませんでした。Python 3.11 以上と、上のメッセージを確認してください。
  pause
)
exit /b %RC%
