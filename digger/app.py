"""pywebview で画面を出す（設計 2 章・9.3）。画面は `window.pywebview.api.call(method, params)` だけを使う。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import __version__, logs, platform_fs
from .api import Api

WEB_DIR = Path(__file__).with_name("web")

FALLBACK_HTML = """<!doctype html><html lang="ja"><meta charset="utf-8"><title>Digger</title>
<body style="font-family: 'Yu Gothic UI', 'Segoe UI', sans-serif; margin: 2em">
<h1>Digger</h1><p>画面のファイル（digger/web/index.html）が見つかりません。</p>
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


def main(debug: bool = False) -> int:
    logs.setup()
    logs.install_excepthooks()
    log = logs.get("app")
    log.info("Digger %s を起動", __version__)
    if platform_fs.IS_WINDOWS and platform_fs.webview2_version() is None:
        log.error("WebView2 ランタイムが見つかりません")
        platform_fs.message_box("Digger", webview2_missing_message())
        return 2
    import webview

    api = Api(mode="app")
    index = WEB_DIR / "index.html"
    kwargs: dict[str, Any] = {"js_api": JsBridge(api), "width": 1440, "height": 900, "min_size": (1280, 720)}
    if index.is_file():
        kwargs["url"] = str(index)
    else:
        kwargs["html"] = FALLBACK_HTML
    window = webview.create_window(f"Digger {__version__}", **kwargs)
    api.window = window
    try:
        webview.start(debug=debug, private_mode=True)
    finally:
        api.close()
        log.info("Digger を終了")
    return 0
