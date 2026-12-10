"""CLI の共通部品。拡張（digger.<pkg>.cli）からも使う。"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable

from .api import Api
from .context import Context
from .errors import ApiError
from .jobs import ConsoleProgress, Progress


def open_session(session_id: str) -> Context:
    """調査を開いた ctx を返す（Api も作るので、拡張の METHODS / JOBS も登録される）。閉じるのは ctx.close()。"""
    api = Api(mode="cli")
    api.ctx.open(session_id)
    return api.ctx


def run_job(ctx: Context, kind_or_fn: str | Callable[[Any, dict, Progress], Any], params: dict | None = None,
            progress: Progress | None = None) -> Any:
    """ジョブ関数をこのスレッドでそのまま動かす（標準エラーへ進捗を出す）。kind はジョブ名か関数。"""
    if isinstance(kind_or_fn, str):
        fn = ctx.api.job_kinds.get(kind_or_fn)
        if fn is None:
            raise ApiError("unknown_job", f"この処理はありません：{kind_or_fn}")
    else:
        fn = kind_or_fn
    return fn(ctx, params or {}, progress or ConsoleProgress())


def print_json(obj: Any) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    sys.stdout.flush()
