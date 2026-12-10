"""CLI：python -m digger <コマンド>

基盤のコマンド：scan / sessions / summary / export / delete / serve / app / version
拡張：digger.analyze.cli / digger.plan.cli / digger.execute.cli に `register(subparsers)` があれば呼ぶ。
登録したサブコマンドは `set_defaults(func=関数)` にし、関数は `func(args) -> int`（終了コード）にする。
"""
from __future__ import annotations

import argparse
import importlib
import multiprocessing
import sys
from typing import Callable

from . import __version__, logs
from .api import EXTENSION_PACKAGES, Api
from .cli_support import print_json, run_job
from .errors import ApiError
from .ledger import SCHEMA_VERSION


def _api() -> Api:
    return Api(mode="cli")


def cmd_scan(args: argparse.Namespace) -> int:
    api = _api()
    ctx = api.ctx
    try:
        if args.session:
            ctx.open(args.session)
        else:
            if not args.root:
                print("対象フォルダか --session を指定してください", file=sys.stderr)
                return 2
            ctx.create(args.root)
            for r in ctx.root_risks():
                print(f"注意：{r['message']}", file=sys.stderr)
        print(f"session: {ctx.session_id}", flush=True)
        params: dict = {"extract": not args.no_extract, "restart": args.restart}
        if args.workers:
            params["workers"] = args.workers
        run_job(ctx, "scan", params)
        from .inventory import summary
        print_json(summary(ctx.conn)["totals"])
        return 0
    finally:
        api.close()


def cmd_sessions(args: argparse.Namespace) -> int:
    api = _api()
    print_json(api.call("session_list")["data"])
    return 0


def _with_session(args: argparse.Namespace, fn: Callable[[Api], dict]) -> int:
    api = _api()
    try:
        res = api.call("session_open", {"id": args.session})
        if not res["ok"]:
            raise ApiError(res["error"]["code"], res["error"]["message"])
        out = fn(api)
        if not out["ok"]:
            raise ApiError(out["error"]["code"], out["error"]["message"])
        print_json(out["data"])
        return 0
    finally:
        api.close()


def cmd_summary(args: argparse.Namespace) -> int:
    return _with_session(args, lambda api: api.call("inventory_summary"))


def cmd_export(args: argparse.Namespace) -> int:
    return _with_session(args, lambda api: api.call(
        "export_inventory", {"path": args.out, "include_excerpt": bool(args.include_excerpt)}))


def cmd_delete(args: argparse.Namespace) -> int:
    api = _api()
    res = api.call("session_delete", {"id": args.session})
    if not res["ok"]:
        raise ApiError(res["error"]["code"], res["error"]["message"])
    print_json(res["data"])
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .devserver import DevServerDisabled, serve

    def ready(host: str, port: int, token: str) -> None:
        print(f"Digger 開発用 HTTP: http://{host}:{port}/?token={token}", flush=True)
        print(f"listening {host} {port} {token}", flush=True)

    try:
        serve(port=args.port, token=args.token, on_ready=ready)
    except DevServerDisabled as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def cmd_app(args: argparse.Namespace) -> int:
    from .app import main
    return main(debug=args.debug)


def cmd_version(args: argparse.Namespace) -> int:
    print_json({"digger": __version__, "ledger_schema_version": SCHEMA_VERSION})
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m digger", description="Digger：業務フォルダの調査と整理")
    sub = p.add_subparsers(dest="command", metavar="<コマンド>")

    s = sub.add_parser("scan", help="走査（列挙・完全重複・本文抽出）。--session で中断した走査の再開か再走査")
    s.add_argument("root", nargs="?", help="対象フォルダ（新しい調査を作る）")
    s.add_argument("--session", help="既存の調査 ID")
    s.add_argument("--workers", type=int, help="抽出のワーカー数")
    s.add_argument("--no-extract", action="store_true", help="本文抽出をしない")
    s.add_argument("--restart", action="store_true", help="中断中でも新しい世代で始め直す")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("sessions", help="調査の一覧")
    s.set_defaults(func=cmd_sessions)

    s = sub.add_parser("summary", help="棚卸しの集計（画面の inventory_summary と同じ）")
    s.add_argument("--session", required=True)
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("export", help="調査結果 JSON を書き出す")
    s.add_argument("--session", required=True)
    s.add_argument("--out", required=True, help="出力先のファイル（対象フォルダの外）")
    s.add_argument("--include-excerpt", action="store_true", help="本文の冒頭を含める（既定は含めない）")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("delete", help="調査（台帳）を削除する")
    s.add_argument("--session", required=True)
    s.set_defaults(func=cmd_delete)

    s = sub.add_parser("serve", help="開発用 HTTP（127.0.0.1 のみ。配布版では使えない）")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--token", help="省略すると作って表示する")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("app", help="画面を開く（pywebview）")
    s.add_argument("--debug", action="store_true")
    s.set_defaults(func=cmd_app)

    s = sub.add_parser("version", help="版を表示")
    s.set_defaults(func=cmd_version)

    for pkg in EXTENSION_PACKAGES:
        modname = f"digger.{pkg}.cli"
        try:
            mod = importlib.import_module(modname)
        except ModuleNotFoundError as exc:
            if exc.name in (modname, f"digger.{pkg}"):
                continue  # まだ無い（配布版でパッケージごと無い場合も）：黙って飛ばす
            logs.get("cli").exception("拡張 %s を読み込めません", modname)
            print(f"注意：{modname} を読み込めません（{exc}）", file=sys.stderr)
            continue
        register = getattr(mod, "register", None)
        if callable(register):
            register(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    logs.setup(console=True)
    logs.install_excepthooks()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return int(args.func(args) or 0)
    except ApiError as exc:
        print(f"エラー：{exc.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("中断しました。もう一度同じコマンドを実行すると続きから再開します", file=sys.stderr)
        return 130


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
