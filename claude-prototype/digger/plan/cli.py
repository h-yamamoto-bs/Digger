"""CLI：python -m digger plan <操作> --session S ...（画面と同じ API を通す。テストと自動化用）"""
from __future__ import annotations

import argparse
import json
from typing import Any

from ..api import Api
from ..cli_support import print_json, run_job
from ..errors import ApiError
from .ai_contract import MAX_BYTES


def call(api: Api, method: str, params: dict | None = None) -> Any:
    res = api.call(method, params or {})
    if not res["ok"]:
        raise ApiError(res["error"]["code"], res["error"]["message"])
    return res["data"]


def call_or_job(api: Api, method: str, params: dict) -> Any:
    """API を呼び、大きな調査で use_job が返ったら、同じ名前のジョブをこのスレッドでそのまま動かす
    （CLI にはほかに待つ利用者がいない。進み具合は標準エラーに出る）。結果の形は API と同じ。"""
    res = api.call(method, params)
    if res["ok"]:
        return res["data"]
    if res["error"]["code"] != "use_job":
        raise ApiError(res["error"]["code"], res["error"]["message"])
    with api.ctx.lock:
        return run_job(api.ctx, method, params)


def with_session(args: argparse.Namespace) -> Api:
    api = Api(mode="cli")
    call(api, "session_open", {"id": args.session})
    return api


def _run(args: argparse.Namespace) -> int:
    api = with_session(args)
    try:
        out = args.handler(api, args)
        print_json(out)
        return 1 if args.plan_command == "ai-import" and not out["valid"] else 0
    finally:
        api.close()


def _payload(s: str | None) -> dict:
    if not s:
        return {}
    try:
        v = json.loads(s)
    except ValueError as exc:
        raise ApiError("bad_params", f"--payload は JSON で指定してください（{exc}）")
    if not isinstance(v, dict):
        raise ApiError("bad_params", "--payload は JSON のオブジェクトで指定してください")
    return v


def _approve(api: Api, args: argparse.Namespace) -> Any:
    if args.level is not None:
        return call(api, "plan_approve_level", {"plan_id": args.plan, "level": args.level})
    detail = call(api, "plan_detail", {"plan_id": args.plan})
    out = []
    for lv in range(1, int(detail.get("review_levels") or len(detail["levels"])) + 1):
        st = call(api, "plan_level", {"plan_id": args.plan, "level": lv, "limit": 1})["state"]
        if st["counts"]["pending"]:
            out.append(call(api, "plan_approve_level", {"plan_id": args.plan, "level": lv}))
    return {"levels": out, "plan": call(api, "plan_detail", {"plan_id": args.plan})["status"]}


def _naming_import(api: Api, args: argparse.Namespace) -> Any:
    with open(args.tsv, encoding="utf-8-sig") as fp:
        text = fp.read()
    return call(api, "naming_import", {"target": args.target, "plan_id": args.plan, "tsv_text": text})


def _ai_import(api: Api, args: argparse.Namespace) -> Any:
    try:
        with open(args.json, "rb") as fp:
            raw = fp.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ApiError("bad_params", "返答の JSON は 4 MiB 以内にしてください。")
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ApiError("bad_params", f"UTF-8 の JSON ファイルを読めませんでした（{exc}）。") from exc
    return run_job(api.ctx, "plan_ai_import", {"dir": args.dir, "json_text": text})


