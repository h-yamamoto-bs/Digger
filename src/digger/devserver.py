"""開発用 HTTP（設計 9.3）。`python -m digger serve --port N --token T` で明示的に起動したときだけ動く。

- 127.0.0.1 だけで待ち受ける。全 API にトークンが要る（ヘッダー `X-Digger-Token`、`Authorization: Bearer`、
  または URL の `?token=`）。トークンを指定しなければ起動時に作って表示する。
- `POST /api/<method>`、本文は params の JSON（空でよい）。戻り値は Api.call と同じ JSON。
- `GET /` と静的ファイルは digger/web/ から返す（無ければ案内の 1 枚）。画面は URL の `?token=` を読んで使う。
- 配布版（PyInstaller で固めたもの、sys.frozen）では起動しない（設計 9.3）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import shutil
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlparse

from . import logs, platform_fs
from .api import Api

WEB_DIR = Path(__file__).with_name("web")
MAX_BODY = 10 * 1024 * 1024
ALLOWED_ORIGIN_HOSTS = ("127.0.0.1", "localhost")


class DevServerDisabled(Exception):
    pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        # HTTPServer.server_bind は socket.getfqdn() で名前を逆引きし、環境によっては数十秒待つので使わない
        import socketserver
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def _fallback_page() -> bytes:
    return ("<!doctype html><meta charset='utf-8'><title>Digger 開発用 HTTP</title>"
            "<p>Digger の開発用 HTTP です。画面のビルド（digger/web/）はまだありません。</p>"
            "<p>API は <code>POST /api/&lt;メソッド名&gt;</code> で呼べます（docs/API.md）。</p>").encode("utf-8")


def make_handler(api: Api, token: str) -> type[BaseHTTPRequestHandler]:
    log = logs.get("devserver")

    class Handler(BaseHTTPRequestHandler):
        server_version = "DiggerDev"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002（基底クラスの引数名）
            log.info("%s %s", self.address_string(), format % args)

        def _cors(self) -> None:
            origin = self.headers.get("Origin")
            if origin:
                host = urlparse(origin).hostname
                if host in ALLOWED_ORIGIN_HOSTS:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Digger-Token, Authorization")
                    self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")

        def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _authorized(self) -> bool:
            given = self.headers.get("X-Digger-Token") or ""
            auth = self.headers.get("Authorization") or ""
            if not given and auth.lower().startswith("bearer "):
                given = auth[7:].strip()
            if not given:
                given = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
            return bool(given) and hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8"))

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send(204, b"")

        def _zip_download(self) -> None:
            """フォームから受け取るのは認証情報と実行番号だけ。生成した実体を照合してから分割して返す。"""
            from .execute import fsops
            try:
                size = int(self.headers.get("Content-Length", -1))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                    raise ValueError
                fields = parse_qs(self.rfile.read(size).decode("utf-8"), max_num_fields=3)
                if not hmac.compare_digest(fields["token"][0].encode(), token.encode()):
                    raise ValueError
                eid = int(fields["execution_id"][0])
                r = api.call("execution_detail", {"execution_id": eid})
                d = r["data"]
                if (d.get("mode") != "zip" or d["status"] != "done" or d["kind"] != "organize" or
                        not hmac.compare_digest(fields["execution_token"][0], d["execution_token"])):
                    raise ValueError
                path = d["dest_root"]
                facts = fsops.Facts(**d["summary"]["archive_facts"])
                if not facts.ident or not facts.sha256 or not fsops.same_facts(fsops.stat_or_none(path), facts):
                    raise ValueError
                with platform_fs.open_readonly(path, deny_write=True) as stream:
                    if not fsops.same_facts(os.fstat(stream.fileno()), facts):
                        raise ValueError
                    digest = hashlib.sha256()
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                    if (digest.hexdigest() != facts.sha256 or
                            not fsops.same_facts(os.fstat(stream.fileno()), facts)):
                        raise ValueError
                    stream.seek(0)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(facts.size))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Disposition", "attachment; filename=Digger.zip; filename*=UTF-8''" +
                                     quote(os.path.basename(path)))
                    self.end_headers()
                    try:
                        shutil.copyfileobj(stream, self.wfile, length=1024 * 1024)
                    except OSError:
                        self.close_connection = True
            except (ValueError, KeyError, TypeError, OSError, IndexError):
                self.close_connection = True
                self._send(403, "ZIP を確認できません。保存先でファイルを確認してください。".encode(), "text/plain; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/download/zip":
                self._zip_download()
                return
            if not path.startswith("/api/"):
                self._json(404, {"ok": False, "error": {"code": "not_found", "message": "ありません"}})
                return
            if not self._authorized():
                self._json(401, {"ok": False, "error": {"code": "unauthorized", "message": "トークンが違います"}})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._json(413, {"ok": False, "error": {"code": "bad_request", "message": "本文が大きすぎます"}})
                return
            raw = self.rfile.read(n) if n else b""
            try:
                params = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except (UnicodeDecodeError, ValueError):
                self._json(400, {"ok": False, "error": {"code": "bad_request", "message": "JSON として読めません"}})
                return
            method = path[len("/api/"):]
            res = api.call(method, params)
            self._json(200, res)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path.startswith("/api/"):
                self._json(405, {"ok": False, "error": {"code": "method_not_allowed",
                                                        "message": "API は POST で呼んでください"}})
                return
            rel = path.lstrip("/") or "index.html"
            target = (WEB_DIR / rel)
            if not platform_fs.is_inside(str(WEB_DIR), str(target)) or not target.is_file():
                if rel == "index.html":
                    self._send(200, _fallback_page(), "text/html; charset=utf-8")
                    return
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)

    return Handler


def serve(port: int = 0, token: str | None = None, api: Api | None = None,
          on_ready: Callable[[str, int, str], None] | None = None) -> None:
    """起動して止まるまで戻らない。port=0 なら空いている番号を使う。"""
    if getattr(sys, "frozen", False) or os.environ.get("DIGGER_DISABLE_DEVSERVER") == "1":
        raise DevServerDisabled("配布版では開発用 HTTP は使えません")
    token = token or secrets.token_urlsafe(24)
    api = api or Api(mode="dev")
    httpd = _Server(("127.0.0.1", port), make_handler(api, token))
    host, real_port = httpd.server_address[0], httpd.server_address[1]
    logs.get("devserver").info("開発用 HTTP を開始：http://%s:%s/", host, real_port)
    if on_ready:
        on_ready(str(host), int(real_port), token)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        api.close()
        logs.get("devserver").info("開発用 HTTP を終了")
