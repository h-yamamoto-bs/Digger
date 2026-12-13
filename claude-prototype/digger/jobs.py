"""ジョブ（設計 9.3・8.3）：長い処理を 1 つずつ別スレッドで動かし、進捗と中止を扱う。

ジョブ関数の形：`fn(ctx, params, progress) -> result`（result は JSON にできる値）。
- 進捗：`progress.update(phase=..., done=..., total=..., current=..., label=...)`、失敗は `progress.add_failed()`。
- 中止：`progress.check()` が中止要求を見て JobCancelled を投げる。確定（commit）の直後に呼ぶこと。
- ジョブのスレッドでは `ctx.conn` がジョブ専用の台帳接続になる（終了時に閉じる）。
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from . import logs
from .errors import ApiError, JobCancelled
from .ledger import utc_now

PHASE_LABELS = {
    "enumerate": "フォルダとファイルの列挙",
    "hash": "中身の指紋の下調べ（中身が同じかもしれないファイル）",
    "hash_full": "中身の指紋（中身が同じファイルの確定）",
    "extract": "本文の抽出",
    "finish": "仕上げ",
    "export": "出力",
    "preflight_plan": "実行の予定づくり",
    "baseline_hash": "動かすファイルの中身の指紋",
    "preflight_check": "見られる人が限られていそうな資料の確かめ",
}

_UNSET = object()

# 1 つの取引で確定するジョブ（中止・失敗のとき、ジョブの後始末で確定せずに取り消す）
ATOMIC_KINDS = frozenset({"analyze", "plan_ai_import"})

# 分析と整理案づくりは、モジュールの共有の変数（分類・整理案の途中の表）を使う。ジョブの管理器（JobManager）は
# Context ごとにあり、CLI はジョブの管理を通らずに動かすので、プロセスの中で 1 つだけ動くことを、ここの錠で保証する。
# 同じスレッドの中の入れ子（分析のジョブが中で整理案を作り直す、など）は通す
SHARED_STATE_KINDS = frozenset({"analyze", "plan_ai_export", "plan_ai_import", "plan_questions", "plan_update_choices", "plan_propose", "plan_create",
                                "plan_move_branch", "plan_move_files", "plan_rule_delete", "naming_import"})
_COMPUTE = threading.Lock()
_COMPUTE_META = threading.Lock()
_compute_owner: int | None = None
_compute_depth = 0
_compute_what = ""


def compute_busy() -> str | None:
    """別のスレッドが分析・整理案づくりをしていれば、その名前。"""
    with _COMPUTE_META:
        if _compute_owner is not None and _compute_owner != threading.get_ident():
            return _compute_what or "分析・整理案づくり"
    return None


@contextmanager
def compute_section(what: str) -> Iterator[None]:
    """分析・整理案づくりの区間（プロセスで 1 つ）。別のスレッドが入っていれば ApiError('job_running')。"""
    global _compute_owner, _compute_depth, _compute_what
    me = threading.get_ident()
    with _COMPUTE_META:
        if _compute_owner == me:
            _compute_depth += 1
        elif _COMPUTE.acquire(blocking=False):
            _compute_owner, _compute_depth, _compute_what = me, 1, what
        else:
            busy = _compute_what or "分析・整理案づくり"
            raise ApiError("job_running", f"別の処理（{busy}）が動いています。終わるか中止してから始めてください")
    try:
        yield
    finally:
        with _COMPUTE_META:
            _compute_depth -= 1
            if _compute_depth == 0:
                _compute_owner, _compute_what = None, ""
                _COMPUTE.release()


class Progress:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._committing = False
        self.phase = ""
        self.label = ""
        self.done = 0
        self.total: int | None = None
        self.current = ""
        self.failed = 0
        self.started = time.monotonic()

    def update(self, phase: str | None = None, done: int | None = None, total: Any = _UNSET,
               current: str | None = None, label: str | None = None) -> None:
        with self._lock:
            if phase is not None and phase != self.phase:
                self.phase = phase
                self.label = label or PHASE_LABELS.get(phase, phase)
            elif label is not None:
                self.label = label
            if done is not None:
                self.done = done
            if total is not _UNSET:
                self.total = total
            if current is not None:
                self.current = current
        self._changed()

    def _changed(self) -> None:
        pass

    def add_failed(self, n: int = 1) -> None:
        with self._lock:
            self.failed += n

    def cancel(self) -> bool:
        with self._lock:
            if self._committing:
                return False
            self._cancel.set()
            return True

    def begin_commit(self) -> None:
        """確定を始める直前に、ここまでに来た中止要求を扱う。"""
        with self._lock:
            self.check()
            self._committing = True

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check(self) -> None:
        if self._cancel.is_set():
            raise JobCancelled()

    def snapshot(self) -> dict:
        with self._lock:
            return {"phase": self.phase, "phase_label": self.label, "done": self.done, "total": self.total,
                    "current": self.current, "failed": self.failed,
                    "elapsed_sec": round(time.monotonic() - self.started, 2)}


class ConsoleProgress(Progress):
    """CLI 用：1 秒ごとに標準エラーへ進捗を書く。"""

    def __init__(self, stream: Any = None, interval: float = 1.0) -> None:
        super().__init__()
        self.stream = stream or sys.stderr
        self.interval = interval
        self._last = 0.0
        self._last_phase = ""

    def _changed(self) -> None:
        now = time.monotonic()
        if self.phase != self._last_phase or now - self._last >= self.interval:
            self._last, self._last_phase = now, self.phase
            s = self.snapshot()
            tot = f"/{s['total']}" if s["total"] is not None else ""
            print(f"[{s['elapsed_sec']:7.1f}s] {s['phase_label']}: {s['done']}{tot}  {s['current'][:80]}",
                  file=self.stream, flush=True)


class Job:
    def __init__(self, job_id: str, kind: str, params: dict):
        self.id = job_id
        self.kind = kind
        self.params = params
        self.progress = Progress()
        self.state = "running"   # running / done / failed / cancelled
        self.result: Any = None
        self.error: dict | None = None
        self.started_at = utc_now()
        self.finished_at: str | None = None
        self.thread: threading.Thread | None = None

    def status(self) -> dict:
        d = {"id": self.id, "kind": self.kind, "state": self.state, "started_at": self.started_at,
             "finished_at": self.finished_at, "result": self.result, "error": self.error}
        d.update(self.progress.snapshot())
        return d


class JobManager:
    """ジョブは 1 つずつ（同時に 2 つは動かさない）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._seq = 0

    def running(self) -> Job | None:
        with self._lock:
            for j in self._jobs.values():
                if j.state == "running":
                    return j
        return None

    def start(self, kind: str, fn: Callable[[Any, dict, Progress], Any], ctx: Any, params: dict) -> Job:
        with self._lock:
            for j in self._jobs.values():
                if j.state == "running":
                    raise ApiError("job_running", f"別の処理（{j.kind}）が動いています。終わるか中止してから始めてください")
            busy = compute_busy() if kind in SHARED_STATE_KINDS else None
            if busy:
                raise ApiError("job_running", f"別の処理（{busy}）が動いています。終わるか中止してから始めてください")
            self._seq += 1
            job = Job(f"j{self._seq}", kind, {} if kind == "plan_ai_import" else params)
            self._jobs[job.id] = job

        log = logs.get("jobs")

        def run() -> None:
            conn = None
            try:
                # 接続の作成も try の中で（作れなければ「失敗」で終え、終了時刻を付け、次のジョブを始められるようにする）
                conn = ctx.ledger.connect() if ctx.ledger else None
                ctx.bind_thread_conn(conn)
                if kind in SHARED_STATE_KINDS:
                    with compute_section(kind):
                        job.result = fn(ctx, params, job.progress)
                else:
                    job.result = fn(ctx, params, job.progress)
                job.state = "done"
            except JobCancelled:
                job.state = "cancelled"
            except ApiError as exc:
                job.state = "failed"
                job.error = {"code": exc.code, "message": exc.message}
            except Exception as exc:
                job.state = "failed"
                job.error = {"code": "internal",
                             "message": f"想定外のエラーで止まりました（{type(exc).__name__}）。もう一度実行すると"
                                        f"続きから再開します。続くようならログ（{logs.log_dir()}）を添えて"
                                        "担当者に連絡してください",
                             "detail": traceback.format_exception_only(type(exc), exc)[-1].strip()}
                log.exception("ジョブ %s（%s）が例外で止まりました", job.id, kind)
            except BaseException as exc:            # Exception でない例外（SystemExit など）でも「動いている」のまま残さない
                job.state = "failed"
                job.error = {"code": "internal", "message": "処理が途中で止まりました",
                             "detail": type(exc).__name__}
                log.error("ジョブ %s（%s）が止まりました（%s）", job.id, kind, type(exc).__name__)
            finally:
                log.info("ジョブ %s（%s）：%s", job.id, kind, job.state)
                job.finished_at = utc_now()
                ctx.bind_thread_conn(None)
                if conn is not None:
                    try:
                        # 1 つの取引で確定するジョブ（分析）は、成功したときだけ確定する。中止・失敗なら書きかけを捨てる。
                        # 段階ごとに確定するジョブ（走査など）は、これまでどおり最後のまとまりも確定する
                        if kind in ATOMIC_KINDS and job.state != "done":
                            conn.rollback()
                        else:
                            conn.commit()
                    except Exception:
                        pass
                    ctx.ledger.release(conn)

        job.thread = threading.Thread(target=run, name=f"digger-job-{job.id}", daemon=True)
        job.thread.start()
        return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            j = self._jobs.get(job_id)
        if j is None:
            raise ApiError("not_found", f"ジョブ {job_id} はありません")
        return j

    def cancel(self, job_id: str) -> Job:
        j = self.get(job_id)
        if j.state != "running" or not j.progress.cancel():
            raise ApiError("cancel_too_late", "結果の確定が始まったか、処理が既に終わったため、中止できませんでした")
        return j

    def list(self) -> list[dict]:
        with self._lock:
            return [j.status() for j in self._jobs.values()]

    def wait(self, job_id: str, timeout: float | None = None) -> Job:
        j = self.get(job_id)
        if j.thread:
            j.thread.join(timeout)
        return j


def run_inline(ctx: Any, fn: Callable[[Any, dict, Progress], Any], params: dict,
               progress: Progress | None = None) -> Any:
    """CLI 用：ジョブ関数をこのスレッドでそのまま動かす（ctx.conn は api_conn を使う）。"""
    return fn(ctx, params, progress or ConsoleProgress())
