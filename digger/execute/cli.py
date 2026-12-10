"""CLI：実行（第 3 段階）。画面と同じ API・ジョブを通す。

  python -m digger execute --session S --plan P --mode copy|move [--dest D] [--dup-policy ...] [--empty-dirs ...]
                           [--verify ...] [--yes]          事前確認（--yes で続けて実行）
  python -m digger execute --session S --execution E       事前確認済みの実行を始める／中断した実行の続き
  python -m digger undo --session S --execution E          取り消し（中断した取り消しの続きも同じ）
  python -m digger executions --session S                  実行の一覧
  python -m digger mapping --session S --execution E [--limit N] [--export]
  python -m digger quarantine --session S [--run]          システム系ファイルの隔離（--run で実行）
  python -m digger trash-dups --session S [--mode trash|purge] [--run --yes | --run --confirm-count N]
"""
from __future__ import annotations

import argparse
from typing import Any

from ..api import Api
from ..cli_support import print_json, run_job
from ..errors import ApiError
from ..plan.cli import call, with_session


def _session_cmd(fn: Any) -> Any:
    def inner(args: argparse.Namespace) -> int:
        api = with_session(args)
        try:
            print_json(fn(api, args))
            return 0
        finally:
            api.close()
    return inner


def _ack_token(api: Api, eid: int) -> str | None:
    """確認の印の値。明細が 500 件を超えるときは事前確認の結果に載らないので、execution_sensitive を最後のページまで
    読んで受け取る（Codex 第 27 回 高3。画面と同じく、全件を読み終えてから印を付ける）。"""
    tok = call(api, "execution_detail", {"execution_id": eid})["preflight"].get("sensitive_ack_token")
    if tok is not None:
        return tok
    # 初めのページから next_cursor を順にたどる（第 28 回 高1：印の値は、順に読み終えたときだけ返る）
    page = call(api, "execution_sensitive", {"execution_id": eid, "limit": 1000})
    while page.get("next_cursor"):
        page = call(api, "execution_sensitive", {"execution_id": eid, "cursor": page["next_cursor"], "limit": 1000})
    return page.get("sensitive_ack_token")


def _execute(api: Api, args: argparse.Namespace) -> Any:
    if args.execution is not None:
        tok = _ack_token(api, args.execution) if args.ack_sensitive else None
        detail = call(api, "execution_detail", {"execution_id": args.execution})
        return run_job(api.ctx, "execute", {"execution_id": args.execution,
                                            "execution_token": detail["preflight"]["execution_token"],
                                            "ack_sensitive": tok})
    if args.plan is None or args.mode is None:
        raise ApiError("bad_params", "--plan と --mode（copy / move）か、--execution を指定してください")
    opts = {k: v for k, v in (("dup_policy", args.dup_policy), ("empty_dirs", args.empty_dirs),
                              ("verify", args.verify)) if v}
    pre = call(api, "preflight", {"plan_id": args.plan, "mode": args.mode, "dest_root": args.dest, "options": opts})
    if not args.yes:
        return {"preflight": pre, "next": f"実行するには execute --session {args.session} "
                                          f"--execution {pre['execution_id']} を実行してください"}
    if not pre["can_execute"]:
        raise ApiError("blocked", "事前確認の結果、実行できません：" +
                       "、".join(b["message"] for b in pre["blockers"]) if pre["blockers"] else "対象がありません")
    return {"preflight": pre, "result": run_job(api.ctx, "execute", {"execution_id": pre["execution_id"],
                                                                     "execution_token": pre["execution_token"],
                                                                     "ack_sensitive": _ack_token(api, pre["execution_id"])
                                                                     if args.ack_sensitive else None})}


def _undo(api: Api, args: argparse.Namespace) -> Any:
    return run_job(api.ctx, "undo", {"execution_id": args.execution})


def _executions(api: Api, args: argparse.Namespace) -> Any:
    return call(api, "execution_list")