def register(sub: Any) -> None:
    p = sub.add_parser("plan", help="整理案（第 2 段階）。対象フォルダには書かない")
    ps = p.add_subparsers(dest="plan_command", metavar="<操作>")

    def add(name: str, help: str, handler: Any) -> argparse.ArgumentParser:
        s = ps.add_parser(name, help=help)
        s.add_argument("--session", required=True)
        s.set_defaults(func=_run, handler=handler)
        return s

    s = add("propose", "自動提案（既定の 1 案を作る）",
            lambda api, a: call_or_job(api, "plan_propose", {"create": a.create}))
    s.add_argument("--create", default="default", choices=["default", "all", "none"])
    s = add("create", "軸の並び（case,fy）か組み立て方（@work / @case / @year）を指定して作る",
            lambda api, a: call_or_job(api, "plan_create", {"levels": a.levels, "name": a.name}))
    s.add_argument("--levels", required=True, help="例：case,fy")
    s.add_argument("--name")
    add("list", "整理案の一覧", lambda api, a: call(api, "plan_list"))
    s = add("show", "整理案の詳細（階層ごとの状態・修正ルール）",
            lambda api, a: call(api, "plan_detail", {"plan_id": a.plan}))
    s.add_argument("--plan", type=int, required=True)
    s = add("level", "階層の確認表",
            lambda api, a: call(api, "plan_level", {"plan_id": a.plan, "level": a.level, "limit": a.limit,
                                                    "offset": a.offset}))
    s.add_argument("--plan", type=int, required=True)
    s.add_argument("--level", type=int, required=True)
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--offset", type=int, default=0)
    s = add("approve", "階層を一括承認（--all で上から順に全階層）", _approve)
    s.add_argument("--plan", type=int, required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--level", type=int)
    g.add_argument("--all", action="store_true")
    s = add("reject", "フォルダを拒否",
            lambda api, a: call(api, "plan_reject", {"node_id": a.node, "reason": a.reason,
                                                     "payload": _payload(a.payload)}))
    s.add_argument("--node", type=int, required=True)
    s.add_argument("--reason", required=True,
                   choices=["unclear_name", "too_fine", "same_as_other", "too_coarse", "wrong_files", "other"])
    s.add_argument("--payload", help='JSON。例：{"name":"新しい名前"}')
    s = add("repropose", "修正を反映して再提案", lambda api, a: call(api, "plan_reproposal", {"plan_id": a.plan}))
    s.add_argument("--plan", type=int, required=True)
    s = add("skip-rest", "以降の階層の確認を省略",
            lambda api, a: call(api, "plan_skip_rest", {"plan_id": a.plan, "level": a.level}))
    s.add_argument("--plan", type=int, required=True)
    s.add_argument("--level", type=int, required=True)
    s = add("tree", "整理後のツリー（仮想プレビュー）",
            lambda api, a: call(api, "plan_tree", {"plan_id": a.plan, "node_id": a.node, "limit": a.limit}))
    s.add_argument("--plan", type=int, required=True)
    s.add_argument("--node", type=int)
    s.add_argument("--limit", type=int, default=100)
    s = add("move-file", "ファイルを個別に別のフォルダへ",
            lambda api, a: call(api, "plan_move_file", {"plan_id": a.plan, "file_id": a.file, "node_id": a.node}))
    s.add_argument("--plan", type=int, required=True)
    s.add_argument("--file", type=int, required=True)
    s.add_argument("--node", type=int, required=True)
    s = add("ai-export", "外部 AI 用の資料とプロンプトを書き出す",
            lambda api, a: run_job(api.ctx, "plan_ai_export", {"dir": a.dir}))
    s.add_argument("--dir", help="書き出す先（対象フォルダの外）")
    s = add("ai-import", "外部 AI の返答を検査し、整理案か修正用資料を作る", _ai_import)
    s.add_argument("--json", required=True, help="外部 AI の返答（UTF-8）")
    s.add_argument("--dir", help="修正用資料を書き出す先（対象フォルダの外）")
    s = add("naming-export", "名前の一括編集用の表を書き出す",
            lambda api, a: call(api, "naming_export", {"target": a.target, "plan_id": a.plan, "dir": a.dir}))
    s.add_argument("--target", choices=["groups", "plan"], default="groups")
    s.add_argument("--plan", type=int)
    s.add_argument("--dir", help="書き出し先（対象フォルダの外）")
    s = add("naming-import", "編集した名前の TSV を取り込む", _naming_import)
    s.add_argument("--target", choices=["groups", "plan"], default="groups")
    s.add_argument("--plan", type=int)
    s.add_argument("--tsv", required=True)
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])

    # 評価用の書き出し（evalkit/quality.py に渡す CSV）
    e = sub.add_parser("export-plan", help="整理案を CSV（path, dest_folder, tags）に書き出す（評価用）")
    e.add_argument("--session", required=True)
    e.add_argument("--plan", type=int, required=True)
    e.add_argument("--out", required=True, help="書き出す CSV（対象フォルダの外。既にあれば上書きしない）")
    e.add_argument("--overwrite", action="store_true", help="既にある CSV を置き換える")
    e.set_defaults(func=_export_plan)


def _export_plan(args: argparse.Namespace) -> int:
    from . import export_csv
    api = with_session(args)
    try:
        print_json(export_csv.write(api.ctx.conn, args.plan, args.out, api.ctx.root, args.overwrite))
        return 0
    finally:
        api.close()
