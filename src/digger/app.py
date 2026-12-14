"""pywebview で画面を出す（設計 2 章・9.3）。画面は `window.pywebview.api.call(method, params)` だけを使う。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import __version__, logs, platform_fs
from .api import Api

WEB_DIR = Path(__file__).with_name("web")
APP_TITLE = "Digger | フォルダ探索アプリ"

FALLBACK_HTML = f"""<!doctype html><html lang="ja"><meta charset="utf-8"><title>{APP_TITLE}</title>
<body style="font-family: 'Yu Gothic UI', 'Segoe UI', sans-serif; margin: 2em">
<h1>{APP_TITLE}</h1><p>画面のファイル（digger/web/index.html）が見つかりません。</p>
<p>開発中の場合は画面をビルドしてから起動してください。配布版でこの表示が出た場合は、
インストールし直してください。</p></body></html>"""


class JsBridge:
    """pywebview に渡す橋。公開するのは call だけ（pywebview は公開属性をたどるので、他は _ 付きにする）。"""

    def __init__(self, api: Api):
        self._api = api

    def call(self, method: str, params: Any = None) -> dict:
        return self._api.call(method, params)


def webview2_missing_message() -> str:
    return ("この PC には Microsoft Edge WebView2 ランタイムが入っていないため、Digger の画面を表示できません。\n"
            f"社内の手順に沿って WebView2 ランタイムを入れてから起動してください。\n（配布元：{platform_fs.WEBVIEW2_DOWNLOAD_URL}）")


def set_taskbar_identity() -> bool:
    """ソースからの起動でも Windows が別の Python アプリと同じボタンにまとめないようにする。"""
    import ctypes

    shell = getattr(ctypes, "WinDLL", None)
    if shell is None:
        return False
    try:
        set_id = shell("shell32").SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [ctypes.c_wchar_p]
        set_id.restype = ctypes.c_long
        return set_id("Digger.FolderExplorer") == 0
    except (AttributeError, OSError):
        return False


def main(debug: bool = False) -> int:
    logs.setup()
    logs.install_excepthooks()
    log = logs.get("app")
    log.info("Digger %s を起動", __version__)
    if platform_fs.IS_WINDOWS and not set_taskbar_identity():
        log.warning("タスクバーにアプリの識別子を設定できませんでした")
    if platform_fs.IS_WINDOWS and platform_fs.webview2_version() is None:
        log.error("WebView2 ランタイムが見つかりません")
        platform_fs.message_box(APP_TITLE, webview2_missing_message())
        return 2
    import webview

    api = Api(mode="app")
    index = WEB_DIR / "index.html"
    # WinForms は最小サイズにも DPI 倍率を掛ける。初回はタスクバーを残し、
    # OS の作業領域で開く。復元後はノート PC や分割表示でも縮められる。
    kwargs: dict[str, Any] = {"js_api": JsBridge(api), "min_size": (800, 440)}
    if platform_fs.IS_WINDOWS:
        kwargs.update(width=1060, height=600, maximized=True)
    else:
        kwargs.update(width=1440, height=900)
    if index.is_file():
        kwargs["url"] = str(index)
    else:
        kwargs["html"] = FALLBACK_HTML
    window = webview.create_window(APP_TITLE, **kwargs)
    api.window = window
    icon = WEB_DIR / ("digger.ico" if platform_fs.IS_WINDOWS else "digger.png")
    try:
        webview.start(debug=debug, private_mode=True, icon=str(icon) if icon.is_file() else None)
    finally:
        api.close()
        log.info("Digger を終了")
    return 0