def _mapping(api: Api, args: argparse.Namespace) -> Any:
    if args.export:
        return call(api, "mapping_export", {"execution_id": args.execution})
    return call(api, "mapping_preview", {"execution_id": args.execution, "limit": args.limit, "offset": args.offset,
                                         "status": args.status})


def _quarantine(api: Api, args: argparse.Namespace) -> Any:
    if not args.run:
        return call(api, "quarantine_preview", {"limit": args.limit})
    pre = call(api, "quarantine_plan")
    tok = _ack_token(api, pre["execution_id"]) if args.ack_sensitive else None
    return {"preflight": pre, "result": run_job(api.ctx, "quarantine", {"execution_id": pre["execution_id"],
                                                                        "execution_token": pre["execution_token"],
                                                                        "ack_sensitive": tok})}


def _trash(api: Api, args: argparse.Namespace) -> Any:
    if not args.run:
        return call(api, "trash_dups_preview", {"limit": args.limit})
    pre = call(api, "trash_dups_plan", {"mode": args.mode})
    params: dict[str, Any] = {"execution_id": pre["execution_id"]}
    if args.mode == "purge":
        params["confirm_count"] = args.confirm_count
    else:
        params["confirm"] = bool(args.yes)
    return {"preflight": pre, "result": run_job(api.ctx, "trash_dups", params)}


def register(sub: Any) -> None:
    s = sub.add_parser("execute", help="整理案を実行する（事前確認 → 実行）。中断した実行の続きも")
    s.add_argument("--session", required=True)
    s.add_argument("--plan", type=int)
    s.add_argument("--mode", choices=["copy", "move"])
    s.add_argument("--dest", help="整理先（省略すると対象の隣の <対象名>_Digger整理）")
    s.add_argument("--dup-policy", choices=["collect", "keep_all"])
    s.add_argument("--empty-dirs", choices=["keep", "remove"])
    s.add_argument("--verify", choices=["size", "sha256"])
    s.add_argument("--yes", action="store_true", help="事前確認に続けて実行する")
    s.add_argument("--execution", type=int, help="事前確認済みの実行を始める／中断した実行の続き")
    s.add_argument("--ack-sensitive", action="store_true",
                   help="見られる人が限られていそうな資料を整理先に置くことを確かめた（事前確認の sensitive_planned を見てから）")
    s.set_defaults(func=_session_cmd(_execute))

    s = sub.add_parser("undo", help="実行を取り消す")
    s.add_argument("--session", required=True)
    s.add_argument("--execution", type=int, required=True)
    s.set_defaults(func=_session_cmd(_undo))

    s = sub.add_parser("executions", help="実行の一覧")
    s.add_argument("--session", required=True)
    s.set_defaults(func=_session_cmd(_executions))

    s = sub.add_parser("mapping", help="対応表を見る（--export で書き出す）")
    s.add_argument("--session", required=True)
    s.add_argument("--execution", type=int, required=True)
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--status")
    s.add_argument("--export", action="store_true")
    s.set_defaults(func=_session_cmd(_mapping))

    s = sub.add_parser("quarantine", help="システム系ファイルの隔離（--run で実行）")
    s.add_argument("--session", required=True)
    s.add_argument("--run", action="store_true")
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--ack-sensitive", action="store_true",
                   help="個人の資料・見られる人が限られていそうな資料を隔離することを確かめた")
    s.set_defaults(func=_session_cmd(_quarantine))

    s = sub.add_parser("trash-dups", help="完全重複の写しをごみ箱へ／完全削除（--run で実行）")
    s.add_argument("--session", required=True)
    s.add_argument("--mode", choices=["trash", "purge"], default="trash")
    s.add_argument("--run", action="store_true")
    s.add_argument("--yes", action="store_true", help="ごみ箱へ送ることを確認した")
    s.add_argument("--confirm-count", type=int, help="完全削除の確認：対象件数を入力")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(func=_session_cmd(_trash))
