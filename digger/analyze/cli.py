"""CLI：python -m digger analyze --session S / export-pred --session S --out P / groups --session S [--kind K]。

画面と同じジョブ・API を通す（評価と自動化用）。
"""
from __future__ import annotations

import argparse
from typing import Any

from ..cli_support import open_session, print_json, run_job
from ..errors import ApiError


def _call(ctx: Any, method: str, params: dict | None = None) -> Any:
    res = ctx.api.call(method, params or {})
    if not res["ok"]:
        raise ApiError(res["error"]["code"], res["error"]["message"])
    return res["data"]


def cmd_analyze(args: argparse.Namespace) -> int:
    ctx = open_session(args.session)
    try:
        print_json(run_job(ctx, "analyze", {}))
        return 0
    finally:
        ctx.close()


def cmd_export_pred(args: argparse.Namespace) -> int:
    ctx = open_session(args.session)
    try:
        if args.analyze or ctx.api.call("analysis_diff", {})["data"]["run_id"] is None:
            run_job(ctx, "analyze", {})
        print_json(_call(ctx, "export_pred", {"path": args.out}))
        return 0
    finally:
        ctx.close()


def cmd_groups(args: argparse.Namespace) -> int:
    ctx = open_session(args.session)
    try:
        if args.id is not None:
            print_json(_call(ctx, "group_detail", {"id": args.id, "limit": args.limit}))
        else:
            print_json(_call(ctx, "group_list", {"kind": args.kind, "limit": args.limit, "offset": args.offset}))
        return 0
    finally:
        ctx.close()


def register(sub: Any) -> None:
    s = sub.add_parser("analyze", help="まとまりの分析（台帳だけを読む。ルール・修正の変更後の再分析も同じ）")
    s.add_argument("--session", required=True)
    s.set_defaults(func=cmd_analyze)

    s = sub.add_parser("export-pred", help="評価用の予測 CSV を書き出す（未分析なら先に分析する）")
    s.add_argument("--session", required=True)
    s.add_argument("--out", required=True, help="出力先のファイル（対象フォルダの外）")
    s.add_argument("--analyze", action="store_true", help="書き出す前に必ず分析し直す")
    s.set_defaults(func=cmd_export_pred)

    s = sub.add_parser("groups", help="まとまりの一覧（--id で 1 群の詳細）")
    s.add_argument("--session", required=True)
    s.add_argument("--kind", choices=["dup", "series", "case", "template", "term"])
    s.add_argument("--id", type=int)
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--offset", type=int, default=0)
    s.set_defaults(func=cmd_groups)
