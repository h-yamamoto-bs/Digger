# -*- mode: python ; coding: utf-8 -*-
# PyInstaller の onedir 版（設計 19 章）。scripts/build_windows.ps1 から使う。
#   pyinstaller --noconfirm --clean scripts/digger.spec
# できるもの：dist/Digger/Digger.exe（画面。コンソールなし）と dist/Digger/digger-cli.exe（CLI。コンソールあり）。
# 2 つは同じフォルダの同じライブラリを使う。
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT = Path(SPECPATH).resolve().parent  # noqa: F821（SPECPATH は PyInstaller が与える）
PKG = PROJECT / "digger"
sys.path.insert(0, str(PROJECT))  # collect_submodules が digger を import できるように

datas = [(str(PKG / "ledger" / "schema.sql"), "digger/ledger")]
web = PKG / "web"
for p in web.rglob("*"):
    if p.is_file() and p.name != ".gitkeep":
        datas.append((str(p), str(Path("digger/web") / p.parent.relative_to(web))))

# 日本語の形態素解析（SudachiPy と辞書）。設定（sudachi.json・char.def 等）と辞書（system.dic）はデータとして入れる。
# 入っていなければ入れない（判定は規則だけの切り出しに戻る）
for _pkg in ("sudachipy", "sudachidict_core"):
    try:
        datas += collect_data_files(_pkg)
    except Exception:  # noqa: BLE001
        pass

# analyze / plan / execute の拡張は importlib で読むので、明示して入れる
hiddenimports = collect_submodules("digger")
if "digger.analyze" not in hiddenimports:
    raise SystemExit("digger のモジュールを集められませんでした（collect_submodules）")
for _pkg in ("sudachipy", "sudachidict_core"):
    try:
        hiddenimports += collect_submodules(_pkg)
    except Exception:  # noqa: BLE001
        pass

common = dict(
    pathex=[str(PROJECT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "mypy", "pyflakes", "tests", "evalkit"],
    noarchive=False,
)

a_gui = Analysis([str(PROJECT / "scripts" / "digger_launcher.py")], **common)  # noqa: F821
a_cli = Analysis([str(PROJECT / "scripts" / "digger_launcher.py")], **common)  # noqa: F821

pyz_gui = PYZ(a_gui.pure)  # noqa: F821
pyz_cli = PYZ(a_cli.pure)  # noqa: F821

exe_gui = EXE(  # noqa: F821
    pyz_gui, a_gui.scripts, [],
    exclude_binaries=True, name="Digger", debug=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False,
)
exe_cli = EXE(  # noqa: F821
    pyz_cli, a_cli.scripts, [],
    exclude_binaries=True, name="digger-cli", debug=False, strip=False, upx=False,
    console=True,
)

coll = COLLECT(  # noqa: F821
    exe_gui, a_gui.binaries, a_gui.datas,
    exe_cli, a_cli.binaries, a_cli.datas,
    strip=False, upx=False, name="Digger",
)
