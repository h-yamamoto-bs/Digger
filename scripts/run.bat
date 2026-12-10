@echo off
chcp 65001 >nul
rem python -m digger を .venv で動かす。引数はそのまま渡す（既定は app）。
setlocal
cd /d "%~dp0.."
if not exist .venv\Scripts\python.exe (echo 先に scripts\setup.bat を実行してください & exit /b 1)
if "%~1"=="" (.venv\Scripts\python.exe -m digger app) else (.venv\Scripts\python.exe -m digger %*)
