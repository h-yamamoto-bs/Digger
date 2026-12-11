"""別プロセスの抽出ワーカー（設計 3.3）。

- ワーカー数は min(4, CPU 数 − 1)、最低 1。
- 1 ファイル 30 秒 [仮] で打ち切り、そのワーカーを殺して作り直す（結果は timeout）。
- ワーカーが落ちたら作り直す（結果は error）。
- 台帳への書き込みは親プロセスだけが行う（このモジュールは結果を返すだけ）。
"""
from __future__ import annotations

import importlib
import multiprocessing as mp
import time
from multiprocessing.connection import Connection, wait
from typing import Any, Callable, Iterable, Iterator

from ..defaults import DEFAULTS, default_workers
from .common import result

DEFAULT_FUNC = "digger.extract.dispatcher:extract_file"


def _load(spec: str) -> Callable[..., dict]:
    mod, _, name = spec.partition(":")
    return getattr(importlib.import_module(mod), name)


def _worker_main(conn: Connection, func_spec: str) -> None:
    func = _load(func_spec)
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            return
        if msg is None:
            return
        task_id, args = msg
        try:
            out = func(*args)
        except BaseException:  # 抽出器は例外を出さない約束だが、念のため
            out = result("error", "", "読み取りの処理の中で予期しないエラーが起きました")
        try:
            conn.send((task_id, out))
        except (EOFError, OSError, BrokenPipeError):
            return


class _Worker:
    def __init__(self, ctx: Any, func_spec: str):
        self.conn, child = ctx.Pipe(duplex=True)
        self.proc = ctx.Process(target=_worker_main, args=(child, func_spec), daemon=True)
        self.proc.start()
        child.close()
        self.task: Any = None
        self.task_id: int | None = None
        self.started = 0.0
        self.done = 0

    def send(self, task_id: int, task: Any, args: tuple) -> None:
        self.task, self.task_id, self.started = task, task_id, time.monotonic()
        self.conn.send((task_id, args))

    def kill(self) -> None:
        try:
            self.proc.kill()
        except Exception:
            pass
        self.proc.join(timeout=5)
        try:
            self.conn.close()
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self.conn.send(None)
        except Exception:
            pass
        self.proc.join(timeout=2)
        if self.proc.is_alive():
            self.kill()
        try:
            self.conn.close()
        except Exception:
            pass


class WorkerPool:
    """`for task, res in pool.imap(tasks)`：tasks は (task, args) の列。終わった順に返す。"""

    def __init__(self, workers: int | None = None, timeout: float | None = None, func: str = DEFAULT_FUNC,
                 recycle_after: int | None = None):
        self.n = workers or default_workers()
        self.timeout = float(timeout if timeout is not None else DEFAULTS["extract_timeout_seconds"])
        self.recycle_after = int(recycle_after or DEFAULTS["worker_recycle_after"])
        self.func = func
        self.ctx = mp.get_context("spawn")
        self.workers: list[_Worker] = []
        self.restarts = 0

    def __enter__(self) -> "WorkerPool":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        for w in self.workers:
            if w.task_id is not None:
                w.kill()
            else:
                w.stop()
        self.workers = []

    def _spawn(self) -> _Worker:
        w = _Worker(self.ctx, self.func)
        self.workers.append(w)
        return w

    def _replace(self, w: _Worker) -> None:
        w.kill()
        self.workers.remove(w)
        self.restarts += 1

    def imap(self, tasks: Iterable[tuple[Any, tuple]]) -> Iterator[tuple[Any, dict]]:
        it = iter(tasks)
        exhausted = False
        next_id = 0
        while True:
            # 空いているワーカーに配る
            while not exhausted:
                idle = [w for w in self.workers if w.task_id is None]
                if not idle and len(self.workers) >= self.n:
                    break
                try:
                    task, args = next(it)
                except StopIteration:
                    exhausted = True
                    break
                if not idle:
                    idle = [self._spawn()]
                next_id += 1
                try:
                    idle[0].send(next_id, task, args)
                except (OSError, BrokenPipeError):
                    self._replace(idle[0])
                    yield task, result("error", "", "読み取りの処理に渡せませんでした")
            busy = [w for w in self.workers if w.task_id is not None]
            if not busy:
                if exhausted:
                    return
                continue
            now = time.monotonic()
            wait_for = max(0.01, min(self.timeout - (now - w.started) for w in busy))
            ready = wait([w.conn for w in busy] + [w.proc.sentinel for w in busy], timeout=wait_for)
            now = time.monotonic()
            for w in list(busy):
                if w.conn in ready:
                    try:
                        tid, out = w.conn.recv()
                    except (EOFError, OSError):
                        task = w.task
                        self._replace(w)
                        yield task, result("error", "", "読み取りの処理が途中で止まりました")
                        continue
                    task = w.task
                    w.task, w.task_id = None, None
                    w.done += 1
                    if w.done >= self.recycle_after:
                        w.stop()
                        self.workers.remove(w)
                    yield task, out
                elif w.proc.sentinel in ready or not w.proc.is_alive():
                    task = w.task
                    self._replace(w)
                    yield task, result("error", "", "読み取りの処理が途中で止まりました")
                elif now - w.started >= self.timeout:
                    task = w.task
                    self._replace(w)
                    yield task, result("timeout", "", f"{int(self.timeout)} 秒以内に読み終わらなかったため打ち切りました")
